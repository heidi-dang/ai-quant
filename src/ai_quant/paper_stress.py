"""Exact synthetic stress projections for paper-only long spot positions.

The inputs are reconciled, cash-funded long-spot observations plus explicit,
verified, digest-pinned stress scenarios. Projections are pure: they never
mutate positions, post ledger entries, borrow, use leverage, route orders or
authorize any live action. Original acquisition cost and planned risk remain
separate from the projected stress loss. Unknown, stale, unverified or
incomplete evidence fails closed.

Default policy percentages are conservative paper fixture ceilings, not
personalized trading advice or a guarantee that a stop or planned loss limits
an adverse market loss.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence, reconcile_snapshot


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_REVISION = 2**63 - 1
_MAX_ROWS = 10000
_MAX_AGE = timedelta(seconds=60)
_SCALE = 8
_FACTOR = 10**_SCALE
_MAX_UNITS = 10**20 * _FACTOR
_HUNDRED = Decimal(100)
_ZERO = Decimal(0)
_CONTEXT = Context(
    prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
    capitals=1, clamp=0, flags=[],
    traps=[InvalidOperation, DivisionByZero, Overflow],
)
_HARD_AGGREGATE_PCT = Decimal("3")
_HARD_CORRELATED_PCT = Decimal("2")
_HARD_DRAWDOWN_PCT = Decimal("10")
_JOINT_GAP_BUCKET = "unqualified-gap-joint"


class StressVerificationError(ValueError):
    """Complete, current and independently pinned stress evidence is unavailable."""


class StressKind(Enum):
    MARKET_DECLINE = "market-decline"
    GAP = "gap"


class StressReason(Enum):
    AGGREGATE_STRESS_LIMIT = "aggregate-stress-limit"
    CORRELATED_STRESS_LIMIT = "correlated-stress-limit"
    DRAWDOWN_BREAKER = "drawdown-breaker"
    PLANNED_RISK_EXCEEDED = "planned-risk-exceeded"
    COLLATERAL_SHORTFALL = "collateral-shortfall"
    COLLATERAL_BUFFER_BREACH = "collateral-buffer-breach"


def _identifier(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid stress identifier")


def _symbol(value: str) -> None:
    if (type(value) is not str or _SYMBOL.fullmatch(value) is None
            or value == "AUD/AUD"):
        raise ValueError("Only distinct synthetic AUD spot assets are supported")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An exact lowercase SHA-256 digest is required")


def _revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_REVISION:
        raise ValueError("A positive bounded evidence revision is required")


def _header(scope: Scope, revision: int, observed_at: datetime) -> datetime:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Explicit paper stress scope required")
    _revision(revision)
    return utc_time(observed_at)


def _window(observed_at: datetime, expires_at: datetime) -> tuple[datetime, datetime]:
    observed, expiry = utc_time(observed_at), utc_time(expires_at)
    if expiry <= observed:
        raise ValueError("Stress evidence expiry must follow observation")
    return observed, expiry


def _percentage(value: Decimal, *, positive: bool = False) -> None:
    validate_decimal(value, positive=positive)
    if value > _HUNDRED:
        raise ValueError("Stress percentage must be between zero and 100")


def _amount(value: Decimal | None, *, positive: bool = False) -> None:
    if value is None:
        return
    if type(value) is not Decimal:
        raise TypeError("Exact stress amounts must be Decimal")
    validate_decimal(value, positive=positive)


def _plain(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if hasattr(value, "__dataclass_fields__"):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def _outward(value: Fraction, *, upward: bool) -> Decimal:
    """Round once at the eight-place output boundary in the conservative direction."""
    if value < 0:
        raise StressVerificationError("Stress output cannot be negative")
    scaled = value * _FACTOR
    units, remainder = divmod(scaled.numerator, scaled.denominator)
    if upward and remainder:
        units += 1
    if units > _MAX_UNITS:
        raise StressVerificationError("Stress output exceeds bounded fixture amount")
    whole, fractional = divmod(units, _FACTOR)
    return Decimal(f"{whole}.{fractional:08d}")


def _fresh(observed_at: datetime, checked: datetime) -> bool:
    return timedelta(0) <= checked - observed_at <= _MAX_AGE


def _decimal_sum(values: tuple[Decimal, ...]) -> Decimal:
    with localcontext(_CONTEXT):
        return sum(values, _ZERO)


@dataclass(frozen=True, slots=True)
class StressPolicy:
    """Conservative fixture ceilings; callers may tighten but never relax them."""

    max_aggregate_loss_pct: Decimal = _HARD_AGGREGATE_PCT
    max_correlated_loss_pct: Decimal = _HARD_CORRELATED_PCT
    max_drawdown_pct: Decimal = _HARD_DRAWDOWN_PCT

    def __post_init__(self) -> None:
        for value in (self.max_aggregate_loss_pct, self.max_correlated_loss_pct,
                      self.max_drawdown_pct):
            _percentage(value, positive=True)
        if (self.max_aggregate_loss_pct > _HARD_AGGREGATE_PCT
                or self.max_correlated_loss_pct > _HARD_CORRELATED_PCT
                or self.max_drawdown_pct > _HARD_DRAWDOWN_PCT):
            raise ValueError("Stress policy cannot relax independent fixture ceilings")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_stress_policy", "value": _plain(self)})


@dataclass(frozen=True, slots=True)
class StressAssignment:
    """Explicit symbol-to-correlation-bucket assignment for one scenario."""

    scope: Scope
    revision: int
    observed_at: datetime
    symbol: str
    bucket_id: str
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        _symbol(self.symbol)
        _identifier(self.bucket_id)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit assignment verification status required")


@dataclass(frozen=True, slots=True)
class BucketShock:
    """One explicit adverse percentage decline applied to a whole bucket."""

    scope: Scope
    revision: int
    observed_at: datetime
    bucket_id: str
    decline_pct: Decimal
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        _identifier(self.bucket_id)
        _percentage(self.decline_pct)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit shock verification status required")


@dataclass(frozen=True, slots=True)
class SymbolGap:
    """Explicit adverse gap fill below a stop for one long spot symbol."""

    scope: Scope
    revision: int
    observed_at: datetime
    symbol: str
    stop_price_aud: Decimal
    fill_price_aud: Decimal
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        _symbol(self.symbol)
        _amount(self.stop_price_aud, positive=True)
        _amount(self.fill_price_aud, positive=True)
        if self.fill_price_aud > self.stop_price_aud:
            raise ValueError("Gap fill cannot exceed the stop price")
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit gap verification status required")


@dataclass(frozen=True, slots=True)
class MarketStressScenario:
    """Digest-bound market decline scenario covering every held position."""

    schema_version: int
    scenario_id: str
    scope: Scope
    revision: int
    observed_at: datetime
    expires_at: datetime
    assignments: tuple[StressAssignment, ...]
    shocks: tuple[BucketShock, ...]
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported stress schema version")
        _identifier(self.scenario_id)
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        observed, expiry = _window(self.observed_at, self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)
        if (type(self.assignments) is not tuple or len(self.assignments) > _MAX_ROWS
                or any(type(row) is not StressAssignment for row in self.assignments)):
            raise ValueError("Bounded immutable stress assignments required")
        if (type(self.shocks) is not tuple or len(self.shocks) > _MAX_ROWS
                or any(type(row) is not BucketShock for row in self.shocks)):
            raise ValueError("Bounded immutable bucket shocks required")
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit scenario verification status required")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_market_stress_scenario", "value": _plain(self)})


@dataclass(frozen=True, slots=True)
class GapStressScenario:
    """Digest-bound gap scenario covering every held position in the snapshot."""

    schema_version: int
    scenario_id: str
    scope: Scope
    revision: int
    observed_at: datetime
    expires_at: datetime
    gaps: tuple[SymbolGap, ...]
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported stress schema version")
        _identifier(self.scenario_id)
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        observed, expiry = _window(self.observed_at, self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)
        if (type(self.gaps) is not tuple or len(self.gaps) > _MAX_ROWS
                or any(type(row) is not SymbolGap for row in self.gaps)):
            raise ValueError("Bounded immutable gap rows required")
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit scenario verification status required")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_gap_stress_scenario", "value": _plain(self)})


@dataclass(frozen=True, slots=True)
class HaircutLiabilityScenario:
    """Separately typed collateral haircut and liability stress scenario."""

    schema_version: int
    scenario_id: str
    scope: Scope
    revision: int
    observed_at: datetime
    expires_at: datetime
    gross_collateral_aud: Decimal
    haircut_pct: Decimal
    liability_aud: Decimal | None
    other_reserves_aud: Decimal
    required_buffer_aud: Decimal
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported stress schema version")
        _identifier(self.scenario_id)
        object.__setattr__(
            self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        observed, expiry = _window(self.observed_at, self.expires_at)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)
        _amount(self.gross_collateral_aud, positive=True)
        _percentage(self.haircut_pct)
        _amount(self.liability_aud)
        _amount(self.other_reserves_aud)
        _amount(self.required_buffer_aud)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit scenario verification status required")

    @property
    def sha256(self) -> str:
        return canonical_hash(
            {"kind": "paper_haircut_liability_scenario", "value": _plain(self)})


@dataclass(frozen=True, slots=True)
class StressedPosition:
    """One projected long-spot position; original cost and risk are unchanged."""

    symbol: str
    bucket_id: str | None
    quantity: Decimal
    original_cost_basis_aud: Decimal
    original_planned_loss_aud: Decimal
    baseline_value_aud: Decimal
    stressed_value_aud: Decimal
    stress_loss_aud: Decimal
    decline_pct: Decimal | None
    stop_price_aud: Decimal | None
    fill_price_aud: Decimal | None


@dataclass(frozen=True, slots=True)
class BucketStressLoss:
    """Aggregate projected loss for one explicit correlated bucket."""

    bucket_id: str
    stress_loss_aud: Decimal


@dataclass(frozen=True, slots=True)
class MarketStressProjection:
    """Pure projection; it is not a reservation, order, approval or ledger event."""

    scope: Scope
    revision: int
    scenario_id: str
    scenario_kind: StressKind
    checked_at: datetime
    snapshot_digest: str
    scenario_digest: str
    policy_digest: str
    baseline_equity_aud: Decimal
    stressed_equity_aud: Decimal
    total_stress_loss_aud: Decimal
    original_cost_basis_aud: Decimal
    original_planned_risk_aud: Decimal
    held_planned_risk_aud: Decimal
    pending_planned_risk_aud: Decimal
    drawdown_pct: Decimal
    bucket_losses: tuple[BucketStressLoss, ...]
    positions: tuple[StressedPosition, ...]
    reasons: tuple[StressReason, ...]
    projection_digest: str

    @property
    def safe(self) -> bool:
        return not self.reasons

    @property
    def actionable(self) -> bool:
        return False

    @property
    def mutates_positions(self) -> bool:
        return False

    @property
    def leverage_allowed(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class HaircutLiabilityProjection:
    """Exact haircut/liability result with original evidence retained separately."""

    scope: Scope
    revision: int
    scenario_id: str
    checked_at: datetime
    scenario_digest: str
    gross_collateral_aud: Decimal
    haircut_pct: Decimal
    eligible_collateral_aud: Decimal
    liability_aud: Decimal
    other_reserves_aud: Decimal
    available_before_reserves_aud: Decimal
    available_after_reserves_aud: Decimal
    required_buffer_aud: Decimal
    shortfall_aud: Decimal
    reasons: tuple[StressReason, ...]
    projection_digest: str

    @property
    def safe(self) -> bool:
        return not self.reasons

    @property
    def actionable(self) -> bool:
        return False


def _check_scenario_header(scenario: MarketStressScenario | GapStressScenario
                           | HaircutLiabilityScenario, *, expected_scope: Scope,
                           expected_revision: int, expected_digest: str,
                           checked: datetime) -> None:
    if (type(expected_scope) is not Scope
            or expected_scope.environment is not Environment.PAPER):
        raise StressVerificationError("Explicit expected paper scope required")
    _revision(expected_revision)
    _digest(expected_digest)
    if (scenario.scope != expected_scope or scenario.revision != expected_revision
            or not hmac.compare_digest(scenario.sha256, expected_digest)):
        raise StressVerificationError("Scenario scope, revision or digest mismatch")
    if not scenario.verified:
        raise StressVerificationError("Scenario evidence is unverified")
    if not _fresh(scenario.observed_at, checked) or checked >= scenario.expires_at:
        raise StressVerificationError("Scenario evidence is stale, future-dated or expired")


def _require_row_fresh(row: StressAssignment | BucketShock | SymbolGap, *,
                       scenario: MarketStressScenario | GapStressScenario,
                       checked: datetime) -> None:
    if (row.scope != scenario.scope or row.revision != scenario.revision
            or row.observed_at > scenario.observed_at
            or not _fresh(row.observed_at, checked)):
        raise StressVerificationError("Scenario row scope or freshness is invalid")
    if not row.verified:
        raise StressVerificationError("Scenario row evidence is unverified")


def _ordered_reasons(reasons: set[StressReason]) -> tuple[StressReason, ...]:
    return tuple(reason for reason in StressReason if reason in reasons)


def _projection_reasons(*, total_loss: Fraction, per_bucket: dict[str, Fraction],
                        equity: Fraction, held_planned_risk: Fraction,
                        position_planned_breach: bool, policy: StressPolicy) -> tuple[set[StressReason], Fraction]:
    reasons: set[StressReason] = set()
    aggregate_limit = equity * Fraction(policy.max_aggregate_loss_pct) / 100
    correlated_limit = equity * Fraction(policy.max_correlated_loss_pct) / 100
    if total_loss > aggregate_limit:
        reasons.add(StressReason.AGGREGATE_STRESS_LIMIT)
    if any(loss > correlated_limit for loss in per_bucket.values()):
        reasons.add(StressReason.CORRELATED_STRESS_LIMIT)
    if equity > 0:
        drawdown = total_loss * 100 / equity
    else:
        drawdown = Fraction(0) if total_loss == 0 else Fraction(100)
    if drawdown >= Fraction(policy.max_drawdown_pct):
        reasons.add(StressReason.DRAWDOWN_BREAKER)
    if position_planned_breach or total_loss > held_planned_risk:
        reasons.add(StressReason.PLANNED_RISK_EXCEEDED)
    return reasons, drawdown


def _projection_digest(*, scope: Scope, revision: int, scenario_id: str,
                       scenario_kind: StressKind, checked_at: datetime,
                       snapshot_digest: str, scenario_digest: str, policy_digest: str,
                       baseline_equity: Decimal, stressed_equity: Decimal,
                       total_loss: Decimal, original_cost: Decimal, original_risk: Decimal,
                       held_risk: Decimal, pending_risk: Decimal, drawdown: Decimal,
                       bucket_losses: tuple[BucketStressLoss, ...],
                       positions: tuple[StressedPosition, ...],
                       reasons: tuple[StressReason, ...]) -> str:
    return canonical_hash({
        "schema_version": 2,
        "kind": "paper_stress_projection",
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "revision": revision,
        "scenario_id": scenario_id,
        "scenario_kind": scenario_kind.value,
        "checked_at": checked_at,
        "snapshot_digest": snapshot_digest,
        "scenario_digest": scenario_digest,
        "policy_digest": policy_digest,
        # Derived ledger products retain exact 16-place values rather than
        # passing through the eight-place input-domain Decimal validator.
        "baseline_equity_aud": format(baseline_equity, "f"),
        "stressed_equity_aud": format(stressed_equity, "f"),
        "total_stress_loss_aud": format(total_loss, "f"),
        "original_cost_basis_aud": format(original_cost, "f"),
        "original_planned_risk_aud": format(original_risk, "f"),
        "held_planned_risk_aud": format(held_risk, "f"),
        "pending_planned_risk_aud": format(pending_risk, "f"),
        "drawdown_pct": format(drawdown, "f"),
        "bucket_losses": _plain(bucket_losses),
        "positions": _plain(positions),
        "reasons": [reason.value for reason in reasons],
    })


def _finish_projection(*, state, revision: int, scenario_id: str,
                       scenario_kind: StressKind,
                       checked: datetime, snapshot_digest: str, scenario_digest: str,
                       rows: list[tuple], total_loss: Fraction,
                       per_bucket: dict[str, Fraction], policy: StressPolicy):
    """Build a conservative projection from exact rational intermediates.

    Each row is (position, bucket_id, decline_pct, stop, fill, stressed_frac,
    loss_frac). Per-row and total monetary outputs are rounded once at the
    8-place boundary; all policy comparisons use the exact rational values.
    """
    equity = Fraction(state.equity_aud)
    held_risk = _decimal_sum(tuple(row[0].planned_loss_aud for row in rows))
    with localcontext(_CONTEXT):
        pending_risk = state.open_planned_risk_aud - held_risk
    if pending_risk < _ZERO:
        raise StressVerificationError("Held planned risk exceeds the reconciled original total")
    # An unrelated held or unfilled order's planned budget cannot offset a
    # particular held position's adverse projected loss.
    position_breach = any(row[6] > Fraction(row[0].planned_loss_aud) for row in rows)
    reasons, drawdown = _projection_reasons(
        total_loss=total_loss, per_bucket=per_bucket, equity=equity,
        held_planned_risk=Fraction(held_risk), position_planned_breach=position_breach,
        policy=policy)
    positions = []
    for (position, bucket_id, decline_pct, stop, fill, stressed, loss) in rows:
        original_cost = _decimal_sum(
            (position.principal_cost_aud, position.paid_fees_aud))
        positions.append(StressedPosition(
            position.symbol, bucket_id, position.quantity, original_cost,
            position.planned_loss_aud, position.conservative_value_aud,
            _outward(stressed, upward=False), _outward(loss, upward=True),
            decline_pct, stop, fill,
        ))
    ordered_positions = tuple(sorted(positions, key=lambda row: row.symbol))
    buckets = tuple(
        BucketStressLoss(bucket_id, _outward(per_bucket[bucket_id], upward=True))
        for bucket_id in sorted(per_bucket)
    )
    total_loss_out = _outward(total_loss, upward=True)
    stressed_equity_frac = max(Fraction(0), equity - total_loss)
    stressed_equity = _outward(stressed_equity_frac, upward=False)
    baseline_equity = state.equity_aud
    original_cost_total = _decimal_sum(
        tuple(row.original_cost_basis_aud for row in ordered_positions))
    drawdown_out = _outward(drawdown, upward=True)
    ordered_reasons = _ordered_reasons(reasons)
    digest = _projection_digest(
        scope=state.scope, revision=revision, scenario_id=scenario_id,
        scenario_kind=scenario_kind, checked_at=checked,
        snapshot_digest=snapshot_digest, scenario_digest=scenario_digest,
        policy_digest=policy.sha256, baseline_equity=baseline_equity,
        stressed_equity=stressed_equity, total_loss=total_loss_out,
        original_cost=original_cost_total, original_risk=state.open_planned_risk_aud,
        held_risk=held_risk, pending_risk=pending_risk, drawdown=drawdown_out,
        bucket_losses=buckets, positions=ordered_positions, reasons=ordered_reasons,
    )
    return MarketStressProjection(
        scope=state.scope, revision=revision, scenario_id=scenario_id,
        scenario_kind=scenario_kind, checked_at=checked,
        snapshot_digest=snapshot_digest, scenario_digest=scenario_digest,
        policy_digest=policy.sha256, baseline_equity_aud=baseline_equity,
        stressed_equity_aud=stressed_equity, total_stress_loss_aud=total_loss_out,
        original_cost_basis_aud=original_cost_total,
        original_planned_risk_aud=state.open_planned_risk_aud,
        held_planned_risk_aud=held_risk, pending_planned_risk_aud=pending_risk,
        drawdown_pct=drawdown_out, bucket_losses=buckets,
        positions=ordered_positions, reasons=ordered_reasons, projection_digest=digest,
    )


def project_market_stress(
    snapshot_evidence: PaperRiskSnapshotEvidence,
    scenario: MarketStressScenario,
    *,
    expected_scope: Scope,
    expected_revision: int,
    expected_snapshot_digest: str,
    expected_scenario_digest: str,
    now: datetime,
    policy: StressPolicy | None = None,
) -> MarketStressProjection:
    """Project a complete bucket-decline scenario over held long-spot positions.

    Every snapshot position must have exactly one verified bucket assignment and
    every assigned bucket exactly one verified shock. Missing, extra, duplicate
    or unverified coverage fails closed. Pending reservations remain cash until
    filled and are therefore not revalued; their original planned risk is still
    preserved in the original-risk total.
    """
    if type(snapshot_evidence) is not PaperRiskSnapshotEvidence:
        raise TypeError("Validated paper risk snapshot evidence required")
    if type(scenario) is not MarketStressScenario:
        raise TypeError("Validated market stress scenario required")
    if policy is None:
        policy = StressPolicy()
    if type(policy) is not StressPolicy:
        raise TypeError("Validated stress policy required")
    checked = utc_time(now)
    state = reconcile_snapshot(
        snapshot_evidence, expected_scope=expected_scope,
        expected_revision=expected_revision, expected_digest=expected_snapshot_digest,
        now=checked)
    _check_scenario_header(
        scenario, expected_scope=expected_scope, expected_revision=expected_revision,
        expected_digest=expected_scenario_digest, checked=checked)

    for row in scenario.assignments + scenario.shocks:
        _require_row_fresh(row, scenario=scenario, checked=checked)

    assignments: dict[str, StressAssignment] = {}
    for row in scenario.assignments:
        if row.symbol in assignments:
            raise StressVerificationError("Duplicate stress assignment")
        assignments[row.symbol] = row
    position_symbols = {position.symbol for position in snapshot_evidence.positions}
    if set(assignments) != position_symbols:
        raise StressVerificationError("Stress assignment coverage is incomplete or mismatched")

    shocks: dict[str, BucketShock] = {}
    for row in scenario.shocks:
        if row.bucket_id in shocks:
            raise StressVerificationError("Duplicate bucket shock")
        shocks[row.bucket_id] = row
    assigned_buckets = {row.bucket_id for row in scenario.assignments}
    if set(shocks) != assigned_buckets:
        raise StressVerificationError("Bucket shock coverage is incomplete or mismatched")

    rows = []
    total_loss = Fraction(0)
    per_bucket: dict[str, Fraction] = {}
    for position in snapshot_evidence.positions:
        assignment = assignments[position.symbol]
        shock = shocks[assignment.bucket_id]
        decline = Fraction(shock.decline_pct)
        baseline = Fraction(position.conservative_value_aud)
        stressed = baseline * (Fraction(100) - decline) / 100
        loss = baseline - stressed
        if loss < 0:  # pragma: no cover - defended by bounded percentage input
            raise StressVerificationError("Stress loss cannot be negative")
        rows.append((position, assignment.bucket_id, shock.decline_pct, None, None,
                     stressed, loss))
        total_loss += loss
        per_bucket[assignment.bucket_id] = per_bucket.get(assignment.bucket_id, Fraction(0)) + loss
    return _finish_projection(
        state=state, revision=expected_revision, scenario_id=scenario.scenario_id,
        scenario_kind=StressKind.MARKET_DECLINE, checked=checked,
        snapshot_digest=expected_snapshot_digest,
        scenario_digest=expected_scenario_digest, rows=rows,
        total_loss=total_loss, per_bucket=per_bucket, policy=policy)


def project_gap_stress(
    snapshot_evidence: PaperRiskSnapshotEvidence,
    scenario: GapStressScenario,
    *,
    expected_scope: Scope,
    expected_revision: int,
    expected_snapshot_digest: str,
    expected_scenario_digest: str,
    now: datetime,
    policy: StressPolicy | None = None,
) -> MarketStressProjection:
    """Project gap fills without treating stops as floors or assuming independence.

    The gap contract has no qualified correlation mapping. Every affected
    position is assigned to one conservative joint stress bucket; symbol
    identity alone is not evidence of independent risk.
    """
    if type(snapshot_evidence) is not PaperRiskSnapshotEvidence:
        raise TypeError("Validated paper risk snapshot evidence required")
    if type(scenario) is not GapStressScenario:
        raise TypeError("Validated gap stress scenario required")
    if policy is None:
        policy = StressPolicy()
    if type(policy) is not StressPolicy:
        raise TypeError("Validated stress policy required")
    checked = utc_time(now)
    state = reconcile_snapshot(
        snapshot_evidence, expected_scope=expected_scope,
        expected_revision=expected_revision, expected_digest=expected_snapshot_digest,
        now=checked)
    _check_scenario_header(
        scenario, expected_scope=expected_scope, expected_revision=expected_revision,
        expected_digest=expected_scenario_digest, checked=checked)
    for row in scenario.gaps:
        _require_row_fresh(row, scenario=scenario, checked=checked)

    gaps: dict[str, SymbolGap] = {}
    for row in scenario.gaps:
        if row.symbol in gaps:
            raise StressVerificationError("Duplicate symbol gap")
        gaps[row.symbol] = row
    position_symbols = {position.symbol for position in snapshot_evidence.positions}
    if set(gaps) != position_symbols:
        raise StressVerificationError("Gap scenario coverage is incomplete or mismatched")

    rows = []
    total_loss = Fraction(0)
    per_bucket: dict[str, Fraction] = {}
    for position in snapshot_evidence.positions:
        gap = gaps[position.symbol]
        baseline = Fraction(position.conservative_value_aud)
        stressed = Fraction(position.quantity) * Fraction(gap.fill_price_aud)
        loss = baseline - stressed
        if loss < 0:
            raise StressVerificationError("Gap fill does not produce an adverse loss")
        rows.append((position, _JOINT_GAP_BUCKET, None, gap.stop_price_aud,
                     gap.fill_price_aud, stressed, loss))
        total_loss += loss
        per_bucket[_JOINT_GAP_BUCKET] = per_bucket.get(_JOINT_GAP_BUCKET, Fraction(0)) + loss
    return _finish_projection(
        state=state, revision=expected_revision, scenario_id=scenario.scenario_id,
        scenario_kind=StressKind.GAP,
        checked=checked, snapshot_digest=expected_snapshot_digest,
        scenario_digest=expected_scenario_digest, rows=rows,
        total_loss=total_loss, per_bucket=per_bucket, policy=policy)


def project_haircut_liability(
    scenario: HaircutLiabilityScenario,
    *,
    expected_scope: Scope,
    expected_revision: int,
    expected_scenario_digest: str,
    now: datetime,
) -> HaircutLiabilityProjection:
    """Project collateral haircut, liability and reserve buffers exactly once."""
    if type(scenario) is not HaircutLiabilityScenario:
        raise TypeError("Validated haircut/liability scenario required")
    checked = utc_time(now)
    _check_scenario_header(
        scenario, expected_scope=expected_scope, expected_revision=expected_revision,
        expected_digest=expected_scenario_digest, checked=checked)
    if scenario.liability_aud is None:
        raise StressVerificationError("Liability evidence is unknown")

    collateral = Fraction(scenario.gross_collateral_aud)
    haircut = Fraction(scenario.haircut_pct)
    eligible = collateral * (Fraction(100) - haircut) / 100
    liability = Fraction(scenario.liability_aud)
    reserves = Fraction(scenario.other_reserves_aud)
    required = Fraction(scenario.required_buffer_aud)
    available_before_exact = max(Fraction(0), eligible - liability)
    available_after_exact = max(Fraction(0), available_before_exact - reserves)
    shortfall_exact = max(Fraction(0), liability + reserves - eligible)
    reasons: set[StressReason] = set()
    if eligible < liability + reserves:
        reasons.add(StressReason.COLLATERAL_SHORTFALL)
    if available_after_exact < required:
        reasons.add(StressReason.COLLATERAL_BUFFER_BREACH)
    ordered_reasons = _ordered_reasons(reasons)
    eligible_out = _outward(eligible, upward=False)
    liability_out = _outward(liability, upward=True)
    reserves_out = _outward(reserves, upward=True)
    available_before_out = _outward(available_before_exact, upward=False)
    available_after_out = _outward(available_after_exact, upward=False)
    required_out = _outward(required, upward=True)
    shortfall_out = _outward(shortfall_exact, upward=True)
    digest = canonical_hash({
        "schema_version": 1,
        "kind": "paper_haircut_liability_projection",
        "scope": {"sleeve": scenario.scope.sleeve,
                  "environment": scenario.scope.environment.value},
        "revision": scenario.revision,
        "scenario_id": scenario.scenario_id,
        "checked_at": checked,
        "scenario_digest": expected_scenario_digest,
        "gross_collateral_aud": scenario.gross_collateral_aud,
        "haircut_pct": scenario.haircut_pct,
        "eligible_collateral_aud": eligible_out,
        "liability_aud": liability_out,
        "other_reserves_aud": reserves_out,
        "available_before_reserves_aud": available_before_out,
        "available_after_reserves_aud": available_after_out,
        "required_buffer_aud": required_out,
        "shortfall_aud": shortfall_out,
        "reasons": [reason.value for reason in ordered_reasons],
    })
    return HaircutLiabilityProjection(
        scenario.scope, scenario.revision, scenario.scenario_id, checked,
        expected_scenario_digest, scenario.gross_collateral_aud,
        scenario.haircut_pct, eligible_out, liability_out, reserves_out,
        available_before_out, available_after_out, required_out,
        shortfall_out, ordered_reasons, digest,
    )

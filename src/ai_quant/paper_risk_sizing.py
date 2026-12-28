"""Exact non-binding synthetic long-spot risk sizing (WP74).

The existing risk and exposure modules assess fixed quantities. This solver
uses their reconciled synthetic exposure evidence to find the largest
compliant lot without rounding size upward or moving a strategy stop to
fit a budget. Maximum entry and adverse stop *execution bounds* are rounded
outward; no actual executable stop, fee schedule, fill or loss is guaranteed.
No reservation, approval, exchange route, derivatives or live capability.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, SpotProposal, utc_time, validate_decimal
from ai_quant.paper_exposure import ExposureEvidence, assess_exposure
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence, reconcile_snapshot
from ai_quant.paper_valuation import InstrumentForm
from ai_quant.risk import Reason


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX = Fraction(10**12)
_MAX_AGE = timedelta(seconds=60)
_SCALE = 8
_FACTOR = 10**_SCALE


class SizingStatus(Enum):
    SIZED_FIXTURE = "sized_fixture"
    NO_FEASIBLE_SIZE = "no_feasible_size"
    UNQUALIFIED = "unqualified"


class SizingReason(Enum):
    UNSUPPORTED_PRODUCT = "unsupported_product"
    SCOPE_OR_INSTRUMENT_MISMATCH = "scope_or_instrument_mismatch"
    PIN_MISMATCH = "pin_mismatch"
    STALE_EVIDENCE = "stale_evidence"
    INCONSISTENT_EVIDENCE = "inconsistent_evidence"
    PRICE_LATTICE = "price_lattice"
    RISK_VETO = "risk_veto"
    NO_FEASIBLE_LOT = "no_feasible_lot"
    VENUE_MINIMUM = "venue_minimum"


class SizingConstraint(Enum):
    REQUESTED_MAX = "requested_max"
    VENUE_MAX = "venue_max"
    GROUP_NOTIONAL = "group_notional"
    GROUP_PLANNED_LOSS = "group_planned_loss"
    AGGREGATE_RISK = "aggregate_risk"
    CORRELATED_RISK = "correlated_risk"
    PORTFOLIO_GROSS = "portfolio_gross"
    AVAILABLE_CASH = "available_cash"
    CAPITAL_COMMITMENT = "capital_commitment"
    COST_DOMAIN = "cost_domain"


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid synthetic sizing identity")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 is required")


def _scope_wire(value: Scope) -> dict[str, str]:
    return {"sleeve": value.sleeve, "environment": value.environment.value}


@dataclass(frozen=True, slots=True)
class SizingCostModel:
    """Synthetic cost bounds: both fee buffers use maximum entry notional.

    The exit fee is conservatively budgeted at the maximum modeled entry
    notional, not the lower adverse stop notional. Fixed and per-base buffers
    represent other prospective costs. Each fee rounds up independently,
    then total costs round up to the eight-place cash commitment contract.
    """

    entry_fee_bps: int
    exit_fee_bps: int
    fixed_cost_aud: Decimal
    per_base_cost_aud: Decimal

    def __post_init__(self) -> None:
        for rate in (self.entry_fee_bps, self.exit_fee_bps):
            if type(rate) is not int or not 0 <= rate <= 10000:
                raise ValueError("Fee bounds must be whole basis points between 0 and 10000")
        validate_decimal(self.fixed_cost_aud)
        validate_decimal(self.per_base_cost_aud)
        if not any((self.entry_fee_bps, self.exit_fee_bps, self.fixed_cost_aud,
                    self.per_base_cost_aud)):
            raise ValueError("An explicit positive prospective cost bound is required")


@dataclass(frozen=True, slots=True)
class SizingRequest:
    """Hypothetical maximum quantity and immutable strategy/price assumptions."""

    schema_version: int
    scope: Scope
    proposal_id: str
    order_id: str
    position_group_id: str
    venue: str
    symbol: str
    form: InstrumentForm
    requested_max_quantity: Decimal
    entry_bound_aud: Decimal
    strategy_stop_aud: Decimal
    adverse_stop_fill_aud: Decimal
    costs: SizingCostModel
    win_probability: Decimal
    observed_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported sizing schema version")
        if type(self.scope) is not Scope or self.scope.environment is not Environment.PAPER:
            raise ValueError("Only explicit paper sizing scope is supported")
        for identity in (self.proposal_id, self.order_id, self.position_group_id, self.venue):
            _identity(identity)
        if not self.venue.startswith("fixture-") or self.venue == "fixture-":
            raise ValueError("Sizing venue must be in the synthetic fixture namespace")
        if type(self.symbol) is not str or _SYMBOL.fullmatch(self.symbol) is None or self.symbol == "AUD/AUD":
            raise ValueError("Only distinct base assets quoted in AUD are supported")
        if type(self.form) is not InstrumentForm or type(self.costs) is not SizingCostModel:
            raise TypeError("Explicit product form and synthetic cost bounds required")
        for value in (self.requested_max_quantity, self.entry_bound_aud, self.strategy_stop_aud):
            validate_decimal(value, positive=True)
        validate_decimal(self.adverse_stop_fill_aud)
        if not self.adverse_stop_fill_aud <= self.strategy_stop_aud < self.entry_bound_aud:
            raise ValueError("Adverse stop fill must not improve the original long strategy stop")
        validate_decimal(self.win_probability)
        if self.win_probability > 1:
            raise ValueError("Model probability input must be in [0,1]")
        observed, expiry = utc_time(self.observed_at), utc_time(self.expires_at)
        if expiry <= observed:
            raise ValueError("Sizing request expiry must follow observation")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expiry)

    @property
    def sha256(self) -> str:
        body = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is Scope:
                value = _scope_wire(value)
            elif type(value) is InstrumentForm:
                value = value.value
            elif type(value) is SizingCostModel:
                value = {item.name: getattr(value, item.name) for item in fields(value)}
            body[field.name] = value
        return canonical_hash({"kind": "paper_sizing_request", **body})


@dataclass(frozen=True, slots=True)
class SizingResult:
    """Non-binding fixture cap and proof of the first excluded next lot."""

    status: SizingStatus
    reasons: tuple[SizingReason, ...]
    next_lot_constraints: tuple[SizingConstraint, ...]
    request_sha256: str
    context_sha256: str
    authorized_equity_aud: Decimal | None
    strategy_stop_aud: Decimal
    modeled_entry_price_aud: Decimal | None
    modeled_adverse_stop_aud: Decimal | None
    quantity_base: Decimal | None
    entry_fee_aud: Decimal | None
    exit_fee_buffer_aud: Decimal | None
    cost_buffer_aud: Decimal | None
    notional_aud: Decimal | None
    planned_loss_aud: Decimal | None
    cash_commitment_aud: Decimal | None
    search_iterations: int

    @property
    def actionable(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        body = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is Decimal:
                value = format(value, "f")
            elif type(value) is SizingStatus:
                value = value.value
            elif type(value) is tuple:
                value = [item.value for item in value]
            body[field.name] = value
        return canonical_hash({"schema_version": 1, "kind": "paper_sizing_result", **body})


@dataclass(frozen=True, slots=True)
class _Amounts:
    notional: Fraction
    entry_fee: Fraction
    exit_fee: Fraction
    cost: Fraction
    loss: Fraction
    commitment: Fraction


def _ceil(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def _ceil_cash(value: Fraction) -> Fraction:
    return Fraction(_ceil(value * _FACTOR), _FACTOR)


def _exact_decimal(value: Fraction, scale: int = _SCALE) -> Decimal:
    factor = 10**scale
    scaled = value * factor
    if scaled.denominator != 1 or scaled < 0:
        raise ValueError("Exact sizing result outside supported nonnegative scale")
    whole, fractional = divmod(scaled.numerator, factor)
    return Decimal(f"{whole}.{fractional:0{scale}d}")


def _amounts(quantity: Fraction, entry: Fraction, adverse: Fraction,
             costs: SizingCostModel) -> _Amounts:
    notional = quantity * entry
    entry_fee = _ceil_cash(notional * costs.entry_fee_bps / 10000)
    exit_fee = _ceil_cash(notional * costs.exit_fee_bps / 10000)
    cost = _ceil_cash(entry_fee + exit_fee + Fraction(costs.fixed_cost_aud)
                      + quantity * Fraction(costs.per_base_cost_aud))
    return _Amounts(notional, entry_fee, exit_fee, cost,
                    quantity * (entry - adverse) + cost, notional + cost)


def _fresh(stamp: datetime, checked: datetime) -> bool:
    return timedelta(0) <= checked - stamp <= _MAX_AGE


def size_paper_position(
    request: SizingRequest, *, mandate: Mandate,
    snapshot_evidence: PaperRiskSnapshotEvidence, exposure_evidence: ExposureEvidence,
    instrument: SpotInstrument, expected_snapshot_digest: str,
    expected_exposure_digest: str, expected_instrument_digest: str,
    instrument_observed_at: datetime, now: datetime,
) -> SizingResult:
    """Find the largest exact lot satisfying all known fixture upper bounds.

    The one-lot exposure probe validates existing linked groups, portfolio and
    correlations using the existing independent checker. For a feasible probe,
    subtract its exact incremental amounts to recover existing headroom.
    Nonnegative costs make feasibility monotone in the number of lots; integer
    bisection is bounded by the domain's maximum quantity and minimum lot.
    Venue minimums are checked only at the maximum feasible quantity, avoiding
    a non-monotone search or rounding a below-minimum result upward. The result
    is independently rechecked against the fixed-quantity risk/exposure layer.
    """
    if (type(request) is not SizingRequest or type(mandate) is not Mandate
            or type(snapshot_evidence) is not PaperRiskSnapshotEvidence
            or type(exposure_evidence) is not ExposureEvidence or type(instrument) is not SpotInstrument):
        raise TypeError("Validated synthetic sizing domain objects required")
    for digest in (expected_snapshot_digest, expected_exposure_digest, expected_instrument_digest):
        _digest(digest)
    observed = utc_time(instrument_observed_at)
    checked = utc_time(now)
    snapshot_hash, exposure_hash = snapshot_evidence.sha256, exposure_evidence.sha256
    instrument_hash = canonical_hash(instrument.to_dict())
    request_hash = request.sha256
    context = canonical_hash({
        "request_sha256": request_hash, "snapshot_sha256": snapshot_hash,
        "exposure_sha256": exposure_hash, "instrument_sha256": instrument_hash,
        "expected_snapshot_sha256": expected_snapshot_digest,
        "expected_exposure_sha256": expected_exposure_digest,
        "expected_instrument_sha256": expected_instrument_digest,
        "mandate": {field.name: getattr(mandate, field.name) for field in fields(mandate)},
        "instrument_observed_at": observed, "checked_at": checked,
        "policy": "paper-fixture-sizing-v1",
    })
    equity = entry_decimal = adverse_decimal = None
    iterations = 0

    def receipt(status: SizingStatus, reasons: tuple[SizingReason, ...] = (),
                constraints: tuple[SizingConstraint, ...] = (),
                quantity: Fraction | None = None, amounts: _Amounts | None = None) -> SizingResult:
        return SizingResult(
            status, reasons, constraints, request_hash, context, equity,
            request.strategy_stop_aud, entry_decimal, adverse_decimal,
            _exact_decimal(quantity) if quantity is not None else None,
            _exact_decimal(amounts.entry_fee) if amounts is not None else None,
            _exact_decimal(amounts.exit_fee) if amounts is not None else None,
            _exact_decimal(amounts.cost) if amounts is not None else None,
            _exact_decimal(amounts.notional, 16) if amounts is not None else None,
            _exact_decimal(amounts.loss, 16) if amounts is not None else None,
            _exact_decimal(amounts.commitment, 16) if amounts is not None else None,
            iterations,
        )

    def unqualified(reason: SizingReason) -> SizingResult:
        return receipt(SizingStatus.UNQUALIFIED, (reason,))

    if request.form is not InstrumentForm.LINEAR_SPOT:
        return unqualified(SizingReason.UNSUPPORTED_PRODUCT)
    if (snapshot_evidence.scope != request.scope or exposure_evidence.scope != request.scope
            or instrument.venue != request.venue or instrument.symbol != request.symbol):
        return unqualified(SizingReason.SCOPE_OR_INSTRUMENT_MISMATCH)
    if not all(hmac.compare_digest(actual, expected) for actual, expected in (
        (snapshot_hash, expected_snapshot_digest), (exposure_hash, expected_exposure_digest),
        (instrument_hash, expected_instrument_digest),
    )):
        return unqualified(SizingReason.PIN_MISMATCH)
    if (not _fresh(observed, checked) or not _fresh(request.observed_at, checked)
            or checked >= request.expires_at
            or not _fresh(snapshot_evidence.observed_at, checked)):
        return unqualified(SizingReason.STALE_EVIDENCE)
    if request.win_probability < mandate.min_win_probability:
        return unqualified(SizingReason.RISK_VETO)

    try:
        state = reconcile_snapshot(snapshot_evidence, expected_scope=request.scope,
                                   expected_revision=snapshot_evidence.revision,
                                   expected_digest=expected_snapshot_digest, now=checked)
    except ValueError:
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)
    equity = min(state.equity_aud, mandate.capital_aud)

    tick, lot = Fraction(instrument.tick_size), Fraction(instrument.lot_size)
    entry = _ceil(Fraction(request.entry_bound_aud) / tick) * tick
    adverse = (Fraction(request.adverse_stop_fill_aud) // tick) * tick
    if not 0 < adverse < entry <= _MAX:
        return unqualified(SizingReason.PRICE_LATTICE)
    entry_decimal, adverse_decimal = _exact_decimal(entry), _exact_decimal(adverse)
    requested_max = Fraction(request.requested_max_quantity)
    venue_max = Fraction(instrument.max_quantity)
    max_lots = min(requested_max, venue_max) // lot
    if max_lots < 1:
        return receipt(SizingStatus.NO_FEASIBLE_SIZE, (SizingReason.NO_FEASIBLE_LOT,))

    def evaluate_quantity(quantity: Fraction, amounts: _Amounts):
        proposal = SpotProposal(
            request.proposal_id, request.position_group_id, request.scope, request.symbol,
            _exact_decimal(quantity), entry_decimal, adverse_decimal,
            _exact_decimal(amounts.cost), request.win_probability,
            request.observed_at, request.expires_at,
        )
        return assess_exposure(
            mandate, snapshot_evidence, exposure_evidence, proposal,
            candidate_venue=request.venue, candidate_order_id=request.order_id,
            expected_scope=request.scope, expected_revision=snapshot_evidence.revision,
            expected_snapshot_digest=expected_snapshot_digest,
            expected_exposure_digest=expected_exposure_digest, now=checked,
        )

    probe_amounts = _amounts(lot, entry, adverse, request.costs)
    if probe_amounts.cost > _MAX:
        return receipt(SizingStatus.NO_FEASIBLE_SIZE, (SizingReason.NO_FEASIBLE_LOT,),
                       (SizingConstraint.COST_DOMAIN,))
    try:
        probe = evaluate_quantity(lot, probe_amounts)
    except ValueError:
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)
    static_vetoes = {Reason.ENVIRONMENT_DISABLED, Reason.SCOPE_MISMATCH, Reason.UNRECONCILED,
                     Reason.UNKNOWN_COMMITMENTS, Reason.STALE_SNAPSHOT, Reason.STALE_PROPOSAL,
                     Reason.CLOCK_REGRESSION, Reason.PROBABILITY_LIMIT}
    if static_vetoes.intersection(probe.base_risk.reasons):
        return unqualified(SizingReason.RISK_VETO)

    existing_group_notional = Fraction(probe.linked_notional_aud) - probe_amounts.notional
    existing_group_loss = Fraction(probe.linked_planned_loss_aud) - probe_amounts.loss
    existing_aggregate_loss = Fraction(probe.aggregate_planned_loss_aud) - probe_amounts.loss
    existing_correlated_loss = Fraction(probe.correlation_bucket_loss_aud) - probe_amounts.loss
    existing_gross = Fraction(probe.gross_notional_aud) - probe_amounts.notional
    if (min(existing_group_notional, existing_group_loss, existing_aggregate_loss,
            existing_correlated_loss, existing_gross) < 0
            or existing_aggregate_loss != Fraction(state.open_planned_risk_aud)):
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)
    authorized = Fraction(equity)
    group_notional_cap = authorized * min(Fraction(mandate.max_notional_pct), 10) / 100
    group_loss_cap = authorized * min(Fraction(mandate.max_loss_pct), 1) / 100

    def violations(quantity: Fraction) -> tuple[SizingConstraint, ...]:
        amounts = _amounts(quantity, entry, adverse, request.costs)
        checks = (
            (quantity > requested_max, SizingConstraint.REQUESTED_MAX),
            (quantity > venue_max, SizingConstraint.VENUE_MAX),
            (existing_group_notional + amounts.notional > group_notional_cap,
             SizingConstraint.GROUP_NOTIONAL),
            (existing_group_loss + amounts.loss > group_loss_cap,
             SizingConstraint.GROUP_PLANNED_LOSS),
            (existing_aggregate_loss + amounts.loss > authorized * Fraction(3, 100),
             SizingConstraint.AGGREGATE_RISK),
            (existing_correlated_loss + amounts.loss > authorized * Fraction(2, 100),
             SizingConstraint.CORRELATED_RISK),
            (existing_gross + amounts.notional > authorized, SizingConstraint.PORTFOLIO_GROSS),
            (amounts.commitment > Fraction(state.available_cash_aud), SizingConstraint.AVAILABLE_CASH),
            (Fraction(state.committed_capital_aud) + amounts.commitment > authorized,
             SizingConstraint.CAPITAL_COMMITMENT),
            (amounts.cost > _MAX, SizingConstraint.COST_DOMAIN),
        )
        return tuple(reason for denied, reason in checks if denied)

    first_constraints = violations(lot)
    if not probe.allowed:
        # The checker also rejects unrelated pre-existing group/bucket breaches.
        # A larger candidate cannot make any of these nonnegative bounds smaller.
        return receipt(SizingStatus.NO_FEASIBLE_SIZE, (SizingReason.NO_FEASIBLE_LOT,),
                       first_constraints)
    if first_constraints:
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)

    low, high = 1, max_lots
    while low < high:
        iterations += 1
        middle = (low + high + 1) // 2
        if violations(middle * lot):
            high = middle - 1
        else:
            low = middle
    quantity = low * lot
    amounts = _amounts(quantity, entry, adverse, request.costs)
    quantity_decimal = _exact_decimal(quantity)
    try:
        instrument.validate_price_quantity(entry_decimal, quantity_decimal)
        instrument.validate_price_quantity(adverse_decimal, quantity_decimal)
    except ValueError:
        return receipt(SizingStatus.NO_FEASIBLE_SIZE, (SizingReason.VENUE_MINIMUM,),
                       violations((low + 1) * lot))
    try:
        final = evaluate_quantity(quantity, amounts)
    except ValueError:
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)
    next_constraints = violations((low + 1) * lot)
    if (not final.allowed or not next_constraints
            or Fraction(final.base_risk.notional_aud) != amounts.notional
            or Fraction(final.base_risk.planned_loss_aud) != amounts.loss
            or Fraction(final.base_risk.cash_commitment_aud) != amounts.commitment):
        return unqualified(SizingReason.INCONSISTENT_EVIDENCE)
    return receipt(SizingStatus.SIZED_FIXTURE, constraints=next_constraints,
                   quantity=quantity, amounts=amounts)

"""Independent exact long-spot synthetic portfolio exposure assessment.

This is a WP36/WP38 fixture reference, not account authority, a correlation
model, a valuation engine, or an authorization/dispatch path. All existing
positions and pending orders must reconcile to the pinned snapshot. Explicit
upper marks and correlation assignments are caller-supplied evidence; no
external data or derivatives assumptions enter this assessment.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, SpotProposal, utc_time, validate_decimal
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence, reconcile_snapshot
from ai_quant.risk import PaperDecision, evaluate_paper


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX = Decimal("1000000000000")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_MAX_ROWS = 10000
_MAX_AGE = timedelta(seconds=60)
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
# Independent fixture ceilings from the roadmap; not individualized trading advice.
_MAX_GROUP_NOTIONAL_PCT = Decimal(10)
_MAX_GROUP_LOSS_PCT = Decimal(1)
_MAX_AGGREGATE_LOSS_PCT = Decimal(3)
_MAX_CORRELATED_LOSS_PCT = Decimal(2)


class ExposureVerificationError(ValueError):
    """Complete, current, reconciled exposure evidence was not established."""


class ExposureReason(Enum):
    GROUP_NOTIONAL_LIMIT = "group_notional_limit"
    GROUP_LOSS_LIMIT = "group_loss_limit"
    AGGREGATE_RISK_LIMIT = "aggregate_risk_limit"
    CORRELATED_RISK_LIMIT = "correlated_risk_limit"
    PORTFOLIO_GROSS_LIMIT = "portfolio_gross_limit"


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid exposure identity")


def _symbol(value: str) -> None:
    if type(value) is not str or _SYMBOL.fullmatch(value) is None or value == "AUD/AUD":
        raise ValueError("Only distinct synthetic AUD spot assets are supported")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An exact lowercase SHA-256 digest is required")


def _revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("A positive bounded evidence revision is required")


def _header(scope: Scope, revision: int, observed_at: datetime) -> datetime:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Explicit paper exposure scope required")
    _revision(revision)
    return utc_time(observed_at)


def _amount(value: Decimal, *, positive: bool = False) -> None:
    if type(value) is not Decimal:
        raise TypeError("Exact exposure amounts must be Decimal")
    if (not value.is_finite() or value.is_signed() or value > _MAX
            or not -16 <= value.as_tuple().exponent <= 12
            or (positive and value <= _ZERO)):
        raise ValueError("Exposure amount outside exact fixture bounds")


@dataclass(frozen=True, slots=True)
class PendingExposure:
    """Remaining unfilled order at a maximum fill price and explicit costs."""

    scope: Scope
    revision: int
    observed_at: datetime
    order_id: str
    venue: str
    symbol: str
    position_group_id: str
    quantity: Decimal
    max_fill_price_aud: Decimal
    stop_price_aud: Decimal
    cost_buffer_aud: Decimal
    evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        for identity in (self.order_id, self.venue, self.position_group_id):
            _identity(identity)
        _symbol(self.symbol)
        for value in (self.quantity, self.max_fill_price_aud, self.stop_price_aud,
                      self.cost_buffer_aud):
            validate_decimal(value, positive=True)
        if self.stop_price_aud >= self.max_fill_price_aud:
            raise ValueError("Long spot stop must be below maximum fill price")
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class HeldExposure:
    """One settled acquisition with an explicitly supplied conservative upper mark.

    Principal is exclusive of already-paid fees. Remaining planned risk is
    supplied independently; it is not inferred from the acquisition stop or
    a guessed market price. The upper mark is separate from an equity haircut.
    """

    scope: Scope
    revision: int
    observed_at: datetime
    order_id: str
    venue: str
    symbol: str
    position_group_id: str
    quantity: Decimal
    acquisition_principal_aud: Decimal
    upper_mark_price_aud: Decimal
    planned_loss_aud: Decimal
    mark_observed_at: datetime
    position_evidence_sha256: str
    mark_evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        for identity in (self.order_id, self.venue, self.position_group_id):
            _identity(identity)
        _symbol(self.symbol)
        validate_decimal(self.quantity, positive=True)
        validate_decimal(self.upper_mark_price_aud)
        _amount(self.acquisition_principal_aud, positive=True)
        _amount(self.planned_loss_aud, positive=True)
        object.__setattr__(self, "mark_observed_at", utc_time(self.mark_observed_at))
        _digest(self.position_evidence_sha256)
        _digest(self.mark_evidence_sha256)


@dataclass(frozen=True, slots=True)
class CorrelationAssignment:
    """Explicit fixture cluster assignment; no estimated correlation is implied."""

    scope: Scope
    revision: int
    observed_at: datetime
    symbol: str
    bucket_id: str
    evidence_sha256: str
    verified: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        _symbol(self.symbol)
        _identity(self.bucket_id)
        _digest(self.evidence_sha256)
        if type(self.verified) is not bool:
            raise TypeError("Explicit correlation verification status required")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _row_wire(row: PendingExposure | HeldExposure | CorrelationAssignment) -> dict:
    result = {}
    for field in fields(row):
        value = getattr(row, field.name)
        if type(value) is Decimal:
            value = format(value, "f")
        elif type(value) is Scope:
            value = _scope_wire(value)
        result[field.name] = value
    return result


@dataclass(frozen=True, slots=True)
class ExposureEvidence:
    """A frozen supplemental exposure observation pinned to a snapshot revision."""

    schema_version: int
    scope: Scope
    revision: int
    observed_at: datetime
    snapshot_sha256: str
    pending: tuple[PendingExposure, ...]
    held: tuple[HeldExposure, ...]
    correlations: tuple[CorrelationAssignment, ...]

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported exposure schema version")
        object.__setattr__(self, "observed_at", _header(self.scope, self.revision, self.observed_at))
        _digest(self.snapshot_sha256)
        for rows, kind in ((self.pending, PendingExposure), (self.held, HeldExposure),
                           (self.correlations, CorrelationAssignment)):
            if (type(rows) is not tuple or len(rows) > _MAX_ROWS
                    or any(type(row) is not kind for row in rows)):
                raise ValueError("Exposure evidence must be a bounded immutable tuple of exact rows")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "paper_exposure",
            "scope": _scope_wire(self.scope), "revision": self.revision,
            "observed_at": self.observed_at, "snapshot_sha256": self.snapshot_sha256,
            "pending": [_row_wire(row) for row in self.pending],
            "held": [_row_wire(row) for row in self.held],
            "correlations": [_row_wire(row) for row in self.correlations],
        })


@dataclass(frozen=True, slots=True)
class ExposureDecision:
    """Independent fixture risk result, not a reservation or approval."""

    scope: Scope
    revision: int
    candidate_venue: str
    candidate_order_id: str
    base_risk: PaperDecision
    reasons: tuple[ExposureReason, ...]
    authorized_equity_aud: Decimal
    gross_notional_aud: Decimal
    linked_notional_aud: Decimal
    linked_planned_loss_aud: Decimal
    aggregate_planned_loss_aud: Decimal
    correlation_bucket_id: str
    correlation_bucket_loss_aud: Decimal

    @property
    def allowed(self) -> bool:
        return self.base_risk.allowed and not self.reasons

    @property
    def net_notional_aud(self) -> Decimal:
        """Long-only gross and net exposure are equal; no hedge offsets exist."""
        return self.gross_notional_aud


@dataclass(frozen=True, slots=True)
class _Exposure:
    symbol: str
    group: str
    notional: Decimal
    loss: Decimal


def _ordered_map(rows: tuple, field: str) -> dict:
    keys = tuple(getattr(row, field) for row in rows)
    if keys != tuple(sorted(set(keys))):
        raise ExposureVerificationError("Exposure identities must be unique and sorted")
    return dict(zip(keys, rows, strict=True))


def _fresh(value: datetime, observed_at: datetime, checked: datetime) -> bool:
    return value <= observed_at and timedelta(0) <= checked - value <= _MAX_AGE


def _reconcile_rows(snapshot: PaperRiskSnapshotEvidence, evidence: ExposureEvidence,
                    checked: datetime) -> list[_Exposure]:
    pending = _ordered_map(evidence.pending, "order_id")
    held = _ordered_map(evidence.held, "order_id")
    if set(pending).intersection(held):
        raise ExposureVerificationError("Pending and held acquisition identities overlap")
    for row in evidence.pending + evidence.held:
        if (row.scope != snapshot.scope or row.revision != snapshot.revision
                or row.observed_at != snapshot.observed_at):
            raise ExposureVerificationError("Exposure row scope, revision or observation mismatch")
    if set(pending) != {row.order_id for row in snapshot.commitments}:
        raise ExposureVerificationError("Pending exposure identities differ from reconciled reserves")
    expected_held = {order_id for position in snapshot.positions for order_id in position.order_ids}
    if set(held) != expected_held:
        raise ExposureVerificationError("Held exposure identities differ from reconciled acquisitions")
    exposures = []
    for commitment in snapshot.commitments:
        row = pending[commitment.order_id]
        notional = row.quantity * row.max_fill_price_aud
        loss = row.quantity * (row.max_fill_price_aud - row.stop_price_aud) + row.cost_buffer_aud
        if (row.symbol != commitment.symbol or row.position_group_id != commitment.position_group_id
                or row.evidence_sha256 != commitment.evidence_sha256
                or notional + row.cost_buffer_aud != commitment.remaining_cash_aud
                or loss != commitment.planned_loss_aud):
            raise ExposureVerificationError("Pending exposure does not reconcile to its reserve")
        exposures.append(_Exposure(row.symbol, row.position_group_id, notional, loss))
    for position in snapshot.positions:
        quantity = principal = marked = planned_loss = _ZERO
        for order_id in position.order_ids:
            row = held[order_id]
            if (row.symbol != position.symbol
                    or row.position_evidence_sha256 != position.position_evidence_sha256
                    or not _fresh(row.mark_observed_at, snapshot.observed_at, checked)):
                raise ExposureVerificationError("Held identity or upper valuation evidence mismatch")
            upper = row.quantity * row.upper_mark_price_aud
            quantity += row.quantity
            principal += row.acquisition_principal_aud
            marked += upper
            planned_loss += row.planned_loss_aud
            exposures.append(_Exposure(row.symbol, row.position_group_id,
                                       max(upper, row.acquisition_principal_aud), row.planned_loss_aud))
        if (quantity != position.quantity or principal != position.principal_cost_aud
                or marked < position.conservative_value_aud
                or planned_loss != position.planned_loss_aud):
            raise ExposureVerificationError("Held exposure does not reconcile to scoped positions")
    return exposures


def _group_totals(rows: list[_Exposure]) -> tuple[list[tuple[Decimal, Decimal]], tuple[Decimal, Decimal]]:
    """Union linked symbol/group components across venues; never count twice."""
    parents = list(range(len(rows)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    symbols: dict[str, int] = {}
    groups: dict[str, int] = {}
    for index, row in enumerate(rows):
        for mapping, key in ((symbols, row.symbol), (groups, row.group)):
            if key in mapping:
                parents[find(index)] = find(mapping[key])
            else:
                mapping[key] = index
    totals: dict[int, tuple[Decimal, Decimal]] = {}
    for index, row in enumerate(rows):
        root = find(index)
        notional, loss = totals.get(root, (_ZERO, _ZERO))
        totals[root] = notional + row.notional, loss + row.loss
    return list(totals.values()), totals[find(len(rows) - 1)]


def assess_exposure(mandate: Mandate, snapshot_evidence: PaperRiskSnapshotEvidence,
                    exposure_evidence: ExposureEvidence, proposal: SpotProposal, *,
                    candidate_venue: str, candidate_order_id: str, expected_scope: Scope,
                    expected_revision: int, expected_snapshot_digest: str,
                    expected_exposure_digest: str, now: datetime) -> ExposureDecision:
    """Reconcile and evaluate one hypothetical additional long-spot exposure.

    Existing positions use max(acquisition principal, explicit upper mark);
    pending orders use full maximum fill notional, excluding already separate
    cost buffers. All notionals are gross long amounts, never netted. Linked
    groups include transitive symbol or group matches across venues. Every
    group and correlation cluster must meet fixture limits after admission.
    The total gross long exposure may not exceed authorized equity.

    This checks the supplied coherent snapshot, not exchange eligibility or
    instrument lattice constraints. The supplemental pin binds venue and group
    identities not separately carried by aggregated held-position observations;
    their provenance must be independently verified. Independent candidate, authoritative
    reservation and current local approval checks remain required.
    """
    if (type(mandate) is not Mandate or type(proposal) is not SpotProposal
            or type(exposure_evidence) is not ExposureEvidence):
        raise TypeError("Validated mandate, proposal and exposure evidence required")
    _identity(candidate_venue)
    _identity(candidate_order_id)
    _digest(expected_exposure_digest)
    checked = utc_time(now)
    state = reconcile_snapshot(snapshot_evidence, expected_scope=expected_scope,
                               expected_revision=expected_revision,
                               expected_digest=expected_snapshot_digest, now=checked)
    evidence = exposure_evidence
    if (proposal.scope != expected_scope or evidence.scope != expected_scope
            or evidence.revision != expected_revision
            or evidence.observed_at != snapshot_evidence.observed_at
            or not hmac.compare_digest(evidence.snapshot_sha256, expected_snapshot_digest)
            or not hmac.compare_digest(evidence.sha256, expected_exposure_digest)):
        raise ExposureVerificationError("Exposure scope, revision or evidence digest mismatch")
    if any(row.order_id == candidate_order_id for row in evidence.pending + evidence.held):
        raise ExposureVerificationError("Candidate order identity already exists")
    base_risk = evaluate_paper(mandate, state, proposal, checked)

    with localcontext(_CONTEXT):
        rows = _reconcile_rows(snapshot_evidence, evidence, checked)
        rows.append(_Exposure(proposal.symbol, proposal.position_group_id,
                              base_risk.notional_aud, base_risk.planned_loss_aud))
        correlations = _ordered_map(evidence.correlations, "symbol")
        if set(correlations) != {row.symbol for row in rows}:
            raise ExposureVerificationError("Explicit correlation coverage is incomplete or mismatched")
        for assignment in evidence.correlations:
            if (not assignment.verified or assignment.scope != expected_scope
                    or assignment.revision != expected_revision
                    or not _fresh(assignment.observed_at, evidence.observed_at, checked)):
                raise ExposureVerificationError("Correlation assignment is unknown, stale or mismatched")
        gross = sum((row.notional for row in rows), _ZERO)
        aggregate = sum((row.loss for row in rows), _ZERO)
        if aggregate != state.open_planned_risk_aud + base_risk.planned_loss_aud:
            raise ExposureVerificationError("Aggregate risk differs from reconciled snapshot")
        equity = min(state.equity_aud, mandate.capital_aud)
        group_notional_limit = equity * min(mandate.max_notional_pct, _MAX_GROUP_NOTIONAL_PCT) / _HUNDRED
        group_loss_limit = equity * min(mandate.max_loss_pct, _MAX_GROUP_LOSS_PCT) / _HUNDRED
        aggregate_limit = equity * _MAX_AGGREGATE_LOSS_PCT / _HUNDRED
        correlated_limit = equity * _MAX_CORRELATED_LOSS_PCT / _HUNDRED
        groups, linked = _group_totals(rows)
        buckets: dict[str, Decimal] = {}
        for row in rows:
            bucket = correlations[row.symbol].bucket_id
            buckets[bucket] = buckets.get(bucket, _ZERO) + row.loss
        candidate_bucket = correlations[proposal.symbol].bucket_id
        reasons = []
        if any(notional > group_notional_limit for notional, _ in groups):
            reasons.append(ExposureReason.GROUP_NOTIONAL_LIMIT)
        if any(loss > group_loss_limit for _, loss in groups):
            reasons.append(ExposureReason.GROUP_LOSS_LIMIT)
        if aggregate > aggregate_limit:
            reasons.append(ExposureReason.AGGREGATE_RISK_LIMIT)
        if any(loss > correlated_limit for loss in buckets.values()):
            reasons.append(ExposureReason.CORRELATED_RISK_LIMIT)
        if gross > equity:
            reasons.append(ExposureReason.PORTFOLIO_GROSS_LIMIT)
        return ExposureDecision(expected_scope, expected_revision, candidate_venue,
                                candidate_order_id, base_risk, tuple(reasons), equity, gross,
                                linked[0], linked[1], aggregate, candidate_bucket,
                                buckets[candidate_bucket])

"""Exact reconciled snapshot evidence for synthetic paper risk fixtures.

This is a pure verification contract, not a balance authority, valuation
engine, settlement reader or reservation service. The caller must obtain
a coherent current revision and expected digest independently. The fixture
supports terminal long-spot acquisitions and unfilled pending reservations;
unresolved partial settlement, unknown liabilities and inconsistent evidence
fail closed. No external account, market or order routes exist here.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, FinancialSnapshot, Scope, utc_time, validate_decimal


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_MAX_REVISION = 2**63 - 1
_MAX_AMOUNT = Decimal("1000000000000")
_SCALE = 16
_BRIDGE_SCALE = 8
_BRIDGE_FACTOR = 10**(_SCALE - _BRIDGE_SCALE)
_MAX_ROWS = 1000
_MAX_ORDER_IDS = 10000
_MAX_AGE = timedelta(seconds=60)


class SnapshotVerificationError(ValueError):
    """An exact, current, coherent fixture snapshot could not be established."""


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid paper snapshot identifier")


def _symbol(value: str) -> None:
    if type(value) is not str or _SYMBOL.fullmatch(value) is None or value == "AUD/AUD":
        raise ValueError("Only distinct base assets quoted in AUD are supported")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("A lowercase SHA-256 evidence digest is required")


def _revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_REVISION:
        raise ValueError("A positive bounded revision is required")


def _amount(value: Decimal, *, positive: bool = False) -> None:
    if type(value) is not Decimal:
        raise TypeError("Exact Decimal accounting amounts are required")
    if (not value.is_finite() or value.is_signed() or value > _MAX_AMOUNT
            or not -_SCALE <= value.as_tuple().exponent <= 12
            or (positive and value <= 0)):
        raise ValueError("Accounting amount outside the exact fixture bounds")


def _units(value: Decimal) -> int:
    """Convert a validated amount to integer 10^-16 AUD units, exactly."""
    _amount(value)
    parts = value.as_tuple()
    coefficient = 0
    for digit in parts.digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10**(parts.exponent + _SCALE)


def _bridge_amount(units: int) -> Decimal:
    """Reject rather than round amounts outside FinancialSnapshot's contract."""
    if units < 0 or units % _BRIDGE_FACTOR:
        raise SnapshotVerificationError("Exact accounting result cannot fit eight decimal places")
    scaled = units // _BRIDGE_FACTOR
    whole, fractional = divmod(scaled, 10**_BRIDGE_SCALE)
    value = Decimal(f"{whole}.{fractional:08d}")
    try:
        return validate_decimal(value)
    except ValueError as error:
        raise SnapshotVerificationError("Accounting result exceeds snapshot bounds") from error


def _validate_header(scope: Scope, revision: int, observed_at: datetime) -> datetime:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("An explicit paper fixture scope is required")
    _revision(revision)
    return utc_time(observed_at)


@dataclass(frozen=True, slots=True)
class BalanceEvidence:
    """Independent ledger totals for one immutable revision.

    Gross cash has already deducted settled acquisitions and their paid fees.
    Available cash before liabilities has already deducted pending reservations.
    Outstanding liabilities means unpaid amounts not already included in those
    reservations or settled spend; each must be accounted for exactly once.
    """

    scope: Scope
    revision: int
    observed_at: datetime
    opening_cash_aud: Decimal
    cash_balance_aud: Decimal
    consumed_cash_aud: Decimal
    reserved_cash_aud: Decimal
    available_cash_before_liabilities_aud: Decimal
    outstanding_liabilities_aud: Decimal
    evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at",
                           _validate_header(self.scope, self.revision, self.observed_at))
        for value in (self.opening_cash_aud, self.cash_balance_aud, self.consumed_cash_aud,
                      self.reserved_cash_aud, self.available_cash_before_liabilities_aud,
                      self.outstanding_liabilities_aud):
            _amount(value)
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class PendingCommitment:
    """Unfilled reservation including remaining cost buffers and planned risk."""

    scope: Scope
    revision: int
    observed_at: datetime
    order_id: str
    symbol: str
    position_group_id: str
    remaining_cash_aud: Decimal
    planned_loss_aud: Decimal
    evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at",
                           _validate_header(self.scope, self.revision, self.observed_at))
        _identifier(self.order_id)
        _symbol(self.symbol)
        _identifier(self.position_group_id)
        _amount(self.remaining_cash_aud, positive=True)
        _amount(self.planned_loss_aud, positive=True)
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class PositionObservation:
    """One settled long-spot position and explicitly supplied valuation evidence.

    Principal and paid fees reconcile historical acquisition cost; conservative
    current value is a separate asserted AUD mark, never inferred from cost.
    Planned loss is independently supplied remaining position risk, including
    prospective costs rather than paid acquisition fees.
    """

    scope: Scope
    revision: int
    observed_at: datetime
    symbol: str
    order_ids: tuple[str, ...]
    quantity: Decimal
    principal_cost_aud: Decimal
    paid_fees_aud: Decimal
    conservative_value_aud: Decimal
    planned_loss_aud: Decimal
    valuation_observed_at: datetime
    position_evidence_sha256: str
    valuation_evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at",
                           _validate_header(self.scope, self.revision, self.observed_at))
        _symbol(self.symbol)
        if type(self.order_ids) is not tuple or not 0 < len(self.order_ids) <= _MAX_ORDER_IDS:
            raise ValueError("A bounded immutable tuple of acquisition identities is required")
        for identity in self.order_ids:
            _identifier(identity)
        if self.order_ids != tuple(sorted(set(self.order_ids))):
            raise ValueError("Acquisition identities must be unique and sorted")
        validate_decimal(self.quantity, positive=True)
        _amount(self.principal_cost_aud, positive=True)
        _amount(self.paid_fees_aud)
        _amount(self.conservative_value_aud)
        _amount(self.planned_loss_aud, positive=True)
        object.__setattr__(self, "valuation_observed_at", utc_time(self.valuation_observed_at))
        _digest(self.position_evidence_sha256)
        _digest(self.valuation_evidence_sha256)


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _row_wire(row: BalanceEvidence | PendingCommitment | PositionObservation) -> dict:
    result = {}
    for field in fields(row):
        value = getattr(row, field.name)
        if type(value) is Decimal:
            # The ledger permits exact 16-place products, whereas generic
            # canonical Decimal inputs have an eight-place domain bound.
            value = format(value, "f")
        elif type(value) is Scope:
            value = _scope_wire(value)
        result[field.name] = value
    return result


@dataclass(frozen=True, slots=True)
class PaperRiskSnapshotEvidence:
    """A pinned fixture observation of one complete scoped accounting revision."""

    schema_version: int
    scope: Scope
    revision: int
    observed_at: datetime
    balance: BalanceEvidence
    commitments: tuple[PendingCommitment, ...]
    positions: tuple[PositionObservation, ...]
    reconciled: bool
    unknown_commitments: bool
    unknown_liabilities: bool
    reconciliation_evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported paper snapshot schema version")
        object.__setattr__(self, "observed_at",
                           _validate_header(self.scope, self.revision, self.observed_at))
        if type(self.balance) is not BalanceEvidence:
            raise TypeError("Validated balance evidence is required")
        for rows, kind in ((self.commitments, PendingCommitment),
                           (self.positions, PositionObservation)):
            if (type(rows) is not tuple or len(rows) > _MAX_ROWS
                    or any(type(row) is not kind for row in rows)):
                raise ValueError("A bounded immutable tuple of exact evidence rows is required")
        if sum(len(position.order_ids) for position in self.positions) > _MAX_ORDER_IDS:
            raise ValueError("Aggregate acquisition identity count exceeds fixture bounds")
        if any(type(flag) is not bool for flag in (
                self.reconciled, self.unknown_commitments, self.unknown_liabilities)):
            raise TypeError("Explicit reconciliation and completeness flags are required")
        _digest(self.reconciliation_evidence_sha256)

    @property
    def sha256(self) -> str:
        """Hash all scoped evidence, not proof that an independent source issued it."""
        return canonical_hash({
            "schema_version": self.schema_version,
            "kind": "paper_risk_snapshot",
            "scope": _scope_wire(self.scope),
            "revision": self.revision,
            "observed_at": self.observed_at,
            "balance": _row_wire(self.balance),
            "commitments": [_row_wire(row) for row in self.commitments],
            "positions": [_row_wire(row) for row in self.positions],
            "reconciled": self.reconciled,
            "unknown_commitments": self.unknown_commitments,
            "unknown_liabilities": self.unknown_liabilities,
            "reconciliation_evidence_sha256": self.reconciliation_evidence_sha256,
        })


def reconcile_snapshot(evidence: PaperRiskSnapshotEvidence, *, expected_scope: Scope,
                       expected_revision: int, expected_digest: str,
                       now: datetime) -> FinancialSnapshot:
    """Verify the complete fixture observation and bridge without rounding.

    The opening-cash fixture has only terminal acquisitions and unfilled
    reservations, no sales/deposits/transfers. Equity includes explicit marked
    assets plus gross cash less outstanding liabilities; reservations remain
    cash until consumed. Committed capital is settled cost inclusive of paid
    fees plus remaining reservation cash. Neither paid fees nor reservation
    buffers are subtracted from cash or equity a second time.

    FinancialSnapshot has no per-symbol/group exposure fields: consumers must
    use the evidence separately to enforce existing group exposure limits.
    This result is not authority to create a new financial commitment.
    """
    if type(evidence) is not PaperRiskSnapshotEvidence or type(expected_scope) is not Scope:
        raise TypeError("Validated snapshot evidence and explicit expected scope required")
    _revision(expected_revision)
    _digest(expected_digest)
    checked = utc_time(now)
    if (expected_scope.environment is not Environment.PAPER
            or evidence.scope != expected_scope or evidence.revision != expected_revision
            or not hmac.compare_digest(evidence.sha256, expected_digest)):
        raise SnapshotVerificationError("Snapshot scope, revision or digest mismatch")
    if not timedelta(0) <= checked - evidence.observed_at <= _MAX_AGE:
        raise SnapshotVerificationError("Snapshot is stale or future-dated")
    if not evidence.reconciled or evidence.unknown_commitments or evidence.unknown_liabilities:
        raise SnapshotVerificationError("Reconciliation or liability completeness is unknown")

    rows = (evidence.balance,) + evidence.commitments + evidence.positions
    for row in rows:
        if (row.scope != evidence.scope or row.revision != evidence.revision
                or row.observed_at != evidence.observed_at):
            raise SnapshotVerificationError("Component scope, revision or observation mismatch")

    pending_ids = tuple(row.order_id for row in evidence.commitments)
    position_symbols = tuple(row.symbol for row in evidence.positions)
    if pending_ids != tuple(sorted(set(pending_ids))):
        raise SnapshotVerificationError("Pending identities must be unique and sorted")
    if position_symbols != tuple(sorted(set(position_symbols))):
        raise SnapshotVerificationError("Position symbols must be unique and sorted")
    seen_orders = set(pending_ids)
    for position in evidence.positions:
        if seen_orders.intersection(position.order_ids):
            raise SnapshotVerificationError("Duplicate or unresolved overlapping order evidence")
        seen_orders.update(position.order_ids)
        if (position.valuation_observed_at > evidence.observed_at
                or not timedelta(0) <= checked - position.valuation_observed_at <= _MAX_AGE):
            raise SnapshotVerificationError("Position valuation is stale or future-dated")

    balance = evidence.balance
    opening = _units(balance.opening_cash_aud)
    gross_cash = _units(balance.cash_balance_aud)
    consumed = _units(balance.consumed_cash_aud)
    reserved = _units(balance.reserved_cash_aud)
    free_before_liabilities = _units(balance.available_cash_before_liabilities_aud)
    liabilities = _units(balance.outstanding_liabilities_aud)
    acquired = sum(_units(row.principal_cost_aud) + _units(row.paid_fees_aud)
                   for row in evidence.positions)
    pending = sum(_units(row.remaining_cash_aud) for row in evidence.commitments)
    if (opening - consumed != gross_cash or gross_cash - reserved != free_before_liabilities
            or acquired != consumed or pending != reserved):
        raise SnapshotVerificationError("Exact ledger, reservation and position totals disagree")
    if liabilities > free_before_liabilities:
        raise SnapshotVerificationError("Known unpaid liabilities exceed unreserved cash")
    value = sum(_units(row.conservative_value_aud) for row in evidence.positions)
    planned_risk = sum(_units(row.planned_loss_aud)
                       for row in evidence.positions + evidence.commitments)
    return FinancialSnapshot(
        evidence.scope, _bridge_amount(gross_cash + value - liabilities),
        _bridge_amount(free_before_liabilities - liabilities),
        _bridge_amount(consumed + reserved), _bridge_amount(planned_risk),
        evidence.observed_at, True, False,
    )

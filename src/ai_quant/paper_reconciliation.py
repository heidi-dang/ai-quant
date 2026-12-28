"""Pure bidirectional reconciliation of terminal synthetic acquisitions.

The reference covers one explicitly identified paper sleeve and synthetic
venue, zero initial inventory, known opening AUD cash, and only terminal
buy acquisitions/cancellations. Deposits, withdrawals, sales, unsettled
orders, valuation and P&L are outside this contract. Caller-supplied
observations are independent inputs, not authenticated ledger records.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)
from enum import Enum
from itertools import islice
import re
from uuid import UUID

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.event_wire import parse_event_wire
from ai_quant.paper_positions import PositionEvidence, PositionInput, derive_positions

_ZERO = Decimal(0)
_MAX_AGGREGATE = Decimal("1000000000000000000000000000000")
_MAX_ROWS = 1000
_MAX_AGE = timedelta(seconds=60)
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_VENUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _amount(value: Decimal, *, scale: int = 16) -> None:
    if type(value) is not Decimal:
        raise TypeError("Reconciliation quantities and amounts must be Decimal")
    if (not value.is_finite() or value.is_signed() or value > _MAX_AGGREGATE
            or not -scale <= value.as_tuple().exponent <= 30):
        raise ValueError("Reconciliation amount outside exact supported bounds")


def _uuid(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Canonical non-nil UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Canonical non-nil UUID required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical SHA-256 digest required")


def _symbol(value: str) -> None:
    if type(value) is not str or _SYMBOL.fullmatch(value) is None:
        raise ValueError("Explicit AUD-quoted symbol required")


def _venue(value: str) -> None:
    if type(value) is not str or _VENUE.fullmatch(value) is None:
        raise ValueError("Explicit venue identifier required")


@dataclass(frozen=True, slots=True)
class ObservedPosition:
    symbol: str
    quantity: Decimal
    principal_cost_aud: Decimal
    fees_aud: Decimal
    cost_basis_aud: Decimal

    def __post_init__(self) -> None:
        _symbol(self.symbol)
        _amount(self.quantity, scale=8)
        _amount(self.principal_cost_aud)
        _amount(self.fees_aud, scale=8)
        _amount(self.cost_basis_aud)


@dataclass(frozen=True, slots=True)
class ObservedSettlement:
    order_id: str
    settlement_event_id: str
    terminal_status: str
    replay_hash: str
    symbol: str
    quantity: Decimal
    principal_cost_aud: Decimal
    fees_aud: Decimal
    reservation_aud: Decimal
    releasable_aud: Decimal

    def __post_init__(self) -> None:
        _uuid(self.order_id)
        _uuid(self.settlement_event_id)
        _digest(self.replay_hash)
        if (type(self.terminal_status) is not str
                or self.terminal_status not in ("filled", "cancelled", "unknown")):
            raise ValueError("Explicit terminal or unknown status required")
        _symbol(self.symbol)
        _amount(self.quantity, scale=8)
        _amount(self.principal_cost_aud)
        _amount(self.fees_aud, scale=8)
        _amount(self.reservation_aud)
        _amount(self.releasable_aud)


@dataclass(frozen=True, slots=True)
class ObservedCash:
    opening_cash_aud: Decimal
    available_cash_aud: Decimal
    reserved_cash_aud: Decimal
    principal_spent_aud: Decimal
    fees_aud: Decimal

    def __post_init__(self) -> None:
        for field in fields(self):
            _amount(getattr(self, field.name), scale=8 if field.name == "fees_aud" else 16)


@dataclass(frozen=True, slots=True)
class ObservedSnapshot:
    snapshot_id: str
    scope: Scope
    venue: str
    observed_at: datetime
    position_evidence_digest: str
    complete: bool
    unknown_commitments: bool
    positions: tuple[ObservedPosition, ...]
    settlements: tuple[ObservedSettlement, ...]
    cash: ObservedCash | None

    def __post_init__(self) -> None:
        _uuid(self.snapshot_id)
        if type(self.scope) is not Scope:
            raise TypeError("Explicit snapshot scope required")
        _venue(self.venue)
        _digest(self.position_evidence_digest)
        observed_at = utc_time(self.observed_at).replace(tzinfo=timezone.utc, fold=0)
        object.__setattr__(self, "observed_at", observed_at)
        if type(self.complete) is not bool or type(self.unknown_commitments) is not bool:
            raise TypeError("Snapshot completeness and unknown flags must be boolean")
        for rows, row_type in ((self.positions, ObservedPosition),
                               (self.settlements, ObservedSettlement)):
            if (type(rows) is not tuple or len(rows) > _MAX_ROWS
                    or any(type(row) is not row_type for row in rows)):
                raise ValueError("Snapshot requires bounded immutable typed rows")
        if self.cash is not None and type(self.cash) is not ObservedCash:
            raise TypeError("Cash observation must be typed or explicitly missing")


class ReconciliationStatus(Enum):
    RECONCILED = "reconciled"
    DISCREPANCY = "discrepancy"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Discrepancy:
    code: str
    identity: str
    field: str
    expected: str | None
    observed: str | None


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    scope: Scope
    venue: str
    status: ReconciliationStatus
    checked_at: datetime
    opening_cash_aud: Decimal
    position_evidence_digest: str | None
    observed_digest: str
    discrepancies: tuple[Discrepancy, ...]
    report_digest: str

    @property
    def reconciled(self) -> bool:
        return self.status is ReconciliationStatus.RECONCILED


def _plain(value):
    """Canonical digest body, using strings for exact aggregate decimals."""
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if type(value) in (ObservedPosition, ObservedSettlement, ObservedCash, ObservedSnapshot,
                       Discrepancy):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def _difference(code: str, identity: str, field: str, expected, observed) -> Discrepancy:
    def display(value):
        if value is None:
            return None
        if type(value) is Decimal:
            return format(value, "f")
        if type(value) is Scope:
            return f"{value.environment.value}:{value.sleeve}"
        return str(value)
    return Discrepancy(code, identity, field, display(expected), display(observed))


def _report(scope: Scope, venue: str, now: datetime, opening_cash: Decimal,
            expected: PositionEvidence | None, observed_digest: str, status: ReconciliationStatus,
            discrepancies: list[Discrepancy]) -> ReconciliationReport:
    expected_digest = None if expected is None else expected.evidence_digest
    digest = canonical_hash({
        "schema_version": 1, "kind": "terminal_paper_reconciliation",
        "scope": _plain(scope), "venue": venue, "checked_at": now,
        "opening_cash_aud": format(opening_cash, "f"),
        "position_evidence_digest": expected_digest, "observed_digest": observed_digest,
        "status": status.value, "discrepancies": _plain(tuple(discrepancies)),
    })
    return ReconciliationReport(scope, venue, status, now, opening_cash, expected_digest, observed_digest,
                                tuple(discrepancies), digest)


def reconcile_terminal(scope: Scope, expected_venue: str, opening_cash_aud: Decimal,
                       inputs: Iterable[PositionInput], observed: ObservedSnapshot, *,
                       now: datetime) -> ReconciliationReport:
    """Compare independently observed positions, order settlements and cash.

    The expected venue is an explicit operator-selected synthetic fixture
    namespace; derived acquisitions must match that venue as well as sleeve.
    Nothing here authenticates a venue or claims that a DB is reconciled.
    Incomplete/invalid evidence or ambiguous identity is UNKNOWN; valid
    complete observations with disagreement are DISCREPANCY.
    """
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Explicit paper reconciliation scope required")
    _venue(expected_venue)
    if not expected_venue.startswith("synthetic-") or expected_venue == "synthetic-":
        raise ValueError("Only named synthetic venues are supported")
    _amount(opening_cash_aud)
    if type(observed) is not ObservedSnapshot:
        raise TypeError("Independent typed snapshot required")
    now = utc_time(now).replace(tzinfo=timezone.utc, fold=0)
    observed_digest = canonical_hash({
        "schema_version": 1, "kind": "observed_terminal_paper_snapshot",
        "snapshot": _plain(observed),
    })
    issues: list[Discrepancy] = []
    expected = None

    def add(code, identity, field, wanted, actual):
        issues.append(_difference(code, identity, field, wanted, actual))

    latest = None
    try:
        material = tuple(islice(inputs, _MAX_ROWS + 1))
        expected = derive_positions(scope, material)
        latest = max((parse_event_wire(raw).envelope.observed_at
                      for item in material for raw in item.wire_records), default=None)
    except (TypeError, ValueError):
        expected = None
        add("invalid_position_evidence", "snapshot", "inputs", "valid terminal evidence", None)

    if observed.scope != scope:
        add("scope_mismatch", "snapshot", "scope", scope, observed.scope)
    if observed.venue != expected_venue:
        add("venue_mismatch", "snapshot", "venue", expected_venue, observed.venue)
    if observed.observed_at > now:
        add("future_snapshot", "snapshot", "observed_at", now, observed.observed_at)
    elif now - observed.observed_at > _MAX_AGE:
        add("stale_snapshot", "snapshot", "observed_at", now - _MAX_AGE, observed.observed_at)
    if latest is not None and observed.observed_at < latest:
        add("snapshot_before_evidence", "snapshot", "observed_at", latest, observed.observed_at)
    if not observed.complete:
        add("incomplete_snapshot", "snapshot", "complete", True, False)
    if observed.unknown_commitments:
        add("unknown_commitments", "snapshot", "unknown_commitments", False, True)
    if observed.cash is None:
        add("missing_cash", "snapshot", "cash", "observed cash evidence", None)
    if expected is not None and observed.position_evidence_digest != expected.evidence_digest:
        add("position_digest_mismatch", "snapshot", "position_evidence_digest",
            expected.evidence_digest, observed.position_evidence_digest)

    if expected is not None:
        for row in expected.acquisitions:
            if row.venue != expected_venue:
                add("acquisition_venue_mismatch", row.order_id, "venue", expected_venue, row.venue)

    observed_positions = {}
    observed_orders = {}
    settlement_ids = set()
    for row in observed.positions:
        if row.symbol in observed_positions:
            add("duplicate_position", row.symbol, "symbol", "unique", row.symbol)
        observed_positions[row.symbol] = row
    for row in observed.settlements:
        if row.order_id in observed_orders or row.settlement_event_id in settlement_ids:
            add("duplicate_settlement", row.order_id, "identity", "unique",
                row.settlement_event_id)
        if row.terminal_status == "unknown":
            add("unknown_settlement", row.order_id, "terminal_status", "terminal", "unknown")
        observed_orders[row.order_id] = row
        settlement_ids.add(row.settlement_event_id)

    if issues:
        return _report(scope, expected_venue, now, opening_cash_aud, expected, observed_digest,
                       ReconciliationStatus.UNKNOWN, issues)
    assert expected is not None and observed.cash is not None

    def compare(identity, field, wanted, actual):
        if wanted != actual:
            add("value_mismatch", identity, field, wanted, actual)

    def compare_rows(expected_rows, observed_rows, kind, identity_field):
        wanted = {getattr(row, identity_field): row for row in expected_rows}
        for identity in sorted(wanted.keys() - observed_rows.keys()):
            add(f"missing_{kind}", identity, identity_field, identity, None)
        for identity in sorted(observed_rows.keys() - wanted.keys()):
            add(f"extra_{kind}", identity, identity_field, None, identity)
        for identity in sorted(wanted.keys() & observed_rows.keys()):
            actual = observed_rows[identity]
            for field in fields(actual):
                name = field.name
                if name == "releasable_aud":
                    with localcontext(_CONTEXT):
                        value = wanted[identity].reservation_aud - wanted[identity].cost_basis_aud
                else:
                    value = getattr(wanted[identity], name)
                compare(identity, name, value, getattr(actual, name))

    compare_rows(expected.positions, observed_positions, "position", "symbol")
    compare_rows(expected.acquisitions, observed_orders, "settlement", "order_id")
    with localcontext(_CONTEXT):
        principal = sum((item.principal_cost_aud for item in expected.acquisitions), _ZERO)
        fees = sum((item.fees_aud for item in expected.acquisitions), _ZERO)
        available = opening_cash_aud - principal - fees
        if available < _ZERO:
            add("insufficient_opening_cash", "cash", "opening_cash_aud",
                principal + fees, opening_cash_aud)
        expected_cash = {
            "opening_cash_aud": opening_cash_aud,
            "available_cash_aud": available,
            "reserved_cash_aud": _ZERO,
            "principal_spent_aud": principal,
            "fees_aud": fees,
        }
    for field, value in expected_cash.items():
        compare("cash", field, value, getattr(observed.cash, field))
    return _report(scope, expected_venue, now, opening_cash_aud, expected, observed_digest,
                   ReconciliationStatus.DISCREPANCY if issues else ReconciliationStatus.RECONCILED,
                   issues)

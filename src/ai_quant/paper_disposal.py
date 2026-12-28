"""Hypothetical terminal paper sell accounting, not sale authorization.

Rebuild acquisition lots from validated immutable buy evidence. Process
synthetic sell fills chronologically (timestamp then disposal UUID/sequence).
A lot becomes available here only after its acquisition is confirmed terminal.
The currency allocation policy is cumulative proportional floor at 10^-16 AUD:
each allocation is the change in cumulative exact integer-unit allocation,
and the final exhaustion takes the full residual. Fees and principal are
conserved separately. Unknown basis/evidence produces no realized P&L or
partial balances. No order, database or exchange side effects exist.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal
from itertools import islice
import re
from uuid import UUID

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.event_wire import parse_event_wire
from ai_quant.paper_lifecycle import FillEvent
from ai_quant.paper_positions import PositionInput, derive_positions

_MAX_ORDERS = 1000
_MAX_FILLS = 10000
_Q_SCALE = 8
_AUD_SCALE = 16
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_AGGREGATE = Decimal("1000000000000000000000000000000")
ROUNDING_POLICY = "cumulative_floor_1e-16_AUD"


def _uuid(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Explicit canonical non-nil disposal UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Explicit canonical non-nil disposal UUID required")


def _units(value: Decimal, scale: int) -> int:
    if (type(value) is not Decimal or not value.is_finite() or value.is_signed()
            or value > _MAX_AGGREGATE or not -scale <= value.as_tuple().exponent <= 30):
        raise ValueError("Amount outside exact nonnegative unit bounds")
    parts = value.as_tuple()
    coefficient = 0
    for digit in parts.digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10**(parts.exponent + scale)


def _decimal(value: int, scale: int = _AUD_SCALE) -> Decimal:
    return Decimal((int(value < 0), tuple(int(digit) for digit in str(abs(value))), -scale))


@dataclass(frozen=True, slots=True)
class SellFill:
    fill_id: str
    sequence: int
    occurred_at: datetime
    quantity: Decimal
    price_aud: Decimal
    fee_aud: Decimal

    def __post_init__(self) -> None:
        if type(self.fill_id) is not str or _IDENTIFIER.fullmatch(self.fill_id) is None:
            raise ValueError("Explicit synthetic sell fill identity required")
        if type(self.sequence) is not int or self.sequence <= 0:
            raise ValueError("Positive sell fill sequence required")
        object.__setattr__(self, "occurred_at", utc_time(self.occurred_at))
        validate_decimal(self.quantity, positive=True)
        validate_decimal(self.price_aud, positive=True)
        validate_decimal(self.fee_aud)


@dataclass(frozen=True, slots=True)
class TerminalDisposal:
    disposal_id: str
    scope: Scope
    instrument: SpotInstrument
    intended_quantity: Decimal
    terminal_status: str
    terminal_at: datetime
    fills: tuple[SellFill, ...]
    filled_quantity: Decimal
    gross_proceeds_aud: Decimal
    fees_aud: Decimal

    def __post_init__(self) -> None:
        _uuid(self.disposal_id)
        if type(self.scope) is not Scope or self.scope.environment is not Environment.PAPER:
            raise ValueError("Explicit paper disposal scope required")
        if (type(self.instrument) is not SpotInstrument
                or not self.instrument.venue.startswith("synthetic-")
                or self.instrument.venue == "synthetic-"):
            raise ValueError("Explicit synthetic instrument required")
        self.instrument.validate_fill_price_quantity(self.instrument.tick_size,
                                                     self.intended_quantity)
        if type(self.terminal_status) is not str or self.terminal_status not in ("filled", "cancelled"):
            raise ValueError("Only verified terminal hypothetical disposals are supported")
        object.__setattr__(self, "terminal_at", utc_time(self.terminal_at))
        if type(self.fills) is not tuple or len(self.fills) > _MAX_FILLS:
            raise ValueError("Disposal fills require a bounded immutable sequence")
        filled = gross = fees = 0
        previous = None
        identities = set()
        for seq, fill in enumerate(self.fills, 1):
            if type(fill) is not SellFill or fill.sequence != seq or fill.fill_id in identities:
                raise ValueError("Duplicate or noncontiguous disposal fill evidence")
            self.instrument.validate_fill_price_quantity(fill.price_aud, fill.quantity)
            if ((previous is not None and fill.occurred_at < previous)
                    or fill.occurred_at > self.terminal_at):
                raise ValueError("Disposal fill timestamps are inconsistent")
            previous = fill.occurred_at
            identities.add(fill.fill_id)
            quantity = _units(fill.quantity, _Q_SCALE)
            filled += quantity
            gross += quantity * _units(fill.price_aud, _Q_SCALE)
            fees += _units(fill.fee_aud, _AUD_SCALE)
        intended = _units(self.intended_quantity, _Q_SCALE)
        if (filled > intended or (self.terminal_status == "filled") != (filled == intended)
                or filled != _units(self.filled_quantity, _Q_SCALE)
                or gross != _units(self.gross_proceeds_aud, _AUD_SCALE)
                or fees != _units(self.fees_aud, _AUD_SCALE)):
            raise ValueError("Disposal terminal totals disagree with synthetic fills")

    @property
    def evidence_digest(self) -> str:
        return canonical_hash({"schema_version": 1, "kind": "hypothetical_terminal_disposal",
                               "evidence": _plain(self)})


@dataclass(frozen=True, slots=True)
class DisposalInput:
    evidence: TerminalDisposal
    expected_digest: str

    def __post_init__(self) -> None:
        if (type(self.evidence) is not TerminalDisposal or type(self.expected_digest) is not str
                or _DIGEST.fullmatch(self.expected_digest) is None):
            raise ValueError("Pinned terminal hypothetical disposal evidence required")


@dataclass(frozen=True, slots=True)
class LotMatch:
    acquisition_order_id: str
    acquisition_fill_id: str
    disposal_fill_id: str
    quantity: Decimal
    allocated_principal_aud: Decimal
    allocated_fees_aud: Decimal


@dataclass(frozen=True, slots=True)
class RemainingLot:
    acquisition_order_id: str
    acquisition_fill_id: str
    scope: Scope
    venue: str
    symbol: str
    instrument_digest: str
    acquired_at: datetime
    confirmed_at: datetime
    original_quantity: Decimal
    original_principal_aud: Decimal
    original_fees_aud: Decimal
    remaining_quantity: Decimal
    remaining_principal_aud: Decimal
    remaining_fees_aud: Decimal


@dataclass(frozen=True, slots=True)
class DisposalReceipt:
    disposal_id: str
    evidence_digest: str
    venue: str
    symbol: str
    instrument_digest: str
    terminal_status: str
    terminal_at: datetime
    quantity: Decimal
    gross_proceeds_aud: Decimal
    disposal_fees_aud: Decimal
    net_proceeds_aud: Decimal
    cost_basis_aud: Decimal
    realized_pnl_aud: Decimal
    matches: tuple[LotMatch, ...]


@dataclass(frozen=True, slots=True)
class DisposalReport:
    scope: Scope
    known: bool
    unknown_reason: str | None
    acquisition_evidence_digest: str | None
    disposals: tuple[DisposalReceipt, ...]
    remaining_lots: tuple[RemainingLot, ...]
    remaining_cost_basis_aud: Decimal | None
    realized_pnl_aud: Decimal | None
    evidence_digest: str
    rounding_policy: str = ROUNDING_POLICY


def _plain(value):
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if type(value) is SpotInstrument:
        return value.to_dict()
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if type(value) in (TerminalDisposal, SellFill, LotMatch, DisposalReceipt, RemainingLot):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


@dataclass(slots=True)
class _Lot:
    order_id: str
    fill_id: str
    venue: str
    symbol: str
    instrument_digest: str
    acquired_at: datetime
    confirmed_at: datetime
    sequence: int
    quantity: int
    principal: int
    fees: int
    consumed: int = 0

    @property
    def remaining(self) -> int:
        return self.quantity - self.consumed

    def take(self, quantity: int) -> tuple[int, int]:
        if not 0 < quantity <= self.remaining:
            raise ValueError("Invalid FIFO allocation quantity")
        before = self.consumed
        self.consumed += quantity
        principal = self.principal * self.consumed // self.quantity
        fees = self.fees * self.consumed // self.quantity
        return (principal - self.principal * before // self.quantity,
                fees - self.fees * before // self.quantity)

    def residual(self) -> tuple[int, int]:
        return (self.principal - self.principal * self.consumed // self.quantity,
                self.fees - self.fees * self.consumed // self.quantity)


def _unknown(scope: Scope, acquired_digest: str | None, reason: str,
             evidence: tuple[str, ...] = ()) -> DisposalReport:
    digest = canonical_hash({
        "schema_version": 1, "kind": "hypothetical_disposal_accounting",
        "scope": _plain(scope), "acquisition_evidence_digest": acquired_digest,
        "disposal_evidence": evidence, "rounding_policy": ROUNDING_POLICY,
        "unknown_reason": reason,
    })
    return DisposalReport(scope, False, reason, acquired_digest, (), (), None, None, digest)


def derive_disposals(scope: Scope, acquisition_inputs: Iterable[PositionInput],
                     disposal_inputs: Iterable[DisposalInput]) -> DisposalReport:
    """Recompute terminal hypothetical FIFO quantities and exact net proceeds.

    Different instruments, venues and paper sleeves cannot share inventory.
    A duplicate immutable disposal with the same pinned digest is idempotent.
    An oversale or incomplete acquisition/disposal evidence fails the entire
    calculation; the result does not claim zero P&L or any available balance.
    """
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Explicit paper FIFO scope required")
    try:
        inputs = tuple(islice(acquisition_inputs, _MAX_ORDERS + 1))
        acquired = derive_positions(scope, inputs)
    except (TypeError, ValueError):
        return _unknown(scope, None, "invalid_acquisition_evidence")
    acquired_digest = acquired.evidence_digest
    lots: list[_Lot] = []
    event_ids = {event for row in acquired.acquisitions for event in row.event_ids}
    fill_ids = {fill for row in acquired.acquisitions for fill in row.fill_ids}
    order_ids = {row.order_id for row in acquired.acquisitions}
    seen_orders = set()
    for item in inputs:
        if item.intent.order_id in seen_orders:
            continue
        seen_orders.add(item.intent.order_id)
        events = [parse_event_wire(raw) for raw in item.wire_records]
        confirmed_at = next(record.envelope.observed_at for record in events
                            if record.envelope.event_id == item.receipt.settlement_event_id)
        seen_events = set()
        for record in events:
            fill = record.event
            if type(fill) is not FillEvent or fill.event_id in seen_events:
                continue
            seen_events.add(fill.event_id)
            quantity = _units(fill.quantity, _Q_SCALE)
            lots.append(_Lot(item.intent.order_id, fill.fill_id, item.instrument.venue,
                             item.instrument.symbol, canonical_hash(item.instrument.to_dict()),
                             fill.occurred_at, confirmed_at, fill.sequence, quantity,
                             quantity * _units(fill.price_aud, _Q_SCALE),
                             _units(fill.fee_aud, _AUD_SCALE)))
    lots.sort(key=lambda lot: (lot.acquired_at, lot.order_id, lot.sequence))

    by_id: dict[str, TerminalDisposal] = {}
    hashes: dict[str, str] = {}
    timeline = []
    try:
        for index, item in enumerate(disposal_inputs):
            if index >= _MAX_ORDERS or type(item) is not DisposalInput:
                return _unknown(scope, acquired_digest, "invalid_disposal_evidence")
            evidence = item.evidence
            digest = evidence.evidence_digest
            if digest != item.expected_digest or evidence.scope != scope:
                return _unknown(scope, acquired_digest, "disposal_digest_or_scope_mismatch")
            if evidence.disposal_id in by_id:
                if hashes[evidence.disposal_id] != digest:
                    return _unknown(scope, acquired_digest, "conflicting_disposal_identity")
                continue
            if evidence.disposal_id in order_ids or evidence.disposal_id in event_ids:
                return _unknown(scope, acquired_digest, "conflicting_disposal_identity")
            if len(timeline) + len(evidence.fills) > _MAX_FILLS:
                return _unknown(scope, acquired_digest, "disposal_evidence_bound")
            for fill in evidence.fills:
                if fill.fill_id in fill_ids:
                    return _unknown(scope, acquired_digest, "conflicting_fill_identity")
                fill_ids.add(fill.fill_id)
                timeline.append((fill.occurred_at, evidence.disposal_id, fill.sequence, fill))
            by_id[evidence.disposal_id] = evidence
            hashes[evidence.disposal_id] = digest
    except (TypeError, ValueError):
        return _unknown(scope, acquired_digest, "invalid_disposal_evidence")

    matches: dict[str, list[LotMatch]] = {identity: [] for identity in by_id}
    costs: dict[str, int] = {identity: 0 for identity in by_id}
    for _, identity, _, fill in sorted(timeline):
        evidence = by_id[identity]
        instrument = evidence.instrument
        digest = canonical_hash(instrument.to_dict())
        outstanding = _units(fill.quantity, _Q_SCALE)
        for lot in lots:
            if not lot.remaining or (lot.venue, lot.symbol, lot.instrument_digest) != (
                    instrument.venue, instrument.symbol, digest):
                continue
            # Do not bypass an older unconfirmed lot to access newer inventory.
            if lot.acquired_at > fill.occurred_at or lot.confirmed_at > fill.occurred_at:
                break
            quantity = min(outstanding, lot.remaining)
            principal, fees = lot.take(quantity)
            costs[identity] += principal + fees
            matches[identity].append(LotMatch(lot.order_id, lot.fill_id, fill.fill_id,
                                              _decimal(quantity, _Q_SCALE),
                                              _decimal(principal), _decimal(fees)))
            outstanding -= quantity
            if not outstanding:
                break
        if outstanding:
            return _unknown(scope, acquired_digest, "insufficient_confirmed_fifo_basis",
                            tuple(hashes[key] for key in sorted(hashes)))

    remaining = []
    remaining_cost = 0
    for lot in lots:
        if not lot.remaining:
            continue
        principal, fees = lot.residual()
        remaining_cost += principal + fees
        remaining.append(RemainingLot(
            lot.order_id, lot.fill_id, scope, lot.venue, lot.symbol, lot.instrument_digest,
            lot.acquired_at, lot.confirmed_at, _decimal(lot.quantity, _Q_SCALE),
            _decimal(lot.principal), _decimal(lot.fees), _decimal(lot.remaining, _Q_SCALE),
            _decimal(principal), _decimal(fees),
        ))
    receipts = []
    realized = 0
    for identity, evidence in sorted(by_id.items()):
        gross = _units(evidence.gross_proceeds_aud, _AUD_SCALE)
        fees = _units(evidence.fees_aud, _AUD_SCALE)
        pnl = gross - fees - costs[identity]
        realized += pnl
        receipts.append(DisposalReceipt(
            identity, hashes[identity], evidence.instrument.venue, evidence.instrument.symbol,
            canonical_hash(evidence.instrument.to_dict()), evidence.terminal_status,
            evidence.terminal_at, evidence.filled_quantity,
            _decimal(gross), _decimal(fees), _decimal(gross - fees),
            _decimal(costs[identity]), _decimal(pnl), tuple(matches[identity]),
        ))
    # Independently check quantity, principal and fee conservation; neither
    # fee rounding residuals nor acquired quantity may simply disappear.
    all_matches = tuple(match for rows in matches.values() for match in rows)
    if (sum(lot.quantity for lot in lots) != sum(lot.remaining for lot in lots)
            + sum(_units(match.quantity, _Q_SCALE) for match in all_matches)
            or sum(lot.principal for lot in lots) != sum(lot.residual()[0] for lot in lots)
            + sum(_units(match.allocated_principal_aud, _AUD_SCALE) for match in all_matches)
            or sum(lot.fees for lot in lots) != sum(lot.residual()[1] for lot in lots)
            + sum(_units(match.allocated_fees_aud, _AUD_SCALE) for match in all_matches)
            or remaining_cost + sum(costs.values())
            != _units(acquired.total_cost_basis_aud, _AUD_SCALE)):
        return _unknown(scope, acquired_digest, "cost_basis_conservation_failure")
    body = {
        "schema_version": 1, "kind": "hypothetical_disposal_accounting",
        "scope": _plain(scope), "acquisition_evidence_digest": acquired_digest,
        "rounding_policy": ROUNDING_POLICY, "disposals": _plain(tuple(receipts)),
        "remaining_lots": _plain(tuple(remaining)),
        "remaining_cost_basis_aud": format(_decimal(remaining_cost), "f"),
        "realized_pnl_aud": format(_decimal(realized), "f"),
    }
    return DisposalReport(scope, True, None, acquired_digest, tuple(receipts), tuple(remaining),
                          _decimal(remaining_cost), _decimal(realized), canonical_hash(body))

"""Synthetic long-spot acquisitions and exact position cost-basis evidence.

Only terminal, recomputed paper replays are included. A caller supplies the
expected settlement receipt and immutable wire records; neither an isolated
receipt nor a digest establishes origin or proves durable ledger settlement.
This module performs no sale, mark-to-market, P&L calculation, DB mutation
or order dispatch. Position cost basis includes acquisition fees in AUD.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.event_wire import parse_event_wire
from ai_quant.paper_event_replay import SettlementReceipt, replay_order
from ai_quant.paper_lifecycle import FillEvent, PaperOrderIntent

_ZERO = Decimal(0)
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_MAX_INPUTS = 1000
_MAX_RECORDS = 20000


@dataclass(frozen=True, slots=True)
class PositionInput:
    """Pinned expected receipt and immutable evidence for one synthetic order."""

    intent: PaperOrderIntent
    receipt: SettlementReceipt
    wire_records: tuple[bytes, ...]
    instrument: SpotInstrument

    def __post_init__(self) -> None:
        if type(self.intent) is not PaperOrderIntent or type(self.receipt) is not SettlementReceipt:
            raise TypeError("Validated paper intent and expected settlement receipt required")
        if (type(self.instrument) is not SpotInstrument
                or self.instrument.symbol != self.intent.proposal.symbol
                or not self.instrument.venue.startswith("synthetic-")
                or self.instrument.venue == "synthetic-"):
            raise ValueError("Position input requires explicit synthetic instrument metadata")
        if (type(self.wire_records) is not tuple
                or len(self.wire_records) > _MAX_RECORDS
                or any(type(record) is not bytes for record in self.wire_records)):
            raise ValueError("Position evidence requires a bounded tuple of immutable wire records")


@dataclass(frozen=True, slots=True)
class AcquisitionEvidence:
    order_id: str
    proposal_id: str
    position_group_id: str
    symbol: str
    venue: str
    instrument_digest: str
    terminal_status: str
    settlement_event_id: str
    replay_hash: str
    quantity: Decimal
    principal_cost_aud: Decimal
    fees_aud: Decimal
    cost_basis_aud: Decimal
    reservation_aud: Decimal
    event_ids: tuple[str, ...]
    fill_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PaperPosition:
    scope: Scope
    symbol: str
    venue: str
    quantity: Decimal
    principal_cost_aud: Decimal
    fees_aud: Decimal
    cost_basis_aud: Decimal
    order_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PositionEvidence:
    scope: Scope
    acquisitions: tuple[AcquisitionEvidence, ...]
    positions: tuple[PaperPosition, ...]
    total_cost_basis_aud: Decimal
    evidence_digest: str


def _same_receipt(expected: SettlementReceipt, actual: SettlementReceipt) -> bool:
    # Numeric Python equality alone could accept a foreign numeric type
    # (e.g. float/int where the derived receipt requires Decimal).
    return all(type(getattr(expected, field.name)) is type(getattr(actual, field.name))
               and getattr(expected, field.name) == getattr(actual, field.name)
               for field in fields(SettlementReceipt))


def _acquisition(scope: Scope, item: PositionInput) -> AcquisitionEvidence:
    if item.intent.scope != scope or item.receipt.scope != scope:
        raise ValueError("Position input does not belong to the paper sleeve")
    replay = replay_order(item.intent, (parse_event_wire(raw).to_pair()
                                       for raw in item.wire_records), instrument=item.instrument)
    receipt = replay.settlement
    if receipt is None or not _same_receipt(item.receipt, receipt):
        raise ValueError("Terminal replay does not match the expected settlement receipt")

    state = replay.state
    proposal = item.intent.proposal
    fills = tuple(event for event in state.events if type(event) is FillEvent)
    with localcontext(_CONTEXT):
        quantity = sum((fill.quantity for fill in fills), _ZERO)
        principal = sum((fill.quantity * fill.price_aud for fill in fills), _ZERO)
        fees = sum((fill.fee_aud for fill in fills), _ZERO)
        basis = principal + fees
        if ((quantity, principal, fees, basis) != (
                state.filled_quantity, receipt.spend_aud, receipt.fee_aud, receipt.spent_aud)
                or receipt.reservation_aud != basis + receipt.releasable_aud):
            raise ValueError("Acquisition accounting differs from terminal settlement")
    return AcquisitionEvidence(
        item.intent.order_id, proposal.proposal_id, proposal.position_group_id, proposal.symbol,
        item.instrument.venue, canonical_hash(item.instrument.to_dict()), receipt.terminal_status, receipt.settlement_event_id, receipt.replay_hash, quantity,
        principal, fees, basis, receipt.reservation_aud,
        tuple(event.event_id for event in state.events),
        tuple(fill.fill_id for fill in fills),
    )


def _digest_row(row: AcquisitionEvidence | PaperPosition) -> dict[str, object]:
    result = {}
    for field in fields(row):
        value = getattr(row, field.name)
        if type(value) is Decimal:
            # Exact aggregate monetary values can exceed individual domain
            # input bounds and may have 16 fractional places.
            value = format(value, "f")
        elif type(value) is Scope:
            value = {"sleeve": value.sleeve, "environment": value.environment.value}
        result[field.name] = value
    return result


def derive_positions(scope: Scope, inputs: Iterable[PositionInput]) -> PositionEvidence:
    """Recompute a deterministic position snapshot from terminal acquisitions.

    Each order contributes at most once. Reused event or fill IDs across
    different orders are conflicts within this conservative paper sleeve
    fixture, which has no distinct venue/account namespace. No position is
    created for a confirmed zero-fill cancellation. Partial unconfirmed,
    stale, invalid or unknown event evidence rejects the entire snapshot.
    """
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("An explicit paper position scope is required")
    by_order: dict[str, AcquisitionEvidence] = {}
    event_ids: set[str] = set()
    fill_ids: set[str] = set()
    record_count = 0
    for index, item in enumerate(inputs):
        if index >= _MAX_INPUTS:
            raise ValueError("Position input count exceeds the fixture bound")
        if type(item) is not PositionInput:
            raise TypeError("A validated position input is required")
        record_count += len(item.wire_records)
        if record_count > _MAX_RECORDS:
            raise ValueError("Position wire record count exceeds the fixture bound")
        acquisition = _acquisition(scope, item)
        previous = by_order.get(acquisition.order_id)
        if previous is not None:
            if previous != acquisition:
                raise ValueError("Conflicting evidence for a previously acquired paper order")
            continue
        if (event_ids.intersection(acquisition.event_ids)
                or fill_ids.intersection(acquisition.fill_ids)):
            raise ValueError("Paper event or fill identity reused across orders")
        by_order[acquisition.order_id] = acquisition
        event_ids.update(acquisition.event_ids)
        fill_ids.update(acquisition.fill_ids)

    acquisitions = tuple(by_order[key] for key in sorted(by_order))
    grouped: dict[tuple[str, str], list[AcquisitionEvidence]] = {}
    for row in acquisitions:
        if row.quantity:
            grouped.setdefault((row.venue, row.symbol), []).append(row)

    positions = []
    with localcontext(_CONTEXT):
        for (venue, symbol), orders in sorted(grouped.items()):
            positions.append(PaperPosition(
                scope, symbol, venue, sum((order.quantity for order in orders), _ZERO),
                sum((order.principal_cost_aud for order in orders), _ZERO),
                sum((order.fees_aud for order in orders), _ZERO),
                sum((order.cost_basis_aud for order in orders), _ZERO),
                tuple(order.order_id for order in orders),
            ))
        total = sum((position.cost_basis_aud for position in positions), _ZERO)
    digest = canonical_hash({
        "schema_version": 2,
        "kind": "paper_position_evidence",
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "acquisitions": [_digest_row(row) for row in acquisitions],
        "positions": [_digest_row(position) for position in positions],
        "total_cost_basis_aud": format(total, "f"),
    })
    return PositionEvidence(scope, acquisitions, tuple(positions), total, digest)

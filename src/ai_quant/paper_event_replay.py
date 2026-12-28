"""Canonical evidence codec and deterministic, offline paper lifecycle replay.

The wire stream uses the canonical UUID order ID as its correlation ID and
positive contiguous order-local sequence numbers. Hashes bind content, not
authenticity. A terminal settlement receipt describes synthetic evidence;
it does not authorize, reserve or release funds or write to a database.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
import json
import re
from uuid import UUID

from ai_quant.contracts import EventEnvelope, SpotInstrument, canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, exact_decimal
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus, PaperEvent,
    PaperOrderIntent, _OrderState, apply_event, open_order,
)

_CASH = re.compile(r"(?:0|[1-9][0-9]{0,24})(?:\.[0-9]{1,16})?")
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_PAYLOAD_FIELDS = {
    "fill": {"fill_id", "quantity", "price_aud", "fee_aud"},
    "cancel": {"phase"},
    "finalize": {"filled_quantity", "fees_aud", "cash_spent_aud"},
}


def _uuid(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Paper wire order IDs must be canonical non-nil UUIDs")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Paper wire order IDs must be canonical non-nil UUIDs")


def _timestamp(value: datetime) -> str:
    return json.loads(canonical_json(value))


def _metadata(event_id: str, scope: Scope, order_id: str, sequence: int,
              occurred_at: datetime, observed_at: datetime) -> dict[str, object]:
    if scope.environment is not Environment.PAPER:
        raise ValueError("Only paper lifecycle envelopes are supported")
    _uuid(order_id)
    return {
        "schema_version": 1,
        "event_id": event_id,
        "sleeve": scope.sleeve,
        "environment": scope.environment.value,
        "order_id": order_id,
        "sequence": sequence,
        "occurred_at": _timestamp(occurred_at),
        "observed_at": _timestamp(observed_at),
    }


def encode_event(event: PaperEvent, *,
                 observed_at: datetime) -> tuple[EventEnvelope, dict[str, object]]:
    """Encode a reducer event and bind the payload to the envelope metadata."""
    if type(event) not in (FillEvent, CancelEvent, FinalizeEvent):
        raise TypeError("Unknown paper event type")
    payload = _metadata(event.event_id, event.scope, event.order_id,
                        event.sequence, event.occurred_at, observed_at)
    if type(event) is FillEvent:
        payload.update(kind="fill", fill_id=event.fill_id,
                       quantity=format(event.quantity, "f"),
                       price_aud=format(event.price_aud, "f"),
                       fee_aud=format(event.fee_aud, "f"))
    elif type(event) is CancelEvent:
        payload.update(kind="cancel", phase=event.phase.value)
    else:
        payload.update(kind="finalize", filled_quantity=format(event.filled_quantity, "f"),
                       fees_aud=format(event.fees_aud, "f"),
                       cash_spent_aud=format(event.cash_spent_aud, "f"))
    envelope = EventEnvelope.from_payload(
        payload, schema_version=1, event_id=event.event_id, scope=event.scope,
        occurred_at=event.occurred_at, observed_at=observed_at,
        source_seq=event.sequence, correlation_id=event.order_id,
    )
    return envelope, payload


def decode_event(envelope: EventEnvelope, payload: dict[str, object]) -> PaperEvent:
    """Validate exact v1 wire fields, metadata and payload digest before decoding."""
    if type(envelope) is not EventEnvelope or type(payload) is not dict:
        raise TypeError("A validated event envelope and wire object are required")
    # All permitted event values are flat immutable primitives. Snapshot the
    # mapping once so digest verification and decoding use identical content.
    payload = payload.copy()
    metadata = _metadata(envelope.event_id, envelope.scope, envelope.correlation_id,
                         envelope.source_seq, envelope.occurred_at, envelope.observed_at)
    kind = payload.get("kind")
    if type(kind) is not str or kind not in _PAYLOAD_FIELDS:
        raise ValueError("Unknown paper event kind")
    extra_fields = _PAYLOAD_FIELDS[kind]
    if any(type(key) is not str for key in payload) or (
            set(payload) != set(metadata) | extra_fields | {"kind"}):
        raise ValueError("Missing or unexpected paper event fields")
    if any(type(payload[key]) is not type(expected) or payload[key] != expected
           for key, expected in metadata.items()):
        raise ValueError("Paper event metadata does not match its envelope")
    if any(type(payload[key]) is not str for key in extra_fields):
        raise TypeError("Paper event values must be explicit strings")
    if not envelope.verify_payload(payload):
        raise ValueError("Paper event payload digest mismatch")

    common = (envelope.event_id, envelope.scope, envelope.correlation_id,
              envelope.source_seq, envelope.occurred_at)
    if kind == "fill":
        return FillEvent(*common, payload["fill_id"], exact_decimal(payload["quantity"]),
                         exact_decimal(payload["price_aud"]), exact_decimal(payload["fee_aud"]))
    if kind == "cancel":
        return CancelEvent(*common, CancelPhase(payload["phase"]))
    cash = payload["cash_spent_aud"]
    # Aggregate cash is a product plus fees and can have greater precision
    # and magnitude than the individual fixed-point inputs.
    if _CASH.fullmatch(cash) is None:
        raise ValueError("Final cash must be a bounded fixed-point string")
    return FinalizeEvent(*common, exact_decimal(payload["filled_quantity"]),
                         exact_decimal(payload["fees_aud"]), Decimal(cash))


@dataclass(frozen=True, slots=True)
class SettlementReceipt:
    """Terminal synthetic settlement facts, not a financial authorization."""

    order_id: str
    scope: Scope
    status: OrderStatus
    terminal_status: str
    settlement_event_id: str
    replay_hash: str
    reservation_aud: Decimal
    spend_aud: Decimal
    fee_aud: Decimal
    spent_aud: Decimal
    releasable_aud: Decimal


@dataclass(frozen=True, slots=True)
class ReplayResult:
    state: _OrderState
    replay_hash: str
    settlement: SettlementReceipt | None


def _intent_body(intent: PaperOrderIntent) -> dict[str, object]:
    proposal = intent.proposal
    return {
        "order_id": intent.order_id,
        "created_at": intent.created_at,
        "scope": {"sleeve": intent.scope.sleeve, "environment": intent.scope.environment.value},
        "proposal": {
            "proposal_id": proposal.proposal_id,
            "position_group_id": proposal.position_group_id,
            "symbol": proposal.symbol,
            "quantity": proposal.quantity,
            "entry_price_aud": proposal.entry_price_aud,
            "stop_price_aud": proposal.stop_price_aud,
            "cost_buffer_aud": proposal.cost_buffer_aud,
            "win_probability": proposal.win_probability,
            "observed_at": proposal.observed_at,
            "expires_at": proposal.expires_at,
        },
    }


def replay_order(intent: PaperOrderIntent,
                 evidence: Iterable[tuple[EventEnvelope, dict[str, object]]], *,
                 instrument: SpotInstrument | None = None) -> ReplayResult:
    """Replay ordered evidence without side effects.

    Unique accepted envelopes are hashed in stream order together with the
    complete intent. Exact retransmissions do not alter that hash; conflicting
    duplicates, gaps and reordering fail. The reducer alone determines whether
    finalization succeeded. No settlement receipt exists for a nonterminal
    state, including a full fill or cancellation acknowledgement alone.
    """
    state = open_order(intent)
    _uuid(intent.order_id)
    if instrument is not None and (type(instrument) is not SpotInstrument
                                   or instrument.symbol != intent.proposal.symbol):
        raise ValueError("Instrument metadata does not match paper intent")
    seen: dict[str, EventEnvelope] = {}
    ordered = []
    last_observed = None
    # Bound this offline reference independently of the caller's iterable.
    for index, item in enumerate(evidence):
        if index >= 20000:
            raise ValueError("Paper replay evidence exceeds the fixture bound")
        if type(item) is not tuple or len(item) != 2:
            raise TypeError("Replay evidence must contain envelope/payload pairs")
        envelope, payload = item
        event = decode_event(envelope, payload)
        previous = seen.get(envelope.event_id)
        if previous is not None:
            if previous != envelope:
                raise ValueError("Event identity has conflicting wire evidence")
            continue
        if len(seen) >= 10000:
            raise ValueError("Paper replay unique evidence exceeds the fixture bound")
        if last_observed is not None and envelope.observed_at < last_observed:
            raise ValueError("Paper event observation time regressed")
        if instrument is not None and type(event) is FillEvent:
            instrument.validate_fill_price_quantity(event.price_aud, event.quantity)
        state = apply_event(state, event)
        last_observed = envelope.observed_at
        seen[envelope.event_id] = envelope
        ordered.append(envelope.to_dict())

    replay_hash = canonical_hash({
        "schema_version": 1, "kind": "paper_order_replay",
        "intent": _intent_body(intent), "events": ordered,
    })
    settlement = None
    if state.terminal:
        with localcontext(_CONTEXT):
            spend = state.cash_spent_aud - state.fees_aud
        settlement = SettlementReceipt(
            intent.order_id, intent.scope, state.status,
            "filled" if state.status is OrderStatus.RECONCILED else "cancelled",
            state.events[-1].event_id, replay_hash, intent.cash_commitment_aud, spend,
            state.fees_aud, state.cash_spent_aud, state.released_cash_aud,
        )
    return ReplayResult(state, replay_hash, settlement)

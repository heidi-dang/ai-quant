"""Durable synthetic paper evidence and replay in the isolated fixture.

Intermediate evidence survives a client disconnect. Fixture replay validates
the entire ordered prefix before append or terminal settlement. The sleeve
row lock serializes these operations, while the database independently
enforces identity, sequence and immutable evidence.
"""

from ai_quant.event_wire import parse_event_wire
from ai_quant.paper_event_replay import replay_order
from ai_quant.paper_postgres import PaperPostgresFixtureStore
from ai_quant.paper_workflow import FixtureRequest, SettlementResult, _admit, settle_fixture


def record_fixture_event(store: PaperPostgresFixtureStore, request: FixtureRequest,
                         raw: bytes) -> bool:
    """Validate and append an event without allowing an invalid prefix to persist."""
    admission = _admit(request)
    assert admission.intent is not None and admission.intent_digest is not None
    intent = admission.intent
    record = parse_event_wire(raw)
    if record.envelope.scope != intent.scope or record.envelope.correlation_id != intent.order_id:
        raise ValueError("Event does not match the admitted paper intent")
    with store.lock_reservation(intent.scope, intent.order_id, admission.intent_digest,
                                admission.risk.cash_commitment_aud):
        existing = store.read_events(intent.scope, intent.order_id)
        evidence = tuple(item.to_pair() for item in existing) + (record.to_pair(),)
        replay_order(intent, evidence, instrument=request.instrument)
        return store.append_event(intent.scope, intent.order_id, raw)


def settle_recorded_fixture(store: PaperPostgresFixtureStore, request: FixtureRequest) -> SettlementResult:
    """Rebuild from durable ordered evidence and settle only a verified terminal state."""
    admission = _admit(request)
    assert admission.intent is not None and admission.intent_digest is not None
    intent = admission.intent
    with store.lock_reservation(intent.scope, intent.order_id, admission.intent_digest,
                                admission.risk.cash_commitment_aud):
        records = store.read_events(intent.scope, intent.order_id)
        return settle_fixture(store, request, tuple(item.to_pair() for item in records))

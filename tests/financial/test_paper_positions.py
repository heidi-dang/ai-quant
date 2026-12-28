"""Exact synthetic position aggregation from terminal paper replay evidence."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import parse_event_wire, serialize_event_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, PaperOrderIntent,
)
from ai_quant.paper_positions import PositionInput, derive_positions

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("position-fixture", Environment.PAPER)


def instrument(symbol="TEST/AUD"):
    return SpotInstrument("synthetic-test", symbol.split("/")[0], "AUD", 8, 8,
                          D("0.00000001"), D("0.00000001"), D("0.00000001"),
                          D("1000"), D("0.00000001"))


def case(number=1, *, scope=SCOPE, symbol="TEST/AUD", partial=False,
         quantity="1.125", price="19.85", fee="0.17", cash="22.50125"):
    order = str(UUID(int=number * 1000))
    proposal = SpotProposal(f"proposal-{number}", f"group-{number}", scope, symbol,
                            D("2") if partial else D(quantity), D(price), D("19"),
                            D("1.25"), D("0.8"), T, T + timedelta(seconds=30))
    intent = PaperOrderIntent(order, proposal, T)

    def event_meta(seq):
        return str(UUID(int=number * 1000 + seq)), scope, order, seq, T + timedelta(seconds=seq)

    events = [FillEvent(*event_meta(1), f"fill-{number}", D(quantity), D(price), D(fee))]
    if partial:
        events.extend((CancelEvent(*event_meta(2), CancelPhase.REQUESTED),
                       CancelEvent(*event_meta(3), CancelPhase.ACKNOWLEDGED)))
    events.append(FinalizeEvent(*event_meta(len(events) + 1), D(quantity), D(fee), D(cash)))
    pairs = tuple(encode_event(event, observed_at=event.occurred_at) for event in events)
    receipt = replay_order(intent, pairs).settlement
    return PositionInput(intent, receipt, tuple(serialize_event_wire(*pair) for pair in pairs), instrument(symbol))


class PaperPositionTests(unittest.TestCase):
    def test_exact_cost_basis_and_multi_symbol_scope(self):
        first = case()
        second = case(2, partial=True, quantity="0.125", cash="2.65125")
        other = case(3, symbol="OTHER/AUD")
        result = derive_positions(SCOPE, (first, second, other))
        self.assertEqual(result.scope, SCOPE)
        self.assertEqual(len(result.positions), 2)
        test = next(p for p in result.positions if p.symbol == "TEST/AUD")
        self.assertEqual(test.quantity, D("1.250"))
        self.assertEqual(test.principal_cost_aud, D("24.8125"))
        self.assertEqual(test.fees_aud, D("0.34"))
        self.assertEqual(test.cost_basis_aud, D("25.1525"))
        self.assertEqual(len(test.order_ids), 2)
        self.assertEqual(len(result.acquisitions), 3)
        self.assertEqual(result.total_cost_basis_aud, D("47.65375"))
        self.assertEqual(len(result.evidence_digest), 64)
        with self.assertRaises(FrozenInstanceError):
            test.quantity = D("0")

    def test_instrument_lattice_and_venue_are_bound(self):
        first = case()
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (replace(first, instrument=replace(first.instrument,
                lot_size=D("0.01"), min_quantity=D("0.01"))),))
        other = replace(case(2), instrument=replace(first.instrument, venue="synthetic-other"))
        evidence = derive_positions(SCOPE, (first, other))
        self.assertEqual(len(evidence.positions), 2)
        self.assertEqual({p.venue for p in evidence.positions}, {"synthetic-test", "synthetic-other"})
        self.assertNotEqual(evidence.acquisitions[0].instrument_digest,
                            evidence.acquisitions[1].instrument_digest)

    def test_order_independent_replay_and_exact_retries(self):
        first, second = case(), case(2)
        expected = derive_positions(SCOPE, (first, second))
        self.assertEqual(derive_positions(SCOPE, (second, first, second)), expected)
        self.assertEqual(derive_positions(SCOPE, (first, first)).positions[0].quantity,
                         D("1.125"))

    def test_scope_and_receipt_tampering_rejected(self):
        first = case()
        for receipt in (
            replace(first.receipt, replay_hash="0" * 64),
            replace(first.receipt, fee_aud=D("0")),
            replace(first.receipt, spend_aud=D("1")),
            replace(first.receipt, terminal_status="cancelled"),
            replace(first.receipt, scope=Scope("other", Environment.PAPER)),
            replace(first.receipt, fee_aud=0.17),
        ):
            with self.subTest(receipt=receipt), self.assertRaises((TypeError, ValueError)):
                derive_positions(SCOPE, (replace(first, receipt=receipt),))
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (case(scope=Scope("other", Environment.PAPER)),))
        with self.assertRaises(ValueError):
            derive_positions(Scope("position-fixture", Environment.DEMO), ())

    def test_unknown_and_tampered_wire_events_fail(self):
        first = case()
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (replace(first, wire_records=first.wire_records[:-1]),))
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (replace(first, wire_records=(
                first.wire_records[0].replace(b'"quantity":"1.125"', b'"quantity":"1.124"'),
                *first.wire_records[1:],
            )),))
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (replace(first, wire_records=tuple(
                reversed(first.wire_records))),))

    def test_conflicting_order_and_cross_order_fill_identity_fail(self):
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (case(), case(symbol="OTHER/AUD")))
        first, second = case(), case(2)
        second_pairs = [parse_event_wire(raw).to_pair() for raw in second.wire_records]
        event = parse_event_wire(second.wire_records[0]).event
        second_pairs[0] = encode_event(replace(event, fill_id="fill-1"),
                                       observed_at=event.occurred_at)
        changed = PositionInput(second.intent, replay_order(second.intent, second_pairs).settlement,
                                tuple(serialize_event_wire(*pair) for pair in second_pairs), second.instrument)
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (first, changed))

    def test_conflicting_cross_order_event_identity_and_digest_binding(self):
        first, second = case(), case(2)
        first_event = parse_event_wire(first.wire_records[0]).event
        second_event = parse_event_wire(second.wire_records[0]).event
        pairs = [parse_event_wire(raw).to_pair() for raw in second.wire_records]
        pairs[0] = encode_event(replace(second_event, event_id=first_event.event_id),
                                observed_at=second_event.occurred_at)
        changed = PositionInput(second.intent, replay_order(second.intent, pairs).settlement,
                                tuple(serialize_event_wire(*pair) for pair in pairs), second.instrument)
        with self.assertRaises(ValueError):
            derive_positions(SCOPE, (first, changed))
        self.assertNotEqual(derive_positions(SCOPE, (second,)).evidence_digest,
                            derive_positions(SCOPE, (changed,)).evidence_digest)

    def test_multiple_fills_different_prices_and_fees(self):
        intent = case().intent
        order = intent.order_id
        events = (
            FillEvent(str(UUID(int=1001)), SCOPE, order, 1, T + timedelta(seconds=1),
                      "fill-a", D("1"), D("19.85"), D("0.10")),
            FillEvent(str(UUID(int=1002)), SCOPE, order, 2, T + timedelta(seconds=2),
                      "fill-b", D("0.125"), D("19.80"), D("0.07")),
            FinalizeEvent(str(UUID(int=1003)), SCOPE, order, 3,
                          T + timedelta(seconds=3), D("1.125"), D("0.17"), D("22.495")),
        )
        pairs = tuple(encode_event(event, observed_at=event.occurred_at) for event in events)
        item = PositionInput(intent, replay_order(intent, pairs).settlement,
                             tuple(serialize_event_wire(*pair) for pair in pairs), instrument(intent.proposal.symbol))
        result = derive_positions(SCOPE, (item,))
        self.assertEqual(result.positions[0].quantity, D("1.125"))
        self.assertEqual(result.positions[0].principal_cost_aud, D("22.325"))
        self.assertEqual(result.positions[0].fees_aud, D("0.17"))
        self.assertEqual(result.positions[0].cost_basis_aud, D("22.495"))
        self.assertEqual(result.acquisitions[0].fill_ids, ("fill-a", "fill-b"))

    def test_input_requires_immutable_wire_and_receipt(self):
        first = case()
        for invalid in (list(first.wire_records), (bytearray(first.wire_records[0]),)):
            with self.assertRaises(ValueError):
                replace(first, wire_records=invalid)
        with self.assertRaises(TypeError):
            replace(first, receipt=None)
        with self.assertRaises(TypeError):
            derive_positions(SCOPE, (object(),))

    def test_zero_fill_cancel_keeps_evidence_but_creates_no_position(self):
        intent = case().intent
        order = intent.order_id
        events = (
            CancelEvent(str(UUID(int=1001)), SCOPE, order, 1,
                        T + timedelta(seconds=1), CancelPhase.REQUESTED),
            CancelEvent(str(UUID(int=1002)), SCOPE, order, 2,
                        T + timedelta(seconds=2), CancelPhase.ACKNOWLEDGED),
            FinalizeEvent(str(UUID(int=1003)), SCOPE, order, 3,
                          T + timedelta(seconds=3), D("0"), D("0"), D("0")),
        )
        pairs = tuple(encode_event(event, observed_at=event.occurred_at) for event in events)
        item = PositionInput(intent, replay_order(intent, pairs).settlement,
                             tuple(serialize_event_wire(*pair) for pair in pairs), instrument(intent.proposal.symbol))
        result = derive_positions(SCOPE, (item,))
        self.assertEqual(result.positions, ())
        self.assertEqual(result.total_cost_basis_aud, 0)
        self.assertEqual(len(result.acquisitions), 1)
        self.assertNotEqual(result.evidence_digest, derive_positions(SCOPE, ()).evidence_digest)

    def test_sixteen_decimal_cost_and_ambient_context_independent(self):
        first = case(quantity="0.12345678", price="19.12345678", fee="0.00000001",
                     cash="2.3609204065279684")
        with localcontext() as context:
            context.prec = 3
            result = derive_positions(SCOPE, (first,))
        position = result.positions[0]
        self.assertEqual(position.principal_cost_aud, D("2.3609203965279684"))
        self.assertEqual(position.fees_aud, D("0.00000001"))
        self.assertEqual(position.cost_basis_aud, D("2.3609204065279684"))


if __name__ == "__main__":
    unittest.main()

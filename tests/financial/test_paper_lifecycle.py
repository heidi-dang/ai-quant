"""Independent arithmetic and transition oracles for the offline paper lifecycle."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus,
    PaperOrderIntent, apply_event, open_order,
)


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
PROPOSAL = SpotProposal(
    "proposal-1", "group-1", SCOPE, "TEST/AUD", D("3.125"), D("20.12"),
    D("19"), D("1.25"), D("0.8"), T, T + timedelta(seconds=30),
)
INTENT = PaperOrderIntent("order-1", PROPOSAL, T)


def fill(sequence, quantity, price="20.12", fee="0.10"):
    return FillEvent(
        f"event-{sequence}", SCOPE, INTENT.order_id, sequence,
        T + timedelta(seconds=sequence), f"fill-{sequence}",
        D(quantity), D(price), D(fee),
    )


def cancel(sequence, phase):
    return CancelEvent(
        f"event-{sequence}", SCOPE, INTENT.order_id, sequence,
        T + timedelta(seconds=sequence), phase,
    )


def finalize(sequence, quantity, fees, cash):
    return FinalizeEvent(
        f"event-{sequence}", SCOPE, INTENT.order_id, sequence,
        T + timedelta(seconds=sequence), D(quantity), D(fees), D(cash),
    )


class PaperLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.state = open_order(INTENT)

    def test_intent_is_immutable_and_paper_scoped(self):
        with self.assertRaises(FrozenInstanceError):
            INTENT.order_id = "other"
        for environment in Environment:
            if environment is not Environment.PAPER:
                with self.subTest(environment=environment), self.assertRaises(ValueError):
                    PaperOrderIntent("other", replace(
                        PROPOSAL, scope=Scope("fixture", environment)
                    ), T)
        for time in (T - timedelta(seconds=1), PROPOSAL.expires_at):
            with self.assertRaises(ValueError):
                PaperOrderIntent("other", PROPOSAL, time)

    def test_partial_full_and_reconciled_exact_cash(self):
        self.assertEqual(self.state.reserved_cash_aud, D("64.125"))
        first = apply_event(self.state, fill(1, "1.125", "19.85", "0.17"))
        self.assertEqual(first.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(first.filled_quantity, D("1.125"))
        self.assertEqual(first.fees_aud, D("0.17"))
        self.assertEqual(first.cash_spent_aud, D("22.50125"))
        self.assertEqual(first.reserved_cash_aud, D("41.62375"))
        self.assertEqual(first.released_cash_aud, 0)

        second = apply_event(first, fill(2, "2", fee="0.21"))
        self.assertEqual(second.status, OrderStatus.FILLED)
        self.assertEqual(second.cash_spent_aud, D("62.95125"))
        self.assertEqual(second.reserved_cash_aud, D("1.17375"))
        self.assertEqual(second.released_cash_aud, 0)
        final = apply_event(second, finalize(3, "3.125", "0.38", "62.95125"))
        self.assertEqual(final.status, OrderStatus.RECONCILED)
        self.assertEqual(final.reserved_cash_aud, 0)
        self.assertEqual(final.released_cash_aud, D("1.17375"))
        self.assertEqual(final.cash_spent_aud + final.released_cash_aud,
                         INTENT.cash_commitment_aud)
        self.assertEqual(self.state.filled_quantity, 0)

    def test_replay_idempotency_and_conflicting_identity(self):
        event = fill(1, "1")
        first = apply_event(self.state, event)
        self.assertIs(apply_event(first, event), first)
        with self.assertRaises(ValueError):
            apply_event(first, replace(event, quantity=D("2")))
        with self.assertRaises(ValueError):
            apply_event(first, replace(fill(2, "1"), fill_id=event.fill_id))
        second = apply_event(first, fill(2, "1"))
        self.assertIs(apply_event(second, event), second)

    def test_invalid_sequence_timestamps_scope_and_unknown_events(self):
        first = apply_event(self.state, fill(1, "1"))
        for event in (
            fill(3, "1"),
            replace(fill(2, "1"), sequence=1),
            replace(fill(2, "1"), occurred_at=T),
            replace(fill(2, "1"), scope=Scope("different", Environment.PAPER)),
            replace(fill(2, "1"), scope=Scope("fixture", Environment.DEMO)),
            replace(fill(2, "1"), order_id="other"),
            object(),
        ):
            with self.subTest(event=event), self.assertRaises((TypeError, ValueError)):
                apply_event(first, event)
        self.assertEqual(first.filled_quantity, D("1"))

    def test_overfill_price_fee_budget_rejected(self):
        first = apply_event(self.state, fill(1, "1", fee="1.24"))
        for event in (
            fill(2, "2.12500001", fee="0"),
            fill(2, "1", price="20.12000001", fee="0"),
            fill(2, "1", fee="0.02"),
        ):
            with self.subTest(event=event), self.assertRaises(ValueError):
                apply_event(first, event)
        self.assertEqual(first.fees_aud, D("1.24"))

    def test_invalid_financial_inputs_and_envelope(self):
        event = fill(1, "1")
        for fields in (
            {"quantity": 1.0}, {"quantity": D("0")}, {"price_aud": D("NaN")},
            {"fee_aud": D("-1")}, {"fee_aud": D("0.000000001")},
            {"sequence": True}, {"event_id": ""}, {"fill_id": ""},
            {"occurred_at": T.replace(tzinfo=None)},
        ):
            with self.subTest(fields=fields), self.assertRaises((TypeError, ValueError)):
                replace(event, **fields)

    def test_cancel_ack_retains_reservation_and_late_fill(self):
        first = apply_event(self.state, fill(1, "1", fee="0.15"))
        pending = apply_event(first, cancel(2, CancelPhase.REQUESTED))
        acknowledged = apply_event(pending, cancel(3, CancelPhase.ACKNOWLEDGED))
        self.assertEqual(acknowledged.status, OrderStatus.CANCEL_ACKNOWLEDGED)
        self.assertEqual(acknowledged.reserved_cash_aud, first.reserved_cash_aud)
        self.assertEqual(acknowledged.released_cash_aud, 0)
        late = apply_event(acknowledged, fill(4, "0.125", fee="0.05"))
        self.assertEqual(late.status, OrderStatus.CANCEL_ACKNOWLEDGED)
        self.assertEqual(late.cash_spent_aud, D("22.835"))
        final = apply_event(late, finalize(5, "1.125", "0.20", "22.835"))
        self.assertEqual(final.status, OrderStatus.CANCELLED)
        self.assertEqual(final.released_cash_aud, D("41.29"))
        self.assertEqual(final.reserved_cash_aud, 0)
        with self.assertRaises(ValueError):
            apply_event(final, fill(6, "1"))

    def test_cancel_without_ack_or_matching_totals_cannot_release(self):
        pending = apply_event(self.state, cancel(1, CancelPhase.REQUESTED))
        with self.assertRaises(ValueError):
            apply_event(pending, finalize(2, "0", "0", "0"))
        ack = apply_event(pending, cancel(2, CancelPhase.ACKNOWLEDGED))
        for evidence in (
            finalize(3, "1", "0", "0"),
            finalize(3, "0", "0.1", "0"),
            finalize(3, "0", "0", "0.1"),
        ):
            with self.assertRaises(ValueError):
                apply_event(ack, evidence)
        final = apply_event(ack, finalize(3, "0", "0", "0"))
        self.assertEqual(final.released_cash_aud, INTENT.cash_commitment_aud)
        with self.assertRaises(ValueError):
            apply_event(self.state, cancel(1, CancelPhase.ACKNOWLEDGED))
        with self.assertRaises(ValueError):
            apply_event(self.state, finalize(1, "0", "0", "0"))

    def test_full_fill_wins_cancel_race_and_finalization_is_idempotent(self):
        pending = apply_event(self.state, cancel(1, CancelPhase.REQUESTED))
        full = apply_event(pending, fill(2, "3.125"))
        self.assertEqual(full.status, OrderStatus.FILLED)
        evidence = finalize(3, "3.125", "0.10", "62.975")
        final = apply_event(full, evidence)
        self.assertEqual(final.status, OrderStatus.RECONCILED)
        self.assertIs(apply_event(final, evidence), final)
        with self.assertRaises(ValueError):
            apply_event(final, cancel(4, CancelPhase.ACKNOWLEDGED))

    def test_identical_synthetic_event_stream_replays_to_same_state(self):
        events = (
            fill(1, "0.5", "20", "0.1"), cancel(2, CancelPhase.REQUESTED),
            cancel(3, CancelPhase.ACKNOWLEDGED), fill(4, "2.625", "20", "0.15"),
            finalize(5, "3.125", "0.25", "62.75"),
        )
        outcomes = []
        for _ in range(2):
            state = open_order(INTENT)
            for event in events:
                state = apply_event(state, event)
            outcomes.append(state)
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[0].status, OrderStatus.RECONCILED)
        self.assertEqual(outcomes[0].released_cash_aud, D("1.375"))

    def test_bounded_large_decimal_products_remain_exact(self):
        proposal = replace(PROPOSAL, quantity=D("1000000000000"),
                           entry_price_aud=D("1000000000000"),
                           cost_buffer_aud=D("1000000000000"))
        state = open_order(PaperOrderIntent(INTENT.order_id, proposal, T))
        large = "1000000000000"
        state = apply_event(state, fill(1, large, large, large))
        expected = "1000000000001000000000000"
        self.assertEqual(state.cash_spent_aud, D(expected))
        final = apply_event(state, finalize(2, large, large, expected))
        self.assertEqual(final.status, OrderStatus.RECONCILED)
        self.assertEqual(final.reserved_cash_aud, 0)
        self.assertEqual(final.released_cash_aud, 0)

    def test_invalid_final_evidence_and_cancel_phase(self):
        event = finalize(1, "0", "0", "0")
        for invalid in (D("NaN"), D("-1"), 0.0, D("0.00000000000000001"),
                        D("1000000000001000000000001")):
            with self.subTest(invalid=invalid), self.assertRaises((TypeError, ValueError)):
                replace(event, cash_spent_aud=invalid)
        with self.assertRaises(TypeError):
            replace(cancel(1, CancelPhase.REQUESTED), phase="requested")

    def test_arithmetic_does_not_depend_on_ambient_decimal_context(self):
        proposal = replace(PROPOSAL, quantity=D("0.12345678"),
                           entry_price_aud=D("19.12345678"),
                           stop_price_aud=D("19"))
        intent = PaperOrderIntent(INTENT.order_id, proposal, T)
        with localcontext() as ctx:
            ctx.prec = 3
            state = open_order(intent)
            event = fill(1, "0.12345678", "19.12345678", "0.00000001")
            state = apply_event(state, event)
            self.assertEqual(state.cash_spent_aud, D("2.3609204065279684"))


if __name__ == "__main__":
    unittest.main()

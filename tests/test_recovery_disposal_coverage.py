"""Additional adversarial recovery and FIFO accounting invariant fixtures."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from itertools import repeat
import json
import unittest
from unittest.mock import patch
from uuid import UUID

from ai_quant.domain import Environment, Scope
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_disposal import DisposalInput, SellFill, TerminalDisposal, _Lot, derive_disposals
from ai_quant.paper_event_replay import encode_event
from ai_quant.paper_recovery import RecoveryKind, RecoveryStatus, replay_recovery, restore_recovery
from ai_quant.recovery_wire import parse_recovery_event, serialize_recovery_event
from tests.financial import test_paper_disposal as fifo
from tests.financial import test_paper_recovery as recovery
from tests.unit import test_recovery_wire as codec

D = Decimal


class RecoveryAdversarialTests(unittest.TestCase):
    def test_intent_and_control_types_cannot_alias_or_escape_fixture(self):
        intent = recovery.INTENT
        paper = recovery.PAPER
        for changes in (
            {"paper_intent": object()},
            {"attempt_id": "not-an-id"},
            {"attempt_id": str(UUID(int=0))},
            {"attempt_id": paper.order_id},
            {"instrument": replace(recovery.INSTRUMENT, venue="external")},
            {"instrument": replace(recovery.INSTRUMENT, base="OTHER")},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(intent, **changes)
        event = recovery.control(1, RecoveryKind.ATTEMPT_RECORDED)
        for changes in (
            {"intent_digest": "not-a-digest"},
            {"scope": "paper"},
            {"sequence": True},
            {"sequence": 0},
            {"kind": "attempt_recorded"},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(event, **changes)
        with self.assertRaises(TypeError):
            replay_recovery(paper, ())
        with self.assertRaises(ValueError):
            replay_recovery(intent, (object(),))
        with self.assertRaises(TypeError):
            restore_recovery(intent, [], replay_recovery(intent, ()).checkpoint_digest)

    def test_pre_attempt_disconnect_and_restart_do_not_create_submission(self):
        intent = recovery.INTENT
        for kind in (RecoveryKind.DISCONNECTED, RecoveryKind.RESTARTED):
            event = recovery.control(1, kind)
            state = replay_recovery(intent, (event,))
            self.assertEqual(state.status, RecoveryStatus.RESERVED)
            self.assertFalse(state.connected)
            self.assertFalse(state.can_resubmit)
            self.assertEqual(state.retained_commitment_aud, D("64.125"))
            with self.assertRaises(ValueError):
                replay_recovery(intent, (event, recovery.control(2, RecoveryKind.ATTEMPT_RECORDED)))
            journal = (event, recovery.control(2, RecoveryKind.RECONNECTED),
                       recovery.control(3, RecoveryKind.ATTEMPT_RECORDED))
            state = replay_recovery(intent, journal)
            self.assertEqual(state.status, RecoveryStatus.UNKNOWN)

    def test_unmatched_reconnect_duplicate_disconnect_and_disconnected_ack_denied(self):
        intent = recovery.INTENT
        with self.assertRaises(ValueError):
            replay_recovery(intent, (recovery.control(1, RecoveryKind.RECONNECTED),))
        journal = (recovery.control(1, RecoveryKind.ATTEMPT_RECORDED),
                   recovery.control(2, RecoveryKind.DISCONNECTED))
        for kind in (RecoveryKind.DISCONNECTED, RecoveryKind.ACK_RECEIVED):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                replay_recovery(intent, (*journal, recovery.control(3, kind)))
        state = replay_recovery(intent, journal)
        self.assertEqual(state.releasable_aud, 0)
        self.assertEqual(state.retained_commitment_aud, D("64.125"))

    def test_regressed_wire_observation_denied_despite_event_sequence(self):
        first, second, *_ = recovery.cancel_stream()
        raw_first = serialize_event_wire(*encode_event(
            first, observed_at=recovery.T+timedelta(seconds=3)))
        raw_second = serialize_event_wire(*encode_event(
            second, observed_at=recovery.T+timedelta(seconds=2)))
        journal = (recovery.control(1, RecoveryKind.ATTEMPT_RECORDED),
                   replace(recovery.control(2, RecoveryKind.WIRE_OBSERVED, wire=raw_first),
                           observed_at=recovery.T+timedelta(seconds=3)))
        next_event = replace(recovery.control(3, RecoveryKind.WIRE_OBSERVED, wire=raw_second),
                             observed_at=recovery.T+timedelta(seconds=4))
        with self.assertRaisesRegex(ValueError, "Out-of-order wire observation"):
            replay_recovery(recovery.INTENT, (*journal, next_event))
        self.assertEqual(replay_recovery(recovery.INTENT, journal).observed_spent_aud, D("20.22"))

    def test_duplicate_transmission_flood_cannot_expand_journal_without_bound(self):
        attempt = recovery.control(1, RecoveryKind.ATTEMPT_RECORDED)
        with self.assertRaisesRegex(ValueError, "excessive"):
            replay_recovery(recovery.INTENT, repeat(attempt, 20001))
        state = replay_recovery(recovery.INTENT, repeat(attempt, 100))
        self.assertEqual(len(state.journal), 1)
        self.assertEqual(state.releasable_aud, 0)


class RecoveryCodecAdversarialTests(unittest.TestCase):
    def test_malformed_json_delimiters_and_huge_integer_refused(self):
        with self.assertRaisesRegex(ValueError, "Unbalanced"):
            parse_recovery_event(b"}")
        raw = serialize_recovery_event(codec.ctl(1, RecoveryKind.ATTEMPT_RECORDED))
        with self.assertRaisesRegex(ValueError, "signed 64-bit"):
            parse_recovery_event(raw.replace(b'"sequence":1',
                                             b'"sequence":999999999999999999999'))
        with self.assertRaises(TypeError):
            serialize_recovery_event(object())

    def test_wire_digest_without_evidence_denied_even_when_rehashed(self):
        raw = serialize_recovery_event(codec.ctl(1, RecoveryKind.ATTEMPT_RECORDED))
        body = json.loads(raw)
        body["wire_digest"] = "0"*64
        with self.assertRaisesRegex(ValueError, "Unexpected digest"):
            parse_recovery_event(codec.rehash(body))

    def test_terminal_aggregate_cash_type_precision_and_range_refused(self):
        _, proof = codec.terminal()
        event = codec.ctl(4, RecoveryKind.RECONCILIATION_CONFIRMED, proof=proof)
        for value in (1.0, D("-1"), D("NaN"), D("0.00000000000000001"),
                      D("1000000000001000000000001")):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                serialize_recovery_event(replace(event, terminal_proof=replace(
                    proof, spend_aud=value)))
        original = json.loads(serialize_recovery_event(event))
        invalid = dict(original["terminal_proof"], reservation_aud="1000000000001000000000001")
        with self.assertRaises(ValueError):
            parse_recovery_event(codec.rehash(dict(original, terminal_proof=invalid)))


class DisposalAdversarialTests(unittest.TestCase):
    def test_disposal_evidence_type_scope_and_numeric_bounds(self):
        item = fifo.sale()
        evidence = item.evidence
        for changes in (
            {"disposal_id": "bad-id"}, {"disposal_id": str(UUID(int=0))},
            {"scope": Scope("fifo", Environment.DEMO)},
            {"instrument": replace(fifo.INSTRUMENT, venue="external")},
            {"fills": list(evidence.fills)},
            {"gross_proceeds_aud": D("NaN")},
            {"gross_proceeds_aud": D("1000000000000000000000000000001")},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(evidence, **changes)
        fill = evidence.fills[0]
        for changes in ({"fill_id": ""}, {"sequence": True}, {"sequence": 0}):
            with self.assertRaises(ValueError):
                replace(fill, **changes)
        with self.assertRaises(ValueError):
            DisposalInput(evidence, "invalid-digest")
        with self.assertRaises(ValueError):
            derive_disposals(Scope("fifo", Environment.DEMO), (), ())

    def test_acquisition_retransmission_preserves_fifo_lot_and_cost(self):
        buy = fifo.buy()
        retransmission = replace(buy, wire_records=(buy.wire_records[0], *buy.wire_records))
        expected = derive_disposals(fifo.SCOPE, (buy,), (fifo.sale(),))
        observed = derive_disposals(fifo.SCOPE, (retransmission, buy), (fifo.sale(),))
        self.assertTrue(observed.known)
        self.assertEqual(expected, observed)
        self.assertEqual(observed.remaining_lots[0].remaining_quantity, D("2"))

    def test_disposal_id_cannot_alias_acquisition_order_or_event(self):
        buy = fifo.buy()
        for collision in (buy.intent.order_id, buy.receipt.settlement_event_id):
            evidence = replace(fifo.sale().evidence, disposal_id=collision)
            report = derive_disposals(fifo.SCOPE, (buy,),
                                     (DisposalInput(evidence, evidence.evidence_digest),))
            self.assertFalse(report.known)
            self.assertEqual(report.unknown_reason, "conflicting_disposal_identity")
            self.assertIsNone(report.realized_pnl_aud)
        malformed = derive_disposals(fifo.SCOPE, (buy,), (object(),))
        self.assertFalse(malformed.known)
        self.assertIsNone(malformed.remaining_cost_basis_aud)

    def test_many_distinct_sell_fills_fail_before_any_partial_balance(self):
        def large(number, count):
            qty = D("0.00000001")
            fills = tuple(SellFill(f"f{number}-{i}", i, fifo.T+timedelta(seconds=10),
                                   qty, D("20"), D("0")) for i in range(1,count+1))
            evidence = TerminalDisposal(str(UUID(int=80000+number)), fifo.SCOPE,
                fifo.INSTRUMENT, qty*count, "filled", fifo.T+timedelta(seconds=11),
                fills, qty*count, qty*count*D("20"), D("0"))
            return DisposalInput(evidence, evidence.evidence_digest)
        report = derive_disposals(fifo.SCOPE, (fifo.buy(),),
                                  (large(1,5000),large(2,5001)))
        self.assertFalse(report.known)
        self.assertEqual(report.unknown_reason,"disposal_evidence_bound")
        self.assertIsNone(report.realized_pnl_aud)
        self.assertEqual(report.remaining_lots,())

    def test_independent_conservation_check_detects_injected_accounting_fault(self):
        original = _Lot.take
        def faulty_take(lot, quantity):
            principal, fee = original(lot, quantity)
            # Simulate a one-unit fixed-point arithmetic corruption after
            # updating the lot; the independent conservation oracle must catch it.
            return principal+1, fee
        with patch.object(_Lot, "take", faulty_take):
            report = derive_disposals(fifo.SCOPE, (fifo.buy(),), (fifo.sale(),))
        self.assertFalse(report.known)
        self.assertEqual(report.unknown_reason, "cost_basis_conservation_failure")
        self.assertIsNone(report.realized_pnl_aud)
        self.assertEqual(report.remaining_lots,())

    def test_internal_fifo_lot_guard_preserves_residual_on_invalid_take(self):
        lot = _Lot("order","fill","synthetic-fifo","TEST/AUD","0"*64,
                   fifo.T,fifo.T,1,3,300,1)
        for invalid in (0,4,-1):
            with self.assertRaises(ValueError):
                lot.take(invalid)
            self.assertEqual(lot.remaining,3)
            self.assertEqual(lot.residual(),(300,1))
        self.assertEqual(lot.take(2),(200,0))
        self.assertEqual(lot.take(1),(100,1))
        self.assertEqual(lot.residual(),(0,0))


if __name__ == "__main__":
    unittest.main()

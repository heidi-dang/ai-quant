"""Lost acknowledgements and reconnect/restart paper recovery oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import CancelEvent, CancelPhase, FillEvent, FinalizeEvent, PaperOrderIntent
from ai_quant.paper_recovery import (
    RecoveryEvent, RecoveryIntent, RecoveryKind, RecoveryStatus,
    replay_recovery, restore_recovery,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("recovery-fixture", Environment.PAPER)
ORDER = str(UUID(int=100))
INSTRUMENT = SpotInstrument("synthetic-recovery", "TEST", "AUD", 8, 8,
                            D("0.00000001"), D("0.00000001"), D("0.00000001"),
                            D("1000"), D("0.00000001"))
PAPER = PaperOrderIntent(ORDER, SpotProposal(
    "proposal", "group", SCOPE, "TEST/AUD", D("3.125"), D("20.12"),
    D("19"), D("1.25"), D("0.8"), T, T + timedelta(seconds=30),
), T)
INTENT = RecoveryIntent(PAPER, INSTRUMENT, str(UUID(int=500)))


def control(seq, kind, *, wire=None, proof=None):
    return RecoveryEvent(str(UUID(int=1000+seq)), SCOPE, ORDER, INTENT.intent_digest,
                         seq, T+timedelta(seconds=seq), kind, wire, proof)


def metadata(seq):
    return str(UUID(int=2000+seq)), SCOPE, ORDER, seq, T+timedelta(seconds=seq)


def wire(event):
    return serialize_event_wire(*encode_event(event, observed_at=event.occurred_at))


def cancel_stream():
    return (
        FillEvent(*metadata(1), "fill-a", D("1"), D("20.12"), D("0.10")),
        CancelEvent(*metadata(2), CancelPhase.REQUESTED),
        CancelEvent(*metadata(3), CancelPhase.ACKNOWLEDGED),
        FillEvent(*metadata(4), "fill-b", D("0.125"), D("20.12"), D("0.10")),
        FinalizeEvent(*metadata(5), D("1.125"), D("0.20"), D("22.835")),
    )


def receipt(events):
    return replay_order(PAPER, [encode_event(item, observed_at=item.occurred_at)
                                for item in events], instrument=INSTRUMENT).settlement


class PaperRecoveryTests(unittest.TestCase):
    def test_lost_ack_and_retry_hold_reservation_no_second_attempt(self):
        attempt = control(1, RecoveryKind.ATTEMPT_RECORDED)
        lost = control(2, RecoveryKind.ACK_LOST)
        state = replay_recovery(INTENT, (attempt, lost, attempt, lost))
        self.assertEqual(state.status, RecoveryStatus.UNKNOWN)
        self.assertEqual(state.retained_commitment_aud, D("64.125"))
        self.assertEqual(state.releasable_aud, 0)
        self.assertFalse(state.can_resubmit)
        self.assertEqual(state, replay_recovery(INTENT, (attempt, lost)))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (attempt, lost, control(3, RecoveryKind.ATTEMPT_RECORDED)))

    def test_full_journal_exact_retransmission_preserves_checkpoint(self):
        digest = INTENT.intent_digest
        events = (control(1, RecoveryKind.ATTEMPT_RECORDED),) + tuple(
            RecoveryEvent(str(UUID(int=1000+seq)), SCOPE, ORDER, digest, seq,
                          T+timedelta(seconds=seq),
                          RecoveryKind.DISCONNECTED if seq%2==0 else RecoveryKind.RECONNECTED)
            for seq in range(2, 10001))
        state = replay_recovery(INTENT, events)
        self.assertEqual(len(state.journal), 10000)
        self.assertEqual(replay_recovery(INTENT, (*events, events[-1])),state)
        with self.assertRaisesRegex(ValueError, "distinct record bound"):
            replay_recovery(INTENT, (*events,control(10001,RecoveryKind.RECONNECTED)))
        with self.assertRaisesRegex(ValueError, "excessive"):
            replay_recovery(INTENT, (events[0],)*20001)

    def test_restart_unacknowledged_attempt_is_unknown_and_checkpoint_verified(self):
        attempt = control(1, RecoveryKind.ATTEMPT_RECORDED)
        state = replay_recovery(INTENT, (attempt,))
        self.assertEqual(state.status, RecoveryStatus.UNKNOWN)
        self.assertEqual(restore_recovery(INTENT, state.journal, state.checkpoint_digest), state)
        with self.assertRaises(ValueError):
            restore_recovery(INTENT, (), state.checkpoint_digest)
        with self.assertRaises(ValueError):
            restore_recovery(INTENT, (replace(attempt, observed_at=T+timedelta(seconds=20)),),
                             state.checkpoint_digest)
        restart = control(2, RecoveryKind.RESTARTED)
        reconnect = control(3, RecoveryKind.RECONNECTED)
        ack = control(4, RecoveryKind.ACK_RECEIVED)
        resumed = replay_recovery(INTENT, (*state.journal, restart, reconnect, ack))
        self.assertEqual(resumed.status, RecoveryStatus.UNKNOWN)
        self.assertTrue(resumed.acknowledged)
        self.assertEqual(resumed.retained_commitment_aud, D("64.125"))

    def test_acknowledged_then_disconnect_reconnect_and_late_ack_remains_unknown(self):
        events = (control(1, RecoveryKind.ATTEMPT_RECORDED),
                  control(2, RecoveryKind.ACK_RECEIVED))
        self.assertEqual(replay_recovery(INTENT, events).status, RecoveryStatus.ACKNOWLEDGED)
        events += (control(3, RecoveryKind.DISCONNECTED),
                   control(4, RecoveryKind.RECONNECTED),
                   control(5, RecoveryKind.ACK_RECEIVED))
        state = replay_recovery(INTENT, events)
        self.assertEqual(state.status, RecoveryStatus.UNKNOWN)
        self.assertTrue(state.connected)
        self.assertEqual(state.releasable_aud, 0)

    def test_late_fill_after_cancel_ack_does_not_release_until_complete_proof(self):
        events = (control(1, RecoveryKind.ATTEMPT_RECORDED),
                  control(2, RecoveryKind.ACK_LOST),
                  control(3, RecoveryKind.DISCONNECTED),
                  control(4, RecoveryKind.RECONNECTED))
        stream = cancel_stream()
        for seq, event in enumerate(stream, 5):
            events += (control(seq, RecoveryKind.WIRE_OBSERVED, wire=wire(event)),)
            state = replay_recovery(INTENT, events)
            self.assertEqual(state.status, RecoveryStatus.UNKNOWN)
            self.assertEqual(state.retained_commitment_aud, D("64.125"))
            self.assertEqual(state.releasable_aud, 0)
            self.assertIsNone(state.settlement)
        proof = receipt(stream)
        final = control(10, RecoveryKind.RECONCILIATION_CONFIRMED, proof=proof)
        state = replay_recovery(INTENT, (*events, final))
        self.assertEqual(state.status, RecoveryStatus.RECONCILED)
        self.assertEqual(state.retained_commitment_aud, 0)
        self.assertEqual(state.releasable_aud, D("41.29"))
        self.assertEqual(state.observed_spent_aud, D("22.835"))
        self.assertEqual(state.settlement, proof)
        self.assertEqual(replay_recovery(INTENT, (*events, final, final)), state)

    def test_partial_cancel_ack_gaps_and_wrong_proof_rejected(self):
        prefix = (control(1, RecoveryKind.ATTEMPT_RECORDED),
                  control(2, RecoveryKind.ACK_LOST))
        stream = cancel_stream()
        proof = receipt(stream)
        observed = tuple(control(seq, RecoveryKind.WIRE_OBSERVED, wire=wire(event))
                         for seq, event in enumerate(stream, 3))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*prefix, *observed[:3],
                                    control(6, RecoveryKind.RECONCILIATION_CONFIRMED, proof=proof)))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*prefix, control(3, RecoveryKind.WIRE_OBSERVED,
                                                       wire=wire(stream[1]))))
        for invalid in (replace(proof, replay_hash="0"*64),
                        replace(proof, spend_aud=D("1")), replace(proof, fee_aud=0.2)):
            with self.assertRaises(ValueError):
                replay_recovery(INTENT, (*prefix, *observed, control(
                    8, RecoveryKind.RECONCILIATION_CONFIRMED, proof=invalid)))

    def test_duplicate_wire_and_conflicting_fill_do_not_change_spend(self):
        prefix = (control(1, RecoveryKind.ATTEMPT_RECORDED),)
        fill = cancel_stream()[0]
        events = (*prefix, control(2, RecoveryKind.WIRE_OBSERVED, wire=wire(fill)),
                  control(3, RecoveryKind.WIRE_OBSERVED, wire=wire(fill)))
        state = replay_recovery(INTENT, events)
        self.assertEqual(state.observed_spent_aud, D("20.22"))
        self.assertEqual(len(state.wire_records), 1)
        conflict = replace(fill, quantity=D("2"))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*events, control(4, RecoveryKind.WIRE_OBSERVED,
                                                      wire=wire(conflict))))
        other = replace(fill, event_id=str(UUID(int=3000)), sequence=2,
                        occurred_at=T+timedelta(seconds=2))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*events, control(4, RecoveryKind.WIRE_OBSERVED,
                                                      wire=wire(other))))

    def test_scope_intent_sequence_timestamp_and_control_conflicts(self):
        attempt = control(1, RecoveryKind.ATTEMPT_RECORDED)
        for event in (replace(attempt, scope=Scope("other", Environment.PAPER)),
                      replace(attempt, order_id=str(UUID(int=101))),
                      replace(attempt, intent_digest="0"*64),
                      replace(attempt, sequence=2),
                      replace(attempt, observed_at=T-timedelta(seconds=1))):
            with self.assertRaises(ValueError):
                replay_recovery(INTENT, (event,))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (attempt, replace(attempt,
                  kind=RecoveryKind.ACK_LOST)))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (control(1, RecoveryKind.ACK_RECEIVED),))

    def test_full_fill_observed_but_no_confirmation_holds_commitment(self):
        fill = FillEvent(*metadata(1), "full", D("3.125"), D("20.12"), D("0.10"))
        final = FinalizeEvent(*metadata(2), D("3.125"), D("0.10"), D("62.975"))
        events = (control(1, RecoveryKind.ATTEMPT_RECORDED),
                  control(2, RecoveryKind.WIRE_OBSERVED, wire=wire(fill)),
                  control(3, RecoveryKind.WIRE_OBSERVED, wire=wire(final)))
        state = replay_recovery(INTENT, events)
        self.assertEqual(state.retained_commitment_aud, D("64.125"))
        self.assertEqual(state.releasable_aud, 0)
        completed = (*events, control(4, RecoveryKind.RECONCILIATION_CONFIRMED,
                                      proof=receipt((fill,final))))
        state = replay_recovery(INTENT, completed)
        self.assertEqual(state.releasable_aud, D("1.15"))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*completed, control(5, RecoveryKind.DISCONNECTED)))

    def test_stale_attempt_and_pre_attempt_or_future_wire_evidence_rejected(self):
        attempt = control(1, RecoveryKind.ATTEMPT_RECORDED)
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (replace(attempt, observed_at=PAPER.proposal.expires_at),))
        late_attempt = replace(attempt, observed_at=T+timedelta(seconds=2))
        observation = replace(control(2, RecoveryKind.WIRE_OBSERVED,
                                     wire=wire(cancel_stream()[0])),
                              observed_at=T+timedelta(seconds=3))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (late_attempt, observation))
        event = replace(cancel_stream()[0], occurred_at=T+timedelta(seconds=5))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (attempt, control(2, RecoveryKind.WIRE_OBSERVED,
                                                       wire=wire(event))))

    def test_disconnect_blocks_confirmation_even_if_complete_evidence_exists(self):
        stream = cancel_stream()
        events = (control(1, RecoveryKind.ATTEMPT_RECORDED),
                  control(2, RecoveryKind.DISCONNECTED))
        events += tuple(control(seq, RecoveryKind.WIRE_OBSERVED, wire=wire(event))
                        for seq,event in enumerate(stream,3))
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, (*events, control(8, RecoveryKind.RECONCILIATION_CONFIRMED,
                                                      proof=receipt(stream))))


if __name__ == "__main__":
    unittest.main()

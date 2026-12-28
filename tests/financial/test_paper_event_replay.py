"""Wire and replay oracles for the synthetic paper lifecycle."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest
from uuid import UUID

from ai_quant.contracts import EventEnvelope
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.paper_event_replay import decode_event, encode_event, replay_order
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus, PaperOrderIntent,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("paper-fixture", Environment.PAPER)
ORDER = str(UUID(int=1000))
PROPOSAL = SpotProposal(
    "proposal", "position", SCOPE, "TEST/AUD", D("3.125"), D("20.12"),
    D("19"), D("1.25"), D("0.80"), T, T + timedelta(seconds=30),
)
INTENT = PaperOrderIntent(ORDER, PROPOSAL, T)


def metadata(seq):
    return str(UUID(int=seq)), SCOPE, ORDER, seq, T + timedelta(seconds=seq)


def fill(seq, quantity="1.125", price="19.850", fee="0.170"):
    return FillEvent(*metadata(seq), f"fill-{seq}", D(quantity), D(price), D(fee))


def cancel(seq, phase):
    return CancelEvent(*metadata(seq), phase)


def final(seq, quantity="1.125", fees="0.170", cash="22.501250"):
    return FinalizeEvent(*metadata(seq), D(quantity), D(fees), D(cash))


def evidence(event):
    return encode_event(event, observed_at=event.occurred_at + timedelta(seconds=1))


def rehash(envelope, payload):
    return EventEnvelope.from_payload(payload, **{
        key: getattr(envelope, key) for key in (
            "schema_version", "event_id", "scope", "occurred_at", "observed_at",
            "source_seq", "correlation_id",
        )
    })


class PaperEventReplayTests(unittest.TestCase):
    def test_codec_round_trips_exact_scale_and_kind(self):
        for event in (fill(1), cancel(2, CancelPhase.REQUESTED), final(3)):
            with self.subTest(event=event):
                envelope, payload = evidence(event)
                self.assertTrue(envelope.verify_payload(payload))
                self.assertEqual(envelope.correlation_id, ORDER)
                self.assertEqual(decode_event(EventEnvelope.from_dict(envelope.to_dict()),
                                              payload), event)
                self.assertEqual(evidence(decode_event(envelope, payload)), (envelope, payload))
        _, payload = evidence(fill(1))
        self.assertEqual(payload["price_aud"], "19.850")
        self.assertEqual(payload["fee_aud"], "0.170")
        _, payload = evidence(final(3))
        self.assertEqual(payload["cash_spent_aud"], "22.501250")

    def test_tampered_payload_and_envelope_metadata_rejected(self):
        envelope, payload = evidence(fill(1))
        with self.assertRaises(ValueError):
            decode_event(envelope, dict(payload, quantity="1.124"))
        for changes in (
            {"event_id": str(UUID(int=2))}, {"source_seq": 2},
            {"scope": Scope("other", Environment.PAPER)},
            {"scope": Scope("paper-fixture", Environment.DEMO)},
            {"correlation_id": str(UUID(int=1001))},
            {"occurred_at": T}, {"observed_at": T + timedelta(seconds=3)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                decode_event(replace(envelope, **changes), payload)

    def test_rehashed_malformed_payloads_rejected(self):
        envelope, payload = evidence(fill(1))
        malformed = [
            dict(payload, kind="unknown"), dict(payload, quantity=1),
            dict(payload, quantity=D("1.125")), dict(payload, quantity="1e0"),
            dict(payload, quantity="01.0"), dict(payload, quantity="0"),
            dict(payload, fee_aud="-0"), dict(payload, fee_aud="0.000000001"),
            dict(payload, price_aud="NaN"), dict(payload, unexpected="field"),
            {key: value for key, value in payload.items() if key != "fill_id"},
            dict(payload, sequence=True), dict(payload, schema_version=True),
            dict(payload, sleeve="other"), dict(payload, order_id="other"),
            dict(payload, occurred_at="2026-01-01T00:00:01Z"),
        ]
        for invalid in malformed:
            with self.subTest(invalid=invalid), self.assertRaises((TypeError, ValueError)):
                decode_event(rehash(envelope, invalid), invalid)
        env, body = evidence(cancel(1, CancelPhase.REQUESTED))
        for invalid in (dict(body, phase="other"), dict(body, phase=1)):
            with self.assertRaises((TypeError, ValueError)):
                decode_event(rehash(env, invalid), invalid)
        env, body = evidence(final(1))
        for cash in ("-1", "1e2", "0.00000000000000001", "1000000000001000000000001", 0):
            invalid = dict(body, cash_spent_aud=cash)
            with self.assertRaises((TypeError, ValueError)):
                decode_event(rehash(env, invalid), invalid)

    def test_paper_only_and_uuid_identity_at_wire_boundary(self):
        event = fill(1)
        for changes in (
            {"event_id": "legacy-event"}, {"order_id": "legacy-order"},
            {"scope": Scope("paper-fixture", Environment.DEMO)},
        ):
            with self.assertRaises(ValueError):
                evidence(replace(event, **changes))
        envelope, payload = evidence(event)
        nonpaper_scope = Scope("paper-fixture", Environment.DEMO)
        invalid = dict(payload, environment="demo")
        with self.assertRaises(ValueError):
            decode_event(rehash(replace(envelope, scope=nonpaper_scope), invalid), invalid)
        with self.assertRaises(ValueError):
            replay_order(PaperOrderIntent("legacy-order", PROPOSAL, T), ())

    def test_partial_and_acknowledged_never_offer_settlement(self):
        first = evidence(fill(1))
        request = evidence(cancel(2, CancelPhase.REQUESTED))
        ack = evidence(cancel(3, CancelPhase.ACKNOWLEDGED))
        for events, status in (
            ((), OrderStatus.OPEN), ((first,), OrderStatus.PARTIALLY_FILLED),
            ((first, request, ack), OrderStatus.CANCEL_ACKNOWLEDGED),
        ):
            result = replay_order(INTENT, events)
            self.assertEqual(result.state.status, status)
            self.assertIsNone(result.settlement)
            self.assertEqual(result.state.released_cash_aud, 0)
        full = evidence(fill(1, "3.125", "20.12", "0.1"))
        result = replay_order(INTENT, (full,))
        self.assertEqual(result.state.status, OrderStatus.FILLED)
        self.assertIsNone(result.settlement)

    def test_terminal_cancellation_receipt_and_exact_retry_hash(self):
        events = (
            evidence(fill(1)), evidence(cancel(2, CancelPhase.REQUESTED)),
            evidence(cancel(3, CancelPhase.ACKNOWLEDGED)), evidence(final(4)),
        )
        result = replay_order(INTENT, events)
        receipt = result.settlement
        self.assertEqual(receipt.status, OrderStatus.CANCELLED)
        self.assertEqual(receipt.terminal_status, "cancelled")
        self.assertEqual(receipt.settlement_event_id, events[-1][0].event_id)
        self.assertEqual(receipt.spend_aud, D("22.33125"))
        self.assertEqual(receipt.fee_aud, D("0.170"))
        self.assertEqual(receipt.order_id, ORDER)
        self.assertEqual(receipt.scope, SCOPE)
        self.assertEqual(receipt.replay_hash, result.replay_hash)
        self.assertEqual(receipt.reservation_aud, D("64.125"))
        self.assertEqual(receipt.spent_aud, D("22.50125"))
        self.assertEqual(receipt.releasable_aud, D("41.62375"))
        with localcontext() as ctx:
            ctx.prec = 3
            delivered_twice = replay_order(INTENT, (events[0], *events, events[-1]))
        self.assertEqual(delivered_twice, result)
        self.assertEqual(len(result.replay_hash), 64)

    def test_reordered_gap_conflict_wrong_order_and_double_fill_rejected(self):
        first = evidence(fill(1))
        second = evidence(fill(2))
        for events in (
            (second, first), (first, evidence(fill(3))),
            (first, evidence(replace(fill(1), quantity=D("1")))),
            (first, evidence(replace(fill(2), fill_id="fill-1"))),
            (first, evidence(replace(fill(2), order_id=str(UUID(int=1001))))),
            (first, evidence(replace(fill(2), scope=Scope("other", Environment.PAPER)))),
        ):
            with self.subTest(events=events), self.assertRaises(ValueError):
                replay_order(INTENT, events)
        env, payload = first
        later_observation = encode_event(fill(1), observed_at=env.observed_at + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            replay_order(INTENT, (first, later_observation))

    def test_full_fill_settlement_and_mismatched_evidence_rejected(self):
        first = evidence(fill(1, "3.125", "20.12", "0.10"))
        with self.assertRaises(ValueError):
            replay_order(INTENT, (first, evidence(final(2, "3.125", "0.10", "62.976"))))
        complete = evidence(final(2, "3.125", "0.10", "62.975"))
        result = replay_order(INTENT, (first, complete))
        self.assertEqual(result.settlement.status, OrderStatus.RECONCILED)
        self.assertEqual(result.settlement.terminal_status, "filled")
        self.assertEqual(result.settlement.spend_aud, D("62.875"))
        self.assertEqual(result.settlement.fee_aud, D("0.10"))
        self.assertEqual(result.settlement.releasable_aud, D("1.15"))
        with self.assertRaises(ValueError):
            replay_order(INTENT, (first, complete, evidence(fill(3))))

    def test_replay_hash_binds_intent_metadata_and_observation(self):
        first = evidence(fill(1))
        baseline = replay_order(INTENT, (first,)).replay_hash
        changed_intent = replace(INTENT, proposal=replace(PROPOSAL, win_probability=D("0.81")))
        self.assertNotEqual(replay_order(changed_intent, (first,)).replay_hash, baseline)
        later = encode_event(fill(1), observed_at=T + timedelta(seconds=10))
        self.assertNotEqual(replay_order(INTENT, (later,)).replay_hash, baseline)
        self.assertNotEqual(replay_order(INTENT, ()).replay_hash, baseline)
        _, payload = first
        reordered_keys = dict(reversed(tuple(payload.items())))
        self.assertEqual(replay_order(INTENT, ((first[0], reordered_keys),)).replay_hash,
                         baseline)

    def test_exact_principal_receipt_under_low_ambient_precision(self):
        intent = replace(INTENT, proposal=replace(
            PROPOSAL, quantity=D("0.12345678"), entry_price_aud=D("19.12345678"),
        ))
        events = (
            evidence(fill(1, "0.12345678", "19.12345678", "0.00000001")),
            evidence(final(2, "0.12345678", "0.00000001", "2.3609204065279684")),
        )
        # Independent integer oracle: 12345678 * 1912345678 / 10**16.
        with localcontext() as context:
            context.prec = 3
            receipt = replay_order(intent, events).settlement
        self.assertEqual(receipt.spend_aud, D("2.3609203965279684"))
        self.assertEqual(receipt.fee_aud, D("0.00000001"))
        self.assertEqual(receipt.spent_aud, D("2.3609204065279684"))
        self.assertEqual(receipt.releasable_aud, D("1.24999999"))

    def test_cancel_without_fill_releases_only_after_final_evidence(self):
        events = (
            evidence(cancel(1, CancelPhase.REQUESTED)),
            evidence(cancel(2, CancelPhase.ACKNOWLEDGED)),
            evidence(final(3, "0", "0", "0")),
        )
        self.assertIsNone(replay_order(INTENT, events[:2]).settlement)
        receipt = replay_order(INTENT, events).settlement
        self.assertEqual(receipt.terminal_status, "cancelled")
        self.assertEqual(receipt.spend_aud, 0)
        self.assertEqual(receipt.fee_aud, 0)
        self.assertEqual(receipt.releasable_aud, receipt.reservation_aud)

    def test_final_cash_supports_sixteen_places_and_large_aggregate(self):
        for value in ("0.0000000000000001", "1000000000001000000000000"):
            event = final(1, "0", "0", value)
            env, payload = evidence(event)
            self.assertEqual(payload["cash_spent_aud"], value)
            self.assertEqual(decode_event(env, payload), event)


if __name__ == "__main__":
    unittest.main()

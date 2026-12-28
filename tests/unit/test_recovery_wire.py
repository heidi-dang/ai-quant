"""Canonical persistence codec for immutable synthetic recovery controls."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument, canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent, OrderStatus, PaperOrderIntent
from ai_quant.paper_recovery import RecoveryEvent, RecoveryIntent, RecoveryKind, replay_recovery
from ai_quant.recovery_wire import (
    MAX_RECOVERY_WIRE_BYTES, MAX_RECOVERY_WIRE_DEPTH,
    parse_recovery_event, serialize_recovery_event,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("wire-recovery", Environment.PAPER)
ORDER = str(UUID(int=100))
INSTRUMENT = SpotInstrument("synthetic-recovery", "TEST", "AUD", 8, 8,
                            D("0.00000001"), D("0.00000001"), D("0.00000001"),
                            D("1000"), D("0.00000001"))
PAPER = PaperOrderIntent(ORDER, SpotProposal(
    "proposal", "group", SCOPE, "TEST/AUD", D("0.12345678"), D("19.12345678"),
    D("19"), D("1.25"), D("0.8"), T, T+timedelta(seconds=30),
), T)
INTENT = RecoveryIntent(PAPER, INSTRUMENT, str(UUID(int=500)))


def ctl(seq, kind, wire_record=None, proof=None):
    return RecoveryEvent(str(UUID(int=1000+seq)), SCOPE, ORDER, INTENT.intent_digest,
                         seq, T+timedelta(seconds=seq), kind, wire_record, proof)


def terminal():
    fill = FillEvent(str(UUID(int=201)), SCOPE, ORDER, 1, T+timedelta(seconds=1),
                     "fill-1", D("0.12345678"), D("19.12345678"), D("0.00000001"))
    final = FinalizeEvent(str(UUID(int=202)), SCOPE, ORDER, 2, T+timedelta(seconds=2),
                          D("0.12345678"), D("0.00000001"), D("2.3609204065279684"))
    pairs = tuple(encode_event(event, observed_at=event.occurred_at) for event in (fill, final))
    return tuple(serialize_event_wire(*pair) for pair in pairs), replay_order(
        PAPER, pairs, instrument=INSTRUMENT).settlement


def rehash(payload):
    result = dict(payload)
    result.pop("event_hash", None)
    result["event_hash"] = canonical_hash(result)
    return canonical_json(result)


class RecoveryWireTests(unittest.TestCase):
    def setUp(self):
        self.attempt = ctl(1, RecoveryKind.ATTEMPT_RECORDED)
        self.raw = serialize_recovery_event(self.attempt)
        self.wires, self.proof = terminal()

    def test_control_wire_proof_roundtrip_and_exact_replay(self):
        controls = (
            self.attempt, ctl(2, RecoveryKind.ACK_LOST),
            ctl(3, RecoveryKind.WIRE_OBSERVED, self.wires[0]),
            ctl(4, RecoveryKind.WIRE_OBSERVED, self.wires[1]),
            ctl(5, RecoveryKind.RECONCILIATION_CONFIRMED, proof=self.proof),
        )
        decoded = tuple(parse_recovery_event(serialize_recovery_event(item))
                        for item in controls)
        self.assertEqual(decoded, controls)
        self.assertEqual(replay_recovery(INTENT, decoded), replay_recovery(INTENT, controls))
        raw = serialize_recovery_event(controls[2])
        body = json.loads(raw)
        self.assertEqual(body["wire_record"].encode("utf-8"), self.wires[0])
        self.assertEqual(body["wire_digest"], sha256(self.wires[0]).hexdigest())
        proof_body = json.loads(serialize_recovery_event(controls[-1]))["terminal_proof"]
        self.assertEqual(proof_body["spend_aud"], "2.3609203965279684")
        self.assertEqual(proof_body["spent_aud"], "2.3609204065279684")
        self.assertEqual(serialize_recovery_event(decoded[-1]),
                         serialize_recovery_event(controls[-1]))

    def test_top_level_metadata_and_hash_integrity(self):
        body = json.loads(self.raw)
        self.assertEqual(body["event_id"], self.attempt.event_id)
        self.assertEqual(body["order_id"], ORDER)
        self.assertEqual(body["intent_digest"], INTENT.intent_digest)
        self.assertEqual(body["scope"], {"sleeve":"wire-recovery","environment":"paper"})
        checksum = body.pop("event_hash")
        self.assertEqual(checksum, canonical_hash(body))
        body["event_hash"] = checksum
        body["sequence"] = 2
        with self.assertRaisesRegex(ValueError, "digest"):
            parse_recovery_event(canonical_json(body))

    def test_duplicate_keys_and_noncanonical_forms_rejected(self):
        for raw in (
            self.raw.replace(b'"sequence":1', b'"sequence":1,"sequence":1'),
            self.raw.replace(b'"sequence":1', b'"sequence":1,"\\u0073equence":1'),
            self.raw.replace(b'"sleeve":"wire-recovery"',
                             b'"sleeve":"wire-recovery","sleeve":"wire-recovery"'),
        ):
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                parse_recovery_event(raw)
        for raw in (b" "+self.raw, self.raw+b"\n", self.raw.replace(
                b'"kind":"attempt_recorded"', b'"kind":"\\u0061ttempt_recorded"')):
            with self.assertRaises(ValueError):
                parse_recovery_event(raw)

    def test_bytes_bounds_utf8_and_numeric_rejection(self):
        for value in (b"1.0", b"1e0", b"NaN", b"Infinity", b"9223372036854775808",
                      b"-9223372036854775809", b"true"):
            with self.assertRaises(ValueError):
                parse_recovery_event(self.raw.replace(b'"sequence":1', b'"sequence":'+value))
        with self.assertRaisesRegex(ValueError, "size"):
            parse_recovery_event(b"x"*(MAX_RECOVERY_WIRE_BYTES+1))
        with self.assertRaisesRegex(ValueError, "depth"):
            parse_recovery_event(b"["*(MAX_RECOVERY_WIRE_DEPTH+1)+b"]"*(MAX_RECOVERY_WIRE_DEPTH+1))
        for raw in (b"\xff"+self.raw, b"\xef\xbb\xbf"+self.raw, self.raw[:-1]):
            with self.assertRaises(ValueError):
                parse_recovery_event(raw)
        with self.assertRaises(TypeError):
            parse_recovery_event(bytearray(self.raw))

    def test_rehashed_invalid_ids_timestamps_fields_scope_rejected(self):
        body = json.loads(self.raw)
        for change in (
            {"event_id":"unknown"}, {"event_id":str(UUID(int=0))},
            {"order_id":"bad"}, {"intent_digest":"0"*63}, {"sequence":True},
            {"schema_version":True}, {"schema_version":2}, {"kind":"unknown"},
            {"scope":{"sleeve":"wire-recovery","environment":"demo"}},
            {"observed_at":"2026-02-31T00:00:01.000000Z"},
            {"observed_at":"2026-01-01T00:00:01Z"}, {"unexpected":"field"},
        ):
            with self.subTest(change=change), self.assertRaises((TypeError,ValueError)):
                parse_recovery_event(rehash(dict(body,**change)))
        del body["scope"]
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(body))

    def test_inner_wire_tamper_and_metadata_binding_rejected(self):
        body = json.loads(serialize_recovery_event(ctl(2,RecoveryKind.WIRE_OBSERVED,self.wires[0])))
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(dict(body, wire_digest="0"*64)))
        tampered = body["wire_record"].replace('"quantity":"0.12345678"',
                                               '"quantity":"0.12345677"')
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(dict(body,wire_record=tampered,
                                             wire_digest=sha256(tampered.encode()).hexdigest())))
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(dict(body, order_id=str(UUID(int=110)))))
        body["wire_record"] = " " + body["wire_record"]
        body["wire_digest"] = sha256(body["wire_record"].encode()).hexdigest()
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(body))

    def test_terminal_proof_strict_financial_strings_and_conservation(self):
        event = ctl(4,RecoveryKind.RECONCILIATION_CONFIRMED,proof=self.proof)
        body = json.loads(serialize_recovery_event(event))
        proof = body["terminal_proof"]
        for change in (
            {"spend_aud":"1e0"}, {"spend_aud":"01.0"}, {"spend_aud":1},
            {"spend_aud":"NaN"}, {"fee_aud":"-0"}, {"fee_aud":"0.000000001"},
            {"spent_aud":"0.00000000000000001"}, {"spent_aud":"2"},
            {"reservation_aud":"0"}, {"replay_hash":"z"*64},
            {"status":"filled"}, {"terminal_status":"cancelled"},
            {"settlement_event_id":"bad"}, {"order_id":str(UUID(int=101))},
        ):
            changed = dict(body,terminal_proof=dict(proof,**change))
            with self.subTest(change=change), self.assertRaises((TypeError,ValueError)):
                parse_recovery_event(rehash(changed))
        with self.assertRaises((TypeError,ValueError)):
            serialize_recovery_event(replace(event,terminal_proof=replace(self.proof,fee_aud=0.1)))
        with self.assertRaises(ValueError):
            serialize_recovery_event(replace(event,terminal_proof=replace(
                self.proof,status=OrderStatus.CANCELLED)))

    def test_terminal_proof_duplicate_and_missing_fields_rejected(self):
        event = ctl(4, RecoveryKind.RECONCILIATION_CONFIRMED, proof=self.proof)
        raw = serialize_recovery_event(event)
        duplicate = raw.replace(b'"terminal_status":"filled"',
                                b'"terminal_status":"filled","terminal_status":"filled"')
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_recovery_event(duplicate)
        body = json.loads(raw)
        del body["terminal_proof"]["fee_aud"]
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(body))

    def test_receipt_codec_does_not_claim_independent_replay_authenticity(self):
        # A mathematically coherent and correctly scoped receipt may still
        # describe different evidence; the lifecycle verifier must reject it.
        bad_proof = replace(self.proof, replay_hash="0"*64)
        event = ctl(4, RecoveryKind.RECONCILIATION_CONFIRMED, proof=bad_proof)
        reparsed = parse_recovery_event(serialize_recovery_event(event))
        self.assertEqual(reparsed.terminal_proof, bad_proof)
        controls = (self.attempt, ctl(2, RecoveryKind.WIRE_OBSERVED, self.wires[0]),
                    ctl(3, RecoveryKind.WIRE_OBSERVED, self.wires[1]), reparsed)
        with self.assertRaises(ValueError):
            replay_recovery(INTENT, controls)

    def test_null_evidence_kind_and_scope_mismatch_rejected(self):
        body = json.loads(self.raw)
        changed = dict(body,wire_record=self.wires[0].decode(),
                       wire_digest=sha256(self.wires[0]).hexdigest())
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(changed))
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(dict(body, kind="wire_observed")))
        with self.assertRaises(ValueError):
            parse_recovery_event(rehash(dict(body, kind="reconciliation_confirmed")))
        with self.assertRaises(ValueError):
            serialize_recovery_event(replace(self.attempt,scope=Scope("wire-recovery",Environment.DEMO)))


if __name__ == "__main__":
    unittest.main()

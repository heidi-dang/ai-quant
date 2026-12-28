"""Adversarial byte-level tests for canonical paper event evidence."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import unittest
from uuid import UUID

from ai_quant.contracts import canonical_json
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import (
    MAX_WIRE_BYTES, MAX_WIRE_DEPTH, parse_event_wire, serialize_event_wire,
)
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, PaperOrderIntent,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("wire-fixture", Environment.PAPER)
ORDER = str(UUID(int=500))
INTENT = PaperOrderIntent(ORDER, SpotProposal(
    "proposal", "group", SCOPE, "TEST/AUD", D("0.12345678"), D("19.12345678"),
    D("19"), D("1.25"), D("0.8"), T, T + timedelta(seconds=30),
), T)


def metadata(sequence):
    return str(UUID(int=sequence)), SCOPE, ORDER, sequence, T + timedelta(seconds=sequence)


def evidence(event):
    return encode_event(event, observed_at=event.occurred_at + timedelta(seconds=1))


def filled():
    return FillEvent(*metadata(1), "fill-1", D("0.12345678"), D("19.12345678"),
                     D("0.00000001"))


def finalized():
    return FinalizeEvent(*metadata(2), D("0.12345678"), D("0.00000001"),
                         D("2.3609204065279684"))


class EventWireTests(unittest.TestCase):
    def setUp(self):
        self.envelope, self.payload = evidence(filled())
        self.raw = serialize_event_wire(self.envelope, self.payload)

    def test_exact_canonical_roundtrip_and_detached_payload(self):
        for event in (
            filled(), finalized(), CancelEvent(*metadata(1), CancelPhase.REQUESTED),
            CancelEvent(*metadata(2), CancelPhase.ACKNOWLEDGED),
        ):
            with self.subTest(event=event):
                envelope, payload = evidence(event)
                raw = serialize_event_wire(envelope, payload)
                self.assertEqual(raw, canonical_json({"envelope": envelope.to_dict(),
                                                      "payload": payload}))
                decoded = parse_event_wire(raw)
                self.assertEqual(decoded.envelope, envelope)
                self.assertEqual(decoded.event, event)
                self.assertEqual(decoded.wire_digest, sha256(raw).hexdigest())
                self.assertEqual(decoded.wire_bytes, raw)
                self.assertEqual(decoded.to_pair(), (envelope, payload))
                self.assertEqual(serialize_event_wire(*decoded.to_pair()), raw)
                detached = decoded.to_pair()[1]
                detached["kind"] = "tampered"
                self.assertEqual(decoded.to_pair()[1], payload)
                with self.assertRaises(FrozenInstanceError):
                    decoded.wire_bytes = b"changed"
        self.assertIn(b'"cash_spent_aud":"2.3609204065279684"',
                      serialize_event_wire(*evidence(finalized())))

    def test_replay_pair_uses_exact_same_evidence(self):
        pairs = [evidence(filled()), evidence(finalized())]
        restored = [parse_event_wire(serialize_event_wire(*pair)).to_pair() for pair in pairs]
        self.assertEqual(replay_order(INTENT, pairs), replay_order(INTENT, restored))
        self.assertEqual(replay_order(INTENT, restored).settlement.spend_aud,
                         D("2.3609203965279684"))

    def test_duplicate_keys_rejected_at_every_object_level(self):
        attacks = (
            self.raw.replace(b'{"envelope":', b'{"envelope":{},"envelope":', 1),
            self.raw.replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1', 1),
            self.raw.replace(b'"sleeve":"wire-fixture"',
                             b'"sleeve":"wire-fixture","sleeve":"wire-fixture"', 1),
            self.raw.replace(b'"kind":"fill"', b'"kind":"fill","kind":"fill"', 1),
            self.raw.replace(b'"kind":"fill"', b'"kind":"fill","\\u006bind":"fill"', 1),
        )
        for raw in attacks:
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "Duplicate"):
                parse_event_wire(raw)

    def test_noncanonical_whitespace_order_and_escape_rejected(self):
        parsed = json.loads(self.raw)
        alternate_order = json.dumps(
            {"payload": parsed["payload"], "envelope": parsed["envelope"]},
            separators=(",", ":"), sort_keys=False,
        ).encode("utf-8")
        for raw in (
            b" " + self.raw, self.raw + b"\n", alternate_order,
            self.raw.replace(b'"kind":"fill"', b'"kind":"\\u0066ill"'),
            self.raw.replace(b'"source_seq":1', b'"source_seq":01'),
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_event_wire(raw)

    def test_unsupported_numbers_nonfinite_overflow_and_negative_zero(self):
        for text in (b"1.0", b"1e0", b"NaN", b"Infinity", b"-Infinity",
                     b"9223372036854775808", b"-9223372036854775809",
                     b"999999999999999999999999999999999999999999999999", b"-0", b"true"):
            with self.subTest(text=text), self.assertRaises((TypeError, ValueError)):
                parse_event_wire(self.raw.replace(b'"source_seq":1', b'"source_seq":' + text))

    def test_invalid_utf8_bom_surrogate_and_raw_type(self):
        for raw in (
            b"\xff" + self.raw, b"\xef\xbb\xbf" + self.raw,
            self.raw.replace(b'"fill_id":"fill-1"', b'"fill_id":"\\ud800"'),
            self.raw + b"\x00", b"", self.raw[:-1],
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_event_wire(raw)
        for raw in (self.raw.decode("utf-8"), bytearray(self.raw), memoryview(self.raw)):
            with self.assertRaises(TypeError):
                parse_event_wire(raw)

    def test_oversized_and_deep_documents_rejected_before_decoding(self):
        with self.assertRaisesRegex(ValueError, "size"):
            parse_event_wire(b" " * (MAX_WIRE_BYTES + 1))
        nested = b"[" * (MAX_WIRE_DEPTH + 1) + b"0" + b"]" * (MAX_WIRE_DEPTH + 1)
        with self.assertRaisesRegex(ValueError, "depth"):
            parse_event_wire(nested)
        with self.assertRaisesRegex(ValueError, "depth"):
            parse_event_wire(b"[" * 1000 + b"]" * 1000)
        self.assertLess(len(self.raw), MAX_WIRE_BYTES)
        with self.assertRaisesRegex(ValueError, "bounds"):
            serialize_event_wire(self.envelope,
                                 dict(self.payload, fill_id="x" * (MAX_WIRE_BYTES + 1)))

    def test_brackets_and_escaped_quotes_inside_string_not_structural_depth(self):
        parsed = json.loads(self.raw)
        # Invalid identifier is caught by event validation rather than a
        # mistaken bracket-depth error in the bounded lexical scan.
        parsed["payload"]["fill_id"] = '[[[[[{\\"}}]]]]]'
        with self.assertRaisesRegex(ValueError, "digest"):
            parse_event_wire(canonical_json(parsed))

    def test_hash_tamper_scope_order_and_sequence_mismatch(self):
        for key, value in (
            ("quantity", "0.12345677"), ("fill_id", "other-fill"),
            ("sleeve", "other"), ("environment", "demo"), ("sequence", 2),
            ("order_id", str(UUID(int=501))),
        ):
            parsed = json.loads(self.raw)
            parsed["payload"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse_event_wire(canonical_json(parsed))
        parsed = json.loads(self.raw)
        parsed["envelope"]["payload_hash"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "digest"):
            parse_event_wire(canonical_json(parsed))
        parsed = json.loads(self.raw)
        parsed["envelope"]["scope"]["sleeve"] = "other"
        with self.assertRaises(ValueError):
            parse_event_wire(canonical_json(parsed))
        with self.assertRaises(ValueError):
            serialize_event_wire(self.envelope, dict(self.payload, quantity="0.12345677"))

    def test_impossible_timestamps_and_noncanonical_formats(self):
        for value in (
            "2026-02-30T00:00:01.000000Z", "2026-01-01T00:00:60.000000Z",
            "2026-01-01T00:00:01Z", "2026-01-01T00:00:01.000000+00:00",
            "2026-01-01T00:00:01.000000", "2026-01-01T00:00:01.000000+01:00",
        ):
            parsed = json.loads(self.raw)
            parsed["envelope"]["occurred_at"] = value
            parsed["payload"]["occurred_at"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_event_wire(canonical_json(parsed))
        parsed = json.loads(self.raw)
        parsed["envelope"]["observed_at"] = "2025-12-31T23:59:59.000000Z"
        with self.assertRaises(ValueError):
            parse_event_wire(canonical_json(parsed))

    def test_missing_extra_fields_and_unsupported_root_shapes(self):
        for raw in (b"[]", b"null", b"{}", b"42", b'{"envelope":null,"payload":null}'):
            with self.assertRaises((TypeError, ValueError)):
                parse_event_wire(raw)
        for location in ("root", "envelope", "payload"):
            parsed = json.loads(self.raw)
            target = parsed if location == "root" else parsed[location]
            target["unexpected"] = "value"
            with self.subTest(location=location), self.assertRaises(ValueError):
                parse_event_wire(canonical_json(parsed))
        parsed = json.loads(self.raw)
        del parsed["payload"]["fill_id"]
        with self.assertRaises(ValueError):
            parse_event_wire(canonical_json(parsed))


if __name__ == "__main__":
    unittest.main()

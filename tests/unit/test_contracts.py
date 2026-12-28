from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import unittest

from ai_quant.contracts import (
    EventEnvelope, SpotInstrument, canonical_json, canonical_hash,
)
from ai_quant.domain import Environment, Scope


UTC = datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc)
EVENT = "c09ba36e-3d98-43a4-a5b4-e4849900a47a"
CORRELATION = "08e80d66-1d5c-454d-a87b-ef9b6ed145ae"
SCOPE = Scope("paper-1", Environment.PAPER)


def event(**overrides):
    values = dict(schema_version=1, event_id=EVENT, scope=SCOPE, occurred_at=UTC,
                  observed_at=UTC, source_seq=0, correlation_id=CORRELATION)
    values.update(overrides)
    return EventEnvelope.from_payload({"quantity": Decimal("0.00000001")}, **values)


def instrument(**overrides):
    values = dict(venue="fixture", base="BTC", quote="AUD",
                  price_precision=2, quantity_precision=8,
                  tick_size=Decimal("0.01"), lot_size=Decimal("0.000001"),
                  min_quantity=Decimal("0.00001"), max_quantity=Decimal("10"),
                  min_notional_aud=Decimal("5"))
    values.update(overrides)
    return SpotInstrument(**values)


class AliasString(str):
    """A runtime object is not a literal string in a strict wire contract."""


class CanonicalTests(unittest.TestCase):
    def test_exact_encoding_and_hash(self):
        payload = {"z": [Decimal("1.2300"), True, None], "a": UTC}
        expected = b'{"a":"2026-01-01T00:00:00.123456Z","z":["1.2300",true,null]}'
        self.assertEqual(canonical_json(payload), expected)
        self.assertEqual(canonical_hash(payload), hashlib.sha256(expected).hexdigest())
        self.assertEqual(canonical_hash(dict(reversed(list(payload.items())))),
                         canonical_hash(payload))

    def test_decimal_encoding_ignores_ambient_context(self):
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(canonical_json(Decimal("1000000000000")),
                             b'"1000000000000"')
            self.assertEqual(canonical_json(Decimal("1E-8")), b'"0.00000001"')

    def test_reject_unsupported_and_invalid_exact_values(self):
        for value in (1.0, float("nan"), {1: "value"}, object(), b"bytes",
                      Decimal("NaN"), Decimal("Infinity"), Decimal("-0"),
                      Decimal("0.000000001"), Decimal("0E+999999"),
                      datetime(2026, 1, 1), {"a": [1.5]}):
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                canonical_json(value)

    def test_utf8_and_bounded_integers(self):
        self.assertEqual(canonical_json({"é": 2**63 - 1}),
                         '{"é":9223372036854775807}'.encode("utf-8"))
        with self.assertRaises(ValueError):
            canonical_json(2**63)
        nested = []
        for _ in range(65):
            nested = [nested]
        with self.assertRaises(ValueError):
            canonical_json(nested)

    def test_reject_cyclic_payload(self):
        value = []
        value.append(value)
        with self.assertRaises(ValueError):
            canonical_json(value)


class EventTests(unittest.TestCase):
    def test_roundtrip_and_payload_verification(self):
        envelope = event()
        self.assertEqual(envelope, EventEnvelope.from_dict(json.loads(canonical_json(
            envelope.to_dict()))))
        self.assertTrue(envelope.verify_payload({"quantity": "0.00000001"}))
        self.assertFalse(envelope.verify_payload({"quantity": "0.00000002"}))
        self.assertEqual(envelope.to_dict()["scope"],
                         {"sleeve": "paper-1", "environment": "paper"})

    def test_immutable_and_does_not_store_mutable_payload(self):
        payload = {"nested": [Decimal("1")]}
        envelope = EventEnvelope.from_payload(
            payload, schema_version=1, event_id=EVENT, scope=SCOPE,
            occurred_at=UTC, observed_at=UTC, source_seq=0, correlation_id=CORRELATION)
        payload["nested"].append("tampered")
        self.assertFalse(envelope.verify_payload(payload))
        with self.assertRaises(FrozenInstanceError):
            envelope.source_seq = 1

    def test_invalid_envelope_fields_fail_closed(self):
        for overrides in ({"schema_version": True}, {"schema_version": 2},
                          {"event_id": "invalid"}, {"event_id": EVENT.upper()},
                          {"correlation_id": None}, {"scope": "paper"},
                          {"occurred_at": datetime(2026, 1, 1)},
                          {"observed_at": UTC - timedelta(microseconds=1)},
                          {"observed_at": UTC.astimezone(timezone(timedelta(hours=1)))},
                          {"source_seq": True}, {"source_seq": -1},
                          {"source_seq": 2**63}):
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                event(**overrides)
        with self.assertRaises(ValueError):
            replace(event(), payload_hash="g" * 64)
        with self.assertRaises(ValueError):
            event(event_id="00000000-0000-0000-0000-000000000000")
        with self.assertRaises(ValueError):
            replace(event(), payload_hash="A" * 64)
        self.assertEqual(event(source_seq=2**63 - 1).source_seq, 2**63 - 1)

    def test_wire_requires_explicit_scope_and_canonical_format(self):
        envelope = event().to_dict()
        for key in envelope:
            malformed = dict(envelope)
            del malformed[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                EventEnvelope.from_dict(malformed)
        for changes in ({"unexpected": 1}, {"scope": {"sleeve": "paper-1"}},
                        {"observed_at": "2026-01-01T00:00:00.123456+00:00"},
                        {"scope": {"sleeve": "paper-1", "environment": "unknown"}}):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                EventEnvelope.from_dict(envelope | changes)


class InstrumentTests(unittest.TestCase):
    def test_spot_metadata_roundtrip(self):
        value = instrument()
        self.assertEqual(value.symbol, "BTC/AUD")
        self.assertEqual(value, SpotInstrument.from_dict(json.loads(canonical_json(
            value.to_dict()))))
        self.assertEqual(value.to_dict()["lot_size"], "0.000001")
        self.assertEqual(value.to_dict()["product"], "spot")
        self.assertEqual(value.to_dict()["settlement"], "AUD")

    def test_wire_rejects_nonliteral_constant_strings(self):
        for field in ("product", "settlement", "multiplier"):
            wire = instrument().to_dict()
            wire[field] = AliasString(wire[field])
            with self.subTest(field=field), self.assertRaises((ValueError, TypeError)):
                SpotInstrument.from_dict(wire)

    def test_invalid_instrument_fields_fail_closed(self):
        for overrides in ({"quote": "USD"}, {"base": "AUD"}, {"base": "btc"},
                          {"venue": ""}, {"price_precision": 9}, {"quantity_precision": True},
                          {"tick_size": Decimal("0.001")}, {"tick_size": 0.01},
                          {"lot_size": Decimal("0")}, {"lot_size": Decimal("0.000000001")},
                          {"min_quantity": Decimal("0.0000011")}, {"max_quantity": Decimal("0.000001")},
                          {"max_quantity": Decimal("10.0000001")},
                          {"min_notional_aud": Decimal("0")},
                          {"min_notional_aud": Decimal("1000000000001")}):
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                instrument(**overrides)

    def test_exact_order_constraints_with_low_decimal_precision(self):
        value = instrument()
        with localcontext() as context:
            context.prec = 2
            value.validate_price_quantity(Decimal("500000.01"), Decimal("0.00001"))
            for quantity, price in (("0.000009", "500000.01"), ("0.0000101", "500000.01"),
                                    ("0.00001", "499999.99"), ("0.00001", "500000.001"),
                                    ("10.000001", "500000.01")):
                with self.subTest(quantity=quantity, price=price), self.assertRaises(ValueError):
                    value.validate_price_quantity(Decimal(price), Decimal(quantity))

    def test_wire_rejects_numbers_and_derivative_fields(self):
        value = instrument().to_dict()
        for changes in ({"lot_size": 0.000001}, {"min_quantity": "1e-5"},
                        {"product": "future"}, {"settlement": "BTC"},
                        {"multiplier": "100"}, {"inverse": True}):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                SpotInstrument.from_dict(value | changes)
        with self.assertRaises(ValueError):
            SpotInstrument.from_dict({k: v for k, v in value.items() if k != "quote"})

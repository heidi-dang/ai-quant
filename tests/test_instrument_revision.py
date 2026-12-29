"""F32 synthetic metadata drift invalidates prior research evidence."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from ai_quant import research_adapter_contract as adapters
from ai_quant.contracts import canonical_hash
from tests.test_research_adapter_contract import instrument_wire


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)


class InstrumentRevisionTests(unittest.TestCase):
    def revision(self, version=1, **metadata):
        self.assertTrue(hasattr(adapters, "FixtureInstrumentRevision"),
                        "missing immutable spot metadata revision")
        instrument = adapters.parse_instrument_fixture(instrument_wire(
            lot_size="0.01", min_quantity="0.01", **metadata)).instrument
        return adapters.FixtureInstrumentRevision(
            version, instrument, T, T + timedelta(seconds=60), "a" * 64)

    def check(self, revision, **overrides):
        inputs = dict(expected_current_digest=revision.sha256,
                      proposal_revision_digest=revision.sha256,
                      venue="fixture-alpha", symbol="SYN/AUD",
                      price_aud=D("200"), quantity=D("0.06"),
                      now=T + timedelta(seconds=1))
        inputs.update(overrides)
        return adapters.check_instrument_revision(revision, **inputs)

    def test_f32_changed_lot_refuses_old_pin_and_never_rounds_quantity(self):
        original = self.revision()
        changed_instrument = adapters.parse_instrument_fixture(instrument_wire(
            lot_size="0.1", min_quantity="0.1")).instrument
        changed = replace(original, version=2, instrument=changed_instrument)
        self.assertTrue(self.check(original).research_compatible)
        old = self.check(changed, proposal_revision_digest=original.sha256)
        self.assertIs(old.reason, adapters.RevisionReason.CHANGED)
        self.assertFalse(old.research_compatible)
        fresh_but_off_lot = self.check(changed)
        self.assertIs(fresh_but_off_lot.reason, adapters.RevisionReason.INVALID_LATTICE)
        self.assertFalse(fresh_but_off_lot.research_compatible)
        recertified = self.check(changed, quantity=D("0.1"))
        self.assertTrue(recertified.research_compatible)
        self.assertFalse(recertified.actionable)

    def test_material_fee_update_refuses_even_unchanged_lattice(self):
        original = self.revision()
        changed = self.revision(2, taker_fee_bps=20)
        self.assertNotEqual(original.sha256, changed.sha256)
        result = self.check(changed, proposal_revision_digest=original.sha256)
        self.assertIs(result.reason, adapters.RevisionReason.CHANGED)
        self.assertTrue(self.check(changed).research_compatible)

    def test_exact_current_pin_scope_and_temporal_bounds(self):
        revision = self.revision()
        self.assertEqual(revision.sha256, canonical_hash({
            "kind": "synthetic-instrument-revision",
            "schema_version": 1,
            "version": 1,
            "instrument": revision.instrument.to_wire(),
            "observed_at": T, "valid_until": T + timedelta(seconds=60),
            "evidence_sha256": "a" * 64,
        }))
        cases = (
            ({"expected_current_digest": "b" * 64}, adapters.RevisionReason.PIN_MISMATCH),
            ({"venue": "fixture-other"}, adapters.RevisionReason.SCOPE_MISMATCH),
            ({"symbol": "OTHER/AUD"}, adapters.RevisionReason.SCOPE_MISMATCH),
            ({"now": T - timedelta(microseconds=1)}, adapters.RevisionReason.FUTURE),
            ({"now": T + timedelta(seconds=60)}, adapters.RevisionReason.STALE),
        )
        for overrides, expected in cases:
            with self.subTest(overrides=overrides):
                result = self.check(revision, **overrides)
                self.assertIs(result.reason, expected)
                self.assertFalse(result.research_compatible)
                self.assertFalse(result.actionable)

    def test_revision_expires_at_exact_deadline(self):
        revision = self.revision()
        before = self.check(revision, now=revision.valid_until - timedelta(microseconds=1))
        self.assertTrue(before.research_compatible)
        expired = self.check(revision, now=revision.valid_until)
        self.assertIs(expired.reason, adapters.RevisionReason.STALE)
        self.assertFalse(expired.research_compatible)

    def test_decision_binds_exact_request_and_refuses_inconsistent_success(self):
        revision = self.revision()
        first = self.check(revision)
        self.assertIsNotNone(first.request_sha256)
        self.assertNotEqual(first.request_sha256,
                            self.check(revision, quantity=D("0.07")).request_sha256)
        self.assertNotEqual(first.request_sha256,
                            self.check(revision, now=T).request_sha256)
        with self.assertRaises(ValueError):
            replace(first, proposal_revision_sha256="b" * 64)
        with self.assertRaises(ValueError):
            replace(first, expected_current_sha256="b" * 64)
        with self.assertRaises(ValueError):
            replace(first, request_sha256=None)
        invalid = self.check(revision, quantity=0.06)
        self.assertIsNone(invalid.request_sha256)
        self.assertFalse(invalid.research_compatible)

    def test_invalid_typed_inputs_fail_closed(self):
        revision = self.revision()
        for overrides in ({"version": True}, {"version": 0},
                          {"valid_until": T}, {"valid_until": T + timedelta(seconds=61)},
                          {"evidence_sha256": "bad"},
                          {"instrument": object()}):
            with self.subTest(overrides=overrides), self.assertRaises((TypeError, ValueError)):
                replace(revision, **overrides)
        for overrides in ({"expected_current_digest": "bad"},
                          {"proposal_revision_digest": True},
                          {"now": T.replace(tzinfo=None)}):
            with self.subTest(overrides=overrides), self.assertRaises((TypeError, ValueError)):
                self.check(revision, **overrides)
        with self.assertRaises(TypeError):
            replace(self.check(revision), reason="current-fixture")
        with self.assertRaises(TypeError):
            adapters.check_instrument_revision(object(), expected_current_digest=revision.sha256,
                proposal_revision_digest=revision.sha256, venue="fixture-alpha",
                symbol="SYN/AUD", price_aud=D("200"), quantity=D("0.06"), now=T)
        self.assertIs(self.check(revision, quantity=0.06).reason,
                      adapters.RevisionReason.INVALID_LATTICE)


if __name__ == "__main__":
    unittest.main()

"""Adversarial synthetic rights, normalization and durable workflow boundaries."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, Inexact, Rounded, localcontext
import os
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.event_wire import parse_event_wire, serialize_event_wire
from ai_quant.kraken_public import KrakenDataError, normalize_trade_page, parse_epoch_seconds
from ai_quant.market_admission import admit_kraken_fixture
from ai_quant.paper_durable import record_fixture_event, settle_recorded_fixture
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_postgres import PaperPostgresFixtureStore
from ai_quant.paper_workflow import settle_fixture
from ai_quant.source_policy import (
    DataPurpose, SourceOrigin, SourceReason, VerificationStatus, evaluate_source_rights,
)
from tests.security.test_sprint02_adversarial import (
    REQUEST as ORDER_REQUEST, ORDER, SCOPE, event, full_fill, final_full,
)
from tests.integration import test_paper_events as inbox_tests
from tests.unit.test_kraken_public import EPOCH, MAPPING, T0, fixture
from tests.unit.test_market_admission import RECORD, REQUEST


D = Decimal


def admit(*, request=REQUEST, record=RECORD, **changes):
    return admit_kraken_fixture(fixture(), **{
        "mapping": MAPPING,
        "fixture_id": "synthetic-trades-a",
        "observed_at": T0 + timedelta(seconds=2),
        "as_of": T0 + timedelta(seconds=3),
        "max_source_age": timedelta(seconds=3),
        "rights_request": request,
        "current_rights": record,
        **changes,
    })


class RecordingInboxStore:
    """Observe composition calls, without claiming SQL transaction behavior."""

    def __init__(self, evidence=()):
        self.records = list(evidence)
        self.settlements = []
        self.append_calls = 0

    @contextmanager
    def lock_reservation(self, *args):
        yield

    def read_events(self, scope, reservation_id):
        return tuple(self.records)

    def append_event(self, scope, reservation_id, raw):
        self.append_calls += 1
        parsed = parse_event_wire(raw)
        if parsed in self.records:
            return False
        self.records.append(parsed)
        return True

    def settle(self, *args):
        self.settlements.append(args)
        return True


def evidence(*events):
    return tuple(parse_event_wire(serialize_event_wire(*pair)) for pair in events)


class Sprint04AdversarialTests(unittest.TestCase):
    def test_current_rights_expiry_is_distinct_from_historical_market_cutoff(self):
        # Original fixture was observable at T+3; its rights expire at T+1 day.
        # A replay from that date cannot stand in for the now-expired permission.
        current = T0 + timedelta(days=1)
        with self.assertRaises(ValueError):
            admit(checked_at=current)

    def test_current_rights_check_time_is_bound_to_receipt_and_not_before_cutoff(self):
        first = admit(checked_at=T0 + timedelta(seconds=4))
        second = admit(checked_at=T0 + timedelta(seconds=5))
        self.assertTrue(first.decision.allowed)
        self.assertEqual(first.decision.checked_at, T0 + timedelta(seconds=4))
        self.assertEqual(first.page.as_of, T0 + timedelta(seconds=3))
        self.assertEqual(first.page.source_sha256, second.page.source_sha256)
        self.assertNotEqual(first.evidence_sha256, second.evidence_sha256)
        with self.assertRaises(ValueError):
            admit(checked_at=T0 + timedelta(seconds=2))

    def test_rights_scope_purpose_and_revocation_matrix(self):
        for purpose in DataPurpose:
            for status in VerificationStatus:
                for origin in SourceOrigin:
                    record = replace(RECORD, status=status, purpose=purpose,
                                     scope=replace(RECORD.scope, origin=origin))
                    result = evaluate_source_rights(REQUEST, record,
                        checked_at=T0 + timedelta(seconds=3))
                    with self.subTest(purpose=purpose, status=status, origin=origin):
                        self.assertEqual(result.allowed, purpose is REQUEST.purpose
                            and status is VerificationStatus.VERIFIED
                            and origin is SourceOrigin.SYNTHETIC)
                        if origin is SourceOrigin.EXTERNAL:
                            self.assertIn(SourceReason.EXTERNAL_UNQUALIFIED, result.reasons)
                        if status is VerificationStatus.REVOKED:
                            self.assertIn(SourceReason.REVOKED_RIGHTS, result.reasons)
                        if purpose is not REQUEST.purpose:
                            self.assertIn(SourceReason.PURPOSE_MISMATCH, result.reasons)

    def test_seeded_kraken_exact_epoch_and_detached_normalized_receipt(self):
        rng = Random(20261231)
        for case in range(100):
            microseconds = rng.randrange(0, 1000000)
            timestamp = D(f"{EPOCH}.{microseconds:06d}")
            payload = fixture()
            payload["result"][MAPPING.response_key][0][2] = timestamp
            with self.subTest(case=case), localcontext() as context:
                context.prec = 2
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                self.assertEqual(parse_epoch_seconds(timestamp),
                                 T0 + timedelta(microseconds=microseconds))
                result = normalize_trade_page(payload, mapping=MAPPING,
                    fixture_id="synthetic-trades-a", observed_at=T0+timedelta(seconds=2),
                    as_of=T0+timedelta(seconds=3), max_source_age=timedelta(seconds=3))
                raw_price = result.trades[0].price
                payload["result"][MAPPING.response_key][0][0] = "999"
                self.assertEqual(result.trades[0].price, raw_price)
                self.assertEqual(result.trades[0].source_at,
                                 T0+timedelta(microseconds=microseconds))
        overlong = fixture()
        overlong["result"][MAPPING.response_key] *= 501
        with self.assertRaises(KrakenDataError):
            normalize_trade_page(overlong, mapping=MAPPING,
                fixture_id="synthetic-trades-a", observed_at=T0+timedelta(seconds=2),
                as_of=T0+timedelta(seconds=3), max_source_age=timedelta(seconds=3))

    def test_legacy_settlement_cannot_override_recorded_prefix(self):
        original_fill = full_fill()
        store = RecordingInboxStore(evidence(original_fill))
        # Both offered events are internally consistent, but the fill's price
        # conflicts with the already-persisted value under the same identity.
        changed_fill = event(1, FillEvent, "fill-1", D("2"), D("18"), D("0.5"))
        changed_final = event(2, FinalizeEvent, D("2"), D("0.5"), D("36.5"))
        with self.assertRaises(ValueError):
            settle_fixture(store, ORDER_REQUEST, (changed_fill, changed_final))
        self.assertEqual(store.settlements, [])
        self.assertEqual(tuple(store.records), evidence(original_fill))

    def test_durable_prefix_conflicts_and_unconfirmed_states_never_settle(self):
        original = full_fill()
        store = RecordingInboxStore()
        raw = serialize_event_wire(*original)
        self.assertTrue(record_fixture_event(store, ORDER_REQUEST, raw))
        self.assertFalse(record_fixture_event(store, ORDER_REQUEST, raw))
        altered = event(1, FillEvent, "fill-1", D("2"), D("18"), D("0.5"))
        with self.assertRaises(ValueError):
            record_fixture_event(store, ORDER_REQUEST, serialize_event_wire(*altered))
        self.assertEqual(store.append_calls, 2)
        with self.assertRaises(ValueError):
            settle_recorded_fixture(store, ORDER_REQUEST)
        self.assertEqual(store.settlements, [])
        self.assertTrue(record_fixture_event(store, ORDER_REQUEST, serialize_event_wire(*final_full())))
        result = settle_recorded_fixture(store, ORDER_REQUEST)
        self.assertEqual(result.receipt.spent_aud, D("38.5"))
        self.assertEqual(result.receipt.releasable_aud, D("2.5"))
        self.assertEqual(len(store.settlements), 1)

    def test_adapter_does_not_append_sequence_beyond_its_read_bound(self):
        connection = MagicMock()
        connection.info = SimpleNamespace(host="/private/fixture/socket", hostaddr="",
                                          dbname="ai_quant_paper_fixture", user="paper_fixture")
        connection.autocommit = True
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (True,)
        store = PaperPostgresFixtureStore(connection)
        pair = event(10001, FillEvent, "fill-over-limit", D("0.01"), D("19"), D("0"))
        raw = serialize_event_wire(*pair)
        with self.assertRaises(ValueError):
            store.append_event(SCOPE, ORDER, raw)
        connection.transaction.assert_not_called()
        cursor.execute.assert_not_called()


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class Sprint04InboxBoundTests(unittest.TestCase):
    setUpClass = classmethod(inbox_tests.PaperEventInboxTests.setUpClass.__func__)
    sql = classmethod(inbox_tests.PaperEventInboxTests.sql.__func__)
    reservation = inbox_tests.PaperEventInboxTests.reservation

    def setUp(self):
        inbox_tests.PaperEventInboxTests.setUp(self)

    def test_inbox_schema_rejects_sequence_beyond_reader_bound(self):
        envelope, payload = inbox_tests.PaperEventInboxTests.wire(self, 10001)
        # A direct owner-only insert is deliberately used to isolate the
        # table constraint from the SQL append function's sequence-gap
        # validation. This is a disposable synthetic database fixture.
        fields = ("paper", self.sleeve, self.order, envelope["event_id"],
                  str(envelope["source_seq"]), envelope["occurred_at"],
                  envelope["observed_at"], canonical_hash(envelope),
                  canonical_hash(payload), canonical_json(envelope).decode("utf-8"),
                  canonical_json(payload).decode("utf-8"))
        result = self.sql(
            "INSERT INTO paper_ledger.event_inbox (environment,sleeve_id,reservation_id,"
            "event_id,source_seq,occurred_at,observed_at,envelope_digest,payload_digest,"
            "envelope_json,payload_json) VALUES (" +
            ",".join(inbox_tests.quote(value) for value in fields) + ");",
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("check constraint", result.stderr)
        count = self.sql("SELECT count(*) FROM paper_ledger.event_inbox WHERE sleeve_id=" +
                         inbox_tests.quote(self.sleeve) + ";")
        self.assertEqual(count.stdout.strip(), "0")


if __name__ == "__main__":
    unittest.main()

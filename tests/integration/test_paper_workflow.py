"""Actual disposable PostgreSQL and psycopg paper transaction qualification."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_durable import record_fixture_event, settle_recorded_fixture
from ai_quant.paper_event_replay import encode_event
from ai_quant.paper_lifecycle import CancelEvent, CancelPhase, FillEvent, FinalizeEvent
from ai_quant.paper_postgres import PaperPostgresFixtureStore
from ai_quant.paper_workflow import FixtureRequest, PaperAdmissionDenied, reserve_fixture, settle_fixture

D = Decimal
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
ROOT = os.environ.get("AI_QUANT_DRIVER_TEST_ROOT")


@unittest.skipUnless(ROOT, "Run via scripts/test_paper_driver.sh for the isolated fixture")
class PaperWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.psycopg = psycopg
        cls.socket = str(Path(ROOT) / "socket")
        with psycopg.connect(host=cls.socket, dbname="postgres", user="paper_driver_fixture",
                             autocommit=True) as admin:
            admin.execute("CREATE ROLE paper_fixture LOGIN")
            admin.execute("CREATE DATABASE ai_quant_paper_fixture OWNER paper_fixture")
        with cls.connect() as conn:
            for name in ("0001_paper_ledger.sql", "0002_paper_settlement.sql", "0003_paper_events.sql"):
                path = Path(__file__).resolve().parents[2] / "database" / "migrations" / name
                conn.execute(path.read_text())

    @classmethod
    def connect(cls):
        return cls.psycopg.connect(host=cls.socket, dbname="ai_quant_paper_fixture",
                                   user="paper_fixture", autocommit=True)

    def fixture(self, name, order_number):
        scope = Scope(name, Environment.PAPER)
        with self.connect() as conn:
            conn.execute("INSERT INTO paper_ledger.sleeves "
                         "(environment,sleeve_id,opening_cash_aud,capital_limit_aud) "
                         "VALUES (%s,%s,%s,%s)", ("paper", name, D("1000"), D("1000")))
        proposal = SpotProposal("proposal", "group", scope, "TEST/AUD", D("2"), D("20"),
                                D("18"), D("1"), D("0.8"), NOW, NOW+timedelta(seconds=30))
        request = FixtureRequest(
            Mandate.from_strings("0.55", "1000", "10", "1"),
            FinancialSnapshot(scope, D("1000"), D("1000"), D("0"), D("0"), NOW, True, False),
            proposal, SpotInstrument("synthetic-test", "TEST", "AUD", 2, 2, D("0.01"),
                                     D("0.01"), D("0.01"), D("10"), D("1")),
            "synthetic-test", NOW, str(UUID(int=order_number)), NOW,
        )
        return request

    def event(self, request, seq, kind, *args):
        occurred = NOW+timedelta(seconds=seq)
        event_id = str(UUID(int=UUID(request.order_id).int*100+seq))
        return encode_event(kind(event_id, request.proposal.scope, request.order_id, seq,
                                 occurred, *args), observed_at=occurred+timedelta(seconds=1))

    def balances(self, name):
        with self.connect() as conn:
            return conn.execute(
                "SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,"
                "settlement_count FROM paper_ledger.balances WHERE sleeve_id=%s", (name,)
            ).fetchone()

    def test_full_fill_settlement_and_connection_restart_recovery(self):
        req = self.fixture("full", 1000)
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertTrue(reserve_fixture(store, req).created)
        self.assertEqual(self.balances("full"), (D("959"), D("41"), D("0"), 0))
        fill = self.event(req, 1, FillEvent, "fill-1", D("2"), D("19"), D("0.5"))
        final = self.event(req, 2, FinalizeEvent, D("2"), D("0.5"), D("38.5"))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertFalse(reserve_fixture(store, req).created)
            result = settle_fixture(store, req, (fill, final))
            self.assertTrue(result.created)
            self.assertEqual(result.receipt.releasable_aud, D("2.5"))
        self.assertEqual(self.balances("full"), (D("961.5"), D("0"), D("38.5"), 1))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertFalse(settle_fixture(store, req, (fill, fill, final)).created)
            totals = conn.execute(
                "SELECT sum(debit_aud),sum(credit_aud) FROM paper_ledger.settlement_journal "
                "WHERE sleeve_id=%s", ("full",)
            ).fetchone()
            self.assertEqual(totals, (D("38.5"), D("38.5")))

    def test_partial_cancel_cannot_release_before_confirmed_terminal(self):
        req = self.fixture("partial", 1001)
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            reserve_fixture(store, req)
            fill = self.event(req, 1, FillEvent, "fill-1", D("1"), D("20"), D("0.5"))
            cancel = self.event(req, 2, CancelEvent, CancelPhase.REQUESTED)
            acknowledged = self.event(req, 3, CancelEvent, CancelPhase.ACKNOWLEDGED)
            with self.assertRaises(ValueError):
                settle_fixture(store, req, (fill, cancel, acknowledged))
            self.assertEqual(self.balances("partial"), (D("959"), D("41"), D("0"), 0))
            final = self.event(req, 4, FinalizeEvent, D("1"), D("0.5"), D("20.5"))
            result = settle_fixture(store, req, (fill, cancel, acknowledged, final))
            self.assertEqual(result.receipt.terminal_status, "cancelled")
            self.assertEqual(result.receipt.releasable_aud, D("20.5"))
        self.assertEqual(self.balances("partial"), (D("979.5"), D("0"), D("20.5"), 1))

    def test_risk_denial_and_tampered_terminal_evidence_never_mutate_ledger(self):
        req = self.fixture("denied", 1002)
        denied = replace(req, proposal=replace(req.proposal, win_probability=D("0.01")))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            with self.assertRaises(PaperAdmissionDenied):
                reserve_fixture(store, denied)
            self.assertEqual(self.balances("denied"), (D("1000"), D("0"), D("0"), 0))
            reserve_fixture(store, req)
            envelope, payload = self.event(req, 1, FillEvent, "fill-1", D("2"), D("19"), D("0.5"))
            with self.assertRaises(ValueError):
                settle_fixture(store, req, ((envelope, dict(payload, price_aud="1")),))
            self.assertEqual(self.balances("denied"), (D("959"), D("41"), D("0"), 0))

    def test_durable_partial_fill_recovers_and_settles_from_recorded_evidence(self):
        req = self.fixture("durable", 1003)
        fill = self.event(req, 1, FillEvent, "fill-1", D("1"), D("19"), D("0.5"))
        cancel = self.event(req, 2, CancelEvent, CancelPhase.REQUESTED)
        ack = self.event(req, 3, CancelEvent, CancelPhase.ACKNOWLEDGED)
        final = self.event(req, 4, FinalizeEvent, D("1"), D("0.5"), D("19.5"))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertTrue(reserve_fixture(store, req).created)
            self.assertTrue(record_fixture_event(store, req, serialize_event_wire(*fill)))
            self.assertFalse(record_fixture_event(store, req, serialize_event_wire(*fill)))
        # A new connection reconstitutes the exact committed prefix. It cannot
        # release cash based on the incomplete fill record alone.
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertEqual(len(store.read_events(req.proposal.scope, req.order_id)), 1)
            with self.assertRaises(ValueError):
                settle_recorded_fixture(store, req)
            self.assertEqual(self.balances("durable"), (D("959"), D("41"), D("0"), 0))
            for event in (cancel, ack, final):
                self.assertTrue(record_fixture_event(store, req, serialize_event_wire(*event)))
            result = settle_recorded_fixture(store, req)
            self.assertTrue(result.created)
            self.assertEqual(result.receipt.releasable_aud, D("21.5"))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            self.assertFalse(settle_recorded_fixture(store, req).created)
            self.assertFalse(record_fixture_event(store, req, serialize_event_wire(*final)))
            self.assertEqual(len(store.read_events(req.proposal.scope, req.order_id)), 4)
        self.assertEqual(self.balances("durable"), (D("980.5"), D("0"), D("19.5"), 1))

    def test_invalid_prefix_never_persists_or_releases(self):
        req = self.fixture("invalid-prefix", 1004)
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            reserve_fixture(store, req)
            overflow = self.event(req, 1, FillEvent, "overfill", D("3"), D("19"), D("0.5"))
            with self.assertRaises(ValueError):
                record_fixture_event(store, req, serialize_event_wire(*overflow))
            self.assertEqual(store.read_events(req.proposal.scope, req.order_id), ())
            self.assertEqual(self.balances("invalid-prefix"), (D("959"), D("41"), D("0"), 0))


    def test_legacy_settlement_cannot_replace_committed_fill(self):
        req = self.fixture("durable-conflict", 1005)
        original = self.event(req, 1, FillEvent, "fill-1", D("2"), D("19"), D("0.5"))
        changed = self.event(req, 1, FillEvent, "fill-1", D("2"), D("18"), D("0.5"))
        changed_final = self.event(req, 2, FinalizeEvent, D("2"), D("0.5"), D("36.5"))
        real_final = self.event(req, 2, FinalizeEvent, D("2"), D("0.5"), D("38.5"))
        with self.connect() as conn:
            store = PaperPostgresFixtureStore(conn)
            reserve_fixture(store, req)
            record_fixture_event(store, req, serialize_event_wire(*original))
            with self.assertRaises(ValueError):
                settle_fixture(store, req, (changed, changed_final))
            with self.assertRaises(ValueError):
                settle_fixture(store, req, (original, real_final))
            self.assertEqual(self.balances("durable-conflict"), (D("959"), D("41"), D("0"), 0))
            record_fixture_event(store, req, serialize_event_wire(*real_final))
            result = settle_recorded_fixture(store, req)
            self.assertEqual(result.receipt.spent_aud, D("38.5"))
        self.assertEqual(self.balances("durable-conflict"), (D("961.5"), D("0"), D("38.5"), 1))

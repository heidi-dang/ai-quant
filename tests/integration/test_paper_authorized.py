"""Exercise an actual restricted role and a version-fenced paper grant."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from uuid import uuid4

from ai_quant.contracts import SpotInstrument, canonical_hash, canonical_json
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_authorized import consume_authorized_fixture
from ai_quant.paper_workflow import FixtureRequest, _admit, candidate_intent_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_recovery import RecoveryIntent, RecoveryEvent, RecoveryKind, RecoveryStatus
from ai_quant.paper_recovery_store import PaperRecoveryFixtureStore
from ai_quant.event_wire import serialize_event_wire

D = Decimal
ROOT = os.environ.get("AI_QUANT_DRIVER_TEST_ROOT")


@unittest.skipUnless(ROOT, "Run via scripts/test_paper_driver.sh for the isolated fixture")
class PaperAuthorizedWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.psycopg = psycopg
        cls.socket = str(Path(ROOT) / "socket")
        cls.db = "ai_quant_paper_authority_fixture"
        with psycopg.connect(host=cls.socket, dbname="postgres", user="paper_driver_fixture",
                             autocommit=True) as conn:
            conn.execute("CREATE DATABASE ai_quant_paper_authority_fixture")
        with cls.connect() as conn:
            root = Path(__file__).resolve().parents[2] / "database/migrations"
            for path in sorted(root.glob("[0-9][0-9][0-9][0-9]_*.sql")):
                conn.execute(path.read_text())
            for suffix, role in (
                ("admin", "ai_quant_paper_mandate_admin"),
                ("authorizer", "ai_quant_paper_authorizer"),
                ("admitter", "ai_quant_paper_admitter"),
                ("recorder", "ai_quant_paper_position_recorder"),
                ("recovery", "ai_quant_paper_recovery_recorder"),
            ):
                login = "paper_authorized_" + suffix + "_fixture"
                conn.execute(f"CREATE ROLE {login} LOGIN NOINHERIT")
                conn.execute(f"GRANT {role} TO {login}")

    @classmethod
    def connect(cls, user="paper_driver_fixture"):
        return cls.psycopg.connect(host=cls.socket, dbname=cls.db, user=user, autocommit=True)

    def fixture(self):
        sleeve = "test-" + uuid4().hex
        scope = Scope(sleeve, Environment.PAPER)
        with self.connect() as conn:
            conn.execute("INSERT INTO paper_ledger.sleeves "
                         "(environment,sleeve_id,opening_cash_aud,capital_limit_aud) "
                         "VALUES ('paper',%s,1000,1000)", (sleeve,))
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
        proposal = SpotProposal("proposal", "group", scope, "TEST/AUD", D("2"), D("20"),
                                D("18"), D("1"), D("0.8"), now, now+timedelta(seconds=60))
        return FixtureRequest(Mandate.from_strings("0.55", "1000", "10", "1"),
                              FinancialSnapshot(scope, D("1000"), D("1000"), D("0"), D("0"),
                                                now, True, False),
                              proposal, SpotInstrument("synthetic-test", "TEST", "AUD", 2, 2,
                                                       D("0.01"), D("0.01"), D("0.01"), D("10"), D("1")),
                              "synthetic-test", now, str(uuid4()), now)

    def activate(self, req):
        with self.connect("paper_authorized_admin_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_mandate_admin")
            return conn.execute("SELECT paper_ledger.activate_mandate(%s,%s,%s,%s,%s,%s,%s,%s)",
                                ("paper", req.proposal.scope.sleeve, 1, req.proposal.expires_at,
                                 req.mandate.min_win_probability, req.mandate.capital_aud,
                                 req.mandate.max_notional_pct, req.mandate.max_loss_pct)).fetchone()[0]

    def authorize(self, req, auth, epoch):
        admission = _admit(req)
        with self.connect("paper_authorized_authorizer_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_authorizer")
            return conn.execute("SELECT paper_ledger.authorize_intent(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                                ("paper", req.proposal.scope.sleeve, auth, req.order_id,
                                 admission.intent_digest, 1, epoch, req.proposal.expires_at,
                                 admission.risk.cash_commitment_aud)).fetchone()[0]

    def consume(self, req, auth, epoch):
        with self.connect("paper_authorized_admitter_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_admitter")
            return consume_authorized_fixture(conn, req, authorization_id=auth, mandate_version=1, epoch=epoch)

    def count(self, req):
        with self.connect() as conn:
            return conn.execute("SELECT count(*) FROM paper_ledger.reservations WHERE sleeve_id=%s",
                                (req.proposal.scope.sleeve,)).fetchone()[0]

    def test_separate_roles_and_exact_grant(self):
        req = self.fixture()
        epoch = self.activate(req)
        auth = str(uuid4())
        with self.assertRaises(self.psycopg.Error):
            self.consume(req, auth, epoch)
        self.assertEqual(self.count(req), 0)
        self.assertTrue(self.authorize(req, auth, epoch))
        changed = replace(req, proposal=replace(req.proposal, win_probability=D("0.81")))
        with self.assertRaises(self.psycopg.Error):
            self.consume(changed, auth, epoch)
        self.assertEqual(self.count(req), 0)
        self.assertTrue(self.consume(req, auth, epoch).created)
        self.assertFalse(self.consume(req, auth, epoch).created)
        self.assertEqual(self.count(req), 1)
        with self.connect("paper_authorized_admitter_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_admitter")
            with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT paper_ledger.consume_authorization(%s,%s,%s,%s,%s,%s,%s,%s)",
                             ("paper",req.proposal.scope.sleeve,auth,req.order_id,_admit(req).intent_digest,1,epoch,D("41")))
            with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT paper_ledger.reserve('paper',%s,%s,%s,1)",
                             (req.proposal.scope.sleeve, str(uuid4()), "a"*64))

    def test_revocation_fences_unconsumed_grant(self):
        req = self.fixture()
        epoch = self.activate(req)
        auth = str(uuid4())
        self.assertTrue(self.authorize(req, auth, epoch))
        with self.connect("paper_authorized_admin_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_mandate_admin")
            self.assertTrue(conn.execute("SELECT paper_ledger.revoke_mandate(%s,%s,%s,%s)",
                                         ("paper", req.proposal.scope.sleeve, 1, epoch)).fetchone()[0])
        with self.assertRaises(self.psycopg.Error):
            self.consume(req, auth, epoch)
        self.assertEqual(self.count(req), 0)

    def test_bound_grant_to_recorded_position_without_duplicate_cash(self):
        req = self.fixture()
        epoch = self.activate(req)
        auth = str(uuid4())
        self.assertTrue(self.authorize(req, auth, epoch))
        self.assertTrue(self.consume(req, auth, epoch).created)
        admission = _admit(req)
        scope = req.proposal.scope
        fill = FillEvent(str(uuid4()), scope, req.order_id, 1,
                         req.admission_at+timedelta(seconds=1), "fill", D("2"), D("19"), D("0.5"))
        final = FinalizeEvent(str(uuid4()), scope, req.order_id, 2,
                              req.admission_at+timedelta(seconds=2), D("2"), D("0.5"), D("38.5"))
        evidence = tuple(encode_event(event, observed_at=event.occurred_at) for event in (fill, final))
        receipt = replay_order(admission.intent, evidence, instrument=req.instrument).settlement
        digest = canonical_hash({"kind": "paper-fixture-settlement", "schema_version": 1,
                                 "intent_digest": admission.intent_digest,
                                 "replay_hash": receipt.replay_hash,
                                 "settlement_event_id": receipt.settlement_event_id})
        with self.connect() as conn:
            for envelope, payload in evidence:
                self.assertTrue(conn.execute("SELECT paper_ledger.append_event(%s,%s,%s,%s,%s,%s)",
                    ("paper", scope.sleeve, req.order_id, canonical_json(envelope.to_dict()).decode(),
                     canonical_hash(envelope.to_dict()), canonical_json(payload).decode())).fetchone()[0])
            self.assertTrue(conn.execute("SELECT paper_ledger.settle(%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",scope.sleeve,req.order_id,receipt.settlement_event_id,digest,receipt.terminal_status,
                 receipt.spend_aud,receipt.fee_aud)).fetchone()[0])
            before = conn.execute("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                                  "FROM paper_ledger.balances WHERE sleeve_id=%s",(scope.sleeve,)).fetchone()
        with self.connect("paper_authorized_recorder_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_position_recorder")
            args = ("paper",scope.sleeve,req.order_id,receipt.settlement_event_id,candidate_intent_wire(req).decode())
            query = "SELECT paper_ledger.acquire_position(%s,%s,%s,%s,%s)"
            self.assertTrue(conn.execute(query,args).fetchone()[0])
            self.assertFalse(conn.execute(query,args).fetchone()[0])
            self.assertEqual(conn.execute("SELECT acquired_quantity,principal_aud,fee_aud,total_cost_aud "
                "FROM paper_ledger.position_balances WHERE sleeve_id=%s",(scope.sleeve,)).fetchone(),
                (D("2"),D("38"),D("0.5"),D("38.5")))
        with self.connect() as conn:
            after = conn.execute("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                                 "FROM paper_ledger.balances WHERE sleeve_id=%s",(scope.sleeve,)).fetchone()
        self.assertEqual(before, after)
        self.assertEqual(after,(D("961.5"),D("0"),D("38.5")))

    def test_durable_lost_ack_recovery_keeps_cash_until_independent_settlement(self):
        req = self.fixture()
        epoch = self.activate(req)
        auth = str(uuid4())
        self.assertTrue(self.authorize(req, auth, epoch))
        self.assertTrue(self.consume(req, auth, epoch).created)
        admission = _admit(req)
        scope = req.proposal.scope
        intent = RecoveryIntent(admission.intent, req.instrument, str(uuid4()))
        def control(seq, kind, *, wire=None, proof=None):
            return RecoveryEvent(str(uuid4()),scope,req.order_id,intent.intent_digest,seq,
                       req.admission_at+timedelta(seconds=seq),kind,wire,proof)
        attempt = control(1, RecoveryKind.ATTEMPT_RECORDED)
        lost = control(2, RecoveryKind.ACK_LOST)
        disconnected = control(3, RecoveryKind.DISCONNECTED)
        def balances():
            with self.connect() as conn:
                return conn.execute("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                    "FROM paper_ledger.balances WHERE sleeve_id=%s",(scope.sleeve,)).fetchone()
        with self.connect("paper_authorized_recovery_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_recovery_recorder")
            store = PaperRecoveryFixtureStore(conn)
            for item in (attempt,lost,disconnected):
                self.assertTrue(store.record(req,intent,item))
            self.assertFalse(store.record(req,intent,lost))
            self.assertEqual(store.recover(req,intent).status, RecoveryStatus.UNKNOWN)
        self.assertEqual(balances(),(D("959"),D("41"),D("0")))
        with self.connect() as conn:
            conn.execute("SET ROLE ai_quant_paper_risk_reader")
            complete = conn.execute("SELECT complete FROM paper_ledger.read_risk_state('paper',%s)",
                                    (scope.sleeve,)).fetchone()[0]
            self.assertFalse(complete)
        # A fresh independent candidate is within the simple group/cash caps,
        # but cannot be admitted while the prior control journal is unresolved.
        second = replace(req, order_id=str(uuid4()), proposal=replace(req.proposal,
                    proposal_id="next-proposal", quantity=D("1")),
                    snapshot=replace(req.snapshot, available_cash_aud=D("959"),
                                     committed_capital_aud=D("41"),open_planned_risk_aud=D("5")))
        another = str(uuid4())
        self.assertTrue(self.authorize(second,another,epoch))
        with self.assertRaises(self.psycopg.Error):
            self.consume(second,another,epoch)
        with self.connect("paper_authorized_recovery_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_recovery_recorder")
            store=PaperRecoveryFixtureStore(conn)
            state=store.recover(req,intent)
            self.assertEqual(state.status,RecoveryStatus.UNKNOWN)
            self.assertFalse(state.can_resubmit)
            self.assertEqual(state.retained_commitment_aud,D("41"))
            self.assertTrue(store.record(req,intent,control(4,RecoveryKind.RECONNECTED)))
            with self.assertRaises(ValueError):
                store.record(req,intent,control(5,RecoveryKind.ATTEMPT_RECORDED))
            fill=FillEvent(str(uuid4()),scope,req.order_id,1,
                req.admission_at+timedelta(seconds=5),"late-fill",D("2"),D("19"),D("0.5"))
            final=FinalizeEvent(str(uuid4()),scope,req.order_id,2,
                req.admission_at+timedelta(seconds=6),D("2"),D("0.5"),D("38.5"))
            pairs=tuple(encode_event(x,observed_at=x.occurred_at) for x in (fill,final))
            for seq,pair in enumerate(pairs,5):
                self.assertTrue(store.record(req,intent,control(seq,RecoveryKind.WIRE_OBSERVED,
                                                                wire=serialize_event_wire(*pair))))
            self.assertEqual(store.recover(req,intent).retained_commitment_aud,D("41"))
            proof=replay_order(admission.intent,pairs,instrument=req.instrument).settlement
            confirmed=control(7,RecoveryKind.RECONCILIATION_CONFIRMED,proof=proof)
            self.assertTrue(store.record(req,intent,confirmed))
            self.assertFalse(store.record(req,intent,confirmed))
        with self.connect("paper_authorized_recovery_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_recovery_recorder")
            state=PaperRecoveryFixtureStore(conn).recover(req,intent)
            self.assertEqual(state.status, RecoveryStatus.RECONCILED)
            self.assertEqual(state.releasable_aud,D("2.5"))
            self.assertEqual(len(state.journal),7)
            with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT paper_ledger.settle('paper',%s,%s,%s,%s,'filled',38,0.5)",
                             (scope.sleeve,req.order_id,proof.settlement_event_id,"a"*64))
        # The control journal is evidence, not the independently owned cash ledger.
        self.assertEqual(balances(),(D("959"),D("41"),D("0")))
        self.assertEqual(self.count(req),1)

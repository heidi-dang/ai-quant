"""Exercise an actual restricted role and a version-fenced paper grant."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from uuid import uuid4

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_authorized import consume_authorized_fixture
from ai_quant.paper_workflow import FixtureRequest, _admit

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
            for path in sorted(root.glob("000[1-7]_*.sql")):
                conn.execute(path.read_text())
            for suffix, role in (
                ("admin", "ai_quant_paper_mandate_admin"),
                ("authorizer", "ai_quant_paper_authorizer"),
                ("admitter", "ai_quant_paper_admitter"),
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

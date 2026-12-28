"""Actual separate-role PostgreSQL/Psycopg driver fixture for migration 0012."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import stat
from threading import Barrier
import unittest
from uuid import uuid4

from ai_quant.contracts import SpotInstrument, canonical_hash, canonical_json
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_reconciled_admission import (
    LedgerObservation, authorize_fixture_candidate, consume_reconciled_fixture,
    read_ledger_observation, record_reconciliation, verify_reconciliation,
)
from ai_quant.paper_recovery import RecoveryEvent, RecoveryIntent, RecoveryKind
from ai_quant.recovery_wire import serialize_recovery_event
from ai_quant.paper_workflow import FixtureRequest, _admit, candidate_intent_wire


D=Decimal
ROOT=os.environ.get("AI_QUANT_RECONCILED_DRIVER_ROOT")
DB="ai_quant_paper_authority_fixture"
OWNER="paper_driver_fixture"
ACTORS={
    "admin":("paper_reconciled_admin_fixture","ai_quant_paper_mandate_admin"),
    "authorizer":("paper_reconciled_authorizer_fixture","ai_quant_paper_authorizer"),
    "reader":("paper_reconciled_risk_reader_fixture","ai_quant_paper_risk_reader"),
    "reconciler":("paper_reconciled_reconciler_fixture","ai_quant_paper_reconciler"),
    "admitter":("paper_reconciled_admitter_fixture","ai_quant_paper_reconciled_admitter"),
    "position":("paper_reconciled_position_fixture","ai_quant_paper_position_recorder"),
    "recovery":("paper_reconciled_recovery_fixture","ai_quant_paper_recovery_recorder"),
}
MIGRATIONS=(
    "0001_paper_ledger.sql","0002_paper_settlement.sql","0003_paper_events.sql",
    "0004_paper_authority.sql","0005_paper_event_replay_bound.sql","0006_paper_position_acquisition.sql",
    "0007_paper_bound_admission.sql","0008_paper_locked_risk.sql","0009_paper_fill_identity.sql",
    "0010_paper_risk_snapshot.sql","0011_paper_recovery_journal.sql","0012_paper_reconciled_admission.sql",
    "0013_paper_disposal.sql",
)


@unittest.skipUnless(ROOT,"Run scripts/test_paper_reconciled_driver.sh for the private driver fixture")
class PaperReconciledAdmissionDriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.pg=psycopg
        root=Path(ROOT)
        if (not root.is_absolute() or not root.name.startswith("ai-quant-driver.")
                or root.stat().st_uid!=os.getuid() or stat.S_IMODE(root.stat().st_mode)!=0o700
                or not (root/"data"/"PG_VERSION").is_file()
                or not (root/"socket"/".s.PGSQL.5432").is_socket()):
            raise RuntimeError("Expected isolated owner-private PostgreSQL driver fixture")
        cls.socket=str(root/"socket")
        with psycopg.connect(host=cls.socket,port=5432,dbname="postgres",user=OWNER,
                             autocommit=True) as conn:
            conn.execute("CREATE DATABASE ai_quant_paper_authority_fixture")
        with cls.connect() as conn:
            migrations=Path(__file__).resolve().parents[2]/"database"/"migrations"
            for name in MIGRATIONS:
                conn.execute((migrations/name).read_text())
            for login,role in ACTORS.values():
                conn.execute(f"CREATE ROLE {login} LOGIN NOINHERIT NOSUPERUSER NOCREATEROLE "
                             "NOCREATEDB NOREPLICATION NOBYPASSRLS")
                conn.execute(f"GRANT {role} TO {login} WITH INHERIT FALSE, SET TRUE, ADMIN FALSE")

    @classmethod
    def connect(cls, actor=None, *, set_role=True):
        user=OWNER if actor is None else ACTORS[actor][0]
        con=cls.pg.connect(host=cls.socket,port=5432,dbname=DB,user=user,autocommit=True)
        if actor is not None and set_role:
            con.execute(f"SET ROLE {ACTORS[actor][1]}")
        return con

    def setUp(self):
        self.scope=Scope("reconciled-"+uuid4().hex,Environment.PAPER)
        with self.connect() as conn:
            conn.execute("INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,capital_limit_aud) "
                         "VALUES ('paper',%s,1000,1000)",(self.scope.sleeve,))

    def now(self):
        with self.connect() as conn:
            now,=conn.execute("SELECT clock_timestamp()").fetchone()
            return now.astimezone(timezone.utc)

    def observe(self):
        with self.connect("reader") as conn:
            return read_ledger_observation(conn,self.scope)

    def request(self, symbol="TESTA", *, proposal_id=None, quantity="2"):
        observation=self.observe()
        state=json.loads(observation.state_wire)
        balance=state["balance"]
        now=self.now()
        instrument=SpotInstrument("synthetic-test",symbol,"AUD",2,2,D("0.01"),D("0.01"),
                                    D("0.01"),D("10"),D("1"))
        proposal=SpotProposal(proposal_id or "proposal-"+uuid4().hex,"group-"+symbol,
            self.scope,symbol+"/AUD",D(quantity),D("20"),D("18"),D("1"),D("0.8"),
            now,now+timedelta(seconds=45))
        snapshot=FinancialSnapshot(self.scope,D(balance["cash_balance_aud"]),D(balance["available_cash_aud"]),
            D(balance["committed_capital_aud"]),D(state["original_open_planned_risk_aud"]),now,True,False)
        return FixtureRequest(Mandate.from_strings("0.55","1000","10","1"),snapshot,proposal,
                             instrument,"synthetic-test",now,str(uuid4()),now)

    def activate(self):
        with self.connect("admin") as conn:
            return conn.execute("SELECT paper_ledger.activate_mandate(%s,%s,1,%s,0.55,1000,10,1)",
                                ("paper",self.scope.sleeve,self.now()+timedelta(seconds=90))).fetchone()[0]

    def authorize(self,req,auth,*,expires=None):
        with self.connect("authorizer") as conn:
            return authorize_fixture_candidate(conn,req,authorization_id=auth,mandate_version=1,epoch=1,
                                               expires_at=expires or req.proposal.expires_at)

    def capture(self,identity="snapshot-1",version=1,seconds=30):
        observation=self.observe()
        digest=canonical_hash({"kind":"independent-synthetic-test-observation",
                               "scope":self.scope.sleeve,"state_digest":observation.state_digest,
                               "version":version})
        expiry=observation.observed_at+timedelta(seconds=seconds)
        with self.connect("reconciler") as conn:
            receipt=record_reconciliation(conn,observation,snapshot_id=identity,version=version,
               expires_at=expiry,reconciliation_evidence_digest=digest,
               unknown_liabilities=False,outstanding_liabilities_aud=D(0))
        self.assertTrue(receipt.created)
        return observation,receipt.pin

    def consume(self,req,auth,pin):
        with self.connect("admitter") as conn:
            return consume_reconciled_fixture(conn,req,authorization_id=auth,mandate_version=1,
                                              epoch=1,snapshot_pin=pin)

    def verify(self,pin):
        with self.connect("reader") as conn:
            return verify_reconciliation(conn,pin)

    def counts(self):
        with self.connect() as conn:
            return conn.execute("SELECT (SELECT count(*) FROM paper_ledger.reservations WHERE sleeve_id=%s),"
                "(SELECT count(*) FROM paper_ledger.authorization_consumptions WHERE sleeve_id=%s),"
                "(SELECT count(*) FROM paper_ledger.bound_risk_receipts WHERE sleeve_id=%s),"
                "(SELECT count(*) FROM paper_ledger.reconciled_admission_receipts WHERE sleeve_id=%s)",
                (self.scope.sleeve,)*4).fetchone()

    def balance(self):
        with self.connect() as conn:
            return conn.execute("SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud "
                "FROM paper_ledger.balances WHERE sleeve_id=%s",(self.scope.sleeve,)).fetchone()

    def prepare(self,seconds=30):
        self.assertEqual(self.activate(),1)
        req=self.request()
        auth=str(uuid4())
        self.assertTrue(self.authorize(req,auth))
        observation,pin=self.capture(seconds=seconds)
        return req,auth,observation,pin

    def revoke(self):
        with self.connect("admin") as conn:
            self.assertTrue(conn.execute("SELECT paper_ledger.revoke_mandate(%s,%s,1,1)",
                                        ("paper",self.scope.sleeve)).fetchone()[0])

    def test_actual_independent_roles_exact_current_receipts_and_replay(self):
        req,auth,observation,pin=self.prepare()
        self.assertEqual(self.verify(pin),observation.state_wire)
        with self.connect("reconciler") as conn:
            duplicate=record_reconciliation(conn,observation,snapshot_id=pin.snapshot_id,version=pin.version,
                expires_at=pin.expires_at,reconciliation_evidence_digest=pin.reconciliation_evidence_digest,
                unknown_liabilities=False,outstanding_liabilities_aud=D(0))
        self.assertFalse(duplicate.created)
        self.assertEqual(duplicate.pin,pin)
        self.assertFalse(self.authorize(req,auth))
        receipt=self.consume(req,auth,pin)
        self.assertTrue(receipt.created)
        self.assertEqual((receipt.scope,receipt.authorization_id,receipt.order_id,receipt.intent_digest,
                          receipt.commitment_aud,receipt.snapshot_pin),
                         (self.scope,auth,req.order_id,_admit(req).intent_digest,D(41),pin))
        self.assertEqual(self.consume(req,auth,pin),replace(receipt,created=False))
        self.assertEqual(self.counts(),(1,1,1,1))
        self.assertEqual(self.balance(),(D(959),D(41),D(0)))
        with self.assertRaises(self.pg.Error):
            self.verify(pin)
        self.assertGreater(self.observe().revision,observation.revision)

    def test_pregrant_and_superseded_pins_not_reused(self):
        self.activate()
        req=self.request()
        auth=str(uuid4())
        _,old=self.capture("before-grant",1)
        self.authorize(req,auth)
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,old)
        _,first=self.capture("post-grant",2)
        _,current=self.capture("latest",3)
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,first)
        self.assertEqual(self.counts(),(0,0,0,0))
        self.assertTrue(self.consume(req,auth,current).created)

    def test_exact_historical_retry_survives_expiry_and_revocation(self):
        req,auth,_,pin=self.prepare(seconds=0.6)
        receipt=self.consume(req,auth,pin)
        self.revoke()
        with self.connect() as conn:
            conn.execute("SELECT pg_sleep(0.7)")
        self.assertFalse(self.consume(req,auth,pin).created)
        self.assertEqual(self.consume(req,auth,pin),replace(receipt,created=False))
        self.assertEqual(self.counts(),(1,1,1,1))

    def test_expired_or_revoked_new_grant_never_creates_effect(self):
        req,auth,_,pin=self.prepare(seconds=0.4)
        with self.connect() as conn:
            conn.execute("SELECT pg_sleep(0.5)")
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,pin)
        _,next_pin=self.capture("next",2)
        self.revoke()
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,next_pin)
        self.assertEqual(self.counts(),(0,0,0,0))

    def test_mismatched_complete_pin_rolls_back_sql_consumption(self):
        req,auth,_,pin=self.prepare()
        before=self.observe()
        # SQL receives the true snapshot digest but not this altered source
        # digest. The driver must verify the full immutable receipt in the
        # same transaction and roll back the just-created SQL reservation.
        tampered=replace(pin,reconciliation_evidence_digest="b"*64)
        with self.assertRaisesRegex(ValueError,"Persisted reconciled admission differs"):
            self.consume(req,auth,tampered)
        self.assertEqual(self.counts(),(0,0,0,0))
        self.assertEqual(self.balance(),(D(1000),D(0),D(0)))
        self.assertEqual(self.observe().state_wire,before.state_wire)
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,replace(pin,snapshot_digest="c"*64))
        self.assertTrue(self.consume(req,auth,pin).created)

    def test_observation_and_scope_tamper_rejected(self):
        req,auth,observation,pin=self.prepare()
        with self.assertRaises(ValueError):
            replace(observation,state_wire=observation.state_wire+b" ")
        body=json.loads(observation.state_wire)
        body["scope"]["sleeve"]="other"
        wire=canonical_json(body)
        with self.assertRaises(ValueError):
            LedgerObservation(self.scope,observation.revision,wire,hashlib.sha256(wire).hexdigest(),
                              observation.observed_at,True)
        with self.assertRaises(ValueError):
            self.consume(req,auth,replace(pin,scope=Scope("other",Environment.PAPER)))
        with self.assertRaises(self.pg.Error):
            self.consume(replace(req,proposal=replace(req.proposal,win_probability=D("0.81"))),auth,pin)
        self.assertEqual(self.counts(),(0,0,0,0))

    def test_independent_second_pending_requires_fresh_pin(self):
        req,auth,_,pin=self.prepare()
        self.assertTrue(self.consume(req,auth,pin).created)
        second=self.request("TESTB")
        another=str(uuid4())
        self.assertTrue(self.authorize(second,another))
        with self.assertRaises(self.pg.Error):
            self.consume(second,another,pin)
        _,fresh=self.capture("second-pending",2)
        self.assertTrue(self.consume(second,another,fresh).created)
        self.assertEqual(self.counts(),(2,2,2,2))
        self.assertEqual(self.balance(),(D(918),D(82),D(0)))

    def test_roles_and_connection_guards_no_cross_capabilities(self):
        req,auth,observation,pin=self.prepare()
        with self.connect() as conn:
            with self.assertRaises(ValueError):
                read_ledger_observation(conn,self.scope)
        with self.connect("reader",set_role=False) as conn:
            with self.assertRaises(ValueError):
                read_ledger_observation(conn,self.scope)
        with self.connect("authorizer") as conn:
            with self.assertRaises(ValueError):
                consume_reconciled_fixture(conn,req,authorization_id=auth,mandate_version=1,
                                           epoch=1,snapshot_pin=pin)
        with self.connect("reconciler") as conn:
            with self.assertRaises(ValueError):
                authorize_fixture_candidate(conn,req,authorization_id=auth,mandate_version=1,
                                           epoch=1,expires_at=req.proposal.expires_at)
        with self.connect("admitter") as conn:
            with self.assertRaises(ValueError):
                record_reconciliation(conn,observation,snapshot_id="other",version=2,
                    expires_at=pin.expires_at,reconciliation_evidence_digest="a"*64,
                    unknown_liabilities=False,outstanding_liabilities_aud=D(0))
            for function in ("consume_bound_authorization","consume_bound_authorization_pre_recovery",
                             "consume_bound_authorization_pre_risk"):
                with self.assertRaises(self.pg.errors.InsufficientPrivilege):
                    conn.execute(f"SELECT paper_ledger.{function}(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        ("paper",self.scope.sleeve,auth,req.order_id,_admit(req).intent_digest,
                         1,1,D(41),candidate_intent_wire(req).decode()))
            with self.assertRaises(self.pg.errors.InsufficientPrivilege):
                conn.execute("UPDATE paper_ledger.sleeves SET reserved_cash_aud=0")
        self.assertEqual(self.counts(),(0,0,0,0))

    def test_concurrent_exact_replay_one_admission_receipt(self):
        req,auth,_,pin=self.prepare()
        barrier=Barrier(2)
        def consume(_):
            barrier.wait(timeout=5)
            return self.consume(req,auth,pin)
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts=list(pool.map(consume,range(2)))
        self.assertEqual(sorted(item.created for item in receipts),[False,True])
        self.assertEqual(replace(receipts[0],created=False),replace(receipts[1],created=False))
        self.assertEqual(self.counts(),(1,1,1,1))

    def test_unvalued_acquisition_blocks_reconciled_expansion(self):
        req,auth,_,pin=self.prepare()
        self.consume(req,auth,pin)
        admission=_admit(req)
        fill=FillEvent(str(uuid4()),self.scope,req.order_id,1,req.admission_at+timedelta(seconds=1),
                       "fill",D(2),D("19.25"),D("0.1"))
        final=FinalizeEvent(str(uuid4()),self.scope,req.order_id,2,req.admission_at+timedelta(seconds=2),
                            D(2),D("0.1"),D("38.6"))
        events=tuple(encode_event(x,observed_at=x.occurred_at) for x in (fill,final))
        receipt=replay_order(admission.intent,events,instrument=req.instrument).settlement
        digest=canonical_hash({"kind":"paper-fixture-settlement","schema_version":1,
                              "intent_digest":admission.intent_digest,"replay_hash":receipt.replay_hash,
                              "settlement_event_id":receipt.settlement_event_id})
        with self.connect() as conn:
            for envelope,payload in events:
                self.assertTrue(conn.execute("SELECT paper_ledger.append_event(%s,%s,%s,%s,%s,%s)",
                    ("paper",self.scope.sleeve,req.order_id,canonical_json(envelope.to_dict()).decode(),
                     canonical_hash(envelope.to_dict()),canonical_json(payload).decode())).fetchone()[0])
            self.assertTrue(conn.execute("SELECT paper_ledger.settle(%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",self.scope.sleeve,req.order_id,receipt.settlement_event_id,digest,
                 receipt.terminal_status,receipt.spend_aud,receipt.fee_aud)).fetchone()[0])
        with self.connect("position") as conn:
            self.assertTrue(conn.execute("SELECT paper_ledger.acquire_position(%s,%s,%s,%s,%s)",
                ("paper",self.scope.sleeve,req.order_id,receipt.settlement_event_id,
                 candidate_intent_wire(req).decode())).fetchone()[0])
        req2=self.request("TESTB")
        auth2=str(uuid4())
        self.assertTrue(self.authorize(req2,auth2))
        observation,pin2=self.capture("unvalued",2)
        self.assertEqual(json.loads(observation.state_wire)["valuation_status"],"unvalued")
        with self.assertRaisesRegex(self.pg.Error,"lacks independent valuation"):
            self.consume(req2,auth2,pin2)
        self.assertEqual(self.counts(),(1,1,1,1))

    def test_recovery_evidence_cannot_be_reused_as_complete_reconciliation(self):
        req,auth,_,pin=self.prepare()
        self.consume(req,auth,pin)
        second=self.request("TESTB")
        another=str(uuid4())
        self.authorize(second,another)
        _,fresh=self.capture("pending",2)
        admission=_admit(req)
        intent=RecoveryIntent(admission.intent,req.instrument,str(uuid4()))
        record=RecoveryEvent(str(uuid4()),self.scope,req.order_id,intent.intent_digest,1,
                             self.now(),RecoveryKind.ATTEMPT_RECORDED)
        with self.connect("recovery") as conn:
            self.assertTrue(conn.execute("SELECT paper_ledger.append_recovery_record(%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",self.scope.sleeve,req.order_id,admission.intent_digest,D(41),
                 intent.intent_digest,None,serialize_recovery_event(record).decode())).fetchone()[0])
        with self.assertRaises(self.pg.Error):
            self.consume(second,another,fresh)
        incomplete=self.observe()
        self.assertFalse(incomplete.complete)
        with self.connect("reconciler") as conn:
            with self.assertRaises(ValueError):
                record_reconciliation(conn,incomplete,snapshot_id="incomplete",version=3,
                    expires_at=incomplete.observed_at+timedelta(seconds=30),
                    reconciliation_evidence_digest="c"*64,unknown_liabilities=False,
                    outstanding_liabilities_aud=D(0))
        self.assertEqual(self.counts(),(1,1,1,1))

    def test_no_implicit_grant_and_stale_observation_cannot_be_recorded(self):
        self.activate()
        req=self.request()
        auth=str(uuid4())
        old=self.observe()
        _,pin=self.capture("before-grant")
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,pin)
        self.assertEqual(self.counts(),(0,0,0,0))
        self.authorize(req,auth)
        with self.connect("reconciler") as conn:
            with self.assertRaises(self.pg.Error):
                record_reconciliation(conn,old,snapshot_id="stale",version=2,
                    expires_at=old.observed_at+timedelta(seconds=30),
                    reconciliation_evidence_digest="d"*64,unknown_liabilities=False,
                    outstanding_liabilities_aud=D(0))
        _,fresh=self.capture("after-grant",2)
        self.assertTrue(self.consume(req,auth,fresh).created)

    def test_expired_grant_with_current_pin_is_denied(self):
        self.activate()
        req=self.request()
        auth=str(uuid4())
        self.authorize(req,auth,expires=req.admission_at+timedelta(seconds=0.5))
        _,pin=self.capture()
        with self.connect() as conn:
            conn.execute("SELECT pg_sleep(0.6)")
        self.assertEqual(self.verify(pin),self.observe().state_wire)
        with self.assertRaisesRegex(self.pg.Error,"paper authorization expired"):
            self.consume(req,auth,pin)
        self.assertEqual(self.counts(),(0,0,0,0))

    def test_expired_snapshot_duplicate_is_historical_not_fresh(self):
        req,auth,observation,pin=self.prepare(seconds=0.4)
        with self.connect() as conn:
            conn.execute("SELECT pg_sleep(0.5)")
        with self.connect("reconciler") as conn:
            receipt=record_reconciliation(conn,observation,snapshot_id=pin.snapshot_id,
                version=pin.version,expires_at=pin.expires_at,
                reconciliation_evidence_digest=pin.reconciliation_evidence_digest,
                unknown_liabilities=False,outstanding_liabilities_aud=D(0))
        self.assertFalse(receipt.created)
        self.assertEqual(receipt.pin,pin)
        with self.assertRaises(self.pg.Error):
            self.verify(pin)
        with self.assertRaises(self.pg.Error):
            self.consume(req,auth,pin)
        self.assertEqual(self.counts(),(0,0,0,0))

    def test_untrusted_observation_wire_schema_and_exact_arithmetic(self):
        observation = self.observe()
        body = json.loads(observation.state_wire)
        malformed = [
            (bytearray(observation.state_wire), "immutable fixture wire"),
            (b"", "immutable fixture wire"),
            (b"x" * (4 * 1024 * 1024 + 1), "immutable fixture wire"),
            (b"[]", "Invalid canonical fixture wire"),
            (b'{"x":1, "y":2}', "Invalid canonical fixture wire"),
            (b"\xff", "Invalid canonical fixture wire"),
        ]
        for wire, error in malformed:
            with self.subTest(error=error, size=len(wire)):
                with self.assertRaisesRegex(ValueError, error):
                    replace(observation, state_wire=wire,
                            state_digest=hashlib.sha256(wire).hexdigest())
        for key, value, error in [
            ("balance", [], "balance schema"),
            ("original_open_planned_risk_aud", 1, "fixed-point"),
            ("original_gross_notional_aud", "1000000000000001", "aggregate outside"),
            ("state_changed_at", 1, "canonical UTC"),
            ("state_changed_at", body["state_changed_at"].replace("Z", "+00:00"), "canonical UTC"),
            ("position_cost_aud", "1", "inconsistent cash"),
        ]:
            with self.subTest(key=key, value=value):
                altered = canonical_json({**body, key: value})
                with self.assertRaisesRegex(ValueError, error):
                    replace(observation, state_wire=altered,
                            state_digest=hashlib.sha256(altered).hexdigest())
        for version in (False, 0, 2**63):
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "positive bounded"):
                    replace(observation, revision=version)
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_explicit_input_and_complete_pin_guards(self):
        req, auth, observation, pin = self.prepare()
        for expires in (pin.observed_at, pin.observed_at+timedelta(seconds=61)):
            with self.assertRaisesRegex(ValueError, "bounded reconciliation expiration"):
                replace(pin, expires_at=expires)
        with self.connect("authorizer") as conn:
            for expiry in (req.admission_at, req.proposal.expires_at+timedelta(seconds=1)):
                with self.assertRaisesRegex(ValueError, "explicitly bounded"):
                    authorize_fixture_candidate(conn, req, authorization_id=str(uuid4()),
                        mandate_version=1, epoch=1, expires_at=expiry)
        with self.connect("reconciler") as conn:
            for expiry, unknown, amount in (
                (observation.observed_at, False, D(0)),
                (pin.expires_at, True, D(0)),
                (pin.expires_at, False, D("0.01")),
            ):
                with self.assertRaisesRegex(ValueError, "known zero liabilities"):
                    record_reconciliation(conn, observation, snapshot_id="invalid", version=2,
                        expires_at=expiry, reconciliation_evidence_digest="a"*64,
                        unknown_liabilities=unknown, outstanding_liabilities_aud=amount)
        with self.connect("reader") as conn:
            with self.assertRaisesRegex(TypeError, "immutable snapshot pin"):
                verify_reconciliation(conn, None)
            with self.assertRaisesRegex(ValueError, "differs from the complete pin"):
                verify_reconciliation(conn, replace(pin, reconciliation_evidence_digest="b"*64))
        with self.connect("admitter") as conn:
            with self.assertRaisesRegex(TypeError, "immutable snapshot pin"):
                consume_reconciled_fixture(conn, req, authorization_id=auth,
                    mandate_version=1, epoch=1, snapshot_pin=None)
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        self.assertTrue(self.consume(req, auth, pin).created)

    def test_actual_socket_directory_permissions_and_transaction_mode(self):
        with self.connect("reader") as conn:
            conn.autocommit = False
            with self.assertRaisesRegex(ValueError, "separate private Unix-socket"):
                read_ledger_observation(conn, self.scope)
            conn.autocommit = True
            socket = Path(self.socket)
            # Restrict (never widen) our own temporary directory to check exact
            # ownership-mode admission. Already-open connection remains usable.
            socket.chmod(0o500)
            try:
                with self.assertRaisesRegex(ValueError, "owner-private fixture socket directory"):
                    read_ledger_observation(conn, self.scope)
            finally:
                socket.chmod(0o700)
            self.assertTrue(read_ledger_observation(conn, self.scope).complete)

    def test_future_dated_admission_grant_rolls_back(self):
        self.activate()
        req = self.request()
        # Candidate can be internally valid against its own supplied time
        # while still being ahead of the actual locked database clock.
        future = self.now() + timedelta(seconds=5)
        req = replace(req, admission_at=future, instrument_observed_at=future,
            snapshot=replace(req.snapshot, observed_at=future),
            proposal=replace(req.proposal, observed_at=future,
                expires_at=future+timedelta(seconds=30)))
        self.assertTrue(_admit(req).allowed)
        before = self.observe()
        auth = str(uuid4())
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.authorize(req, auth)
        self.assertEqual(self.observe().state_wire, before.state_wire)
        with self.connect() as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM paper_ledger.authorizations WHERE sleeve_id=%s",
                (self.scope.sleeve,)).fetchone()[0], 0)

    def test_driver_completion_deadline_with_actual_database_delay(self):
        # Model a slow final round-trip without altering clocks, SQL outcomes,
        # fixture roles or the immutable tables. Each wrapped cursor executes
        # an actual server-side delay before its final clock check.
        class DelayedClock:
            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def cursor(self):
                from contextlib import contextmanager

                @contextmanager
                def delayed():
                    with self.connection.cursor() as cursor:
                        class RoundTrip:
                            def execute(self, query, *args):
                                if query == "SELECT clock_timestamp()":
                                    cursor.execute("SELECT pg_sleep(1.2)")
                                return cursor.execute(query, *args)

                            def __getattr__(self, name):
                                return getattr(cursor, name)

                        yield RoundTrip()
                return delayed()

        self.activate()
        req = self.request()
        auth = str(uuid4())
        self.authorize(req, auth)
        observation = self.observe()
        # A newly recorded snapshot must disappear on a completion timeout.
        with self.connect("reconciler") as conn:
            with self.assertRaisesRegex(ValueError, "expired before driver transaction"):
                record_reconciliation(DelayedClock(conn), observation, snapshot_id="slow-record", version=1,
                    expires_at=observation.observed_at+timedelta(seconds=0.8),
                    reconciliation_evidence_digest="a"*64, unknown_liabilities=False,
                    outstanding_liabilities_aud=D(0))
        with self.connect() as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM paper_ledger.risk_snapshots WHERE sleeve_id=%s",
                (self.scope.sleeve,)).fetchone()[0], 0)
        _, pin = self.capture(seconds=0.8)
        with self.connect("reader") as conn:
            with self.assertRaisesRegex(ValueError, "no longer current"):
                verify_reconciliation(DelayedClock(conn), pin)
        _, current = self.capture("fresh", 2, seconds=0.8)
        with self.connect("admitter") as conn:
            with self.assertRaisesRegex(ValueError, "expired before driver transaction"):
                consume_reconciled_fixture(DelayedClock(conn), req, authorization_id=auth,
                    mandate_version=1, epoch=1, snapshot_pin=current)
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        self.assertEqual(self.balance(), (D(1000), D(0), D(0)))
        _, fresh = self.capture("after-timeout", 3)
        self.assertTrue(self.consume(req, auth, fresh).created)

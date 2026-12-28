"""Private real-PostgreSQL reconciliation snapshot qualification."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import os
import selectors
import subprocess
from threading import Barrier
import unittest
from uuid import uuid4

from ai_quant.contracts import SpotInstrument, canonical_json
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_candidate import evaluate_candidate
from ai_quant.paper_event_replay import encode_event
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from tests.integration import test_paper_positions as position_tests
from tests.integration import test_paper_postgres as reservation_tests


D=Decimal
RECONCILER="ai_quant_paper_reconciler"
RISK="ai_quant_paper_risk_reader"


def quote(value):
    return "'" + value.replace("'", "''") + "'"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperRiskSnapshotTests(unittest.TestCase):
    setUpClass=classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql=classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    reservation=reservation_tests.PaperPostgresTests.reservation
    assert_rejected=reservation_tests.PaperPostgresTests.assert_rejected
    append=position_tests.PaperPositionTests.append
    settle=position_tests.PaperPositionTests.settle
    raw_settlement=position_tests.PaperPositionTests.raw_settlement
    acquire=position_tests.PaperPositionTests.acquire

    def setUp(self):
        self.sleeve="snapshot-"+uuid4().hex
        self.scope=Scope(self.sleeve,Environment.PAPER)
        self.order=str(uuid4())
        self.sql(f"""INSERT INTO paper_ledger.sleeves
            (environment,sleeve_id,opening_cash_aud,capital_limit_aud)
            VALUES ('paper','{self.sleeve}',1000,1000);""")

    def state(self, *, sleeve=None, role=RECONCILER):
        name=sleeve or self.sleeve
        raw=self.sql(f"SET ROLE {role}; SELECT state_revision,state_json,state_digest,complete "
                     f"FROM paper_ledger.read_risk_state('paper','{name}');").stdout.strip()
        revision,wire,digest,complete=raw.split("|",3)
        self.assertEqual(hashlib.sha256(wire.encode()).hexdigest(),digest)
        parsed=json.loads(wire)
        self.assertEqual(canonical_json(parsed).decode(),wire)
        self.assertEqual(parsed["state_revision"],int(revision))
        self.assertEqual(parsed["complete"],complete=="t")
        return int(revision),wire,digest,complete=="t"

    def now(self):
        return self.sql("SELECT clock_timestamp();").stdout.strip()

    def observation_times(self, seconds=30):
        return tuple(self.sql(f"SELECT clock_timestamp(),clock_timestamp()+interval '{seconds} seconds';"
                              ).stdout.strip().split("|"))

    def record(self, evidence, times, *, identity="snapshot-1", version=1, source="a"*64,
               unknown="false", liabilities="0", sleeve=None, role=RECONCILER):
        revision,wire,digest,_=evidence
        name=sleeve or self.sleeve
        return (f"SET ROLE {role}; SELECT paper_ledger.record_risk_snapshot('paper','{name}',"
                f"'{identity}',{version},{revision},{quote(times[0])},{quote(times[1])},"
                f"{quote(wire)},'{digest}','{source}',{unknown},{liabilities});")

    def receipt(self, identity="snapshot-1"):
        wire,digest,ready,reconciled=self.sql(f"""SET ROLE {RISK};
            SELECT snapshot_json,snapshot_digest,admission_ready,ledger_reconciled
            FROM paper_ledger.risk_snapshots WHERE sleeve_id='{self.sleeve}'
            AND snapshot_id='{identity}';""").stdout.strip().split("|",3)
        self.assertEqual(hashlib.sha256(wire.encode()).hexdigest(),digest)
        self.assertEqual(canonical_json(json.loads(wire)).decode(),wire)
        self.assertEqual((ready,reconciled),("f","t"))
        return digest

    def verify(self,evidence,digest,*,identity="snapshot-1",version=1,role=RISK,sleeve=None):
        return (f"SET ROLE {role}; SELECT paper_ledger.verify_risk_snapshot('paper',"
                f"'{sleeve or self.sleeve}','{identity}',{version},{evidence[0]},'{digest}');")

    def generation(self):
        return self.sql(f"SELECT risk_snapshot_generation FROM paper_ledger.sleeves "
                        f"WHERE sleeve_id='{self.sleeve}';").stdout.strip()

    def count(self):
        return self.sql(f"SELECT count(*) FROM paper_ledger.risk_snapshots "
                        f"WHERE sleeve_id='{self.sleeve}';").stdout.strip()

    def assert_current(self,evidence,digest,**kwargs):
        self.assertEqual(self.sql(self.verify(evidence,digest,**kwargs)).stdout.strip(),evidence[1])

    def prepare_bound(self):
        now=datetime.fromisoformat(self.now())
        expiry=now+timedelta(seconds=45)
        self.instrument=SpotInstrument("synthetic-test","TEST","AUD",2,2,
                                       D("0.01"),D("0.01"),D("0.01"),D("10"),D("1"))
        mandate=Mandate.from_strings("0.55","1000","10","1")
        snapshot=FinancialSnapshot(self.scope,D(1000),D(1000),D(0),D(0),now,True,False)
        proposal=SpotProposal("proposal","group",self.scope,"TEST/AUD",D(2),D(20),D(18),
                              D(1),D("0.8"),now,expiry)
        initial=self.state()
        self.sql(f"SELECT paper_ledger.activate_mandate('paper','{self.sleeve}',1,"
                 f"'{(now+timedelta(seconds=90)).isoformat()}',0.55,1000,10,1);")
        activated=self.state()
        self.assertGreater(activated[0],initial[0])
        result=evaluate_candidate(mandate,snapshot,proposal,self.instrument,expected_venue="synthetic-test",
                                  instrument_observed_at=now,order_id=self.order,now=now)
        self.assertTrue(result.allowed)
        self.intent=result.intent
        self.intent_digest=result.intent_digest
        self.wire=result.intent_wire.decode()
        self.sql(f"SELECT paper_ledger.authorize_intent('paper','{self.sleeve}','auth','{self.order}',"
                 f"'{self.intent_digest}',1,1,'{expiry.isoformat()}',41);")
        granted=self.state()
        self.assertGreater(granted[0],activated[0])
        statement=(f"SET ROLE ai_quant_paper_admitter; SELECT paper_ledger.consume_bound_authorization("
                   f"'paper','{self.sleeve}','auth','{self.order}','{self.intent_digest}',1,1,41,{quote(self.wire)});")
        self.assertEqual(self.sql(statement).stdout.strip(),"t")
        pending=self.state()
        self.assertGreater(pending[0],granted[0])
        self.assertEqual(self.sql(statement).stdout.strip(),"f")
        self.assertEqual(self.state(),pending)
        return pending

    def event(self,sequence,kind,*args):
        date=self.intent.created_at+timedelta(seconds=sequence)
        return encode_event(kind(str(uuid4()),self.scope,self.order,sequence,date,*args),
                            observed_at=date+timedelta(seconds=1))

    def test_empty_snapshot_exact_duplicate_and_no_invented_equity(self):
        evidence=self.state()
        state=json.loads(evidence[1])
        self.assertTrue(evidence[3])
        self.assertEqual(evidence[0],1)
        self.assertEqual(state["balance"],{
            "opening_cash_aud":"1000","cash_balance_aud":"1000","reserved_cash_aud":"0",
            "consumed_cash_aud":"0","available_cash_aud":"1000","committed_capital_aud":"0",
            "capital_limit_aud":"1000"})
        self.assertNotIn("equity_aud",state)
        self.assertEqual(state["recovery_journal"],{"record_count":0,
            "evidence_digest":hashlib.sha256(b"").hexdigest(),"unresolved":False})
        self.assertEqual(state["valuation_status"],"not_applicable")
        self.assertFalse(state["admission_ready"])
        times=self.observation_times()
        command=self.record(evidence,times)
        self.assertEqual(self.sql(command).stdout.strip(),"t")
        self.assertEqual(self.sql(command).stdout.strip(),"f")
        self.assertEqual(self.state(),evidence)
        self.assertEqual(self.generation(),"1")
        self.assert_current(evidence,self.receipt())

    def test_locked_pending_and_confirmed_position_revision_evidence(self):
        pending=self.prepare_bound()
        state=json.loads(pending[1])
        self.assertTrue(pending[3])
        self.assertEqual(D(state["balance"]["reserved_cash_aud"]),D(41))
        self.assertEqual(D(state["original_open_planned_risk_aud"]),D(5))
        self.assertEqual(D(state["original_gross_notional_aud"]),D(40))
        self.assertEqual(state["orders"][0]["authorization"]["authorization_id"],"auth")
        self.assertEqual(state["orders"][0]["risk"]["intent_digest"],self.intent_digest)
        times=self.observation_times()
        original=self.record(pending,times)
        self.sql(original)
        receipt=self.receipt()
        self.assert_current(pending,receipt)
        fill=self.event(1,FillEvent,"fill",D(2),D("19.25"),D("0.1"))
        final=self.event(2,FinalizeEvent,D(2),D("0.1"),D("38.6"))
        self.append((fill,))
        partial=self.state()
        self.assertGreater(partial[0],pending[0])
        self.assertFalse(partial[3])
        self.assert_rejected(self.verify(pending,receipt),"no longer matches locked ledger")
        self.assertEqual(self.sql(original).stdout.strip(),"f")
        self.assert_rejected(self.record(partial,self.observation_times(),identity="next",version=2,source="b"*64),
                             "unresolved accounting")
        self.append((final,))
        terminal=self.state()
        self.assertGreater(terminal[0],partial[0])
        self.settle((fill,final))
        settled=self.state()
        self.assertGreater(settled[0],terminal[0])
        self.assertFalse(settled[3])
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        acquired=self.state()
        self.assertGreater(acquired[0],settled[0])
        self.assertTrue(acquired[3])
        body=json.loads(acquired[1])
        self.assertEqual(body["valuation_status"],"unvalued")
        self.assertNotIn("equity_aud",body)
        self.assertEqual(D(body["position_cost_aud"]),D("38.6"))
        self.assertEqual(D(body["balance"]["available_cash_aud"]),D("961.4"))
        self.assertEqual(D(body["balance"]["committed_capital_aud"]),D("38.6"))
        self.assertEqual(D(body["original_open_planned_risk_aud"]),D(5))
        self.assertEqual(body["orders"][0]["position"]["quantity"],"2")
        self.assertEqual(body["orders"][0]["position"]["fill_count"],1)
        self.assertEqual(body["orders"][0]["event_count"],2)
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"f")
        self.assertEqual(self.state(),acquired)
        self.sql(self.record(acquired,self.observation_times(),identity="next",version=2,source="b"*64))
        self.assert_current(acquired,self.receipt("next"),identity="next",version=2)
        self.assertFalse(body["admission_ready"])

    def test_legacy_untracked_and_zero_settlement_fail_closed(self):
        self.sql(self.reservation(self.order))
        pending=self.state()
        self.assertFalse(pending[3])
        reasons=[r["reason"] for r in json.loads(pending[1])["incomplete_reasons"]]
        self.assertIn("untracked_active_risk",reasons)
        self.assert_rejected(self.record(pending,self.observation_times()),"unresolved accounting")
        self.raw_settlement("legacy-zero","a"*64,"cancelled","0","0")
        zero=self.state()
        self.assertFalse(zero[3])
        self.assertIn("unverified_zero_settlement",
                      [r["reason"] for r in json.loads(zero[1])["incomplete_reasons"]])
        self.assertEqual(self.count(),"0")

    def test_cross_scope_digest_and_liability_rejected(self):
        evidence=self.state()
        times=self.observation_times()
        other="snapshot-"+uuid4().hex
        self.sql(f"""INSERT INTO paper_ledger.sleeves
            (environment,sleeve_id,opening_cash_aud,capital_limit_aud)
            VALUES ('paper','{other}',1000,1000);""")
        self.assert_rejected(self.record(evidence,self.observation_times(),sleeve=other),"differs from locked ledger")
        revision,wire,digest,complete=evidence
        bad=(revision,wire,"b"*64,complete)
        self.assert_rejected(self.record(bad,times),"invalid independent")
        altered=json.loads(wire)
        altered["balance"]["available_cash_aud"]="999"
        altered_wire=canonical_json(altered).decode()
        tampered=(revision,altered_wire,hashlib.sha256(altered_wire.encode()).hexdigest(),True)
        self.assert_rejected(self.record(tampered,times),"differs from locked ledger")
        self.assert_rejected(self.record(evidence,times,unknown="true"),"invalid independent")
        self.assert_rejected(self.record(evidence,times,liabilities="0.01"),"invalid independent")
        self.assertEqual(self.count(),"0")

    def test_version_source_replay_expiry_and_latest_pin(self):
        evidence=self.state()
        times=self.observation_times()
        first=self.record(evidence,times)
        self.sql(first)
        digest=self.receipt()
        self.assert_rejected(self.record(evidence,times,source="b"*64),"conflicting risk snapshot identity")
        self.assert_rejected(self.record(evidence,times,identity="new",version=2),"already consumed")
        self.assert_rejected(self.record(evidence,times,identity="new",version=3,source="b"*64),"version conflict")
        self.assert_rejected(self.verify(evidence,"c"*64),"pin mismatch")
        short=self.observation_times(seconds="0.5")
        second=self.record(evidence,short,identity="second",version=2,source="b"*64)
        self.sql(second)
        second_digest=self.receipt("second")
        self.assert_rejected(self.verify(evidence,digest),"expired or superseded")
        self.assert_current(evidence,second_digest,identity="second",version=2)
        self.sql("SELECT pg_sleep(0.6);")
        self.assert_rejected(self.verify(evidence,second_digest,identity="second",version=2),"expired or superseded")
        self.assertEqual(self.sql(second).stdout.strip(),"f")
        self.assertEqual(self.state(),evidence)
        self.assertEqual(self.generation(),"2")

    def test_old_revision_observation_and_revoke_invalidate(self):
        pending=self.prepare_bound()
        times=self.observation_times()
        self.sql(self.record(pending,times))
        digest=self.receipt()
        self.sql(f"SELECT paper_ledger.revoke_mandate('paper','{self.sleeve}',1,1);")
        new=self.state()
        self.assertGreater(new[0],pending[0])
        self.assert_rejected(self.verify(pending,digest),"no longer matches locked ledger")
        self.assert_rejected(self.record(new,times,identity="after",version=2,source="b"*64),
                             "stale or future")
        self.sql(self.record(new,self.observation_times(),identity="after",version=2,source="b"*64))
        self.assert_current(new,self.receipt("after"),identity="after",version=2)

    def test_simultaneous_exact_reconciliation_has_one_effect(self):
        evidence=self.state()
        statement=self.record(evidence,self.observation_times())
        barrier=Barrier(2)
        def record(_):
            barrier.wait(timeout=5)
            return self.sql(statement)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(record,range(2)))
        self.assertEqual(sorted(result.stdout.strip() for result in results),["f","t"])
        self.assertEqual(self.count(),"1")
        self.assertEqual(self.generation(),"1")
        self.assertEqual(self.state(),evidence)

    def stale_transaction(self, evidence, digest, mutate):
        proc=subprocess.Popen(self.psql,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE,text=True,env=self.env)
        try:
            proc.stdin.write(f"BEGIN ISOLATION LEVEL REPEATABLE READ; SET ROLE {RISK}; "
                             f"SELECT count(*) FROM paper_ledger.risk_snapshots WHERE "
                             f"sleeve_id='{self.sleeve}';\n")
            proc.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(proc.stdout.readline().strip(),"1")
            mutate()
            proc.stdin.write(self.verify(evidence,digest)+"COMMIT;\n")
            proc.stdin.flush()
            _,err=proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode,0)
            self.assertIn("could not serialize access",err)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_stale_repeatable_read_financial_revision_fails_closed(self):
        evidence=self.state()
        self.sql(self.record(evidence,self.observation_times()))
        digest=self.receipt()
        self.stale_transaction(evidence,digest,lambda:self.sql(self.reservation(self.order)))
        self.assert_rejected(self.verify(evidence,digest),"no longer matches locked ledger")

    def test_stale_repeatable_read_snapshot_generation_fails_closed(self):
        evidence=self.state()
        self.sql(self.record(evidence,self.observation_times()))
        digest=self.receipt()
        self.stale_transaction(evidence,digest,lambda:self.sql(self.record(
            evidence,self.observation_times(),identity="second",version=2,source="b"*64)))
        self.assertEqual(self.state(),evidence)
        self.assert_rejected(self.verify(evidence,digest),"expired or superseded")

    def test_transaction_rollback_and_immutable_audit(self):
        evidence=self.state()
        statement=self.record(evidence,self.observation_times())
        result=self.sql("BEGIN;"+statement+"SELECT 1/0; COMMIT;",check=False)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.count(),"0")
        self.assertEqual(self.generation(),"0")
        self.assertEqual(self.state(),evidence)
        self.sql("""CREATE FUNCTION paper_ledger.fixture_fail_snapshot() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'fixture snapshot failure'; END; $$;
            CREATE TRIGGER fixture_fail_snapshot BEFORE INSERT ON paper_ledger.risk_snapshots
            FOR EACH ROW WHEN (NEW.snapshot_id='fail') EXECUTE FUNCTION paper_ledger.fixture_fail_snapshot();""")
        self.assert_rejected(self.record(evidence,self.observation_times(),identity="fail"),
                             "fixture snapshot failure")
        self.assertEqual(self.count(),"0")
        self.assertEqual(self.generation(),"0")
        self.sql(statement)
        for command in ("UPDATE paper_ledger.risk_snapshots SET version=2;",
                        "DELETE FROM paper_ledger.risk_snapshots;",
                        "TRUNCATE paper_ledger.risk_snapshots;"):
            self.assert_rejected(command,"immutable reservation audit")

    def test_role_boundary_no_admission_or_direct_dml(self):
        evidence=self.state()
        times=self.observation_times()
        self.assert_rejected(self.record(evidence,times,role=RISK),"permission denied")
        self.sql(self.record(evidence,times))
        digest=self.receipt()
        self.assert_rejected(self.verify(evidence,digest,role=RECONCILER),"permission denied")
        for role in (RISK,RECONCILER):
            self.assert_rejected(f"SET ROLE {role};"+self.reservation(),"permission denied")
            self.assert_rejected(f"SET ROLE {role}; UPDATE paper_ledger.sleeves SET reserved_cash_aud=0;",
                                 "permission denied")
            self.assert_rejected(f"SET ROLE {role}; UPDATE paper_ledger.risk_snapshots SET version=2;",
                                 "permission denied")
        self.assert_rejected(f"SET ROLE ai_quant_paper_admitter; SELECT "
                             f"paper_ledger.read_risk_state('paper','{self.sleeve}');","permission denied")

    def test_inconsistent_ledger_projection_is_not_reconciled(self):
        initial=self.state()
        self.sql(f"UPDATE paper_ledger.sleeves SET reserved_cash_aud=1 "
                 f"WHERE sleeve_id='{self.sleeve}';")
        inconsistent=self.state()
        self.assertGreater(inconsistent[0],initial[0])
        self.assertFalse(inconsistent[3])
        self.assertIn("ledger_projection_mismatch",[reason["reason"] for reason
                      in json.loads(inconsistent[1])["incomplete_reasons"]])
        self.assert_rejected(self.record(inconsistent,self.observation_times()),"unresolved accounting")
        self.assertEqual(self.count(),"0")

    def test_distinct_simultaneous_snapshot_ids_same_version_conflict(self):
        evidence=self.state()
        times=self.observation_times()
        statements=(self.record(evidence,times),
                    self.record(evidence,times,identity="other",source="b"*64))
        barrier=Barrier(2)
        def record(statement):
            barrier.wait(timeout=5)
            return self.sql(statement,check=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(record,statements))
        self.assertEqual(sorted(r.returncode==0 for r in results),[False,True])
        self.assertIn("version conflict",next(r.stderr for r in results if r.returncode))
        self.assertEqual(self.count(),"1")
        self.assertEqual(self.generation(),"1")
        self.assertEqual(self.state(),evidence)

    def test_expiry_during_snapshot_insert_rolls_back_generation(self):
        evidence=self.state()
        self.sql("""CREATE FUNCTION paper_ledger.fixture_delay_snapshot() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.7); RETURN NEW; END; $$;
            CREATE TRIGGER fixture_delay_snapshot BEFORE INSERT ON paper_ledger.risk_snapshots
            FOR EACH ROW WHEN (NEW.snapshot_id='slow') EXECUTE FUNCTION paper_ledger.fixture_delay_snapshot();""")
        self.assert_rejected(self.record(evidence,self.observation_times(seconds="0.5"),identity="slow"),
                             "expired during reconciliation")
        self.assertEqual(self.count(),"0")
        self.assertEqual(self.generation(),"0")
        self.assertEqual(self.state(),evidence)

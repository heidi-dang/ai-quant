"""Real isolated PostgreSQL qualification of the separate reconciled pathway."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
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

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import FinancialSnapshot, Mandate, SpotProposal
from ai_quant.paper_candidate import evaluate_candidate
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_recovery import RecoveryEvent, RecoveryIntent, RecoveryKind
from ai_quant.recovery_wire import serialize_recovery_event
from tests.integration import test_paper_authority as authority_tests
from tests.integration import test_paper_positions as position_tests
from tests.integration import test_paper_risk_snapshot as snapshot_tests
from tests.integration import test_paper_postgres as reservation_tests


D=Decimal
ROLE="ai_quant_paper_reconciled_admitter"


def quote(value):
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True)
class Grant:
    authorization_id: str
    order_id: str
    digest: str
    wire: str
    commitment: Decimal
    intent: object
    instrument: SpotInstrument

    def args(self):
        return (f"'{self.authorization_id}','{self.order_id}','{self.digest}',1,1,"
                f"{self.commitment},{quote(self.wire)}")


@dataclass(frozen=True)
class Pin:
    identity: str
    version: int
    revision: int
    digest: str

    def args(self):
        return f"'{self.identity}',{self.version},{self.revision},'{self.digest}'"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperReconciledAdmissionTests(unittest.TestCase):
    setUpClass=classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql=classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    reservation=reservation_tests.PaperPostgresTests.reservation
    assert_rejected=reservation_tests.PaperPostgresTests.assert_rejected
    setUp=snapshot_tests.PaperRiskSnapshotTests.setUp
    state=snapshot_tests.PaperRiskSnapshotTests.state
    now=snapshot_tests.PaperRiskSnapshotTests.now
    observation_times=snapshot_tests.PaperRiskSnapshotTests.observation_times
    record=snapshot_tests.PaperRiskSnapshotTests.record
    receipt=snapshot_tests.PaperRiskSnapshotTests.receipt
    verify=snapshot_tests.PaperRiskSnapshotTests.verify
    generation=snapshot_tests.PaperRiskSnapshotTests.generation
    race_with_lock=authority_tests.PaperAuthorityTests.race_with_lock
    append=position_tests.PaperPositionTests.append
    settle=position_tests.PaperPositionTests.settle
    raw_settlement=position_tests.PaperPositionTests.raw_settlement
    acquire=position_tests.PaperPositionTests.acquire
    event=snapshot_tests.PaperRiskSnapshotTests.event

    def activate(self):
        now=datetime.fromisoformat(self.now())
        self.sql(f"SET ROLE ai_quant_paper_mandate_admin; SELECT paper_ledger.activate_mandate("
                 f"'paper','{self.sleeve}',1,'{(now+timedelta(seconds=90)).isoformat()}',0.55,1000,10,1);")

    def grant(self, identity="grant-a", base="TESTA", *, available=None, committed=None,
              equity=None, planned=None, expiry_seconds=45):
        now=datetime.fromisoformat(self.now())
        expires=now+timedelta(seconds=45)
        state=json.loads(self.state()[1])
        ledger=state["balance"]
        order=str(uuid4())
        instrument=SpotInstrument("synthetic-test",base,"AUD",2,2,
                                    D("0.01"),D("0.01"),D("0.01"),D("10"),D("1"))
        mandate=Mandate.from_strings("0.55","1000","10","1")
        snapshot=FinancialSnapshot(self.scope,
            D(ledger["cash_balance_aud"] if equity is None else equity),
            D(ledger["available_cash_aud"] if available is None else available),
            D(ledger["committed_capital_aud"] if committed is None else committed),
            D(state["original_open_planned_risk_aud"] if planned is None else planned),
            now,True,False)
        proposal=SpotProposal("proposal-"+identity,"group-"+identity,self.scope,
            base+"/AUD",D(2),D(20),D(18),D(1),D("0.8"),now,expires)
        result=evaluate_candidate(mandate,snapshot,proposal,instrument,
            expected_venue="synthetic-test",instrument_observed_at=now,order_id=order,now=now)
        self.assertTrue(result.allowed)
        grant=Grant(identity,order,result.intent_digest,result.intent_wire.decode(),
                    result.risk.cash_commitment_aud,result.intent,instrument)
        self.assertEqual(self.sql(f"SET ROLE ai_quant_paper_authorizer; SELECT paper_ledger.authorize_intent("
            f"'paper','{self.sleeve}','{identity}','{order}','{grant.digest}',1,1,"
            f"'{(now+timedelta(seconds=expiry_seconds)).isoformat()}',{grant.commitment});").stdout.strip(),"t")
        return grant

    def capture(self, identity="snapshot-1", version=1, source="a"*64, seconds=30):
        evidence=self.state()
        self.assertTrue(evidence[3])
        statement=self.record(evidence,self.observation_times(seconds=seconds),
                              identity=identity,version=version,source=source)
        self.assertEqual(self.sql(statement).stdout.strip(),"t")
        return Pin(identity,version,evidence[0],self.receipt(identity))

    def consume(self, grant, pin, *, role=ROLE, environment="paper", sleeve=None):
        return (f"SET ROLE {role}; SELECT paper_ledger.consume_reconciled_authorization("
                f"'{environment}','{sleeve or self.sleeve}',{grant.args()},{pin.args()});")

    def legacy(self, grant, name="consume_bound_authorization", role="ai_quant_paper_admitter"):
        return (f"SET ROLE {role}; SELECT paper_ledger.{name}('paper','{self.sleeve}',{grant.args()});")

    def balanced(self):
        return self.sql(f"""SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,
            remaining_capital_aud,reservation_count,settlement_count
            FROM paper_ledger.balances WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def counts(self):
        return self.sql(f"""SELECT
            (SELECT count(*) FROM paper_ledger.authorization_consumptions WHERE sleeve_id='{self.sleeve}'),
            (SELECT count(*) FROM paper_ledger.bound_risk_receipts WHERE sleeve_id='{self.sleeve}'),
            (SELECT count(*) FROM paper_ledger.reconciled_admission_receipts WHERE sleeve_id='{self.sleeve}');"""
            ).stdout.strip()

    def prepare(self):
        self.activate()
        grant=self.grant()
        return grant,self.capture()

    def test_exact_receipt_and_historical_replay_after_revoke(self):
        grant,pin=self.prepare()
        before=self.state()
        command=self.consume(grant,pin)
        self.assertEqual(self.sql(command).stdout.strip(),"t")
        self.assertEqual(self.balanced(),"959|41|0|959|1|0")
        self.assertEqual(self.counts(),"1|1|1")
        row=self.sql(f"""SET ROLE {ROLE}; SELECT authorization_id,reservation_id,intent_digest,
            commitment_aud,mandate_version,epoch,snapshot_id,snapshot_version,snapshot_state_revision,
            snapshot_digest,candidate_json FROM paper_ledger.reconciled_admission_receipts
            WHERE sleeve_id='{self.sleeve}';""").stdout.strip().split("|",10)
        self.assertEqual(row,[grant.authorization_id,grant.order_id,grant.digest,str(grant.commitment),
                              "1","1",pin.identity,str(pin.version),str(pin.revision),pin.digest,grant.wire])
        self.assertEqual(hashlib.sha256(row[-1].encode()).hexdigest(),grant.digest)
        after=self.state()
        self.assertGreater(after[0],before[0])
        self.assertEqual(self.sql(command).stdout.strip(),"f")
        self.assertEqual(self.state(),after)
        self.sql(f"SET ROLE ai_quant_paper_mandate_admin; SELECT paper_ledger.revoke_mandate('paper','{self.sleeve}',1,1);")
        revoked=self.state()
        self.assertEqual(self.sql(command).stdout.strip(),"f")
        self.assertEqual(self.state(),revoked)
        changed=Pin(pin.identity,pin.version,pin.revision,"b"*64)
        self.assert_rejected(self.consume(grant,changed),"conflicting reconciled admission receipt")
        self.assertEqual(self.counts(),"1|1|1")

    def test_pregrant_snapshot_stale_then_postgrant_current(self):
        self.activate()
        old=self.capture()
        grant=self.grant()
        self.assert_rejected(self.consume(grant,old),"no longer matches locked ledger")
        self.assertEqual(self.counts(),"0|0|0")
        current=self.capture(identity="post-grant",version=2,source="b"*64)
        self.assertGreater(current.revision,old.revision)
        self.assertEqual(self.sql(self.consume(grant,current)).stdout.strip(),"t")

    def test_superseded_cross_scope_and_expired_pin_rejected(self):
        grant,pin=self.prepare()
        newer=self.capture(identity="newer",version=2,source="b"*64,seconds="0.5")
        self.assert_rejected(self.consume(grant,pin),"expired or superseded")
        wrong=Pin(newer.identity,newer.version,newer.revision,"c"*64)
        self.assert_rejected(self.consume(grant,wrong),"verification pin mismatch")
        other="snapshot-"+uuid4().hex
        self.sql(f"""INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,capital_limit_aud)
            VALUES ('paper','{other}',1000,1000);""")
        self.assert_rejected(self.consume(grant,newer,sleeve=other),"missing or conflicting reconciled authorization")
        self.sql("SELECT pg_sleep(0.6);")
        self.assert_rejected(self.consume(grant,newer),"expired or superseded")
        self.assertEqual(self.counts(),"0|0|0")

    def test_revoked_or_expired_grant_cannot_consume(self):
        grant,pin=self.prepare()
        self.sql(f"SELECT paper_ledger.revoke_mandate('paper','{self.sleeve}',1,1);")
        self.assert_rejected(self.consume(grant,pin),"stale or inactive paper mandate")
        self.assertEqual(self.counts(),"0|0|0")

    def test_expired_grant_with_current_reconciliation_rejected(self):
        self.activate()
        grant=self.grant(expiry_seconds=0.5)
        pin=self.capture()
        self.sql("SELECT pg_sleep(0.6);")
        self.assert_rejected(self.consume(grant,pin),"paper authorization expired")
        self.assertEqual(self.counts(),"0|0|0")

    def test_exact_reconciled_cash_commitment_risk_and_equity_required(self):
        self.activate()
        grants=(
            self.grant("bad-cash","BADCA",available="999"),
            self.grant("bad-capital","BADCB",committed="1"),
            self.grant("bad-risk","BADCC",planned="1"),
            self.grant("bad-equity","BADCD",equity="1200"),
        )
        pin=self.capture()
        before=self.state()
        for grant in grants:
            with self.subTest(grant=grant.authorization_id):
                self.assert_rejected(self.consume(grant,pin),"candidate differs from independent reconciled")
        self.assertEqual(self.state(),before)
        self.assertEqual(self.counts(),"0|0|0")

    def test_legacy_consumption_cannot_be_stamped_retroactively(self):
        self.activate()
        grant=self.grant()
        self.assertEqual(self.sql(self.legacy(grant)).stdout.strip(),"t")
        pin=self.capture()
        self.assert_rejected(self.consume(grant,pin),"existing consumption lacks matching reconciled")
        self.assertEqual(self.counts(),"1|1|0")
        self.assertEqual(self.balanced(),"959|41|0|959|1|0")

    def test_exact_retry_race_and_distinct_grant_waiting_on_consumed_pin(self):
        self.activate()
        grant=self.grant()
        second=self.grant("grant-b","TESTB")
        pin=self.capture()
        command=self.consume(grant,pin)
        code,_,err=self.race_with_lock(command,self.consume(second,pin))
        self.assertNotEqual(code,0)
        self.assertIn("risk snapshot is already consumed",err)
        barrier=Barrier(2)
        def replay(_):
            barrier.wait(timeout=5)
            return self.sql(command)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(replay,range(2)))
        self.assertEqual([r.stdout.strip() for r in results],["f","f"])
        self.assertEqual(self.counts(),"1|1|1")
        self.assertEqual(self.balanced(),"959|41|0|959|1|0")

    def test_concurrent_exact_new_consumption_one_effect(self):
        grant,pin=self.prepare()
        barrier=Barrier(2)
        def consume(_):
            barrier.wait(timeout=5)
            return self.sql(self.consume(grant,pin))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(consume,range(2)))
        self.assertEqual(sorted(r.stdout.strip() for r in results),["f","t"])
        self.assertEqual(self.counts(),"1|1|1")

    def test_revoke_wins_lock_and_waiting_reconciled_admission_denies(self):
        grant,pin=self.prepare()
        revoke=(f"SET ROLE ai_quant_paper_mandate_admin; SELECT "
                f"paper_ledger.revoke_mandate('paper','{self.sleeve}',1,1);")
        code,_,err=self.race_with_lock(revoke,self.consume(grant,pin))
        self.assertNotEqual(code,0)
        self.assertIn("stale or inactive",err)
        self.assertEqual(self.counts(),"0|0|0")
        self.assertEqual(self.balanced(),"1000|0|0|1000|0|0")

    def test_consumption_wins_lock_then_revocation_only_historical_retry(self):
        grant,pin=self.prepare()
        revoke=(f"SET ROLE ai_quant_paper_mandate_admin; SELECT "
                f"paper_ledger.revoke_mandate('paper','{self.sleeve}',1,1);")
        code,out,err=self.race_with_lock(self.consume(grant,pin),revoke)
        self.assertEqual(code,0,err)
        self.assertEqual(out,"t")
        self.assertEqual(self.sql(self.consume(grant,pin)).stdout.strip(),"f")
        self.assertEqual(self.counts(),"1|1|1")

    def test_receipt_insert_failure_and_outer_rollback_are_atomic(self):
        grant,pin=self.prepare()
        before=self.state()
        generation=self.generation()
        statement=self.consume(grant,pin)
        result=self.sql("BEGIN;"+statement+"SELECT 1/0; COMMIT;",check=False)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.generation(),generation)
        self.assertEqual(self.counts(),"0|0|0")
        self.sql(f"""CREATE FUNCTION paper_ledger.fixture_fail_reconciled() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'fixture reconciled receipt failure'; END; $$;
            CREATE TRIGGER fixture_fail_reconciled BEFORE INSERT ON paper_ledger.reconciled_admission_receipts
            FOR EACH ROW WHEN (NEW.sleeve_id='{self.sleeve}')
            EXECUTE FUNCTION paper_ledger.fixture_fail_reconciled();""")
        self.assert_rejected(statement,"fixture reconciled receipt failure")
        self.assertEqual(self.state(),before)
        self.assertEqual(self.counts(),"0|0|0")

    def test_expired_during_receipt_recording_rolls_back_all_effects(self):
        self.activate()
        grant=self.grant()
        self.sql(f"""CREATE FUNCTION paper_ledger.fixture_slow_reconciled() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.8); RETURN NEW; END; $$;
            CREATE TRIGGER fixture_slow_reconciled BEFORE INSERT ON paper_ledger.reconciled_admission_receipts
            FOR EACH ROW WHEN (NEW.sleeve_id='{self.sleeve}')
            EXECUTE FUNCTION paper_ledger.fixture_slow_reconciled();""")
        pin=self.capture(seconds="0.6")
        before=self.state()
        self.assert_rejected(self.consume(grant,pin),"expired during receipt recording")
        self.assertEqual(self.state(),before)
        self.assertEqual(self.balanced(),"1000|0|0|1000|0|0")
        self.assertEqual(self.counts(),"0|0|0")

    def test_recovery_journal_invalidates_snapshot_and_blocks_new_reconciliation(self):
        grant,pin=self.prepare()
        self.sql(self.consume(grant,pin))
        second=self.grant("grant-b","TESTB")
        second_pin=self.capture(identity="pending",version=2,source="b"*64)
        recovery=RecoveryIntent(grant.intent,grant.instrument,str(uuid4()))
        record=RecoveryEvent(str(uuid4()),self.scope,grant.order_id,recovery.intent_digest,1,
                              datetime.fromisoformat(self.now()),RecoveryKind.ATTEMPT_RECORDED)
        wire=serialize_recovery_event(record).decode()
        self.assertEqual(self.sql(f"SET ROLE ai_quant_paper_recovery_recorder; SELECT paper_ledger.append_recovery_record("
            f"'paper','{self.sleeve}','{grant.order_id}','{grant.digest}',{grant.commitment},"
            f"'{recovery.intent_digest}',NULL,{quote(wire)});").stdout.strip(),"t")
        self.assert_rejected(self.consume(second,second_pin),"no longer matches locked ledger")
        current=self.state()
        self.assertFalse(current[3])
        self.assertTrue(json.loads(current[1])["recovery_journal"]["unresolved"])
        self.assert_rejected(self.record(current,self.observation_times(),
                             identity="blocked",version=3,source="c"*64),"unresolved accounting")
        self.assertEqual(self.sql(self.consume(grant,pin)).stdout.strip(),"f")
        self.assertEqual(self.counts(),"1|1|1")

    def test_unvalued_confirmed_position_cannot_supply_new_equity(self):
        grant,pin=self.prepare()
        self.sql(self.consume(grant,pin))
        self.order=grant.order_id
        self.intent=grant.intent
        self.instrument=grant.instrument
        self.wire=grant.wire
        self.intent_digest=grant.digest
        fill=self.event(1,FillEvent,"fill",D(2),D("19.25"),D("0.1"))
        final=self.event(2,FinalizeEvent,D(2),D("0.1"),D("38.6"))
        self.append((fill,final))
        self.settle((fill,final))
        self.sql(self.acquire())
        second=self.grant("grant-b","TESTB")
        newpin=self.capture(identity="acquired",version=2,source="b"*64)
        self.assert_rejected(self.consume(second,newpin),"lacks independent valuation")
        self.assertEqual(self.counts(),"1|1|1")

    def test_separate_role_denies_older_admission_and_mutation(self):
        grant,pin=self.prepare()
        for name in ("consume_bound_authorization","consume_bound_authorization_pre_recovery",
                     "consume_bound_authorization_pre_risk"):
            self.assert_rejected(self.legacy(grant,name=name,role=ROLE),"permission denied")
        self.assert_rejected(f"SET ROLE {ROLE}; SELECT paper_ledger.consume_authorization('paper','{self.sleeve}',"
                             f"'{grant.authorization_id}','{grant.order_id}','{grant.digest}',1,1,{grant.commitment});",
                             "permission denied")
        self.assert_rejected(f"SET ROLE {ROLE};"+self.reservation(),"permission denied")
        self.assert_rejected(f"SET ROLE {ROLE}; SELECT paper_ledger.read_risk_state('paper','{self.sleeve}');",
                             "permission denied")
        for role in ("ai_quant_paper_admitter","ai_quant_paper_reconciler","ai_quant_paper_risk_reader",
                     "ai_quant_paper_authorizer"):
            self.assert_rejected(self.consume(grant,pin,role=role),"permission denied")
        self.assertEqual(self.sql(self.consume(grant,pin)).stdout.strip(),"t")
        self.assert_rejected(f"SET ROLE {ROLE}; UPDATE paper_ledger.sleeves SET reserved_cash_aud=0;",
                             "permission denied")
        self.assert_rejected(f"SET ROLE {ROLE}; UPDATE paper_ledger.reconciled_admission_receipts SET epoch=2;",
                             "permission denied")
        for command in ("UPDATE paper_ledger.reconciled_admission_receipts SET epoch=2;",
                        "DELETE FROM paper_ledger.reconciled_admission_receipts;",
                        "TRUNCATE paper_ledger.reconciled_admission_receipts;"):
            self.assert_rejected(command,"immutable reservation audit")

    def test_new_current_snapshot_can_admit_second_distinct_pending_order(self):
        first,pin=self.prepare()
        self.sql(self.consume(first,pin))
        second=self.grant("grant-b","TESTB")
        newer=self.capture(identity="second-pending",version=2,source="b"*64)
        self.assertGreater(newer.revision,pin.revision)
        self.assertEqual(self.sql(self.consume(second,newer)).stdout.strip(),"t")
        self.assertEqual(self.balanced(),"918|82|0|918|2|0")
        self.assertEqual(self.counts(),"2|2|2")
        self.assertEqual(self.sql(self.consume(first,pin)).stdout.strip(),"f")
        self.assertEqual(self.sql(self.consume(second,newer)).stdout.strip(),"f")

    def test_historical_exact_replay_survives_snapshot_expiration(self):
        self.activate()
        grant=self.grant()
        pin=self.capture(seconds="0.5")
        command=self.consume(grant,pin)
        self.assertEqual(self.sql(command).stdout.strip(),"t")
        state=self.state()
        self.sql("SELECT pg_sleep(0.6);")
        self.assertEqual(self.sql(command).stdout.strip(),"f")
        self.assertEqual(self.state(),state)
        self.assertEqual(self.counts(),"1|1|1")

    def test_stale_repeatable_read_after_snapshot_supersession_fails_closed(self):
        grant,pin=self.prepare()
        proc=subprocess.Popen(self.psql,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,text=True,env=self.env)
        try:
            proc.stdin.write(f"BEGIN ISOLATION LEVEL REPEATABLE READ; SET ROLE {ROLE}; "
                             f"SELECT count(*) FROM paper_ledger.reconciled_admission_receipts "
                             f"WHERE sleeve_id='{self.sleeve}';\n")
            proc.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(proc.stdout.readline().strip(),"0")
            newer=self.capture(identity="newer",version=2,source="b"*64)
            proc.stdin.write(self.consume(grant,pin)+"COMMIT;\n")
            proc.stdin.flush()
            _,err=proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode,0)
            self.assertIn("could not serialize access",err)
            self.assertEqual(self.counts(),"0|0|0")
            self.assertEqual(self.sql(self.consume(grant,newer)).stdout.strip(),"t")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

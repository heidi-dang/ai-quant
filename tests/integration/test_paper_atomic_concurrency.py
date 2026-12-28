"""G11: seeded observed PostgreSQL admission/revocation interleavings.

Every randomized case uses a different fresh synthetic sleeve and actual typed
canonical candidate preimages. The first transaction holds its row lock until
the second transaction is observed waiting in PostgreSQL. The third action
runs after those two transactions resolve. An independent Decimal oracle
predicts state from the chosen order; replays are checked but never counted as
cases. This is a bounded local PAPER fixture, not a live/system qualification.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import random
import stat
from threading import Lock
import time
import unittest
from uuid import NAMESPACE_OID, uuid5

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_workflow import FixtureRequest, candidate_intent_wire


D = Decimal
ROOT = os.environ.get("AI_QUANT_G11_ROOT")
ADMIT = "SELECT paper_ledger.consume_bound_authorization(%s,%s,%s,%s,%s,%s,%s,%s,%s)"
ADMIT_RECONCILED = "SELECT paper_ledger.consume_reconciled_authorization(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
REVOKE = "SELECT paper_ledger.revoke_mandate(%s,%s,%s,%s)"
OWNER = "paper_fixture"
ADMIN = "paper_g11_admin"
AUTHORIZER = "paper_g11_authorizer"
ADMITTER = "paper_g11_admitter"
RECONCILER = "paper_g11_reconciler"
BASE_DIGEST = "d" * 64


@dataclass(frozen=True)
class Case:
    index: int
    cash: int
    capital: int
    room: int
    a: int
    b: int
    schedule: tuple[str, str, str]
    strict_snapshot: bool = False

    @property
    def baseline(self):
        return 0 if self.strict_snapshot else min(self.cash, self.capital) - self.room


def generate_cases(seed, count, strict_snapshot=False):
    rng = random.Random(seed)
    seen = set()
    cases = []
    while len(cases) < count:
        cash = rng.randint(500, 10000)
        capital = rng.randint(500, 10000)
        room = rng.randint(20, min(cash, capital) // 10)
        a, b = rng.randint(2, room), rng.randint(2, room)
        schedule = ["A", "B", "R"]
        rng.shuffle(schedule)
        fingerprint = (cash, capital, room, a, b, tuple(schedule))
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        cases.append(Case(len(cases),cash,capital,room,a,b,tuple(schedule),strict_snapshot))
    return cases


def oracle(case):
    """Independent sequential state model, assuming the measured lock order."""
    active = True
    reserved = D(case.baseline)
    results = {}
    accepted = set()
    for op in case.schedule:
        if op == "R":
            results[op] = "created"
            active = False
            continue
        amount = D(case.a if op == "A" else case.b)
        if not active:
            results[op] = "55000"
        elif case.strict_snapshot and accepted:
            results[op] = "55000"
        elif reserved + amount > min(D(case.cash), D(case.capital)):
            results[op] = "23514"
        else:
            reserved += amount
            accepted.add(op)
            results[op] = "created"
    return results, accepted, reserved


@unittest.skipUnless(ROOT, "Run scripts/test_paper_atomic_concurrency.sh for private PostgreSQL")
class PaperAtomicConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.pg = psycopg
        cls.root = Path(ROOT)
        if (not cls.root.is_absolute() or not cls.root.name.startswith("ai-quant-pg.")
                or cls.root.stat().st_uid != os.getuid()
                or stat.S_IMODE(cls.root.stat().st_mode) != 0o700
                or not (cls.root / "data" / "PG_VERSION").is_file()
                or not (cls.root / "socket" / ".s.PGSQL.5432").is_socket()):
            raise RuntimeError("Expected a private PostgreSQL G11 test cluster")
        cls.case_count = int(os.environ.get("AI_QUANT_G11_CASES","10000"))
        cls.seed = int(os.environ.get("AI_QUANT_G11_SEED","20261228"))
        cls.lanes = int(os.environ.get("AI_QUANT_G11_LANES","8"))
        if not 1 <= cls.case_count <= 100000 or not 1 <= cls.lanes <= 12:
            raise ValueError("Bounded fixture count/lanes required")
        cls.output_lock = Lock()
        migrations = (cls.root/"migration-hashes.txt").read_text()
        cls.strict_snapshot = "0008_" in migrations
        cls.reconciled_admission = "0012_" in migrations
        print(f"G11 reconciled admission mode: {cls.reconciled_admission}",flush=True)
        print(f"G11 strict locked snapshot mode: {cls.strict_snapshot}",flush=True)

    @classmethod
    def connect(cls, role, label):
        con = cls.pg.connect(host=str(cls.root/"socket"), port=5432, dbname="postgres",
                             user=role, application_name=label, autocommit=True,
                             connect_timeout=5)
        con.execute("SET statement_timeout='15s'")
        settings = con.execute("SELECT current_user, current_setting('transaction_isolation'), "
                               "inet_server_addr(), current_setting('listen_addresses')").fetchone()
        if settings != (role, "read committed", None, ""):
            con.close()
            raise AssertionError(f"Unexpected connection isolation: {settings}")
        return con

    @classmethod
    def wait_for_lock(cls, observer, waiting_pid, first_pid):
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            waiting = observer.execute(
                "SELECT wait_event_type,pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid=%s",
                (waiting_pid,)).fetchone()
            if waiting and waiting[0]=="Lock" and first_pid in waiting[1]:
                return
            time.sleep(0.0005)
        raise AssertionError(f"PostgreSQL did not observe {waiting_pid} blocked by {first_pid}")

    @classmethod
    def execute_op(cls, connection, statement, params):
        try:
            with connection.transaction():
                value, = connection.execute(statement,params).fetchone()
            return "created" if value is True else "replay" if value is False else f"unexpected:{value}"
        except cls.pg.Error as exc:
            return exc.sqlstate or "no_sqlstate"

    @classmethod
    def seed_case(cls, owner, admin, authorizer, case, name, reconciler=None):
        scope = Scope(name,Environment.PAPER)
        with owner.transaction():
            owner.execute("INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,capital_limit_aud) "
                          "VALUES ('paper',%s,%s,%s)",(name,case.cash,case.capital))
            if case.baseline:
                owner.execute("SELECT paper_ledger.reserve('paper',%s,'initial-encumbrance',%s,%s)",
                              (name,BASE_DIGEST,case.baseline))
            now,=owner.execute("SELECT clock_timestamp()").fetchone()
        expiry=now+timedelta(seconds=45)
        mandate=Mandate.from_strings("0.5",str(case.capital),"10","1")
        snapshot=FinancialSnapshot(scope,D(case.cash),D(case.cash-case.baseline),
                                   D(case.baseline),D(0),now,True,False)
        epoch,=admin.execute("SELECT paper_ledger.activate_mandate('paper',%s,1,%s,0.5,%s,10,1)",
                             (name,now+timedelta(seconds=90),case.capital)).fetchone()
        if epoch != 1:
            raise AssertionError("Unexpected mandate epoch")
        grants={}
        with authorizer.transaction():
            for op,amount in (("A",case.a),("B",case.b)):
                base=f"TEST{op}"
                venue="synthetic-g11"
                instrument=SpotInstrument(venue,base,"AUD",2,0,D("0.01"),D("1"),D("1"),D("10"),D("1"))
                entry=D(amount)-D("0.1")
                proposal=SpotProposal(f"proposal-{op}",f"group-{op}",scope,f"{base}/AUD",
                                      D(1),entry,entry-D("0.01"),D("0.1"),D("0.8"),now,expiry)
                order=str(uuid5(NAMESPACE_OID,f"{cls.seed}:{name}:{op}"))
                request=FixtureRequest(mandate,snapshot,proposal,instrument,venue,now,order,now)
                wire=candidate_intent_wire(request)
                digest=hashlib.sha256(wire).hexdigest()
                auth=f"grant-{op}"
                granted,=authorizer.execute(
                    "SELECT paper_ledger.authorize_intent('paper',%s,%s,%s,%s,1,1,%s,%s)",
                    (name,auth,order,digest,expiry,D(amount))).fetchone()
                if granted is not True:
                    raise AssertionError("Expected new fixture grant")
                grants[op]=(auth,order,digest,D(amount),wire.decode("utf-8"))
        if cls.reconciled_admission:
            if reconciler is None:
                raise AssertionError("Missing independently scoped reconciliation connection")
            revision,state_json,state_digest,complete = reconciler.execute(
                "SELECT state_revision,state_json,state_digest,complete "
                "FROM paper_ledger.read_risk_state('paper',%s)", (name,)).fetchone()
            if complete is not True:
                raise AssertionError("Fresh synthetic scope failed reconciliation")
            observed, = reconciler.execute("SELECT clock_timestamp()").fetchone()
            evidence_digest = hashlib.sha256(f"g11-reconciliation:{name}:{state_digest}".encode()).hexdigest()
            created, = reconciler.execute(
                "SELECT paper_ledger.record_risk_snapshot('paper',%s,'g11-snapshot',1,%s,%s,%s,%s,%s,%s,false,0)",
                (name,revision,observed,observed+timedelta(seconds=45),state_json,state_digest,evidence_digest)).fetchone()
            if created is not True:
                raise AssertionError("Expected fresh reconciliation receipt")
            snapshot_digest, = reconciler.execute(
                "SELECT snapshot_digest FROM paper_ledger.risk_snapshots WHERE sleeve_id=%s AND snapshot_id='g11-snapshot'",
                (name,)).fetchone()
            grants = {op: (*values,"g11-snapshot",1,revision,snapshot_digest) for op,values in grants.items()}
        return grants

    @classmethod
    def params_for(cls,name,grants,op):
        if op=="R":
            return REVOKE,("paper",name,1,1)
        auth,order,digest,amount,wire,*snapshot=grants[op]
        return (ADMIT_RECONCILED if cls.reconciled_admission else ADMIT),("paper",name,auth,order,digest,1,1,amount,wire,*snapshot)

    @classmethod
    def verify_state(cls,owner,name,case,grants,accepted,reserved):
        expected_balance=(D(case.cash)-reserved,reserved,D(0),D(case.capital)-reserved,
                          int(case.baseline>0)+len(accepted),0)
        actual=owner.execute(
            "SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,remaining_capital_aud,"
            "reservation_count,settlement_count FROM paper_ledger.balances WHERE sleeve_id=%s",
            (name,)).fetchone()
        if actual!=expected_balance or reserved>min(D(case.cash),D(case.capital)):
            raise AssertionError(f"Cash/capital oracle mismatch {name}: {actual} != {expected_balance}")
        expected_reservations=[("initial-encumbrance",BASE_DIGEST,D(case.baseline))] if case.baseline else []
        expected_receipts=[]
        for op in accepted:
            auth,order,digest,amount,*_=grants[op]
            expected_reservations.append((order,digest,amount))
            expected_receipts.append((auth,order,digest,1,1,amount))
        reservations=owner.execute(
            "SELECT reservation_id,proposal_digest,commitment_aud FROM paper_ledger.reservations "
            "WHERE sleeve_id=%s ORDER BY reservation_id",(name,)).fetchall()
        receipts=owner.execute(
            "SELECT authorization_id,reservation_id,intent_digest,mandate_version,epoch,commitment_aud "
            "FROM paper_ledger.authorization_receipts WHERE sleeve_id=%s ORDER BY authorization_id",(name,)).fetchall()
        if reservations!=sorted(expected_reservations) or receipts!=sorted(expected_receipts):
            raise AssertionError(f"Immutable reservation/receipt oracle mismatch {name}")
        if cls.reconciled_admission:
            snapshot_bindings = owner.execute(
                "SELECT authorization_id,reservation_id,snapshot_id,snapshot_version,snapshot_state_revision,snapshot_digest "
                "FROM paper_ledger.reconciled_admission_receipts WHERE sleeve_id=%s ORDER BY authorization_id",
                (name,)).fetchall()
            expected_bindings = [(grants[op][0],grants[op][1],*grants[op][5:]) for op in accepted]
            if snapshot_bindings != sorted(expected_bindings):
                raise AssertionError("Independent reconciliation receipt mismatch")
        authority=owner.execute(
            "SELECT a.version,a.epoch,a.active,s.authority_revision FROM paper_ledger.authority_state a "
            "JOIN paper_ledger.sleeves s USING (environment,sleeve_id) WHERE a.sleeve_id=%s",(name,)).fetchone()
        if authority!=(1,2,False,4+len(accepted)):
            raise AssertionError(f"Authority history oracle mismatch {name}: {authority}")
        return [str(v) for v in actual]

    @classmethod
    def run_lane(cls,lane,cases):
        results=[]
        with cls.connect(OWNER,f"g11-owner-{lane}") as owner, \
                cls.connect(ADMIN,f"g11-admin-{lane}") as admin, \
                cls.connect(AUTHORIZER,f"g11-authorizer-{lane}") as authorizer, \
                (cls.connect(RECONCILER,f"g11-reconciler-{lane}") if cls.reconciled_admission else nullcontext()) as reconciler, \
                cls.connect(ADMITTER,f"g11-admit-a-{lane}") as admit_a, \
                cls.connect(ADMITTER,f"g11-admit-b-{lane}") as admit_b, \
                ThreadPoolExecutor(max_workers=1) as executor, \
                (cls.root/f"cases-lane-{lane:02d}.jsonl").open("w",encoding="utf-8") as evidence:
            conns={"A":admit_a,"B":admit_b,"R":admin}
            for case in cases:
                name=f"g11-{cls.seed:x}-{case.index:06d}"
                grants=cls.seed_case(owner,admin,authorizer,case,name,reconciler)
                expected,accepted,reserved=oracle(case)
                first,second,third=case.schedule
                one,two=conns[first],conns[second]
                # The first operation always succeeds individually. It holds the
                # row lock while the second *real* transaction blocks.
                with one.transaction():
                    statement,params=cls.params_for(name,grants,first)
                    value,=one.execute(statement,params).fetchone()
                    if value is not True:
                        raise AssertionError(f"First operation not admitted: {name}")
                    statement,params=cls.params_for(name,grants,second)
                    waiter=executor.submit(cls.execute_op,two,statement,params)
                    cls.wait_for_lock(owner,two.info.backend_pid,one.info.backend_pid)
                observed={first:"created",second:waiter.result(timeout=20)}
                statement,params=cls.params_for(name,grants,third)
                observed[third]=cls.execute_op(conns[third],statement,params)
                if observed!=expected:
                    raise AssertionError(f"Schedule oracle mismatch {name}: {observed} != {expected}")
                balance=cls.verify_state(owner,name,case,grants,accepted,reserved)
                # Exact accepted retries must be historical false even after
                # revocation. Rejected grants must still reject. No retry is
                # counted as a fresh randomized case or admission.
                for op in ("A","B"):
                    statement,params=cls.params_for(name,grants,op)
                    replay=cls.execute_op(conns[op],statement,params)
                    wanted="replay" if op in accepted else "55000"
                    if replay!=wanted:
                        raise AssertionError(f"Replay mismatch {name}: {op}={replay}, want {wanted}")
                if cls.verify_state(owner,name,case,grants,accepted,reserved)!=balance:
                    raise AssertionError(f"Replay changed financial state {name}")
                record={**asdict(case),"expected":expected,"observed":observed,
                        "actual_lock_wait":f"{first}>{second}","accepted":sorted(accepted),
                        "balance":balance,"replays_checked":2}
                evidence.write(json.dumps(record,sort_keys=True,separators=(",",":"))+"\n")
                results.append(record)
                if len(results)%250==0:
                    evidence.flush()
                    with cls.output_lock:
                        print(f"G11 lane {lane}: {len(results)}/{len(cases)} verified",flush=True)
        return results

    def test_01_exact_f11_cash_race_both_lock_orders(self):
        # The original exact F11 amounts deliberately exceed the independent
        # 10% per-trade paper candidate cap. Exercise legacy storage-level
        # admission for this numerical fixture; G11 randomized cases below
        # use actual 0007 restricted bound admission with valid candidates.
        results=[]
        with self.connect(OWNER,"f11-observer") as owner, \
                self.connect(OWNER,"f11-first") as first, \
                self.connect(OWNER,"f11-second") as second, \
                ThreadPoolExecutor(max_workers=1) as executor:
            for winner,loser in (("A","B"),("B","A")):
                sleeve=f"f11-{winner.lower()}"
                owner.execute("INSERT INTO paper_ledger.sleeves(environment,sleeve_id,opening_cash_aud,capital_limit_aud) "
                              "VALUES ('paper',%s,500,500)",(sleeve,))
                sql="SELECT paper_ledger.reserve('paper',%s,%s,%s,300)"
                with first.transaction():
                    self.assertEqual(first.execute(sql,(sleeve,winner,"a"*64)).fetchone(),(True,))
                    task=executor.submit(self.execute_op,second,sql,(sleeve,loser,"b"*64))
                    self.wait_for_lock(owner,second.info.backend_pid,first.info.backend_pid)
                self.assertEqual(task.result(timeout=20),"23514")
                self.assertEqual(owner.execute(
                    "SELECT available_cash_aud,reserved_cash_aud,remaining_capital_aud,reservation_count "
                    "FROM paper_ledger.balances WHERE sleeve_id=%s",(sleeve,)).fetchone(),(D(200),D(300),D(200),1))
                self.assertEqual(owner.execute(sql,(sleeve,winner,"a"*64)).fetchone(),(False,))
                self.assertEqual(owner.execute("SELECT reservation_id FROM paper_ledger.reservations "
                                              "WHERE sleeve_id=%s",(sleeve,)).fetchall(),[(winner,)])
                results.append({"winner":winner,"loser":loser,"available":200,"reserved":300,
                                "wait_observed":True,"duplicate_replay":True})
        (self.root/"f11.json").write_text(json.dumps(results,indent=2)+"\n")

    def test_02_transaction_isolation_stale_snapshot(self):
        cases=[]
        with self.connect(OWNER,"isolation-owner") as owner, \
                self.connect(ADMIN,"isolation-admin") as admin, \
                self.connect(AUTHORIZER,"isolation-authorizer") as authorizer, \
                (self.connect(RECONCILER,"isolation-reconciler") if self.reconciled_admission else nullcontext()) as reconciler, \
                self.connect(ADMITTER,"isolation-admitter") as admitter:
            for level,suffix in (("REPEATABLE READ","rr"),("SERIALIZABLE","serializable")):
                name=f"isolation-{suffix}"
                case=Case(0,1000,1000,50,30,30,("R","A","B"),self.strict_snapshot)
                grants=self.seed_case(owner,admin,authorizer,case,name,reconciler)
                admitter.execute(f"BEGIN ISOLATION LEVEL {level}")
                try:
                    observed_level,=admitter.execute("SHOW transaction_isolation").fetchone()
                    self.assertEqual(observed_level,level.lower())
                    admitter.execute("SELECT count(*) FROM paper_ledger.reconciled_admission_receipts"
                        if self.reconciled_admission else "SELECT count(*) FROM paper_ledger.authorization_receipts").fetchone()
                    self.assertEqual(admin.execute(REVOKE,("paper",name,1,1)).fetchone(),(True,))
                    statement,params=self.params_for(name,grants,"A")
                    with self.assertRaises(self.pg.Error) as caught:
                        admitter.execute(statement,params)
                    self.assertEqual(caught.exception.sqlstate,"40001")
                finally:
                    admitter.execute("ROLLBACK")
                self.verify_state(owner,name,case,grants,set(),D(case.baseline))
                cases.append({"isolation":level,"serialization_sqlstate":"40001",
                              "reservation_after_revocation":False})
        (self.root/"isolation.json").write_text(json.dumps(cases,indent=2)+"\n")

    def test_03_seeded_randomized_interleavings(self):
        cases=generate_cases(self.seed,self.case_count,self.strict_snapshot)
        start=time.perf_counter()
        with ThreadPoolExecutor(max_workers=self.lanes) as pool:
            futures=[pool.submit(self.run_lane,lane,cases[lane::self.lanes]) for lane in range(self.lanes)]
            results=[record for future in futures for record in future.result()]
        elapsed=time.perf_counter()-start
        self.assertEqual(len(results),self.case_count)
        self.assertEqual(len({record["index"] for record in results}),self.case_count)
        distributions={}
        locks={}
        outcome={}
        accepted_count=0
        for record in results:
            order="".join(record["schedule"])
            distributions[order]=distributions.get(order,0)+1
            lock=record["actual_lock_wait"]
            locks[lock]=locks.get(lock,0)+1
            key=str(len(record["accepted"]))
            outcome[key]=outcome.get(key,0)+1
            accepted_count+=len(record["accepted"])
        if self.case_count>=10000:
            self.assertEqual(len(distributions),6)
            self.assertEqual(len(locks),6)
            self.assertTrue(any(k.startswith("R>") for k in locks))
            self.assertTrue(any(k.endswith(">R") for k in locks))
        summary={"seed":self.seed,"distinct_cases":len(results),"lanes":self.lanes,
                 "elapsed_seconds":round(elapsed,3),"cases_per_second":round(len(results)/elapsed,3),
                 "schedule_distribution":distributions,"observed_lock_distribution":locks,
                 "accepted_per_case":outcome,"accepted_reservations":accepted_count,
                 "replays_checked":len(results)*2,"overspend":0,"duplicate_effects":0,
                 "sql_oracle_mismatches":0,"postgres_isolation":"read committed",
                 "qualification_at_least_10000":len(results)>=10000,
                 "strict_snapshot_mode":self.strict_snapshot,
                 "case_evidence_sha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in sorted(self.root.glob("cases-lane-*.jsonl"))}}
        if self.reconciled_admission:
            summary["reconciled_admission_mode"]=True
        (self.root/"summary.json").write_text(json.dumps(summary,indent=2,sort_keys=True)+"\n")
        print(json.dumps(summary,sort_keys=True),flush=True)

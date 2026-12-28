"""Real private PostgreSQL tests for durable synthetic position acquisitions."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import selectors
import subprocess
from threading import Barrier
import unittest
from uuid import uuid4

from ai_quant.contracts import SpotInstrument, canonical_hash, canonical_json
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_candidate import _domain_wire, evaluate_candidate
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import CancelEvent, CancelPhase, FillEvent, FinalizeEvent
from tests.integration import test_paper_postgres as reservation_tests


D = Decimal
ROLE = "ai_quant_paper_position_recorder"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def quote(value):
    return "'" + value.replace("'", "''") + "'"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL harness")
class PaperPositionTests(unittest.TestCase):
    setUpClass = classmethod(reservation_tests.PaperPostgresTests.setUpClass.__func__)
    sql = classmethod(reservation_tests.PaperPostgresTests.sql.__func__)
    reservation = reservation_tests.PaperPostgresTests.reservation
    assert_rejected = reservation_tests.PaperPostgresTests.assert_rejected

    def setUp(self):
        self.sleeve = "position-" + uuid4().hex
        self.scope = Scope(self.sleeve, Environment.PAPER)
        self.order = str(uuid4())
        self.sql(f"""INSERT INTO paper_ledger.sleeves
            (environment,sleeve_id,opening_cash_aud,capital_limit_aud)
            VALUES ('paper','{self.sleeve}',1000,1000);""")
        proposal = SpotProposal("proposal", "group", self.scope, "TEST/AUD", D("2"),
                                D("20"), D("18"), D("1"), D("0.8"), NOW,
                                NOW+timedelta(seconds=30))
        mandate = Mandate.from_strings("0.55", "1000", "10", "1")
        snapshot = FinancialSnapshot(self.scope, D("1000"), D("1000"), D("0"), D("0"),
                                     NOW, True, False)
        self.instrument = SpotInstrument("synthetic-test", "TEST", "AUD", 2, 2,
                                         D("0.01"), D("0.01"), D("0.01"), D("10"), D("1"))
        result = evaluate_candidate(mandate,snapshot,proposal,self.instrument,
                                    expected_venue="synthetic-test",instrument_observed_at=NOW,
                                    order_id=self.order,now=NOW)
        self.assertTrue(result.allowed)
        self.intent = result.intent
        self.intent_digest = result.intent_digest
        self.body = {
            "contract":"paper-candidate","schema_version":1,"risk_policy":"paper-fixture-v1",
            "order":{"order_id":self.order,"created_at":NOW,"proposal":_domain_wire(proposal)},
            "mandate":_domain_wire(mandate),"snapshot":_domain_wire(snapshot),
            "instrument":self.instrument.to_dict(),"expected_venue":"synthetic-test",
            "instrument_observed_at":NOW,
            "risk":{"notional_aud":format(result.risk.notional_aud,"f"),
                    "planned_loss_aud":format(result.risk.planned_loss_aud,"f"),
                    "cash_commitment_aud":format(result.risk.cash_commitment_aud,"f")},
        }
        self.wire = canonical_json(self.body).decode()
        self.assertEqual(canonical_hash(self.body), self.intent_digest)
        self.sql(self.reservation(self.order, "41", digest=self.intent_digest))

    def event(self, sequence, kind, *args):
        date = NOW+timedelta(seconds=sequence)
        return encode_event(kind(str(uuid4()),self.scope,self.order,sequence,date,*args),
                            observed_at=date+timedelta(seconds=1))

    def append(self, events):
        for envelope,payload in events:
            statement = f"SELECT paper_ledger.append_event('paper','{self.sleeve}','{self.order}'," \
                f"{quote(canonical_json(envelope.to_dict()).decode())}," \
                f"'{canonical_hash(envelope.to_dict())}',{quote(canonical_json(payload).decode())});"
            self.assertEqual(self.sql(statement).stdout.strip(),"t")

    def settle(self, events):
        replay = replay_order(self.intent,events,instrument=self.instrument)
        receipt = replay.settlement
        self.assertIsNotNone(receipt)
        self.settlement = receipt.settlement_event_id
        self.replay_digest = receipt.replay_hash
        self.settlement_digest = canonical_hash({
            "kind":"paper-fixture-settlement","schema_version":1,
            "intent_digest":self.intent_digest,"replay_hash":receipt.replay_hash,
            "settlement_event_id":self.settlement,
        })
        self.raw_settlement(self.settlement,self.settlement_digest,receipt.terminal_status,
                            str(receipt.spend_aud),str(receipt.fee_aud))
        return receipt

    def raw_settlement(self, identity, digest, status, spend, fee):
        statement = (f"SELECT paper_ledger.settle('paper','{self.sleeve}','{self.order}',"
                     f"'{identity}','{digest}','{status}',{spend},{fee});")
        self.assertEqual(self.sql(statement).stdout.strip(),"t")
        self.settlement = identity

    def acquire(self, *, wire=None, identity=None, role=ROLE, environment="paper"):
        return (f"SET ROLE {role}; SELECT paper_ledger.acquire_position('{environment}',"
                f"'{self.sleeve}','{self.order}','{identity or self.settlement}',"
                f"{quote(self.wire if wire is None else wire)});")

    def positions(self):
        return self.sql(f"""SET ROLE {ROLE}; SELECT venue,symbol,acquired_quantity,
                    principal_aud,fee_aud,total_cost_aud,acquisition_count
                    FROM paper_ledger.position_balances WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def state(self):
        return self.sql(f"""SELECT available_cash_aud,reserved_cash_aud,consumed_cash_aud,
                    remaining_capital_aud,reservation_count,settlement_count
                    FROM paper_ledger.balances WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def journal(self):
        return self.sql(f"""SELECT count(*),sum(debit_aud),sum(credit_aud)
                    FROM paper_ledger.settlement_journal WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def revision(self):
        return self.sql(f"""SELECT position_revision FROM paper_ledger.sleeves
                    WHERE sleeve_id='{self.sleeve}';""").stdout.strip()

    def full_fill(self):
        return (
            self.event(1,FillEvent,"fill-a",D("1"),D("19.25"),D("0.1")),
            self.event(2,FillEvent,"fill-b",D("1"),D("20"),D("0.2")),
            self.event(3,FinalizeEvent,D("2"),D("0.3"),D("39.55")),
        )

    def prepare(self):
        events = self.full_fill()
        self.append(events)
        self.settle(events)

    def test_exact_acquisition_and_no_second_journal_effect(self):
        self.prepare()
        financial = self.state()
        journal = self.journal()
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        self.assertEqual(self.positions(),"synthetic-test|TEST/AUD|2|39.25|0.3|39.55|1")
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"f")
        self.assertEqual(self.state(),financial)
        self.assertEqual(self.journal(),journal)
        self.assertEqual(self.revision(),"1")
        expected = f"{self.intent_digest}|{self.replay_digest}|{self.settlement_digest}|{self.settlement}"
        row = self.sql(f"""SET ROLE {ROLE}; SELECT intent_digest,replay_digest,
            settlement_evidence_digest,terminal_event_id FROM paper_ledger.position_acquisitions
            WHERE sleeve_id='{self.sleeve}';""").stdout.strip()
        self.assertEqual(row,expected)

    def test_partial_cancel_preserves_only_confirmed_positive_units(self):
        events = (
            self.event(1,FillEvent,"fill-a",D("0.5"),D("19.25"),D("0.1")),
            self.event(2,CancelEvent,CancelPhase.REQUESTED),
            self.event(3,CancelEvent,CancelPhase.ACKNOWLEDGED),
            self.event(4,FinalizeEvent,D("0.5"),D("0.1"),D("9.725")),
        )
        self.append(events)
        self.settle(events)
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        self.assertEqual(self.positions(),"synthetic-test|TEST/AUD|0.5|9.625|0.1|9.725|1")

    def test_missing_settlement_or_terminal_event_fails_closed(self):
        events = self.full_fill()
        self.append(events[:1])
        self.settlement=events[-1][0].event_id
        self.assert_rejected(self.acquire(),"missing confirmed paper settlement")
        self.raw_settlement(self.settlement,"a"*64,"filled","39.25","0.3")
        self.assert_rejected(self.acquire(),"position lacks matching positive terminal")
        self.assertEqual(self.positions(),"")
        self.assertEqual(self.revision(),"0")

    def test_wrong_intent_or_settlement_digest_rejected(self):
        events=self.full_fill()
        self.append(events)
        self.raw_settlement(events[-1][0].event_id,"a"*64,"filled","39.25","0.3")
        self.assert_rejected(self.acquire(wire=self.wire+" "),"position intent digest mismatch")
        self.assert_rejected(self.acquire(),"position settlement replay digest mismatch")
        self.assertEqual(self.positions(),"")

    def test_settlement_amount_must_match_stored_fill_totals(self):
        events=self.full_fill()
        self.append(events)
        self.raw_settlement(events[-1][0].event_id,"a"*64,"filled","39.2","0.3")
        self.assert_rejected(self.acquire(),"position lacks matching positive terminal")
        self.assertEqual(self.positions(),"")

    def test_unconfirmed_cancel_and_zero_quantity_never_create_position(self):
        events=(
            self.event(1,CancelEvent,CancelPhase.REQUESTED),
            self.event(2,CancelEvent,CancelPhase.ACKNOWLEDGED),
            self.event(3,FinalizeEvent,D("0"),D("0"),D("0")),
        )
        self.append(events)
        self.settle(events)
        self.assert_rejected(self.acquire(),"position lacks matching positive terminal")
        self.assertEqual(self.positions(),"")

    def test_duplicate_fill_identity_and_invalid_terminal_rejected(self):
        events=(
            self.event(1,FillEvent,"same",D("1"),D("19.25"),D("0.1")),
            self.event(2,FillEvent,"same",D("1"),D("20"),D("0.2")),
            self.event(3,FinalizeEvent,D("2"),D("0.3"),D("39.55")),
        )
        self.append(events)
        self.raw_settlement(events[-1][0].event_id,"a"*64,"filled","39.25","0.3")
        self.assert_rejected(self.acquire(),"duplicate or invalid position fill identity")
        self.assertEqual(self.positions(),"")

    def test_overfill_and_price_bound_rejected(self):
        events=(
            self.event(1,FillEvent,"fill",D("2"),D("20.01"),D("0.1")),
            self.event(2,FinalizeEvent,D("2"),D("0.1"),D("40.12")),
        )
        self.append(events)
        self.raw_settlement(events[-1][0].event_id,"a"*64,"filled","40.02","0.1")
        self.assert_rejected(self.acquire(),"position fill exceeds intent bounds")
        self.assertEqual(self.positions(),"")

    def test_duplicate_acquisition_race_and_conflicting_terminal(self):
        self.prepare()
        barrier=Barrier(2)
        def acquire(_):
            barrier.wait(timeout=5)
            return self.sql(self.acquire())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(acquire,range(2)))
        self.assertEqual(sorted(r.stdout.strip() for r in results),["f","t"])
        self.assertEqual(self.revision(),"1")
        self.assert_rejected(self.acquire(identity=str(uuid4())),"conflicting position acquisition")

    def test_stale_repeatable_read_append_cannot_double_project(self):
        self.prepare()
        proc=subprocess.Popen(self.psql,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,text=True,env=self.env)
        try:
            proc.stdin.write(f"BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT position_revision "
                             f"FROM paper_ledger.sleeves WHERE sleeve_id='{self.sleeve}';\n")
            proc.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ)
                self.assertTrue(selector.select(5))
                self.assertEqual(proc.stdout.readline().strip(),"0")
            self.sql(self.acquire())
            proc.stdin.write(self.acquire()+"COMMIT;\n")
            proc.stdin.flush()
            _,err=proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode,0)
            self.assertIn("could not serialize access",err)
            self.assertEqual(self.revision(),"1")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_position_write_failure_and_transaction_rollback(self):
        self.prepare()
        financial=self.state()
        journal=self.journal()
        result=self.sql("BEGIN;"+self.acquire()+"SELECT 1/0; COMMIT;",check=False)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.positions(),"")
        self.assertEqual(self.revision(),"0")
        self.sql(f"""CREATE FUNCTION paper_ledger.fixture_fail_position() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'fixture position insert failure'; END; $$;
            CREATE TRIGGER fixture_fail_position BEFORE INSERT ON paper_ledger.position_acquisitions
            FOR EACH ROW WHEN (NEW.reservation_id='{self.order}')
            EXECUTE FUNCTION paper_ledger.fixture_fail_position();""")
        self.assert_rejected(self.acquire(),"fixture position insert failure")
        self.assertEqual(self.positions(),"")
        self.assertEqual(self.revision(),"0")
        self.assertEqual(self.state(),financial)
        self.assertEqual(self.journal(),journal)

    def test_conservative_role_and_immutable_position(self):
        self.prepare()
        self.assert_rejected(self.acquire(role="ai_quant_paper_admitter"),"permission denied")
        self.assert_rejected(self.acquire(environment="demo"),"paper only")
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        self.assert_rejected(f"SET ROLE {ROLE};"+self.reservation(),"permission denied")
        self.assert_rejected(f"SET ROLE {ROLE}; UPDATE paper_ledger.position_acquisitions "
                             "SET quantity=1;","permission denied")
        for statement in ("UPDATE paper_ledger.position_acquisitions SET quantity=1;",
                          "DELETE FROM paper_ledger.position_acquisitions;",
                          "TRUNCATE paper_ledger.position_acquisitions;"):
            self.assert_rejected(statement,"immutable position acquisition")
        self.assertEqual(self.revision(),"1")

    def test_finalize_claim_must_equal_fill_evidence(self):
        events=(
            self.event(1,FillEvent,"fill",D("2"),D("19.25"),D("0.1")),
            self.event(2,FinalizeEvent,D("1"),D("0.1"),D("38.6")),
        )
        self.append(events)
        self.raw_settlement(events[-1][0].event_id,"a"*64,"filled","38.5","0.1")
        self.assert_rejected(self.acquire(),"invalid terminal position evidence")
        self.assertEqual(self.positions(),"")

    def test_acquisition_projection_aggregates_distinct_orders_once(self):
        self.prepare()
        self.sql(self.acquire())
        first_revision=self.revision()
        self.order=str(uuid4())
        self.intent=replace(self.intent,order_id=self.order)
        self.body["order"]["order_id"]=self.order
        self.intent_digest=canonical_hash(self.body)
        self.wire=canonical_json(self.body).decode()
        self.sql(self.reservation(self.order,"41",digest=self.intent_digest))
        events=(
            self.event(1,FillEvent,"other-fill",D("2"),D("19"),D("0.4")),
            self.event(2,FinalizeEvent,D("2"),D("0.4"),D("38.4")),
        )
        self.append(events)
        self.settle(events)
        financial=self.state()
        journal=self.journal()
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        self.assertEqual(self.positions(),"synthetic-test|TEST/AUD|4|77.25|0.7|77.95|2")
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"f")
        self.assertEqual(self.state(),financial)
        self.assertEqual(self.journal(),journal)
        self.assertEqual(first_revision,"1")
        self.assertEqual(self.revision(),"2")

    def test_position_role_cannot_settle_or_authorize(self):
        self.prepare()
        for statement in (
            f"SELECT paper_ledger.settle('paper','{self.sleeve}','{self.order}',"
            f"'{self.settlement}','{self.settlement_digest}','filled',39.25,0.3);",
            f"SELECT paper_ledger.authorize_intent('paper','{self.sleeve}',"
            f"'auth','{self.order}','{self.intent_digest}',1,1,clock_timestamp(),41);",
        ):
            self.assert_rejected(f"SET ROLE {ROLE};"+statement,"permission denied")
        self.assertEqual(self.positions(),"")

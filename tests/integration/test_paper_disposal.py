"""Durable hypothetical FIFO disposal parity against the pure integer oracle."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import os
from threading import Barrier
import unittest
from uuid import uuid4

from ai_quant.contracts import canonical_json, canonical_hash
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_disposal import DisposalInput, SellFill, TerminalDisposal, derive_disposals, _plain
from ai_quant.paper_positions import PositionInput
from tests.integration import test_paper_positions as positions

D = Decimal
ROLE = "ai_quant_paper_disposal_recorder"


@unittest.skipUnless(os.environ.get("AI_QUANT_PAPER_TEST_ROOT"), "Requires private disposal fixture")
class PaperDisposalTests(unittest.TestCase):
    setUpClass = classmethod(positions.PaperPositionTests.setUpClass.__func__)
    sql = classmethod(positions.PaperPositionTests.sql.__func__)
    setUp = positions.PaperPositionTests.setUp
    reservation = positions.PaperPositionTests.reservation
    assert_rejected = positions.PaperPositionTests.assert_rejected
    event = positions.PaperPositionTests.event
    append = positions.PaperPositionTests.append
    settle = positions.PaperPositionTests.settle
    raw_settlement = positions.PaperPositionTests.raw_settlement
    acquire = positions.PaperPositionTests.acquire
    full_fill = positions.PaperPositionTests.full_fill
    state = positions.PaperPositionTests.state

    def seed(self):
        events = self.full_fill()
        self.append(events)
        receipt = self.settle(events)
        self.assertEqual(self.sql(self.acquire()).stdout.strip(), "t")
        return PositionInput(self.intent, receipt, tuple(serialize_event_wire(*event) for event in events),
                             self.instrument)

    def disposal(self, quantity="0.33", seconds=10, price="25", fee="0.01", identity=None):
        q, p, f = map(D, (quantity, price, fee))
        stamp = positions.NOW + timedelta(seconds=seconds)
        fill = SellFill("sell-"+uuid4().hex, 1, stamp, q, p, f)
        return TerminalDisposal(identity or str(uuid4()), self.scope, self.instrument, q,
            "filled", stamp+timedelta(seconds=1), (fill,), q, q*p, f)

    def command(self, evidence, *, body=None, digest=None, role=ROLE):
        body = body if body is not None else {
            "schema_version": 1, "kind": "hypothetical_terminal_disposal", "evidence": _plain(evidence)}
        wire = canonical_json(body).decode()
        return (f"SET ROLE {role}; SELECT paper_ledger.record_hypothetical_disposal('paper','{self.sleeve}',"
                f"{positions.quote(wire)},'{digest or canonical_hash(body)}');")

    def count(self):
        return self.sql(f"""SELECT
          (SELECT count(*) FROM paper_ledger.hypothetical_disposals WHERE sleeve_id='{self.sleeve}'),
          (SELECT count(*) FROM paper_ledger.hypothetical_disposal_fills WHERE sleeve_id='{self.sleeve}'),
          (SELECT count(*) FROM paper_ledger.hypothetical_fifo_matches WHERE sleeve_id='{self.sleeve}');""").stdout.strip()

    def balances(self):
        row=self.sql(f"""SET ROLE {ROLE}; SELECT actual_available_cash_aud,actual_consumed_cash_aud,
           hypothetical_net_proceeds_aud,hypothetical_available_cash_aud,hypothetical_remaining_basis_aud,
           hypothetical_realized_pnl_aud FROM paper_ledger.hypothetical_disposal_balances
           WHERE sleeve_id='{self.sleeve}';""").stdout.strip()
        return tuple(map(D,row.split("|")))

    def test_exact_fifo_parity_and_cash_not_released(self):
        acquired=self.seed()
        before=self.state()
        sales=[self.disposal("0.33",10),self.disposal("0.8",20),self.disposal("0.87",30)]
        inputs=[DisposalInput(sale,sale.evidence_digest) for sale in sales]
        for i,sale in enumerate(sales,1):
            self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"t")
            self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"f")
            oracle=derive_disposals(self.scope,(acquired,),inputs[:i])
            self.assertTrue(oracle.known)
            receipt=next(x for x in oracle.disposals if x.disposal_id==sale.disposal_id)
            actual=self.sql(f"""SET ROLE {ROLE}; SELECT quantity,gross_proceeds_aud,disposal_fees_aud,
                net_proceeds_aud,cost_basis_aud,realized_pnl_aud,evidence_digest
                FROM paper_ledger.hypothetical_disposals WHERE disposal_id='{sale.disposal_id}';""").stdout.strip().split("|")
            self.assertEqual(tuple(map(D,actual[:6])),(receipt.quantity,receipt.gross_proceeds_aud,
                receipt.disposal_fees_aud,receipt.net_proceeds_aud,receipt.cost_basis_aud,receipt.realized_pnl_aud))
            self.assertEqual(actual[6],sale.evidence_digest)
            balance=self.balances()
            self.assertEqual(balance[:2],(D("960.45"),D("39.55")))
            self.assertEqual(balance[4:],(oracle.remaining_cost_basis_aud,oracle.realized_pnl_aud))
            self.assertEqual(balance[3],balance[0]+balance[2])
            self.assertEqual(self.state(),before)
        self.assertEqual(self.count(),"3|3|4")
        self.assertEqual(self.balances()[4],D(0))
        self.assertEqual(self.sql(f"""SELECT bool_and(delta=0) FROM (
            SELECT sum(debit_aud-credit_aud) delta FROM paper_ledger.hypothetical_disposal_journal
            WHERE sleeve_id='{self.sleeve}' GROUP BY disposal_id) q;""").stdout.strip(),"t")

    def test_oversale_rolls_back_allocations_and_revision(self):
        self.seed()
        before=self.state()
        revision=lambda: self.sql(f"SELECT risk_state_revision FROM paper_ledger.sleeves WHERE sleeve_id='{self.sleeve}';").stdout
        r=revision()
        self.assert_rejected(self.command(self.disposal("2.01")),"insufficient confirmed FIFO basis")
        self.assertEqual(self.count(),"0|0|0")
        self.assertEqual(self.state(),before)
        self.assertEqual(revision(),r)
        sale=self.disposal("2")
        self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"t")
        self.assertGreater(int(revision()),int(r))

    def test_invalid_digest_scope_totals_and_historical_conflict(self):
        self.seed()
        sale=self.disposal()
        self.assert_rejected(self.command(sale,digest="a"*64),"evidence digest")
        body=json.loads(canonical_json({"schema_version":1,"kind":"hypothetical_terminal_disposal",
                                      "evidence":_plain(sale)}))
        body["evidence"]["scope"]["sleeve"]="wrong"
        self.assert_rejected(self.command(sale,body=body),"canonical evidence")
        body["evidence"]["scope"]["sleeve"]=self.sleeve
        body["evidence"]["gross_proceeds_aud"]="0"
        self.assert_rejected(self.command(sale,body=body),"terminal totals")
        self.assertEqual(self.count(),"0|0|0")
        self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"t")
        conflicting=replace(sale,terminal_at=sale.terminal_at+timedelta(seconds=1))
        self.assert_rejected(self.command(conflicting),"conflicting hypothetical disposal identity")
        self.assertEqual(self.count(),"1|1|1")

    def test_unconfirmed_and_incomplete_basis_and_chronology(self):
        self.assert_rejected(self.command(self.disposal()),"incomplete hypothetical FIFO acquisition basis")
        self.seed()
        self.assert_rejected(self.command(self.disposal(seconds=3)),"insufficient confirmed FIFO basis")
        self.assertEqual(self.sql(self.command(self.disposal(seconds=10))).stdout.strip(),"t")
        self.assert_rejected(self.command(self.disposal(seconds=9)),"append in terminal chronology")
        self.assertEqual(self.count(),"1|1|1")

    def test_concurrent_same_identity_and_distinct_oversales(self):
        self.seed()
        sale=self.disposal("1.5")
        barrier=Barrier(2)
        def run(item):
            barrier.wait(timeout=5)
            return self.sql(self.command(item),check=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(run,[sale,sale]))
        self.assertEqual(sorted(r.stdout.strip() for r in results),["f","t"])
        self.assertEqual(self.count(),"1|1|2")
        barrier=Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(run,[self.disposal("0.5",20),self.disposal("0.5",20)]))
        self.assertEqual(sum(r.returncode==0 for r in results),1)
        self.assertEqual(self.balances()[4],D(0))

    def test_restricted_recording_role_and_immutable_evidence(self):
        self.seed()
        sale=self.disposal()
        self.assert_rejected(self.command(sale,role="ai_quant_paper_reconciled_admitter"),"permission denied")
        self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"t")
        self.assert_rejected(f"SET ROLE {ROLE}; UPDATE paper_ledger.hypothetical_disposals SET quantity=0;",
                             "permission denied")
        self.assert_rejected(f"SET ROLE {ROLE}; SELECT paper_ledger.reserve('paper','{self.sleeve}','bad',repeat('a',64),1);",
                             "permission denied")
        self.assert_rejected("DELETE FROM paper_ledger.hypothetical_fifo_matches;","immutable")
        self.assertEqual(self.count(),"1|1|1")

    def test_cancelled_empty_sale_and_other_instrument(self):
        self.seed()
        sale=self.disposal()
        other=replace(sale,instrument=replace(self.instrument,venue="synthetic-other"))
        self.assert_rejected(self.command(other),"instrument lacks exact acquisition basis")
        empty=replace(sale,terminal_status="cancelled",fills=(),filled_quantity=D(0),
                      gross_proceeds_aud=D(0),fees_aud=D(0))
        self.assertEqual(self.sql(self.command(empty)).stdout.strip(),"t")
        self.assertEqual(self.count(),"1|0|0")
        self.assertEqual(self.balances()[4:],(D("39.55"),D(0)))

    def test_cumulative_floor_rounding_residual_and_negative_realized(self):
        from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
        events = (
            self.event(1,FillEvent,"fill-a",D("0.6"),D("19.25"),D("0.1")),
            self.event(2,FillEvent,"fill-b",D("1.4"),D("20"),D("0.2")),
            self.event(3,FinalizeEvent,D("2"),D("0.3"),D("39.85")),
        )
        self.append(events)
        receipt=self.settle(events)
        self.assertEqual(self.sql(self.acquire()).stdout.strip(),"t")
        acquired=PositionInput(self.intent,receipt,tuple(serialize_event_wire(*event) for event in events),
                               self.instrument)
        sales=[self.disposal("0.01",10,price="1",fee="1"),
               self.disposal("0.59",20,price="1"),
               self.disposal("1.4",30,price="1")]
        for sale in sales:
            self.assertEqual(self.sql(self.command(sale)).stdout.strip(),"t")
        oracle=derive_disposals(self.scope,(acquired,),tuple(DisposalInput(s,s.evidence_digest) for s in sales))
        self.assertTrue(oracle.known)
        rows=self.sql(f"""SELECT m.allocated_principal_aud,m.allocated_fees_aud
            FROM paper_ledger.hypothetical_fifo_matches m JOIN paper_ledger.hypothetical_disposal_fills f
            ON f.environment=m.environment AND f.sleeve_id=m.sleeve_id AND f.fill_id=m.disposal_fill_id
            WHERE m.sleeve_id='{self.sleeve}' ORDER BY f.occurred_at;""").stdout.strip().splitlines()
        self.assertEqual(tuple(map(D,rows[0].split("|"))),(D("0.1925"),D("0.0016666666666666")))
        self.assertEqual(tuple(map(D,rows[1].split("|"))),(D("11.3575"),D("0.0983333333333334")))
        self.assertEqual(self.balances()[4:],(D(0),oracle.realized_pnl_aud))
        self.assertLess(self.balances()[-1],0)

    def test_incomplete_projection_has_no_hypothetical_available_balance(self):
        self.assertEqual(self.sql(f"""SELECT basis_complete,hypothetical_available_cash_aud IS NULL,
            hypothetical_remaining_basis_aud IS NULL FROM paper_ledger.hypothetical_disposal_balances
            WHERE sleeve_id='{self.sleeve}';""").stdout.strip(),"f|t|t")
        self.seed()
        self.assertEqual(self.sql(f"""SELECT basis_complete,hypothetical_available_cash_aud IS NULL,
            hypothetical_remaining_basis_aud IS NULL FROM paper_ledger.hypothetical_disposal_balances
            WHERE sleeve_id='{self.sleeve}';""").stdout.strip(),"t|f|f")

    def test_late_confirmed_acquisition_cannot_rewrite_existing_fifo(self):
        from ai_quant.paper_candidate import evaluate_candidate
        from ai_quant.domain import FinancialSnapshot, Mandate
        from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
        self.seed()
        self.assertEqual(self.sql(self.command(self.disposal("1",10))).stdout.strip(),"t")
        self.order=str(uuid4())
        proposal=replace(self.intent.proposal,proposal_id="late-proposal")
        snapshot=FinancialSnapshot(self.scope,D("1000"),D("1000"),D(0),D(0),positions.NOW,True,False)
        decision=evaluate_candidate(Mandate.from_strings("0.55","1000","10","1"),
            snapshot,proposal,self.instrument,expected_venue="synthetic-test",
            instrument_observed_at=positions.NOW,order_id=self.order,now=positions.NOW)
        self.assertTrue(decision.allowed)
        self.intent=decision.intent
        self.intent_digest=decision.intent_digest
        self.wire=decision.intent_wire.decode()
        self.sql(self.reservation(self.order,"41",digest=self.intent_digest))
        events=(self.event(1,FillEvent,"late-a",D("1"),D("19.25"),D("0.1")),
                self.event(2,FillEvent,"late-b",D("1"),D("20"),D("0.2")),
                self.event(3,FinalizeEvent,D("2"),D("0.3"),D("39.55")))
        self.append(events)
        self.settle(events)
        self.assert_rejected(self.acquire(),"late acquisition would rewrite hypothetical FIFO history")
        self.assertEqual(self.count(),"1|1|1")
        self.assert_rejected(self.command(self.disposal("0.5",20)),"incomplete hypothetical FIFO acquisition basis")

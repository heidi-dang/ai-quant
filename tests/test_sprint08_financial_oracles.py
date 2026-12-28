"""Independent seeded arithmetic oracles for synthetic paper evidence only."""

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import subprocess
import unittest

from ai_quant.paper_disposal import derive_disposals
from ai_quant.paper_exposure import ExposureReason
from ai_quant.paper_valuation import FxDirection, ValuationMode
from ai_quant.risk import Reason
from tests import test_paper_valuation as marks
from tests import test_paper_exposure as portfolio
from tests.financial import test_paper_disposal as fifo
from tests import test_roadmap_evidence as roadmap

D = Decimal
SCALE8 = 10**8
SCALE16 = 10**16


def fixed(units, places=8):
    """Exact integer to decimal conversion with no ambient arithmetic."""
    sign = "-" if units < 0 else ""
    whole, fraction = divmod(abs(units), 10**places)
    return D(f"{sign}{whole}.{fraction:0{places}d}")


def floor_fraction(value, scale):
    units = value * scale
    return Fraction(units.numerator // units.denominator, scale)


def ceil_fraction(value, scale):
    return -floor_fraction(-value, scale)


class FinancialOracleTests(unittest.TestCase):
    def test_seeded_valuation_fx_rounding_oracle(self):
        rng = Random(20270103)
        for index in range(400):
            quantity = fixed(rng.randrange(1, 500*SCALE8))
            lower = fixed(rng.randrange(0, 1000*SCALE8))
            upper = fixed(int(Fraction(lower)*SCALE8)+rng.randrange(1, 10*SCALE8))
            liability = fixed(rng.randrange(0, 50*SCALE8))
            haircut = fixed(rng.randrange(0, 100*SCALE8+1))
            fx_haircut = fixed(rng.randrange(0, 100*SCALE8+1))
            rate_low = fixed(rng.randrange(1, 3*SCALE8))
            rate_high = fixed(int(Fraction(rate_low)*SCALE8)+rng.randrange(0, SCALE8))
            mode = index % 3
            quote = "AUD" if mode == 0 else "USDT"
            request = replace(marks.REQUEST, quote=quote, quantity=quantity,
                              unpaid_liability_quote=liability)
            mark = replace(marks.MARK, quote=quote, lower_price_quote=lower,
                           upper_price_quote=upper, haircut_pct=haircut)
            lower_quote = Fraction(quantity)*Fraction(lower)*(100-Fraction(haircut))/100
            upper_quote = Fraction(quantity)*Fraction(upper)
            if mode == 0:
                fx = None
                multiplier_low = multiplier_high = Fraction(1)
                fx_discount = Fraction(1)
            else:
                direction = FxDirection.AUD_PER_QUOTE if mode == 1 else FxDirection.QUOTE_PER_AUD
                fx = replace(marks.FX, direction=direction, lower_rate=rate_low,
                             upper_rate=rate_high, haircut_pct=fx_haircut)
                multiplier_low, multiplier_high = ((Fraction(rate_low),Fraction(rate_high))
                    if mode == 1 else (1/Fraction(rate_high),1/Fraction(rate_low)))
                fx_discount = (100-Fraction(fx_haircut))/100
            expected = (floor_fraction(lower_quote,SCALE8),ceil_fraction(upper_quote,SCALE8),
                        floor_fraction(lower_quote*multiplier_low*fx_discount,SCALE8),
                        ceil_fraction(upper_quote*multiplier_high,SCALE8),
                        ceil_fraction(Fraction(liability)*multiplier_high,SCALE8))
            with self.subTest(index=index), localcontext() as context:
                context.prec=2
                context.Emax=9
                context.Emin=-9
                context.traps[Inexact]=True
                context.traps[Rounded]=True
                result=marks.assess(request,mark,fx)
                self.assertEqual(result.mode,ValuationMode.PAPER_AUD_ASSESSMENT)
                actual=tuple(Fraction(value) for value in (
                    result.conservative_asset_value_quote,result.gross_notional_quote,
                    result.conservative_asset_value_aud,result.gross_notional_aud,
                    result.liability_aud_upper))
                self.assertEqual(actual,expected)
                self.assertLessEqual(actual[2],lower_quote*multiplier_low*fx_discount)
                self.assertGreaterEqual(actual[3],upper_quote*multiplier_high)
                self.assertGreaterEqual(actual[4],Fraction(liability)*multiplier_high)

    def test_seeded_portfolio_graph_and_aggregate_oracle(self):
        rng=Random(20270104)
        symbols=("BTC/AUD","ETH/AUD","TEST/AUD","COIN/AUD")
        groups=("g-a","g-b","g-c")
        for index in range(350):
            pending_rows=[]
            held_rows=[]
            oracle_rows=[]
            lower_marks=defaultdict(Fraction)
            costs=Fraction(0)
            reserved=Fraction(0)
            for i in range(rng.randrange(0,6)):
                symbol,group=rng.choice(symbols),rng.choice(groups)
                qty=fixed(rng.randrange(1,201),2)
                price=fixed(rng.randrange(200,8001),2)
                stop=price-fixed(rng.randrange(1,min(100,int(Fraction(price)*100))),2)
                fee=fixed(rng.randrange(1,51),2)
                row=portfolio.pending(f"p-{i}",symbol,group,venue=f"venue-{i%2}",
                    quantity=str(qty),entry=str(price),stop=str(stop),cost=str(fee))
                pending_rows.append(row)
                notional=Fraction(qty)*Fraction(price)
                loss=Fraction(qty)*(Fraction(price)-Fraction(stop))+Fraction(fee)
                oracle_rows.append((symbol,group,notional,loss))
                reserved+=notional+Fraction(fee)
            for i in range(rng.randrange(0,5)):
                symbol,group=rng.choice(symbols),rng.choice(groups)
                qty=fixed(rng.randrange(1,201),2)
                principal=fixed(rng.randrange(1,5001),2)
                upper=fixed(rng.randrange(1,8001),2)
                loss=fixed(rng.randrange(1,501),2)
                row=portfolio.held(f"h-{i}",symbol,group,venue=f"venue-{i%2}",
                    quantity=str(qty),principal=str(principal),upper=str(upper),loss=str(loss))
                held_rows.append(row)
                marked=Fraction(qty)*Fraction(upper)
                lower_marks[symbol]+=marked*Fraction(3,4)
                costs+=Fraction(principal)
                oracle_rows.append((symbol,group,max(Fraction(principal),marked),Fraction(loss)))
            symbol,group=rng.choice(symbols),rng.choice(groups)
            qty=fixed(rng.randrange(1,201),2)
            price=fixed(rng.randrange(200,8001),2)
            stop=price-fixed(rng.randrange(1,min(100,int(Fraction(price)*100))),2)
            fee=fixed(rng.randrange(1,51),2)
            candidate=portfolio.proposal(symbol,group,str(qty),str(price),str(stop),str(fee))
            candidate_notional=Fraction(qty)*Fraction(price)
            candidate_loss=Fraction(qty)*(Fraction(price)-Fraction(stop))+Fraction(fee)
            oracle_rows.append((symbol,group,candidate_notional,candidate_loss))
            buckets={row[0]:f"bucket-{rng.randrange(3)}" for row in oracle_rows}
            opening=D("1500")
            mandate=replace(portfolio.MANDATE,capital_aud=D(rng.randrange(500,1501)),
                            max_notional_pct=fixed(rng.randrange(1,1501),2),
                            max_loss_pct=fixed(rng.randrange(1,201),2))
            values=portfolio.fixture(tuple(pending_rows),tuple(held_rows),candidate=candidate,
                buckets=buckets,lower_marks={key:str(fixed(int(value*SCALE8)))
                                             for key,value in lower_marks.items()},opening=str(opening))
            equity=min(Fraction(mandate.capital_aud),Fraction(opening)-costs+sum(lower_marks.values()))
            gross=sum(row[2] for row in oracle_rows)
            aggregate=sum(row[3] for row in oracle_rows)
            # Independent graph traversal, not implementation's union-find.
            unseen=set(range(len(oracle_rows)))
            components=[]
            while unseen:
                reached={unseen.pop()}
                frontier=list(reached)
                while frontier:
                    node=frontier.pop()
                    linked={i for i in unseen if oracle_rows[i][0]==oracle_rows[node][0]
                            or oracle_rows[i][1]==oracle_rows[node][1]}
                    unseen-=linked
                    reached|=linked
                    frontier.extend(linked)
                components.append(reached)
            totals=[(sum(oracle_rows[i][2] for i in component),
                     sum(oracle_rows[i][3] for i in component)) for component in components]
            linked=next(total for component,total in zip(components,totals)
                        if len(oracle_rows)-1 in component)
            bucket_totals=defaultdict(Fraction)
            for asset,_,_,loss in oracle_rows:
                bucket_totals[buckets[asset]]+=loss
            reasons=set()
            if any(n>equity*min(Fraction(mandate.max_notional_pct),10)/100 for n,_ in totals):
                reasons.add(ExposureReason.GROUP_NOTIONAL_LIMIT)
            if any(loss>equity*min(Fraction(mandate.max_loss_pct),1)/100 for _,loss in totals):
                reasons.add(ExposureReason.GROUP_LOSS_LIMIT)
            if aggregate>equity*3/100:
                reasons.add(ExposureReason.AGGREGATE_RISK_LIMIT)
            if any(loss>equity*2/100 for loss in bucket_totals.values()):
                reasons.add(ExposureReason.CORRELATED_RISK_LIMIT)
            if gross>equity:
                reasons.add(ExposureReason.PORTFOLIO_GROSS_LIMIT)
            base_reasons=set()
            commitment=candidate_notional+Fraction(fee)
            if candidate_notional>equity*min(Fraction(mandate.max_notional_pct),10)/100:
                base_reasons.add(Reason.NOTIONAL_LIMIT)
            if candidate_loss>equity*min(Fraction(mandate.max_loss_pct),1)/100:
                base_reasons.add(Reason.PLANNED_LOSS_LIMIT)
            if aggregate>equity*3/100:
                base_reasons.add(Reason.AGGREGATE_RISK_LIMIT)
            if commitment>Fraction(opening)-costs-reserved:
                base_reasons.add(Reason.INSUFFICIENT_CASH)
            if costs+reserved+commitment>equity:
                base_reasons.add(Reason.CAPITAL_LIMIT)
            with self.subTest(index=index),localcontext() as context:
                context.prec=2
                context.traps[Inexact]=True
                context.traps[Rounded]=True
                result=portfolio.assess(values,mandate=mandate)
                self.assertEqual(Fraction(result.authorized_equity_aud),equity)
                self.assertEqual(Fraction(result.gross_notional_aud),gross)
                self.assertEqual(Fraction(result.net_notional_aud),gross)
                self.assertEqual((Fraction(result.linked_notional_aud),
                                  Fraction(result.linked_planned_loss_aud)),linked)
                self.assertEqual(Fraction(result.aggregate_planned_loss_aud),aggregate)
                self.assertEqual(Fraction(result.correlation_bucket_loss_aud),bucket_totals[buckets[symbol]])
                self.assertEqual(set(result.reasons),reasons)
                self.assertEqual(set(result.base_risk.reasons),base_reasons)
                self.assertEqual(Fraction(result.base_risk.cash_commitment_aud),commitment)
                self.assertEqual(result.allowed,not base_reasons and not reasons)

    def test_seeded_fifo_quantity_principal_and_fee_conservation(self):
        rng=Random(20270105)
        for index in range(350):
            lots=[]
            acquisitions=[]
            for i in range(2):
                qty=rng.randrange(2,3*SCALE8)
                price=rng.randrange(20*SCALE8,100*SCALE8)
                fee=rng.randrange(0,SCALE8)
                principal=qty*price
                fees=fee*SCALE8
                lots.append([qty,principal,fees,0])
                acquisitions.append(fifo.buy(i+1,qty=str(fixed(qty)),price=str(fixed(price)),
                    fee=str(fixed(fee)),cash=str(fixed(principal+fees,16)),start=1+i*3))
            total_qty=sum(lot[0] for lot in lots)
            sold_total=total_qty if index%3==0 else rng.randrange(2,total_qty)
            split=rng.randrange(1,sold_total)
            sales=[]
            expected_receipts=[]
            for i,sold in enumerate((split,sold_total-split)):
                price=rng.randrange(1*SCALE8,120*SCALE8)
                sell_fee=rng.randrange(0,SCALE8)
                gross=sold*price
                sales.append(fifo.sale(i+1,qty=str(fixed(sold)),price=str(fixed(price)),
                    fee=str(fixed(sell_fee)),gross=str(fixed(gross,16)),start=10+i*3))
                outstanding=sold
                expected_matches=[]
                for j,lot in enumerate(lots):
                    qty,principal,fees,before=lot
                    take=min(outstanding,qty-before)
                    if not take:
                        continue
                    after=before+take
                    # Independent rational cumulative allocation policy; the
                    # final exhaustion consumes each residual integer unit.
                    allocated_p=int(Fraction(principal*after,qty))-int(Fraction(principal*before,qty))
                    allocated_f=int(Fraction(fees*after,qty))-int(Fraction(fees*before,qty))
                    lot[3]=after
                    expected_matches.append((acquisitions[j].intent.order_id,take,allocated_p,allocated_f))
                    outstanding-=take
                    if not outstanding:
                        break
                self.assertEqual(outstanding,0)
                cost=sum(p+f for _,_,p,f in expected_matches)
                expected_receipts.append((gross,sell_fee*SCALE8,cost,gross-sell_fee*SCALE8-cost,
                                          expected_matches))
            with self.subTest(index=index),localcontext() as context:
                context.prec=2
                context.traps[Inexact]=True
                context.traps[Rounded]=True
                report=derive_disposals(fifo.SCOPE,tuple(reversed(acquisitions)),
                                        (sales[1],sales[0],sales[0]))
                self.assertTrue(report.known)
                self.assertEqual(len(report.disposals),2)
                for receipt,(gross,fee,cost,pnl,matches) in zip(report.disposals,expected_receipts):
                    self.assertEqual(tuple(Fraction(value)*SCALE16 for value in (
                        receipt.gross_proceeds_aud,receipt.disposal_fees_aud,
                        receipt.cost_basis_aud,receipt.realized_pnl_aud)),(gross,fee,cost,pnl))
                    self.assertEqual([(match.acquisition_order_id,Fraction(match.quantity)*SCALE8,
                        Fraction(match.allocated_principal_aud)*SCALE16,
                        Fraction(match.allocated_fees_aud)*SCALE16) for match in receipt.matches],matches)
                residual_principal=sum(lot[1]-int(Fraction(lot[1]*lot[3],lot[0])) for lot in lots)
                residual_fees=sum(lot[2]-int(Fraction(lot[2]*lot[3],lot[0])) for lot in lots)
                self.assertEqual(sum(Fraction(lot.remaining_quantity)*SCALE8
                                     for lot in report.remaining_lots),total_qty-sold_total)
                self.assertEqual(sum(Fraction(lot.remaining_principal_aud)*SCALE16
                                     for lot in report.remaining_lots),residual_principal)
                self.assertEqual(sum(Fraction(lot.remaining_fees_aud)*SCALE16
                                     for lot in report.remaining_lots),residual_fees)
                self.assertEqual(Fraction(report.remaining_cost_basis_aud)*SCALE16,
                                 residual_principal+residual_fees)
                self.assertEqual(Fraction(report.realized_pnl_aud)*SCALE16,
                                 sum(row[3] for row in expected_receipts))


class FinancialReceiptTests(unittest.TestCase):
    def test_requalified_g11_and_g17_receipts_bind_current_candidate(self):
        # Reuse the existing independent receipt validator rather than
        # inventing a second measurement or summing the two equivalent runs.
        initial=roadmap.validate_receipt(roadmap.RECEIPT.read_bytes(),roadmap.migration_bytes())
        rerun=roadmap.validate_receipt(
            (roadmap.DOCS/"evidence/G11-PAPER-S07-20261228.json").read_bytes(),
            roadmap.migration_bytes(11))
        self.assertEqual(rerun["distinct_cases"],10000)
        self.assertEqual(rerun["replays_checked"],20000)
        self.assertEqual(rerun["case_evidence_sha256"],initial["case_evidence_sha256"])
        recovery=json.loads((roadmap.DOCS/"evidence/G17-PAPER-20261228.json").read_text(),
                            parse_float=Decimal)
        self.assertEqual(recovery["gate"],"G17")
        self.assertEqual(recovery["candidate"],rerun["candidate"])
        self.assertEqual(recovery["migration_sha256"],rerun["migration_sha256"])
        self.assertEqual(recovery["scope"],"synthetic local paper quiescent backup and unresolved recovery fixture only")
        self.assertEqual(recovery["result"],"pass")
        counts={name:row["count"] for name,row in recovery["snapshots"].items()}
        self.assertEqual(counts,{"authority_state":3,"authorization_consumptions":2,
          "authorization_receipts":2,"authorizations":4,"balances":3,"bound_risk_receipts":2,
          "event_inbox":2,"mandate_revocations":0,"mandates":3,"position_acquisitions":1,
          "position_balances":1,"position_fill_identities":1,"recovery_journal":1,
          "reservations":2,"risk_snapshots":1,"settlement_journal":3,"settlements":1,"sleeves":3})
        for row in recovery["snapshots"].values():
            roadmap.digest(row["sha256"])
        roadmap.digest(recovery["archive"]["sha256"])
        self.assertGreater(roadmap.integer(recovery["archive"]["bytes"]),0)
        self.assertEqual(recovery["rpo_lost_committed_transactions"],0)
        self.assertEqual(recovery["unknown_retained_commitment_aud"],"41")
        for field in ("source_and_restore_stopped","tampered_and_truncated_refused",
                      "reconciled_before_entry","unknown_sleeve_remained_fenced",
                      "idempotent_resumed_admission"):
            self.assertIs(recovery[field],True)
        self.assertGreater(recovery["rto_seconds"],recovery["gate_ready_seconds"])
        self.assertGreater(recovery["gate_ready_seconds"],0)
        balances=[line.split("|") for line in recovery["balances"].splitlines()]
        self.assertEqual(len(balances),3)
        for _,available,reserved,consumed,count in balances:
            self.assertEqual(sum(Fraction(D(value)) for value in (available,reserved,consumed)),1000)
            self.assertIn(count,("0","1"))
        # Git history may be intentionally shallow on CI. Current migration
        # bytes were still verified by the receipt validator above.
        candidate=rerun["candidate"]
        exists=subprocess.run(["git","cat-file","-e",candidate+"^{commit}"],
                              cwd=roadmap.ROOT,capture_output=True).returncode==0
        shallow=subprocess.check_output(["git","rev-parse","--is-shallow-repository"],
                                         cwd=roadmap.ROOT,text=True).strip()=="true"
        if shallow and not exists:
            self.skipTest("Historical candidate unavailable in shallow checkout; current hashes verified")
        self.assertTrue(exists)
        subprocess.run(["git","merge-base","--is-ancestor",candidate,"HEAD"],cwd=roadmap.ROOT,check=True)
        for name,expected in rerun["migration_sha256"].items():
            raw=subprocess.check_output(["git","show",f"{candidate}:database/migrations/{name}"],cwd=roadmap.ROOT)
            self.assertEqual(sha256(raw).hexdigest(),expected)


    @unittest.skipUnless(all(os.environ.get(name) for name in (
        "AI_QUANT_G11_RERUN_DIR","AI_QUANT_G17_SOURCE_DIR","AI_QUANT_G17_RESTORE_DIR")),
        "Original local G11/G17 artifacts are retained outside Git")
    def test_retained_requalification_and_recovery_artifacts(self):
        rerun=roadmap.validate_receipt(
            (roadmap.DOCS/"evidence/G11-PAPER-S07-20261228.json").read_bytes(),
            roadmap.migration_bytes(11))
        root=Path(os.environ["AI_QUANT_G11_RERUN_DIR"])
        lanes={}
        for name in rerun["case_evidence_sha256"]:
            with (root/name).open("rb") as stream:
                lanes[name]=stream.read(64*1024*1024+1)
        roadmap.validate_lanes(rerun,lanes)
        for name in ("f11","isolation"):
            self.assertTrue(roadmap.exact_equal(
                roadmap.parse_json((root/(name+".json")).read_bytes()),rerun[name]))
        self.assertIn("server stopped",(root/"stop.log").read_text())
        recovery=json.loads((roadmap.DOCS/"evidence/G17-PAPER-20261228.json").read_text(),
                            parse_float=Decimal)
        source=Path(os.environ["AI_QUANT_G17_SOURCE_DIR"])
        restored=Path(os.environ["AI_QUANT_G17_RESTORE_DIR"])
        with (source/"paper-archive.dump").open("rb") as stream:
            archive=stream.read(recovery["archive"]["bytes"]+1)
        self.assertEqual(len(archive),recovery["archive"]["bytes"])
        self.assertEqual(sha256(archive).hexdigest(),recovery["archive"]["sha256"])
        source_manifest=json.loads((source/"backup-manifest.json").read_text(),parse_float=Decimal)
        restore_manifest=json.loads((restored/"restore-manifest.json").read_text(),parse_float=Decimal)
        for key in ("archive","balances","migration_sha256","snapshots","source_cutoff"):
            self.assertEqual(source_manifest[key],recovery[key])
            self.assertEqual(restore_manifest[key],recovery[key])
        for key in ("dump_seconds","gate_ready_seconds","rto_seconds",
                    "rpo_lost_committed_transactions"):
            self.assertEqual(restore_manifest[key],recovery[key])
        for path in (source,restored):
            self.assertFalse((path/"data/postmaster.pid").exists())
            self.assertIn("database system is shut down",(path/"server.log").read_text())


if __name__=="__main__":
    unittest.main()

"""Independent golden accounting and immutable replay cases."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_cashflow_journal import (
    Account, CashflowEvent, CashflowKind as Kind, CashflowOpening, PinnedCashflow,
    replay_cashflow,
)

D=Decimal
NOW=datetime(2026,1,1,tzinfo=timezone.utc)
SCOPE=Scope("sleeve",Environment.PAPER)
SOURCE="a"*64


def event(seq,kind,amount,*,liability_id=None,scope=SCOPE):
    return CashflowEvent(scope,f"event-{seq}",f"source-{seq}",seq,NOW+timedelta(seconds=seq),
                         kind,D(amount),SOURCE,liability_id)


def pin(e):
    return PinnedCashflow(e,e.digest)


class CashflowJournalTests(unittest.TestCase):
    opening=CashflowOpening(SCOPE,NOW,D("1000"),D("900"),SOURCE,True)

    def replay(self,*events):
        return replay_cashflow(self.opening,tuple(map(pin,events)))

    def test_golden_balanced_signed_entries_and_partial_liability(self):
        events=(
            event(1,Kind.DEPOSIT,"50"),event(2,Kind.WITHDRAWAL,"-10"),
            event(3,Kind.FEE_ACCRUAL,"-2"),event(4,Kind.FUNDING_ACCRUAL,"-3"),
            event(5,Kind.FUNDING_SETTLEMENT,"-1",liability_id="event-4"),
            event(6,Kind.FEE_SETTLEMENT,"-2",liability_id="event-3"),
            event(7,Kind.FEE_REBATE,"0.25"),event(8,Kind.FUNDING_RECEIPT,"0.75"),
        )
        report=self.replay(*events)
        self.assertEqual(report.projected_cash_aud,D("1038"))
        self.assertEqual(report.outstanding_funding_aud,D("2"))
        self.assertEqual(report.outstanding_fees_aud,D("0"))
        self.assertEqual(report.projected_net_cash_aud,D("1036"))
        self.assertEqual(report.external_cashflow_aud,D("40"))
        self.assertEqual(report.net_cost_aud,D("4"))
        self.assertEqual(report.baseline_spendable_cash_aud,D("900"))
        self.assertFalse(report.admission_ready)
        self.assertEqual(len(report.journals),8)
        for j in report.journals:
            self.assertEqual(sum(line.debit_aud for line in j.lines),
                             sum(line.credit_aud for line in j.lines))
        settlement=report.journals[4]
        self.assertEqual(settlement.lines[0].account,Account.FUNDING_PAYABLE)
        self.assertEqual(settlement.lines[1].account,Account.CASH)
        self.assertEqual(report.liabilities[0].accrual_event_id,"event-4")
        self.assertEqual(report.liabilities[0].outstanding_aud,D("2"))

    def test_replay_duplicate_and_order_determinism(self):
        a=event(1,Kind.DEPOSIT,"0.0000000000000001")
        b=event(2,Kind.FEE_ACCRUAL,"-0.0000000000000001")
        first=self.replay(a,b)
        with localcontext() as ctx:
            ctx.prec=2
            duplicate=self.replay(b,a,b,a)
        self.assertEqual(duplicate,first)
        self.assertEqual(first.projected_net_cash_aud,D("1000"))
        self.assertEqual(first.baseline_spendable_cash_aud,D("900"))

    def test_conflicting_event_sequence_source_and_digest(self):
        a=event(1,Kind.DEPOSIT,"1")
        b=event(2,Kind.DEPOSIT,"2")
        for events in ((a,replace(a,amount_aud=D("2"))),(a,replace(b,sequence=1)),
                       (a,replace(b,source_id=a.source_id)),(b,),
                       (a,replace(b,occurred_at=NOW))):
            with self.subTest(events=events),self.assertRaises(ValueError):
                self.replay(*events)
        with self.assertRaises(ValueError):
            replay_cashflow(self.opening,(PinnedCashflow(a,"b"*64),))

    def test_liability_reference_and_exhaustion(self):
        fee=event(1,Kind.FEE_ACCRUAL,"-1")
        for settlement in (
            event(2,Kind.FUNDING_SETTLEMENT,"-1",liability_id=fee.event_id),
            event(2,Kind.FEE_SETTLEMENT,"-1.01",liability_id=fee.event_id),
            event(2,Kind.FEE_SETTLEMENT,"-1",liability_id="unknown"),
        ):
            with self.subTest(settlement=settlement),self.assertRaises(ValueError):
                self.replay(fee,settlement)
        paid=event(2,Kind.FEE_SETTLEMENT,"-1",liability_id=fee.event_id)
        with self.assertRaises(ValueError):
            self.replay(fee,paid,event(3,Kind.FEE_SETTLEMENT,"-0.01",liability_id=fee.event_id))
        self.assertEqual(self.replay(fee,paid).projected_net_cash_aud,D("999"))

    def test_negative_projected_deficit_is_not_hidden_or_spendable(self):
        report=self.replay(event(1,Kind.FUNDING_ACCRUAL,"-1001"))
        self.assertEqual(report.projected_cash_aud,D("1000"))
        self.assertEqual(report.projected_net_cash_aud,D("-1"))
        self.assertTrue(report.projected_deficit)
        self.assertFalse(report.admission_ready)
        settled=self.replay(event(1,Kind.FUNDING_ACCRUAL,"-1001"),
            event(2,Kind.FUNDING_SETTLEMENT,"-1001",liability_id="event-1"))
        self.assertEqual(settled.projected_cash_aud,D("-1"))
        self.assertEqual(settled.projected_net_cash_aud,D("-1"))
        self.assertEqual(settled.net_cost_aud,D("1001"))

    def test_explicit_scope_time_and_exact_decimal_bounds(self):
        for amount in ("0","-0","-1","NaN","Infinity","0.00000000000000001","1000000000001"):
            with self.subTest(amount=amount),self.assertRaises(ValueError):
                event(1,Kind.DEPOSIT,amount)
        a=event(1,Kind.DEPOSIT,"1")
        for kwargs in ({"scope":Scope("sleeve",Environment.DEMO)},{"sequence":False},
                       {"source_id":""},{"evidence_digest":"bad"},{"amount_aud":1},
                       {"kind":"deposit"},{"occurred_at":datetime(2026,1,1)},
                       {"liability_id":"event-2"}):
            with self.subTest(kwargs=kwargs),self.assertRaises((ValueError,TypeError)):
                replace(a,**kwargs)
        with self.assertRaises(ValueError):
            self.replay(event(1,Kind.DEPOSIT,"1",scope=Scope("other",Environment.PAPER)))
        with self.assertRaises(ValueError):
            self.replay(replace(a,occurred_at=NOW-timedelta(seconds=1)))
        with self.assertRaises(ValueError):
            replace(self.opening,baseline_spendable_cash_aud=D("1001"))
        with self.assertRaises(ValueError):
            replace(self.opening,opening_liabilities_known_zero=False)

    def test_empty_and_digest_bound_opening(self):
        report=self.replay()
        self.assertEqual(report.projected_cash_aud,D("1000"))
        self.assertEqual(report.projected_net_cash_aud,D("1000"))
        self.assertEqual(report.journals,())
        self.assertNotEqual(report.evidence_digest,
            replay_cashflow(replace(self.opening,evidence_digest="b"*64),()).evidence_digest)

    def test_immutable_journal_constructor_rejects_unbalanced_evidence(self):
        from ai_quant.paper_cashflow_journal import CashflowJournal, JournalLine
        debit=JournalLine(Account.CASH,D(1),D(0))
        credit=JournalLine(Account.OWNER_CAPITAL,D(0),D(1))
        for args in ((Account.CASH,D(1),D(1)),(Account.CASH,D(0),D(0)),
                     (Account.CASH,D("-1"),D(0)),("cash",D(1),D(0))):
            with self.subTest(args=args),self.assertRaises((ValueError,TypeError)):
                JournalLine(*args)
        valid=CashflowJournal("event",SOURCE,1,(debit,credit))
        for lines in ((debit,),[debit,credit],(credit,debit),(debit,replace(credit,credit_aud=D(2))),
                      (debit,replace(credit,account=Account.CASH))):
            with self.subTest(lines=lines),self.assertRaises(ValueError):
                replace(valid,lines=lines)
        # Dataclasses reject init=False replacements on both interpreters;
        # Python 3.13 raises TypeError rather than Python 3.12 ValueError.
        with self.assertRaises((ValueError,TypeError)):
            replace(self.replay(),admission_ready=True)
        self.assertFalse(self.replay().admission_ready)

    def test_seeded_independent_integer_conservation_and_reordered_replay(self):
        import random
        rng=random.Random(20261228)
        expected_cash=100000
        external=cost=0
        pending={}
        events=[]
        for seq in range(1,1001):
            choice=rng.randrange(7)
            cents=rng.randint(1,1000)
            reference=None
            if choice==0:
                kind=Kind.DEPOSIT; signed=cents; expected_cash+=cents; external+=cents
            elif choice==1:
                kind=Kind.WITHDRAWAL; signed=-cents; expected_cash-=cents; external-=cents
            elif choice in (2,3):
                kind=Kind.FEE_ACCRUAL if choice==2 else Kind.FUNDING_ACCRUAL
                signed=-cents; cost+=cents
                pending[f"event-{seq}"]=(kind,cents)
            elif choice==4 and pending:
                reference=rng.choice(tuple(pending))
                accrual,remaining=pending[reference]
                cents=min(remaining,cents)
                kind=Kind.FEE_SETTLEMENT if accrual is Kind.FEE_ACCRUAL else Kind.FUNDING_SETTLEMENT
                signed=-cents; expected_cash-=cents
                if cents==remaining: del pending[reference]
                else: pending[reference]=(accrual,remaining-cents)
            else:
                kind=Kind.FEE_REBATE if choice==5 else Kind.FUNDING_RECEIPT
                signed=cents; expected_cash+=cents; cost-=cents
            events.append(event(seq,kind,str(D(signed)/100),liability_id=reference))
        ordered=self.replay(*events)
        events.extend(events[::10])
        rng.shuffle(events)
        self.assertEqual(self.replay(*events),ordered)
        self.assertEqual(len(ordered.journals),1000)
        self.assertEqual(ordered.projected_cash_aud,D(expected_cash)/100)
        self.assertEqual(ordered.external_cashflow_aud,D(external)/100)
        self.assertEqual(ordered.net_cost_aud,D(cost)/100)
        self.assertEqual(ordered.projected_net_cash_aud,D(expected_cash-sum(n for _,n in pending.values()))/100)
        self.assertEqual(ordered.projected_net_cash_aud,D(1000)+D(external-cost)/100)

    def test_wrong_types_and_replay_bound(self):
        with self.assertRaises(TypeError):
            replay_cashflow(None,())
        with self.assertRaises(TypeError):
            PinnedCashflow(None,SOURCE)
        with self.assertRaises(ValueError):
            replay_cashflow(self.opening,(None,))
        a=event(1,Kind.DEPOSIT,"1")
        with self.assertRaises(ValueError):
            replace(a,kind=Kind.FEE_SETTLEMENT,amount_aud=D(-1),liability_id=a.event_id)
        with self.assertRaises(ValueError):
            replay_cashflow(self.opening,(pin(a),)*20001)
        with self.assertRaises(ValueError):
            event(1,Kind.DEPOSIT,"123456789012345678901234567890.1")

    def test_journal_sequence_and_running_account_aggregate_bounds(self):
        from ai_quant.paper_cashflow_journal import CashflowJournal, JournalLine
        debit=JournalLine(Account.CASH,D(1),D(0))
        credit=JournalLine(Account.OWNER_CAPITAL,D(0),D(1))
        for sequence in (False,0,10001):
            with self.subTest(sequence=sequence),self.assertRaisesRegex(ValueError,"journal sequence"):
                CashflowJournal("event",SOURCE,sequence,(debit,credit))
        # Ten thousand distinct valid maximal deposits reach the aggregate
        # cap exactly from zero; a positive opening balance makes the last
        # posting exceed it. No fabricated internals or precision changes.
        maximal=(pin(event(seq,Kind.DEPOSIT,"1000000000000")) for seq in range(1,10001))
        with self.assertRaisesRegex(ValueError,"Projected AUD total exceeds supported bounds"):
            replay_cashflow(self.opening,maximal)

    def test_normalized_exact_wire_dedup_and_negative_external_cashflow(self):
        original=event(1,Kind.WITHDRAWAL,"-1001.00")
        equivalent=replace(original,amount_aud=D("-1001.0000000000000000"))
        self.assertEqual(original.digest,equivalent.digest)
        report=self.replay(original,equivalent)
        self.assertEqual(len(report.journals),1)
        self.assertEqual(report.projected_cash_aud,D("-1"))
        self.assertEqual(report.external_cashflow_aud,D("-1001"))
        self.assertEqual(report.net_cost_aud,D(0))
        self.assertTrue(report.projected_deficit)
        self.assertEqual(report.baseline_spendable_cash_aud,D(900))

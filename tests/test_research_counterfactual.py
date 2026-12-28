"""Independent exact synthetic no-trade/counterfactual comparison fixtures."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from random import Random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.market_data import SyntheticStream
from ai_quant.research_counterfactual import (
    CandidateDisposition, ComparisonClaim, CounterfactualDecision,
    CounterfactualEvidence, CounterfactualStatus, compare_no_trade,
)

D=Decimal
T=datetime(2026,1,1,tzinfo=timezone.utc)
S=Scope("fixture",Environment.PAPER)
STREAM=SyntheticStream("counterfactual","synthetic-fixture","TEST/AUD")
PLAN=CounterfactualDecision(S,STREAM,"candidate-1",CandidateDisposition.DECLINED,
    T,T+timedelta(seconds=1),T+timedelta(minutes=1),"a"*64,
    D("3"),D("12"),D("1"),D("40"),None,None)
EVIDENCE=CounterfactualEvidence(S,STREAM,PLAN.sha256,
    PLAN.entry_at,PLAN.horizon_end,PLAN.horizon_end,"b"*64,
    D("0"),D("3"),D("10"),D("11"),D("14"),D("15"),D("1"),D("2"))


def run(plan=PLAN,evidence=EVIDENCE,**changes):
    args=dict(decision=plan,evidence=evidence,expected_decision_sha256=plan.sha256,
        expected_evidence_sha256=evidence.sha256,checked_at=evidence.observed_at,
        claim=ComparisonClaim.DESCRIPTIVE)
    args.update(changes)
    return compare_no_trade(**args)


class CounterfactualTests(unittest.TestCase):
    def test_declined_hypothetical_winner_never_real_win_f71(self):
        report=run()
        self.assertIs(report.status,CounterfactualStatus.DESCRIPTIVE)
        self.assertEqual(report.hypothetical_net_aud,(Fraction(0),Fraction(12)))
        self.assertEqual(report.no_trade_net_aud,Fraction(0))
        self.assertEqual(report.actual_candidate_net_aud,Fraction(0))
        self.assertFalse(report.actual_win)
        self.assertFalse(report.balance_changed)
        self.assertFalse(report.model_promoted)
        self.assertFalse(report.execution_authorized)
        self.assertFalse(report.causal_estimate)
        self.assertFalse(report.selection_overlap_established)
        self.assertEqual(report,run())

    def test_f72_no_causal_or_overlap_claim_even_with_logged_propensity(self):
        plan=replace(PLAN,logged_propensity=D("0.5"),propensity_evidence_sha256="c"*64)
        evidence=replace(EVIDENCE,decision_sha256=plan.sha256)
        report=run(plan,evidence)
        self.assertFalse(report.selection_overlap_established)
        self.assertFalse(report.causal_estimate)
        for claim in (ComparisonClaim.CAUSAL,ComparisonClaim.OFF_POLICY,ComparisonClaim.OVERLAP):
            with self.subTest(claim=claim),self.assertRaises(ValueError):
                run(plan,evidence,claim=claim)

    def test_scope_pins_and_time_abstain(self):
        for evidence in (replace(EVIDENCE,scope=Scope("other",Environment.PAPER)),
                         replace(EVIDENCE,stream=replace(STREAM,dataset_id="other")),
                         replace(EVIDENCE,decision_sha256="f"*64),
                         replace(EVIDENCE,entry_at=PLAN.entry_at+timedelta(seconds=1)),
                         replace(EVIDENCE,horizon_end=PLAN.horizon_end+timedelta(seconds=1),
                                 observed_at=PLAN.horizon_end+timedelta(seconds=1))):
            with self.subTest(evidence=evidence):
                report=run(evidence=evidence)
                self.assertIs(report.status,CounterfactualStatus.ABSTAIN)
                self.assertIsNone(report.hypothetical_net_aud)
        for changes in ({"expected_decision_sha256":"f"*64},{"expected_evidence_sha256":"f"*64},
                        {"checked_at":PLAN.horizon_end-timedelta(microseconds=1)}):
            with self.subTest(changes=changes):
                self.assertIs(run(**changes).status,CounterfactualStatus.ABSTAIN)

    def test_declared_entry_cost_and_capital_limits(self):
        for evidence in (replace(EVIDENCE,entry_high_aud=D("13")),
                         replace(EVIDENCE,cost_low_aud_per_base=D("0.9")),
                         replace(EVIDENCE,fill_high_base=D("4")),
                         replace(EVIDENCE,cost_high_aud_per_base=D("3"))):
            with self.subTest(evidence=evidence):
                self.assertIs(run(evidence=evidence).status,CounterfactualStatus.ABSTAIN)
        no_fill=replace(EVIDENCE,fill_high_base=D("0"))
        self.assertEqual(run(evidence=no_fill).hypothetical_net_aud,(Fraction(0),Fraction(0)))
        loser=replace(EVIDENCE,exit_low_aud=D("5"),exit_high_aud=D("6"))
        self.assertEqual(run(evidence=loser).hypothetical_net_aud,(Fraction(-24),Fraction(0)))

    def test_exact_seeded_cartesian_endpoint_oracle(self):
        rng=Random(20261228)
        plan=replace(PLAN,capital_aud=D("100"),max_entry_aud=D("12"),cost_floor_aud_per_base=D("0"))
        for i in range(300):
            q=sorted(rng.randrange(0,301) for _ in range(2))
            entry=sorted(rng.randrange(1,1201) for _ in range(2))
            exit_=sorted(rng.randrange(1,2001) for _ in range(2))
            cost=sorted(rng.randrange(0,201) for _ in range(2))
            def dec(v):
                return D(f"{v//100}.{v%100:02}")
            evidence=replace(EVIDENCE,decision_sha256=plan.sha256,
                fill_low_base=dec(q[0]),fill_high_base=dec(q[1]),
                entry_low_aud=dec(entry[0]),entry_high_aud=dec(entry[1]),
                exit_low_aud=dec(exit_[0]),exit_high_aud=dec(exit_[1]),
                cost_low_aud_per_base=dec(cost[0]),cost_high_aud_per_base=dec(cost[1]))
            corners=[Fraction(a*(c-b-d),10000) for a in q for b in entry for c in exit_ for d in cost]
            with self.subTest(i=i),localcontext() as ctx:
                ctx.prec=2
                report=run(plan,evidence)
                self.assertEqual(report.hypothetical_net_aud,(min(corners),max(corners)))

    def test_invalid_inputs_fail_before_comparison(self):
        for changes in ({"scope":Scope("fixture",Environment.DEMO)},
                        {"stream":replace(STREAM,instrument="TEST/USD")},
                        {"entry_at":T},{"horizon_end":T+timedelta(days=8)},
                        {"logged_propensity":D("0.5")},{"capital_aud":D("NaN")}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(PLAN,**changes)
        for changes in ({"fill_low_base":D("4")},{"entry_low_aud":D("0")},
                        {"exit_high_aud":D("1")},{"observed_at":T},
                        {"source_sha256":"bad"},{"cost_low_aud_per_base":D("0.123456789")}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(EVIDENCE,**changes)

    def test_missing_evidence_and_missed_candidate_are_explicit(self):
        from ai_quant.research_counterfactual import CounterfactualReason
        plan=replace(PLAN,disposition=CandidateDisposition.MISSED)
        evidence=replace(EVIDENCE,decision_sha256=plan.sha256)
        report=run(plan,evidence)
        self.assertTrue(report.hypothetical_only)
        self.assertTrue(report.selection_bias_unresolved)
        self.assertEqual(report.hypothetical_fill_base,(D("0"),D("3")))
        self.assertEqual(report.sha256,run(plan,evidence).sha256)
        missing=compare_no_trade(decision=plan,evidence=None,expected_decision_sha256=plan.sha256,
            expected_evidence_sha256=None,checked_at=plan.horizon_end,claim=ComparisonClaim.DESCRIPTIVE)
        self.assertEqual(missing.reasons,(CounterfactualReason.MISSING,))
        self.assertIsNone(missing.hypothetical_fill_base)
        self.assertIsNone(missing.hypothetical_net_aud)
        self.assertFalse(missing.actual_win)
        self.assertNotEqual(run(expected_decision_sha256="f"*64).sha256,
                            run(expected_decision_sha256="e"*64).sha256)

    def test_propensity_bounds_typed_context_and_digest(self):
        for changes in ({"candidate_id":""},{"disposition":"missed"},
                        {"logged_propensity":D("1.1"),"propensity_evidence_sha256":"c"*64},
                        {"logged_propensity":D("0"),"propensity_evidence_sha256":"bad"}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(PLAN,**changes)
        with self.assertRaises(TypeError):
            run(decision=None)
        with self.assertRaises(ValueError):
            run(expected_evidence_sha256="bad")

    def test_post_decision_fixture_evidence_not_reused_as_decision_material(self):
        from ai_quant.research_counterfactual import CounterfactualReason
        reused=replace(EVIDENCE,source_sha256=PLAN.decision_evidence_sha256)
        result=run(evidence=reused)
        self.assertIs(result.status,CounterfactualStatus.ABSTAIN)
        self.assertIn(CounterfactualReason.EVIDENCE_REUSED,result.reasons)

    def test_independent_propensity_and_postdecision_evidence_cannot_reuse_pins(self):
        from ai_quant.research_counterfactual import CounterfactualReason
        with self.assertRaises(ValueError):
            replace(PLAN,logged_propensity=D("0.5"),
                    propensity_evidence_sha256=PLAN.decision_evidence_sha256)
        plan=replace(PLAN,logged_propensity=D("0.5"),propensity_evidence_sha256="c"*64)
        reused=replace(EVIDENCE,decision_sha256=plan.sha256,source_sha256=plan.propensity_evidence_sha256)
        report=run(plan,reused)
        self.assertIs(report.status,CounterfactualStatus.ABSTAIN)
        self.assertIn(CounterfactualReason.EVIDENCE_REUSED,report.reasons)

    def test_predecision_or_invalid_pins_never_claim_actual_contribution(self):
        from ai_quant.research_counterfactual import CounterfactualReason
        report=compare_no_trade(decision=PLAN,evidence=None,expected_decision_sha256=PLAN.sha256,
            expected_evidence_sha256=None,checked_at=PLAN.decision_at-timedelta(microseconds=1),
            claim=ComparisonClaim.DESCRIPTIVE)
        self.assertIn(CounterfactualReason.NOT_AVAILABLE,report.reasons)
        self.assertIsNone(report.actual_candidate_net_aud)
        self.assertIsNone(report.actual_win)
        self.assertEqual(report.no_trade_net_aud,Fraction(0))
        for result in (run(expected_decision_sha256="f"*64),
                       run(expected_evidence_sha256="e"*64)):
            self.assertIsNone(result.actual_candidate_net_aud)
            self.assertIsNone(result.actual_win)
            self.assertFalse(result.balance_changed)

    def test_completed_horizon_still_requires_observation_availability(self):
        from ai_quant.research_counterfactual import CounterfactualReason
        delayed=replace(EVIDENCE,observed_at=PLAN.horizon_end+timedelta(seconds=2))
        report=run(evidence=delayed,checked_at=PLAN.horizon_end)
        self.assertEqual(report.reasons,(CounterfactualReason.NOT_AVAILABLE,))
        self.assertIsNone(report.hypothetical_net_aud)
        self.assertEqual(report.actual_candidate_net_aud,Fraction(0))
        self.assertFalse(report.actual_win)
        self.assertEqual(run(evidence=delayed).hypothetical_net_aud,(Fraction(0),Fraction(12)))
        self.assertNotEqual(report.sha256,run(evidence=delayed).sha256)

"""Independent synthetic feasibility and Pareto oracles F65/F66."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_optimizer import (
    CandidateSpec, CandidateSamples, CandidateEvidence, OptimizationPlan,
    OptimizationStatus, OptimizationReason, RiskEvidence, RiskStatus,
    SampleOutcome, UncertaintyEvidence, optimize,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
OBS = T + timedelta(seconds=1)
NOW = T + timedelta(seconds=2)
IDS = tuple(f"sample-{i}" for i in range(20))
STRATEGIES = tuple(CandidateSpec(name, f"{i+1:064x}") for i, name in enumerate(("a","b","c")))


def plan(specs=STRATEGIES, **changes):
    values = dict(scope=Scope("fixture-optimizer", Environment.HISTORICAL),
                  dataset_sha256="a"*64, split_sha256="b"*64, protocol_sha256="c"*64,
                  cost_policy_sha256="d"*64, risk_policy_sha256="e"*64,
                  uncertainty_method_sha256="f"*64, sample_ids=IDS, candidates=specs,
                  registered_at=T, min_filled=10, min_effective_support=10,
                  min_lower_expectancy_aud=D("0.01"), max_mean_cost_aud=D("2"),
                  max_worst_loss_aud=D("20"), max_planned_risk_aud=D("10"),
                  max_notional_aud=D("100"))
    return OptimizationPlan(**(values | changes))


def candidate(p, name, gross, *, cost="1", risk="2", notional="20",
              lower="0.1", support=20, risk_status=RiskStatus.SUPPORTED, filled=None):
    spec = next(spec for spec in p.candidates if spec.candidate_id == name)
    rows = tuple(SampleOutcome(i, True if filled is None else flag, D(g), D(cost) if flag else D(0),
                               D(risk), D(notional))
                 for i, g, flag in zip(p.sample_ids, gross, filled or (True,)*len(gross), strict=True))
    samples = CandidateSamples(spec.candidate_id, spec.strategy_sha256, p.sha256,
                               rows, OBS, "1"*64)
    risk_evidence = RiskEvidence(samples.sha256, p.risk_policy_sha256, risk_status, "2"*64, OBS)
    uncertainty = (None if lower is None else
                   UncertaintyEvidence(samples.sha256, p.uncertainty_method_sha256,
                                       support, D(lower), "3"*64, OBS))
    return CandidateEvidence(samples, risk_evidence, uncertainty)


def evaluate(p, candidates, **kwargs):
    return optimize(p, tuple(candidates), **(dict(expected_plan_sha256=p.sha256,
        expected_candidate_digests=tuple((c.samples.candidate_id, c.sha256) for c in candidates),
        now=NOW) | kwargs))


class OptimizerTests(unittest.TestCase):
    def test_f65_win_rate_never_overrides_net_expectancy_or_mandate(self):
        p = plan()
        a = candidate(p, "a", ["2"]*18+["-10"]*2, lower="-1")
        b = candidate(p, "b", ["8"]*9+["-2"]*11, lower="1")
        c = candidate(p, "c", ["8"]*9+["-2"]*11, lower="1", risk_status=RiskStatus.DENIED)
        receipt = evaluate(p, (c,b,a))
        rows = {row.candidate_id: row for row in receipt.assessments}
        self.assertEqual(rows["a"].conditional_win_rate, Fraction(9,10))
        self.assertEqual(rows["a"].net_expectancy_aud, Fraction(-1,5))
        self.assertIn(OptimizationReason.NONPOSITIVE_EXPECTANCY, rows["a"].reasons)
        self.assertEqual(rows["b"].conditional_win_rate, Fraction(9,20))
        self.assertEqual(rows["b"].net_expectancy_aud, Fraction(3,2))
        self.assertEqual(rows["b"].status, OptimizationStatus.FEASIBLE)
        self.assertIn(OptimizationReason.RISK_DENIED, rows["c"].reasons)
        self.assertEqual(receipt.fronts, (("b",),))
        self.assertFalse(receipt.actionable)
        self.assertFalse(receipt.model_promoted)

    def test_f66_gross_gain_cannot_hide_cost_tail_and_planned_risk(self):
        p = plan()
        a = candidate(p, "a", ["100"]*19+["-30"], cost="3", risk="11", notional="101")
        b = candidate(p, "b", ["5"]*20, lower="2")
        c = candidate(p, "c", ["5"]*20, lower=None)
        receipt = evaluate(p, (a,b,c))
        rows = {row.candidate_id: row for row in receipt.assessments}
        self.assertGreater(rows["a"].gross_expectancy_aud, rows["b"].gross_expectancy_aud)
        self.assertEqual(rows["a"].status, OptimizationStatus.INFEASIBLE)
        self.assertEqual(set(rows["a"].reasons), {OptimizationReason.COST_LIMIT, OptimizationReason.TAIL_LIMIT,
            OptimizationReason.PLANNED_RISK_LIMIT, OptimizationReason.NOTIONAL_LIMIT})
        self.assertEqual(rows["c"].status, OptimizationStatus.ABSTAIN)
        self.assertEqual(receipt.fronts, (("b",),))

    def test_pareto_tradeoffs_ties_dominance_are_deterministic(self):
        p = plan()
        a = candidate(p, "a", ["6"]*20, cost="1", risk="5", lower="3")
        b = candidate(p, "b", ["4"]*20, cost="0.5", risk="2", lower="2")
        c = candidate(p, "c", ["4"]*20, cost="1", risk="5", lower="1")
        result = evaluate(p, (b,c,a))
        self.assertEqual(result.fronts, (("a","b"),("c",)))
        self.assertEqual(result, evaluate(p, (a,b,c)))
        tied = candidate(p, "c", ["6"]*20, cost="1", risk="5", lower="3")
        self.assertEqual(evaluate(p, (a,b,tied)).fronts, (("a","b","c"),))
        with localcontext() as ctx:
            ctx.prec = 2
            self.assertEqual(evaluate(p,(a,b,c)), result)

    def test_uncertain_support_and_no_fills_never_enter_front(self):
        p = plan()
        a = candidate(p,"a",["8"]*20,lower="1",support=9)
        b = candidate(p,"b",["8"]*20,lower="0",risk_status=RiskStatus.UNKNOWN)
        c = candidate(p,"c",["0"]*20,lower=None,filled=(False,)*20)
        result=evaluate(p,(a,b,c))
        rows={row.candidate_id:row for row in result.assessments}
        self.assertIn(OptimizationReason.INSUFFICIENT_EFFECTIVE_SUPPORT, rows["a"].reasons)
        self.assertIn(OptimizationReason.RISK_UNCERTAIN, rows["b"].reasons)
        self.assertIn(OptimizationReason.INSUFFICIENT_FILLED_SUPPORT, rows["c"].reasons)
        self.assertIsNone(rows["c"].conditional_win_rate)
        self.assertEqual(result.fronts, ())

    def test_evidence_pins_order_cutoff_and_complete_declared_universe(self):
        p = plan()
        a,b,c = [candidate(p,n,["5"]*20,lower="2") for n in ("a","b","c")]
        for changed in (
            replace(a.samples, plan_sha256="f"*64),
            replace(a.samples, strategy_sha256="f"*64),
            replace(a.samples, outcomes=tuple(reversed(a.samples.outcomes))),
            replace(a.samples, observed_at=NOW+timedelta(seconds=1)),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                evaluate(p,(replace(a,samples=changed),b,c))
        for changes in (
            dict(expected_plan_sha256="0"*64),
            dict(expected_candidate_digests=(("a","0"*64),("b",b.sha256),("c",c.sha256))),
        ):
            with self.assertRaises(ValueError):
                evaluate(p,(a,b,c),**changes)
        for candidates in ((a,b),(a,b,b)):
            with self.assertRaises(ValueError):
                evaluate(p,candidates)
        changed = replace(a, uncertainty=replace(a.uncertainty, source_sha256="4"*64))
        self.assertNotEqual(changed.sha256,a.sha256)
        self.assertNotEqual(evaluate(p,(changed,b,c)).sha256,evaluate(p,(a,b,c)).sha256)

    def test_invalid_numeric_contracts_fail_closed(self):
        p=plan()
        for changes in (dict(gross_pnl_aud=1.0),dict(cost_aud=D("-1")),dict(gross_pnl_aud=D("NaN")),
                        dict(gross_pnl_aud=D("-0")),dict(filled=False)):
            with self.assertRaises((TypeError,ValueError)):
                replace(SampleOutcome(IDS[0],True,D("1"),D("0"),D("1"),D("1")),**changes)
        for changes in (dict(min_filled=True),dict(max_worst_loss_aud=D("NaN")),
                        dict(scope=Scope("fixture-optimizer",Environment.DEMO)),
                        dict(sample_ids=(IDS[0],IDS[0])),dict(min_lower_expectancy_aud=D("0"))):
            with self.assertRaises((TypeError,ValueError)):
                replace(p,**changes)

    def test_risk_and_uncertainty_receipts_bind_exact_sample_policy_and_time(self):
        p = plan()
        a,b,c = [candidate(p,n,["5"]*20,lower="2") for n in ("a","b","c")]
        for changed in (
            replace(a,risk=replace(a.risk,samples_sha256="0"*64)),
            replace(a,risk=replace(a.risk,risk_policy_sha256="0"*64)),
            replace(a,risk=replace(a.risk,observed_at=T)),
            replace(a,risk=replace(a.risk,observed_at=NOW+timedelta(seconds=1))),
            replace(a,uncertainty=replace(a.uncertainty,samples_sha256="0"*64)),
            replace(a,uncertainty=replace(a.uncertainty,method_sha256="0"*64)),
            replace(a,uncertainty=replace(a.uncertainty,observed_at=T)),
            replace(a,uncertainty=replace(a.uncertainty,observed_at=NOW+timedelta(seconds=1))),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                evaluate(p,(changed,b,c))
        for changed in (
            replace(a.uncertainty,lower_net_expectancy_aud=D("4.01")),
            replace(a.uncertainty,effective_support=21),
        ):
            row=evaluate(p,(replace(a,uncertainty=changed),b,c)).assessments[0]
            self.assertEqual(row.status,OptimizationStatus.ABSTAIN)
            self.assertIn(OptimizationReason.INCONSISTENT_UNCERTAINTY,row.reasons)
        changed=replace(a,risk=replace(a.risk,source_sha256="4"*64))
        self.assertNotEqual(evaluate(p,(changed,b,c)).sha256,evaluate(p,(a,b,c)).sha256)

    def test_exact_boundaries_and_no_fill_costs_are_included(self):
        p=plan()
        a=candidate(p,"a",["4"]*20,cost="2",risk="10",notional="100",lower="0.01",support=10)
        b=candidate(p,"b",["4"]*20,cost="2.00000001",lower="0.01")
        c=candidate(p,"c",["4"]*10+["0"]*10,filled=(True,)*10+(False,)*10,lower="0.1")
        # Explicitly supplied no-fill costs affect expectancy; they are not
        # silently discarded merely because no positive gross P&L exists.
        samples=replace(c.samples,outcomes=tuple(replace(row,cost_aud=D("1"))
                                                for row in c.samples.outcomes))
        c=replace(c,samples=samples,risk=replace(c.risk,samples_sha256=samples.sha256),
                  uncertainty=replace(c.uncertainty,samples_sha256=samples.sha256))
        rows={row.candidate_id:row for row in evaluate(p,(a,b,c)).assessments}
        self.assertEqual(rows["a"].status,OptimizationStatus.FEASIBLE)
        self.assertIn(OptimizationReason.COST_LIMIT,rows["b"].reasons)
        self.assertEqual(rows["c"].net_expectancy_aud,Fraction(1))
        self.assertEqual(rows["c"].conditional_win_rate,Fraction(1))
        with self.assertRaisesRegex(ValueError,"positive notional"):
            SampleOutcome("sample",True,D("1"),D("0"),D("0"),D("0"))

    def test_seeded_independent_nondominated_front_oracle(self):
        rng=random.Random(8612)
        specs=tuple(CandidateSpec(f"candidate-{i}",f"{i+1:064x}") for i in range(16))
        p=plan(specs)
        candidates=[]
        vector={}
        for spec in specs:
            gross,cost,risk,notional=rng.randint(5,12),rng.randint(0,2),rng.randint(1,10),rng.randint(10,100)
            lower=rng.randint(1,gross-cost)
            candidates.append(candidate(p,spec.candidate_id,[str(gross)]*20,cost=str(cost),
                                        risk=str(risk),notional=str(notional),lower=str(lower)))
            vector[spec.candidate_id]=(lower,gross-cost,-cost,0,-risk,-notional)
        expected=[]
        while vector:
            # Independent strict-dominance oracle based on sign counts.
            front=[]
            for name, values in vector.items():
                if not any(min(a-b for a,b in zip(other,values))>=0
                           and max(a-b for a,b in zip(other,values))>0
                           for other in vector.values()):
                    front.append(name)
            expected.append(tuple(sorted(front)))
            for name in front:
                del vector[name]
        rng.shuffle(candidates)
        self.assertEqual(evaluate(p,candidates).fronts,tuple(expected))

    def test_bounded_declaration_and_typed_independent_evidence(self):
        p=plan()
        a,b,c=[candidate(p,n,["5"]*20,lower="2") for n in ("a","b","c")]
        for changes, diagnostic in (
            (dict(sample_ids=()),"bounded ordered samples"),
            (dict(sample_ids=tuple(f"s{i}" for i in range(513))),"bounded ordered samples"),
            (dict(candidates=()),"candidate declaration"),
            (dict(candidates=tuple(CandidateSpec(f"c{i}",f"{i+1:064x}") for i in range(65))),
             "candidate declaration"),
            (dict(candidates=(p.candidates[0],p.candidates[0])),"Duplicate declared candidate"),
            (dict(candidates=(p.candidates[0],replace(p.candidates[1],strategy_sha256=p.candidates[0].strategy_sha256))),
             "Duplicate declared strategy"),
            (dict(dataset_sha256="bad"),"lowercase SHA-256"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,diagnostic):
                replace(p,**changes)
        with self.assertRaisesRegex(ValueError,"synthetic identity"):
            CandidateSpec("unsafe id","a"*64)
        with self.assertRaisesRegex(TypeError,"Explicit fill"):
            replace(a.samples.outcomes[0],filled=1)
        with self.assertRaisesRegex(ValueError,"immutable synthetic sample outcomes"):
            replace(a.samples,outcomes=list(a.samples.outcomes))
        with self.assertRaisesRegex(ValueError,"Duplicate outcome"):
            replace(a.samples,outcomes=(a.samples.outcomes[0],)*2)
        with self.assertRaisesRegex(TypeError,"risk evidence status"):
            replace(a.risk,status="supported")
        with self.assertRaisesRegex(TypeError,"independent risk evidence"):
            replace(a,risk=None)
        with self.assertRaisesRegex(TypeError,"typed uncertainty evidence"):
            replace(a,uncertainty="unknown")
        with self.assertRaisesRegex(TypeError,"Validated synthetic optimization plan"):
            optimize(None,(a,b,c),expected_plan_sha256=p.sha256,expected_candidate_digests=(),now=NOW)
        with self.assertRaisesRegex(ValueError,"follow plan registration"):
            evaluate(p,(a,b,c),now=T)
        for pins, diagnostic in (
            ((),"candidate evidence pins"),
            ((("a",),("b",b.sha256),("c",c.sha256)),"bind identity and SHA-256"),
            ((("z",a.sha256),("b",b.sha256),("c",c.sha256)),"universe differs"),
        ):
            with self.subTest(pins=pins), self.assertRaisesRegex(ValueError,diagnostic):
                evaluate(p,(a,b,c),expected_candidate_digests=pins)

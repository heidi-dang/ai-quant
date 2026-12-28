"""Scoped synthetic routing checks, independent from order or model authority."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Scope, Environment
from ai_quant.research_drift import assess_drift
from ai_quant.research_model_registry import rights_binding_digest
from ai_quant.research_regimes import Regime, classify_regime
from ai_quant.source_policy import VerificationStatus
from ai_quant.research_regime_adaptation import (
    AdaptationPlan, AdaptationReason, AdaptationStatus, route_adaptation,
)
from tests.test_research_drift import T, material
from tests.test_research_indicators import STREAM, CONFIG, evidence
from tests.test_research_regimes import REGIME_CONFIG
from tests.test_strategy_contract import SPEC

D = Decimal


def fixture(closes=(10,12,14,16,18), outcomes=(True,False,True,False),
            probabilities=("0.5",)*4, costs=("1",)*4, missing=()):
    drift, reference, current, rights=material(current_outcomes=outcomes,
        probabilities=probabilities,costs=costs)
    bars,replay=evidence(closes,start=T+timedelta(seconds=60),missing=missing)
    reference=replace(reference,stream=STREAM)
    offset=bars.start-current.start
    def shift(row):
        return replace(row,decision_at=row.decision_at+offset,
            feature_observed_at=row.feature_observed_at+offset,
            label_due_at=row.label_due_at+offset,
            outcome_observed_at=None if row.outcome_observed_at is None else row.outcome_observed_at+offset)
    current=replace(current,stream=STREAM,start=bars.start,end=bars.end,
                    cutoff=bars.as_of,observations=tuple(shift(row) for row in current.observations))
    scope=replace(drift.rights_requests[0].scope,source_id="fixture-"+STREAM.dataset_id,
                  venue_entity="fixture-"+STREAM.venue)
    requests=tuple(replace(r,scope=scope) for r in drift.rights_requests)
    rights=tuple(replace(r,scope=scope) for r in rights)
    drift=replace(drift,stream=STREAM,reference_sha256=reference.sha256,rights_requests=requests,
                  rights_sha256=rights_binding_digest(requests,rights),
                  current_start=current.start,current_end=current.end)
    strategy=replace(SPEC,scope=drift.scope,venue="fixture-"+STREAM.venue,base="TEST",
                     dataset_sha256=reference.dataset_sha256)
    plan=AdaptationPlan("AU",strategy,drift,CONFIG,REGIME_CONFIG,
        frozenset({Regime.TREND_UP}),3,T+timedelta(seconds=13),bars.interval)
    return plan,reference,current,rights,bars,replay


def evaluate(data=None,**changes):
    plan,reference,current,rights,bars,replay=fixture() if data is None else data
    now=current.cutoff
    regime=classify_regime(bars,replay,plan.indicator_config,plan.regime_config,decision_at=now)
    drift=assess_drift(plan=plan.drift_plan,reference=reference,current=current,
        current_rights=rights,expected_plan_sha256=plan.drift_plan.sha256,
        expected_current_sha256=current.sha256,now=now)
    args=dict(plan=plan,reference=reference,current=current,current_rights=rights,
        series=bars,replay=replay,expected_plan_sha256=plan.sha256,expected_current_sha256=current.sha256,
        expected_regime_sha256=regime.provenance_sha256,expected_drift_sha256=drift.evidence_sha256,
        now=now)
    args.update(changes)
    return route_adaptation(**args)


class AdaptationTests(unittest.TestCase):
    def test_clear_compatible_route_is_only_research_review(self):
        result=evaluate()
        self.assertIs(result.status,AdaptationStatus.RESEARCH_REVIEW)
        self.assertEqual(result.region,"AU")
        self.assertEqual(result.regime,Regime.TREND_UP)
        self.assertEqual(result.current_mature_count,4)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.retraining_authorized)
        self.assertFalse(result.risk_expanded)
        self.assertFalse(result.execution_authorized)
        with localcontext() as ctx:
            ctx.prec=2
            self.assertEqual(result,evaluate())
            self.assertEqual(result.sha256,evaluate().sha256)

    def test_outcome_drift_suspends_only_exact_scope_f68(self):
        data=fixture(outcomes=(False,False,False,False),probabilities=("0.9",)*4)
        result=evaluate(data)
        self.assertIs(result.status,AdaptationStatus.SUSPENDED)
        self.assertIn(AdaptationReason.DRIFT_SEVERE,result.reasons)
        self.assertEqual(result.scope,data[0].drift_plan.scope)
        self.assertEqual(result.model_sha256,data[0].drift_plan.model_sha256)
        self.assertEqual(result.strategy_sha256,data[0].strategy.sha256)
        self.assertFalse(result.risk_expanded)
        self.assertFalse(result.retraining_authorized)
        self.assertIs(evaluate(data,series=None,replay=None,
            expected_regime_sha256=None).status,AdaptationStatus.SUSPENDED)

    def test_pending_labels_do_not_establish_mature_support_f69(self):
        data=fixture(outcomes=(True,None,None,None),costs=("1",None,None,None))
        result=evaluate(data)
        self.assertIs(result.status,AdaptationStatus.ABSTAIN)
        self.assertEqual(result.current_mature_count,1)
        self.assertIn(AdaptationReason.MATURE_SUPPORT,result.reasons)
        self.assertIn(AdaptationReason.DRIFT_UNQUALIFIED,result.reasons)
        self.assertFalse(result.model_promoted)
        data=fixture(outcomes=(True,False,None,None),costs=("1","1",None,None))
        self.assertIn(AdaptationReason.MATURE_SUPPORT,evaluate(data).reasons)

    def test_regime_incompatible_or_missing_is_not_adopted(self):
        down=evaluate(fixture(closes=(18,16,14,12,10)))
        self.assertIs(down.status,AdaptationStatus.ABSTAIN)
        self.assertEqual(down.regime,Regime.TREND_DOWN)
        self.assertIn(AdaptationReason.REGIME_INCOMPATIBLE,down.reasons)
        missing=evaluate(fixture(missing=(2,)))
        self.assertIn(AdaptationReason.REGIME_UNQUALIFIED,missing.reasons)
        self.assertIs(missing.status,AdaptationStatus.ABSTAIN)
        self.assertIn(AdaptationReason.REGIME_UNQUALIFIED,
            evaluate(series=None,replay=None,expected_regime_sha256=None).reasons)

    def test_changed_pins_scope_and_cutoff_never_route(self):
        plan,reference,current,rights,bars,replay=fixture()
        for changes in ({"expected_plan_sha256":"f"*64},{"expected_current_sha256":"f"*64},
                        {"expected_drift_sha256":"f"*64},{"expected_regime_sha256":"f"*64},
                        {"reference":replace(reference,dataset_sha256="f"*64)},
                        {"current":replace(current,scope=Scope("other",Environment.HISTORICAL))},
                        {"series":replace(bars,start=bars.start+timedelta(seconds=1))},
                        {"now":current.cutoff-timedelta(microseconds=1)}):
            with self.subTest(changes=changes):
                self.assertIs(evaluate(**changes).status,AdaptationStatus.ABSTAIN)
        forged=replace(bars,bars=(replace(bars.bars[0],close=D("999")),*bars.bars[1:]))
        self.assertIn(AdaptationReason.REGIME_UNQUALIFIED,evaluate(series=forged).reasons)

    def test_revoked_rights_and_strategy_expiry_abstain(self):
        plan,reference,current,rights,bars,replay=fixture()
        revoked=(replace(rights[0],status=VerificationStatus.REVOKED),rights[1])
        result=evaluate((plan,reference,current,revoked,bars,replay))
        self.assertIn(AdaptationReason.DRIFT_UNQUALIFIED,result.reasons)
        self.assertIs(result.status,AdaptationStatus.ABSTAIN)
        expired=replace(plan,strategy=replace(plan.strategy,expires_at=current.cutoff))
        result=evaluate((expired,reference,current,rights,bars,replay))
        self.assertIn(AdaptationReason.STRATEGY_EXPIRED,result.reasons)
        self.assertIs(result.status,AdaptationStatus.ABSTAIN)

    def test_plan_region_and_support_cannot_relax_scope(self):
        plan,*_=fixture()
        for changes in ({"region":"NZ"},{"strategy":replace(plan.strategy,scope=Scope("other",Environment.HISTORICAL))},
                        {"strategy":replace(plan.strategy,venue="fixture-other")},
                        {"compatible_regimes":frozenset({Regime.ABSTAIN})},
                        {"compatible_regimes":set({Regime.TREND_UP})},
                        {"min_mature_support":1},{"registered_at":plan.drift_plan.current_start}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(plan,**changes)

    def test_exact_f69_fifty_pending_labels_do_not_count(self):
        plan,reference,current,rights,bars,replay=fixture()
        first,second,*_=current.observations
        pending=tuple(replace(first,sample_id=f"pending-{i}",decision_at=current.start+timedelta(seconds=2,microseconds=i),
            feature_observed_at=current.start+timedelta(seconds=2,microseconds=i),
            features=(D("1") if i<24 else D("3"),),
            label_due_at=current.cutoff+timedelta(seconds=1),outcome=None,
            outcome_observed_at=None,cost_aud=None) for i in range(50))
        current=replace(current,observations=(first,second,*pending))
        result=evaluate((plan,reference,current,rights,bars,replay))
        self.assertIs(result.status,AdaptationStatus.ABSTAIN)
        self.assertEqual(result.current_mature_count,2)
        self.assertIn(AdaptationReason.MATURE_SUPPORT,result.reasons)
        self.assertIn(AdaptationReason.DRIFT_UNQUALIFIED,result.reasons)

    def test_invalid_context_and_digest_formats(self):
        plan,*_=fixture()
        with self.assertRaises(TypeError):
            replace(plan,indicator_config=None)
        with self.assertRaises(TypeError):
            evaluate(plan=None)
        with self.assertRaises(ValueError):
            evaluate(expected_plan_sha256="bad")
        with self.assertRaises(ValueError):
            evaluate(expected_regime_sha256="bad")
        result=evaluate(expected_regime_sha256=None)
        self.assertIs(result.status,AdaptationStatus.ABSTAIN)
        self.assertIsNone(result.regime)
        self.assertNotEqual(result.sha256,evaluate().sha256)

    def test_regional_scope_review_is_independent_of_other_model_drift(self):
        from ai_quant.research_drift import DriftReason
        affected=fixture(outcomes=(False,False,False,False),probabilities=("0.9",)*4)
        suspension=evaluate(affected)
        self.assertIn(DriftReason.BRIER_DETERIORATION,suspension.drift_reasons)
        self.assertIn(DriftReason.CALIBRATION_BIAS,suspension.drift_reasons)
        plan,reference,current,rights,bars,replay=fixture()
        other=Scope("separate",Environment.HISTORICAL)
        reference=replace(reference,scope=other,model_sha256="f"*64)
        current=replace(current,scope=other,model_sha256="f"*64)
        requests=tuple(replace(row,scope=replace(row.scope,jurisdiction="NZ"))
                       for row in plan.drift_plan.rights_requests)
        rights=tuple(replace(row,scope=replace(row.scope,jurisdiction="NZ")) for row in rights)
        drift=replace(plan.drift_plan,scope=other,model_sha256="f"*64,
            reference_sha256=reference.sha256,rights_requests=requests,
            rights_sha256=rights_binding_digest(requests,rights))
        plan=replace(plan,region="NZ",drift_plan=drift,strategy=replace(plan.strategy,scope=other))
        independent=evaluate((plan,reference,current,rights,bars,replay))
        self.assertIs(independent.status,AdaptationStatus.RESEARCH_REVIEW)
        self.assertNotEqual(independent.scope,suspension.scope)
        self.assertNotEqual(independent.model_sha256,suspension.model_sha256)
        self.assertNotEqual(independent.region,suspension.region)
        self.assertNotEqual(independent.sha256,suspension.sha256)
        self.assertIs(evaluate(affected,expected_drift_sha256="f"*64).status,AdaptationStatus.ABSTAIN)

    def test_same_replay_different_bar_interval_cannot_change_predeclared_route(self):
        from ai_quant.paper_bars import aggregate_bars

        plan, reference, current, rights, bars, replay = fixture(closes=(10,10,20,10,20))
        original = evaluate((plan,reference,current,rights,bars,replay))
        self.assertIs(original.status, AdaptationStatus.ABSTAIN)
        self.assertIs(original.regime, Regime.HIGH_VOLATILITY)
        changed = aggregate_bars(replay, start=current.start, end=current.end,
                                 interval=timedelta(seconds=5))
        # The same verified records yield a compatible trend label when
        # reaggregated after observation. Repinning this result must not repair
        # an interval mismatch against the previously registered plan.
        alternative = classify_regime(changed,replay,plan.indicator_config,
                                      plan.regime_config,decision_at=current.cutoff)
        self.assertIs(alternative.regime, Regime.TREND_UP)
        result = evaluate((plan,reference,current,rights,changed,replay))
        self.assertIs(result.status, AdaptationStatus.ABSTAIN)
        self.assertIn(AdaptationReason.REGIME_UNQUALIFIED, result.reasons)

    def test_interval_pin_and_exact_bounds(self):
        plan, reference, current, rights, bars, replay = fixture()
        from ai_quant.paper_bars import aggregate_bars

        for invalid in (True, 10, timedelta(0), timedelta(microseconds=-1),
                        timedelta(days=32), timedelta(seconds=7),
                        timedelta(microseconds=1)):
            with self.subTest(interval=invalid), self.assertRaises(ValueError):
                replace(plan, bar_interval=invalid)
        # 50 seconds / 500 microseconds = the exact maximum 100000 bars.
        boundary = replace(plan, bar_interval=timedelta(microseconds=500))
        self.assertNotEqual(boundary.sha256, plan.sha256)
        with self.assertRaises(ValueError):
            # Exact divisor below the supported count boundary.
            replace(plan, bar_interval=timedelta(microseconds=400))
        new_plan = replace(plan, bar_interval=timedelta(seconds=5))
        self.assertNotEqual(new_plan.sha256, plan.sha256)
        matching = aggregate_bars(replay, start=current.start, end=current.end,
                                  interval=new_plan.bar_interval)
        self.assertIs(evaluate((new_plan,reference,current,rights,matching,replay),
                               expected_plan_sha256=plan.sha256).status,
                      AdaptationStatus.ABSTAIN)
        self.assertIs(evaluate((new_plan,reference,current,rights,matching,replay)).status,
                      AdaptationStatus.RESEARCH_REVIEW)

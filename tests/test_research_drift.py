"""Synthetic drift controls and independent exact distribution/score oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from random import Random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.market_data import SyntheticStream
from ai_quant.research_drift import (
    DriftObservation, DriftPlan, DriftReason, DriftStatus, DriftWindow, FeatureControl,
    assess_drift, total_variation,
)
from ai_quant.research_model_registry import rights_binding_digest
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceScope, VerificationStatus,
)

D=Decimal
T=datetime(2026,1,1,tzinfo=timezone.utc)
SCOPE=Scope("monitor",Environment.HISTORICAL)
STREAM=SyntheticStream("drift-data","synthetic-fixture","TEST/AUD")
MODEL="a"*64
SCHEMA="b"*64


def material(current_values=("1","1","3","3"), current_outcomes=(True,False,True,False),
             probabilities=("0.5",)*4, costs=("1",)*4):
    def rows(prefix,start,values,outcomes,probs,expenses):
        result=[]
        for i,(value,outcome,prob,cost) in enumerate(zip(values,outcomes,probs,expenses,strict=True)):
            decided=start+timedelta(seconds=i)
            due=decided+timedelta(seconds=1)
            result.append(DriftObservation(prefix+str(i),decided,decided,
                (None if value is None else D(value),),D(prob),due,outcome,
                None if outcome is None else due,None if cost is None else D(cost)))
        return tuple(result)
    ref=DriftWindow(SCOPE,STREAM,MODEL,SCHEMA,"c"*64,T,T+timedelta(seconds=10),
        T+timedelta(seconds=11),rows("r",T,("1","1","3","3"),
                                   (True,False,True,False),("0.5",)*4,("1",)*4))
    current=DriftWindow(SCOPE,STREAM,MODEL,SCHEMA,"d"*64,T+timedelta(seconds=20),
        T+timedelta(seconds=30),T+timedelta(seconds=31),
        rows("c",T+timedelta(seconds=20),current_values,current_outcomes,probabilities,costs))
    rights_scope=SourceScope("fixture-"+STREAM.dataset_id,"fixture-"+STREAM.venue,"AU",
                             MarketProduct.SPOT,SourceOrigin.SYNTHETIC)
    requests=tuple(RightsRequest(rights_scope,purpose,"v1","fixture-rights","e"*64)
                   for purpose in (DataPurpose.INTERNAL_RESEARCH,DataPurpose.TRAINING))
    records=tuple(RightsRecord(1,rights_scope,request.purpose,VerificationStatus.VERIFIED,
        request.terms_revision,request.evidence_id,request.evidence_sha256,T,
        T+timedelta(minutes=5)) for request in requests)
    control=FeatureControl("signal",(D("2"),),D("0.25"),D("0.25"))
    plan=DriftPlan(SCOPE,STREAM,MODEL,SCHEMA,ref.sha256,(control,),requests,
        rights_binding_digest(requests,records),T+timedelta(seconds=12),
        current.start,current.end,timedelta(seconds=30),2,2,D("0.5"),
        D("0.1"),D("0.1"),D("0.1"),D("0.25"),D("0.5"))
    return plan,ref,current,records


def inspect(values=None,**changes):
    plan,ref,current,records=material() if values is None else values
    kwargs=dict(plan=plan,reference=ref,current=current,current_rights=records,
        expected_plan_sha256=plan.sha256,expected_current_sha256=current.sha256,
        now=current.cutoff)
    kwargs.update(changes)
    return assess_drift(**kwargs)


class DriftTests(unittest.TestCase):
    def test_stable_feature_outcomes_cost_and_fixed_reference_prior(self):
        result=inspect()
        self.assertEqual(result.status,DriftStatus.CLEAR)
        self.assertEqual(result.features[0].total_variation,Fraction(0))
        self.assertEqual(result.reference_brier,Fraction(1,4))
        self.assertEqual(result.current_brier,Fraction(1,4))
        self.assertEqual(result.current_prior_brier,Fraction(1,4))
        self.assertEqual(result.outcome_shift,Fraction(0))
        self.assertEqual(result.cost_increase_aud,Fraction(0))
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.execution_authorized)

    def test_changed_distribution_and_outcomes_suspend_readiness(self):
        values=material(("3","3","3","3"),(False,False,False,False),("0.9",)*4,("2",)*4)
        result=inspect(values)
        self.assertEqual(result.status,DriftStatus.SUSPENDED)
        self.assertTrue(result.promotion_suspended)
        self.assertEqual(result.features[0].total_variation,Fraction(1,2))
        self.assertEqual(result.current_brier,Fraction(81,100))
        self.assertEqual(result.current_prior_brier,Fraction(1,4))
        self.assertEqual(result.outcome_shift,Fraction(1,2))
        self.assertEqual(result.cost_increase_aud,Fraction(1))
        self.assertTrue({DriftReason.FEATURE_SHIFT,DriftReason.BRIER_DETERIORATION,
            DriftReason.BASELINE_DETERIORATION,DriftReason.OUTCOME_SHIFT,
            DriftReason.COST_DETERIORATION,DriftReason.CALIBRATION_BIAS}<=set(result.reasons))

    def test_pending_labels_are_not_counted_as_losses(self):
        values=material(current_outcomes=(True,None,None,None),costs=("1",None,None,None))
        result=inspect(values)
        self.assertEqual(result.status,DriftStatus.ABSTAIN)
        self.assertEqual(result.current_mature_count,1)
        self.assertIn(DriftReason.LABEL_SUPPORT,result.reasons)
        self.assertIsNone(result.current_brier)

    def test_stale_wrong_pin_and_revoked_rights_abstain(self):
        plan,ref,current,records=material()
        for changes,reason in (
            ({"expected_current_sha256":"0"*64},DriftReason.PIN_MISMATCH),
            ({"now":current.cutoff+timedelta(seconds=31)},DriftReason.STALE_EVIDENCE),
            ({"now":current.cutoff-timedelta(microseconds=1)},DriftReason.STALE_EVIDENCE),
            ({"current_rights":(replace(records[0],status=VerificationStatus.REVOKED),records[1])},
             DriftReason.RIGHTS_UNAVAILABLE),
            ({"current_rights":()},DriftReason.RIGHTS_UNAVAILABLE),
        ):
            with self.subTest(changes=changes):
                report=inspect((plan,ref,current,records),**changes)
                self.assertEqual(report.status,DriftStatus.ABSTAIN)
                self.assertIn(reason,report.reasons)

    def test_missing_features_and_support(self):
        values=material((None,None,"3","3"))
        result=inspect(values)
        self.assertEqual(result.status,DriftStatus.SUSPENDED)
        self.assertIn(DriftReason.FEATURE_MISSINGNESS,result.reasons)
        self.assertEqual(result.features[0].current_missing_rate,Fraction(1,2))
        plan,ref,current,records=values
        stricter=replace(plan,min_feature_support=3)
        report=inspect((stricter,ref,current,records))
        self.assertIn(DriftReason.FEATURE_SUPPORT,report.reasons)
        self.assertFalse(report.model_promoted)

    def test_exact_histogram_oracle_seeded(self):
        rng=Random(20270108)
        for index in range(300):
            first=tuple(rng.randrange(0,20) for _ in range(4))
            second=tuple(rng.randrange(0,20) for _ in range(4))
            if not sum(first) or not sum(second):
                continue
            # Independent overlap identity: TV = 1 - sum(min(p_i,q_i)).
            expected=1-sum(min(Fraction(a,sum(first)),Fraction(b,sum(second)))
                           for a,b in zip(first,second))
            with self.subTest(index=index):
                self.assertEqual(total_variation(first,second),expected)

    def test_seeded_brier_calibration_and_cost_integer_oracle(self):
        rng=Random(20270109)
        for index in range(100):
            probabilities=[rng.randrange(0,101) for _ in range(4)]
            labels=tuple(bool(rng.randrange(2)) for _ in range(4))
            costs=[rng.randrange(0,301) for _ in range(4)]
            values=material(current_outcomes=labels,
                            probabilities=tuple(f"{p//100}.{p%100:02}" for p in probabilities),
                            costs=tuple(f"{c//100}.{c%100:02}" for c in costs))
            expected_brier=Fraction(sum((p-100*int(y))**2 for p,y in zip(probabilities,labels)),40000)
            expected_bias=Fraction(abs(sum(probabilities)-100*sum(labels)),400)
            expected_shift=Fraction(abs(sum(labels)-2),4)
            expected_cost=Fraction(sum(costs)-400,400)
            with self.subTest(index=index):
                result=inspect(values)
                self.assertEqual(result.current_brier,expected_brier)
                self.assertEqual(result.current_calibration_bias,expected_bias)
                self.assertEqual(result.outcome_shift,expected_shift)
                self.assertEqual(result.cost_increase_aud,expected_cost)
                self.assertEqual(result.reference_prior,Fraction(1,2))
                self.assertEqual(result.current_prior_brier,Fraction(1,4))

    def test_exact_controls_at_boundary_do_not_trigger_and_bin_edge_is_upper(self):
        values=material(("1","2","2","3"))
        plan,reference,current,records=values
        report=inspect(values)
        self.assertEqual(report.features[0].current_counts,(1,3,0))
        self.assertEqual(report.features[0].total_variation,Fraction(1,4))
        self.assertNotIn(DriftReason.FEATURE_SHIFT,report.reasons)
        self.assertEqual(report.status,DriftStatus.CLEAR)
        tighter=replace(plan,features=(replace(plan.features[0],max_total_variation=D("0.24999999")),))
        suspended=inspect((tighter,reference,current,records))
        self.assertEqual(suspended.status,DriftStatus.SUSPENDED)
        self.assertTrue(suspended.requalification_required)

    def test_reference_quality_and_unknown_mature_cost_abstain(self):
        plan,reference,current,records=material()
        changed=replace(reference,observations=tuple(replace(row,features=(None,))
            if i<2 else row for i,row in enumerate(reference.observations)))
        report=inspect((replace(plan,reference_sha256=changed.sha256),changed,current,records))
        self.assertEqual(report.status,DriftStatus.ABSTAIN)
        self.assertIn(DriftReason.FEATURE_SUPPORT,report.reasons)
        missing=replace(current,observations=(replace(current.observations[0],cost_aud=None),
                                              *current.observations[1:]))
        report=inspect((plan,reference,missing,records))
        self.assertEqual(report.status,DriftStatus.ABSTAIN)
        self.assertIn(DriftReason.COST_SUPPORT,report.reasons)
        self.assertIsNone(report.cost_increase_aud)

    def test_multiple_features_and_exact_rights_replacement(self):
        plan,reference,current,records=material()
        reference=replace(reference,observations=tuple(replace(row,features=row.features+(D("1"),))
                                                        for row in reference.observations))
        current=replace(current,observations=tuple(replace(row,features=row.features+(D("3"),))
                                                    for row in current.observations))
        plan=replace(plan,reference_sha256=reference.sha256,
                     features=plan.features+(replace(plan.features[0],feature_id="other"),))
        report=inspect((plan,reference,current,records))
        self.assertEqual(report.features[0].total_variation,0)
        self.assertEqual(report.features[1].total_variation,1)
        self.assertEqual(report.status,DriftStatus.SUSPENDED)
        replaced=(replace(records[0],expires_at=records[0].expires_at+timedelta(seconds=1)),records[1])
        denied=inspect((plan,reference,current,replaced))
        self.assertEqual(denied.status,DriftStatus.ABSTAIN)
        self.assertEqual(denied.features,())
        self.assertIn(DriftReason.RIGHTS_UNAVAILABLE,denied.reasons)

    def test_future_label_and_overlapping_windows_fail_closed(self):
        plan,ref,current,records=material()
        row=current.observations[0]
        with self.assertRaises(ValueError):
            replace(row,outcome_observed_at=row.label_due_at-timedelta(microseconds=1))
        future=replace(row,outcome_observed_at=current.cutoff+timedelta(seconds=1))
        with self.assertRaises(ValueError):
            replace(current,observations=(future,*current.observations[1:]))
        repeated=replace(current,observations=(replace(row,sample_id=ref.observations[0].sample_id),
                                             *current.observations[1:]))
        result=inspect((plan,ref,repeated,records))
        self.assertEqual(result.status,DriftStatus.ABSTAIN)
        self.assertIn(DriftReason.CONTEXT_MISMATCH,result.reasons)

    def test_invalid_feature_control_and_histogram_dimensions(self):
        plan,ref,current,records=material()
        control=plan.features[0]
        for changes in ({"feature_id":""},{"edges":[]},{"edges":()},
                        {"edges":tuple(D(i) for i in range(33))},
                        {"edges":(D("1"),D("1"))},{"edges":(1,)},
                        {"edges":(D("-0"),)},{"max_total_variation":D("1.01")}):
            with self.subTest(changes=changes), self.assertRaises((ValueError,TypeError)):
                replace(control,**changes)
        for a,b in (((),()),((1,),()),((True,),(1,)),((0,),(1,)),
                    ((4096,1),(1,1)),((1,),[1])):
            with self.subTest(a=a,b=b),self.assertRaises(ValueError):
                total_variation(a,b)

    def test_observation_and_window_required_data(self):
        plan,ref,current,records=material()
        row=current.observations[0]
        for changes in ({"sample_id":"x"*65},{"feature_observed_at":row.label_due_at},
                        {"label_due_at":row.decision_at},{"features":()},
                        {"features":[D("1")]},{"probability":D("1.01")},
                        {"outcome":None},{"outcome":1},{"outcome_observed_at":None}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(row,**changes)
        for changes in ({"scope":Scope("monitor",Environment.PAPER)},
                        {"model_sha256":"bad"},{"start":current.end},
                        {"observations":()},{"observations":list(current.observations)},
                        {"observations":(row,)*4097},
                        {"observations":(row,row)}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(current,**changes)

    def test_plan_rejects_malformed_controls_and_chronology(self):
        plan,ref,current,records=material()
        wrong_scope=replace(plan.rights_requests[0].scope,source_id="fixture-other")
        for changes in ({"features":()},{"features":plan.features*2},
                        {"rights_requests":tuple(reversed(plan.rights_requests))},
                        {"rights_requests":tuple(replace(r,scope=wrong_scope) for r in plan.rights_requests)},
                        {"registered_at":plan.current_start},
                        {"max_observation_age":timedelta(days=8)},
                        {"min_feature_support":True},{"min_mature_support":4097}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(plan,**changes)
        with self.assertRaises(TypeError):
            inspect(plan=None)
        with self.assertRaises(ValueError):
            inspect(expected_plan_sha256="bad")

    def test_duplicate_feature_alerts_are_single_reasons(self):
        plan,ref,current,records=material((None,None,"3","3"))
        ref=replace(ref,observations=tuple(replace(row,features=row.features*2) for row in ref.observations))
        current=replace(current,observations=tuple(replace(row,features=row.features*2) for row in current.observations))
        plan=replace(plan,reference_sha256=ref.sha256,
                     features=(plan.features[0],replace(plan.features[0],feature_id="second")))
        report=inspect((plan,ref,current,records))
        self.assertEqual(report.status,DriftStatus.SUSPENDED)
        for reason in (DriftReason.FEATURE_SHIFT,DriftReason.FEATURE_MISSINGNESS):
            self.assertEqual(report.reasons.count(reason),1)
        self.assertEqual([f.total_variation for f in report.features],[Fraction(1,2)]*2)



if __name__=="__main__":
    unittest.main()

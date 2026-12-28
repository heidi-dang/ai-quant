"""Independent synthetic trial selection and held-out evidence controls."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import product
from random import Random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_trial_control import (
    CandidateSpec, EvidencePartition, HoldoutLedger, HypothesisStatus, ScoreEvidence,
    SampleScore, TrialControlError, TrialPlan, TrialRegistry, TrialResult, TrialStatus,
    append_trial, complete_development, evaluate_holdout, paired_sign_tail,
)
from tests import test_research_validation as fixture

D=Decimal
SCOPE=Scope("trial-fixture",Environment.HISTORICAL)
PROTOCOL="a"*64


def material(alpha="1", min_support=1, min_effect="0.01", count=3):
    dataset=fixture.fixture()
    experiment=fixture.plan(dataset)
    split=fixture.qualify(dataset,experiment)
    registered=split.evaluated_at+timedelta(seconds=1)
    stamp=registered+timedelta(seconds=1)
    candidates=tuple(CandidateSpec(f"candidate-{i}", f"{i+1:064x}") for i in range(count))
    development=ScoreEvidence(dataset.sha256,PROTOCOL,EvidencePartition.DEVELOPMENT,
        tuple(SampleScore(identity,D("0")) for identity in split.validation_ids),stamp,"b"*64)
    holdout=ScoreEvidence(dataset.sha256,PROTOCOL,EvidencePartition.HOLDOUT,
        tuple(SampleScore(identity,D("0")) for identity in split.holdout_ids),stamp,"c"*64)
    plan=TrialPlan(SCOPE,dataset,experiment,split,candidates,PROTOCOL,development.sha256,
                   holdout.sha256,D(alpha),D(min_effect),min_support,registered)
    registry=TrialRegistry(plan,development)
    return registry,holdout,stamp


def trial(registry,stamp,index,values=None,status=TrialStatus.COMPLETE,partition=EvidencePartition.DEVELOPMENT):
    candidate=registry.plan.candidates[index]
    ids=registry.plan.split.validation_ids if partition is EvidencePartition.DEVELOPMENT else registry.plan.split.holdout_ids
    scores=None if values is None else ScoreEvidence(registry.plan.dataset.sha256,PROTOCOL,
        partition,tuple(SampleScore(identity,D(value)) for identity,value in zip(ids,values,strict=True)),
        stamp,"d"*64)
    return TrialResult(candidate.candidate_id,candidate.strategy_sha256,registry.plan.sha256,
                       status,partition,scores,stamp,"e"*64)


def add(registry,result):
    return append_trial(registry,result,expected_plan_sha256=registry.plan.sha256)


def finish(registry,stamp):
    return complete_development(registry,expected_plan_sha256=registry.plan.sha256,now=stamp)


class TrialControlTests(unittest.TestCase):
    def test_all_declared_trials_count_including_failure_and_no_trade(self):
        registry,_,stamp=material(alpha="1")
        a=trial(registry,stamp,0,("2","2"))
        state=add(registry,a)
        self.assertEqual(add(state,a),state)
        with self.assertRaises(TrialControlError):
            finish(state,stamp)
        state=add(state,trial(registry,stamp,1,status=TrialStatus.FAILED))
        state=add(state,trial(registry,stamp,2,status=TrialStatus.NO_TRADE))
        state=finish(state,stamp)
        self.assertEqual(len(state.selection.assessments),3)
        self.assertEqual(state.selection.assessments[0].raw_p,Fraction(1,4))
        self.assertEqual(state.selection.assessments[0].adjusted_p,Fraction(3,4))
        self.assertEqual(state.selection.winner_id,"candidate-0")
        self.assertFalse(state.selection.model_promoted)

    def test_lucky_candidate_fails_predeclared_multiple_testing_threshold(self):
        registry,_,stamp=material(alpha="0.5")
        for i in range(3):
            status=TrialStatus.COMPLETE if i==0 else TrialStatus.FAILED
            registry=add(registry,trial(registry,stamp,i,("5","5") if i==0 else None,status))
        selected=finish(registry,stamp)
        self.assertIsNone(selected.selection.winner_id)
        self.assertEqual(selected.selection.status,HypothesisStatus.ABSTAIN)

    def test_conflicting_pins_partition_ids_and_missing_trials_deny(self):
        registry,_,stamp=material()
        original=trial(registry,stamp,0,("1","2"))
        for changed in (
            replace(original,strategy_sha256="f"*64),
            replace(original,plan_sha256="f"*64),
            replace(original,scores=replace(original.scores,protocol_sha256="f"*64)),
            replace(original,partition=EvidencePartition.HOLDOUT,
                    scores=replace(original.scores,partition=EvidencePartition.HOLDOUT)),
            replace(original,scores=replace(original.scores,scores=tuple(reversed(original.scores.scores)))),
            replace(original,scores=replace(original.scores,dataset_sha256="f"*64)),
        ):
            with self.subTest(changed=changed),self.assertRaises(TrialControlError):
                add(registry,changed)
        recorded=add(registry,original)
        with self.assertRaises(TrialControlError):
            add(recorded,trial(registry,stamp,0,("2","2")))
        with self.assertRaises(TrialControlError):
            append_trial(registry,original,expected_plan_sha256="f"*64)

    def test_locked_winner_holdout_single_use_and_cross_experiment_overlap(self):
        registry,baseline,stamp=material()
        for i,status in enumerate((TrialStatus.COMPLETE,TrialStatus.FAILED,TrialStatus.NO_TRADE)):
            registry=add(registry,trial(registry,stamp,i,("2","2") if i==0 else None,status))
        registry=finish(registry,stamp)
        later=stamp+timedelta(seconds=1)
        winner=trial(registry,later,0,("3","4"),partition=EvidencePartition.HOLDOUT)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(registry,HoldoutLedger(),trial(registry,later,1,("9","9"),
                             partition=EvidencePartition.HOLDOUT),baseline,
                             expected_plan_sha256=registry.plan.sha256,now=later)
        evaluated,ledger=evaluate_holdout(registry,HoldoutLedger(),winner,baseline,
            expected_plan_sha256=registry.plan.sha256,now=later)
        self.assertEqual(evaluated.holdout.status,HypothesisStatus.RESEARCH_HYPOTHESIS)
        self.assertFalse(evaluated.holdout.model_promoted)
        self.assertEqual(len(ledger.claims),1)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(evaluated,ledger,winner,baseline,
                expected_plan_sha256=registry.plan.sha256,now=later)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(registry,ledger,winner,baseline,
                expected_plan_sha256=registry.plan.sha256,now=later)

    def test_exact_sign_tail_against_enumerated_independent_oracle(self):
        rng=Random(20270107)
        for index in range(100):
            n=rng.randrange(1,11)
            wins=rng.randrange(0,n+1)
            expected=Fraction(sum(sum(bits)>=wins for bits in product((0,1),repeat=n)),2**n)
            with self.subTest(index=index):
                self.assertEqual(paired_sign_tail(wins,n),expected)

    def test_identical_objective_ranking_rejects_negative_net_and_ties_deterministically(self):
        registry,_,stamp=material(count=2)
        # Identical positive paired outcomes: predeclared lexical tie break.
        first=add(registry,trial(registry,stamp,1,("2","2")))
        first=add(first,trial(registry,stamp,0,("2","2")))
        selected=finish(first,stamp)
        self.assertEqual(selected.selection.winner_id,"candidate-0")
        negative_baseline=replace(registry.development_baseline,scores=tuple(
            replace(score,net_aud=D("-10")) for score in registry.development_baseline.scores))
        adverse=TrialRegistry(replace(registry.plan,development_baseline_sha256=negative_baseline.sha256),
                              negative_baseline)
        for index in range(2):
            adverse=add(adverse,trial(adverse,stamp,index,("-1","-1")))
        rejected=finish(adverse,stamp)
        self.assertIsNone(rejected.selection.winner_id)
        self.assertEqual(rejected.selection.assessments[0].mean_advantage_aud,Fraction(9))
        self.assertEqual(rejected.selection.assessments[0].mean_net_aud,Fraction(-1))

    def test_holdout_ledger_blocks_same_stream_samples_even_across_redeclared_scope(self):
        registry,baseline,stamp=material(count=1)
        selected=finish(add(registry,trial(registry,stamp,0,("2","2"))),stamp)
        later=stamp+timedelta(seconds=1)
        _,ledger=evaluate_holdout(selected,HoldoutLedger(),
            trial(selected,later,0,("3","3"),partition=EvidencePartition.HOLDOUT),baseline,
            expected_plan_sha256=selected.plan.sha256,now=later)
        changed=TrialRegistry(replace(registry.plan,scope=Scope("different",Environment.HISTORICAL)),
                              registry.development_baseline)
        changed=finish(add(changed,trial(changed,stamp,0,("2","2"))),stamp)
        with self.assertRaisesRegex(TrialControlError,"already consumed"):
            evaluate_holdout(changed,ledger,
                trial(changed,later,0,("3","3"),partition=EvidencePartition.HOLDOUT),baseline,
                expected_plan_sha256=changed.plan.sha256,now=later)

    def test_failed_result_cannot_be_relabelled_as_holdout_implicitly(self):
        registry,baseline,stamp=material(count=1)
        registry=finish(add(registry,trial(registry,stamp,0,("2","2"))),stamp)
        later=stamp+timedelta(seconds=1)
        failed_dev=trial(registry,later,0,status=TrialStatus.FAILED)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(registry,HoldoutLedger(),failed_dev,baseline,
                expected_plan_sha256=registry.plan.sha256,now=later)

    def test_tied_pairs_and_predeclared_nonzero_support_abstain(self):
        registry,_,stamp=material(count=1,min_support=2)
        result=finish(add(registry,trial(registry,stamp,0,("2","0"))),stamp)
        assessment=result.selection.assessments[0]
        self.assertEqual(assessment.wins,1)
        self.assertEqual(assessment.nonzero_pairs,1)
        self.assertEqual(assessment.mean_advantage_aud,Fraction(1))
        self.assertEqual(assessment.raw_p,Fraction(1,2))
        self.assertIsNone(result.selection.winner_id)
        self.assertEqual(paired_sign_tail(0,0),1)
        for win,n in ((True,1),(2,1),(1,257)):
            with self.subTest(win=win,n=n),self.assertRaises(ValueError):
                paired_sign_tail(win,n)

    def test_holdout_baseline_pin_future_timing_and_below_threshold_do_not_qualify(self):
        registry,baseline,stamp=material(count=1)
        selected=finish(add(registry,trial(registry,stamp,0,("2","2"))),stamp)
        later=stamp+timedelta(seconds=1)
        valid=trial(selected,later,0,("1","2"),partition=EvidencePartition.HOLDOUT)
        changed=replace(baseline,source_sha256="0"*64)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(selected,HoldoutLedger(),valid,changed,
                expected_plan_sha256=selected.plan.sha256,now=later)
        early=trial(selected,stamp,0,("1","2"),partition=EvidencePartition.HOLDOUT)
        with self.assertRaises(TrialControlError):
            evaluate_holdout(selected,HoldoutLedger(),early,baseline,
                expected_plan_sha256=selected.plan.sha256,now=later)
        bad=trial(selected,later,0,("-2","-1"),partition=EvidencePartition.HOLDOUT)
        final,ledger=evaluate_holdout(selected,HoldoutLedger(),bad,baseline,
            expected_plan_sha256=selected.plan.sha256,now=later)
        self.assertEqual(final.holdout.status,HypothesisStatus.ABSTAIN)
        self.assertEqual(final.holdout.assessment.mean_net_aud,Fraction(-3,2))
        self.assertEqual(len(ledger.claims),1)

    def test_manifest_bounds_and_immutable_score_types(self):
        registry,_,stamp=material()
        plan=registry.plan
        for changes in ({"candidates":()},{"candidates":list(plan.candidates)},
                        {"candidates":(plan.candidates[0],)*2},{"alpha":D("1.01")},
                        {"alpha":True},{"min_nonzero_pairs":True},
                        {"min_nonzero_pairs":3},{"registered_at":plan.split.evaluated_at},
                        {"scope":Scope("trial-fixture",Environment.PAPER)}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(plan,**changes)
        for value in (1.0,D("NaN"),D("Infinity"),D("-0"),D("0.000000001")):
            with self.subTest(value=value),self.assertRaises((TypeError,ValueError)):
                SampleScore("sample",value)
        with self.assertRaises(TrialControlError):
            replace(registry.development_baseline,scores=(registry.development_baseline.scores[0],)*2)
        with self.assertRaises(TrialControlError):
            trial(registry,stamp,0,("1","1"),status=TrialStatus.FAILED)

    def test_holdout_failure_is_consumed_and_no_reselection(self):
        registry,baseline,stamp=material(count=1)
        registry=finish(add(registry,trial(registry,stamp,0,("2","2"))),stamp)
        later=stamp+timedelta(seconds=1)
        failed=trial(registry,later,0,status=TrialStatus.FAILED,partition=EvidencePartition.HOLDOUT)
        evaluated,ledger=evaluate_holdout(registry,HoldoutLedger(),failed,baseline,
            expected_plan_sha256=registry.plan.sha256,now=later)
        self.assertEqual(evaluated.holdout.status,HypothesisStatus.ABSTAIN)
        self.assertEqual(len(ledger.claims),1)
        with self.assertRaises(TrialControlError):
            add(evaluated,trial(registry,later,0,("20","20")))
        with self.assertRaises(TrialControlError):
            evaluate_holdout(registry,ledger,trial(registry,later,0,("20","20"),
                partition=EvidencePartition.HOLDOUT),baseline,
                expected_plan_sha256=registry.plan.sha256,now=later)


if __name__=="__main__":
    unittest.main()

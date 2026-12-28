"""Exact synthetic model-fit and holdout-isolation oracles."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_challenger_fixture import (
    ChallengerPolicy, ChallengerStatus, TrainingView, prepare_training_view,
    fit_challenger, trainer_code_sha256, verify_challenger_receipt,
)
from tests import test_research_validation as rv


def material():
    data = rv.fixture()
    rows = tuple(replace(row, features=(replace(row.features[0],
                 value=Decimal("1" if row.sample_id == "train-a" else "3")),),
                 label=replace(row.label,target=row.sample_id != "train-a"))
                 if row.sample_id in ("train-a","train-b") else row for row in data.observations)
    return replace(data, observations=rows)


def policy(**changes):
    return replace(ChallengerPolicy(1, Scope("fixture", Environment.HISTORICAL),
                 "signal", 2, 1, Fraction(1, 100)), **changes)


def prepare(data=None, p=None, **changes):
    data=material() if data is None else data
    p=policy() if p is None else p
    experiment=rv.plan(data); split=rv.qualify(data,experiment)
    args=dict(dataset=data,experiment=experiment,split=split,policy=p,
              expected_dataset_sha256=data.sha256, expected_experiment_sha256=experiment.sha256,
              expected_split_sha256=split.provenance_sha256, expected_policy_sha256=p.sha256)
    return prepare_training_view(**(args|changes))


def fit(view=None, p=None, **changes):
    p=policy() if p is None else p
    view=prepare(p=p) if view is None else view
    args=dict(view=view,policy=p,expected_view_sha256=view.sha256,
              expected_policy_sha256=p.sha256,expected_code_sha256=trainer_code_sha256(),
              fitted_at=rv.at(43))
    return fit_challenger(**(args|changes))


class ChallengerFixtureTests(unittest.TestCase):
    def test_exact_training_only_oracle(self):
        view=prepare()
        self.assertEqual(tuple(row.sample_id for row in view.rows),("train-a","train-b"))
        result=fit(view)
        self.assertEqual(result.status,ChallengerStatus.TRAINING_IMPROVEMENT)
        self.assertEqual(result.baseline_brier,Fraction(1,4))
        self.assertEqual(result.challenger_brier,Fraction(0))
        baseline=json.loads(result.baseline_artifact)
        candidate=json.loads(result.challenger_artifact)
        self.assertEqual(baseline["probability"],["1","2"])
        self.assertEqual(candidate["threshold"],["2","1"])
        self.assertEqual(candidate["lower_probability"],["0","1"])
        self.assertEqual(candidate["upper_probability"],["1","1"])
        self.assertEqual(result.challenger_artifact_sha256,sha256(result.challenger_artifact).hexdigest())
        self.assertFalse(result.actionable)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.signature_verified)
        with localcontext() as ctx:
            ctx.prec=2
            self.assertEqual(fit(view),result)

    def test_f73_holdout_and_validation_extremes_cannot_affect_fit_or_normalization(self):
        original=material()
        changed=replace(original,observations=tuple(
            replace(row,features=(replace(row.features[0],value=Decimal("999999999999")),),
                    label=replace(row.label,target=not row.label.target))
            if row.sample_id.startswith(("hold-","val-")) else row
            for row in original.observations))
        a,b=prepare(original),prepare(changed)
        self.assertNotEqual(a.sha256,b.sha256)
        self.assertEqual(a.training_sha256,b.training_sha256)
        x,y=fit(a),fit(b)
        self.assertEqual(x.baseline_artifact,y.baseline_artifact)
        self.assertEqual(x.challenger_artifact,y.challenger_artifact)
        self.assertNotEqual(x.sha256,y.sha256)
        self.assertFalse(hasattr(a,"holdout_rows"))

    def test_f73_extra_nontraining_row_and_rehashed_split_denied(self):
        data=material(); p=policy(); exp=rv.plan(data); split=rv.qualify(data,exp)
        with self.assertRaises(ValueError):
            prepare(data,p,split=replace(split,train_ids=split.train_ids+split.holdout_ids))
        view=prepare(data,p)
        with self.assertRaises(ValueError):
            changed=replace(view,rows=view.rows+(data.observations[-1],))
            fit(changed,p,expected_view_sha256=view.sha256)
        with self.assertRaises((ValueError,TypeError)):
            fit_challenger(data,p,expected_view_sha256=view.sha256,
                expected_policy_sha256=p.sha256,expected_code_sha256=trainer_code_sha256(),
                fitted_at=rv.at(43))

    def test_failed_candidate_retained_and_no_fabricated_score(self):
        data=material()
        flat=replace(data,observations=tuple(replace(row,features=(replace(row.features[0],value=Decimal("1")),))
                         if row.sample_id=="train-b" else row for row in data.observations))
        result=fit(prepare(flat))
        self.assertEqual(result.status,ChallengerStatus.FAILED)
        self.assertIsNone(result.challenger_artifact)
        self.assertIsNone(result.challenger_brier)
        self.assertTrue(result.failure_reason)
        self.assertEqual(len(result.sha256),64)
        strict=policy(min_improvement=Fraction(1,2))
        result=fit(prepare(p=strict),strict)
        self.assertEqual(result.status,ChallengerStatus.FAILED)
        self.assertIsNotNone(result.challenger_artifact)
        self.assertEqual(result.challenger_brier,Fraction(0))

    def test_maturity_and_pins(self):
        view=prepare()
        for key in ("expected_view_sha256","expected_policy_sha256","expected_code_sha256"):
            with self.subTest(key=key),self.assertRaises(ValueError):
                fit(view,**{key:"0"*64})
        for stamp in (rv.at(41),rv.at(42),rv.at(43).replace(tzinfo=None)):
            with self.assertRaises(ValueError):
                fit(view,fitted_at=stamp)
        for key in ("expected_dataset_sha256","expected_experiment_sha256",
                    "expected_split_sha256","expected_policy_sha256"):
            with self.assertRaises(ValueError):
                prepare(**{key:"0"*64})
        with self.assertRaises(ValueError):
            prepare(p=policy(feature_id="missing"))

    def test_exact_receipt_reproduction_rejects_tamper_even_after_rehash(self):
        view=prepare(); p=policy(); result=fit(view,p)
        def verify(value, **changes):
            return verify_challenger_receipt(value,view,p,**({
                "expected_receipt_sha256":result.sha256,
                "expected_view_sha256":view.sha256,
                "expected_policy_sha256":p.sha256,
                "expected_code_sha256":trainer_code_sha256()}|changes))
        self.assertTrue(verify(replace(result)))
        for changed in (replace(result,training_count=Decimal("2")),
                        replace(result,baseline_artifact=b"changed"),
                        replace(result,challenger_artifact=None),
                        replace(result,challenger_brier=Fraction(1,2)),
                        replace(result,dataset_sha256="0"*64)):
            self.assertFalse(verify(changed,expected_receipt_sha256=changed.sha256)
                             if type(changed.training_count) is int else verify(changed))
        self.assertFalse(verify(None))
        self.assertFalse(verify(result,expected_receipt_sha256="0"*64))
        self.assertFalse(verify(result,expected_code_sha256="0"*64))
        self.assertFalse(verify(replace(result,fitted_at=rv.at(42))))

    def test_exact_policy_and_view_shape(self):
        for changes in ({"schema_version":True},{"scope":Scope("fixture",Environment.PAPER)},
                        {"feature_id":"bad id"},{"min_training_samples":True},
                        {"min_bucket_samples":0},{"min_improvement":Decimal("0.01")},
                        {"min_improvement":Fraction(0)},{"min_improvement":Fraction(1,10**13)}):
            with self.subTest(changes=changes), self.assertRaises((TypeError,ValueError)):
                policy(**changes)
        view=prepare()
        for changes in ({"scope":Scope("fixture",Environment.PAPER)},
                        {"policy_sha256":"x"},{"feature_ids":("signal","signal")},
                        {"target_id":"bad id"},{"window":None},{"qualified_at":view.window.end},
                        {"rows":[]},{"rows":(object(),)},{"rows":view.rows*2},
                        {"rows":tuple(reversed(view.rows))},{"target_id":"other"}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(view,**changes)
        with self.assertRaises(TypeError):
            prepare(dataset=object())
        with self.assertRaises(ValueError):
            fit(view,p=policy(min_training_samples=3))
        strict=policy(min_training_samples=3)
        self.assertEqual(fit(prepare(p=strict),strict).failure_reason,"insufficient-training-support")
        with self.assertRaises(ValueError):
            fit(view,expected_view_sha256="bad")

    def test_unavailable_and_equal_value_wrong_type_split_fail(self):
        data=material(); exp=rv.plan(data); split=rv.qualify(data,exp)
        with self.assertRaises(ValueError):
            prepare(data,split=replace(split,seed=Decimal(split.seed)))
        with self.assertRaises(ValueError):
            prepare(data, split=replace(split,train_ids=("train-a",)))
        with self.assertRaises(ValueError):
            prepare(data, split=replace(split,evaluated_at=rv.at(40)))
        view=prepare()
        late=replace(view.rows[-1],label=replace(view.rows[-1].label,observed_at=view.window.end))
        with self.assertRaises(ValueError):
            replace(view,rows=(view.rows[0],late))



if __name__ == "__main__":
    unittest.main()

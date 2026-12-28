"""Independent synthetic challenger/validator/reviewer learning evidence oracles."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_independent_validation import (
    IndependentValidationPlan, LearningActor, LearningRole, ReviewDecision,
    ReviewerReceipt, ValidationReason, ValidationStatus, ValidatorReceipt,
    assess_independent_validation,
)
from ai_quant.research_model_registry import RevocationReason, revoke_model
from ai_quant.research_trial_control import (
    CandidateSpec, EvidencePartition, HoldoutLedger, HypothesisStatus,
    ScoreEvidence, SampleScore, TrialPlan, TrialRegistry, TrialResult, TrialStatus,
    append_trial, complete_development, evaluate_holdout,
)
from ai_quant.source_policy import VerificationStatus
from tests import test_research_model_registry as models

D=Decimal
POLICY=b"fixture independent holdout policy, not executable"
VALIDATOR_CODE=b"opaque validator provenance only"


def material(holdout_scores=("3","4")):
    values=models.material()
    model=models.register(**values)
    manifest=values["manifest"]
    dataset,experiment,split=values["dataset"],values["plan"],values["split"]
    registered=values["now"]+timedelta(seconds=1)
    stamp=registered+timedelta(seconds=1)
    policy_pin=sha256(POLICY).hexdigest()
    development=ScoreEvidence(dataset.sha256,policy_pin,EvidencePartition.DEVELOPMENT,
        tuple(SampleScore(identity,D("0")) for identity in split.validation_ids),stamp,"b"*64)
    baseline=ScoreEvidence(dataset.sha256,policy_pin,EvidencePartition.HOLDOUT,
        tuple(SampleScore(identity,D("0")) for identity in split.holdout_ids),stamp,"c"*64)
    plan=TrialPlan(manifest.scope,dataset,experiment,split,
        (CandidateSpec(manifest.model_id,manifest.artifact_sha256),),policy_pin,
        development.sha256,baseline.sha256,D("1"),D("0.01"),1,registered)
    registry=TrialRegistry(plan,development)
    score=replace(development,scores=tuple(SampleScore(identity,D("2"))
                                          for identity in split.validation_ids))
    trial=TrialResult(manifest.model_id,manifest.artifact_sha256,plan.sha256,TrialStatus.COMPLETE,
                      EvidencePartition.DEVELOPMENT,score,stamp,"d"*64)
    selected=complete_development(append_trial(registry,trial,expected_plan_sha256=plan.sha256),
                                  expected_plan_sha256=plan.sha256,now=stamp)
    challenger=LearningActor("challenger",LearningRole.CHALLENGER,manifest.scope)
    validator=LearningActor("validator",LearningRole.VALIDATOR,manifest.scope)
    reviewer=LearningActor("reviewer",LearningRole.REVIEWER,manifest.scope)
    created=stamp+timedelta(seconds=1)
    protocol=IndependentValidationPlan(1,"fixture-learning",manifest,challenger,validator,reviewer,
        plan.sha256,selected.selection.evidence_sha256,policy_pin,sha256(VALIDATOR_CODE).hexdigest(),
        created,created+timedelta(seconds=60))
    later=created+timedelta(seconds=1)
    held_scores=replace(baseline,scores=tuple(SampleScore(identity,D(value))
                                for identity,value in zip(split.holdout_ids,holdout_scores,strict=True)),
                        observed_at=later,source_sha256="e"*64)
    held=TrialResult(manifest.model_id,manifest.artifact_sha256,plan.sha256,TrialStatus.COMPLETE,
                     EvidencePartition.HOLDOUT,held_scores,later,"f"*64)
    evaluated,ledger=evaluate_holdout(selected,HoldoutLedger(),held,baseline,
        expected_plan_sha256=plan.sha256,now=later)
    validated=later+timedelta(seconds=1)
    receipt=ValidatorReceipt(validator,protocol.sha256,manifest.sha256,manifest.artifact_sha256,
        manifest.dataset_sha256,manifest.holdout_sha256,policy_pin,protocol.validator_code_sha256,
        evaluated.holdout.evidence_sha256,evaluated.holdout.status,validated)
    review=ReviewerReceipt(reviewer,protocol.sha256,receipt.sha256,manifest.artifact_sha256,
                           evaluated.holdout.evidence_sha256,ReviewDecision.ACCEPT_EVIDENCE,
                           validated+timedelta(seconds=1))
    return dict(plan=protocol,registry=model,trials=evaluated,holdout_ledger=ledger,
                reproduced_trials=replace(evaluated),validator_receipt=receipt,reviewer_receipt=review,
                artifact=values["artifact"],reproduced_artifact=bytes(values["artifact"]),
                policy=POLICY,validator_code=VALIDATOR_CODE,current_rights=values["current_rights"],
                expected_plan_sha256=protocol.sha256,expected_validator_sha256=receipt.sha256,
                expected_reviewer_sha256=review.sha256,now=validated+timedelta(seconds=2)),selected


def assess(values=None,**changes):
    values=material()[0] if values is None else values
    return assess_independent_validation(**(values|changes))


class IndependentValidationTests(unittest.TestCase):
    def assert_denied(self,result,reason):
        self.assertFalse(result.research_ready)
        self.assertIn(reason,result.reasons)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.execution_authorized)
        self.assertFalse(result.signature_verified)

    def test_distinct_independent_evidence_qualifies_only_non_actionable_research(self):
        values,_=material()
        result=assess(values)
        self.assertEqual(result.status,ValidationStatus.RESEARCH_EVIDENCE_READY)
        self.assertTrue(result.research_ready)
        self.assertEqual(result.reasons,())
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.execution_authorized)
        self.assertFalse(result.signature_verified)
        self.assertFalse(result.actionable)
        self.assertEqual(result,assess(values))
        self.assertEqual(len(result.sha256),64)
        self.assertEqual(len(result.holdout_ledger_sha256),64)

    def test_f74_self_review_and_challenger_cannot_assert_validator_or_reviewer(self):
        values,_=material()
        plan=values["plan"]
        with self.assertRaises(ValueError):
            replace(plan,validator=replace(plan.validator,actor_id=plan.challenger.actor_id))
        with self.assertRaises(ValueError):
            replace(plan,reviewer=replace(plan.reviewer,actor_id=plan.validator.actor_id))
        with self.assertRaises(ValueError):
            replace(plan,validator=plan.challenger)
        with self.assertRaises(ValueError):
            replace(plan,validator_code_sha256=plan.manifest.code_sha256)
        receipt=replace(values["validator_receipt"],actor=replace(plan.validator,
                        actor_id=plan.challenger.actor_id))
        self.assert_denied(assess(values,validator_receipt=receipt,
                           expected_validator_sha256=receipt.sha256),ValidationReason.IDENTITY_MISMATCH)
        review=replace(values["reviewer_receipt"],actor=replace(plan.reviewer,
                       actor_id=plan.validator.actor_id))
        self.assert_denied(assess(values,reviewer_receipt=review,
                           expected_reviewer_sha256=review.sha256),ValidationReason.IDENTITY_MISMATCH)

    def test_f78_modified_validator_code_or_receipts_denied_even_after_rehash(self):
        values,_=material()
        self.assert_denied(assess(values,validator_code=VALIDATOR_CODE+b"x"),
                           ValidationReason.ARTIFACT_OR_POLICY_MISMATCH)
        for field in ("artifact_sha256","dataset_sha256","holdout_sha256","policy_sha256",
                      "validator_code_sha256","holdout_receipt_sha256"):
            receipt=replace(values["validator_receipt"],**{field:"0"*64})
            self.assert_denied(assess(values,validator_receipt=receipt),
                               ValidationReason.RECEIPT_PIN_MISMATCH)
            self.assert_denied(assess(values,validator_receipt=receipt,
                               expected_validator_sha256=receipt.sha256),
                               ValidationReason.VALIDATOR_EVIDENCE_MISMATCH)
        review=replace(values["reviewer_receipt"],validator_receipt_sha256="0"*64)
        self.assert_denied(assess(values,reviewer_receipt=review,
                           expected_reviewer_sha256=review.sha256),
                           ValidationReason.REVIEW_EVIDENCE_MISMATCH)

    def test_reproduction_mismatch_policy_and_artifact_bytes_denied(self):
        values,_=material()
        for changes in ({"artifact":b"modified"},{"policy":POLICY+b"modified"}):
            self.assert_denied(assess(values,**changes),ValidationReason.ARTIFACT_OR_POLICY_MISMATCH)
        self.assert_denied(assess(values,reproduced_artifact=b"different"),
                           ValidationReason.REPRODUCTION_MISMATCH)
        other=material(("2","4"))[0]["trials"]
        self.assert_denied(assess(values,reproduced_trials=other),
                           ValidationReason.REPRODUCTION_MISMATCH)

    def test_revoked_expired_or_missing_rights_and_model_revocation_denied(self):
        values,_=material()
        records=values["current_rights"]
        for status in (VerificationStatus.REVOKED,VerificationStatus.UNKNOWN):
            self.assert_denied(assess(values,current_rights=(replace(records[0],status=status),records[1])),
                               ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)
        self.assert_denied(assess(values,current_rights=()),
                           ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)
        self.assert_denied(assess(values,now=records[0].expires_at),
                           ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)
        manifest=values["plan"].manifest
        revoked=revoke_model(values["registry"],model_id=manifest.model_id,version=manifest.version,
                             expected_manifest_sha256=manifest.sha256,reason=RevocationReason.WITHDRAWN,
                             now=values["now"])
        self.assert_denied(assess(values,registry=revoked),
                           ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)

    def test_locked_holdout_claim_and_failed_holdout_never_ready(self):
        values,selected=material()
        self.assert_denied(assess(values,holdout_ledger=HoldoutLedger()),
                           ValidationReason.HOLDOUT_CLAIM_MISMATCH)
        self.assert_denied(assess(values,trials=selected),
                           ValidationReason.HOLDOUT_EVIDENCE_MISMATCH)
        failed,_=material(("-2","-1"))
        self.assertEqual(failed["trials"].holdout.status,HypothesisStatus.ABSTAIN)
        self.assert_denied(assess(failed),ValidationReason.HOLDOUT_NOT_QUALIFIED)

    def test_review_declined_expiry_and_chronology_fail_closed(self):
        values,_=material()
        for decision in (ReviewDecision.DECLINE,ReviewDecision.UNKNOWN):
            review=replace(values["reviewer_receipt"],decision=decision)
            self.assert_denied(assess(values,reviewer_receipt=review,
                               expected_reviewer_sha256=review.sha256),
                               ValidationReason.REVIEW_NOT_ACCEPTED)
        self.assert_denied(assess(values,now=values["plan"].expires_at),ValidationReason.STALE_PROTOCOL)
        late=replace(values["plan"],created_at=values["trials"].holdout.checked_at)
        self.assert_denied(assess(values,plan=late,expected_plan_sha256=late.sha256),
                           ValidationReason.CHRONOLOGY_MISMATCH)
        self.assert_denied(assess(values,expected_plan_sha256="0"*64),
                           ValidationReason.PLAN_PIN_MISMATCH)

    def test_holdout_scores_observed_before_independent_plan_cannot_be_relabelled(self):
        values,selected=material()
        held=values["trials"].holdout_trial
        # A challenger saw holdout scores exactly when the independent
        # protocol was recorded, then filed the trial later.
        early_scores=replace(held.scores,observed_at=values["plan"].created_at)
        early_trial=replace(held,scores=early_scores)
        early,ledger=evaluate_holdout(selected,HoldoutLedger(),early_trial,
            values["trials"].holdout_baseline,expected_plan_sha256=selected.plan.sha256,
            now=held.observed_at)
        validation=replace(values["validator_receipt"],
                           holdout_receipt_sha256=early.holdout.evidence_sha256)
        review=replace(values["reviewer_receipt"],validator_receipt_sha256=validation.sha256,
                       reproduced_holdout_receipt_sha256=early.holdout.evidence_sha256)
        result=assess(values,trials=early,reproduced_trials=replace(early),holdout_ledger=ledger,
                      validator_receipt=validation,reviewer_receipt=review,
                      expected_validator_sha256=validation.sha256,expected_reviewer_sha256=review.sha256)
        self.assert_denied(result,ValidationReason.CHRONOLOGY_MISMATCH)

    def test_exact_holdout_claim_identity_and_review_pins_checked(self):
        values,_=material()
        claim=values["holdout_ledger"].claims[0]
        for changes in ({"result_sha256":"0"*64},{"sample_ids":tuple(reversed(claim.sample_ids))},
                        {"scope":Scope("other",Environment.HISTORICAL)}):
            altered=HoldoutLedger((replace(claim,**changes),))
            self.assert_denied(assess(values,holdout_ledger=altered),
                               ValidationReason.HOLDOUT_CLAIM_MISMATCH)
        self.assert_denied(assess(values,expected_reviewer_sha256="0"*64),
                           ValidationReason.RECEIPT_PIN_MISMATCH)
        result=assess(values,registry=type(values["registry"])())
        self.assert_denied(result,ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)

    def test_constructor_rejects_untyped_roles_schema_and_digests(self):
        values,_=material()
        plan=values["plan"]
        for changes in ({"schema_version":True},{"protocol_id":"bad id"},
                        {"validator_code_sha256":"bad"},{"manifest":None},
                        {"challenger":object()}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(plan,**changes)
        for field,changes in (("validator_receipt",{"actor":plan.challenger}),
                              ("validator_receipt",{"holdout_status":"research"}),
                              ("reviewer_receipt",{"actor":plan.validator}),
                              ("reviewer_receipt",{"decision":"approve"})):
            with self.subTest(field=field,changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(values[field],**changes)
        with self.assertRaises(TypeError):
            assess(values,validator_receipt={"actor":"validator"})

    def test_historical_only_explicit_actor_and_bounded_opaque_bytes(self):
        values,_=material()
        plan=values["plan"]
        with self.assertRaises(ValueError):
            replace(plan.validator,scope=Scope("test",Environment.PAPER))
        with self.assertRaises(TypeError):
            replace(plan.validator,role="validator")
        with self.assertRaises(ValueError):
            replace(plan,expires_at=plan.created_at)
        for invalid in (b"",bytearray(b"policy"),b"x"*(1024*1024+1)):
            self.assert_denied(assess(values,policy=invalid),
                               ValidationReason.ARTIFACT_OR_POLICY_MISMATCH)


if __name__ == "__main__":
    unittest.main()

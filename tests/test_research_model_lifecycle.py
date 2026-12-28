"""Synthetic, non-actionable governance and rollback lineage regressions."""
from dataclasses import replace
from datetime import timedelta
import unittest
from unittest.mock import patch

from ai_quant.domain import Environment, Scope
from ai_quant.research_model_lifecycle import (
    GovernanceActor, LifecycleAction, LifecycleCommand, LifecycleEvidence,
    LifecycleHistory, LifecycleStatus, apply_lifecycle, assess_lifecycle,
    current_rights_sha256, holdout_ledger_sha256,
)
from ai_quant.research_model_registry import RevocationReason, ModelRegistry, revoke_model
from ai_quant.research_trial_control import HoldoutLedger
from ai_quant.source_policy import VerificationStatus
from tests import test_research_independent_validation as iv


def material(scores=("3","4")):
    v,_=iv.material(scores)
    proof=LifecycleEvidence(v["plan"],v["trials"],v["reproduced_trials"],v["validator_receipt"],
        v["reviewer_receipt"],v["artifact"],v["reproduced_artifact"],v["policy"],v["validator_code"])
    return v,proof


def empty(v):
    manifest=v["plan"].manifest
    return LifecycleHistory(manifest.scope,manifest.stream.venue,manifest.stream.instrument)


def command(history,v,proof,action=LifecycleAction.REVIEW,**changes):
    stamp=v["now"]
    manifest=v["plan"].manifest
    return replace(LifecycleCommand(1,"review-1",action,GovernanceActor("governance",history.scope),
        history.current_manifest_sha256,manifest.sha256,None if proof is None else proof.sha256,
        stamp,stamp+timedelta(seconds=30)),**changes)


def context(v,**changes):
    return dict(registry=v["registry"],holdout_ledger=v["holdout_ledger"],current_rights=v["current_rights"],
        expected_registry_sha256=v["registry"].sha256,
        expected_holdout_ledger_sha256=holdout_ledger_sha256(v["holdout_ledger"]),
        expected_rights_sha256=current_rights_sha256(v["current_rights"]),now=v["now"])|changes


def apply(history,cmd,v,proof,**changes):
    return apply_lifecycle(history,cmd,proof,expected_history_sha256=history.sha256,
                           expected_command_sha256=cmd.sha256,**context(v,**changes))


def inspect(history,v,proof,**changes):
    return assess_lifecycle(history,proof,expected_history_sha256=history.sha256,**context(v,**changes))


class LifecycleTests(unittest.TestCase):
    def test_independent_review_is_only_research_reference(self):
        v,proof=material(); history=empty(v); cmd=command(history,v,proof)
        reviewed=apply(history,cmd,v,proof)
        self.assertEqual(history.events,())
        self.assertEqual(reviewed.current_manifest_sha256,v["plan"].manifest.sha256)
        self.assertEqual(len(reviewed.events),1)
        result=inspect(reviewed,v,proof)
        self.assertEqual(result.status,LifecycleStatus.RESEARCH_REVIEWED)
        self.assertFalse(result.actionable)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.execution_authorized)
        self.assertFalse(result.signature_verified)
        self.assertEqual(result,inspect(reviewed,v,proof))

    def test_self_review_invalid_proof_mismatch_and_expiry_denied(self):
        v,p=material(); h=empty(v)
        for actor in (v["plan"].challenger,v["plan"].validator,v["plan"].reviewer):
            with self.assertRaises(ValueError):
                apply(h,command(h,v,p,actor=GovernanceActor(actor.actor_id,h.scope)),v,p)
        for changed in (replace(p,artifact=b"tampered"),replace(p,reproduced_artifact=b"tampered")):
            with self.assertRaises(ValueError):
                apply(h,command(h,v,changed),v,changed)
        failed,fp=material(("-2","-1"))
        with self.assertRaises(ValueError):
            apply(empty(failed),command(empty(failed),failed,fp),failed,fp)
        with self.assertRaises(ValueError):
            apply(h,command(h,v,p),v,p,now=v["now"]+timedelta(seconds=31))

    def test_f75_revocation_blocks_reference_and_retirement_preserves_history(self):
        v,p=material(); h=apply(empty(v),command(empty(v),v,p),v,p)
        rights=tuple(replace(row,status=VerificationStatus.REVOKED) for row in v["current_rights"])
        revoked=v|dict(current_rights=rights,now=v["now"]+timedelta(seconds=1))
        self.assertEqual(inspect(h,revoked,p).status,LifecycleStatus.UNAVAILABLE)
        manifest=v["plan"].manifest
        reg=revoke_model(v["registry"],model_id=manifest.model_id,version=manifest.version,
                         expected_manifest_sha256=manifest.sha256,reason=RevocationReason.WITHDRAWN,
                         now=revoked["now"])
        revoked=revoked|dict(registry=reg)
        self.assertEqual(inspect(h,revoked,p).status,LifecycleStatus.UNAVAILABLE)
        retire=command(h,revoked,None,LifecycleAction.RETIRE,command_id="retire-1")
        retired=apply(h,retire,revoked,None)
        self.assertEqual(retired.events[:-1],h.events)
        self.assertIsNone(retired.current_manifest_sha256)
        self.assertEqual(inspect(retired,revoked,None).status,LifecycleStatus.UNAVAILABLE)

    def test_f75_no_rollback_to_self_unreviewed_or_expired(self):
        v,p=material(); h=apply(empty(v),command(empty(v),v,p),v,p)
        v=v|dict(now=v["now"]+timedelta(seconds=1))
        with self.assertRaises(ValueError):
            apply(h,command(h,v,p,LifecycleAction.ROLLBACK,command_id="rollback"),v,p)
        with self.assertRaises(ValueError):
            apply(h,command(h,v,p,LifecycleAction.ROLLBACK,command_id="rollback",
                            target_manifest_sha256="0"*64),v,p)
        self.assertEqual(inspect(h,v,p,now=v["plan"].expires_at).status,LifecycleStatus.UNAVAILABLE)

    def test_f75_rollback_to_distinct_still_valid_prior_reference_only(self):
        first,p1=material()
        source=iv.models.fixture.fixture()
        independent=replace(source,stream=replace(source.stream,dataset_id="cv-fixture-second"),
            observations=tuple(replace(row,sample_id="second-"+row.sample_id,
                label=replace(row.label,target=not row.label.target)) for row in source.observations))
        original=iv.models.material
        # Change only test data generation, not any qualification evaluator.
        with patch.object(iv.models.fixture,"fixture",return_value=independent), patch.object(
                iv.models,"material",side_effect=lambda: original(model_id="second-model",artifact=b"second opaque candidate")):
            second,p2=material()
        registry=ModelRegistry(first["registry"].entries+second["registry"].entries)
        ledger=HoldoutLedger(first["holdout_ledger"].claims+second["holdout_ledger"].claims)
        rights=first["current_rights"]+second["current_rights"]
        first=first|dict(registry=registry,holdout_ledger=ledger,current_rights=rights)
        second=second|dict(registry=registry,holdout_ledger=ledger,current_rights=rights,
                           now=first["now"]+timedelta(seconds=1))
        base=empty(first)
        h1=apply(base,command(base,first,p1),first,p1)
        h2=apply(h1,command(h1,second,p2,command_id="review-2"),second,p2)
        m2=second["plan"].manifest
        stamp=second["now"]+timedelta(seconds=1)
        revoked_registry=revoke_model(registry,model_id=m2.model_id,version=m2.version,
            expected_manifest_sha256=m2.sha256,reason=RevocationReason.WITHDRAWN,now=stamp)
        restored_context=first|dict(registry=revoked_registry,now=stamp)
        self.assertEqual(inspect(h2,restored_context,p2).status,LifecycleStatus.UNAVAILABLE)
        rollback=command(h2,restored_context,p1,LifecycleAction.ROLLBACK,command_id="rollback-1")
        # A rehashed wrong proof must not substitute a historical candidate.
        changed=replace(p1,policy=b"changed")
        with self.assertRaises(ValueError):
            apply(h2,replace(rollback,proof_sha256=changed.sha256),restored_context,changed)
        restored=apply(h2,rollback,restored_context,p1)
        self.assertEqual(restored.events[:-1],h2.events)
        self.assertEqual(restored.current_manifest_sha256,first["plan"].manifest.sha256)
        self.assertEqual(inspect(restored,restored_context,p1).status,LifecycleStatus.RESEARCH_REVIEWED)
        self.assertFalse(inspect(restored,restored_context,p1).model_promoted)
        denied_rights=tuple(replace(row,status=VerificationStatus.REVOKED)
             if row in first["current_rights"][:2] else row for row in rights)
        unavailable=restored_context|dict(current_rights=denied_rights)
        with self.assertRaises(ValueError):
            apply(h2,rollback,unavailable,p1)
        expired=restored_context|dict(now=first["now"]+timedelta(seconds=31))
        with self.assertRaises(ValueError):
            apply(h2,command(h2,expired,p1,LifecycleAction.ROLLBACK,command_id="rollback-2"),expired,p1)

    def test_duplicate_and_pin_conflict_fail_closed(self):
        v,p=material(); base=empty(v); cmd=command(base,v,p); h=apply(base,cmd,v,p)
        with self.assertRaises(ValueError):
            apply(h,cmd,v,p)
        with self.assertRaises(ValueError):
            apply(h,command(h,v,p,command_id="review-2"),v,p)
        for key in ("expected_registry_sha256","expected_holdout_ledger_sha256","expected_rights_sha256"):
            with self.assertRaises(ValueError):
                apply(base,cmd,v,p,**{key:"0"*64})
            self.assertEqual(inspect(h,v,p,**{key:"0"*64}).status,LifecycleStatus.UNAVAILABLE)
        with self.assertRaises(ValueError):
            replace(h,events=h.events+h.events)

    def test_strict_types_wrong_scope_stale_context_and_history_pins(self):
        v,p=material(); base=empty(v); cmd=command(base,v,p); h=apply(base,cmd,v,p)
        for actor_id,scope in (("bad id",base.scope),("actor",Scope("fixture",Environment.PAPER))):
            with self.assertRaises(ValueError):
                GovernanceActor(actor_id,scope)
        for changes in ({"schema_version":True},{"action":"review"},{"actor":None},
                        {"target_manifest_sha256":"bad"},{"proof_sha256":None},
                        {"reviewed_at":cmd.expires_at},{"expires_at":cmd.reviewed_at+timedelta(days=2)}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(cmd,**changes)
        for changes in ({"trials":None},{"artifact":bytearray(b"fake")},{"policy":b""}):
            with self.assertRaises((ValueError,TypeError)):
                replace(p,**changes)
        with self.assertRaises(TypeError):
            current_rights_sha256([])
        with self.assertRaises(ValueError):
            current_rights_sha256(v["current_rights"]*2)
        with self.assertRaises(TypeError):
            holdout_ledger_sha256(None)
        with self.assertRaises(ValueError):
            apply(base,replace(cmd,actor=GovernanceActor("outside",Scope("other",Environment.HISTORICAL))),v,p)
        with self.assertRaises(ValueError):
            apply_lifecycle(base,cmd,p,expected_history_sha256="0"*64,
                            expected_command_sha256=cmd.sha256,**context(v))
        with self.assertRaises(ValueError):
            apply_lifecycle(base,cmd,p,expected_history_sha256=base.sha256,
                            expected_command_sha256="0"*64,**context(v))
        self.assertEqual(assess_lifecycle(h,p,expected_history_sha256="0"*64,
            **context(v)).status,LifecycleStatus.UNAVAILABLE)
        self.assertEqual(inspect(h,v,None).status,LifecycleStatus.UNAVAILABLE)
        self.assertEqual(inspect(h,v,replace(p,validator_code=b"changed")).status,LifecycleStatus.UNAVAILABLE)
        self.assertEqual(inspect(h,v,p,now=v["now"]-timedelta(seconds=1)).status,LifecycleStatus.UNAVAILABLE)
        self.assertEqual(inspect(h,v,p,registry=None).status,LifecycleStatus.UNAVAILABLE)
        with self.assertRaises(TypeError):
            assess_lifecycle(None,p,expected_history_sha256=h.sha256,**context(v))
        self.assertEqual(len(inspect(h,v,p).sha256),64)

    def test_event_shape_lineage_and_retirement_review_identity(self):
        v,p=material(); base=empty(v); h=apply(base,command(base,v,p),v,p); event=h.events[0]
        for changes in ({"command":None},{"validation_sha256":None},
                        {"protected_actors":("same","same","same")},
                        {"protected_actors":("governance","other","third")},
                        {"valid_until":event.recorded_at}):
            with self.subTest(changes=changes), self.assertRaises((TypeError,ValueError)):
                replace(event,**changes)
        for events in ([event],(object(),),(replace(event,previous_event_sha256="0"*64),)):
            with self.assertRaises((TypeError,ValueError)):
                replace(base,events=events)
        later=v|dict(now=v["now"]+timedelta(seconds=1))
        retire=command(h,later,None,LifecycleAction.RETIRE,command_id="retire")
        with self.assertRaises(ValueError):
            apply(h,retire,later,p)
        with self.assertRaises(ValueError):
            apply(h,replace(retire,actor=GovernanceActor(p.plan.challenger.actor_id,h.scope)),later,None)
        with self.assertRaises(ValueError):
            apply(h,replace(retire,target_manifest_sha256="0"*64),later,None)
        retired=apply(h,retire,later,None)
        with self.assertRaises(ValueError):
            replace(retired,events=(retired.events[-1],))
        with self.assertRaises(ValueError):
            replace(retired,events=(event,replace(retired.events[-1],protected_actors=("a","b","c"))))
        self.assertEqual(inspect(retired,later,None).status,LifecycleStatus.UNAVAILABLE)
        with self.assertRaises(ValueError):
            apply(base,command(base,v,p,reviewed_at=p.reviewer_receipt.reviewed_at),v,p)
        other=LifecycleHistory(base.scope,base.venue,"OTHER/AUD")
        with self.assertRaises(ValueError):
            apply(other,command(other,v,p),v,p)


    def test_rehashed_history_cannot_assert_false_historical_review(self):
        v,p=material(); h=apply(empty(v),command(empty(v),v,p),v,p)
        event=h.events[0]
        for changes in (
            {"validation_sha256":"0"*64},
            {"registry_sha256":"1"*64},
            {"ledger_sha256":"2"*64},
            {"rights_sha256":"3"*64},
            {"command":replace(event.command,
                reviewed_at=p.reviewer_receipt.reviewed_at-timedelta(seconds=1))},
            {"command":replace(event.command,
                reviewed_at=p.reviewer_receipt.reviewed_at-timedelta(seconds=2)),
                "recorded_at":p.reviewer_receipt.reviewed_at-timedelta(seconds=1)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(h,events=(replace(event,**changes),))


    def test_retained_historical_preimages_separate_from_current_revocation(self):
        v,p=material(); h=apply(empty(v),command(empty(v),v,p),v,p)
        event=h.events[0]
        self.assertEqual(event.recorded_registry,v["registry"])
        self.assertEqual(event.recorded_ledger,v["holdout_ledger"])
        self.assertEqual(event.recorded_rights,v["current_rights"])
        self.assertEqual(event.recorded_proof,p)
        for changes in ({"recorded_proof":None},
                        {"recorded_proof":replace(p,artifact=b"tampered")},
                        {"protected_actors":("other-a","other-b","other-c")}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(event,**changes)
        # The original historical review remains valid at its original time;
        # a later revocation is separately supplied and blocks current readiness.
        denied=tuple(replace(row,status=VerificationStatus.REVOKED)
                     for row in v["current_rights"])
        later=v|dict(current_rights=denied,now=v["now"]+timedelta(seconds=1))
        self.assertEqual(inspect(h,later,p).status,LifecycleStatus.UNAVAILABLE)
        self.assertEqual(inspect(replace(h,events=(replace(event),)),v,p).status,
                         LifecycleStatus.RESEARCH_REVIEWED)
        # Even a matching replacement context digest does not prove historical qualification.
        with self.assertRaisesRegex(ValueError,"historical qualification"):
            replace(event,recorded_rights=denied,rights_sha256=current_rights_sha256(denied))
        missing=HoldoutLedger()
        with self.assertRaisesRegex(ValueError,"historical qualification"):
            replace(event,recorded_ledger=missing,ledger_sha256=holdout_ledger_sha256(missing))
        with self.assertRaisesRegex(ValueError,"historical qualification"):
            replace(event,recorded_registry=ModelRegistry(),registry_sha256=ModelRegistry().sha256)
        with self.assertRaisesRegex(ValueError,"Historical qualification stream"):
            replace(h,instrument="OTHER/AUD")
        future=tuple(replace(row,verified_at=v["now"]+timedelta(seconds=2))
                     for row in v["current_rights"])
        with self.assertRaisesRegex(ValueError,"Current context pin or time"):
            replace(event,recorded_rights=future,rights_sha256=current_rights_sha256(future))

    def test_retirement_cannot_be_predated_or_retain_review_proof(self):
        v,p=material(); h=apply(empty(v),command(empty(v),v,p),v,p)
        later=v|dict(now=v["now"]+timedelta(seconds=1))
        retire=command(h,later,None,LifecycleAction.RETIRE,command_id="retire")
        retired=apply(h,retire,later,None)
        event=retired.events[-1]
        self.assertIsNone(event.recorded_proof)
        with self.assertRaisesRegex(ValueError,"cannot retain qualification"):
            replace(event,recorded_proof=p)
        with self.assertRaisesRegex(ValueError,"nonmonotonic"):
            replace(retired,events=(h.events[0],replace(event,command=replace(
                retire,reviewed_at=h.events[0].recorded_at-timedelta(microseconds=1)))))
        self.assertEqual(inspect(retired,later,None).status,LifecycleStatus.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()

"""Integrated F80 synthetic evidence chain; no promotion, orders or real data."""
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
import unittest

from ai_quant.research_adaptive_pipeline import (
    AdaptiveInputs, AdaptivePins, AdaptiveStatus, IncidentState,
    run_adaptive_pipeline, replay_adaptive_pipeline, hypothetical_outcome_pins,
)
from ai_quant.research_model_registry import (
    feature_schema_digest, partition_digest, rights_binding_digest,
)
from ai_quant.research_model_lifecycle import (
    LifecycleEvidence, current_rights_sha256, holdout_ledger_sha256,
)
from ai_quant.research_outcomes import OutcomeKind, OutcomeScope, OutcomePlan
from ai_quant.source_policy import VerificationStatus, RightsRequest, RightsRecord, DataPurpose
from ai_quant.research_knowledge import revoke_source, DispositionReason
from tests import test_research_challenger_fixture as trainer
from tests import test_research_independent_validation as iv
from tests import test_research_model_lifecycle as governance
from tests import test_research_dossier as dossier
from tests import test_research_outcomes as outcomes
from tests import test_research_validation as rv


def material(*,manifest_schema=2,manifest_created_at=None):
    # Fixture clock shifts only input generation, not evaluators.
    dataset=trainer.material()
    experiment=rv.plan(dataset)
    split=rv.qualify(dataset,experiment)
    p=trainer.policy(scope=iv.models.SCOPE)
    view=trainer.prepare(dataset,p)
    fit=trainer.fit(view,p,fitted_at=split.evaluated_at+timedelta(microseconds=1))
    original=iv.models.material
    def model():
        m=original(artifact=fit.challenger_artifact)
        # Source provenance is actual training code bytes, matching fit receipt.
        from ai_quant import research_challenger_fixture
        code=Path(research_challenger_fixture.__file__).read_bytes()
        created=manifest_created_at if manifest_created_at is not None else (
            fit.fitted_at+timedelta(microseconds=1) if manifest_schema==2 else m["manifest"].created_at)
        manifest=replace(m["manifest"],schema_version=manifest_schema,created_at=created,
                         code_sha256=sha256(code).hexdigest())
        return m|dict(manifest=manifest,code=code,expected_manifest_sha256=manifest.sha256)
    with patch.object(iv.models.fixture,"fixture",return_value=dataset),patch.object(iv.models,"material",side_effect=model):
        # Shift the synthetic registration/validation timestamps so fit precedes independent plan.
        v,_=iv.material()
    proof=LifecycleEvidence(v["plan"],v["trials"],v["reproduced_trials"],v["validator_receipt"],
        v["reviewer_receipt"],v["artifact"],v["reproduced_artifact"],v["policy"],v["validator_code"])
    # Dossier source fixture dates shifted to precede frozen experiment registration.
    start=rv.at(0)-timedelta(hours=2)
    with patch.object(dossier,"NOW",start),patch.object(dossier,"REGISTERED",start+timedelta(seconds=1)),patch.object(
            dossier,"PROVENANCE",replace(dossier.PROVENANCE,published_at=start-timedelta(days=2),observed_at=start-timedelta(days=1))),patch.object(
            dossier,"source",side_effect=lambda **kw: __import__("tests.test_research_knowledge",fromlist=["source"]).source(
                reviewed_at=start,expires_at=start+timedelta(days=10),**kw)):
        knowledge,claim,source_rights,submission=dossier.fixture()
    model_right=v["current_rights"][0]
    outcome_scope=replace(model_right.scope,source_id="fixture-independent-outcome")
    outcome_source=RightsRequest(outcome_scope,DataPurpose.INTERNAL_RESEARCH,"fixture-outcome-v1",
        "fixture-outcome-rights",sha256(b"distinct synthetic outcome rights").hexdigest())
    outcome_right=RightsRecord(1,outcome_scope,outcome_source.purpose,VerificationStatus.VERIFIED,
        outcome_source.terms_revision,outcome_source.evidence_id,outcome_source.evidence_sha256,
        model_right.verified_at,model_right.expires_at)
    rights=v["current_rights"]+source_rights+(outcome_right,)
    v=v|dict(current_rights=rights)
    base=governance.empty(v)
    history=governance.apply(base,governance.command(base,v,proof),v,proof)
    stamp=v["now"]+timedelta(seconds=1)
    manifest=v["plan"].manifest
    scope=OutcomeScope(manifest.scope,OutcomeKind.COUNTERFACTUAL)
    horizon=stamp+timedelta(seconds=1)
    proposal_pin,decision_pin=hypothetical_outcome_pins(claim.sha256,fit.sha256,
        manifest.sha256,history.events[-1].sha256,scope=scope,outcome_source=outcome_source,
        outcome_id="outcome-a",proposal_id="proposal-a",proposal_version=1,scenario_id="synthetic",
        decision_at=stamp,horizon_end=horizon,feature_digest=manifest.feature_schema_sha256,
        policy_digest=proof.plan.policy_sha256)
    plan=OutcomePlan(scope,"outcome-a","proposal-a",1,"synthetic",stamp,horizon,
                     manifest.sha256,manifest.feature_schema_sha256,proof.plan.policy_sha256,
                     proposal_pin,decision_pin)
    obs=replace(outcomes.observation(plan,observed=plan.horizon_end),
                source_id=f"{outcome_scope.source_id}-1")
    inputs=AdaptiveInputs(knowledge,claim,(submission,),dossier.LEARNER,rights,
        dataset,experiment,split,p,fit.fitted_at,v["registry"],v["holdout_ledger"],proof,history,
        outcome_source,plan,(obs,),IncidentState.CLEAR)
    pins=AdaptivePins.from_inputs(inputs,fit.sha256,training_view_sha256=view.sha256,expected_commitment_sha256=view.commitment.sha256,
        training_code_sha256=fit.code_sha256)
    return inputs,pins,plan.horizon_end


def repin(data,pins):
    return AdaptivePins.from_inputs(data,pins.training_receipt_sha256,
        training_view_sha256=pins.training_view_sha256,expected_commitment_sha256=pins.training_commitment_sha256,
        training_code_sha256=pins.training_code_sha256)


class AdaptivePipelineTests(unittest.TestCase):
    def test_actual_chain_and_restart(self):
        data,pins,now=material()
        result=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED)
        self.assertEqual(len(result.stage_sha256),6)
        self.assertFalse(result.actionable)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.release_qualified)
        self.assertFalse(result.execution_authorized)
        replay=replay_adaptive_pipeline(data,pins,result,expected_pins_sha256=pins.sha256,
                                        expected_receipt_sha256=result.sha256,now=now)
        self.assertEqual(replay,result)

    def test_open_incident_and_revoked_rights_stop_before_training(self):
        data,pins,now=material()
        for changed,expected in (
            (replace(data,incident=IncidentState.UNRESOLVED),AdaptiveStatus.INCIDENT_STOP),
            (replace(data,current_rights=tuple(replace(r,status=VerificationStatus.REVOKED)
                for r in data.current_rights)),AdaptiveStatus.SOURCE_STOP),
        ):
            repins=repin(changed,pins)
            result=run_adaptive_pipeline(changed,repins,expected_pins_sha256=repins.sha256,now=now)
            self.assertEqual(result.status,expected)
            self.assertNotIn("training",dict(result.stage_sha256))

    def test_changed_outcomes_scope_and_exact_pins_deny(self):
        data,pins,now=material()
        result=run_adaptive_pipeline(data,pins,expected_pins_sha256="0"*64,now=now)
        self.assertEqual(result.status,AdaptiveStatus.PIN_STOP)
        changed=replace(data,outcome_plan=replace(data.outcome_plan,model_digest="0"*64))
        repins=repin(changed,pins)
        self.assertEqual(run_adaptive_pipeline(changed,repins,expected_pins_sha256=repins.sha256,
                    now=now).status,AdaptiveStatus.OUTCOME_STOP)
        pending=replace(data,outcome_observations=())
        pin=repin(pending,pins)
        self.assertEqual(run_adaptive_pipeline(pending,pin,expected_pins_sha256=pin.sha256,
                    now=now).status,AdaptiveStatus.OUTCOME_STOP)

    def test_training_projection_and_failed_candidate_are_stops(self):
        data,pins,now=material()
        for key in ("training_view_sha256","training_commitment_sha256","training_code_sha256","training_receipt_sha256"):
            changed=replace(pins,**{key:"0"*64})
            result=run_adaptive_pipeline(data,changed,expected_pins_sha256=changed.sha256,now=now)
            self.assertEqual(result.status,AdaptiveStatus.TRAINING_STOP)
        policy=replace(data.training_policy,min_improvement=Fraction(1,2))
        changed=replace(data,training_policy=policy)
        view=trainer.prepare(changed.dataset,policy)
        fit=trainer.fit(view,policy,fitted_at=changed.fitted_at)
        pin=AdaptivePins.from_inputs(changed,fit.sha256,training_view_sha256=view.sha256,
            expected_commitment_sha256=view.commitment.sha256,training_code_sha256=fit.code_sha256)
        result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.TRAINING_STOP)
        self.assertEqual(dict(result.stage_sha256)["training"],fit.sha256)
        self.assertNotIn("independent-validation",dict(result.stage_sha256))

    def test_validation_and_governance_do_not_inherit_readiness(self):
        data,pins,now=material()
        changes=(
            (replace(data,validation=replace(data.validation,validator_code=b"different validator")),
             AdaptiveStatus.VALIDATION_STOP),
            (replace(data,history=replace(data.history,events=())),AdaptiveStatus.REVIEW_STOP),
            (replace(data,validation=replace(data.validation,artifact=b"other candidate")),
             AdaptiveStatus.VALIDATION_STOP),
            (replace(data,submissions=()),AdaptiveStatus.SOURCE_STOP),
        )
        for changed,expected in changes:
            pin=repin(changed,pins)
            result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
            self.assertEqual(result.status,expected)
            self.assertFalse(result.model_promoted)
            self.assertNotIn("hypothetical-outcome",dict(result.stage_sha256))

    def test_replay_cannot_clear_incident_or_accept_tampered_receipt(self):
        data,pins,now=material()
        result=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
        for previous in (replace(result,stage_sha256=result.stage_sha256[:-1]),
                         replace(result,status=AdaptiveStatus.VALIDATION_STOP)):
            replay=replay_adaptive_pipeline(data,pins,previous,expected_pins_sha256=pins.sha256,
                expected_receipt_sha256=previous.sha256,now=now)
            self.assertEqual(replay.status,AdaptiveStatus.PIN_STOP)
        changed=replace(data,incident=IncidentState.UNRESOLVED)
        pin=repin(changed,pins)
        self.assertNotEqual(pin.sha256,pins.sha256)
        replay=replay_adaptive_pipeline(changed,pin,result,expected_pins_sha256=pin.sha256,
            expected_receipt_sha256=result.sha256,now=now)
        self.assertEqual(replay.status,AdaptiveStatus.INCIDENT_STOP)
        later=replay_adaptive_pipeline(data,pins,result,expected_pins_sha256=pins.sha256,
            expected_receipt_sha256=result.sha256,now=now+timedelta(seconds=1))
        self.assertEqual(later.status,AdaptiveStatus.PIN_STOP)

    def test_unknown_missing_inputs_invalid_scope_and_conflicting_outcome_reject(self):
        data,pins,now=material()
        for changes in ({"dataset":None},{"incident":"clear"},{"outcome_observations":[]},
                        {"learner_id":"bad id"},{"fitted_at":now.replace(tzinfo=None)}):
            with self.assertRaises((TypeError,ValueError)):
                replace(data,**changes)
        with self.assertRaises(ValueError):
            replace(pins,dataset_sha256="bad")
        with self.assertRaises(TypeError):
            run_adaptive_pipeline(None,pins,expected_pins_sha256=pins.sha256,now=now)
        with self.assertRaises(TypeError):
            AdaptivePins.from_inputs(None,pins.training_receipt_sha256,
                training_view_sha256=pins.training_view_sha256,expected_commitment_sha256=pins.training_commitment_sha256,
        training_code_sha256=pins.training_code_sha256)
        wrong=replace(data,outcome_plan=replace(data.outcome_plan,scope=outcomes.PAPER))
        pin=repin(wrong,pins)
        self.assertEqual(run_adaptive_pipeline(wrong,pin,expected_pins_sha256=pin.sha256,now=now).status,
                         AdaptiveStatus.OUTCOME_STOP)
        duplicate=replace(data,outcome_observations=data.outcome_observations+(
            replace(data.outcome_observations[0],evidence_digest="0"*64),))
        pin=repin(duplicate,pins)
        self.assertEqual(run_adaptive_pipeline(duplicate,pin,expected_pins_sha256=pin.sha256,now=now).status,
                         AdaptiveStatus.OUTCOME_STOP)


    def test_holdout_substitution_cannot_reissue_the_independent_commitment(self):
        data,pins,now=material()
        from decimal import Decimal
        # A newly frozen corpus with changed holdout values has the same
        # training rows but a different independently bound projection.
        changed_dataset=replace(data.dataset,observations=tuple(
            replace(row,features=(replace(row.features[0],value=Decimal("999999999999")),),
                    label=replace(row.label,target=not row.label.target))
            if row.sample_id.startswith("hold-") else row for row in data.dataset.observations))
        experiment=rv.plan(changed_dataset); split=rv.qualify(changed_dataset,experiment)
        projected=trainer.prepare(changed_dataset,data.training_policy)
        changed=replace(data,dataset=changed_dataset,experiment=experiment,split=split)
        fit=trainer.fit(projected,data.training_policy,fitted_at=data.fitted_at)
        self.assertNotEqual(projected.commitment.sha256,pins.training_commitment_sha256)
        # A substituted view and fit receipt can be internally self-consistent;
        # the original independently retained commitment must still reject them.
        pin=AdaptivePins.from_inputs(changed,fit.sha256,training_view_sha256=projected.sha256,
            expected_commitment_sha256=pins.training_commitment_sha256,training_code_sha256=fit.code_sha256)
        result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.TRAINING_STOP)
        self.assertNotIn("training",dict(result.stage_sha256))
        replaced=replace(pin,training_commitment_sha256=projected.commitment.sha256)
        result=run_adaptive_pipeline(changed,replaced,expected_pins_sha256=pins.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.PIN_STOP)

    def test_historical_review_preimages_survive_new_current_registry_context(self):
        data,pins,now=material()
        event=data.history.events[-1]
        self.assertEqual(event.recorded_registry,data.model_registry)
        self.assertEqual(event.recorded_ledger,data.holdout_ledger)
        self.assertEqual(event.recorded_proof,data.validation)
        self.assertEqual(event.recorded_rights,data.current_rights)
        from ai_quant.research_model_registry import register_model
        new=iv.models.material(model_id="later-opaque-model",artifact=b"unrelated opaque synthetic model")
        new["now"]=now
        current=register_model(data.model_registry,**new)
        changed=replace(data,model_registry=current)
        pin=repin(changed,pins)
        result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED)
        self.assertNotEqual(dict(result.stage_sha256)["independent-validation"],event.validation_sha256)
        self.assertEqual(data.history.events[-1].recorded_registry.sha256,event.registry_sha256)
        with self.assertRaises(ValueError):
            replace(event,recorded_registry=current)
        with self.assertRaises(ValueError):
            replace(event,validation_sha256="0"*64)

    def test_source_dossier_provenance_cannot_be_promoted_into_training_data(self):
        data,pins,now=material()
        row=data.dataset.observations[0]
        feature=replace(row.features[0],source_sha256=data.knowledge.entries[0].source.content_sha256)
        changed=replace(data,dataset=replace(data.dataset,
            observations=(replace(row,features=(feature,)),*data.dataset.observations[1:])))
        pin=repin(changed,pins)
        result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
        self.assertEqual(result.status,AdaptiveStatus.SOURCE_STOP)
        self.assertNotIn("training",dict(result.stage_sha256))


    def test_historical_claim_and_separate_training_rights_are_required(self):
        data,pins,now=material()
        # Rights asserted after the original experiment registration may be
        # valid now, but cannot retrospectively qualify its research claim.
        source_ids={citation.source_id for claim in data.dossier.claims for citation in claim.citations}
        later_records=tuple(replace(r,verified_at=now-timedelta(seconds=1))
            if r.scope.source_id in source_ids else r for r in data.current_rights)
        missing_training=tuple(replace(r,status=VerificationStatus.REVOKED)
            if r.purpose.value=="training" else r for r in data.current_rights)
        for changed in (replace(data,current_rights=later_records),
                        replace(data,current_rights=missing_training),
                        replace(data,submissions=data.submissions*2)):
            pin=repin(changed,pins)
            result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
            self.assertEqual(result.status,AdaptiveStatus.SOURCE_STOP)
            self.assertEqual(result.stage_sha256,())

    def test_exact_replay_rejects_equal_comparing_list_and_untyped_receipt(self):
        data,pins,now=material()
        result=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
        # Canonical JSON represents tuples/lists as arrays, but the typed
        # historical receipt must still have its original immutable shape.
        changed=replace(result,stage_sha256=list(result.stage_sha256))
        self.assertEqual(changed.sha256,result.sha256)
        replay=replay_adaptive_pipeline(data,pins,changed,expected_pins_sha256=pins.sha256,
            expected_receipt_sha256=result.sha256,now=now)
        self.assertEqual(replay.status,AdaptiveStatus.PIN_STOP)
        with self.assertRaises(TypeError):
            replay_adaptive_pipeline(data,pins,None,expected_pins_sha256=pins.sha256,
                expected_receipt_sha256=result.sha256,now=now)


    def test_rehashed_proposal_version_scenario_horizon_and_stage_evidence_alias_block(self):
        data,pins,now=material()
        baseline=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
        self.assertEqual(baseline.status,AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED)
        for changes in ({"proposal_version":2},{"scenario_id":"different"},
                        {"horizon_end":data.outcome_plan.horizon_end+timedelta(microseconds=1)}):
            plan=replace(data.outcome_plan,**changes)
            obs=replace(data.outcome_observations[0],plan_digest=plan.digest,observed_at=plan.horizon_end)
            changed=replace(data,outcome_plan=plan,outcome_observations=(obs,))
            pin=repin(changed,pins)
            result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=plan.horizon_end)
            self.assertEqual(result.status,AdaptiveStatus.OUTCOME_STOP)
        stage_pin=dict(baseline.stage_sha256)["training"]
        obs=data.outcome_observations[0]
        for changed_obs in (replace(obs,evidence_digest=stage_pin),
                            replace(obs,attribution=replace(obs.attribution,gross_evidence_digest=stage_pin))):
            changed=replace(data,outcome_observations=(changed_obs,))
            pin=repin(changed,pins)
            result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
            self.assertEqual(result.status,AdaptiveStatus.OUTCOME_STOP)


    def test_pipeline_requires_completed_manifest_and_actual_precreation_fit(self):
        for options in ({"manifest_schema":1},{"manifest_created_at":rv.at(42)}):
            data,pins,now=material(**options)
            result=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
            self.assertEqual(result.status,AdaptiveStatus.VALIDATION_STOP)
            self.assertIn("training",dict(result.stage_sha256))
        data,pins,now=material()
        manifest=data.validation.plan.manifest
        self.assertEqual(manifest.schema_version,2)
        self.assertLessEqual(data.split.evaluated_at,data.fitted_at)
        self.assertLess(data.fitted_at,manifest.created_at)
        self.assertLess(manifest.created_at,data.model_registry.entries[0].registered_at)

    def test_independent_outcome_source_rights_and_scope_required(self):
        data,pins,now=material()
        source=data.outcome_source
        record=next(r for r in data.current_rights if r.scope==source.scope)
        # Research model and outcome source cannot share the same source identity.
        model_source=data.model_registry.entries[0].rights_requests[0]
        wrong_event=replace(data.outcome_observations[0],source_id="fixture-other-source-1")
        for changed in (
            replace(data,outcome_source=model_source),
            replace(data,outcome_observations=(wrong_event,)),
            replace(data,current_rights=tuple(r for r in data.current_rights if r!=record)),
            replace(data,current_rights=tuple(replace(r,status=VerificationStatus.REVOKED)
                if r==record else r for r in data.current_rights)),
            replace(data,current_rights=tuple(replace(r,verified_at=now)
                if r==record else r for r in data.current_rights)),
            replace(data,outcome_source=replace(source,scope=replace(source.scope,venue_entity="fixture-unrelated"))),
        ):
            pin=repin(changed,pins)
            result=run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,now=now)
            self.assertEqual(result.status,AdaptiveStatus.OUTCOME_STOP)
        self.assertEqual(run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now).status,
                         AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED)

    def test_all_prior_stage_and_raw_lineage_hashes_excluded_from_outcome_receipts(self):
        data,pins,now=material()
        baseline=run_adaptive_pipeline(data,pins,expected_pins_sha256=pins.sha256,now=now)
        earlier=tuple(value for name,value in baseline.stage_sha256 if name!="hypothetical-outcome")+(
            pins.training_commitment_sha256,pins.training_code_sha256,data.validation.plan.manifest.sha256,
            data.knowledge.entries[0].source.content_sha256,data.dataset.observations[0].label.source_sha256,
            data.validation.trials.holdout_trial.evidence_sha256,data.history.events[-1].validation_sha256,
        )
        original=data.outcome_observations[0]
        for digest in earlier:
            for obs in (replace(original,evidence_digest=digest),
                        replace(original,attribution=replace(original.attribution,net_evidence_digest=digest))):
                changed=replace(data,outcome_observations=(obs,))
                pin=repin(changed,pins)
                self.assertEqual(run_adaptive_pipeline(changed,pin,expected_pins_sha256=pin.sha256,
                    now=now).status,AdaptiveStatus.OUTCOME_STOP)


    def test_hypothetical_pin_requires_exact_declared_context(self):
        data,pins,now=material()
        plan=data.outcome_plan
        args=dict(scope=plan.scope,outcome_source=data.outcome_source,outcome_id=plan.outcome_id,
            proposal_id=plan.proposal_id,proposal_version=plan.proposal_version,scenario_id=plan.scenario_id,
            decision_at=plan.decision_at,horizon_end=plan.horizon_end,feature_digest=plan.feature_digest,
            policy_digest=plan.policy_digest)
        def bind(**changes):
            return hypothetical_outcome_pins(data.dossier.sha256,pins.training_receipt_sha256,
                data.validation.plan.manifest.sha256,data.history.events[-1].sha256,**(args|changes))
        self.assertEqual(bind(),(plan.proposal_digest,plan.decision_digest))
        for changes in ({"outcome_source":None},{"proposal_version":True},
                        {"horizon_end":plan.decision_at},{"scope":outcomes.PAPER}):
            with self.assertRaises((TypeError,ValueError)):
                bind(**changes)
        for changes in ({"outcome_id":"other-outcome"},{"proposal_version":2},{"scenario_id":"other"},
                        {"horizon_end":plan.horizon_end+timedelta(seconds=1)},
                        {"outcome_source":replace(data.outcome_source,scope=replace(
                             data.outcome_source.scope,source_id="fixture-different-outcome"))}):
            self.assertNotEqual(bind(**changes),(plan.proposal_digest,plan.decision_digest))



if __name__ == "__main__":
    unittest.main()

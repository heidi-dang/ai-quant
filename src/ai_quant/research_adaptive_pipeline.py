"""Bounded WP96 historical synthetic evidence composition; partial F80 only.

Dossier text remains research-only: it is never used as training data. The
trainer receives only the independently pinned chronological projection and
has separate synthetic dataset rights. A hypothetical outcome is not a
paper order, fill, live signal or recommendation. Fixture pins are not
authenticated authority. No signing, durable incident service, automatic
retraining from outcomes, release or promotion is performed.
"""
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from enum import Enum
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time
from ai_quant.research_knowledge import KnowledgeRegistry
from ai_quant.research_dossier import PractitionerDossier, ExerciseSubmission, assess_dossier
from ai_quant.source_policy import (RightsRecord, RightsRequest, DataPurpose, MarketProduct,
                                    SourceOrigin, evaluate_source_rights)
from ai_quant.research_validation import SyntheticDataset, ExperimentPlan, SplitReceipt
from ai_quant.research_challenger_fixture import (
    ChallengerPolicy, ChallengerStatus, prepare_training_view, fit_challenger,
)
from ai_quant.research_model_registry import ModelRegistry, ModelState, ModelCompatibility, assess_model
from ai_quant.research_trial_control import HoldoutLedger
from ai_quant.research_model_lifecycle import (
    LifecycleEvidence, LifecycleHistory, LifecycleStatus, assess_lifecycle,
    current_rights_sha256, holdout_ledger_sha256,
)
from ai_quant.research_outcomes import (
    OutcomeKind, OutcomeScope, OutcomePlan, OutcomeObservation, PinnedPlan, PinnedObservation, replay_outcomes,
)

_SHA=re.compile(r"[a-f0-9]{64}")
_ID=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MAX_EVENTS=64


def _digest(value):
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _identity(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded pipeline identity required")


def _exact_match(expected,supplied):
    if type(expected) is not type(supplied):
        return False
    if is_dataclass(expected):
        return all(_exact_match(getattr(expected,f.name),getattr(supplied,f.name))
                   for f in fields(expected))
    if type(expected) is tuple:
        return len(expected)==len(supplied) and all(
            _exact_match(a,b) for a,b in zip(expected,supplied,strict=True))
    return expected==supplied


class IncidentState(Enum):
    CLEAR="no-unresolved-fixture-incident"
    UNRESOLVED="unresolved-incident-stop"


@dataclass(frozen=True, slots=True)
class AdaptiveInputs:
    knowledge: KnowledgeRegistry
    dossier: PractitionerDossier
    submissions: tuple[ExerciseSubmission,...]
    learner_id: str
    current_rights: tuple[RightsRecord,...]
    dataset: SyntheticDataset
    experiment: ExperimentPlan
    split: SplitReceipt
    training_policy: ChallengerPolicy
    fitted_at: datetime
    model_registry: ModelRegistry
    holdout_ledger: HoldoutLedger
    validation: LifecycleEvidence
    history: LifecycleHistory
    outcome_source: RightsRequest
    outcome_plan: OutcomePlan
    outcome_observations: tuple[OutcomeObservation,...]
    incident: IncidentState

    def __post_init__(self):
        for val,kind in ((self.knowledge,KnowledgeRegistry),(self.dossier,PractitionerDossier),
                         (self.dataset,SyntheticDataset),(self.experiment,ExperimentPlan),
                         (self.split,SplitReceipt),(self.training_policy,ChallengerPolicy),
                         (self.model_registry,ModelRegistry),(self.holdout_ledger,HoldoutLedger),
                         (self.validation,LifecycleEvidence),(self.history,LifecycleHistory),
                         (self.outcome_source,RightsRequest),(self.outcome_plan,OutcomePlan),(self.incident,IncidentState)):
            if type(val) is not kind:
                raise TypeError("Explicit immutable pipeline preimages required")
        for values,kind in ((self.submissions,ExerciseSubmission),(self.outcome_observations,OutcomeObservation)):
            if type(values) is not tuple or len(values)>_MAX_EVENTS or any(type(v) is not kind for v in values):
                raise ValueError("Bounded immutable pipeline observations required")
        _identity(self.learner_id)
        current_rights_sha256(self.current_rights)
        object.__setattr__(self,"fitted_at",utc_time(self.fitted_at))


@dataclass(frozen=True, slots=True)
class AdaptivePins:
    knowledge_sha256: str
    dossier_sha256: str
    submissions_sha256: str
    rights_sha256: str
    dataset_sha256: str
    experiment_sha256: str
    split_sha256: str
    training_policy_sha256: str
    training_view_sha256: str
    training_commitment_sha256: str
    training_code_sha256: str
    training_receipt_sha256: str
    model_registry_sha256: str
    holdout_ledger_sha256: str
    validation_sha256: str
    history_sha256: str
    outcome_source_sha256: str
    outcome_plan_sha256: str
    outcome_observations_sha256: str
    run_context_sha256: str

    def __post_init__(self):
        for field in fields(self):
            _digest(getattr(self,field.name))

    @classmethod
    def from_inputs(cls,inputs,training_receipt_sha256,*,training_view_sha256,expected_commitment_sha256,training_code_sha256):
        """Construct content pins for a fixture custodian, not independent authority.

        The commitment pin is retained independently at the trusted projection
        boundary before fitting, never generated from a later supplied view.
        """
        if type(inputs) is not AdaptiveInputs:
            raise TypeError("Typed pipeline preimages required")
        return cls(inputs.knowledge.sha256,inputs.dossier.sha256,
            canonical_hash({"kind":"adaptive-submissions-v1","learner":inputs.learner_id,
                "submissions":[s.work_sha256 for s in inputs.submissions]}),
            current_rights_sha256(inputs.current_rights),inputs.dataset.sha256,inputs.experiment.sha256,
            inputs.split.provenance_sha256,inputs.training_policy.sha256,training_view_sha256,
            expected_commitment_sha256,training_code_sha256,training_receipt_sha256,inputs.model_registry.sha256,
            holdout_ledger_sha256(inputs.holdout_ledger),inputs.validation.sha256,inputs.history.sha256,
            _source_pin(inputs.outcome_source),inputs.outcome_plan.digest,canonical_hash({"kind":"adaptive-outcomes-v1",
                "observations":[o.digest for o in inputs.outcome_observations]}),
            canonical_hash({"kind":"adaptive-run-context-v1","incident":inputs.incident.value,
                            "fitted_at":inputs.fitted_at}))

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-adaptive-pins-v1",
                               "pins":{f.name:getattr(self,f.name) for f in fields(self)}})


def _source_pin(request):
    if type(request) is not RightsRequest:
        raise TypeError("Explicit independent synthetic outcome source required")
    return canonical_hash({"kind":"adaptive-counterfactual-source-v1","scope":request.scope.to_dict(),
        "schema_version":request.schema_version,"purpose":request.purpose.value,
        "terms_revision":request.terms_revision,"evidence_id":request.evidence_id,
        "evidence_sha256":request.evidence_sha256})


def hypothetical_outcome_pins(dossier_sha256,training_sha256,manifest_sha256,review_event_sha256,
                              *,scope,outcome_source,outcome_id,proposal_id,proposal_version,
                              scenario_id,decision_at,horizon_end,feature_digest,policy_digest):
    """Bind the full declared hypothetical proposal and independent source."""
    for pin in (dossier_sha256,training_sha256,manifest_sha256,review_event_sha256,feature_digest,policy_digest):
        _digest(pin)
    for identity in (outcome_id,proposal_id,scenario_id):
        _identity(identity)
    if type(scope) is not OutcomeScope or scope.kind is not OutcomeKind.COUNTERFACTUAL:
        raise ValueError("Explicit historical counterfactual scope required")
    if type(proposal_version) is not int or not 1<=proposal_version<=2**63-1:
        raise ValueError("Explicit positive proposal version required")
    stamp,horizon=utc_time(decision_at),utc_time(horizon_end)
    if horizon<=stamp:
        raise ValueError("Explicit future outcome horizon required")
    proposal=canonical_hash({"kind":"synthetic-adaptive-hypothesis-v2","dossier":dossier_sha256,
        "training":training_sha256,"manifest":manifest_sha256,"scope":scope.to_dict(),
        "outcome_source":_source_pin(outcome_source),"outcome_id":outcome_id,
        "proposal_id":proposal_id,"proposal_version":proposal_version,"scenario_id":scenario_id,
        "decision_at":stamp,"horizon_end":horizon,"feature_digest":feature_digest,"policy_digest":policy_digest})
    decision=canonical_hash({"kind":"synthetic-adaptive-counterfactual-context-v2",
                             "proposal":proposal,"review_event":review_event_sha256,"decision_at":stamp})
    return proposal,decision


def _earlier_evidence(inputs,pins,fit,view,manifest,stages):
    """Earlier identities cannot double as independent outcome or cost receipts."""
    earlier={value for _,value in stages}
    earlier.update(getattr(pins,f.name) for f in fields(pins) if not f.name.startswith("outcome_"))
    earlier.update(value for f in fields(manifest) if type(value:=getattr(manifest,f.name)) is str
                   and _SHA.fullmatch(value))
    earlier.update((manifest.sha256,fit.training_sha256,fit.baseline_artifact_sha256,
                    fit.challenger_artifact_sha256,view.sha256,view.commitment.sha256))
    for entry in inputs.knowledge.entries:
        item=entry.source
        earlier.update((item.sha256,item.content_sha256,item.rights_evidence_sha256,item.review_evidence_sha256))
    for row in inputs.dataset.observations:
        earlier.add(row.label.source_sha256)
        earlier.update(f.source_sha256 for f in row.features)
    for submission in inputs.submissions:
        earlier.update((submission.work_sha256,submission.exercise_sha256))
    for right in inputs.current_rights:
        earlier.update((right.sha256,right.evidence_sha256))
    proof=inputs.validation
    earlier.update((proof.plan.sha256,proof.validator_receipt.sha256,proof.reviewer_receipt.sha256))
    for trials in (proof.trials,proof.reproduced_trials):
        earlier.add(trials.plan.sha256)
        for scores in (trials.development_baseline,trials.holdout_baseline):
            if scores is not None:
                earlier.update((scores.sha256,scores.source_sha256))
        for trial in (*trials.trials,trials.holdout_trial):
            if trial is not None:
                earlier.update((trial.sha256,trial.evidence_sha256))
                if trial.scores is not None:
                    earlier.update((trial.scores.sha256,trial.scores.source_sha256))
        for result in (trials.selection,trials.holdout):
            if result is not None:
                earlier.add(result.evidence_sha256)
    for event in inputs.history.events:
        earlier.update((event.sha256,event.command.sha256,event.validation_sha256,
                        event.registry_sha256,event.ledger_sha256,event.rights_sha256))
    return earlier



class AdaptiveStatus(Enum):
    RESEARCH_CHAIN_REPRODUCED="non-actionable-research-chain-reproduced"
    PIN_STOP="pin-mismatch-stop"
    INCIDENT_STOP="unresolved-incident-stop"
    SOURCE_STOP="source-rights-or-claim-stop"
    TRAINING_STOP="training-failed-or-unavailable-stop"
    VALIDATION_STOP="independent-validation-stop"
    REVIEW_STOP="governance-review-stop"
    OUTCOME_STOP="hypothetical-outcome-stop"


@dataclass(frozen=True, slots=True)
class AdaptiveReceipt:
    status: AdaptiveStatus
    pins_sha256: str
    checked_at: datetime
    incident: IncidentState
    stage_sha256: tuple[tuple[str,str],...]

    @property
    def actionable(self): return False
    @property
    def model_promoted(self): return False
    @property
    def release_qualified(self): return False
    @property
    def execution_authorized(self): return False

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-adaptive-pipeline-v1","status":self.status.value,
            "pins":self.pins_sha256,"checked_at":self.checked_at,"incident":self.incident.value,
            "stages":self.stage_sha256})


def run_adaptive_pipeline(inputs,pins,*,expected_pins_sha256,now):
    """Reproduce stage evidence from actual typed producers, stopping on gaps."""
    if type(inputs) is not AdaptiveInputs or type(pins) is not AdaptivePins:
        raise TypeError("Exact pipeline inputs and independently pinned context required")
    _digest(expected_pins_sha256)
    checked=utc_time(now)
    stages=[]
    def finish(status):
        return AdaptiveReceipt(status,pins.sha256,checked,inputs.incident,tuple(stages))
    if pins.sha256!=expected_pins_sha256 or pins!=AdaptivePins.from_inputs(inputs,
            pins.training_receipt_sha256,training_view_sha256=pins.training_view_sha256,
            expected_commitment_sha256=pins.training_commitment_sha256,training_code_sha256=pins.training_code_sha256):
        return finish(AdaptiveStatus.PIN_STOP)
    if inputs.incident is not IncidentState.CLEAR:
        return finish(AdaptiveStatus.INCIDENT_STOP)
    scope=inputs.dossier.scope
    manifest=inputs.validation.plan.manifest
    try:
        dossier=assess_dossier(inputs.knowledge,inputs.dossier,inputs.current_rights,inputs.submissions,
            expected_dossier_sha256=pins.dossier_sha256,expected_registry_sha256=pins.knowledge_sha256,
            expected_learner_id=inputs.learner_id,now=checked)
        if (not dossier.synthetic_exercises_complete or scope!=inputs.training_policy.scope
                or scope!=manifest.scope or inputs.dossier.reviewed_at>inputs.experiment.registered_at
                or any(s.submitted_at>inputs.experiment.registered_at for s in inputs.submissions)):
            return finish(AdaptiveStatus.SOURCE_STOP)
        historical_claim=assess_dossier(inputs.knowledge,inputs.dossier,inputs.current_rights,
            inputs.submissions,expected_dossier_sha256=pins.dossier_sha256,
            expected_registry_sha256=pins.knowledge_sha256,expected_learner_id=inputs.learner_id,
            now=inputs.experiment.registered_at)
        if not historical_claim.synthetic_exercises_complete:
            return finish(AdaptiveStatus.SOURCE_STOP)
        # Knowledge source contents have no training permission in the existing contract.
        # They remain citation material, not feature values or label provenance.
        knowledge_pins={pin for e in inputs.knowledge.entries
                        for pin in (e.source.sha256,e.source.content_sha256)}
        if any(row.label.source_sha256 in knowledge_pins or any(f.source_sha256 in knowledge_pins
                for f in row.features) for row in inputs.dataset.observations):
            return finish(AdaptiveStatus.SOURCE_STOP)
        model=assess_model(inputs.model_registry,model_id=manifest.model_id,version=manifest.version,
            expected_manifest_sha256=manifest.sha256,compatibility=ModelCompatibility.from_manifest(manifest),
            current_rights=inputs.current_rights,now=checked)
        if model.state is not ModelState.RESEARCH_EVIDENCE:
            return finish(AdaptiveStatus.SOURCE_STOP)
        stages.append(("source-claim",canonical_hash({"kind":"adaptive-scoped-claim-experiment-v1",
            "current_claim":dossier.provenance_sha256,"historical_claim":historical_claim.provenance_sha256,
            "dossier":pins.dossier_sha256,"dataset":pins.dataset_sha256,"experiment":pins.experiment_sha256,
            "training_policy":pins.training_policy_sha256,"training_commitment":pins.training_commitment_sha256})))
    except (TypeError,ValueError):
        return finish(AdaptiveStatus.SOURCE_STOP)

    try:
        view=prepare_training_view(inputs.dataset,inputs.experiment,inputs.split,inputs.training_policy,
            expected_dataset_sha256=pins.dataset_sha256,expected_experiment_sha256=pins.experiment_sha256,
            expected_split_sha256=pins.split_sha256,expected_policy_sha256=pins.training_policy_sha256)
        if (view.sha256!=pins.training_view_sha256
                or view.commitment.sha256!=pins.training_commitment_sha256):
            return finish(AdaptiveStatus.TRAINING_STOP)
        stages.append(("frozen-training-view",canonical_hash({
            "kind":"adaptive-committed-training-view-v1","view":view.sha256,
            "commitment":pins.training_commitment_sha256,"experiment":pins.experiment_sha256})))
        fit=fit_challenger(view,inputs.training_policy,expected_view_sha256=pins.training_view_sha256,
            expected_commitment_sha256=pins.training_commitment_sha256,expected_policy_sha256=pins.training_policy_sha256,expected_code_sha256=pins.training_code_sha256,
            fitted_at=inputs.fitted_at)
        if fit.sha256!=pins.training_receipt_sha256 or fit.commitment_sha256!=pins.training_commitment_sha256:
            return finish(AdaptiveStatus.TRAINING_STOP)
        stages.append(("training",fit.sha256))
        if fit.status is not ChallengerStatus.TRAINING_IMPROVEMENT:
            return finish(AdaptiveStatus.TRAINING_STOP)
    except (TypeError,ValueError):
        return finish(AdaptiveStatus.TRAINING_STOP)

    try:
        entry=next((e for e in inputs.model_registry.entries if e.manifest.sha256==manifest.sha256),None)
        training_ids=set() if entry is None else set(entry.training_ids)
        if (entry is None or manifest.schema_version!=2
                or not fit.fitted_at<=manifest.created_at<=entry.registered_at<=inputs.validation.plan.created_at
                or fit.dataset_sha256!=manifest.dataset_sha256 or fit.experiment_sha256!=manifest.plan_sha256
                or fit.split_sha256!=manifest.split_sha256 or fit.code_sha256!=manifest.code_sha256
                or fit.challenger_artifact_sha256!=manifest.artifact_sha256
                or fit.challenger_artifact!=inputs.validation.artifact or view.rows!=tuple(
                    row for row in inputs.dataset.observations if row.sample_id in training_ids)):
            return finish(AdaptiveStatus.VALIDATION_STOP)
        validation=inputs.validation.assess(inputs.model_registry,inputs.holdout_ledger,inputs.current_rights,checked)
        if not validation.research_ready:
            return finish(AdaptiveStatus.VALIDATION_STOP)
        stages.append(("independent-validation",validation.sha256))
    except (TypeError,ValueError):
        return finish(AdaptiveStatus.VALIDATION_STOP)

    try:
        reviewed=assess_lifecycle(inputs.history,inputs.validation,expected_history_sha256=pins.history_sha256,
            registry=inputs.model_registry,holdout_ledger=inputs.holdout_ledger,current_rights=inputs.current_rights,
            expected_registry_sha256=pins.model_registry_sha256,expected_holdout_ledger_sha256=pins.holdout_ledger_sha256,
            expected_rights_sha256=pins.rights_sha256,now=checked)
        if (reviewed.status is not LifecycleStatus.RESEARCH_REVIEWED
                or reviewed.current_manifest_sha256!=manifest.sha256
                or reviewed.validation_sha256!=validation.sha256):
            return finish(AdaptiveStatus.REVIEW_STOP)
        stages.append(("governance",reviewed.sha256))
    except (TypeError,ValueError):
        return finish(AdaptiveStatus.REVIEW_STOP)

    try:
        plan=inputs.outcome_plan
        review_event=inputs.history.events[-1]
        source=inputs.outcome_source
        source_scope=source.scope
        prior_sources={e.source.source_id for e in inputs.knowledge.entries}
        prior_sources.update(req.scope.source_id for model in inputs.model_registry.entries for req in model.rights_requests)
        model_source=entry.rights_requests[0].scope
        record=next((r for r in inputs.current_rights if (r.scope,r.purpose)==(source_scope,source.purpose)),None)
        if (source_scope.origin is not SourceOrigin.SYNTHETIC or source_scope.product is not MarketProduct.SPOT
                or source.purpose is not DataPurpose.INTERNAL_RESEARCH or source_scope.source_id in prior_sources
                or source_scope.venue_entity!=model_source.venue_entity or source_scope.jurisdiction!=model_source.jurisdiction
                or not evaluate_source_rights(source,record,checked_at=plan.decision_at).allowed
                or not evaluate_source_rights(source,record,checked_at=checked).allowed):
            return finish(AdaptiveStatus.OUTCOME_STOP)
        proposal,decision=hypothetical_outcome_pins(inputs.dossier.sha256,fit.sha256,manifest.sha256,
            review_event.sha256,scope=plan.scope,outcome_source=source,outcome_id=plan.outcome_id,
            proposal_id=plan.proposal_id,proposal_version=plan.proposal_version,scenario_id=plan.scenario_id,
            decision_at=plan.decision_at,horizon_end=plan.horizon_end,
            feature_digest=plan.feature_digest,policy_digest=plan.policy_digest)
        if (plan.scope.kind is not OutcomeKind.COUNTERFACTUAL or plan.scope.scope!=scope
                or plan.model_digest!=manifest.sha256 or plan.feature_digest!=manifest.feature_schema_sha256
                or plan.policy_digest!=inputs.validation.plan.policy_sha256
                or plan.proposal_digest!=proposal or plan.decision_digest!=decision
                or not review_event.recorded_at<plan.decision_at<review_event.valid_until
                or plan.horizon_end>checked):
            return finish(AdaptiveStatus.OUTCOME_STOP)
        earlier=_earlier_evidence(inputs,pins,fit,view,manifest,stages)
        earlier.update((proposal,decision,plan.digest,pins.outcome_source_sha256))
        for observation in inputs.outcome_observations:
            receipts={observation.evidence_digest}
            if observation.attribution is not None:
                receipts.update(observation.attribution.evidence_digests)
            if (observation.source_id!=f"{source_scope.source_id}-{observation.sequence}"
                    or earlier.intersection(receipts)):
                return finish(AdaptiveStatus.OUTCOME_STOP)
        report=replay_outcomes(plan.scope,(PinnedPlan(plan,pins.outcome_plan_sha256),),
            tuple(PinnedObservation(o,o.digest) for o in inputs.outcome_observations),now=checked)
        if (not report.hypothetical or report.labelled_count!=1 or report.pending_count
                or report.unknown_count or report.unlabelled_terminal_count):
            return finish(AdaptiveStatus.OUTCOME_STOP)
        stages.append(("hypothetical-outcome",report.digest))
    except (TypeError,ValueError):
        return finish(AdaptiveStatus.OUTCOME_STOP)
    return finish(AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED)


def replay_adaptive_pipeline(inputs,pins,previous,*,expected_pins_sha256,expected_receipt_sha256,now):
    """Restart fixture: exact replay, never clears a real or reported incident."""
    if type(previous) is not AdaptiveReceipt:
        raise TypeError("Exact prior pipeline receipt required")
    _digest(expected_receipt_sha256)
    fresh=run_adaptive_pipeline(inputs,pins,expected_pins_sha256=expected_pins_sha256,now=now)
    # Later evaluation rechecks live fixture context, but cannot claim exact
    # historic replay without its original timestamp and immutable evidence.
    if fresh.status is not AdaptiveStatus.RESEARCH_CHAIN_REPRODUCED:
        return fresh
    if (previous.sha256!=expected_receipt_sha256 or not _exact_match(fresh,previous)):
        return AdaptiveReceipt(AdaptiveStatus.PIN_STOP,pins.sha256,fresh.checked_at,inputs.incident,())
    return fresh

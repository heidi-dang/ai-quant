"""Synthetic model governance history, not promotion or execution authority.

All reviewer identities, content pins and latest stores are caller-provided
fixture evidence. No authentication, durable authority, signing, deployment,
actual activation or model execution is performed. Every current reference
requires fresh independent validation, rights and exact lineage reproduction.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_independent_validation import (
    IndependentValidationPlan, ValidatorReceipt, ReviewerReceipt,
    assess_independent_validation,
)
from ai_quant.research_model_registry import ModelRegistry
from ai_quant.research_trial_control import TrialRegistry, HoldoutLedger
from ai_quant.source_policy import RightsRecord

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_EVENTS = 128


def _identity(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded governance identity required")


def _digest(value):
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _scope(scope):
    if type(scope) is not Scope or scope.environment is not Environment.HISTORICAL:
        raise ValueError("Historical synthetic governance scope required")


def _scope_wire(scope):
    return {"sleeve":scope.sleeve,"environment":scope.environment.value}


def current_rights_sha256(records):
    if (type(records) is not tuple or len(records)>256
            or any(type(record) is not RightsRecord for record in records)):
        raise TypeError("Bounded exact current rights records required")
    keys = {(record.scope,record.purpose) for record in records}
    if len(keys) != len(records):
        raise ValueError("Ambiguous current rights records")
    return canonical_hash({"kind":"synthetic-lifecycle-current-rights-v1",
                           "records":sorted(row.sha256 for row in records)})


def holdout_ledger_sha256(ledger):
    if type(ledger) is not HoldoutLedger:
        raise TypeError("Exact current holdout ledger required")
    return canonical_hash({"kind":"synthetic-independent-holdout-ledger-v1","claims":[
        {"scope":_scope_wire(claim.scope),"stream_identity":claim.stream_identity,
         "sample_ids":claim.sample_ids,"plan_sha256":claim.plan_sha256,
         "result_sha256":claim.result_sha256,"checked_at":claim.checked_at}
        for claim in ledger.claims]})


@dataclass(frozen=True, slots=True)
class GovernanceActor:
    """Distinct governance reviewer assertion, not an authenticated identity."""
    actor_id: str
    scope: Scope

    def __post_init__(self):
        _identity(self.actor_id)
        _scope(self.scope)


@dataclass(frozen=True, slots=True)
class LifecycleEvidence:
    """Retain actual independent validation preimages, not a ready boolean."""
    plan: IndependentValidationPlan
    trials: TrialRegistry
    reproduced_trials: TrialRegistry
    validator_receipt: ValidatorReceipt
    reviewer_receipt: ReviewerReceipt
    artifact: bytes
    reproduced_artifact: bytes
    policy: bytes
    validator_code: bytes

    def __post_init__(self):
        for value, kind in ((self.plan,IndependentValidationPlan),(self.trials,TrialRegistry),
                            (self.reproduced_trials,TrialRegistry),(self.validator_receipt,ValidatorReceipt),
                            (self.reviewer_receipt,ReviewerReceipt)):
            if type(value) is not kind:
                raise TypeError("Exact independent validation preimages required")
        for value,bound in ((self.artifact,16*1024**2),(self.reproduced_artifact,16*1024**2),
                            (self.policy,1024**2),(self.validator_code,1024**2)):
            if type(value) is not bytes or not 0<len(value)<=bound:
                raise ValueError("Bounded opaque fixture bytes required")

    @property
    def protected_actors(self):
        return tuple(actor.actor_id for actor in (self.plan.challenger,self.plan.validator,self.plan.reviewer))

    @property
    def sha256(self):
        def trial_wire(trials):
            return [trials.plan.sha256,trials.development_baseline.sha256,
                    [row.sha256 for row in trials.trials],
                    None if trials.selection is None else trials.selection.evidence_sha256,
                    None if trials.holdout_trial is None else trials.holdout_trial.sha256,
                    None if trials.holdout_baseline is None else trials.holdout_baseline.sha256,
                    None if trials.holdout is None else trials.holdout.evidence_sha256]
        return canonical_hash({"kind":"synthetic-lifecycle-validation-preimage-v1","plan":self.plan.sha256,
            "trials":trial_wire(self.trials),"reproduced_trials":trial_wire(self.reproduced_trials),
            "validator":self.validator_receipt.sha256,"reviewer":self.reviewer_receipt.sha256,
            "artifact":sha256(self.artifact).hexdigest(),"reproduced_artifact":sha256(self.reproduced_artifact).hexdigest(),
            "policy":sha256(self.policy).hexdigest(),"validator_code":sha256(self.validator_code).hexdigest()})

    def assess(self,registry,ledger,rights,now):
        return assess_independent_validation(self.plan,registry,self.trials,ledger,self.reproduced_trials,
            self.validator_receipt,self.reviewer_receipt,artifact=self.artifact,
            reproduced_artifact=self.reproduced_artifact,policy=self.policy,validator_code=self.validator_code,
            current_rights=rights,expected_plan_sha256=self.plan.sha256,
            expected_validator_sha256=self.validator_receipt.sha256,
            expected_reviewer_sha256=self.reviewer_receipt.sha256,now=now)


class LifecycleAction(Enum):
    REVIEW = "review-research-reference"
    RETIRE = "retire-research-reference"
    ROLLBACK = "rollback-research-reference"


@dataclass(frozen=True, slots=True)
class LifecycleCommand:
    schema_version: int
    command_id: str
    action: LifecycleAction
    actor: GovernanceActor
    prior_manifest_sha256: str | None
    target_manifest_sha256: str
    proof_sha256: str | None
    reviewed_at: datetime
    expires_at: datetime

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported governance schema")
        _identity(self.command_id)
        if type(self.action) is not LifecycleAction or type(self.actor) is not GovernanceActor:
            raise TypeError("Typed lifecycle action and governance reviewer required")
        for pin in (self.prior_manifest_sha256,self.proof_sha256):
            if pin is not None:
                _digest(pin)
        _digest(self.target_manifest_sha256)
        if (self.action is LifecycleAction.RETIRE) != (self.proof_sha256 is None):
            raise ValueError("Review and rollback require proof; retirement does not")
        stamp,expiry=utc_time(self.reviewed_at),utc_time(self.expires_at)
        if not timedelta(0)<expiry-stamp<=timedelta(hours=24):
            raise ValueError("Explicit bounded review lifetime required")
        object.__setattr__(self,"reviewed_at",stamp)
        object.__setattr__(self,"expires_at",expiry)

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-lifecycle-command-v1","schema_version":self.schema_version,
            "command_id":self.command_id,"action":self.action.value,
            "actor":{"id":self.actor.actor_id,"scope":_scope_wire(self.actor.scope)},
            "prior":self.prior_manifest_sha256,"target":self.target_manifest_sha256,
            "proof":self.proof_sha256,"reviewed_at":self.reviewed_at,"expires_at":self.expires_at})


@dataclass(frozen=True, slots=True)
class LifecycleEvent:
    command: LifecycleCommand
    previous_event_sha256: str | None
    registry_sha256: str
    ledger_sha256: str
    rights_sha256: str
    validation_sha256: str | None
    protected_actors: tuple[str,...]
    recorded_at: datetime
    valid_until: datetime
    # Preserve exact historical preimages, separately from the current
    # caller-pinned stores supplied during later assessments.
    recorded_registry: ModelRegistry
    recorded_ledger: HoldoutLedger
    recorded_rights: tuple[RightsRecord,...]
    recorded_proof: LifecycleEvidence | None

    def __post_init__(self):
        if type(self.command) is not LifecycleCommand:
            raise TypeError("Typed lifecycle command required")
        for pin in (self.registry_sha256,self.ledger_sha256,self.rights_sha256):
            _digest(pin)
        if self.previous_event_sha256 is not None:
            _digest(self.previous_event_sha256)
        if self.validation_sha256 is not None:
            _digest(self.validation_sha256)
        if (self.command.action is LifecycleAction.RETIRE) != (self.validation_sha256 is None):
            raise ValueError("Lifecycle validation receipt presence mismatch")
        if (type(self.protected_actors) is not tuple or len(self.protected_actors)!=3
                or len(set(self.protected_actors))!=3):
            raise ValueError("Distinct protected learning identities required")
        for actor in self.protected_actors:
            _identity(actor)
        if self.command.actor.actor_id in self.protected_actors:
            raise ValueError("Learning actors cannot self-review governance")
        stamp,expiry=utc_time(self.recorded_at),utc_time(self.valid_until)
        if not self.command.reviewed_at<=stamp<expiry<=self.command.expires_at:
            raise ValueError("Lifecycle recording and expiry mismatch")
        object.__setattr__(self,"recorded_at",stamp)
        object.__setattr__(self,"valid_until",expiry)
        _context(self.recorded_registry,self.recorded_ledger,self.recorded_rights,
                 self.registry_sha256,self.ledger_sha256,self.rights_sha256,stamp)
        if self.command.action is LifecycleAction.RETIRE:
            if self.recorded_proof is not None:
                raise ValueError("Retirement cannot retain qualification proof")
            return
        proof=self.recorded_proof
        if type(proof) is not LifecycleEvidence:
            raise TypeError("Exact historical qualification preimages required")
        manifest=proof.plan.manifest
        if (proof.sha256!=self.command.proof_sha256
                or manifest.sha256!=self.command.target_manifest_sha256
                or manifest.scope!=self.command.actor.scope
                or proof.protected_actors!=self.protected_actors
                or self.command.reviewed_at<=proof.reviewer_receipt.reviewed_at
                or self.valid_until>proof.plan.expires_at):
            raise ValueError("Recorded governance review differs from historical evidence or chronology")
        reproduced=proof.assess(self.recorded_registry,self.recorded_ledger,
                                self.recorded_rights,stamp)
        if not reproduced.research_ready or reproduced.sha256!=self.validation_sha256:
            raise ValueError("Recorded validation differs from reproduced historical qualification")

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-lifecycle-event-v1","command":self.command.sha256,
            "previous":self.previous_event_sha256,"registry":self.registry_sha256,"holdout_ledger":self.ledger_sha256,
            "rights":self.rights_sha256,"validation":self.validation_sha256,"protected_actors":self.protected_actors,
            "recorded_at":self.recorded_at,"valid_until":self.valid_until})


@dataclass(frozen=True, slots=True)
class LifecycleHistory:
    scope: Scope
    venue: str
    instrument: str
    events: tuple[LifecycleEvent,...]=()

    def __post_init__(self):
        _scope(self.scope)
        from ai_quant.market_data import SyntheticStream
        SyntheticStream("lifecycle-fixture",self.venue,self.instrument)
        if type(self.events) is not tuple or len(self.events)>_MAX_EVENTS:
            raise ValueError("Bounded immutable lifecycle history required")
        self._state()

    def _state(self):
        current=None
        seen={}
        retired=set()
        commands=set()
        previous=None
        for event in self.events:
            if type(event) is not LifecycleEvent:
                raise TypeError("Typed lifecycle history event required")
            cmd=event.command
            if (cmd.actor.scope!=self.scope or cmd.command_id in commands
                    or cmd.prior_manifest_sha256!=current
                    or event.previous_event_sha256!=(None if previous is None else previous.sha256)
                    or previous is not None and (event.recorded_at<=previous.recorded_at
                                                 or cmd.reviewed_at<previous.recorded_at)):
                raise ValueError("Conflicting or nonmonotonic lifecycle history")
            target=cmd.target_manifest_sha256
            if event.recorded_proof is not None:
                stream=event.recorded_proof.plan.manifest.stream
                if stream.venue!=self.venue or stream.instrument!=self.instrument:
                    raise ValueError("Historical qualification stream differs from lifecycle history")
            if current is not None and cmd.actor.actor_id in seen[current].protected_actors:
                raise ValueError("Current learning actor cannot control replacement or retirement")
            if cmd.action is LifecycleAction.REVIEW:
                if target in seen:
                    raise ValueError("Reviewed model identity cannot be reused")
                seen[target]=event
                current=target
            elif cmd.action is LifecycleAction.RETIRE:
                if current is None or target!=current or event.protected_actors!=seen[target].protected_actors:
                    raise ValueError("Only current reference can be retired")
                retired.add(target)
                current=None
            else:
                if (current is None or target==current or target not in seen or target in retired
                        or cmd.proof_sha256!=seen[target].command.proof_sha256
                        or event.protected_actors!=seen[target].protected_actors
                        or event.valid_until>seen[target].valid_until):
                    raise ValueError("Only distinct still-reviewed prior reference may be rolled back")
                retired.add(current)
                current=target
            commands.add(cmd.command_id)
            previous=event
        return current,seen,retired

    @property
    def current_manifest_sha256(self):
        return self._state()[0]

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-lifecycle-history-v1","scope":_scope_wire(self.scope),
            "venue":self.venue,"instrument":self.instrument,"events":[event.sha256 for event in self.events]})


def _context(registry,holdout_ledger,current_rights,expected_registry_sha256,
             expected_holdout_ledger_sha256,expected_rights_sha256,now):
    if type(registry) is not ModelRegistry:
        raise TypeError("Current typed model registry required")
    for pin in (expected_registry_sha256,expected_holdout_ledger_sha256,expected_rights_sha256):
        _digest(pin)
    checked=utc_time(now)
    if (registry.sha256!=expected_registry_sha256
            or holdout_ledger_sha256(holdout_ledger)!=expected_holdout_ledger_sha256
            or current_rights_sha256(current_rights)!=expected_rights_sha256
            or registry.last_changed_at is not None and registry.last_changed_at>checked
            or holdout_ledger.claims and holdout_ledger.claims[-1].checked_at>checked
            or any(record.verified_at>checked for record in current_rights)):
        raise ValueError("Current context pin or time mismatch")
    return checked


def _qualified(history,proof,target,registry,ledger,rights,checked):
    if type(proof) is not LifecycleEvidence:
        raise TypeError("Independent validation preimages required")
    manifest=proof.plan.manifest
    if (manifest.sha256!=target or manifest.scope!=history.scope
            or manifest.stream.venue!=history.venue or manifest.stream.instrument!=history.instrument):
        raise ValueError("Candidate scope or identity mismatch")
    result=proof.assess(registry,ledger,rights,checked)
    if not result.research_ready:
        raise ValueError("Current independent qualification unavailable")
    return result


def apply_lifecycle(history,command,proof,*,expected_history_sha256,expected_command_sha256,
                    registry,holdout_ledger,current_rights,expected_registry_sha256,
                    expected_holdout_ledger_sha256,expected_rights_sha256,now):
    if type(history) is not LifecycleHistory or type(command) is not LifecycleCommand:
        raise TypeError("Typed history and command required")
    for pin in (expected_history_sha256,expected_command_sha256):
        _digest(pin)
    checked=_context(registry,holdout_ledger,current_rights,expected_registry_sha256,
                     expected_holdout_ledger_sha256,expected_rights_sha256,now)
    current,seen,retired=history._state()
    if (history.sha256!=expected_history_sha256 or command.sha256!=expected_command_sha256
            or command.actor.scope!=history.scope or command.prior_manifest_sha256!=current
            or not command.reviewed_at<=checked<command.expires_at
            or history.events and checked<=history.events[-1].recorded_at):
        raise ValueError("Stale or mismatched lifecycle command")
    target=command.target_manifest_sha256
    expiry=command.expires_at
    validation=None
    if command.action is LifecycleAction.RETIRE:
        if proof is not None or target!=current or current is None:
            raise ValueError("Retirement requires exact current reference and no qualification assertion")
        actors=seen[target].protected_actors
    else:
        if type(proof) is not LifecycleEvidence or proof.sha256!=command.proof_sha256:
            raise ValueError("Exact qualification preimage pin required")
        validation=_qualified(history,proof,target,registry,holdout_ledger,current_rights,checked)
        if command.reviewed_at<=proof.reviewer_receipt.reviewed_at:
            raise ValueError("Governance review must follow independent review")
        actors=proof.protected_actors
        expiry=min(expiry,proof.plan.expires_at)
        if command.action is LifecycleAction.ROLLBACK:
            if target==current or target not in seen or target in retired or current is None:
                raise ValueError("Rollback target must be a distinct prior review")
            expiry=min(expiry,seen[target].valid_until)
    record=LifecycleEvent(command,None if not history.events else history.events[-1].sha256,
        registry.sha256,expected_holdout_ledger_sha256,expected_rights_sha256,
        None if validation is None else validation.sha256,actors,checked,expiry,
        registry,holdout_ledger,current_rights,proof)
    return LifecycleHistory(history.scope,history.venue,history.instrument,history.events+(record,))


class LifecycleStatus(Enum):
    RESEARCH_REVIEWED="research-reference-reviewed-only"
    UNAVAILABLE="unavailable"


@dataclass(frozen=True, slots=True)
class LifecycleAssessment:
    status: LifecycleStatus
    history_sha256: str
    current_manifest_sha256: str | None
    validation_sha256: str | None
    checked_at: datetime

    @property
    def actionable(self): return False
    @property
    def model_promoted(self): return False
    @property
    def execution_authorized(self): return False
    @property
    def signature_verified(self): return False

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-lifecycle-assessment-v1","status":self.status.value,
            "history":self.history_sha256,"manifest":self.current_manifest_sha256,
            "validation":self.validation_sha256,"checked_at":self.checked_at})


def assess_lifecycle(history,proof,*,expected_history_sha256,registry,holdout_ledger,
                     current_rights,expected_registry_sha256,expected_holdout_ledger_sha256,
                     expected_rights_sha256,now):
    if type(history) is not LifecycleHistory:
        raise TypeError("Exact typed lifecycle history required")
    checked=utc_time(now)
    _digest(expected_history_sha256)
    current=history.current_manifest_sha256
    def unavailable():
        return LifecycleAssessment(LifecycleStatus.UNAVAILABLE,history.sha256,current,None,checked)
    try:
        _context(registry,holdout_ledger,current_rights,expected_registry_sha256,
                 expected_holdout_ledger_sha256,expected_rights_sha256,checked)
        if (history.sha256!=expected_history_sha256 or current is None or type(proof) is not LifecycleEvidence):
            return unavailable()
        event=history.events[-1]
        if (not event.recorded_at<=checked<event.valid_until
                or event.command.proof_sha256!=proof.sha256
                or proof.protected_actors!=event.protected_actors):
            return unavailable()
        validation=_qualified(history,proof,current,registry,holdout_ledger,current_rights,checked)
        return LifecycleAssessment(LifecycleStatus.RESEARCH_REVIEWED,history.sha256,current,validation.sha256,checked)
    except (TypeError,ValueError):
        return unavailable()

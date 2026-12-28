"""Independent synthetic learning evidence contract (WP94).

No trainer, model runner, real holdout lock, signature verifier, authentication,
permission service or promotion operation exists here. Distinct typed actor
identities and caller-pinned receipts bind fixture evidence, not independently
authenticated people. Reproduction means independently supplied opaque bytes
match and existing typed holdout evidence reproduces from retained inputs;
it is not evidence that actual model training or execution occurred. A
positive receipt is non-actionable historical research evidence only.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_model_registry import (
    ModelCompatibility, ModelManifest, ModelRegistry, ModelState, assess_model,
    partition_digest,
)
from ai_quant.research_trial_control import HoldoutLedger, HypothesisStatus, TrialRegistry
from ai_quant.source_policy import RightsRecord

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
_MAX_PROVENANCE_BYTES = 1024 * 1024
_MAX_LIFETIME = timedelta(hours=24)


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded learning identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 pin required")


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope or scope.environment is not Environment.HISTORICAL:
        raise ValueError("Explicit historical synthetic learning scope required")


def _scope_body(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _hash_bytes(raw: bytes, bound: int) -> str | None:
    if type(raw) is not bytes or not 0 < len(raw) <= bound:
        return None
    return sha256(raw).hexdigest()


class LearningRole(Enum):
    CHALLENGER = "challenger"
    VALIDATOR = "validator"
    REVIEWER = "reviewer"


@dataclass(frozen=True, slots=True)
class LearningActor:
    actor_id: str
    role: LearningRole
    scope: Scope

    def __post_init__(self) -> None:
        _identity(self.actor_id)
        if type(self.role) is not LearningRole:
            raise TypeError("Explicit learning role required")
        _scope(self.scope)

    def to_dict(self) -> dict[str, object]:
        return {"actor_id": self.actor_id, "role": self.role.value, "scope": _scope_body(self.scope)}


@dataclass(frozen=True, slots=True)
class IndependentValidationPlan:
    """Freeze candidate, development winner, holdout protocol and actor assignments."""

    schema_version: int
    protocol_id: str
    manifest: ModelManifest
    challenger: LearningActor
    validator: LearningActor
    reviewer: LearningActor
    trial_plan_sha256: str
    development_selection_sha256: str
    policy_sha256: str
    validator_code_sha256: str
    created_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported learning validation schema")
        _identity(self.protocol_id)
        if type(self.manifest) is not ModelManifest:
            raise TypeError("Immutable candidate manifest required")
        _scope(self.manifest.scope)
        actors = (self.challenger, self.validator, self.reviewer)
        roles = (LearningRole.CHALLENGER, LearningRole.VALIDATOR, LearningRole.REVIEWER)
        if (any(type(actor) is not LearningActor for actor in actors)
                or tuple(actor.role for actor in actors) != roles
                or any(actor.scope != self.manifest.scope for actor in actors)
                or len({actor.actor_id for actor in actors}) != len(actors)):
            raise ValueError("Separate challenger, validator and reviewer identities required")
        for value in (self.trial_plan_sha256, self.development_selection_sha256,
                      self.policy_sha256, self.validator_code_sha256):
            _digest(value)
        if self.validator_code_sha256 == self.manifest.code_sha256:
            raise ValueError("Validator provenance must differ from challenger code provenance")
        created = utc_time(self.created_at)
        expiry = utc_time(self.expires_at)
        if (created < self.manifest.created_at
                or not timedelta(0) < expiry - created <= _MAX_LIFETIME):
            raise ValueError("Invalid or unbounded independent validation lifetime")
        object.__setattr__(self, "created_at", created)
        object.__setattr__(self, "expires_at", expiry)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-independent-validation-plan-v1", "schema_version": self.schema_version,
            "protocol_id": self.protocol_id, "scope": _scope_body(self.manifest.scope),
            "manifest_sha256": self.manifest.sha256,
            "challenger": self.challenger.to_dict(), "validator": self.validator.to_dict(),
            "reviewer": self.reviewer.to_dict(), "trial_plan_sha256": self.trial_plan_sha256,
            "development_selection_sha256": self.development_selection_sha256,
            "policy_sha256": self.policy_sha256, "validator_code_sha256": self.validator_code_sha256,
            "created_at": self.created_at, "expires_at": self.expires_at,
        })


@dataclass(frozen=True, slots=True)
class ValidatorReceipt:
    """Typed synthetic validator assertion; a content pin is not a signature."""

    actor: LearningActor
    plan_sha256: str
    manifest_sha256: str
    artifact_sha256: str
    dataset_sha256: str
    holdout_sha256: str
    policy_sha256: str
    validator_code_sha256: str
    holdout_receipt_sha256: str
    holdout_status: HypothesisStatus
    validated_at: datetime

    def __post_init__(self) -> None:
        if type(self.actor) is not LearningActor or self.actor.role is not LearningRole.VALIDATOR:
            raise ValueError("Explicit learning validator actor required")
        for field in fields(self)[1:9]:
            _digest(getattr(self, field.name))
        if type(self.holdout_status) is not HypothesisStatus:
            raise TypeError("Explicit synthetic holdout result required")
        object.__setattr__(self, "validated_at", utc_time(self.validated_at))

    @property
    def sha256(self) -> str:
        body = {field.name: getattr(self, field.name) for field in fields(self)}
        body["actor"] = self.actor.to_dict()
        body["holdout_status"] = self.holdout_status.value
        return canonical_hash({"kind": "synthetic-independent-validator-receipt-v1", "receipt": body})


class ReviewDecision(Enum):
    ACCEPT_EVIDENCE = "accept-research-evidence-only"
    DECLINE = "decline"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ReviewerReceipt:
    """Independent reviewer assertion bound to reproduced content and validator receipt."""

    actor: LearningActor
    plan_sha256: str
    validator_receipt_sha256: str
    reproduced_artifact_sha256: str
    reproduced_holdout_receipt_sha256: str
    decision: ReviewDecision
    reviewed_at: datetime

    def __post_init__(self) -> None:
        if type(self.actor) is not LearningActor or self.actor.role is not LearningRole.REVIEWER:
            raise ValueError("Explicit learning reviewer actor required")
        for field in fields(self)[1:5]:
            _digest(getattr(self, field.name))
        if type(self.decision) is not ReviewDecision:
            raise TypeError("Explicit evidence review decision required")
        object.__setattr__(self, "reviewed_at", utc_time(self.reviewed_at))

    @property
    def sha256(self) -> str:
        body = {field.name: getattr(self, field.name) for field in fields(self)}
        body["actor"] = self.actor.to_dict()
        body["decision"] = self.decision.value
        return canonical_hash({"kind": "synthetic-independent-reviewer-receipt-v1", "receipt": body})


class ValidationStatus(Enum):
    RESEARCH_EVIDENCE_READY = "research-evidence-ready-only"
    ABSTAIN = "abstain"


class ValidationReason(Enum):
    PLAN_PIN_MISMATCH = "plan-pin-mismatch"
    RECEIPT_PIN_MISMATCH = "receipt-pin-mismatch"
    IDENTITY_MISMATCH = "identity-mismatch"
    STALE_PROTOCOL = "stale-protocol"
    CHRONOLOGY_MISMATCH = "chronology-mismatch"
    MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE = "model-rights-or-context-unavailable"
    ARTIFACT_OR_POLICY_MISMATCH = "artifact-or-policy-mismatch"
    HOLDOUT_EVIDENCE_MISMATCH = "holdout-evidence-mismatch"
    HOLDOUT_CLAIM_MISMATCH = "holdout-claim-mismatch"
    HOLDOUT_NOT_QUALIFIED = "holdout-not-qualified"
    VALIDATOR_EVIDENCE_MISMATCH = "validator-evidence-mismatch"
    REPRODUCTION_MISMATCH = "reproduction-mismatch"
    REVIEW_EVIDENCE_MISMATCH = "review-evidence-mismatch"
    REVIEW_NOT_ACCEPTED = "review-not-accepted"


@dataclass(frozen=True, slots=True)
class IndependentValidationReceipt:
    status: ValidationStatus
    reasons: tuple[ValidationReason, ...]
    plan_sha256: str
    manifest_sha256: str
    registry_sha256: str
    holdout_ledger_sha256: str
    validator_receipt_sha256: str
    reviewer_receipt_sha256: str
    holdout_receipt_sha256: str | None
    reproduction_sha256: str | None
    checked_at: datetime

    @property
    def research_ready(self) -> bool:
        return self.status is ValidationStatus.RESEARCH_EVIDENCE_READY and not self.reasons

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def signature_verified(self) -> bool:
        return False

    @property
    def actionable(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        body = {field.name: getattr(self, field.name) for field in fields(self)}
        body["status"] = self.status.value
        body["reasons"] = [reason.value for reason in self.reasons]
        return canonical_hash({"kind": "synthetic-independent-learning-assessment-v1", "receipt": body,
                               "disposition": "non-actionable-research-only"})


def assess_independent_validation(
    plan: IndependentValidationPlan, registry: ModelRegistry,
    trials: TrialRegistry, holdout_ledger: HoldoutLedger, reproduced_trials: TrialRegistry,
    validator_receipt: ValidatorReceipt, reviewer_receipt: ReviewerReceipt, *,
    artifact: bytes, reproduced_artifact: bytes, policy: bytes, validator_code: bytes,
    current_rights: tuple[RightsRecord, ...], expected_plan_sha256: str,
    expected_validator_sha256: str, expected_reviewer_sha256: str, now: datetime,
) -> IndependentValidationReceipt:
    """Verify research evidence consistency and independent fixture roles only.

    The supplied latest model registry and holdout ledger are prerequisites,
    not trusted real stores. The selected locked holdout is reproduced by
    comparing independently supplied typed trial histories, without consuming
    it again, and by hashing opaque artifact/policy/validator bytes.
    """
    if (type(plan) is not IndependentValidationPlan or type(registry) is not ModelRegistry
            or type(trials) is not TrialRegistry or type(holdout_ledger) is not HoldoutLedger
            or type(reproduced_trials) is not TrialRegistry or type(validator_receipt) is not ValidatorReceipt
            or type(reviewer_receipt) is not ReviewerReceipt):
        raise TypeError("Explicit immutable independent learning evidence required")
    for pin in (expected_plan_sha256, expected_validator_sha256, expected_reviewer_sha256):
        _digest(pin)
    checked = utc_time(now)
    manifest = plan.manifest
    reasons = set()
    protocol_sha = plan.sha256
    validation_sha = validator_receipt.sha256
    review_sha = reviewer_receipt.sha256
    if protocol_sha != expected_plan_sha256:
        reasons.add(ValidationReason.PLAN_PIN_MISMATCH)
    if validation_sha != expected_validator_sha256 or review_sha != expected_reviewer_sha256:
        reasons.add(ValidationReason.RECEIPT_PIN_MISMATCH)
    if validator_receipt.actor != plan.validator or reviewer_receipt.actor != plan.reviewer:
        reasons.add(ValidationReason.IDENTITY_MISMATCH)
    if not plan.created_at <= checked < plan.expires_at:
        reasons.add(ValidationReason.STALE_PROTOCOL)

    model = assess_model(registry, model_id=manifest.model_id, version=manifest.version,
                         expected_manifest_sha256=manifest.sha256,
                         compatibility=ModelCompatibility.from_manifest(manifest),
                         current_rights=current_rights, now=checked)
    entry = next((item for item in registry.entries
                  if item.manifest.model_id == manifest.model_id and item.manifest.version == manifest.version), None)
    if model.state is not ModelState.RESEARCH_EVIDENCE or entry is None:
        reasons.add(ValidationReason.MODEL_RIGHTS_OR_CONTEXT_UNAVAILABLE)

    artifact_sha = _hash_bytes(artifact, _MAX_ARTIFACT_BYTES)
    policy_sha = _hash_bytes(policy, _MAX_PROVENANCE_BYTES)
    validator_code_sha = _hash_bytes(validator_code, _MAX_PROVENANCE_BYTES)
    if (artifact_sha != manifest.artifact_sha256 or (entry is not None and artifact != entry.artifact)
            or policy_sha != plan.policy_sha256 or validator_code_sha != plan.validator_code_sha256):
        reasons.add(ValidationReason.ARTIFACT_OR_POLICY_MISMATCH)

    trial_plan = trials.plan
    selection = trials.selection
    holdout = trials.holdout
    holdout_sha = None if holdout is None else holdout.evidence_sha256
    candidate = next((spec for spec in trial_plan.candidates
                      if spec.candidate_id == manifest.model_id), None)
    if (trial_plan.scope != manifest.scope or trial_plan.sha256 != plan.trial_plan_sha256
            or trial_plan.dataset.sha256 != manifest.dataset_sha256
            or trial_plan.experiment.sha256 != manifest.plan_sha256
            or trial_plan.split.provenance_sha256 != manifest.split_sha256
            or trial_plan.protocol_sha256 != plan.policy_sha256
            or partition_digest(trial_plan.dataset, trial_plan.experiment,
                                trial_plan.split.holdout_ids, "holdout") != manifest.holdout_sha256
            or selection is None or selection.evidence_sha256 != plan.development_selection_sha256
            or selection.winner_id != manifest.model_id or candidate is None
            or candidate.strategy_sha256 != manifest.artifact_sha256
            or holdout is None or holdout.candidate_id != manifest.model_id):
        reasons.add(ValidationReason.HOLDOUT_EVIDENCE_MISMATCH)

    if holdout is not None:
        stream = trial_plan.dataset.stream
        claims = tuple(claim for claim in holdout_ledger.claims if claim.plan_sha256 == trial_plan.sha256)
        if (len(claims) != 1 or claims[0].scope != manifest.scope
                or claims[0].stream_identity != (stream.dataset_id, stream.venue, stream.instrument)
                or claims[0].sample_ids != trial_plan.split.holdout_ids
                or claims[0].result_sha256 != holdout.evidence_sha256
                or claims[0].checked_at != holdout.checked_at
                or holdout_ledger.claims[-1].checked_at > checked):
            reasons.add(ValidationReason.HOLDOUT_CLAIM_MISMATCH)
        if holdout.status is not HypothesisStatus.RESEARCH_HYPOTHESIS:
            reasons.add(ValidationReason.HOLDOUT_NOT_QUALIFIED)
    else:
        reasons.add(ValidationReason.HOLDOUT_CLAIM_MISMATCH)

    if (entry is None or selection is None or holdout is None or trials.holdout_trial is None
            or entry.registered_at > plan.created_at or selection.checked_at > plan.created_at
            or not plan.created_at < trials.holdout_trial.observed_at <= holdout.checked_at
                <= validator_receipt.validated_at < reviewer_receipt.reviewed_at <= checked
            or (trials.holdout_trial.scores is not None
                and trials.holdout_trial.scores.observed_at <= plan.created_at)
            or reviewer_receipt.reviewed_at >= plan.expires_at):
        reasons.add(ValidationReason.CHRONOLOGY_MISMATCH)

    if (validator_receipt.plan_sha256 != protocol_sha
            or validator_receipt.manifest_sha256 != manifest.sha256
            or validator_receipt.artifact_sha256 != manifest.artifact_sha256
            or validator_receipt.dataset_sha256 != manifest.dataset_sha256
            or validator_receipt.holdout_sha256 != manifest.holdout_sha256
            or validator_receipt.policy_sha256 != plan.policy_sha256
            or validator_receipt.validator_code_sha256 != plan.validator_code_sha256
            or holdout is None or validator_receipt.holdout_receipt_sha256 != holdout_sha
            or validator_receipt.holdout_status is not holdout.status):
        reasons.add(ValidationReason.VALIDATOR_EVIDENCE_MISMATCH)

    reproduced_sha = _hash_bytes(reproduced_artifact, _MAX_ARTIFACT_BYTES)
    reproduced_holdout_sha = (None if reproduced_trials.holdout is None
                              else reproduced_trials.holdout.evidence_sha256)
    reproduction = None
    if (reproduced_sha != manifest.artifact_sha256 or reproduced_artifact != artifact
            or reproduced_trials != trials or reproduced_holdout_sha is None):
        reasons.add(ValidationReason.REPRODUCTION_MISMATCH)
    else:
        reproduction = canonical_hash({
            "kind": "synthetic-independent-reproduction-v1", "plan_sha256": protocol_sha,
            "artifact_sha256": reproduced_sha, "holdout_receipt_sha256": reproduced_holdout_sha,
        })
    if (reviewer_receipt.plan_sha256 != protocol_sha
            or reviewer_receipt.validator_receipt_sha256 != validation_sha
            or reviewer_receipt.reproduced_artifact_sha256 != reproduced_sha
            or reviewer_receipt.reproduced_holdout_receipt_sha256 != reproduced_holdout_sha):
        reasons.add(ValidationReason.REVIEW_EVIDENCE_MISMATCH)
    if reviewer_receipt.decision is not ReviewDecision.ACCEPT_EVIDENCE:
        reasons.add(ValidationReason.REVIEW_NOT_ACCEPTED)

    ordered = tuple(reason for reason in ValidationReason if reason in reasons)
    status = ValidationStatus.ABSTAIN if ordered else ValidationStatus.RESEARCH_EVIDENCE_READY
    ledger_sha = canonical_hash({"kind": "synthetic-independent-holdout-ledger-v1", "claims": [
        {"scope": _scope_body(claim.scope), "stream_identity": claim.stream_identity,
         "sample_ids": claim.sample_ids, "plan_sha256": claim.plan_sha256,
         "result_sha256": claim.result_sha256, "checked_at": claim.checked_at}
        for claim in holdout_ledger.claims
    ]})
    return IndependentValidationReceipt(status, ordered, protocol_sha, manifest.sha256,
                                        registry.sha256, ledger_sha, validation_sha, review_sha,
                                        holdout_sha, reproduction, checked)

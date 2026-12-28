"""Immutable synthetic staged-release compatibility and recovery plan receipts.

This module is a pure declaration and evidence contract only. It pins the exact
schema, source and experimental artifact bytes of a staged research release and
records a recovery plan for the previous known safe research target. It never
deploys, installs, migrates, rolls back, enables live capability or changes
authentication. A matching digest establishes content identity, not actual
deployment authority or independent authenticity.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_ARTIFACTS = 64
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_MAX_OBSERVATION_SECONDS = 3600
_RESEARCH_ENVIRONMENTS = (Environment.HISTORICAL, Environment.PAPER)


class PreviousResearchStatus(Enum):
    """Explicit state of the previous known-safe research target."""

    KNOWN_SAFE_RESEARCH_ONLY = "known-safe-research-only"
    KNOWN_UNSAFE = "known-unsafe"
    UNKNOWN = "unknown"


class VersionState(Enum):
    KNOWN = "known"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class ReleaseReason(Enum):
    PLAN_PIN_MISMATCH = "plan-pin-mismatch"
    SCHEMA_PIN_MISMATCH = "schema-pin-mismatch"
    SOURCE_PIN_MISMATCH = "source-pin-mismatch"
    ARTIFACT_PIN_MISMATCH = "artifact-pin-mismatch"
    SCOPE_MISMATCH = "scope-mismatch"
    EXTERNAL_UNQUALIFIED = "external-unqualified"
    PLAN_NOT_CURRENT = "plan-not-current"
    STALE_EVIDENCE = "stale-evidence"
    UNKNOWN_RELEASE_VERSION = "unknown-release-version"
    MIXED_RELEASE_VERSION = "mixed-release-version"
    RELEASE_VERSION_MISMATCH = "release-version-mismatch"
    UNKNOWN_SCHEMA_REVISION = "unknown-schema-revision"
    MIXED_SCHEMA_REVISION = "mixed-schema-revision"
    SCHEMA_REVISION_MISMATCH = "schema-revision-mismatch"
    RECOVERY_PIN_MISMATCH = "recovery-pin-mismatch"
    RECOVERY_UNAVAILABLE = "recovery-unavailable"
    PREVIOUS_PIN_MISMATCH = "previous-pin-mismatch"
    PREVIOUS_RESEARCH_UNKNOWN = "previous-research-unknown"
    PREVIOUS_RESEARCH_UNSAFE = "previous-research-unsafe"


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported release contract schema version")


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid synthetic release identity")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("Exact lowercase SHA-256 release pin required")


def _positive_version(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Positive bounded release or schema version required")


def _research_scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("Explicit release scope required")
    if scope.environment not in _RESEARCH_ENVIRONMENTS:
        raise ValueError("Only explicit synthetic research scopes are supported")


def _scope_dict(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


@dataclass(frozen=True, slots=True)
class ExperimentalArtifactPin:
    """Exact bounded pin for one experimental synthetic research artifact."""

    artifact_id: str
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        _identity(self.artifact_id)
        _digest(self.sha256)
        if type(self.size_bytes) is not int or not 0 < self.size_bytes <= _MAX_ARTIFACT_BYTES:
            raise ValueError("Bounded nonempty experimental artifact size required")

    def to_dict(self) -> dict[str, object]:
        return {"artifact_id": self.artifact_id, "sha256": self.sha256,
                "size_bytes": self.size_bytes}


def _artifact_dict(artifact: ExperimentalArtifactPin) -> dict[str, object]:
    if type(artifact) is not ExperimentalArtifactPin:
        raise TypeError("Exact experimental artifact pins required")
    return artifact.to_dict()


def _validate_artifacts(artifacts: tuple[ExperimentalArtifactPin, ...]) -> None:
    if (type(artifacts) is not tuple or not 0 < len(artifacts) <= _MAX_ARTIFACTS
            or any(type(artifact) is not ExperimentalArtifactPin for artifact in artifacts)):
        raise ValueError("Nonempty bounded immutable experimental artifact pins required")
    identities = tuple(artifact.artifact_id for artifact in artifacts)
    if identities != tuple(sorted(set(identities))):
        raise ValueError("Experimental artifact pins must be unique and sorted by identity")


def experimental_artifacts_sha256(artifacts: tuple[ExperimentalArtifactPin, ...]) -> str:
    """Return the exact canonical pin for an ordered experimental artifact set."""
    _validate_artifacts(artifacts)
    return canonical_hash({
        "kind": "synthetic-experimental-artifact-pins-v1",
        "artifacts": [_artifact_dict(artifact) for artifact in artifacts],
    })


@dataclass(frozen=True, slots=True)
class VersionEvidence:
    """One declared or observed release/schema version set, never inferred."""

    state: VersionState
    versions: tuple[int, ...]

    def __post_init__(self) -> None:
        if type(self.state) is not VersionState:
            raise TypeError("Explicit version evidence state required")
        if (type(self.versions) is not tuple or len(self.versions) > _MAX_ARTIFACTS
                or any(type(version) is not int for version in self.versions)):
            raise TypeError("Immutable bounded version evidence required")
        for version in self.versions:
            _positive_version(version)
        if self.versions != tuple(sorted(set(self.versions))):
            raise ValueError("Version evidence must be unique and sorted")
        if self.state is VersionState.UNKNOWN and self.versions:
            raise ValueError("Unknown version evidence cannot assert versions")
        if self.state is VersionState.KNOWN and len(self.versions) != 1:
            raise ValueError("Known version evidence requires exactly one version")
        if self.state is VersionState.MIXED and len(self.versions) < 2:
            raise ValueError("Mixed version evidence requires at least two versions")

    def to_dict(self) -> dict[str, object]:
        return {"state": self.state.value, "versions": list(self.versions)}


@dataclass(frozen=True, slots=True)
class RecoveryPlan:
    """Declarative recovery and rollback target pins, not executable actions."""

    recovery_id: str
    migration_plan_sha256: str
    rollback_plan_sha256: str
    backup_receipt_sha256: str
    previous_schema_sha256: str
    previous_source_sha256: str
    previous_artifact_sha256: str

    def __post_init__(self) -> None:
        _identity(self.recovery_id)
        for name in ("migration_plan_sha256", "rollback_plan_sha256", "backup_receipt_sha256",
                     "previous_schema_sha256", "previous_source_sha256",
                     "previous_artifact_sha256"):
            _digest(getattr(self, name))

    def to_dict(self) -> dict[str, object]:
        return {
            "recovery_id": self.recovery_id,
            "migration_plan_sha256": self.migration_plan_sha256,
            "rollback_plan_sha256": self.rollback_plan_sha256,
            "backup_receipt_sha256": self.backup_receipt_sha256,
            "previous_schema_sha256": self.previous_schema_sha256,
            "previous_source_sha256": self.previous_source_sha256,
            "previous_artifact_sha256": self.previous_artifact_sha256,
        }

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "synthetic-recovery-plan-v1", "recovery": self.to_dict()})


@dataclass(frozen=True, slots=True)
class StagedReleasePlan:
    """Immutable staged release plan receipt with exact schema/source/artifact pins."""

    schema_version: int
    release_id: str
    scope: Scope
    release_version: int
    schema_revision: int
    schema_sha256: str
    source_sha256: str
    experimental_artifacts: tuple[ExperimentalArtifactPin, ...]
    recovery: RecoveryPlan
    created_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identity(self.release_id)
        _research_scope(self.scope)
        _positive_version(self.release_version)
        _positive_version(self.schema_revision)
        _digest(self.schema_sha256)
        _digest(self.source_sha256)
        _validate_artifacts(self.experimental_artifacts)
        if type(self.recovery) is not RecoveryPlan:
            raise TypeError("Explicit recovery plan receipt required")
        created = utc_time(self.created_at)
        expires = utc_time(self.expires_at)
        if expires <= created:
            raise ValueError("Release plan expiry must follow creation")
        object.__setattr__(self, "created_at", created)
        object.__setattr__(self, "expires_at", expires)

    @property
    def experimental_artifacts_sha256(self) -> str:
        return experimental_artifacts_sha256(self.experimental_artifacts)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "release_id": self.release_id,
            "scope": _scope_dict(self.scope),
            "release_version": self.release_version,
            "schema_revision": self.schema_revision,
            "schema_sha256": self.schema_sha256,
            "source_sha256": self.source_sha256,
            "experimental_artifacts": [artifact.to_dict()
                                       for artifact in self.experimental_artifacts],
            "recovery_sha256": self.recovery.sha256,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "synthetic-staged-release-plan-v1",
                               "plan": self.to_dict()})


@dataclass(frozen=True, slots=True)
class ReleaseObservation:
    """Independently supplied compatibility and recovery observation snapshot."""

    scope: Scope
    observed_at: datetime
    expires_at: datetime
    release_version: VersionEvidence
    schema_revision: VersionEvidence
    schema_sha256: str
    source_sha256: str
    experimental_artifacts: tuple[ExperimentalArtifactPin, ...]
    recovery_plan_sha256: str
    backup_ready: bool
    rollback_ready: bool
    previous_schema_sha256: str
    previous_source_sha256: str
    previous_artifact_sha256: str
    previous_safe_research: PreviousResearchStatus

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope:
            raise TypeError("Explicit observation scope required")
        observed = utc_time(self.observed_at)
        expires = utc_time(self.expires_at)
        if not timedelta(0) < expires - observed <= timedelta(seconds=_MAX_OBSERVATION_SECONDS):
            raise ValueError("Bounded release observation lifetime required")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expires)
        if type(self.release_version) is not VersionEvidence:
            raise TypeError("Explicit release version evidence required")
        if type(self.schema_revision) is not VersionEvidence:
            raise TypeError("Explicit schema revision evidence required")
        for name in ("schema_sha256", "source_sha256", "recovery_plan_sha256",
                     "previous_schema_sha256", "previous_source_sha256",
                     "previous_artifact_sha256"):
            _digest(getattr(self, name))
        _validate_artifacts(self.experimental_artifacts)
        if type(self.backup_ready) is not bool or type(self.rollback_ready) is not bool:
            raise TypeError("Explicit recovery readiness flags required")
        if type(self.previous_safe_research) is not PreviousResearchStatus:
            raise TypeError("Explicit previous research status required")

    @property
    def experimental_artifacts_sha256(self) -> str:
        return experimental_artifacts_sha256(self.experimental_artifacts)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-staged-release-observation-v1",
            "scope": _scope_dict(self.scope),
            "observed_at": self.observed_at,
            "expires_at": self.expires_at,
            "release_version": self.release_version.to_dict(),
            "schema_revision": self.schema_revision.to_dict(),
            "schema_sha256": self.schema_sha256,
            "source_sha256": self.source_sha256,
            "experimental_artifacts": [artifact.to_dict()
                                       for artifact in self.experimental_artifacts],
            "recovery_plan_sha256": self.recovery_plan_sha256,
            "backup_ready": self.backup_ready,
            "rollback_ready": self.rollback_ready,
            "previous_schema_sha256": self.previous_schema_sha256,
            "previous_source_sha256": self.previous_source_sha256,
            "previous_artifact_sha256": self.previous_artifact_sha256,
            "previous_safe_research": self.previous_safe_research.value,
        })


@dataclass(frozen=True, slots=True)
class ReleaseCompatibilityReceipt:
    """Explicit readiness/degradation result; never an action or permission."""

    plan_sha256: str
    observation_sha256: str
    previous_safe_research: PreviousResearchStatus
    new_capability_ready: bool
    previous_research_ready: bool
    research_ready: bool
    degraded: bool
    fallback_active: bool
    reasons: tuple[ReleaseReason, ...]
    checked_at: datetime

    def __post_init__(self) -> None:
        _digest(self.plan_sha256)
        _digest(self.observation_sha256)
        if type(self.previous_safe_research) is not PreviousResearchStatus:
            raise TypeError("Explicit previous research status required")
        for name in ("new_capability_ready", "previous_research_ready", "research_ready",
                     "degraded", "fallback_active"):
            if type(getattr(self, name)) is not bool:
                raise TypeError("Explicit boolean readiness and degradation flags required")
        if (type(self.reasons) is not tuple
                or any(type(reason) is not ReleaseReason for reason in self.reasons)):
            raise TypeError("Immutable typed release reasons required")
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))

    @property
    def actionable(self) -> bool:
        return False

    @property
    def deployment_applied(self) -> bool:
        return False

    @property
    def installation_performed(self) -> bool:
        return False

    @property
    def rollback_executed(self) -> bool:
        return False

    @property
    def authentication_changed(self) -> bool:
        return False

    @property
    def live_activation(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-release-compatibility-receipt-v1",
            "plan_sha256": self.plan_sha256,
            "observation_sha256": self.observation_sha256,
            "previous_safe_research": self.previous_safe_research.value,
            "new_capability_ready": self.new_capability_ready,
            "previous_research_ready": self.previous_research_ready,
            "research_ready": self.research_ready,
            "degraded": self.degraded,
            "fallback_active": self.fallback_active,
            "reasons": [reason.value for reason in self.reasons],
            "checked_at": self.checked_at,
            "disposition": "research_only_no_execution",
        })


def _version_reasons(evidence: VersionEvidence, target: int, *,
                     unknown: ReleaseReason, mixed: ReleaseReason,
                     mismatch: ReleaseReason) -> list[ReleaseReason]:
    if evidence.state is VersionState.UNKNOWN:
        return [unknown]
    if evidence.state is VersionState.MIXED:
        return [mixed]
    if evidence.versions != (target,):
        return [mismatch]
    return []


def _evaluate_versions(evidence: VersionEvidence, target: int, *,
                       unknown: ReleaseReason, mixed: ReleaseReason,
                       mismatch: ReleaseReason) -> list[ReleaseReason]:
    if type(evidence) is not VersionEvidence:
        raise TypeError("Explicit version evidence required")
    _positive_version(target)
    return _version_reasons(evidence, target, unknown=unknown, mixed=mixed,
                            mismatch=mismatch)


def evaluate_release_compatibility(
    plan: StagedReleasePlan,
    observation: ReleaseObservation,
    *,
    expected_plan_sha256: str,
    expected_schema_sha256: str,
    expected_source_sha256: str,
    expected_experimental_artifacts_sha256: str,
    now: datetime,
) -> ReleaseCompatibilityReceipt:
    """Evaluate exact pins, versions and recovery readiness without executing.

    Unknown or mixed versions deny the new capability. A previous known-safe
    research-only status is reported explicitly and is usable as a safe
    fallback only when the plan identity, scope, freshness, recovery pins and
    previous target pins are all verified. No result authorizes deployment,
    installation, rollback, authentication changes or live activation.
    """
    if type(plan) is not StagedReleasePlan or type(observation) is not ReleaseObservation:
        raise TypeError("Validated staged release plan and observation required")
    for pin in (expected_plan_sha256, expected_schema_sha256, expected_source_sha256,
                expected_experimental_artifacts_sha256):
        _digest(pin)
    checked = utc_time(now)
    reasons: set[ReleaseReason] = set()

    plan_pin_ok = hmac.compare_digest(plan.sha256, expected_plan_sha256)
    if not plan_pin_ok:
        reasons.add(ReleaseReason.PLAN_PIN_MISMATCH)
    expected_schema_ok = hmac.compare_digest(plan.schema_sha256, expected_schema_sha256)
    expected_source_ok = hmac.compare_digest(plan.source_sha256, expected_source_sha256)
    expected_artifacts_ok = hmac.compare_digest(
        plan.experimental_artifacts_sha256, expected_experimental_artifacts_sha256)
    if not expected_schema_ok:
        reasons.add(ReleaseReason.SCHEMA_PIN_MISMATCH)
    if not expected_source_ok:
        reasons.add(ReleaseReason.SOURCE_PIN_MISMATCH)
    if not expected_artifacts_ok:
        reasons.add(ReleaseReason.ARTIFACT_PIN_MISMATCH)

    observed_scope_valid = observation.scope.environment in _RESEARCH_ENVIRONMENTS
    if not observed_scope_valid:
        reasons.add(ReleaseReason.EXTERNAL_UNQUALIFIED)
    scope_ok = observation.scope == plan.scope and observed_scope_valid
    if observation.scope != plan.scope:
        reasons.add(ReleaseReason.SCOPE_MISMATCH)

    plan_current = plan.created_at <= checked < plan.expires_at
    if not plan_current:
        reasons.add(ReleaseReason.PLAN_NOT_CURRENT)
    observation_current = observation.observed_at <= checked < observation.expires_at
    if not observation_current:
        reasons.add(ReleaseReason.STALE_EVIDENCE)

    observed_schema_ok = hmac.compare_digest(observation.schema_sha256, plan.schema_sha256)
    observed_source_ok = hmac.compare_digest(observation.source_sha256, plan.source_sha256)
    observed_artifacts_ok = hmac.compare_digest(
        observation.experimental_artifacts_sha256, plan.experimental_artifacts_sha256)
    if not observed_schema_ok:
        reasons.add(ReleaseReason.SCHEMA_PIN_MISMATCH)
    if not observed_source_ok:
        reasons.add(ReleaseReason.SOURCE_PIN_MISMATCH)
    if not observed_artifacts_ok:
        reasons.add(ReleaseReason.ARTIFACT_PIN_MISMATCH)

    reasons.update(_evaluate_versions(
        observation.release_version, plan.release_version,
        unknown=ReleaseReason.UNKNOWN_RELEASE_VERSION,
        mixed=ReleaseReason.MIXED_RELEASE_VERSION,
        mismatch=ReleaseReason.RELEASE_VERSION_MISMATCH))
    reasons.update(_evaluate_versions(
        observation.schema_revision, plan.schema_revision,
        unknown=ReleaseReason.UNKNOWN_SCHEMA_REVISION,
        mixed=ReleaseReason.MIXED_SCHEMA_REVISION,
        mismatch=ReleaseReason.SCHEMA_REVISION_MISMATCH))

    recovery = plan.recovery
    recovery_pin_ok = hmac.compare_digest(observation.recovery_plan_sha256, recovery.sha256)
    recovery_ready = observation.backup_ready and observation.rollback_ready
    if not recovery_pin_ok:
        reasons.add(ReleaseReason.RECOVERY_PIN_MISMATCH)
    if not recovery_ready:
        reasons.add(ReleaseReason.RECOVERY_UNAVAILABLE)

    previous_pins_ok = (
        hmac.compare_digest(observation.previous_schema_sha256,
                            recovery.previous_schema_sha256)
        and hmac.compare_digest(observation.previous_source_sha256,
                                recovery.previous_source_sha256)
        and hmac.compare_digest(observation.previous_artifact_sha256,
                                recovery.previous_artifact_sha256))
    if not previous_pins_ok:
        reasons.add(ReleaseReason.PREVIOUS_PIN_MISMATCH)
    if observation.previous_safe_research is PreviousResearchStatus.KNOWN_UNSAFE:
        reasons.add(ReleaseReason.PREVIOUS_RESEARCH_UNSAFE)
    elif observation.previous_safe_research is PreviousResearchStatus.UNKNOWN:
        reasons.add(ReleaseReason.PREVIOUS_RESEARCH_UNKNOWN)

    ordered_reasons = tuple(reason for reason in ReleaseReason if reason in reasons)
    new_capability_ready = not ordered_reasons
    identity_ok = (plan_pin_ok and expected_schema_ok and expected_source_ok
                   and expected_artifacts_ok and scope_ok and plan_current
                   and observation_current and recovery_pin_ok and recovery_ready)
    previous_research_ready = (
        identity_ok and previous_pins_ok
        and observation.previous_safe_research is PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY)
    research_ready = identity_ok and (new_capability_ready or previous_research_ready)
    degraded = not new_capability_ready
    fallback_active = identity_ok and not new_capability_ready and previous_research_ready

    return ReleaseCompatibilityReceipt(
        plan.sha256, observation.sha256, observation.previous_safe_research,
        new_capability_ready, previous_research_ready, research_ready, degraded,
        fallback_active, ordered_reasons, checked,
    )

"""Immutable research-only registry for opaque synthetic model evidence.

This is a pure reference contract, not a trainer, predictor, authenticated
registry, holdout-lock service or promotion authority. Artifact/code bytes are
only hashed; never imported, deserialized or executed. The trusted caller must
independently establish the dataset, precommitment, rights and clock evidence.
No model can become financially actionable through this module.
"""

from dataclasses import dataclass, fields, replace
from datetime import datetime
from enum import Enum
from hashlib import sha256
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.market_data import SyntheticStream
from ai_quant.research_validation import (
    ExperimentPlan, SplitReceipt, SyntheticDataset, ValidationStatus, qualify_experiment,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, evaluate_source_rights,
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_ENTRIES = 128
_MAX_ARTIFACT = 16 * 1024 * 1024
_MAX_CODE = 1024 * 1024
_MAX_TOTAL = 64 * 1024 * 1024
_MAX_RIGHTS = 1024
_MAX_SAMPLES = 100_000
_PURPOSES = (DataPurpose.INTERNAL_RESEARCH, DataPurpose.TRAINING)


class ModelRegistryError(ValueError):
    """Candidate, lineage or registry evidence is not reproducible."""


class ModelState(Enum):
    RESEARCH_EVIDENCE = "research-evidence-only"
    ABSTAIN = "abstain"
    QUARANTINED = "quarantined"


class ModelReason(Enum):
    UNKNOWN_MODEL = "unknown-model"
    PIN_MISMATCH = "manifest-pin-mismatch"
    INCOMPATIBLE = "incompatible-research-context"
    STALE_CONTEXT = "registry-state-after-check"
    RIGHTS_UNAVAILABLE = "current-rights-unavailable"
    REVOKED = "model-or-predecessor-revoked"


class RevocationReason(Enum):
    RETRACTED = "evidence-retracted"
    RIGHTS_REVOKED = "rights-revoked"
    WITHDRAWN = "candidate-withdrawn"


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit model or sample identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _version(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Positive bounded model version required")


def _scope(scope: Scope, stream: SyntheticStream) -> None:
    if (type(scope) is not Scope or scope.environment is not Environment.HISTORICAL
            or type(stream) is not SyntheticStream):
        raise ValueError("Explicit historical synthetic research scope required")


def _scope_dict(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _stream_dict(stream: SyntheticStream) -> dict[str, str]:
    return {"dataset_id": stream.dataset_id, "venue": stream.venue, "instrument": stream.instrument}


def _bytes(value: bytes, bound: int) -> str:
    if type(value) is not bytes or not 0 < len(value) <= bound:
        raise ModelRegistryError("Opaque evidence must be nonempty, bounded immutable bytes")
    return sha256(value).hexdigest()


def feature_schema_digest(plan: ExperimentPlan) -> str:
    """Bind the exact ordered feature schema and declared outcome target."""
    if type(plan) is not ExperimentPlan:
        raise TypeError("Validated experiment plan required")
    return canonical_hash({"kind": "research-feature-schema-v1",
                           "feature_ids": plan.feature_ids, "target_id": plan.target_id})


def _sample_ids(ids: tuple[str, ...]) -> None:
    if type(ids) is not tuple or not 0 < len(ids) <= _MAX_SAMPLES:
        raise ModelRegistryError("Nonempty bounded immutable sample identities required")
    for identity in ids:
        _identity(identity)
    if len(set(ids)) != len(ids):
        raise ModelRegistryError("Duplicate sample identities")


def partition_digest(dataset: SyntheticDataset, plan: ExperimentPlan,
                     ids: tuple[str, ...], partition: str) -> str:
    """Bind ordered sample membership, dataset, plan and distinct partition role."""
    if type(dataset) is not SyntheticDataset or type(plan) is not ExperimentPlan:
        raise TypeError("Validated dataset and experiment plan required")
    if type(partition) is not str or partition not in ("train", "holdout"):
        raise ValueError("Explicit training or holdout partition required")
    if dataset.sha256 != plan.dataset_sha256:
        raise ModelRegistryError("Dataset differs from experiment pin")
    _sample_ids(ids)
    return canonical_hash({"kind": "research-model-partition-v1", "partition": partition,
                           "dataset_sha256": dataset.sha256, "plan_sha256": plan.sha256,
                           "sample_ids": ids})


def _rights_records(requests: tuple[RightsRequest, ...],
                    current: tuple[RightsRecord, ...]) -> tuple[RightsRecord, ...]:
    if (type(requests) is not tuple or len(requests) != len(_PURPOSES)
            or any(type(request) is not RightsRequest for request in requests)
            or tuple(request.purpose for request in requests) != _PURPOSES
            or requests[0].scope != requests[1].scope):
        raise ModelRegistryError("Exact ordered research and training rights requests required")
    if (type(current) is not tuple or len(current) > _MAX_RIGHTS
            or any(type(record) is not RightsRecord for record in current)):
        raise ModelRegistryError("Bounded immutable current rights records required")
    by_key = {}
    for record in current:
        key = (record.scope, record.purpose)
        if key in by_key:
            raise ModelRegistryError("Ambiguous current rights record")
        by_key[key] = record
    try:
        return tuple(by_key[(request.scope, request.purpose)] for request in requests)
    except KeyError as error:
        raise ModelRegistryError("Missing current model rights record") from error


def rights_binding_digest(requests: tuple[RightsRequest, ...],
                          current: tuple[RightsRecord, ...]) -> str:
    """Bind purpose-specific request context and the exact current records."""
    records = _rights_records(requests, current)
    return canonical_hash({"kind": "research-model-rights-v1", "bindings": [
        {"scope": request.scope.to_dict(), "purpose": request.purpose.value,
         "terms_revision": request.terms_revision, "evidence_id": request.evidence_id,
         "evidence_sha256": request.evidence_sha256, "record_sha256": record.sha256}
        for request, record in zip(requests, records, strict=True)
    ]})


def _validate_rights_scope(requests: tuple[RightsRequest, ...], stream: SyntheticStream) -> None:
    scope = requests[0].scope
    if (scope.origin is not SourceOrigin.SYNTHETIC or scope.product is not MarketProduct.SPOT
            or scope.source_id != "fixture-" + stream.dataset_id
            or scope.venue_entity != "fixture-" + stream.venue):
        raise ModelRegistryError("Rights do not match the synthetic model dataset and venue")


def _allowed_rights(requests: tuple[RightsRequest, ...], current: tuple[RightsRecord, ...],
                    stream: SyntheticStream, pin: str, now: datetime) -> bool:
    records = _rights_records(requests, current)
    _validate_rights_scope(requests, stream)
    return (hmac.compare_digest(rights_binding_digest(requests, records), pin)
            and all(evaluate_source_rights(request, record, checked_at=now).allowed
                    for request, record in zip(requests, records, strict=True)))


@dataclass(frozen=True, slots=True)
class ModelManifest:
    """Immutable research candidate pins.

    Schema 1 preserves the legacy pre-split artifact precommitment.
    Schema 2 records completed artifact creation after split qualification;
    a fitting component must independently prove when bytes were produced.
    """

    schema_version: int
    model_id: str
    version: int
    predecessor_sha256: str | None
    scope: Scope
    stream: SyntheticStream
    dataset_sha256: str
    feature_schema_sha256: str
    code_sha256: str
    artifact_sha256: str
    artifact_size: int
    rights_sha256: str
    plan_sha256: str
    split_sha256: str
    training_sha256: str
    holdout_sha256: str
    created_at: datetime

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version not in (1, 2):
            raise ValueError("Unsupported model manifest schema")
        _identity(self.model_id)
        _version(self.version)
        _scope(self.scope, self.stream)
        if self.version == 1:
            if self.predecessor_sha256 is not None:
                raise ValueError("First model version cannot have a predecessor")
        else:
            _digest(self.predecessor_sha256)
        for name in ("dataset_sha256", "feature_schema_sha256", "code_sha256",
                     "artifact_sha256", "rights_sha256", "plan_sha256", "split_sha256",
                     "training_sha256", "holdout_sha256"):
            _digest(getattr(self, name))
        if type(self.artifact_size) is not int or not 0 < self.artifact_size <= _MAX_ARTIFACT:
            raise ValueError("Artifact size outside fixture limits")
        object.__setattr__(self, "created_at", utc_time(self.created_at))

    @property
    def sha256(self) -> str:
        body = {field.name: getattr(self, field.name) for field in fields(self)}
        body["scope"] = _scope_dict(self.scope)
        body["stream"] = _stream_dict(self.stream)
        return canonical_hash({"kind": f"synthetic-research-model-v{self.schema_version}", "manifest": body})


@dataclass(frozen=True, slots=True)
class ModelCompatibility:
    """Independently expected research context; not a permission certificate."""

    scope: Scope
    stream: SyntheticStream
    dataset_sha256: str
    feature_schema_sha256: str
    code_sha256: str
    rights_sha256: str
    plan_sha256: str
    split_sha256: str
    training_sha256: str
    holdout_sha256: str
    artifact_sha256: str

    def __post_init__(self) -> None:
        _scope(self.scope, self.stream)
        for field in fields(self)[2:]:
            _digest(getattr(self, field.name))

    @classmethod
    def from_manifest(cls, manifest: ModelManifest) -> "ModelCompatibility":
        if type(manifest) is not ModelManifest:
            raise TypeError("Validated model manifest required")
        return cls(*(getattr(manifest, field.name) for field in fields(cls)))


def _verify_lineage(manifest: ModelManifest, dataset: SyntheticDataset,
                    plan: ExperimentPlan, split: SplitReceipt,
                    training_ids: tuple[str, ...], checked: datetime) -> None:
    if (type(dataset) is not SyntheticDataset or type(plan) is not ExperimentPlan
            or type(split) is not SplitReceipt):
        raise TypeError("Validated dataset, experiment and split evidence required")
    chronology = (
        plan.registered_at <= manifest.created_at < split.evaluated_at <= checked
        if manifest.schema_version == 1 else
        plan.registered_at < split.evaluated_at <= manifest.created_at <= checked
    )
    if (manifest.stream != dataset.stream or manifest.dataset_sha256 != dataset.sha256
            or manifest.plan_sha256 != plan.sha256 or plan.dataset_sha256 != dataset.sha256
            or manifest.feature_schema_sha256 != feature_schema_digest(plan)
            or not chronology):
        raise ModelRegistryError("Model dataset, experiment or chronology mismatch")
    try:
        reproduced = qualify_experiment(dataset, plan, expected_plan_sha256=manifest.plan_sha256,
                                        evaluated_at=split.evaluated_at)
    except ValueError as error:
        raise ModelRegistryError("Model split cannot be independently reproduced") from error
    if (reproduced != split or any(type(getattr(reproduced, field.name)) is not
            type(getattr(split, field.name)) for field in fields(SplitReceipt))
            or split.status is not ValidationStatus.COMPLETE
            or manifest.split_sha256 != split.provenance_sha256):
        raise ModelRegistryError("Model lacks complete matching chronological split evidence")
    _sample_ids(training_ids)
    if (training_ids != split.train_ids or set(training_ids).intersection(split.holdout_ids)
            or manifest.training_sha256 != partition_digest(dataset, plan, training_ids, "train")
            or manifest.holdout_sha256 != partition_digest(dataset, plan, split.holdout_ids, "holdout")):
        raise ModelRegistryError("Model training or holdout partition mismatch")


@dataclass(frozen=True, slots=True)
class ModelEntry:
    """Immutable registration receipt retaining exact opaque source bytes."""

    manifest: ModelManifest
    artifact: bytes
    code: bytes
    rights_requests: tuple[RightsRequest, ...]
    rights_records: tuple[RightsRecord, ...]
    dataset: SyntheticDataset
    plan: ExperimentPlan
    split: SplitReceipt
    training_ids: tuple[str, ...]
    registered_at: datetime

    def __post_init__(self) -> None:
        if type(self.manifest) is not ModelManifest:
            raise TypeError("Validated model manifest required")
        checked = utc_time(self.registered_at)
        object.__setattr__(self, "registered_at", checked)
        if (checked < self.manifest.created_at
                or _bytes(self.artifact, _MAX_ARTIFACT) != self.manifest.artifact_sha256
                or len(self.artifact) != self.manifest.artifact_size
                or _bytes(self.code, _MAX_CODE) != self.manifest.code_sha256):
            raise ModelRegistryError("Registration bytes or time do not match manifest")
        _verify_lineage(self.manifest, self.dataset, self.plan, self.split, self.training_ids, checked)
        records = _rights_records(self.rights_requests, self.rights_records)
        if records != self.rights_records or not all(
                _allowed_rights(self.rights_requests, records, self.manifest.stream,
                                self.manifest.rights_sha256, stamp)
                for stamp in (self.manifest.created_at, checked)):
            raise ModelRegistryError("Invalid registered rights binding")


@dataclass(frozen=True, slots=True)
class ModelRevocation:
    model_id: str
    version: int
    manifest_sha256: str
    reason: RevocationReason
    recorded_at: datetime

    def __post_init__(self) -> None:
        _identity(self.model_id)
        _version(self.version)
        _digest(self.manifest_sha256)
        if type(self.reason) is not RevocationReason:
            raise TypeError("Explicit revocation reason required")
        object.__setattr__(self, "recorded_at", utc_time(self.recorded_at))


@dataclass(frozen=True, slots=True)
class ModelRegistry:
    """Small append-only reference snapshot. Never authoritative state."""

    entries: tuple[ModelEntry, ...] = ()
    revocations: tuple[ModelRevocation, ...] = ()

    def __post_init__(self) -> None:
        if (type(self.entries) is not tuple or len(self.entries) > _MAX_ENTRIES
                or any(type(entry) is not ModelEntry for entry in self.entries)
                or type(self.revocations) is not tuple or len(self.revocations) > _MAX_ENTRIES
                or any(type(record) is not ModelRevocation for record in self.revocations)):
            raise ModelRegistryError("Bounded immutable registry evidence required")
        if sum(len(entry.artifact) + len(entry.code) for entry in self.entries) > _MAX_TOTAL:
            raise ModelRegistryError("Registry opaque bytes exceed fixture bound")
        if sum(len(entry.dataset.observations) for entry in self.entries) > _MAX_SAMPLES:
            raise ModelRegistryError("Registry sample evidence exceeds fixture bound")
        latest = {}
        by_key = {}
        previous_time = None
        for entry in self.entries:
            manifest = entry.manifest
            prior = latest.get(manifest.model_id)
            if (previous_time is not None and entry.registered_at < previous_time
                    or prior is None and manifest.version != 1
                    or prior is not None and (
                        manifest.version != prior.manifest.version + 1
                        or manifest.predecessor_sha256 != prior.manifest.sha256
                        or manifest.scope != prior.manifest.scope
                        or manifest.stream.venue != prior.manifest.stream.venue
                        or manifest.stream.instrument != prior.manifest.stream.instrument
                        or manifest.created_at < prior.manifest.created_at)):
                raise ModelRegistryError("Invalid registry version or chronology")
            latest[manifest.model_id] = entry
            by_key[(manifest.model_id, manifest.version)] = entry
            previous_time = entry.registered_at
        previous_time = None
        seen = set()
        for record in self.revocations:
            key = (record.model_id, record.version)
            existing = by_key.get(key)
            if (existing is None or key in seen
                    or record.manifest_sha256 != existing.manifest.sha256
                    or record.recorded_at < existing.registered_at
                    or previous_time is not None and record.recorded_at < previous_time):
                raise ModelRegistryError("Invalid registry revocation evidence")
            if any(entry.manifest.model_id == record.model_id and entry.manifest.version > record.version
                   and entry.registered_at > record.recorded_at for entry in self.entries):
                raise ModelRegistryError("New model version follows revoked predecessor")
            seen.add(key)
            previous_time = record.recorded_at

    @property
    def last_changed_at(self) -> datetime | None:
        times = tuple(entry.registered_at for entry in self.entries) + tuple(
            record.recorded_at for record in self.revocations)
        return max(times, default=None)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-model-registry-v1",
            "entries": [[entry.manifest.sha256, entry.registered_at] for entry in self.entries],
            "revocations": [[item.model_id, item.version, item.manifest_sha256,
                             item.reason.value, item.recorded_at] for item in self.revocations],
        })


def _current_time(registry: ModelRegistry, now: datetime) -> datetime:
    if type(registry) is not ModelRegistry:
        raise TypeError("Validated model registry required")
    return utc_time(now)


def _revoked(registry: ModelRegistry, manifest: ModelManifest) -> bool:
    return any(item.model_id == manifest.model_id and item.version <= manifest.version
               for item in registry.revocations)


def register_model(registry: ModelRegistry, *, manifest: ModelManifest, artifact: bytes,
                   code: bytes, dataset: SyntheticDataset, plan: ExperimentPlan,
                   split: SplitReceipt, training_ids: tuple[str, ...],
                   rights_requests: tuple[RightsRequest, ...],
                   current_rights: tuple[RightsRecord, ...], now: datetime,
                   expected_manifest_sha256: str) -> ModelRegistry:
    """Validate and append one immutable research candidate, with no promotion."""
    checked = _current_time(registry, now)
    if (type(manifest) is not ModelManifest or type(dataset) is not SyntheticDataset
            or type(plan) is not ExperimentPlan or type(split) is not SplitReceipt):
        raise TypeError("Validated model, dataset, experiment and split evidence required")
    _digest(expected_manifest_sha256)
    if not hmac.compare_digest(manifest.sha256, expected_manifest_sha256):
        raise ModelRegistryError("Expected model manifest differs from evidence")
    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        raise ModelRegistryError("Registry change clock regressed")
    records = _rights_records(rights_requests, current_rights)
    entry = ModelEntry(manifest, artifact, code, rights_requests, records,
                       dataset, plan, split, training_ids, checked)
    for existing in registry.entries:
        if (existing.manifest.model_id, existing.manifest.version) == (manifest.model_id, manifest.version):
            if replace(entry, registered_at=existing.registered_at) != existing:
                raise ModelRegistryError("Conflicting immutable model version")
            return registry
    if _revoked(registry, manifest):
        raise ModelRegistryError("A revoked model lineage cannot acquire a new version")
    return replace(registry, entries=registry.entries + (entry,))


def revoke_model(registry: ModelRegistry, *, model_id: str, version: int,
                 expected_manifest_sha256: str, reason: RevocationReason,
                 now: datetime) -> ModelRegistry:
    """Append an asserted synthetic revocation; preserve all historical bytes."""
    checked = _current_time(registry, now)
    record = ModelRevocation(model_id, version, expected_manifest_sha256, reason, checked)
    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        raise ModelRegistryError("Registry change clock regressed")
    for existing in registry.revocations:
        if (existing.model_id, existing.version) == (model_id, version):
            if replace(record, recorded_at=existing.recorded_at) != existing:
                raise ModelRegistryError("Conflicting immutable model revocation")
            return registry
    return replace(registry, revocations=registry.revocations + (record,))


@dataclass(frozen=True, slots=True)
class ModelAssessment:
    state: ModelState
    reasons: tuple[ModelReason, ...]
    manifest_sha256: str | None
    registry_sha256: str
    checked_at: datetime

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False


def assess_model(registry: ModelRegistry, *, model_id: str, version: int,
                 expected_manifest_sha256: str, compatibility: ModelCompatibility,
                 current_rights: tuple[RightsRecord, ...], now: datetime) -> ModelAssessment:
    """Return availability of research evidence only; unknown context abstains."""
    checked = _current_time(registry, now)
    _identity(model_id)
    _version(version)
    _digest(expected_manifest_sha256)
    if type(compatibility) is not ModelCompatibility:
        raise TypeError("Explicit independently expected compatibility required")

    def result(state, reason, manifest=None):
        return ModelAssessment(state, () if reason is None else (reason,),
                               None if manifest is None else manifest.sha256, registry.sha256, checked)

    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        return result(ModelState.ABSTAIN, ModelReason.STALE_CONTEXT)
    entry = next((entry for entry in registry.entries
                  if (entry.manifest.model_id, entry.manifest.version) == (model_id, version)), None)
    if entry is None:
        return result(ModelState.ABSTAIN, ModelReason.UNKNOWN_MODEL)
    manifest = entry.manifest
    if not hmac.compare_digest(manifest.sha256, expected_manifest_sha256):
        return result(ModelState.ABSTAIN, ModelReason.PIN_MISMATCH, manifest)
    if ModelCompatibility.from_manifest(manifest) != compatibility:
        return result(ModelState.ABSTAIN, ModelReason.INCOMPATIBLE, manifest)
    if _revoked(registry, manifest):
        return result(ModelState.QUARANTINED, ModelReason.REVOKED, manifest)
    try:
        for ancestor in registry.entries:
            parent = ancestor.manifest
            if parent.model_id == model_id and parent.version <= version and not _allowed_rights(
                    ancestor.rights_requests, current_rights, parent.stream, parent.rights_sha256, checked):
                return result(ModelState.QUARANTINED, ModelReason.RIGHTS_UNAVAILABLE, manifest)
    except ModelRegistryError:
        return result(ModelState.QUARANTINED, ModelReason.RIGHTS_UNAVAILABLE, manifest)
    return result(ModelState.RESEARCH_EVIDENCE, None, manifest)

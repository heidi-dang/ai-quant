"""Immutable synthetic knowledge source evidence; no retrieval or execution.

Source text is opaque untrusted bytes stored only for exact digest verification.
Nothing in this module fetches locators, renders or interprets text, executes
source-provided instructions or code, shares content externally or grants a
financial action. Registration, revision, disposition and assessment are pure
in-memory contracts over synthetic historical fixtures. A trusted caller must
independently supply the expected digest and current review/rights evidence.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.source_policy import SourceOrigin


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_FIXTURE_PREFIX = "fixture-"
_MAX_ENTRIES = 10_000
_MAX_DISPOSITIONS = 10_000
_MAX_VERSION = 2**63 - 1
_MAX_CONTENT = 64 * 1024
_MAX_TOTAL_CONTENT = 8 * 1024 * 1024
_MAX_LIFETIME = timedelta(days=366)


class KnowledgeRegistryError(ValueError):
    """Knowledge source, revision or disposition evidence is invalid."""


KnowledgeError = KnowledgeRegistryError


class KnowledgePurpose(Enum):
    RESEARCH = "research"
    EDUCATION = "education"
    RISK_REVIEW = "risk-review"
    TRAINING = "training"
    EXPORT = "export"


_UNQUALIFIED_PURPOSES = frozenset((KnowledgePurpose.TRAINING, KnowledgePurpose.EXPORT))


class CredibilityStatus(Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    LOW_CREDIBILITY = "low-credibility"
    DISPUTED = "disputed"


class KnowledgeState(Enum):
    RESEARCH_ELIGIBLE = "research-eligible-only"
    ABSTAIN = "abstain"
    QUARANTINED = "quarantined"


class KnowledgeReason(Enum):
    STALE_CONTEXT = "registry-state-after-check"
    UNKNOWN_SOURCE = "unknown-source"
    PIN_MISMATCH = "source-digest-mismatch"
    EXTERNAL_UNQUALIFIED = "external-unqualified"
    SUPERSEDED = "superseded-by-revision"
    SOURCE_REVOKED = "source-revoked"
    SOURCE_QUARANTINED = "source-quarantined"
    PURPOSE_UNQUALIFIED = "purpose-unqualified"
    PURPOSE_MISMATCH = "purpose-mismatch"
    UNVERIFIED_CREDIBILITY = "unverified-credibility"
    LOW_CREDIBILITY = "low-credibility"
    DISPUTED_CREDIBILITY = "disputed-credibility"
    NOT_YET_OBSERVED = "not-yet-observed"
    EXPIRED = "expired"


class DispositionKind(Enum):
    REVOKED = "revoked"
    QUARANTINED = "quarantined"


class DispositionReason(Enum):
    RETRACTED = "retracted"
    RIGHTS_REVOKED = "rights-revoked"
    AUTHOR_WITHDRAWN = "author-withdrawn"
    LOW_CREDIBILITY = "low-credibility"
    CONTRADICTED = "contradicted"
    PROMPT_INJECTION = "prompt-injection"


def _identifier(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded identifier required")


def _fixture_identifier(value: str) -> None:
    _identifier(value)
    if not value.startswith(_FIXTURE_PREFIX) or value == _FIXTURE_PREFIX:
        raise ValueError("Synthetic identities require the reserved fixture namespace")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _version(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_VERSION:
        raise ValueError("Positive bounded source version required")


def _scope_dict(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


@dataclass(frozen=True, slots=True)
class KnowledgeProvenance:
    """Typed synthetic publication provenance; locator is opaque, never fetched."""

    organization: str
    author: str
    locator: str
    published_at: datetime
    observed_at: datetime
    origin: SourceOrigin

    def __post_init__(self) -> None:
        if type(self.origin) is not SourceOrigin:
            raise TypeError("Explicit source origin required")
        if self.origin is SourceOrigin.SYNTHETIC:
            for value in (self.organization, self.author, self.locator):
                _fixture_identifier(value)
        else:
            for value in (self.organization, self.author, self.locator):
                _identifier(value)
        published = utc_time(self.published_at)
        observed = utc_time(self.observed_at)
        if observed < published:
            raise ValueError("Source observation cannot precede publication")
        object.__setattr__(self, "published_at", published)
        object.__setattr__(self, "observed_at", observed)

    def to_dict(self) -> dict[str, object]:
        return {
            "organization": self.organization,
            "author": self.author,
            "locator": self.locator,
            "published_at": self.published_at,
            "observed_at": self.observed_at,
            "origin": self.origin.value,
        }


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    """One immutable source evidence version with opaque untrusted content."""

    schema_version: int
    source_id: str
    version: int
    predecessor_sha256: str | None
    scope: Scope
    purpose: KnowledgePurpose
    credibility: CredibilityStatus
    provenance: KnowledgeProvenance
    content: bytes
    content_sha256: str
    rights_revision: str
    rights_evidence_sha256: str
    reviewer: str
    reviewed_at: datetime
    review_evidence_sha256: str
    expires_at: datetime

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported knowledge source schema version")
        if type(self.provenance) is not KnowledgeProvenance:
            raise TypeError("Typed synthetic provenance required")
        if self.provenance.origin is SourceOrigin.SYNTHETIC:
            _fixture_identifier(self.source_id)
        else:
            _identifier(self.source_id)
        _version(self.version)
        if self.version == 1:
            if self.predecessor_sha256 is not None:
                raise ValueError("First source version cannot have a predecessor")
        else:
            _digest(self.predecessor_sha256)
        if (type(self.scope) is not Scope
                or self.scope.environment is not Environment.HISTORICAL):
            raise ValueError("Explicit historical synthetic research scope required")
        if type(self.purpose) is not KnowledgePurpose:
            raise TypeError("Explicit knowledge purpose required")
        if type(self.credibility) is not CredibilityStatus:
            raise TypeError("Explicit credibility status required")
        if type(self.content) is not bytes or not 0 < len(self.content) <= _MAX_CONTENT:
            raise KnowledgeRegistryError("Bounded immutable untrusted source bytes required")
        _digest(self.content_sha256)
        if not hmac.compare_digest(sha256(self.content).hexdigest(), self.content_sha256):
            raise KnowledgeRegistryError("Source content digest mismatch")
        _fixture_identifier(self.rights_revision)
        _digest(self.rights_evidence_sha256)
        _fixture_identifier(self.reviewer)
        _digest(self.review_evidence_sha256)
        reviewed = utc_time(self.reviewed_at)
        expires = utc_time(self.expires_at)
        if not self.provenance.observed_at <= reviewed < expires:
            raise ValueError("Review and expiry must follow source observation")
        if expires - self.provenance.observed_at > _MAX_LIFETIME:
            raise ValueError("Source expiry exceeds the bounded fixture lifetime")
        object.__setattr__(self, "reviewed_at", reviewed)
        object.__setattr__(self, "expires_at", expires)

    @property
    def sha256(self) -> str:
        """Canonical content identity; not authentication or permission."""
        return canonical_hash({
            "kind": "synthetic-knowledge-source-v1",
            "schema_version": self.schema_version,
            "source_id": self.source_id,
            "version": self.version,
            "predecessor_sha256": self.predecessor_sha256,
            "scope": _scope_dict(self.scope),
            "purpose": self.purpose.value,
            "credibility": self.credibility.value,
            "provenance": self.provenance.to_dict(),
            "content_sha256": self.content_sha256,
            "rights_revision": self.rights_revision,
            "rights_evidence_sha256": self.rights_evidence_sha256,
            "reviewer": self.reviewer,
            "reviewed_at": self.reviewed_at,
            "review_evidence_sha256": self.review_evidence_sha256,
            "expires_at": self.expires_at,
        })


@dataclass(frozen=True, slots=True)
class KnowledgeEntry:
    """Registration time bound to one immutable source evidence record."""

    source: KnowledgeSource
    registered_at: datetime

    def __post_init__(self) -> None:
        if type(self.source) is not KnowledgeSource:
            raise TypeError("Validated knowledge source required")
        registered = utc_time(self.registered_at)
        if not self.source.reviewed_at <= registered < self.source.expires_at:
            raise KnowledgeRegistryError("Registration time is outside reviewed source lifetime")
        object.__setattr__(self, "registered_at", registered)


@dataclass(frozen=True, slots=True)
class KnowledgeDisposition:
    """Append-only revocation or quarantine pinned to an exact source digest."""

    source_id: str
    source_version: int
    source_sha256: str
    kind: DispositionKind
    reason: DispositionReason
    recorded_at: datetime

    def __post_init__(self) -> None:
        _identifier(self.source_id)
        _version(self.source_version)
        _digest(self.source_sha256)
        if type(self.kind) is not DispositionKind:
            raise TypeError("Explicit disposition kind required")
        if type(self.reason) is not DispositionReason:
            raise TypeError("Explicit disposition reason required")
        object.__setattr__(self, "recorded_at", utc_time(self.recorded_at))

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-knowledge-disposition-v1",
            "source_id": self.source_id,
            "source_version": self.source_version,
            "source_sha256": self.source_sha256,
            "disposition": self.kind.value,
            "reason": self.reason.value,
            "recorded_at": self.recorded_at,
        })


@dataclass(frozen=True, slots=True)
class KnowledgeRegistry:
    """Small append-only synthetic snapshot; never authoritative external state."""

    entries: tuple[KnowledgeEntry, ...] = ()
    dispositions: tuple[KnowledgeDisposition, ...] = ()

    def __post_init__(self) -> None:
        if (type(self.entries) is not tuple or len(self.entries) > _MAX_ENTRIES
                or type(self.dispositions) is not tuple
                or len(self.dispositions) > _MAX_DISPOSITIONS):
            raise KnowledgeRegistryError("Bounded immutable knowledge registry required")
        if any(type(entry) is not KnowledgeEntry for entry in self.entries):
            raise KnowledgeRegistryError("Validated knowledge entries required")
        if any(type(record) is not KnowledgeDisposition for record in self.dispositions):
            raise KnowledgeRegistryError("Validated knowledge dispositions required")
        if sum(len(entry.source.content) for entry in self.entries) > _MAX_TOTAL_CONTENT:
            raise KnowledgeRegistryError("Registry source content exceeds fixture bound")

        latest: dict[str, KnowledgeEntry] = {}
        by_key: dict[tuple[str, int], KnowledgeEntry] = {}
        previous_time = None
        for entry in self.entries:
            source = entry.source
            if source.provenance.origin is not SourceOrigin.SYNTHETIC:
                raise KnowledgeRegistryError("External knowledge sources are unqualified")
            if previous_time is not None and entry.registered_at < previous_time:
                raise KnowledgeRegistryError("Knowledge registry entry clock regressed")
            key = (source.source_id, source.version)
            if key in by_key:
                raise KnowledgeRegistryError("Duplicate immutable knowledge source version")
            prior = latest.get(source.source_id)
            if prior is None:
                if source.version != 1:
                    raise KnowledgeRegistryError("Knowledge source lineage must begin at version 1")
            elif (source.version != prior.source.version + 1
                  or source.predecessor_sha256 != prior.source.sha256
                  or source.scope != prior.source.scope
                  or source.purpose is not prior.source.purpose
                  or source.provenance.organization != prior.source.provenance.organization
                  or source.provenance.observed_at < prior.source.provenance.observed_at
                  or source.reviewed_at < prior.source.reviewed_at):
                raise KnowledgeRegistryError("Invalid knowledge source revision chain")
            latest[source.source_id] = entry
            by_key[key] = entry
            previous_time = entry.registered_at

        seen = set()
        previous_time = None
        for record in self.dispositions:
            key = (record.source_id, record.source_version)
            entry = by_key.get(key)
            if (entry is None or key in seen
                    or record.source_sha256 != entry.source.sha256
                    or record.recorded_at < entry.registered_at
                    or previous_time is not None and record.recorded_at < previous_time):
                raise KnowledgeRegistryError("Invalid knowledge disposition evidence")
            if any(existing.source.source_id == record.source_id
                   and existing.source.version > record.source_version
                   and existing.registered_at > record.recorded_at
                   for existing in self.entries):
                raise KnowledgeRegistryError("Knowledge source revision followed disposition")
            seen.add(key)
            previous_time = record.recorded_at

    def current(self, source_id: str) -> KnowledgeEntry | None:
        return next((entry for entry in reversed(self.entries)
                     if entry.source.source_id == source_id), None)

    @property
    def last_changed_at(self) -> datetime | None:
        times = tuple(entry.registered_at for entry in self.entries) + tuple(
            record.recorded_at for record in self.dispositions)
        return max(times, default=None)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-knowledge-registry-v1",
            "entries": [[entry.source.sha256, entry.registered_at] for entry in self.entries],
            "dispositions": [
                [record.source_id, record.source_version, record.source_sha256,
                 record.kind.value, record.reason.value, record.recorded_at]
                for record in self.dispositions
            ],
        })


@dataclass(frozen=True, slots=True)
class KnowledgeAssessment:
    """Point-in-time research evidence availability, never content or permission."""

    state: KnowledgeState
    reasons: tuple[KnowledgeReason, ...]
    source_id: str
    version: int
    source_sha256: str | None
    registry_sha256: str
    checked_at: datetime

    @property
    def research_usable(self) -> bool:
        return self.state is KnowledgeState.RESEARCH_ELIGIBLE and not self.reasons

    @property
    def actionable(self) -> bool:
        return False

    @property
    def export_allowed(self) -> bool:
        return False

    @property
    def external_sharing_allowed(self) -> bool:
        return False


def _checked_time(registry: KnowledgeRegistry, now: datetime) -> datetime:
    if type(registry) is not KnowledgeRegistry:
        raise TypeError("Validated knowledge registry required")
    return utc_time(now)


def register_source(registry: KnowledgeRegistry, *, source: KnowledgeSource,
                    expected_source_sha256: str, now: datetime) -> KnowledgeRegistry:
    """Validate and append one synthetic source version without interpreting text."""
    checked = _checked_time(registry, now)
    if type(source) is not KnowledgeSource:
        raise TypeError("Validated knowledge source required")
    _digest(expected_source_sha256)
    if not hmac.compare_digest(source.sha256, expected_source_sha256):
        raise KnowledgeRegistryError("Expected source digest differs from evidence")
    if source.provenance.origin is not SourceOrigin.SYNTHETIC:
        raise KnowledgeRegistryError("External knowledge sources are unqualified")
    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        raise KnowledgeRegistryError("Knowledge registry change clock regressed")
    entry = KnowledgeEntry(source, checked)
    key = (source.source_id, source.version)
    for existing in registry.entries:
        if (existing.source.source_id, existing.source.version) == key:
            if replace(entry, registered_at=existing.registered_at) == existing:
                return registry
            raise KnowledgeRegistryError("Conflicting immutable knowledge source version")
    if any(record.source_id == source.source_id for record in registry.dispositions):
        raise KnowledgeRegistryError(
            "A revoked or quarantined source lineage cannot acquire a new version")
    return replace(registry, entries=registry.entries + (entry,))


def revise_source(registry: KnowledgeRegistry, *, source: KnowledgeSource,
                  expected_source_sha256: str, now: datetime) -> KnowledgeRegistry:
    """Append the next immutable revision; historical versions remain stored."""
    if type(source) is not KnowledgeSource:
        raise TypeError("Validated knowledge source required")
    if source.version < 2:
        raise KnowledgeRegistryError("Knowledge source revision must increment version")
    return register_source(registry, source=source,
                           expected_source_sha256=expected_source_sha256, now=now)


def _dispose_source(registry: KnowledgeRegistry, *, source_id: str, version: int,
                    expected_source_sha256: str, reason: DispositionReason,
                    now: datetime, kind: DispositionKind) -> KnowledgeRegistry:
    checked = _checked_time(registry, now)
    _identifier(source_id)
    _version(version)
    _digest(expected_source_sha256)
    if type(reason) is not DispositionReason:
        raise TypeError("Explicit disposition reason required")
    if type(kind) is not DispositionKind:
        raise TypeError("Explicit disposition kind required")
    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        raise KnowledgeRegistryError("Knowledge registry change clock regressed")
    entry = next((item for item in registry.entries
                  if (item.source.source_id, item.source.version) == (source_id, version)), None)
    if entry is None:
        raise KnowledgeRegistryError("Unknown knowledge source version")
    if not hmac.compare_digest(entry.source.sha256, expected_source_sha256):
        raise KnowledgeRegistryError("Expected source digest differs from evidence")
    record = KnowledgeDisposition(
        source_id, version, entry.source.sha256, kind, reason, checked)
    for existing in registry.dispositions:
        if (existing.source_id, existing.source_version) == (source_id, version):
            if replace(record, recorded_at=existing.recorded_at) == existing:
                return registry
            raise KnowledgeRegistryError("Conflicting immutable knowledge disposition")
    return replace(registry, dispositions=registry.dispositions + (record,))


def revoke_source(registry: KnowledgeRegistry, *, source_id: str, version: int,
                  expected_source_sha256: str, reason: DispositionReason,
                  now: datetime) -> KnowledgeRegistry:
    """Append a revocation pinned to the exact source digest, preserving history."""
    return _dispose_source(registry, source_id=source_id, version=version,
                           expected_source_sha256=expected_source_sha256,
                           reason=reason, now=now, kind=DispositionKind.REVOKED)


def quarantine_source(registry: KnowledgeRegistry, *, source_id: str, version: int,
                      expected_source_sha256: str, reason: DispositionReason,
                      now: datetime) -> KnowledgeRegistry:
    """Append a quarantine without deleting source or disposition evidence."""
    return _dispose_source(registry, source_id=source_id, version=version,
                           expected_source_sha256=expected_source_sha256,
                           reason=reason, now=now, kind=DispositionKind.QUARANTINED)


def assess_source(registry: KnowledgeRegistry, *, source_id: str, version: int,
                  purpose: KnowledgePurpose, expected_source_sha256: str,
                  now: datetime) -> KnowledgeAssessment:
    """Check pinned source research availability without retrieving its text."""
    if type(registry) is not KnowledgeRegistry:
        raise TypeError("Validated knowledge registry required")
    _identifier(source_id)
    _version(version)
    if type(purpose) is not KnowledgePurpose:
        raise TypeError("Explicit knowledge purpose required")
    _digest(expected_source_sha256)
    checked = utc_time(now)

    def result(state: KnowledgeState, reasons: tuple[KnowledgeReason, ...] = (),
               source_sha256: str | None = None) -> KnowledgeAssessment:
        ordered = tuple(reason for reason in KnowledgeReason if reason in reasons)
        return KnowledgeAssessment(state, ordered, source_id, version,
                                   source_sha256, registry.sha256, checked)

    if registry.last_changed_at is not None and checked < registry.last_changed_at:
        return result(KnowledgeState.ABSTAIN, (KnowledgeReason.STALE_CONTEXT,))
    entry = next((item for item in registry.entries
                  if (item.source.source_id, item.source.version) == (source_id, version)), None)
    if entry is None:
        return result(KnowledgeState.ABSTAIN, (KnowledgeReason.UNKNOWN_SOURCE,))
    source = entry.source
    pin = source.sha256
    if not hmac.compare_digest(pin, expected_source_sha256):
        return result(KnowledgeState.ABSTAIN, (KnowledgeReason.PIN_MISMATCH,), pin)

    reasons: set[KnowledgeReason] = set()
    if source.provenance.origin is not SourceOrigin.SYNTHETIC:
        reasons.add(KnowledgeReason.EXTERNAL_UNQUALIFIED)
    latest = registry.current(source_id)
    if latest is not None and source.version < latest.source.version:
        reasons.add(KnowledgeReason.SUPERSEDED)
    for record in registry.dispositions:
        if record.source_id == source_id and record.source_version <= version:
            if record.kind is DispositionKind.REVOKED:
                reasons.add(KnowledgeReason.SOURCE_REVOKED)
            elif record.kind is DispositionKind.QUARANTINED:
                reasons.add(KnowledgeReason.SOURCE_QUARANTINED)
    if purpose in _UNQUALIFIED_PURPOSES:
        reasons.add(KnowledgeReason.PURPOSE_UNQUALIFIED)
    if source.purpose is not purpose:
        reasons.add(KnowledgeReason.PURPOSE_MISMATCH)
    if source.credibility is CredibilityStatus.UNVERIFIED:
        reasons.add(KnowledgeReason.UNVERIFIED_CREDIBILITY)
    elif source.credibility is CredibilityStatus.LOW_CREDIBILITY:
        reasons.add(KnowledgeReason.LOW_CREDIBILITY)
    elif source.credibility is CredibilityStatus.DISPUTED:
        reasons.add(KnowledgeReason.DISPUTED_CREDIBILITY)
    if checked < source.provenance.observed_at:
        reasons.add(KnowledgeReason.NOT_YET_OBSERVED)
    if checked >= source.expires_at:
        reasons.add(KnowledgeReason.EXPIRED)
    if reasons:
        return result(KnowledgeState.QUARANTINED, tuple(reasons), pin)
    return result(KnowledgeState.RESEARCH_ELIGIBLE, (), pin)


# Explicit synonyms for callers that name each immutable record evidence.
KnowledgeEvidence = KnowledgeSource
EvidenceRegistry = KnowledgeRegistry
register_evidence = register_source
revise_evidence = revise_source
revoke_evidence = revoke_source
quarantine_evidence = quarantine_source
assess_evidence = assess_source

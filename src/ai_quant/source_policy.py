"""Version-one, offline market-data rights decisions.

This contract admits only explicitly scoped synthetic fixtures. Public
reachability, a caller's claim of verification, or a hash is not evidence
of external licensing. A future independently governed rights registry must
authenticate the current record and its evidence. This module grants no
account, venue trading, financial product, credential or order eligibility.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_JURISDICTION = re.compile(r"[A-Z]{2}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_FIXTURE_PREFIX = "fixture-"


class SourceOrigin(Enum):
    SYNTHETIC = "synthetic"
    EXTERNAL = "external"


class MarketProduct(Enum):
    SPOT = "spot"
    FUTURE = "future"
    PERPETUAL = "perpetual"
    OPTION = "option"


class DataPurpose(Enum):
    COLLECTION = "collection"
    RETENTION = "retention"
    INTERNAL_RESEARCH = "internal_research"
    TRAINING = "training"
    REDISTRIBUTION = "redistribution"


class VerificationStatus(Enum):
    VERIFIED = "verified"
    UNKNOWN = "unknown"
    REVOKED = "revoked"


class SourceReason(Enum):
    EXTERNAL_UNQUALIFIED = "external_unqualified"
    MISSING_RECORD = "missing_record"
    SCOPE_MISMATCH = "scope_mismatch"
    PURPOSE_MISMATCH = "purpose_mismatch"
    TERMS_MISMATCH = "terms_mismatch"
    EVIDENCE_MISMATCH = "evidence_mismatch"
    UNKNOWN_RIGHTS = "unknown_rights"
    REVOKED_RIGHTS = "revoked_rights"
    NOT_YET_VERIFIED = "not_yet_verified"
    EXPIRED = "expired"


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid source policy identifier")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("Evidence digest must be lowercase SHA-256 hexadecimal")


def _version(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported source policy schema version")


def _utc(value: datetime) -> datetime:
    return utc_time(value).replace(tzinfo=timezone.utc, fold=0)


@dataclass(frozen=True, slots=True)
class SourceScope:
    """Exact source, venue entity, jurisdiction, product and evidence origin.

    Jurisdiction is a two-letter uppercase identifier, not an assessment of
    legal residence or applicable law. Synthetic fixture scope is reserved
    by convention; namespace validation cannot establish actual data origin.
    """

    source_id: str
    venue_entity: str
    jurisdiction: str
    product: MarketProduct
    origin: SourceOrigin

    def __post_init__(self) -> None:
        _identifier(self.source_id)
        _identifier(self.venue_entity)
        if type(self.jurisdiction) is not str or _JURISDICTION.fullmatch(self.jurisdiction) is None:
            raise ValueError("An explicit two-letter jurisdiction is required")
        if type(self.product) is not MarketProduct or type(self.origin) is not SourceOrigin:
            raise TypeError("An explicit market product and data origin are required")
        if self.origin is SourceOrigin.SYNTHETIC and any(
                not identifier.startswith(_FIXTURE_PREFIX)
                or identifier == _FIXTURE_PREFIX
                for identifier in (self.source_id, self.venue_entity)):
            raise ValueError("Synthetic sources must use the reserved fixture namespace")

    def to_dict(self) -> dict[str, str]:
        return {"source_id": self.source_id, "venue_entity": self.venue_entity,
                "jurisdiction": self.jurisdiction, "product": self.product.value,
                "origin": self.origin.value}


def _validate_context(scope: SourceScope, purpose: DataPurpose, terms_revision: str,
                      evidence_id: str, evidence_sha256: str) -> None:
    if type(scope) is not SourceScope or type(purpose) is not DataPurpose:
        raise TypeError("An explicit source scope and single data purpose are required")
    _identifier(terms_revision)
    _identifier(evidence_id)
    _digest(evidence_sha256)


@dataclass(frozen=True, slots=True)
class RightsRecord:
    """One immutable purpose-specific assertion with a bounded evidence lifetime.

    verified_at timestamps the record assertion, including unknown or revoked
    assertions. Verified fixture assertions require a finite expiry. The
    status alone is not sufficient to make an allowance.
    """

    schema_version: int
    scope: SourceScope
    purpose: DataPurpose
    status: VerificationStatus
    terms_revision: str
    evidence_id: str
    evidence_sha256: str
    verified_at: datetime
    expires_at: datetime | None

    def __post_init__(self) -> None:
        _version(self.schema_version)
        _validate_context(self.scope, self.purpose, self.terms_revision,
                          self.evidence_id, self.evidence_sha256)
        if type(self.status) is not VerificationStatus:
            raise TypeError("An explicit source verification status is required")
        verified = _utc(self.verified_at)
        object.__setattr__(self, "verified_at", verified)
        if self.expires_at is not None:
            expiry = _utc(self.expires_at)
            if expiry <= verified:
                raise ValueError("Expiry must follow the record verification time")
            object.__setattr__(self, "expires_at", expiry)
        elif self.status is VerificationStatus.VERIFIED:
            raise ValueError("Verified records must expire")

    @property
    def sha256(self) -> str:
        """Canonical content identity, not a signature or authority."""
        return canonical_hash({
            "schema_version": self.schema_version,
            "scope": self.scope.to_dict(),
            "purpose": self.purpose.value,
            "status": self.status.value,
            "terms_revision": self.terms_revision,
            "evidence_id": self.evidence_id,
            "evidence_sha256": self.evidence_sha256,
            "verified_at": self.verified_at,
            "expires_at": self.expires_at,
        })


@dataclass(frozen=True, slots=True)
class RightsRequest:
    """The exact use and pinned rights context sought by a local consumer."""

    scope: SourceScope
    purpose: DataPurpose
    terms_revision: str
    evidence_id: str
    evidence_sha256: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        _version(self.schema_version)
        _validate_context(self.scope, self.purpose, self.terms_revision,
                          self.evidence_id, self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class SourceDecision:
    """Point-in-time synthetic data decision, never an account entitlement."""

    request: RightsRequest
    checked_at: datetime
    record_sha256: str | None
    reasons: tuple[SourceReason, ...]

    @property
    def allowed(self) -> bool:
        return not self.reasons and self.record_sha256 is not None


def evaluate_source_rights(request: RightsRequest, record: RightsRecord | None, *,
                           checked_at: datetime) -> SourceDecision:
    """Evaluate a caller-supplied current record against an exact pinned request.

    Scope, purpose, revision, evidence and time must all match. The caller
    must provide the independently controlled current record rather than
    selecting a historical approval after revocation. No record is looked up
    or modified, no data is collected and external origins always fail.
    An allowance concerns the specified purpose only, at checked_at.
    """
    if type(request) is not RightsRequest:
        raise TypeError("A validated source rights request is required")
    if record is not None and type(record) is not RightsRecord:
        raise TypeError("A validated current rights record or None is required")
    checked = _utc(checked_at)
    reasons: list[SourceReason] = []
    if (request.scope.origin is SourceOrigin.EXTERNAL
            or (record is not None and record.scope.origin is SourceOrigin.EXTERNAL)):
        reasons.append(SourceReason.EXTERNAL_UNQUALIFIED)
    if record is None:
        reasons.append(SourceReason.MISSING_RECORD)
        return SourceDecision(request, checked, None, tuple(reasons))
    if request.scope != record.scope:
        reasons.append(SourceReason.SCOPE_MISMATCH)
    if request.purpose is not record.purpose:
        reasons.append(SourceReason.PURPOSE_MISMATCH)
    if request.terms_revision != record.terms_revision:
        reasons.append(SourceReason.TERMS_MISMATCH)
    if (request.evidence_id != record.evidence_id
            or not hmac.compare_digest(request.evidence_sha256, record.evidence_sha256)):
        reasons.append(SourceReason.EVIDENCE_MISMATCH)
    if record.status is VerificationStatus.UNKNOWN:
        reasons.append(SourceReason.UNKNOWN_RIGHTS)
    elif record.status is VerificationStatus.REVOKED:
        reasons.append(SourceReason.REVOKED_RIGHTS)
    if checked < record.verified_at:
        reasons.append(SourceReason.NOT_YET_VERIFIED)
    if record.expires_at is not None and checked >= record.expires_at:
        reasons.append(SourceReason.EXPIRED)
    return SourceDecision(request, checked, record.sha256, tuple(reasons))

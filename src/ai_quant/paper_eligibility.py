"""Immutable, synthetic product/account eligibility evidence. No venue access."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, utc_time
from ai_quant.source_policy import MarketProduct, SourceOrigin, VerificationStatus

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_RECORDS = 10000


def _identifier(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded identifier required")


def _digest(value):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit canonical SHA-256 required")


def _version(value):
    if type(value) is not int or not 1 <= value <= _MAX_RECORDS:
        raise ValueError("Bounded positive eligibility revision required")


class AccountClass(Enum):
    RETAIL = "retail"
    WHOLESALE = "wholesale"


@dataclass(frozen=True, slots=True)
class EligibilityScope:
    jurisdiction: str
    entity: str
    account_id: str
    account_class: AccountClass
    product: MarketProduct
    environment: Environment
    origin: SourceOrigin

    def __post_init__(self):
        if type(self.jurisdiction) is not str or re.fullmatch(r"[A-Z]{2}", self.jurisdiction) is None:
            raise ValueError("Explicit jurisdiction required")
        for value in (self.entity,self.account_id):
            _identifier(value)
        if (type(self.account_class) is not AccountClass or type(self.product) is not MarketProduct
                or type(self.environment) is not Environment or type(self.origin) is not SourceOrigin):
            raise TypeError("Explicit eligibility classification required")
        if self.origin is SourceOrigin.SYNTHETIC and any(not v.startswith("fixture-") or v=="fixture-" for v in (self.entity,self.account_id)):
            raise ValueError("Synthetic scope must use reserved fixture names")

    def plain(self):
        return {"jurisdiction":self.jurisdiction,"entity":self.entity,"account_id":self.account_id,
                "account_class":self.account_class.value,"product":self.product.value,
                "environment":self.environment.value,"origin":self.origin.value}


@dataclass(frozen=True, slots=True)
class EligibilityRecord:
    scope: EligibilityScope
    version: int
    terms_revision: str
    status: VerificationStatus
    verified_at: datetime
    expires_at: datetime
    evidence_sha256: str
    allowed_account_classes: frozenset[AccountClass]

    def __post_init__(self):
        if type(self.scope) is not EligibilityScope or type(self.status) is not VerificationStatus:
            raise TypeError("Typed eligibility scope and status required")
        _version(self.version); _identifier(self.terms_revision); _digest(self.evidence_sha256)
        object.__setattr__(self,"verified_at",utc_time(self.verified_at))
        object.__setattr__(self,"expires_at",utc_time(self.expires_at))
        if not timedelta(0) < self.expires_at-self.verified_at <= timedelta(days=366):
            raise ValueError("Eligibility evidence must have a bounded finite lifetime")
        if type(self.allowed_account_classes) is not frozenset or any(type(c) is not AccountClass for c in self.allowed_account_classes):
            raise TypeError("Explicit immutable permitted account classes required")

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic_eligibility_record_v1", "scope":self.scope.plain(),
                               "version":self.version,"terms_revision":self.terms_revision,
                               "status":self.status.value,"verified_at":self.verified_at,
                               "expires_at":self.expires_at,"evidence_sha256":self.evidence_sha256,
                               "allowed_account_classes":sorted(c.value for c in self.allowed_account_classes)})


@dataclass(frozen=True, slots=True)
class EligibilityRegistry:
    records: tuple[EligibilityRecord, ...]

    def __post_init__(self):
        if type(self.records) is not tuple or len(self.records)>_MAX_RECORDS:
            raise ValueError("Bounded immutable registry required")
        latest={}
        for record in self.records:
            if type(record) is not EligibilityRecord:
                raise TypeError("Typed eligibility record required")
            prior=latest.get(record.scope)
            if prior is None:
                if record.version!=1:
                    raise ValueError("Registry scope must begin at revision 1")
            elif record.version!=prior.version+1 or record.verified_at<=prior.verified_at:
                raise ValueError("Conflicting, skipped or backdated eligibility revision")
            latest[record.scope]=record

    def current(self,scope):
        return next((record for record in reversed(self.records) if record.scope==scope),None)


class EligibilityReason(Enum):
    EXTERNAL_UNQUALIFIED = "external-unqualified"
    MISSING = "missing"
    PIN_MISMATCH = "pin-mismatch"
    UNKNOWN = "unknown"
    REVOKED = "revoked"
    FUTURE = "future"
    EXPIRED = "expired"
    ACCOUNT_CLASS = "account-class"
    FIXTURE_ONLY = "fixture-only"


@dataclass(frozen=True, slots=True)
class EligibilityDecision:
    reason: EligibilityReason
    record_digest: str | None = None

    @property
    def fixture_eligible(self):
        return self.reason is EligibilityReason.FIXTURE_ONLY

    @property
    def actionable(self):
        return False


def assess_eligibility(registry,scope, *, terms_revision,expected_version,expected_digest,now):
    """Check a caller-pinned latest synthetic record, not real legal entitlement."""
    if type(registry) is not EligibilityRegistry or type(scope) is not EligibilityScope:
        raise TypeError("Typed eligibility context required")
    _identifier(terms_revision);_version(expected_version);_digest(expected_digest)
    now=utc_time(now)
    if scope.origin is not SourceOrigin.SYNTHETIC or scope.environment not in (Environment.PAPER,Environment.HISTORICAL):
        return EligibilityDecision(EligibilityReason.EXTERNAL_UNQUALIFIED)
    record=registry.current(scope)
    if record is None:
        return EligibilityDecision(EligibilityReason.MISSING)
    pinned=record.sha256
    if record.version!=expected_version or record.terms_revision!=terms_revision or not hmac.compare_digest(pinned,expected_digest):
        return EligibilityDecision(EligibilityReason.PIN_MISMATCH,pinned)
    if record.status is VerificationStatus.REVOKED:
        return EligibilityDecision(EligibilityReason.REVOKED,pinned)
    if record.status is VerificationStatus.UNKNOWN:
        return EligibilityDecision(EligibilityReason.UNKNOWN,pinned)
    if now<record.verified_at:
        return EligibilityDecision(EligibilityReason.FUTURE,pinned)
    if now>=record.expires_at:
        return EligibilityDecision(EligibilityReason.EXPIRED,pinned)
    if scope.account_class not in record.allowed_account_classes:
        return EligibilityDecision(EligibilityReason.ACCOUNT_CLASS,pinned)
    return EligibilityDecision(EligibilityReason.FIXTURE_ONLY,pinned)

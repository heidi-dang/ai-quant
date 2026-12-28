"""Per-scope synthetic readiness and degradation, without executable actions."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, utc_time
from ai_quant.paper_eligibility import EligibilityRegistry, EligibilityScope, assess_eligibility
from ai_quant.source_policy import SourceOrigin


class CapabilityHealth(Enum):
    HEALTHY = "healthy"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class ProtectionStatus(Enum):
    QUALIFIED_REDUCTION = "qualified-reduction-fixture"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


class CapabilityReason(Enum):
    PIN_MISMATCH = "pin-mismatch"
    SCOPE_MISMATCH = "scope-mismatch"
    STALE_EVIDENCE = "stale-evidence"
    EXTERNAL_UNQUALIFIED = "external-unqualified"
    ELIGIBILITY_UNQUALIFIED = "eligibility-unqualified"
    DOT_UNAVAILABLE = "dot-unavailable"
    MARKET_UNAVAILABLE = "market-unavailable"
    RISK_UNAVAILABLE = "risk-unavailable"
    RIGHTS_UNAVAILABLE = "rights-unavailable"
    LEDGER_UNAVAILABLE = "ledger-unavailable"
    VENUE_UNAVAILABLE = "venue-unavailable"
    PROTECTION_UNKNOWN = "protection-unknown"
    POSITION_UNKNOWN = "position-unknown"


_HEALTH_FIELDS = (("dot",CapabilityReason.DOT_UNAVAILABLE),("market",CapabilityReason.MARKET_UNAVAILABLE),
                  ("risk",CapabilityReason.RISK_UNAVAILABLE),("rights",CapabilityReason.RIGHTS_UNAVAILABLE),
                  ("ledger",CapabilityReason.LEDGER_UNAVAILABLE),("venue",CapabilityReason.VENUE_UNAVAILABLE))


def _digest(value):
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Canonical SHA-256 evidence required")


@dataclass(frozen=True, slots=True)
class HealthEvidence:
    scope: EligibilityScope
    observed_at: datetime
    expires_at: datetime
    eligibility_digest: str
    dot: CapabilityHealth
    market: CapabilityHealth
    risk: CapabilityHealth
    rights: CapabilityHealth
    ledger: CapabilityHealth
    venue: CapabilityHealth
    known_position: bool
    protection: ProtectionStatus
    evidence_sha256: str

    def __post_init__(self):
        if type(self.scope) is not EligibilityScope or type(self.protection) is not ProtectionStatus or type(self.known_position) is not bool:
            raise TypeError("Explicit scope, position and protection evidence required")
        if any(type(getattr(self,name)) is not CapabilityHealth for name,_ in _HEALTH_FIELDS):
            raise TypeError("Typed capability health required")
        _digest(self.eligibility_digest);_digest(self.evidence_sha256)
        object.__setattr__(self,"observed_at", utc_time(self.observed_at))
        object.__setattr__(self,"expires_at", utc_time(self.expires_at))
        if not timedelta(0)<self.expires_at-self.observed_at<=timedelta(seconds=60):
            raise ValueError("Bounded health attestation lifetime required")

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic_capability_health_v1", "scope":self.scope.plain(),
                               "observed_at":self.observed_at,"expires_at":self.expires_at,
                               "eligibility_digest":self.eligibility_digest,
                               "health":{name:getattr(self,name).value for name,_ in _HEALTH_FIELDS},
                               "known_position":self.known_position,"protection":self.protection.value,
                               "evidence_sha256":self.evidence_sha256})


@dataclass(frozen=True, slots=True)
class CapabilityDecision:
    local_monitoring: bool
    research_ready: bool
    entry_review_ready: bool
    reduction_review_ready: bool
    reasons: tuple[CapabilityReason,...]
    health_digest: str

    @property
    def actionable(self):
        return False

    @property
    def cancel_protection(self):
        # An unknown or stale protective state is not a cancellation instruction.
        return False


def assess_capabilities(evidence, registry, *, requested_scope, expected_evidence_digest,
                        terms_revision, expected_eligibility_version, expected_eligibility_digest, now):
    """Evaluate independent synthetic capabilities from pinned, expiring evidence.

    Local monitoring means the fixture may report degraded status. This is not
    evidence of an operating service or a 24-hour outage test. Reduction means
    only that independent local balance/protection evidence is available for
    review, never a route to sell, close, cancel or bypass actual eligibility.
    """
    if type(evidence) is not HealthEvidence or type(registry) is not EligibilityRegistry or type(requested_scope) is not EligibilityScope:
        raise TypeError("Typed capability context required")
    _digest(expected_evidence_digest);_digest(expected_eligibility_digest)
    now=utc_time(now); pin=evidence.sha256
    def denied(reason):
        return CapabilityDecision(False,False,False,False,(reason,),pin)
    if evidence.scope!=requested_scope:
        return denied(CapabilityReason.SCOPE_MISMATCH)
    if requested_scope.origin is not SourceOrigin.SYNTHETIC or requested_scope.environment not in (Environment.PAPER,Environment.HISTORICAL):
        return denied(CapabilityReason.EXTERNAL_UNQUALIFIED)
    if not hmac.compare_digest(pin,expected_evidence_digest) or not hmac.compare_digest(evidence.eligibility_digest,expected_eligibility_digest):
        return denied(CapabilityReason.PIN_MISMATCH)
    if not evidence.observed_at<=now<evidence.expires_at:
        return denied(CapabilityReason.STALE_EVIDENCE)
    eligibility=assess_eligibility(registry,requested_scope,terms_revision=terms_revision,
                                   expected_version=expected_eligibility_version,expected_digest=expected_eligibility_digest,now=now)
    reasons={reason for name,reason in _HEALTH_FIELDS if getattr(evidence,name) is not CapabilityHealth.HEALTHY}
    if not eligibility.fixture_eligible:
        reasons.add(CapabilityReason.ELIGIBILITY_UNQUALIFIED)
    if evidence.protection is not ProtectionStatus.QUALIFIED_REDUCTION:
        reasons.add(CapabilityReason.PROTECTION_UNKNOWN)
    if not evidence.known_position:
        reasons.add(CapabilityReason.POSITION_UNKNOWN)
    research=(evidence.market is CapabilityHealth.HEALTHY and evidence.rights is CapabilityHealth.HEALTHY)
    paper=requested_scope.environment is Environment.PAPER
    entry=paper and not reasons
    reduction=(paper and evidence.known_position and evidence.ledger is CapabilityHealth.HEALTHY
               and evidence.venue is CapabilityHealth.HEALTHY and evidence.protection is ProtectionStatus.QUALIFIED_REDUCTION)
    return CapabilityDecision(True,research,entry,reduction,tuple(reason for reason in CapabilityReason if reason in reasons),pin)

"""Bounded read-only PAPER administration projection (WP56).

This module presents typed local fixture evidence. It does not authenticate a
person, change mandate/review state, grant authority, run commands, or route
orders. Digests bind content, not identity or authorization.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hmac
import re
from types import MappingProxyType
from typing import Mapping

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, utc_time
from ai_quant.paper_degradation import (
    CapabilityDecision, CapabilityReason, HealthEvidence, assess_capabilities,
)
from ai_quant.paper_eligibility import (
    EligibilityReason, EligibilityRegistry, EligibilityScope, assess_eligibility,
)
from ai_quant.paper_mandate import ApprovalState, MandateStatus
from ai_quant.paper_opportunity_report import OpportunityReport
from ai_quant.paper_review_record import ReviewState, ReviewStatus


_MAX_AGE = timedelta(seconds=60)
_MAX_REPORTS = 32
_MAX_REVIEWS = 128
_SHA256 = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class AdminViewError(ValueError):
    """The supplied evidence cannot support this bounded PAPER projection."""


@dataclass(frozen=True, slots=True)
class AdminReviewEvidence:
    review_id: str
    version: int
    status: str
    digest: str
    evidence_digest: str
    recorded_at: datetime
    expires_at: datetime
    stale: bool
    consumed: bool

    def __post_init__(self) -> None:
        if (type(self.review_id) is not str or _IDENTIFIER.fullmatch(self.review_id) is None
                or type(self.version) is not int or not 1 <= self.version <= 2**63 - 1
                or type(self.status) is not str
                or self.status not in {status.value for status in ReviewStatus}
                or type(self.digest) is not str or _SHA256.fullmatch(self.digest) is None
                or type(self.evidence_digest) is not str
                or _SHA256.fullmatch(self.evidence_digest) is None
                or type(self.stale) is not bool or type(self.consumed) is not bool
                or self.consumed and self.status != ReviewStatus.APPROVED.value):
            raise AdminViewError("Malformed bounded review summary")
        object.__setattr__(self, "recorded_at", utc_time(self.recorded_at))
        object.__setattr__(self, "expires_at", utc_time(self.expires_at))
        if self.expires_at <= self.recorded_at:
            raise AdminViewError("Review summary expiry must follow its record time")


@dataclass(frozen=True, slots=True)
class AdminReportEvidence:
    report_id: str
    version: int
    digest: str
    as_of: datetime
    stale: bool
    actionable: bool = False

    def __post_init__(self) -> None:
        if (type(self.report_id) is not str or _IDENTIFIER.fullmatch(self.report_id) is None
                or type(self.version) is not int or not 1 <= self.version <= 2**63 - 1
                or type(self.digest) is not str or _SHA256.fullmatch(self.digest) is None
                or type(self.stale) is not bool or self.actionable is not False):
            raise AdminViewError("Malformed non-actionable report summary")
        object.__setattr__(self, "as_of", utc_time(self.as_of))


@dataclass(frozen=True, slots=True)
class AdminCapabilities:
    local_monitoring: bool
    research_ready: bool
    entry_review_ready: bool
    reduction_review_ready: bool
    reasons: tuple[str, ...]
    evidence_digest: str
    actionable: bool = False
    cancel_protection: bool = False

    def __post_init__(self) -> None:
        flags = (self.local_monitoring, self.research_ready, self.entry_review_ready,
                 self.reduction_review_ready, self.actionable, self.cancel_protection)
        if (any(type(flag) is not bool for flag in flags)
                or self.actionable is not False or self.cancel_protection is not False
                or type(self.reasons) is not tuple
                or any(type(reason) is not str for reason in self.reasons)
                or type(self.evidence_digest) is not str
                or _SHA256.fullmatch(self.evidence_digest) is None):
            raise AdminViewError("Malformed read-only capability summary")


@dataclass(frozen=True, slots=True)
class PaperAdminProjection:
    schema_version: int
    scope: Scope
    mandate_id: str
    mandate_version: int
    mandate_epoch: int
    mandate_digest: str
    min_win_probability: Decimal
    capital_aud: Decimal
    max_notional_pct: Decimal
    max_loss_pct: Decimal
    status: str
    activated_at: datetime
    expires_at: datetime
    checked_at: datetime
    review_state_digest: str
    reviews: tuple[AdminReviewEvidence, ...]
    capabilities: AdminCapabilities
    reports: tuple[AdminReportEvidence, ...]
    projection_digest: str

    @property
    def environment(self) -> Environment:
        return self.scope.environment

    @property
    def mandate_values(self) -> Mapping[str, Decimal]:
        # Return a fresh immutable mapping; the four values are the only
        # projected mandate settings.
        return MappingProxyType({
            "min_win_probability": self.min_win_probability,
            "capital_aud": self.capital_aud,
            "max_notional_pct": self.max_notional_pct,
            "max_loss_pct": self.max_loss_pct,
        })

    @property
    def actionable(self) -> bool:
        return False

    @property
    def authorization_granted(self) -> bool:
        return False

    @property
    def commands(self) -> tuple[object, ...]:
        return ()

    def recompute_digest(self) -> str:
        return canonical_hash(_preimage(self))

    def verify_digest(self) -> bool:
        return hmac.compare_digest(self.recompute_digest(), self.projection_digest)

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise AdminViewError("Unsupported administration projection version")
        if type(self.scope) is not Scope or self.scope.environment is not Environment.PAPER:
            raise AdminViewError("PAPER scope is required")
        if (type(self.reviews) is not tuple or type(self.reports) is not tuple
                or type(self.capabilities) is not AdminCapabilities):
            raise TypeError("Immutable typed administration evidence required")
        if (len(self.reviews) > _MAX_REVIEWS or len(self.reports) > _MAX_REPORTS
                or any(type(row) is not AdminReviewEvidence for row in self.reviews)
                or any(type(row) is not AdminReportEvidence for row in self.reports)):
            raise AdminViewError("Administration evidence exceeds its bound or type")
        if (type(self.mandate_id) is not str or _IDENTIFIER.fullmatch(self.mandate_id) is None
                or any(type(value) is not int or not 1 <= value <= 2**63 - 1
                       for value in (self.mandate_version, self.mandate_epoch))
                or type(self.mandate_digest) is not str
                or _SHA256.fullmatch(self.mandate_digest) is None
                or type(self.review_state_digest) is not str
                or _SHA256.fullmatch(self.review_state_digest) is None):
            raise AdminViewError("Malformed mandate identity or digest")
        # Reuse the authoritative bounded four-value contract rather than
        # introducing a second interpretation of its numeric limits.
        Mandate(
            self.min_win_probability, self.capital_aud,
            self.max_notional_pct, self.max_loss_pct,
        )
        checked = utc_time(self.checked_at)
        if self.checked_at.tzinfo is not timezone.utc or self.checked_at.fold != 0:
            raise AdminViewError("Canonical UTC projection time required")
        activated = utc_time(self.activated_at)
        expires = utc_time(self.expires_at)
        if not activated <= checked or expires <= activated:
            raise AdminViewError("Invalid mandate projection time range")
        if type(self.status) is not str or self.status not in {
            "active", "paused", "revoked", "expired",
        }:
            raise AdminViewError("Invalid read-only mandate status")
        if (self.status == "expired") != (checked >= expires):
            raise AdminViewError("Mandate status disagrees with its expiry")
        if self.status != "active" and self.capabilities.entry_review_ready:
            raise AdminViewError("Inactive mandate cannot report entry review readiness")
        review_ids = tuple(row.review_id for row in self.reviews)
        report_ids = tuple((row.report_id, row.version) for row in self.reports)
        if (review_ids != tuple(sorted(set(review_ids)))
                or len(set(report_ids)) != len(report_ids)
                or any(row.recorded_at > checked for row in self.reviews)
                or any(row.as_of > checked for row in self.reports)):
            raise AdminViewError("Unordered, duplicate or future administration evidence")
        if any(row.stale != (
                checked >= row.expires_at or row.status == ReviewStatus.EXPIRED.value)
               for row in self.reviews):
            raise AdminViewError("Review freshness flag does not match its expiry")
        expected_report_stale = tuple(
            checked - row.as_of > _MAX_AGE for row in self.reports
        )
        if any(row.stale != stale for row, stale in zip(self.reports, expected_report_stale)):
            raise AdminViewError("Report freshness flag does not match its as-of time")
        if not hmac.compare_digest(self.recompute_digest(), self.projection_digest):
            raise AdminViewError("Administration projection digest mismatch")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _preimage(view: PaperAdminProjection) -> dict[str, object]:
    return {
        "schema_version": 1,
        "kind": "read_only_paper_admin_projection",
        "scope": _scope_wire(view.scope),
        "mandate": {
            "id": view.mandate_id,
            "version": view.mandate_version,
            "epoch": view.mandate_epoch,
            "digest": view.mandate_digest,
            "values": {
                "min_win_probability": view.min_win_probability,
                "capital_aud": view.capital_aud,
                "max_notional_pct": view.max_notional_pct,
                "max_loss_pct": view.max_loss_pct,
            },
            "status": view.status,
            "activated_at": view.activated_at,
            "expires_at": view.expires_at,
        },
        "checked_at": view.checked_at,
        "review_state_digest": view.review_state_digest,
        "reviews": [{
            "review_id": row.review_id,
            "version": row.version,
            "status": row.status,
            "digest": row.digest,
            "evidence_digest": row.evidence_digest,
            "recorded_at": row.recorded_at,
            "expires_at": row.expires_at,
            "stale": row.stale,
            "consumed": row.consumed,
        } for row in view.reviews],
        "capabilities": {
            "local_monitoring": view.capabilities.local_monitoring,
            "research_ready": view.capabilities.research_ready,
            "entry_review_ready": view.capabilities.entry_review_ready,
            "reduction_review_ready": view.capabilities.reduction_review_ready,
            "reasons": list(view.capabilities.reasons),
            "evidence_digest": view.capabilities.evidence_digest,
            "actionable": False,
            "cancel_protection": False,
        },
        "reports": [{
            "report_id": row.report_id,
            "version": row.version,
            "digest": row.digest,
            "as_of": row.as_of,
            "stale": row.stale,
            "actionable": False,
        } for row in view.reports],
        "actionable": False,
        "authorization_granted": False,
        "commands": [],
    }


def _fresh_context(stamp: datetime, now: datetime, label: str) -> None:
    if not timedelta(0) <= now - stamp <= _MAX_AGE:
        raise AdminViewError(f"{label} is future-dated or stale")


def _mandate_status(state: ApprovalState, now: datetime) -> str:
    mandate = state.mandate
    if now < mandate.activated_at:
        raise AdminViewError("Mandate is not yet active")
    if now >= mandate.expires_at:
        return "expired"
    return {
        MandateStatus.ACTIVE: "active",
        MandateStatus.PAUSED: "paused",
        MandateStatus.REVOKED: "revoked",
    }[mandate.status]


def review_state_digest(state: ReviewState) -> str:
    """Pin the complete immutable review history and one-use receipts."""
    if type(state) is not ReviewState:
        raise TypeError("Typed review state required")
    return canonical_hash({
        "kind": "synthetic-paper-admin-review-state-v1",
        "records": [record.sha256 for record in state.registry.records],
        "receipts": [[receipt.record.sha256, receipt.consumed_at] for receipt in state.receipts],
        "last_checked_at": state.last_checked_at,
        "clock_compromised": state.clock_compromised,
    })


def _reviews(state: ReviewState, scope: Scope, now: datetime) -> tuple[AdminReviewEvidence, ...]:
    latest = {}
    for record in state.registry.records:
        if record.scope == scope:
            latest[record.review_id] = record
    ordered = tuple(sorted(latest.values(), key=lambda row: row.review_id))
    if len(ordered) > _MAX_REVIEWS:
        raise AdminViewError("Review evidence exceeds the projection bound")
    if any(record.recorded_at > state.last_checked_at for record in ordered):
        raise AdminViewError("Future review evidence is not projectable")
    consumed = {receipt.record.sha256 for receipt in state.receipts}
    rows = []
    for record in ordered:
        status = record.status.value
        stale = now >= record.expires_at or record.status is ReviewStatus.EXPIRED
        rows.append(AdminReviewEvidence(
            record.review_id, record.version, status, record.sha256,
            record.evidence_digest, record.recorded_at, record.expires_at, stale,
            record.sha256 in consumed,
        ))
    return tuple(rows)


def _reports(reports: tuple[OpportunityReport, ...],
             expected_digests: tuple[str, ...], scope: Scope,
             now: datetime) -> tuple[AdminReportEvidence, ...]:
    if (type(reports) is not tuple or type(expected_digests) is not tuple
            or len(reports) > _MAX_REPORTS or len(reports) != len(expected_digests)):
        raise AdminViewError("Reports and independent pins must be bounded immutable tuples")
    if any(type(report) is not OpportunityReport for report in reports):
        raise TypeError("Typed opportunity report evidence required")
    identities = set()
    result = []
    for report, expected_digest in zip(reports, expected_digests):
        if type(expected_digest) is not str or _SHA256.fullmatch(expected_digest) is None:
            raise AdminViewError("An exact report digest pin is required")
        if report.scope != scope:
            raise AdminViewError("Report scope differs from the PAPER mandate")
        identity = (report.report_id, report.report_version)
        if identity in identities:
            raise AdminViewError("Duplicate report evidence")
        identities.add(identity)
        if report.cutoff > now:
            raise AdminViewError("Future report evidence is not projectable")
        digest = report.sha256
        # OpportunityReport.sha256 is recomputed from its complete typed
        # preimage, including its exact source pins and non-actionable result.
        if not hmac.compare_digest(digest, expected_digest):
            raise AdminViewError("Report content differs from its independent digest pin")
        result.append(AdminReportEvidence(
            report.report_id, report.report_version, digest, report.cutoff,
            now - report.cutoff > _MAX_AGE, False,
        ))
    return tuple(result)


def project_paper_admin(
    *,
    approval_state: ApprovalState,
    review_state: ReviewState,
    expected_scope: Scope,
    expected_mandate_digest: str,
    expected_review_state_digest: str,
    eligibility_registry: EligibilityRegistry,
    health_evidence: HealthEvidence,
    expected_health_scope: EligibilityScope,
    expected_health_digest: str,
    terms_revision: str,
    expected_eligibility_version: int,
    expected_eligibility_digest: str,
    reports: tuple[OpportunityReport, ...],
    expected_report_digests: tuple[str, ...],
    now: datetime,
) -> PaperAdminProjection:
    """Project current typed PAPER evidence without transitioning any state."""
    if type(approval_state) is not ApprovalState or type(review_state) is not ReviewState:
        raise TypeError("Validated immutable mandate and review state required")
    if type(expected_scope) is not Scope or expected_scope.environment is not Environment.PAPER:
        raise AdminViewError("An explicit PAPER scope is required")
    if type(eligibility_registry) is not EligibilityRegistry:
        raise TypeError("Typed eligibility registry required")
    if type(health_evidence) is not HealthEvidence:
        raise TypeError("Typed capability health evidence required")
    if type(expected_health_scope) is not EligibilityScope:
        raise TypeError("Explicit expected capability scope required")
    checked = utc_time(now)
    mandate_state = approval_state
    mandate = mandate_state.mandate
    if mandate.scope != expected_scope:
        raise AdminViewError("Mandate scope differs from requested PAPER scope")
    if (type(expected_mandate_digest) is not str
            or _SHA256.fullmatch(expected_mandate_digest) is None
            or not hmac.compare_digest(mandate.sha256, expected_mandate_digest)):
        raise AdminViewError("Mandate content differs from its independent digest pin")
    if mandate_state.clock_compromised:
        raise AdminViewError("Mandate clock state is compromised")
    _fresh_context(mandate_state.last_checked_at, checked, "Mandate state")
    review_digest = review_state_digest(review_state)
    if (type(expected_review_state_digest) is not str
            or _SHA256.fullmatch(expected_review_state_digest) is None
            or not hmac.compare_digest(review_digest, expected_review_state_digest)):
        raise AdminViewError("Review state differs from its independent digest pin")
    if review_state.clock_compromised:
        raise AdminViewError("Review clock state is compromised")
    _fresh_context(review_state.last_checked_at, checked, "Review state")
    if (health_evidence.scope != expected_health_scope
            or expected_health_scope.environment is not Environment.PAPER):
        raise AdminViewError("Capability evidence differs from expected PAPER scope")
    eligibility = assess_eligibility(
        eligibility_registry, expected_health_scope,
        terms_revision=terms_revision,
        expected_version=expected_eligibility_version,
        expected_digest=expected_eligibility_digest,
        now=checked,
    )
    if eligibility.reason in {
        EligibilityReason.PIN_MISMATCH, EligibilityReason.FUTURE,
        EligibilityReason.EXPIRED, EligibilityReason.EXTERNAL_UNQUALIFIED,
    }:
        raise AdminViewError("Eligibility evidence is mismatched, stale or unqualified")
    decision: CapabilityDecision = assess_capabilities(
        health_evidence, eligibility_registry,
        requested_scope=expected_health_scope,
        expected_evidence_digest=expected_health_digest,
        terms_revision=terms_revision,
        expected_eligibility_version=expected_eligibility_version,
        expected_eligibility_digest=expected_eligibility_digest,
        now=checked,
    )
    fatal = {
        CapabilityReason.SCOPE_MISMATCH,
        CapabilityReason.PIN_MISMATCH,
        CapabilityReason.STALE_EVIDENCE,
        CapabilityReason.EXTERNAL_UNQUALIFIED,
    }
    if any(reason in fatal for reason in decision.reasons):
        raise AdminViewError("Capability evidence is mismatched, stale or unqualified")
    status = _mandate_status(mandate_state, checked)
    reasons = tuple(reason.value for reason in decision.reasons)
    if status != "active":
        reasons += ("mandate-not-active",)
    capabilities = AdminCapabilities(
        decision.local_monitoring, decision.research_ready,
        status == "active" and decision.entry_review_ready, decision.reduction_review_ready,
        reasons, decision.health_digest,
    )
    reviews = _reviews(review_state, expected_scope, checked)
    report_rows = _reports(reports, expected_report_digests, expected_scope, checked)
    settings = mandate.settings
    draft = PaperAdminProjection.__new__(PaperAdminProjection)
    # Build the canonical body without exposing or storing any caller identity.
    values = {
        "schema_version": 1, "scope": expected_scope,
        "mandate_id": mandate.mandate_id, "mandate_version": mandate.version,
        "mandate_epoch": mandate.epoch, "mandate_digest": mandate.sha256,
        "min_win_probability": settings.min_win_probability,
        "capital_aud": settings.capital_aud,
        "max_notional_pct": settings.max_notional_pct,
        "max_loss_pct": settings.max_loss_pct, "status": status,
        "activated_at": mandate.activated_at, "expires_at": mandate.expires_at,
        "checked_at": checked, "review_state_digest": review_digest, "reviews": reviews,
        "capabilities": capabilities, "reports": report_rows,
        "projection_digest": "",
    }
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    digest = canonical_hash(_preimage(draft))
    values["projection_digest"] = digest
    return PaperAdminProjection(**values)

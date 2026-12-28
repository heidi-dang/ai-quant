"""Immutable synthetic human review records for the approval centre (WP53/G14).

This module is a pure offline reference contract. It represents a local human
review decision bound to one exact scope, subject, evidence digest and version,
but it neither authenticates a reviewer nor grants, mutates or routes any
financial authorization. A receipt proves only that this fixture transition
observed an approved record once; callers still need independent owner
authentication, current authorization authority and execution controls.

Approved records are consumable once for their exact current pin. An identical
replay is idempotent and never consumes twice. Missing, stale, expired,
declined, revoked, tampered, scope-mismatched or clock-regressed attempts fail
closed. Revocation and expiry are terminal revisions of a review identity.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_COUNTER = 2**63 - 1
_MAX_RECORDS = 10000
_MAX_REVIEW_LIFETIME = timedelta(hours=24)
_ALLOWED_ENVIRONMENTS = frozenset((Environment.PAPER, Environment.HISTORICAL))


class ReviewStatus(Enum):
    APPROVED = "approved"
    DECLINED = "declined"
    REVOKED = "revoked"
    EXPIRED = "expired"


class ReviewReason(Enum):
    MISSING = "missing"
    SCOPE_MISMATCH = "scope-mismatch"
    ENVIRONMENT_UNQUALIFIED = "environment-unqualified"
    PIN_MISMATCH = "pin-mismatch"
    VERSION_MISMATCH = "version-mismatch"
    STALE_VERSION = "stale-version"
    EVIDENCE_MISMATCH = "evidence-mismatch"
    SUBJECT_MISMATCH = "subject-mismatch"
    STALE = "stale"
    EXPIRED = "expired"
    NOT_YET_VALID = "not-yet-valid"
    REVOKED = "revoked"
    DECLINED = "declined"
    CLOCK_REGRESSION = "clock-regression"
    ALREADY_CONSUMED = "already-consumed"


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Explicit bounded review identifier required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 digest required")


def _counter(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_COUNTER:
        raise ValueError("Review version must be a positive bounded integer")


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported review record schema version")


def _review_scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("An explicit review scope is required")
    if scope.environment not in _ALLOWED_ENVIRONMENTS:
        raise ValueError("Only synthetic paper or historical review scope is supported")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _reasons(values: list[ReviewReason]) -> tuple[ReviewReason, ...]:
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True, slots=True)
class HumanReviewRecord:
    """One immutable synthetic review assertion, not authenticated evidence."""

    schema_version: int
    review_id: str
    scope: Scope
    reviewer_ref: str
    subject_digest: str
    evidence_digest: str
    version: int
    status: ReviewStatus
    recorded_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identifier(self.review_id)
        _review_scope(self.scope)
        _identifier(self.reviewer_ref)
        _digest(self.subject_digest)
        _digest(self.evidence_digest)
        _counter(self.version)
        if type(self.status) is not ReviewStatus:
            raise TypeError("An explicit review status is required")
        recorded = utc_time(self.recorded_at)
        expiry = utc_time(self.expires_at)
        if not timedelta(0) < expiry - recorded <= _MAX_REVIEW_LIFETIME:
            raise ValueError("Review record must have a bounded finite lifetime")
        object.__setattr__(self, "recorded_at", recorded)
        object.__setattr__(self, "expires_at", expiry)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-human-review-record-v1",
            "schema_version": self.schema_version,
            "review_id": self.review_id,
            "scope": _scope_wire(self.scope),
            "reviewer_ref": self.reviewer_ref,
            "subject_digest": self.subject_digest,
            "evidence_digest": self.evidence_digest,
            "version": self.version,
            "status": self.status.value,
            "recorded_at": self.recorded_at,
            "expires_at": self.expires_at,
        })


@dataclass(frozen=True, slots=True)
class ReviewRegistry:
    """Append-only immutable record history keyed by scope and review identity."""

    records: tuple[HumanReviewRecord, ...]

    def __post_init__(self) -> None:
        if type(self.records) is not tuple:
            raise TypeError("Review registry requires an immutable record tuple")
        if len(self.records) > _MAX_RECORDS:
            raise ValueError("Review registry exceeds its bounded record count")
        latest: dict[tuple[Scope, str], HumanReviewRecord] = {}
        for record in self.records:
            if type(record) is not HumanReviewRecord:
                raise TypeError("Typed human review records required")
            key = (record.scope, record.review_id)
            prior = latest.get(key)
            if prior is None:
                if record.version != 1:
                    raise ValueError("Review history must begin at version one")
            else:
                if prior.status in (ReviewStatus.REVOKED, ReviewStatus.EXPIRED):
                    raise ValueError("Revoked or expired review identity is terminal")
                if record.version != prior.version + 1:
                    raise ValueError("Review revisions must advance consecutively")
                if record.recorded_at <= prior.recorded_at:
                    raise ValueError("Review revisions must be strictly chronological")
            latest[key] = record

    def current(self, scope: Scope, review_id: str) -> HumanReviewRecord | None:
        if type(scope) is not Scope:
            raise TypeError("An explicit review scope is required")
        _identifier(review_id)
        for record in reversed(self.records):
            if record.scope == scope and record.review_id == review_id:
                return record
        return None

    def _has_identity(self, review_id: str) -> bool:
        return any(record.review_id == review_id for record in self.records)


@dataclass(frozen=True, slots=True)
class ReviewReceipt:
    """Historical evidence of one valid synthetic review consumption."""

    record: HumanReviewRecord
    consumed_at: datetime

    def __post_init__(self) -> None:
        if type(self.record) is not HumanReviewRecord:
            raise TypeError("Validated human review record required")
        if self.record.status is not ReviewStatus.APPROVED:
            raise ValueError("Only an approved review record can be consumed")
        consumed = utc_time(self.consumed_at)
        if not self.record.recorded_at <= consumed < self.record.expires_at:
            raise ValueError("Review consumption outside record validity")
        object.__setattr__(self, "consumed_at", consumed)


@dataclass(frozen=True, slots=True)
class ReviewResult:
    """Point-in-time reference outcome; never financial authorization."""

    reasons: tuple[ReviewReason, ...] = ()
    receipt: ReviewReceipt | None = None
    newly_consumed: bool = False
    idempotent_replay: bool = False

    def __post_init__(self) -> None:
        if (type(self.reasons) is not tuple
                or any(type(reason) is not ReviewReason for reason in self.reasons)
                or len(set(self.reasons)) != len(self.reasons)):
            raise TypeError("Unique typed review reasons required")
        if self.receipt is not None and type(self.receipt) is not ReviewReceipt:
            raise TypeError("Validated review receipt required")
        if type(self.newly_consumed) is not bool or type(self.idempotent_replay) is not bool:
            raise TypeError("Explicit review transition flags required")
        if self.newly_consumed and self.idempotent_replay:
            raise ValueError("A review result cannot be new and a replay")
        if self.newly_consumed and (self.reasons or self.receipt is None):
            raise ValueError("New consumption requires a receipt without denial reasons")
        if self.idempotent_replay and (
                self.reasons != (ReviewReason.ALREADY_CONSUMED,) or self.receipt is None):
            raise ValueError("Idempotent replay requires the historical receipt only")
        if self.receipt is not None and not (
                self.newly_consumed or self.idempotent_replay):
            raise ValueError("A receipt is returned only for a completed transition")

    @property
    def matched(self) -> bool:
        return not self.reasons

    @property
    def actionable(self) -> bool:
        # This fixture never authenticates a reviewer or authorizes an action.
        return False


@dataclass(frozen=True, slots=True)
class ReviewState:
    """Immutable review history, clock latch and one-use receipt ledger."""

    registry: ReviewRegistry
    last_checked_at: datetime
    receipts: tuple[ReviewReceipt, ...] = ()
    clock_compromised: bool = False

    def __post_init__(self) -> None:
        if type(self.registry) is not ReviewRegistry:
            raise TypeError("Validated review registry required")
        checked = utc_time(self.last_checked_at)
        object.__setattr__(self, "last_checked_at", checked)
        if type(self.receipts) is not tuple:
            raise TypeError("Review receipts must be an immutable tuple")
        if type(self.clock_compromised) is not bool:
            raise TypeError("Explicit review clock state required")
        records = {record.sha256: record for record in self.registry.records}
        seen: set[str] = set()
        previous = None
        for receipt in self.receipts:
            if type(receipt) is not ReviewReceipt:
                raise TypeError("Validated review receipts required")
            digest = receipt.record.sha256
            if records.get(digest) != receipt.record:
                raise ValueError("Review receipt is not in immutable registry history")
            if digest in seen:
                raise ValueError("Review record has already been consumed")
            if receipt.consumed_at > checked:
                raise ValueError("Review receipt cannot follow last checked time")
            if previous is not None and receipt.consumed_at < previous:
                raise ValueError("Review receipts must be chronological")
            seen.add(digest)
            previous = receipt.consumed_at


def initial_state(registry: ReviewRegistry, *, now: datetime) -> ReviewState:
    """Create an empty local fixture ledger; never resume persistent authority."""
    return ReviewState(registry, utc_time(now))


def advance_review_state(state: ReviewState, registry: ReviewRegistry, *,
                         now: datetime) -> ReviewState:
    """Attach an append-only immutable revision history, e.g. a revocation."""
    if type(state) is not ReviewState or type(registry) is not ReviewRegistry:
        raise TypeError("Validated review state and registry required")
    checked = utc_time(now)
    if state.clock_compromised:
        raise ValueError("Clock-compromised review state cannot advance")
    if checked < state.last_checked_at:
        raise ValueError("Review clock cannot move backwards")
    previous = state.registry.records
    if (len(registry.records) < len(previous)
            or registry.records[:len(previous)] != previous):
        raise ValueError("Review registry history must be append-only")
    return replace(state, registry=registry, last_checked_at=checked)


def _context(review_id: str, expected_scope: Scope, expected_version: int,
             expected_digest: str, expected_evidence_digest: str,
             expected_subject_digest: str, now: datetime) -> datetime:
    _identifier(review_id)
    if type(expected_scope) is not Scope:
        raise TypeError("An explicit expected review scope is required")
    _counter(expected_version)
    for digest in (expected_digest, expected_evidence_digest, expected_subject_digest):
        _digest(digest)
    return utc_time(now)


def _evaluate_current(state: ReviewState, review_id: str, expected_scope: Scope,
                      expected_version: int, expected_digest: str,
                      expected_evidence_digest: str, expected_subject_digest: str,
                      checked: datetime) -> tuple[tuple[ReviewReason, ...],
                                                  HumanReviewRecord | None,
                                                  ReviewReceipt | None]:
    if expected_scope.environment not in _ALLOWED_ENVIRONMENTS:
        return (ReviewReason.ENVIRONMENT_UNQUALIFIED,), None, None
    record = state.registry.current(expected_scope, review_id)
    if record is None:
        reason = (ReviewReason.SCOPE_MISMATCH
                  if state.registry._has_identity(review_id)
                  else ReviewReason.MISSING)
        return (reason,), None, None
    reasons: list[ReviewReason] = []
    if record.scope != expected_scope:
        reasons.append(ReviewReason.SCOPE_MISMATCH)
    if expected_version != record.version:
        reasons.append(ReviewReason.STALE_VERSION if expected_version < record.version
                       else ReviewReason.VERSION_MISMATCH)
    if not hmac.compare_digest(record.sha256, expected_digest):
        reasons.append(ReviewReason.PIN_MISMATCH)
    if not hmac.compare_digest(record.evidence_digest, expected_evidence_digest):
        reasons.append(ReviewReason.EVIDENCE_MISMATCH)
    if not hmac.compare_digest(record.subject_digest, expected_subject_digest):
        reasons.append(ReviewReason.SUBJECT_MISMATCH)
    if record.status is ReviewStatus.REVOKED:
        reasons.append(ReviewReason.REVOKED)
    elif record.status is ReviewStatus.DECLINED:
        reasons.append(ReviewReason.DECLINED)
    elif record.status is ReviewStatus.EXPIRED:
        reasons.extend((ReviewReason.EXPIRED, ReviewReason.STALE))
    if checked < record.recorded_at:
        reasons.append(ReviewReason.NOT_YET_VALID)
    if checked >= record.expires_at:
        reasons.extend((ReviewReason.EXPIRED, ReviewReason.STALE))
    existing = next((receipt for receipt in state.receipts
                     if receipt.record == record), None)
    return _reasons(reasons), record, existing


def assess_review(state: ReviewState, review_id: str, *, expected_scope: Scope,
                  expected_version: int, expected_digest: str,
                  expected_evidence_digest: str, expected_subject_digest: str,
                  now: datetime) -> ReviewResult:
    """Query exact current review status without consuming or mutating state."""
    if type(state) is not ReviewState:
        raise TypeError("Validated review state required")
    checked = _context(review_id, expected_scope, expected_version, expected_digest,
                       expected_evidence_digest, expected_subject_digest, now)
    if state.clock_compromised or checked < state.last_checked_at:
        return ReviewResult((ReviewReason.CLOCK_REGRESSION,))
    reasons, _, existing = _evaluate_current(
        state, review_id, expected_scope, expected_version, expected_digest,
        expected_evidence_digest, expected_subject_digest, checked)
    if reasons:
        return ReviewResult(reasons)
    if existing is not None:
        return ReviewResult((ReviewReason.ALREADY_CONSUMED,), existing,
                            idempotent_replay=True)
    return ReviewResult()


def consume_review(state: ReviewState, review_id: str, *, expected_scope: Scope,
                   expected_version: int, expected_digest: str,
                   expected_evidence_digest: str, expected_subject_digest: str,
                   now: datetime) -> tuple[ReviewState, ReviewResult]:
    """Consume an approved current record once or return its idempotent replay.

    The returned state is a pure immutable value. This transition changes no
    external authorization, account, risk decision or order route.
    """
    if type(state) is not ReviewState:
        raise TypeError("Validated review state required")
    checked = _context(review_id, expected_scope, expected_version, expected_digest,
                       expected_evidence_digest, expected_subject_digest, now)
    if checked < state.last_checked_at:
        return replace(state, clock_compromised=True), ReviewResult(
            (ReviewReason.CLOCK_REGRESSION,))
    state = replace(state, last_checked_at=checked)
    if state.clock_compromised:
        return state, ReviewResult((ReviewReason.CLOCK_REGRESSION,))
    reasons, record, existing = _evaluate_current(
        state, review_id, expected_scope, expected_version, expected_digest,
        expected_evidence_digest, expected_subject_digest, checked)
    if reasons:
        return state, ReviewResult(reasons)
    if existing is not None:
        return state, ReviewResult((ReviewReason.ALREADY_CONSUMED,), existing,
                                   idempotent_replay=True)
    assert record is not None and record.status is ReviewStatus.APPROVED
    receipt = ReviewReceipt(record, checked)
    next_state = replace(state, receipts=state.receipts + (receipt,))
    return next_state, ReviewResult((), receipt, newly_consumed=True)

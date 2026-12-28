"""Immutable paper-only mandate and approval evidence reference.

These pure transitions model the reference checks, not an authorization
principal or persistent ledger. The caller must authenticate local approval
evidence, bind the current candidate and its expiry independently, serialize
state changes, and apply independent risk/reservation checks transactionally.
Reusing an old state, supplying a false clock, or constructing evidence is
not authority. There are no exchange routes or funded credentials here.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, utc_time


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_COUNTER = 2**63 - 1
# Fixed, independent paper fixture ceilings; not personalized recommendations.
_MAX_NOTIONAL_PCT = Decimal("10")
_MAX_LOSS_PCT = Decimal("1")
_MAX_APPROVAL_AGE = timedelta(seconds=60)


class MandateStatus(Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    REVOKED = "revoked"


class ApprovalDecision(Enum):
    APPROVE = "approve"
    DECLINE = "decline"


class ApprovalReason(Enum):
    CLOCK_REGRESSION = "clock_regression"
    SCOPE_MISMATCH = "scope_mismatch"
    INTENT_MISMATCH = "intent_mismatch"
    MANDATE_MISMATCH = "mandate_mismatch"
    MANDATE_INACTIVE = "mandate_inactive"
    MANDATE_NOT_YET_ACTIVE = "mandate_not_yet_active"
    MANDATE_EXPIRED = "mandate_expired"
    APPROVAL_NOT_YET_VALID = "approval_not_yet_valid"
    APPROVAL_PREDATES_MANDATE = "approval_predates_mandate"
    APPROVAL_EXPIRED = "approval_expired"
    INTENT_EXPIRED = "intent_expired"
    APPROVAL_OUTLIVES_CONTEXT = "approval_outlives_context"
    CONFLICTING_APPROVAL_ID = "conflicting_approval_id"
    DUPLICATE_APPROVAL = "duplicate_approval"
    INTENT_ALREADY_CONSUMED = "intent_already_consumed"
    DECLINED = "declined"


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid paper mandate or approval identifier")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("A lowercase SHA-256 digest is required")


def _counter(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_COUNTER:
        raise ValueError("Version and epoch must be positive bounded integers")


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported paper mandate schema version")


def _paper_scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("An explicit scope is required")
    if scope.environment is not Environment.PAPER:
        raise ValueError("Only paper scope is supported")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


@dataclass(frozen=True, slots=True)
class PaperMandate:
    """Exact four settings plus independent temporal and operational metadata."""

    schema_version: int
    mandate_id: str
    scope: Scope
    version: int
    epoch: int
    settings: Mandate
    activated_at: datetime
    expires_at: datetime
    status: MandateStatus

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identifier(self.mandate_id)
        _paper_scope(self.scope)
        _counter(self.version)
        _counter(self.epoch)
        if type(self.settings) is not Mandate or type(self.status) is not MandateStatus:
            raise TypeError("Exact mandate settings and explicit operational status required")
        if (self.settings.max_notional_pct > _MAX_NOTIONAL_PCT
                or self.settings.max_loss_pct > _MAX_LOSS_PCT):
            raise ValueError("Mandate exceeds the independent paper fixture ceilings")
        activated = utc_time(self.activated_at)
        expiry = utc_time(self.expires_at)
        if expiry <= activated:
            raise ValueError("Mandate expiry must follow activation")
        object.__setattr__(self, "activated_at", activated)
        object.__setattr__(self, "expires_at", expiry)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version,
            "mandate_id": self.mandate_id,
            "scope": _scope_wire(self.scope),
            "version": self.version,
            "epoch": self.epoch,
            "settings": {
                "min_win_probability": self.settings.min_win_probability,
                "capital_aud": self.settings.capital_aud,
                "max_notional_pct": self.settings.max_notional_pct,
                "max_loss_pct": self.settings.max_loss_pct,
            },
            "activated_at": self.activated_at,
            "expires_at": self.expires_at,
            "status": self.status.value,
        })


@dataclass(frozen=True, slots=True)
class ApprovalEvidence:
    """An asserted local decision over one exact candidate and mandate version.

    The digest binds content, not signer identity. This class cannot establish
    that an owner authenticated, reviewed or approved any actual request.
    """

    schema_version: int
    approval_id: str
    scope: Scope
    mandate_id: str
    mandate_version: int
    mandate_epoch: int
    mandate_digest: str
    intent_digest: str
    approved_at: datetime
    expires_at: datetime
    decision: ApprovalDecision

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identifier(self.approval_id)
        _paper_scope(self.scope)
        _identifier(self.mandate_id)
        _counter(self.mandate_version)
        _counter(self.mandate_epoch)
        _digest(self.mandate_digest)
        _digest(self.intent_digest)
        if type(self.decision) is not ApprovalDecision:
            raise TypeError("An explicit approve or decline decision is required")
        approved = utc_time(self.approved_at)
        expiry = utc_time(self.expires_at)
        if not timedelta(0) < expiry - approved <= _MAX_APPROVAL_AGE:
            raise ValueError("Approval evidence must expire within the paper fixture window")
        object.__setattr__(self, "approved_at", approved)
        object.__setattr__(self, "expires_at", expiry)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version,
            "approval_id": self.approval_id,
            "scope": _scope_wire(self.scope),
            "mandate_id": self.mandate_id,
            "mandate_version": self.mandate_version,
            "mandate_epoch": self.mandate_epoch,
            "mandate_digest": self.mandate_digest,
            "intent_digest": self.intent_digest,
            "approved_at": self.approved_at,
            "expires_at": self.expires_at,
            "decision": self.decision.value,
        })


@dataclass(frozen=True, slots=True)
class ApprovalReceipt:
    """Historical evidence of a consumed approval or an explicit decline."""

    evidence: ApprovalEvidence
    recorded_at: datetime

    def __post_init__(self) -> None:
        if type(self.evidence) is not ApprovalEvidence:
            raise TypeError("Validated approval evidence required")
        recorded = utc_time(self.recorded_at)
        if not self.evidence.approved_at <= recorded < self.evidence.expires_at:
            raise ValueError("Receipt time outside evidence validity")
        object.__setattr__(self, "recorded_at", recorded)

    @property
    def consumed(self) -> bool:
        return self.evidence.decision is ApprovalDecision.APPROVE


@dataclass(frozen=True, slots=True)
class ApprovalState:
    """Immutable reference history for one mandate identity and paper scope."""

    mandate: PaperMandate
    last_checked_at: datetime
    receipts: tuple[ApprovalReceipt, ...] = ()
    clock_compromised: bool = False

    def __post_init__(self) -> None:
        if type(self.mandate) is not PaperMandate:
            raise TypeError("Validated paper mandate required")
        checked = utc_time(self.last_checked_at)
        object.__setattr__(self, "last_checked_at", checked)
        if type(self.receipts) is not tuple or type(self.clock_compromised) is not bool:
            raise TypeError("Approval history must be immutable with explicit clock state")
        identities: set[str] = set()
        consumed_intents: set[str] = set()
        last_recorded = None
        current_digest = self.mandate.sha256 if self.receipts else None
        for receipt in self.receipts:
            if type(receipt) is not ApprovalReceipt:
                raise TypeError("Validated approval receipts required")
            evidence = receipt.evidence
            if (evidence.scope != self.mandate.scope
                    or evidence.mandate_id != self.mandate.mandate_id
                    or evidence.mandate_version > self.mandate.version
                    or evidence.mandate_epoch > self.mandate.epoch
                    or self.mandate.version - evidence.mandate_version
                    != self.mandate.epoch - evidence.mandate_epoch
                    or (evidence.mandate_version == self.mandate.version and (
                        evidence.mandate_digest != current_digest
                        or self.mandate.status is not MandateStatus.ACTIVE
                        or evidence.approved_at < self.mandate.activated_at
                        or evidence.expires_at > self.mandate.expires_at))
                    or (evidence.mandate_version < self.mandate.version
                        and receipt.recorded_at > self.mandate.activated_at)
                    or receipt.recorded_at > checked
                    or (last_recorded is not None and receipt.recorded_at < last_recorded)
                    or evidence.approval_id in identities
                    or (receipt.consumed and evidence.intent_digest in consumed_intents)):
                raise ValueError("Inconsistent immutable approval history")
            identities.add(evidence.approval_id)
            if receipt.consumed:
                consumed_intents.add(evidence.intent_digest)
            last_recorded = receipt.recorded_at


@dataclass(frozen=True, slots=True)
class ApprovalResult:
    """New consumption is distinguishable from historical duplicate evidence."""

    reasons: tuple[ApprovalReason, ...]
    receipt: ApprovalReceipt | None = None

    @property
    def newly_consumed(self) -> bool:
        return not self.reasons and self.receipt is not None and self.receipt.consumed


def initial_state(mandate: PaperMandate, *, now: datetime) -> ApprovalState:
    """Create an empty local fixture history; never resume persistent authority."""
    return ApprovalState(mandate, utc_time(now))


def advance_mandate(state: ApprovalState, replacement: PaperMandate, *,
                    now: datetime) -> ApprovalState:
    """Model a reviewed mandate change; both version and epoch must advance.

    Revocation is terminal for this identity. This transition itself does not
    authenticate the reviewer. The history and clock latch survive changes.
    """
    if type(state) is not ApprovalState or type(replacement) is not PaperMandate:
        raise TypeError("Validated reference state and replacement mandate required")
    checked = utc_time(now)
    current = state.mandate
    if (checked < state.last_checked_at or replacement.activated_at != checked
            or current.status is MandateStatus.REVOKED
            or replacement.scope != current.scope
            or replacement.mandate_id != current.mandate_id
            or replacement.version != current.version + 1
            or replacement.epoch != current.epoch + 1):
        raise ValueError("Invalid or nonmonotonic mandate transition")
    return replace(state, mandate=replacement, last_checked_at=checked)


def consume_approval(state: ApprovalState, evidence: ApprovalEvidence, *,
                     expected_scope: Scope, expected_intent_digest: str,
                     expected_intent_expires_at: datetime,
                     now: datetime) -> tuple[ApprovalState, ApprovalResult]:
    """Return the next pure state and one point-in-time approval result.

    Use the current serialized state only. Duplicate historical receipts
    never authorize another action, even after mandate changes or expiry.
    Expired, stale, mismatched and declined evidence cannot consume approval.
    """
    if type(state) is not ApprovalState or type(evidence) is not ApprovalEvidence:
        raise TypeError("Validated reference state and approval evidence required")
    if type(expected_scope) is not Scope:
        raise TypeError("An explicit expected scope is required")
    _digest(expected_intent_digest)
    intent_expiry = utc_time(expected_intent_expires_at)
    checked = utc_time(now)
    if checked < state.last_checked_at:
        return replace(state, clock_compromised=True), ApprovalResult(
            (ApprovalReason.CLOCK_REGRESSION,))
    state = replace(state, last_checked_at=checked)
    if state.clock_compromised:
        return state, ApprovalResult((ApprovalReason.CLOCK_REGRESSION,))

    current = state.mandate
    if (expected_scope.environment is not Environment.PAPER
            or evidence.scope != expected_scope or expected_scope != current.scope):
        return state, ApprovalResult((ApprovalReason.SCOPE_MISMATCH,))
    if not hmac.compare_digest(evidence.intent_digest, expected_intent_digest):
        return state, ApprovalResult((ApprovalReason.INTENT_MISMATCH,))

    # An exact historical replay can be read but never consumed again.
    for receipt in state.receipts:
        if receipt.evidence.approval_id == evidence.approval_id:
            if receipt.evidence.sha256 != evidence.sha256:
                return state, ApprovalResult((ApprovalReason.CONFLICTING_APPROVAL_ID,))
            return state, ApprovalResult((ApprovalReason.DUPLICATE_APPROVAL,), receipt)

    reasons: list[ApprovalReason] = []
    if (evidence.mandate_id != current.mandate_id
            or evidence.mandate_version != current.version
            or evidence.mandate_epoch != current.epoch
            or not hmac.compare_digest(evidence.mandate_digest, current.sha256)):
        reasons.append(ApprovalReason.MANDATE_MISMATCH)
    if current.status is not MandateStatus.ACTIVE:
        reasons.append(ApprovalReason.MANDATE_INACTIVE)
    if checked < current.activated_at:
        reasons.append(ApprovalReason.MANDATE_NOT_YET_ACTIVE)
    if checked >= current.expires_at:
        reasons.append(ApprovalReason.MANDATE_EXPIRED)
    if checked < evidence.approved_at:
        reasons.append(ApprovalReason.APPROVAL_NOT_YET_VALID)
    if evidence.approved_at < current.activated_at:
        reasons.append(ApprovalReason.APPROVAL_PREDATES_MANDATE)
    if checked >= evidence.expires_at:
        reasons.append(ApprovalReason.APPROVAL_EXPIRED)
    if checked >= intent_expiry:
        reasons.append(ApprovalReason.INTENT_EXPIRED)
    if evidence.expires_at > min(intent_expiry, current.expires_at):
        reasons.append(ApprovalReason.APPROVAL_OUTLIVES_CONTEXT)
    if any(receipt.consumed and receipt.evidence.intent_digest == evidence.intent_digest
           for receipt in state.receipts):
        reasons.append(ApprovalReason.INTENT_ALREADY_CONSUMED)
    if reasons:
        return state, ApprovalResult(tuple(reasons))
    receipt = ApprovalReceipt(evidence, checked)
    state = replace(state, receipts=state.receipts + (receipt,))
    if evidence.decision is ApprovalDecision.DECLINE:
        return state, ApprovalResult((ApprovalReason.DECLINED,), receipt)
    return state, ApprovalResult((), receipt)

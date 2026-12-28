"""Research-only hypothetical protective quantity and coverage evidence.

This module evaluates a known, confirmed synthetic long-spot position against
explicitly supplied venue reduce semantics and stop-order state. Every output
is hypothetical evidence: it cannot sell, cancel, size an executable order or
assert that risk was reduced. Unknown venue semantics or stop state blocks the
hypothetical reduction, pauses new exposure, raises review alerts and never
issues a blanket cancellation. Known risk-reducing exit evidence does not use
the entry probability threshold, but remains conditional on current, coherent
position, stop and loss-cap evidence. No database, exchange or order side
effects exist here.
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import (
    Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN,
    localcontext,
)
from enum import Enum
from itertools import islice
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, utc_time, validate_decimal

_ZERO = Decimal(0)
_MAX_AGE = timedelta(seconds=60)
_MAX_REQUESTS = 1000
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])


class ReduceSemantics(Enum):
    """Qualified fixture evidence about venue-specific reduce behavior."""

    QUALIFIED_REDUCE_ONLY = "qualified-reduce-only-fixture"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


class StopState(Enum):
    """Observed protective-stop lifecycle state supplied by venue evidence."""

    ACTIVE = "active"
    TRIGGERED = "triggered"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class ProtectiveTrigger(Enum):
    """Hypothetical reason a protective reduction is being considered."""

    INVALIDATION = "invalidation"
    PARTIAL_FILL = "partial_fill"


class ProtectionReason(Enum):
    """Conservative evidence gap or prohibited expansion."""

    SCOPE_MISMATCH = "scope_mismatch"
    INSTRUMENT_MISMATCH = "instrument_mismatch"
    POSITION_MISMATCH = "position_mismatch"
    PIN_MISMATCH = "pin_mismatch"
    STALE_EVIDENCE = "stale_evidence"
    REQUEST_MISMATCH = "request_mismatch"
    UNKNOWN_VENUE_SEMANTICS = "unknown_venue_semantics"
    UNSUPPORTED_VENUE_SEMANTICS = "unsupported_venue_semantics"
    UNKNOWN_STOP_STATE = "unknown_stop_state"
    STOP_NOT_ACTIVE = "stop_not_active"
    STOP_EVIDENCE_INCONSISTENT = "stop_evidence_inconsistent"
    PLANNED_LOSS_MISMATCH = "planned_loss_mismatch"
    STOP_WIDENING = "stop_widening"
    PLANNED_LOSS_EXPANSION = "planned_loss_expansion"
    DISCONNECT_CANCEL_RISK = "disconnect_cancel_risk"
    REQUEST_ID_CONFLICT = "request_id_conflict"


_ENTRY_PAUSE_REASONS = frozenset({
    ProtectionReason.SCOPE_MISMATCH,
    ProtectionReason.INSTRUMENT_MISMATCH,
    ProtectionReason.POSITION_MISMATCH,
    ProtectionReason.PIN_MISMATCH,
    ProtectionReason.STALE_EVIDENCE,
    ProtectionReason.UNKNOWN_VENUE_SEMANTICS,
    ProtectionReason.UNSUPPORTED_VENUE_SEMANTICS,
    ProtectionReason.UNKNOWN_STOP_STATE,
    ProtectionReason.STOP_NOT_ACTIVE,
    ProtectionReason.STOP_EVIDENCE_INCONSISTENT,
    ProtectionReason.PLANNED_LOSS_MISMATCH,
    ProtectionReason.DISCONNECT_CANCEL_RISK,
    ProtectionReason.STOP_WIDENING,
    ProtectionReason.PLANNED_LOSS_EXPANSION,
})


def _identifier(value: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Explicit bounded identifier required")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 digest is required")


def _synthetic_venue(value: str) -> None:
    _identifier(value)
    if not value.startswith("synthetic-") or value == "synthetic-":
        raise ValueError("An explicit synthetic fixture venue is required")


def _symbol(value: str) -> None:
    if type(value) is not str or _SYMBOL.fullmatch(value) is None or value == "AUD/AUD":
        raise ValueError("Only distinct synthetic AUD spot assets are supported")


def _decimal(value: Decimal, *, positive: bool = False, nonnegative: bool = True) -> None:
    validate_decimal(value)
    if positive and value <= _ZERO:
        raise ValueError("Positive exact Decimal value required")
    if nonnegative and value < _ZERO:
        raise ValueError("Nonnegative exact Decimal value required")


def _paper_scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("An explicit paper scope is required")
    if scope.environment is not Environment.PAPER:
        raise ValueError("Only paper research scope is supported")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _decimal_wire(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _ordered_reasons(reasons: set[ProtectionReason]) -> tuple[ProtectionReason, ...]:
    return tuple(reason for reason in ProtectionReason if reason in reasons)


@dataclass(frozen=True, slots=True)
class ConfirmedSpotPosition:
    """Known confirmed spot quantity, which may be less than intended quantity.

    ``quantity`` is the confirmed filled amount. ``intended_quantity`` carries
    the original order size so a partial acquisition can never justify a
    protective quantity larger than confirmed holdings. A digest attests to
    content equality only, not independent ledger or venue provenance.
    """

    schema_version: int
    scope: Scope
    venue: str
    symbol: str
    quantity: Decimal
    intended_quantity: Decimal
    confirmed_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported confirmed position schema version")
        _paper_scope(self.scope)
        _synthetic_venue(self.venue)
        _symbol(self.symbol)
        _decimal(self.quantity, positive=True)
        _decimal(self.intended_quantity, positive=True)
        if self.quantity > self.intended_quantity:
            raise ValueError("Confirmed position cannot exceed intended quantity")
        object.__setattr__(self, "confirmed_at", utc_time(self.confirmed_at))
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version,
            "kind": "hypothetical_confirmed_spot_position_v1",
            "scope": _scope_wire(self.scope),
            "venue": self.venue,
            "symbol": self.symbol,
            "quantity": _decimal_wire(self.quantity),
            "intended_quantity": _decimal_wire(self.intended_quantity),
            "confirmed_at": self.confirmed_at,
            "evidence_sha256": self.evidence_sha256,
        })

    @property
    def partial_fill(self) -> bool:
        return self.quantity < self.intended_quantity


@dataclass(frozen=True, slots=True)
class ProtectiveStopEvidence:
    """Typed synthetic evidence for a venue's reduce semantics and stop state.

    ``filled_quantity`` counts confirmed protective sell fills and
    ``protected_quantity`` is the remaining stated protective quantity. The
    approved stop and planned loss cap are historical constraints: a lower
    proposed stop (wider risk) or a planned loss above the original cap is
    rejected. Unknown venue semantics or stop state remain representable so
    they can produce a blocked, review-required decision rather than an
    exception or implied action.
    """

    schema_version: int
    scope: Scope
    venue: str
    symbol: str
    position_sha256: str
    observed_at: datetime
    expires_at: datetime
    reduce_semantics: ReduceSemantics
    stop_state: StopState
    stop_order_id: str
    protected_quantity: Decimal
    filled_quantity: Decimal
    entry_price_aud: Decimal
    approved_stop_price_aud: Decimal
    proposed_stop_price_aud: Decimal
    cost_buffer_aud: Decimal
    approved_planned_loss_aud: Decimal
    disconnect_timer_active: bool
    evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported protective-stop schema version")
        _paper_scope(self.scope)
        _synthetic_venue(self.venue)
        _symbol(self.symbol)
        _digest(self.position_sha256)
        observed = utc_time(self.observed_at)
        expires = utc_time(self.expires_at)
        if not timedelta(0) < expires - observed <= _MAX_AGE:
            raise ValueError("Protective evidence must have a bounded fresh lifetime")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expires)
        if type(self.reduce_semantics) is not ReduceSemantics:
            raise TypeError("Explicit venue reduce semantics required")
        if type(self.stop_state) is not StopState:
            raise TypeError("Explicit stop state required")
        _identifier(self.stop_order_id)
        _decimal(self.protected_quantity)
        _decimal(self.filled_quantity)
        _decimal(self.entry_price_aud, positive=True)
        _decimal(self.approved_stop_price_aud, positive=True)
        _decimal(self.proposed_stop_price_aud, positive=True)
        _decimal(self.cost_buffer_aud)
        _decimal(self.approved_planned_loss_aud, positive=True)
        if self.approved_stop_price_aud >= self.entry_price_aud:
            raise ValueError("Approved long-spot stop must be below entry price")
        if self.proposed_stop_price_aud >= self.entry_price_aud:
            raise ValueError("Proposed long-spot stop must be below entry price")
        if type(self.disconnect_timer_active) is not bool:
            raise TypeError("Explicit disconnect timer state required")
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version,
            "kind": "hypothetical_protective_stop_evidence_v1",
            "scope": _scope_wire(self.scope),
            "venue": self.venue,
            "symbol": self.symbol,
            "position_sha256": self.position_sha256,
            "observed_at": self.observed_at,
            "expires_at": self.expires_at,
            "reduce_semantics": self.reduce_semantics.value,
            "stop_state": self.stop_state.value,
            "stop_order_id": self.stop_order_id,
            "protected_quantity": _decimal_wire(self.protected_quantity),
            "filled_quantity": _decimal_wire(self.filled_quantity),
            "entry_price_aud": _decimal_wire(self.entry_price_aud),
            "approved_stop_price_aud": _decimal_wire(self.approved_stop_price_aud),
            "proposed_stop_price_aud": _decimal_wire(self.proposed_stop_price_aud),
            "cost_buffer_aud": _decimal_wire(self.cost_buffer_aud),
            "approved_planned_loss_aud": _decimal_wire(self.approved_planned_loss_aud),
            "disconnect_timer_active": self.disconnect_timer_active,
            "evidence_sha256": self.evidence_sha256,
        })


@dataclass(frozen=True, slots=True)
class ProtectiveReductionRequest:
    """One hypothetical protective reduction request bound to position and stop."""

    schema_version: int
    request_id: str
    scope: Scope
    venue: str
    symbol: str
    position_sha256: str
    stop_sha256: str
    trigger: ProtectiveTrigger
    requested_quantity: Decimal
    observed_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported protective request schema version")
        _identifier(self.request_id)
        _paper_scope(self.scope)
        _synthetic_venue(self.venue)
        _symbol(self.symbol)
        _digest(self.position_sha256)
        _digest(self.stop_sha256)
        if type(self.trigger) is not ProtectiveTrigger:
            raise TypeError("Explicit protective trigger required")
        _decimal(self.requested_quantity, positive=True)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version,
            "kind": "hypothetical_protective_reduction_request_v1",
            "request_id": self.request_id,
            "scope": _scope_wire(self.scope),
            "venue": self.venue,
            "symbol": self.symbol,
            "position_sha256": self.position_sha256,
            "stop_sha256": self.stop_sha256,
            "trigger": self.trigger.value,
            "requested_quantity": _decimal_wire(self.requested_quantity),
            "observed_at": self.observed_at,
            "evidence_sha256": self.evidence_sha256,
        })


@dataclass(frozen=True, slots=True)
class ProtectionDecision:
    """Hypothetical single-request quantity and coverage evidence only.

    Even a qualified result is non-actionable research evidence: it never
    submits a sell, cancels a stop, or promises that risk was reduced.
    """

    request_id: str
    request_sha256: str
    request_observed_at: datetime
    scope: Scope
    venue: str
    symbol: str
    position_sha256: str
    stop_sha256: str
    trigger: ProtectiveTrigger
    confirmed_position_quantity: Decimal
    prior_hypothetical_reduction_quantity: Decimal
    available_position_quantity: Decimal
    qualified_protective_quantity: Decimal
    requested_quantity: Decimal
    hypothetical_reduce_quantity: Decimal
    hypothetical_remaining_position_quantity: Decimal
    uncovered_position_quantity: Decimal
    excess_quantity_prevented: Decimal
    original_planned_loss_aud: Decimal
    proposed_planned_loss_aud: Decimal
    entry_probability_below_threshold: bool
    entry_probability_threshold_applied: bool
    reasons: tuple[ProtectionReason, ...]

    @property
    def actionable(self) -> bool:
        return False

    @property
    def automatic_sell(self) -> bool:
        return False

    @property
    def automatic_cancel(self) -> bool:
        return False

    @property
    def cancel_protection(self) -> bool:
        return False

    @property
    def unconditional_risk_reduction(self) -> bool:
        return False

    @property
    def risk_reduction_qualified(self) -> bool:
        return not self.reasons

    @property
    def review_required(self) -> bool:
        return bool(self.reasons)

    @property
    def entry_paused(self) -> bool:
        return any(reason in _ENTRY_PAUSE_REASONS for reason in self.reasons)

    @property
    def alerts(self) -> tuple[str, ...]:
        return tuple(reason.value for reason in self.reasons)

    @property
    def reversal_prevented(self) -> bool:
        return self.excess_quantity_prevented > _ZERO


@dataclass(frozen=True, slots=True)
class ProtectionReport:
    """Ordered hypothetical evidence for one confirmed position and stop state."""

    scope: Scope
    venue: str
    symbol: str
    position_sha256: str
    stop_sha256: str
    confirmed_position_quantity: Decimal
    qualified_coverage_quantity: Decimal
    decisions: tuple[ProtectionDecision, ...]
    total_hypothetical_reduce_quantity: Decimal
    remaining_position_quantity: Decimal
    established_at: datetime
    reasons: tuple[ProtectionReason, ...]

    @property
    def actionable(self) -> bool:
        return False

    @property
    def automatic_sell(self) -> bool:
        return False

    @property
    def automatic_cancel(self) -> bool:
        return False

    @property
    def cancel_protection(self) -> bool:
        return False

    @property
    def unconditional_risk_reduction(self) -> bool:
        return False

    @property
    def review_required(self) -> bool:
        return bool(self.reasons)

    @property
    def entry_paused(self) -> bool:
        return any(reason in _ENTRY_PAUSE_REASONS for reason in self.reasons)

    @property
    def alerts(self) -> tuple[str, ...]:
        return tuple(reason.value for reason in self.reasons)

    @property
    def reversal_prevented(self) -> bool:
        return any(decision.reversal_prevented for decision in self.decisions)

    @property
    def hypothetical_only(self) -> bool:
        return True

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": 2,
            "kind": "hypothetical_protective_coverage_report_v2",
            "scope": _scope_wire(self.scope),
            "venue": self.venue,
            "symbol": self.symbol,
            "position_sha256": self.position_sha256,
            "stop_sha256": self.stop_sha256,
            "confirmed_position_quantity": _decimal_wire(self.confirmed_position_quantity),
            "qualified_coverage_quantity": _decimal_wire(self.qualified_coverage_quantity),
            "decisions": [_decision_wire(decision) for decision in self.decisions],
            "total_hypothetical_reduce_quantity": _decimal_wire(
                self.total_hypothetical_reduce_quantity),
            "remaining_position_quantity": _decimal_wire(self.remaining_position_quantity),
            "established_at": self.established_at,
            "reasons": [reason.value for reason in self.reasons],
        })


def _decision_wire(decision: ProtectionDecision) -> dict[str, object]:
    result = {}
    for field in fields(decision):
        value = getattr(decision, field.name)
        if type(value) is Decimal:
            value = format(value, "f")
        elif type(value) is Scope:
            value = _scope_wire(value)
        elif type(value) is ProtectiveTrigger:
            value = value.value
        elif type(value) is tuple:
            value = [item.value for item in value]
        result[field.name] = value
    return result


def _stop_consistency(position: ConfirmedSpotPosition,
                      stop: ProtectiveStopEvidence) -> bool:
    if stop.stop_state is StopState.UNKNOWN:
        return True
    if stop.stop_state in (StopState.ACTIVE, StopState.TRIGGERED):
        if stop.filled_quantity != _ZERO or stop.protected_quantity <= _ZERO:
            return False
    elif stop.stop_state is StopState.PARTIALLY_FILLED:
        if stop.filled_quantity <= _ZERO or stop.protected_quantity <= _ZERO:
            return False
    elif stop.stop_state is StopState.FILLED:
        if stop.filled_quantity <= _ZERO or stop.protected_quantity != _ZERO:
            return False
    elif stop.stop_state is StopState.CANCELLED:
        if stop.protected_quantity != _ZERO:
            return False
    if stop.filled_quantity + stop.protected_quantity > position.intended_quantity:
        return False
    if (stop.filled_quantity > _ZERO
            and position.quantity > position.intended_quantity - stop.filled_quantity):
        return False
    return True


def _request_reasons(position: ConfirmedSpotPosition, stop: ProtectiveStopEvidence,
                     request: ProtectiveReductionRequest, now: datetime) -> set[ProtectionReason]:
    reasons: set[ProtectionReason] = set()
    if (request.scope != position.scope or request.venue != position.venue
            or request.symbol != position.symbol
            or request.position_sha256 != position.sha256
            or request.stop_sha256 != stop.sha256):
        reasons.add(ProtectionReason.REQUEST_MISMATCH)
    if (request.observed_at < max(position.confirmed_at, stop.observed_at)
            or request.observed_at > now
            or now - request.observed_at > _MAX_AGE):
        reasons.add(ProtectionReason.STALE_EVIDENCE)
    return reasons


def _header(position: ConfirmedSpotPosition, stop: ProtectiveStopEvidence, *,
            now: datetime, expected_position_digest: str,
            expected_stop_digest: str) -> tuple[set[ProtectionReason], Decimal, Decimal]:
    _digest(expected_position_digest)
    _digest(expected_stop_digest)
    now = utc_time(now)
    reasons: set[ProtectionReason] = set()
    if (not hmac.compare_digest(position.sha256, expected_position_digest)
            or not hmac.compare_digest(stop.sha256, expected_stop_digest)):
        reasons.add(ProtectionReason.PIN_MISMATCH)
    if stop.scope != position.scope:
        reasons.add(ProtectionReason.SCOPE_MISMATCH)
    if stop.venue != position.venue or stop.symbol != position.symbol:
        reasons.add(ProtectionReason.INSTRUMENT_MISMATCH)
    if stop.position_sha256 != position.sha256:
        reasons.add(ProtectionReason.POSITION_MISMATCH)
    if not (stop.observed_at <= now < stop.expires_at):
        reasons.add(ProtectionReason.STALE_EVIDENCE)
    if not (position.confirmed_at <= stop.observed_at):
        reasons.add(ProtectionReason.POSITION_MISMATCH)
    if (position.confirmed_at > now or now - position.confirmed_at > _MAX_AGE):
        reasons.add(ProtectionReason.STALE_EVIDENCE)
    if stop.reduce_semantics is ReduceSemantics.UNKNOWN:
        reasons.add(ProtectionReason.UNKNOWN_VENUE_SEMANTICS)
    elif stop.reduce_semantics is ReduceSemantics.UNSUPPORTED:
        reasons.add(ProtectionReason.UNSUPPORTED_VENUE_SEMANTICS)
    if stop.stop_state is StopState.UNKNOWN:
        reasons.add(ProtectionReason.UNKNOWN_STOP_STATE)
    else:
        if stop.stop_state in (StopState.FILLED, StopState.CANCELLED):
            reasons.add(ProtectionReason.STOP_NOT_ACTIVE)
        if not _stop_consistency(position, stop):
            reasons.add(ProtectionReason.STOP_EVIDENCE_INCONSISTENT)
    if stop.disconnect_timer_active:
        reasons.add(ProtectionReason.DISCONNECT_CANCEL_RISK)
    with localcontext(_CONTEXT):
        original_loss = ((stop.entry_price_aud - stop.approved_stop_price_aud)
                         * position.quantity + stop.cost_buffer_aud)
        proposed_loss = ((stop.entry_price_aud - stop.proposed_stop_price_aud)
                         * position.quantity + stop.cost_buffer_aud)
    if stop.approved_planned_loss_aud < original_loss:
        reasons.add(ProtectionReason.PLANNED_LOSS_MISMATCH)
    if stop.proposed_stop_price_aud < stop.approved_stop_price_aud:
        reasons.add(ProtectionReason.STOP_WIDENING)
    if proposed_loss > stop.approved_planned_loss_aud:
        reasons.add(ProtectionReason.PLANNED_LOSS_EXPANSION)
    return reasons, original_loss, proposed_loss


def derive_protection(
    position: ConfirmedSpotPosition,
    stop: ProtectiveStopEvidence,
    requests: Iterable[ProtectiveReductionRequest],
    *,
    now: datetime,
    expected_position_digest: str,
    expected_stop_digest: str,
    mandate: Mandate | None = None,
    entry_win_probability: Decimal | None = None,
) -> ProtectionReport:
    """Derive hypothetical protective quantities and coverage for a position.

    The result is cumulative and never exceeds the confirmed spot quantity.
    Concurrent requests are capped against the remaining hypothetically
    reducible quantity and remaining protective coverage, so a second request
    cannot reuse coverage or reverse the position.
    Invalidation and partial-fill triggers both use confirmed holdings and
    remaining protective quantity. Unknown semantics/state, stale or
    mismatched evidence, inactive stops and stop widening/planned-loss
    expansion yield zero qualified reduction plus review alerts. A valid
    loss-reducing close does not consult the entry probability threshold.
    """
    if type(position) is not ConfirmedSpotPosition or type(stop) is not ProtectiveStopEvidence:
        raise TypeError("Typed confirmed position and protective-stop evidence required")
    if mandate is not None and type(mandate) is not Mandate:
        raise TypeError("Optional mandate must be a validated Mandate")
    if entry_win_probability is not None:
        validate_decimal(entry_win_probability)
        if entry_win_probability > 1:
            raise ValueError("Entry win probability must be in [0, 1]")
    try:
        items = tuple(islice(requests, _MAX_REQUESTS + 1))
    except TypeError as error:
        raise TypeError("Protective reduction requests must be iterable") from error
    if len(items) > _MAX_REQUESTS:
        raise ValueError("Protective reduction request bound exceeded")
    if any(type(item) is not ProtectiveReductionRequest for item in items):
        raise TypeError("Typed protective reduction requests required")

    checked = utc_time(now)
    # All quantity, stop consistency and cumulative arithmetic use the same
    # exact fixed context as planned loss, regardless of the caller context.
    with localcontext(_CONTEXT):
        global_reasons, original_loss, proposed_loss = _header(
            position, stop, now=checked,
            expected_position_digest=expected_position_digest,
            expected_stop_digest=expected_stop_digest,
        )
        below_threshold = bool(
            mandate is not None and entry_win_probability is not None
            and entry_win_probability < mandate.min_win_probability
        )
        cumulative = _ZERO
        seen: dict[str, ProtectiveReductionRequest] = {}
        decisions: list[ProtectionDecision] = []

        for request in items:
            request_reasons = _request_reasons(position, stop, request, checked)
            previous = seen.get(request.request_id)
            if previous is not None:
                if previous == request:
                    # Idempotent replay of the identical hypothetical request.
                    continue
                request_reasons.add(ProtectionReason.REQUEST_ID_CONFLICT)
            else:
                seen[request.request_id] = request

            reasons = global_reasons | request_reasons
            prior = cumulative
            available = position.quantity - prior
            if reasons:
                qualified = _ZERO
                hypothetical = _ZERO
                remaining = available
                uncovered = available
                excess = _ZERO
            else:
                qualified = min(max(_ZERO, stop.protected_quantity - prior), available)
                hypothetical = min(request.requested_quantity, qualified)
                excess = max(_ZERO, request.requested_quantity - available)
                remaining = available - hypothetical
                uncovered = available - qualified
                cumulative += hypothetical
            decisions.append(ProtectionDecision(
                request.request_id, request.sha256, request.observed_at,
                position.scope, position.venue, position.symbol,
                position.sha256, stop.sha256, request.trigger, position.quantity,
                prior, available, qualified, request.requested_quantity, hypothetical, remaining,
                uncovered, excess, original_loss, proposed_loss, below_threshold, False,
                _ordered_reasons(reasons),
            ))

        total = sum((decision.hypothetical_reduce_quantity for decision in decisions), _ZERO)
        remaining_position = position.quantity - total
        qualified_coverage = (_ZERO if global_reasons
                              else min(stop.protected_quantity, position.quantity))
        all_reasons: set[ProtectionReason] = set(global_reasons)
        for decision in decisions:
            all_reasons.update(decision.reasons)
        return ProtectionReport(
            position.scope, position.venue, position.symbol, position.sha256, stop.sha256,
            position.quantity, qualified_coverage, tuple(decisions), total,
            remaining_position, checked, _ordered_reasons(all_reasons),
        )


def assess_protection(
    position: ConfirmedSpotPosition,
    stop: ProtectiveStopEvidence,
    request: ProtectiveReductionRequest,
    *,
    now: datetime,
    expected_position_digest: str,
    expected_stop_digest: str,
    mandate: Mandate | None = None,
    entry_win_probability: Decimal | None = None,
) -> ProtectionDecision:
    """Evaluate one hypothetical protection request without any side effects."""
    if type(request) is not ProtectiveReductionRequest:
        raise TypeError("Typed protective reduction request required")
    report = derive_protection(
        position, stop, (request,), now=now,
        expected_position_digest=expected_position_digest,
        expected_stop_digest=expected_stop_digest,
        mandate=mandate, entry_win_probability=entry_win_probability,
    )
    return report.decisions[0]

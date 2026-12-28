"""Deterministic paper-risk checks and an in-memory reservation reference.

This is not a durable ledger, execution gateway, market model or order API.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
from enum import Enum
from threading import RLock

from ai_quant.domain import Environment, FinancialSnapshot, Mandate, SpotProposal, utc_time

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
# These conservative limits are proposed paper fixture policies, not live defaults.
_MAX_NOTIONAL_PCT = Decimal(10)
_MAX_LOSS_PCT = Decimal(1)
_MAX_AGGREGATE_RISK_PCT = Decimal(3)
_MAX_AGE = timedelta(seconds=60)
# Each input is bounded to 13 integer and 8 fractional digits. Products,
# sums and percentage calculations are exact within this fixed context.
_FINANCIAL_CONTEXT = Context(
    prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
    capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow],
)


class Reason(Enum):
    ENVIRONMENT_DISABLED = "environment_disabled"
    SCOPE_MISMATCH = "scope_mismatch"
    UNRECONCILED = "unreconciled"
    UNKNOWN_COMMITMENTS = "unknown_commitments"
    STALE_SNAPSHOT = "stale_snapshot"
    STALE_PROPOSAL = "stale_proposal"
    CLOCK_REGRESSION = "clock_regression"
    PROBABILITY_LIMIT = "probability_limit"
    NOTIONAL_LIMIT = "notional_limit"
    PLANNED_LOSS_LIMIT = "planned_loss_limit"
    AGGREGATE_RISK_LIMIT = "aggregate_risk_limit"
    INSUFFICIENT_CASH = "insufficient_cash"
    CAPITAL_LIMIT = "capital_limit"


@dataclass(frozen=True, slots=True)
class PaperDecision:
    reasons: tuple[Reason, ...]
    notional_aud: Decimal
    planned_loss_aud: Decimal
    cash_commitment_aud: Decimal

    @property
    def allowed(self) -> bool:
        return not self.reasons


def _assess(mandate: Mandate, state: FinancialSnapshot, proposal: SpotProposal,
            now: datetime, reserved_cash: Decimal, reserved_risk: Decimal,
            group_notional: Decimal, group_loss: Decimal) -> PaperDecision:
    if (type(mandate) is not Mandate or type(state) is not FinancialSnapshot
            or type(proposal) is not SpotProposal):
        raise TypeError("Validated domain objects are required")
    now = utc_time(now)
    reasons: list[Reason] = []
    if (state.scope.environment is not Environment.PAPER
            or proposal.scope.environment is not Environment.PAPER):
        reasons.append(Reason.ENVIRONMENT_DISABLED)
    if state.scope != proposal.scope:
        reasons.append(Reason.SCOPE_MISMATCH)
    if not state.reconciled:
        reasons.append(Reason.UNRECONCILED)
    if state.unknown_commitments:
        reasons.append(Reason.UNKNOWN_COMMITMENTS)
    if not timedelta(0) <= now - state.observed_at <= _MAX_AGE:
        reasons.append(Reason.STALE_SNAPSHOT)
    if not timedelta(0) <= now - proposal.observed_at <= _MAX_AGE or now >= proposal.expires_at:
        reasons.append(Reason.STALE_PROPOSAL)
    if proposal.win_probability < mandate.min_win_probability:
        reasons.append(Reason.PROBABILITY_LIMIT)

    with localcontext(_FINANCIAL_CONTEXT):
        equity = min(state.equity_aud, mandate.capital_aud)
        notional = proposal.quantity * proposal.entry_price_aud
        loss = (proposal.entry_price_aud - proposal.stop_price_aud) * proposal.quantity
        loss += proposal.cost_buffer_aud
        commitment = notional + proposal.cost_buffer_aud
        notional_cap = equity * min(mandate.max_notional_pct, _MAX_NOTIONAL_PCT) / _HUNDRED
        loss_cap = equity * min(mandate.max_loss_pct, _MAX_LOSS_PCT) / _HUNDRED
        aggregate_cap = equity * _MAX_AGGREGATE_RISK_PCT / _HUNDRED
        if group_notional + notional > notional_cap:
            reasons.append(Reason.NOTIONAL_LIMIT)
        if group_loss + loss > loss_cap:
            reasons.append(Reason.PLANNED_LOSS_LIMIT)
        if state.open_planned_risk_aud + reserved_risk + loss > aggregate_cap:
            reasons.append(Reason.AGGREGATE_RISK_LIMIT)
        if reserved_cash + commitment > state.available_cash_aud:
            reasons.append(Reason.INSUFFICIENT_CASH)
        if state.committed_capital_aud + reserved_cash + commitment > equity:
            reasons.append(Reason.CAPITAL_LIMIT)

    return PaperDecision(tuple(reasons), notional, loss, commitment)


def evaluate_paper(mandate: Mandate, state: FinancialSnapshot, proposal: SpotProposal,
                   now: datetime) -> PaperDecision:
    """Evaluate one candidate against a reconciled snapshot. No state is changed."""
    return _assess(mandate, state, proposal, now, _ZERO, _ZERO, _ZERO, _ZERO)


class PaperReservationBook:
    """Single-process fixture for atomic reservation and idempotency.

    The supplied snapshot and mandate remain immutable. There is no release or
    dispatch operation in this reference implementation. A process restart loses
    the book; it must never be used as an authoritative financial ledger.
    """

    def __init__(self, state: FinancialSnapshot, mandate: Mandate) -> None:
        if type(state) is not FinancialSnapshot or type(mandate) is not Mandate:
            raise TypeError("Validated snapshot and mandate required")
        if state.scope.environment is not Environment.PAPER:
            raise ValueError("Reservations are implemented for paper fixtures only")
        self._state = state
        self._mandate = mandate
        self._lock = RLock()
        self._reserved_cash = _ZERO
        self._reserved_risk = _ZERO
        self._accepted: dict[str, tuple[SpotProposal, PaperDecision]] = {}
        self._last_observed_at = state.observed_at
        self._clock_compromised = False

    def _related_commitments(self, proposal: SpotProposal) -> tuple[Decimal, Decimal]:
        # Treat shared instrument or position-group identifiers as connected
        # exposure. Follow transitive links and count every reservation once.
        symbols = {proposal.symbol}
        groups = {proposal.position_group_id}
        included: set[str] = set()
        notional = loss = _ZERO
        changed = True
        while changed:
            changed = False
            for identity, (candidate, decision) in self._accepted.items():
                if identity in included:
                    continue
                if candidate.symbol not in symbols and candidate.position_group_id not in groups:
                    continue
                included.add(identity)
                symbols.add(candidate.symbol)
                groups.add(candidate.position_group_id)
                notional += decision.notional_aud
                loss += decision.planned_loss_aud
                changed = True
        return notional, loss

    @property
    def reserved_cash_aud(self) -> Decimal:
        with self._lock:
            return self._reserved_cash

    def reserve(self, proposal: SpotProposal, now: datetime) -> PaperDecision:
        if type(proposal) is not SpotProposal:
            raise TypeError("Validated proposal required")
        now = utc_time(now)
        with self._lock, localcontext(_FINANCIAL_CONTEXT):
            if now < self._last_observed_at:
                self._clock_compromised = True
            else:
                self._last_observed_at = now
            previous = self._accepted.get(proposal.proposal_id)
            if previous is not None:
                if previous[0] != proposal:
                    raise ValueError("Proposal identifier already has a different reservation")
                # An existing receipt is historical evidence, not permission
                # to create a new commitment or execute at replay time.
                return previous[1]
            group_notional, group_loss = self._related_commitments(proposal)
            decision = _assess(self._mandate, self._state, proposal, now,
                               self._reserved_cash, self._reserved_risk, group_notional, group_loss)
            if self._clock_compromised:
                # There is no reconciliation or clock-recovery authority in
                # this transient fixture. Block new reservations permanently.
                decision = replace(decision, reasons=(*decision.reasons, Reason.CLOCK_REGRESSION))
            if decision.allowed:
                self._reserved_cash += decision.cash_commitment_aud
                self._reserved_risk += decision.planned_loss_aud
                self._accepted[proposal.proposal_id] = (proposal, decision)
            return decision

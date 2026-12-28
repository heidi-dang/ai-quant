"""Deterministic paper-risk checks and an in-memory reservation reference.

This is not a durable ledger, execution gateway, market model or order API.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, localcontext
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
_FINANCIAL_CONTEXT = Context(prec=80)


class Reason(Enum):
    ENVIRONMENT_DISABLED = "environment_disabled"
    SCOPE_MISMATCH = "scope_mismatch"
    UNRECONCILED = "unreconciled"
    UNKNOWN_COMMITMENTS = "unknown_commitments"
    STALE_SNAPSHOT = "stale_snapshot"
    STALE_PROPOSAL = "stale_proposal"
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
    utc_time(now)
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
        self._instrument_commitments: dict[str, tuple[Decimal, Decimal]] = {}

    @property
    def reserved_cash_aud(self) -> Decimal:
        with self._lock:
            return self._reserved_cash

    def reserve(self, proposal: SpotProposal, now: datetime) -> PaperDecision:
        if type(proposal) is not SpotProposal:
            raise TypeError("Validated proposal required")
        utc_time(now)
        with self._lock, localcontext(_FINANCIAL_CONTEXT):
            previous = self._accepted.get(proposal.proposal_id)
            if previous is not None:
                if previous[0] != proposal:
                    raise ValueError("Proposal identifier already has a different reservation")
                return previous[1]
            # A caller-supplied group cannot split the same instrument to
            # bypass a per-position cap in this conservative paper fixture.
            group_notional, group_loss = self._instrument_commitments.get(
                proposal.symbol, (_ZERO, _ZERO)
            )
            decision = _assess(self._mandate, self._state, proposal, now,
                               self._reserved_cash, self._reserved_risk, group_notional, group_loss)
            if decision.allowed:
                self._reserved_cash += decision.cash_commitment_aud
                self._reserved_risk += decision.planned_loss_aud
                self._instrument_commitments[proposal.symbol] = (
                    group_notional + decision.notional_aud,
                    group_loss + decision.planned_loss_aud,
                )
                self._accepted[proposal.proposal_id] = (proposal, decision)
            return decision

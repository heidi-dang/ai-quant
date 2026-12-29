"""Synthetic paper drawdown and loss-budget evidence; never order authority."""
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext, ROUND_CEILING
from enum import Enum
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, utc_time, validate_decimal

D = Decimal
ZERO = D(0)
MAX_ROWS = 10000
MAX_AGE = timedelta(seconds=60)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[a-f0-9]{64}")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _scope(value):
    _require(type(value) is Scope and value.environment is Environment.PAPER, "Paper fixture scope required")


def _id(value):
    _require(type(value) is str and _ID.fullmatch(value) is not None, "Bounded identity required")


def _digest(value):
    _require(type(value) is str and _DIGEST.fullmatch(value) is not None, "Exact evidence digest required")


def _amount(value, signed=False):
    if signed:
        if type(value) is not Decimal:
            raise TypeError("Exact decimal required")
        _require(not (value.is_zero() and value.is_signed()), "Signed zero forbidden")
        return validate_decimal(value.copy_abs())
    return validate_decimal(value)


def _version(value):
    _require(type(value) is int and value == 1, "Unknown schema version")


def _seq(value):
    _require(type(value) is int and 1 <= value <= MAX_ROWS, "Bounded sequence required")


def _flags(*values):
    if any(type(value) is not bool for value in values):
        raise TypeError("Explicit boolean evidence required")


def _utc_field(obj, name):
    object.__setattr__(obj, name, utc_time(getattr(obj, name)))


def _plain(value):
    if isinstance(value, Enum):
        return value.value
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is tuple:
        return [_plain(item) for item in value]
    if isinstance(value, (Scope, Mandate, _DigestValue)):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


class _DigestValue:
    @property
    def sha256(self):
        return canonical_hash({"kind": type(self).__name__, "value": _plain(self)})


class CashFlowDirection(Enum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"


@dataclass(frozen=True, slots=True)
class CashFlow(_DigestValue):
    scope: Scope
    flow_id: str
    direction: CashFlowDirection
    amount_aud: Decimal
    observed_at: datetime
    evidence_sha256: str

    def __post_init__(self):
        _scope(self.scope); _id(self.flow_id); _digest(self.evidence_sha256)
        _require(type(self.direction) is CashFlowDirection, "Typed cashflow direction required")
        validate_decimal(self.amount_aud, positive=True); _utc_field(self, "observed_at")


@dataclass(frozen=True, slots=True)
class EquityObservation(_DigestValue):
    scope: Scope
    sequence: int
    observed_at: datetime
    equity_aud: Decimal
    realized_delta_aud: Decimal
    unrealized_delta_aud: Decimal
    flows: tuple[CashFlow, ...]
    reconciled: bool
    unknown_liabilities: bool
    unknown_commitments: bool
    evidence_sha256: str

    def __post_init__(self):
        _scope(self.scope); _seq(self.sequence); _utc_field(self, "observed_at")
        _amount(self.equity_aud); _amount(self.realized_delta_aud, True); _amount(self.unrealized_delta_aud, True)
        _require(type(self.flows) is tuple and len(self.flows) <= MAX_ROWS and all(type(f) is CashFlow for f in self.flows), "Typed bounded flows required")
        _flags(self.reconciled, self.unknown_liabilities, self.unknown_commitments); _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class EquityHistory(_DigestValue):
    schema_version: int
    scope: Scope
    observations: tuple[EquityObservation, ...]
    complete: bool
    evidence_sha256: str

    def __post_init__(self):
        _version(self.schema_version); _scope(self.scope); _flags(self.complete); _digest(self.evidence_sha256)
        _require(type(self.observations) is tuple and 0 < len(self.observations) <= MAX_ROWS and all(type(o) is EquityObservation for o in self.observations), "Bounded typed history required")


@dataclass(frozen=True, slots=True)
class CorrelationBucketRisk(_DigestValue):
    bucket_id: str
    open_planned_risk_aud: Decimal
    candidate_planned_risk_aud: Decimal
    verified: bool
    evidence_sha256: str

    def __post_init__(self):
        _id(self.bucket_id); _amount(self.open_planned_risk_aud); _amount(self.candidate_planned_risk_aud)
        _flags(self.verified); _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class RiskBudgetEvidence(_DigestValue):
    schema_version: int
    scope: Scope
    observation_sequence: int
    observed_at: datetime
    history_sha256: str
    open_planned_risk_aud: Decimal
    candidate_planned_risk_aud: Decimal
    day_incremental_open_risk_aud: Decimal
    week_incremental_open_risk_aud: Decimal
    buckets: tuple[CorrelationBucketRisk, ...]
    reconciled: bool
    unknown_liabilities: bool
    unknown_commitments: bool
    evidence_sha256: str

    def __post_init__(self):
        _version(self.schema_version); _scope(self.scope); _seq(self.observation_sequence); _utc_field(self, "observed_at")
        _digest(self.history_sha256); _digest(self.evidence_sha256)
        for v in (self.open_planned_risk_aud, self.candidate_planned_risk_aud, self.day_incremental_open_risk_aud, self.week_incremental_open_risk_aud):
            _amount(v)
        _require(type(self.buckets) is tuple and len(self.buckets) <= MAX_ROWS and all(type(b) is CorrelationBucketRisk for b in self.buckets), "Bounded typed correlation evidence required")
        _flags(self.reconciled, self.unknown_liabilities, self.unknown_commitments)


class BreakerReason(Enum):
    UNKNOWN_EVIDENCE = "unknown-evidence"
    INCONSISTENT_EVIDENCE = "inconsistent-evidence"
    MISSING_SESSION_ANCHOR = "missing-session-anchor"
    STALE_EVIDENCE = "stale-evidence"
    PIN_MISMATCH = "pin-mismatch"
    HISTORY_CONFLICT = "history-conflict"
    CLOCK_REGRESSION = "clock-regression"
    DRAWDOWN_WARNING = "drawdown-warning"
    DRAWDOWN_SUSPENSION = "drawdown-suspension"
    DAILY_LOSS_LIMIT = "daily-loss-limit"
    WEEKLY_LOSS_LIMIT = "weekly-loss-limit"
    AGGREGATE_RISK_LIMIT = "aggregate-risk-limit"
    CORRELATED_RISK_LIMIT = "correlated-risk-limit"
    CANDIDATE_RISK_LIMIT = "candidate-risk-limit"


class BreakerStatus(Enum):
    READY = "ready-fixture"
    WARNING = "warning"
    SUSPENDED = "suspended"
    UNQUALIFIED = "unqualified"


_SOFT = BreakerReason.DRAWDOWN_WARNING
_UNQUALIFIED = {BreakerReason.UNKNOWN_EVIDENCE, BreakerReason.INCONSISTENT_EVIDENCE, BreakerReason.MISSING_SESSION_ANCHOR, BreakerReason.STALE_EVIDENCE, BreakerReason.PIN_MISMATCH, BreakerReason.HISTORY_CONFLICT, BreakerReason.CLOCK_REGRESSION}


@dataclass(frozen=True, slots=True)
class BreakerMetrics:
    cashflow_adjusted_equity_aud: Decimal
    high_water_mark_aud: Decimal
    drawdown_aud: Decimal
    drawdown_pct: Decimal
    authorized_equity_aud: Decimal
    daily_start_at: datetime
    weekly_start_at: datetime
    daily_realized_pnl_aud: Decimal
    daily_unrealized_pnl_aud: Decimal
    daily_deterioration_aud: Decimal
    daily_deterioration_pct: Decimal
    weekly_deterioration_aud: Decimal
    weekly_deterioration_pct: Decimal
    aggregate_planned_risk_aud: Decimal
    correlation_max_risk_aud: Decimal


@dataclass(frozen=True, slots=True)
class BreakerState(_DigestValue):
    scope: Scope
    mandate: Mandate
    checked_at: datetime
    history_pins: tuple[str, ...] = ()
    latched_reasons: tuple[BreakerReason, ...] = ()
    reviewed_sequence: int = 0
    last_review_sha256: str | None = None

    def __post_init__(self):
        _scope(self.scope)
        _require(type(self.mandate) is Mandate, "Typed mandate required")
        _utc_field(self, "checked_at")
        _require(type(self.history_pins) is tuple and len(self.history_pins)<=MAX_ROWS, "Typed history pins required")
        for pin in self.history_pins:
            _digest(pin)
        _require(type(self.latched_reasons) is tuple and all(type(r) is BreakerReason for r in self.latched_reasons), "Typed latch reasons required")
        _require(tuple(dict.fromkeys(self.latched_reasons))==self.latched_reasons, "Duplicate latch reasons")
        _require(type(self.reviewed_sequence) is int and 0<=self.reviewed_sequence<=len(self.history_pins), "Review must bind existing history")
        _require((self.last_review_sha256 is None)==(self.reviewed_sequence==0), "Review requires exact evidence digest")
        if self.last_review_sha256 is not None:
            _digest(self.last_review_sha256)


@dataclass(frozen=True, slots=True)
class BreakerDecision:
    status: BreakerStatus
    metrics: BreakerMetrics | None
    current_reasons: tuple[BreakerReason, ...]
    paper_ready: bool
    risk_reduction_review_available: bool = True
    actionable: bool = False


@dataclass(frozen=True, slots=True)
class OwnerReviewEvidence(_DigestValue):
    schema_version: int
    scope: Scope
    review_id: str
    state_sha256: str
    history_sha256: str
    risk_sha256: str
    reviewed_at: datetime
    expires_at: datetime
    approved: bool
    evidence_sha256: str

    def __post_init__(self):
        _version(self.schema_version); _scope(self.scope); _id(self.review_id)
        for v in (self.state_sha256, self.history_sha256, self.risk_sha256, self.evidence_sha256): _digest(v)
        _utc_field(self, "reviewed_at"); _utc_field(self, "expires_at"); _flags(self.approved)
        _require(timedelta(0) < self.expires_at-self.reviewed_at <= MAX_AGE, "Bounded review expiry required")


def initial_breaker_state(scope, mandate, *, now):
    _scope(scope); _require(type(mandate) is Mandate, "Typed fixed mandate required")
    return BreakerState(scope, mandate, utc_time(now))


def _ordered(reasons):
    return tuple(reason for reason in BreakerReason if reason in reasons)


def _midnight(stamp):
    return stamp.replace(hour=0, minute=0, second=0, microsecond=0)


def _pct(amount, denominator):
    if denominator <= 0:
        raise ValueError("Nonpositive equity denominator")
    return (amount * 100 / denominator).quantize(D("0.000000000001"), rounding=ROUND_CEILING)


def _session_bounds(stamp):
    midnight = _midnight(stamp)
    return midnight, midnight-timedelta(days=midnight.weekday())


def _metrics_and_reasons(state, rows, adjusted, anchors, hwm, i, realized_prefix, unrealized_prefix, risk=None):
    last=rows[i]; value=adjusted[i]; day,week=_session_bounds(last.observed_at)
    if day not in anchors or week not in anchors:
        return None, {BreakerReason.MISSING_SESSION_ANCHOR}
    di,wi=anchors[day],anchors[week]
    def session(index, extra):
        realized=realized_prefix[i]-realized_prefix[index]
        unrealized=unrealized_prefix[i]-unrealized_prefix[index]
        base=min(rows[index].equity_aud,adjusted[index],state.mandate.capital_aud)
        # Separate realized/adverse mark loss from the new risk budget; positive mark movement does not net a realized loss.
        loss=max(ZERO,-realized + max(ZERO,-unrealized)) + extra
        if base <= 0: raise ValueError("Nonpositive session equity")
        return realized, unrealized, loss, _pct(loss,base), base
    authorized=min(last.equity_aud,value,state.mandate.capital_aud)
    if authorized <= 0 or hwm <= 0:
        return None, {BreakerReason.INCONSISTENT_EVIDENCE}
    candidate=risk.candidate_planned_risk_aud if risk else ZERO
    day_extra=(risk.day_incremental_open_risk_aud+candidate) if risk else ZERO
    week_extra=(risk.week_incremental_open_risk_aud+candidate) if risk else ZERO
    dr,du,dl,dp,db=session(di,day_extra); _,_,wl,wp,wb=session(wi,week_extra)
    draw=max(ZERO,hwm-value); dd=_pct(draw,hwm)
    aggregate=risk.open_planned_risk_aud+candidate if risk else ZERO
    correlated=max((b.open_planned_risk_aud+b.candidate_planned_risk_aud for b in risk.buckets), default=ZERO) if risk else ZERO
    reasons=set()
    if draw*100 >= hwm*10: reasons.add(BreakerReason.DRAWDOWN_SUSPENSION)
    elif draw*100 >= hwm*5: reasons.add(BreakerReason.DRAWDOWN_WARNING)
    if dl*100 >= db*2: reasons.add(BreakerReason.DAILY_LOSS_LIMIT)
    if wl*100 >= wb*5: reasons.add(BreakerReason.WEEKLY_LOSS_LIMIT)
    if aggregate*100 > authorized*3: reasons.add(BreakerReason.AGGREGATE_RISK_LIMIT)
    if correlated*100 > authorized*2: reasons.add(BreakerReason.CORRELATED_RISK_LIMIT)
    if candidate*100 > authorized*min(state.mandate.max_loss_pct,D(1)): reasons.add(BreakerReason.CANDIDATE_RISK_LIMIT)
    return BreakerMetrics(value,hwm,draw,dd,authorized,day,week,dr,du,dl,dp,wl,wp,aggregate,correlated),reasons


def _decide(state, reasons, metrics, now, pins=None):
    combined=set(state.latched_reasons) | (set(reasons)-{_SOFT})
    updated=replace(state,checked_at=max(state.checked_at,now), history_pins=state.history_pins if pins is None else pins,latched_reasons=_ordered(combined))
    if set(reasons)&_UNQUALIFIED: status=BreakerStatus.UNQUALIFIED
    elif combined: status=BreakerStatus.SUSPENDED
    elif _SOFT in reasons: status=BreakerStatus.WARNING
    else: status=BreakerStatus.READY
    return updated,BreakerDecision(status,metrics,_ordered(reasons),status is BreakerStatus.READY)


def evaluate_breakers(state, history, risk, *, expected_history_digest, expected_risk_digest, now):
    _require(type(state) is BreakerState and type(history) is EquityHistory and type(risk) is RiskBudgetEvidence, "Typed breaker state and evidence required")
    now=utc_time(now); _digest(expected_history_digest); _digest(expected_risk_digest)
    if now < state.checked_at: return _decide(state,{BreakerReason.CLOCK_REGRESSION},None,now)
    if history.sha256!=expected_history_digest or risk.sha256!=expected_risk_digest or risk.history_sha256!=history.sha256:
        return _decide(state,{BreakerReason.PIN_MISMATCH},None,now)
    rows=history.observations; last=rows[-1]; pins=tuple(o.sha256 for o in rows)
    if pins[:len(state.history_pins)]!=state.history_pins:
        return _decide(state,{BreakerReason.HISTORY_CONFLICT},None,now)
    if state.scope!=history.scope or state.scope!=risk.scope or last.sequence!=risk.observation_sequence or last.observed_at!=risk.observed_at:
        return _decide(state,{BreakerReason.INCONSISTENT_EVIDENCE},None,now)
    if not last.observed_at <= now <= last.observed_at+MAX_AGE:
        return _decide(state,{BreakerReason.STALE_EVIDENCE},None,now)
    if not history.complete or not risk.reconciled or risk.unknown_liabilities or risk.unknown_commitments or any(not o.reconciled or o.unknown_liabilities or o.unknown_commitments for o in rows):
        return _decide(state,{BreakerReason.UNKNOWN_EVIDENCE},None,now)
    if any(not b.verified for b in risk.buckets): return _decide(state,{BreakerReason.UNKNOWN_EVIDENCE},None,now)
    with localcontext() as ctx:
        ctx.prec=80; ctx.Emax=999999; ctx.Emin=-999999
        if len({b.bucket_id for b in risk.buckets})!=len(risk.buckets) or sum((b.open_planned_risk_aud for b in risk.buckets),ZERO)!=risk.open_planned_risk_aud or sum((b.candidate_planned_risk_aud for b in risk.buckets),ZERO)!=risk.candidate_planned_risk_aud or not ZERO<=risk.day_incremental_open_risk_aud<=risk.week_incremental_open_risk_aud<=risk.open_planned_risk_aud:
            return _decide(state,{BreakerReason.INCONSISTENT_EVIDENCE},None,now)
        observed=rows[0]; adjusted=[]; anchors={}; flow_ids=set(); net=ZERO; hwm=ZERO; historical=set(); metrics=None; reasons=set()
        realized_prefix=[]; unrealized_prefix=[]; realized_total=ZERO; unrealized_total=ZERO
        if observed.sequence!=1 or observed.equity_aud<=0 or observed.realized_delta_aud!=0 or observed.unrealized_delta_aud!=0 or observed.flows:
            return _decide(state,{BreakerReason.INCONSISTENT_EVIDENCE},None,now)
        try:
            for i,row in enumerate(rows):
                if row.scope!=state.scope or row.sequence!=i+1 or (i and row.observed_at<=rows[i-1].observed_at): raise ValueError("Broken history")
                delta=ZERO
                for f in row.flows:
                    if not i or f.scope!=state.scope or f.flow_id in flow_ids or not rows[i-1].observed_at<f.observed_at<=row.observed_at: raise ValueError("Invalid flow")
                    if len(flow_ids)>=MAX_ROWS: raise ValueError("Flow limit")
                    flow_ids.add(f.flow_id); delta += f.amount_aud if f.direction is CashFlowDirection.DEPOSIT else -f.amount_aud
                if i and row.equity_aud!=rows[i-1].equity_aud+delta+row.realized_delta_aud+row.unrealized_delta_aud: raise ValueError("Equity does not reconcile")
                net+=delta; value=row.equity_aud-net; adjusted.append(value); hwm=max(hwm,value)
                realized_total+=row.realized_delta_aud; unrealized_total+=row.unrealized_delta_aud
                realized_prefix.append(realized_total); unrealized_prefix.append(unrealized_total)
                if i and _midnight(row.observed_at)-_midnight(rows[i-1].observed_at)>timedelta(days=1):
                    return _decide(state,{BreakerReason.MISSING_SESSION_ANCHOR},None,now)
                if row.observed_at==_midnight(row.observed_at):
                    # The observation at a new UTC boundary closes the previous
                    # period before it opens the new one. Do not drop that delta.
                    if i and row.sequence>state.reviewed_sequence:
                        previous_day,previous_week=_session_bounds(rows[i-1].observed_at)
                        new_day,new_week=_session_bounds(row.observed_at)
                        for old_start,new_start,limit,reason in (
                            (previous_day,new_day,2,BreakerReason.DAILY_LOSS_LIMIT),
                            (previous_week,new_week,5,BreakerReason.WEEKLY_LOSS_LIMIT)):
                            if old_start==new_start: continue
                            if old_start not in anchors:
                                return _decide(state,{BreakerReason.MISSING_SESSION_ANCHOR},None,now)
                            index=anchors[old_start]
                            realized=realized_prefix[i]-realized_prefix[index]
                            unrealized=unrealized_prefix[i]-unrealized_prefix[index]
                            denominator=min(rows[index].equity_aud,adjusted[index],state.mandate.capital_aud)
                            if denominator<=0: raise ValueError("Nonpositive closing period equity")
                            if max(ZERO,-realized + max(ZERO,-unrealized))*100>=denominator*limit:
                                historical.add(reason)
                    anchors[row.observed_at]=i
                metrics,reasons=_metrics_and_reasons(state,rows,adjusted,anchors,hwm,i,realized_prefix,unrealized_prefix,risk if i==len(rows)-1 else None)
                if reasons&_UNQUALIFIED: return _decide(state,reasons,None,now)
                if row.sequence>state.reviewed_sequence and i<len(rows)-1: historical.update(reasons-{_SOFT})
        except (ValueError, ArithmeticError):
            return _decide(state,{BreakerReason.INCONSISTENT_EVIDENCE},None,now)
        latched=replace(state,latched_reasons=_ordered(set(state.latched_reasons)|historical))
        return _decide(latched,reasons,metrics,now,pins)


def review_breakers(state, review, history, risk, *, expected_history_digest, expected_risk_digest, now):
    now=utc_time(now)
    _require(type(review) is OwnerReviewEvidence and review.scope==state.scope and review.state_sha256==state.sha256 and review.history_sha256==expected_history_digest and review.risk_sha256==expected_risk_digest and max(state.checked_at,history.observations[-1].observed_at)<=review.reviewed_at<=now<review.expires_at and review.sha256!=state.last_review_sha256, "Current exact fixture review required")
    updated,decision=evaluate_breakers(state,history,risk,expected_history_digest=expected_history_digest,expected_risk_digest=expected_risk_digest,now=now)
    if not review.approved or decision.current_reasons or decision.metrics is None:
        return updated,decision
    cleared=replace(updated,latched_reasons=(),reviewed_sequence=history.observations[-1].sequence,last_review_sha256=review.sha256)
    return cleared,BreakerDecision(BreakerStatus.READY,decision.metrics,(),True)


class DisciplineStatus(Enum):
    CLEAR = "clear-fixture"
    COOLDOWN = "cooldown"
    REVIEW_REQUIRED = "review-required"
    UNQUALIFIED = "unqualified"


@dataclass(frozen=True, slots=True)
class DisciplinePolicy(_DigestValue):
    scope: Scope
    consecutive_loss_limit: int
    cooldown_seconds: int

    def __post_init__(self):
        _scope(self.scope)
        _require(type(self.consecutive_loss_limit) is int
                 and 1 <= self.consecutive_loss_limit <= 20,
                 "Bounded consecutive loss threshold required")
        _require(type(self.cooldown_seconds) is int
                 and 1 <= self.cooldown_seconds <= 86400,
                 "Bounded cooldown required")


@dataclass(frozen=True, slots=True)
class ClosedTradeEvidence(_DigestValue):
    scope: Scope
    sequence: int
    trade_id: str
    closed_at: datetime
    observed_at: datetime
    net_pnl_aud: Decimal
    reconciled: bool
    evidence_sha256: str

    def __post_init__(self):
        _scope(self.scope)
        _seq(self.sequence)
        _id(self.trade_id)
        _utc_field(self, "closed_at")
        _utc_field(self, "observed_at")
        _require(self.closed_at <= self.observed_at, "Close cannot follow observation")
        _amount(self.net_pnl_aud, signed=True)
        _flags(self.reconciled)
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class DisciplineHistory(_DigestValue):
    scope: Scope
    trades: tuple[ClosedTradeEvidence, ...]
    as_of: datetime
    complete: bool
    evidence_sha256: str

    def __post_init__(self):
        _scope(self.scope)
        _require(type(self.trades) is tuple and len(self.trades) <= MAX_ROWS
                 and all(type(row) is ClosedTradeEvidence for row in self.trades),
                 "Bounded exact closed-trade history required")
        _utc_field(self, "as_of")
        _flags(self.complete)
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class DisciplineReview(_DigestValue):
    scope: Scope
    review_id: str
    policy_sha256: str
    history_sha256: str
    reviewed_at: datetime
    expires_at: datetime
    approved: bool
    evidence_sha256: str

    def __post_init__(self):
        _scope(self.scope)
        _id(self.review_id)
        _digest(self.policy_sha256)
        _digest(self.history_sha256)
        _utc_field(self, "reviewed_at")
        _utc_field(self, "expires_at")
        _require(timedelta(0) < self.expires_at - self.reviewed_at <= MAX_AGE,
                 "Review requires a bounded expiry")
        _flags(self.approved)
        _digest(self.evidence_sha256)


@dataclass(frozen=True, slots=True)
class DisciplineResult(_DigestValue):
    status: DisciplineStatus
    consecutive_losses: int | None
    cooldown_until: datetime | None
    policy_sha256: str
    history_sha256: str
    evaluated_at: datetime
    review_sha256: str | None

    def __post_init__(self):
        if type(self.status) is not DisciplineStatus:
            raise TypeError("Typed discipline status required")
        _digest(self.policy_sha256)
        _digest(self.history_sha256)
        if self.status is DisciplineStatus.UNQUALIFIED:
            _require(self.consecutive_losses is None and self.cooldown_until is None,
                     "Unqualified evidence cannot publish verified metrics")
        else:
            _require(type(self.consecutive_losses) is int
                     and 0 <= self.consecutive_losses <= MAX_ROWS,
                     "Exact consecutive loss count required")
        if self.cooldown_until is not None:
            _utc_field(self, "cooldown_until")
        elif self.status in (DisciplineStatus.COOLDOWN, DisciplineStatus.REVIEW_REQUIRED):
            raise ValueError("A latched result requires a cooldown deadline")
        _utc_field(self, "evaluated_at")
        reviewed_clear = self.status is DisciplineStatus.CLEAR and self.cooldown_until is not None
        _require((self.review_sha256 is not None) == reviewed_clear,
                 "Only a reviewed clear latch may carry accepted review evidence")
        if reviewed_clear:
            _digest(self.review_sha256)
            _require(self.evaluated_at >= self.cooldown_until, "Review cannot clear active cooldown")
        if self.status is DisciplineStatus.COOLDOWN:
            _require(self.evaluated_at < self.cooldown_until, "Cooldown must still be active")
        if self.status is DisciplineStatus.REVIEW_REQUIRED:
            _require(self.evaluated_at >= self.cooldown_until, "Review follows cooldown expiry")

    @property
    def new_entry_review_available(self):
        return self.status is DisciplineStatus.CLEAR

    @property
    def risk_reduction_review_available(self):
        # The independent protective path must separately validate reductions.
        return True

    @property
    def actionable(self):
        return False


def evaluate_loss_discipline(policy, history, *, expected_policy_digest,
                             expected_history_digest, now, review=None):
    """Recompute a synthetic loss-sequence latch; never authorize exposure.

    The independently supplied pins attest to the fixture inputs only. A gain
    does not clear an already triggered latch, and expiry alone is insufficient.
    Evidence of a reviewed, current history must match the exact policy.
    """
    if type(policy) is not DisciplinePolicy or type(history) is not DisciplineHistory:
        raise TypeError("Exact discipline policy and history required")
    if review is not None and type(review) is not DisciplineReview:
        raise TypeError("Typed independent review evidence required")
    _digest(expected_policy_digest)
    _digest(expected_history_digest)
    now = utc_time(now)
    policy_digest = policy.sha256
    history_digest = history.sha256

    def result(status, consecutive=None, cooldown=None, review_digest=None):
        return DisciplineResult(status, consecutive, cooldown, policy_digest, history_digest,
                                now, review_digest)

    if (policy_digest != expected_policy_digest or history_digest != expected_history_digest
            or history.scope != policy.scope or not history.complete
            or not timedelta(0) <= now - history.as_of <= MAX_AGE):
        return result(DisciplineStatus.UNQUALIFIED)
    previous_close = previous_observation = None
    seen_ids = set()
    seen_evidence = set()
    consecutive = 0
    cooldown = None
    for sequence, trade in enumerate(history.trades, start=1):
        if (trade.sequence != sequence or trade.scope != history.scope or not trade.reconciled
                or trade.trade_id in seen_ids or trade.evidence_sha256 in seen_evidence
                or trade.observed_at > history.as_of
                or (previous_close is not None and trade.closed_at <= previous_close)
                or (previous_observation is not None and trade.observed_at <= previous_observation)):
            return result(DisciplineStatus.UNQUALIFIED)
        previous_close, previous_observation = trade.closed_at, trade.observed_at
        seen_ids.add(trade.trade_id)
        seen_evidence.add(trade.evidence_sha256)
        consecutive = consecutive + 1 if trade.net_pnl_aud < ZERO else 0
        if consecutive >= policy.consecutive_loss_limit:
            try:
                cooldown = trade.observed_at + timedelta(seconds=policy.cooldown_seconds)
            except OverflowError:
                return result(DisciplineStatus.UNQUALIFIED)
    if cooldown is None:
        return result(DisciplineStatus.CLEAR, consecutive)
    if now < cooldown:
        return result(DisciplineStatus.COOLDOWN, consecutive, cooldown)
    if (review is not None and review.approved and review.scope == policy.scope
            and review.policy_sha256 == policy_digest and review.history_sha256 == history_digest
            and max(cooldown, history.as_of) <= review.reviewed_at <= now < review.expires_at):
        return result(DisciplineStatus.CLEAR, consecutive, cooldown, review.sha256)
    return result(DisciplineStatus.REVIEW_REQUIRED, consecutive, cooldown)

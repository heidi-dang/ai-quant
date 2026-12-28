"""Pure scope-bound synthetic adaptation routing; no execution or model changes.

Recompute existing drift and regime assessments from typed fixture inputs.
Compatible labels and healthy mature evidence may route a research review, not
a new strategy, automatic retrain, risk change or a qualified market claim.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Scope, utc_time
from ai_quant.market_data import SyntheticStream, TradeReplay
from ai_quant.paper_bars import BarSeries
from ai_quant.research_drift import (
    DriftPlan, DriftReason, DriftStatus, DriftWindow, assess_drift,
)
from ai_quant.research_indicators import IndicatorConfig
from ai_quant.research_regimes import (
    Regime, RegimeConfig, RegimeError, classify_regime,
)
from ai_quant.source_policy import RightsRecord
from ai_quant.strategy_contract import StrategySpec


_SHA = re.compile(r"[0-9a-f]{64}")
_REGION = re.compile(r"[A-Z]{2}")
_MAX_SUPPORT = 4096
_MAX_REGIME_BARS = 100_000


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


class AdaptationStatus(Enum):
    ABSTAIN = "abstain"
    SUSPENDED = "suspend-affected-synthetic-scope"
    RESEARCH_REVIEW = "research-review-only"


class AdaptationReason(Enum):
    PIN_MISMATCH = "plan-or-evidence-pin-mismatch"
    CONTEXT_MISMATCH = "scope-identity-or-window-mismatch"
    CUTOFF = "review-cutoff-outside-declared-observation-age"
    STRATEGY_EXPIRED = "strategy-fixture-expired"
    DRIFT_UNQUALIFIED = "drift-evidence-unqualified"
    DRIFT_SEVERE = "verified-severe-drift"
    MATURE_SUPPORT = "insufficient-mature-outcomes"
    REGIME_UNQUALIFIED = "regime-evidence-unqualified"
    REGIME_INCOMPATIBLE = "regime-incompatible-with-declared-strategy"


@dataclass(frozen=True, slots=True)
class AdaptationPlan:
    """Predeclared strategy/regime compatibility for one synthetic rights region.

    The strategy reference dataset is checked against the drift reference
    window at evaluation. Model identity is the exact declared drift model
    hash, not independent model-registry or rights qualification. The exact
    bar interval is fixed before current observations; a different aggregation
    requires its own independently predeclared plan, not a new receipt pin.
    """

    region: str
    strategy: StrategySpec
    drift_plan: DriftPlan
    indicator_config: IndicatorConfig
    regime_config: RegimeConfig
    compatible_regimes: frozenset[Regime]
    min_mature_support: int
    registered_at: datetime
    bar_interval: timedelta

    def __post_init__(self) -> None:
        if (type(self.strategy) is not StrategySpec or type(self.drift_plan) is not DriftPlan
                or type(self.indicator_config) is not IndicatorConfig
                or type(self.regime_config) is not RegimeConfig):
            raise TypeError("Typed synthetic adaptation specifications required")
        if (type(self.region) is not str or _REGION.fullmatch(self.region) is None
                or any(row.scope.jurisdiction != self.region for row in self.drift_plan.rights_requests)):
            raise ValueError("Adaptation region must match exact synthetic rights scope")
        stream = self.drift_plan.stream
        if (self.strategy.scope != self.drift_plan.scope
                or self.strategy.venue != "fixture-"+stream.venue
                or f"{self.strategy.base}/{self.strategy.quote}" != stream.instrument):
            raise ValueError("Strategy, stream and drift scope must agree")
        if (type(self.compatible_regimes) is not frozenset or not self.compatible_regimes
                or any(type(label) is not Regime or label is Regime.ABSTAIN
                       for label in self.compatible_regimes)):
            raise ValueError("Explicit immutable compatible regime labels required")
        if (type(self.min_mature_support) is not int or
                not self.drift_plan.min_mature_support <= self.min_mature_support <= _MAX_SUPPORT):
            raise ValueError("Adaptation mature support cannot relax the drift requirement")
        if type(self.bar_interval) is not timedelta or not (
            timedelta(0) < self.bar_interval <= timedelta(days=31)
        ):
            raise ValueError("Explicit positive bounded regime bar interval required")
        duration = self.drift_plan.current_end - self.drift_plan.current_start
        if duration % self.bar_interval or duration // self.bar_interval > _MAX_REGIME_BARS:
            raise ValueError("Current window must contain a bounded number of complete regime bars")
        registered = utc_time(self.registered_at)
        if not (self.drift_plan.registered_at <= registered < self.drift_plan.current_start
                and self.strategy.registered_at <= registered < self.strategy.expires_at):
            raise ValueError("Adaptation compatibility must be registered before current observations")
        object.__setattr__(self, "registered_at", registered)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema":"synthetic-adaptation-plan-v2","region":self.region,
            "strategy_sha256":self.strategy.sha256,"drift_plan_sha256":self.drift_plan.sha256,
            "indicator_config_sha256":self.indicator_config.sha256,
            "regime_config_sha256":self.regime_config.sha256,
            "compatible_regimes":sorted(label.value for label in self.compatible_regimes),
            "min_mature_support":self.min_mature_support,"registered_at":self.registered_at,
            "bar_interval_us":self.bar_interval//timedelta(microseconds=1),
        })


@dataclass(frozen=True, slots=True)
class AdaptationReview:
    status: AdaptationStatus
    reasons: tuple[AdaptationReason, ...]
    region: str
    scope: Scope
    stream: SyntheticStream
    model_sha256: str
    strategy_sha256: str
    plan_sha256: str
    reference_sha256: str
    current_sha256: str
    expected_plan_sha256: str
    expected_current_sha256: str
    expected_drift_sha256: str
    expected_regime_sha256: str | None
    drift_sha256: str | None
    regime_sha256: str | None
    regime: Regime | None
    drift_reasons: tuple[DriftReason, ...]
    reference_mature_count: int
    current_mature_count: int
    checked_at: datetime

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def retraining_authorized(self) -> bool:
        return False

    @property
    def risk_expanded(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema":"synthetic-adaptation-review-v1","status":self.status.value,
            "reasons":[reason.value for reason in self.reasons],"region":self.region,
            "scope":[self.scope.sleeve,self.scope.environment.value],
            "stream":[self.stream.dataset_id,self.stream.venue,self.stream.instrument],
            "model_sha256":self.model_sha256,"strategy_sha256":self.strategy_sha256,
            "plan_sha256":self.plan_sha256,"reference_sha256":self.reference_sha256,
            "current_sha256":self.current_sha256,"expected_plan_sha256":self.expected_plan_sha256,
            "expected_current_sha256":self.expected_current_sha256,
            "expected_drift_sha256":self.expected_drift_sha256,
            "expected_regime_sha256":self.expected_regime_sha256,
            "drift_sha256":self.drift_sha256,"regime_sha256":self.regime_sha256,
            "regime":None if self.regime is None else self.regime.value,
            "drift_reasons":[reason.value for reason in self.drift_reasons],
            "reference_mature_count":self.reference_mature_count,
            "current_mature_count":self.current_mature_count,"checked_at":self.checked_at,
            "model_promoted":False,"retraining_authorized":False,
            "risk_expanded":False,"execution_authorized":False,
        })


def route_adaptation(*, plan: AdaptationPlan, reference: DriftWindow, current: DriftWindow,
                     current_rights: tuple[RightsRecord, ...], series: BarSeries | None,
                     replay: TradeReplay | None, expected_plan_sha256: str,
                     expected_current_sha256: str, expected_drift_sha256: str,
                     expected_regime_sha256: str | None, now: datetime) -> AdaptationReview:
    """Reproduce local evidence and route only a scoped research review.

    Severe, independently pinned drift is sufficient to suspend the affected
    identity even when regime evidence is unavailable or incompatible. No
    label from another scope or an invalid drift pin is accepted as evidence.
    """
    if type(plan) is not AdaptationPlan or type(reference) is not DriftWindow or type(current) is not DriftWindow:
        raise TypeError("Explicit adaptation plan and drift windows required")
    for pin in (expected_plan_sha256,expected_current_sha256,expected_drift_sha256):
        _digest(pin)
    if expected_regime_sha256 is not None:
        _digest(expected_regime_sha256)
    checked = utc_time(now)
    drift_plan = plan.drift_plan
    plan_pin, reference_pin, current_pin = plan.sha256,reference.sha256,current.sha256
    reasons = []
    drift = regime_receipt = None

    def finish(status):
        return AdaptationReview(status,tuple(reasons),plan.region,drift_plan.scope,drift_plan.stream,
            drift_plan.model_sha256,plan.strategy.sha256,plan_pin,reference_pin,current_pin,
            expected_plan_sha256,expected_current_sha256,expected_drift_sha256,expected_regime_sha256,
            None if drift is None else drift.evidence_sha256,
            None if regime_receipt is None else regime_receipt.provenance_sha256,
            None if regime_receipt is None else regime_receipt.regime,
            () if drift is None else drift.reasons,
            0 if drift is None else drift.reference_mature_count,
            0 if drift is None else drift.current_mature_count,checked)

    if plan_pin != expected_plan_sha256 or current_pin != expected_current_sha256:
        reasons.append(AdaptationReason.PIN_MISMATCH)
    if (reference.dataset_sha256 != plan.strategy.dataset_sha256 or
            reference_pin != drift_plan.reference_sha256 or
            (current.scope,current.stream,current.model_sha256,current.feature_schema_sha256) !=
            (drift_plan.scope,drift_plan.stream,drift_plan.model_sha256,drift_plan.feature_schema_sha256) or
            (current.start,current.end) != (drift_plan.current_start,drift_plan.current_end)):
        reasons.append(AdaptationReason.CONTEXT_MISMATCH)
    if not timedelta(0) <= checked-current.cutoff <= drift_plan.max_observation_age:
        reasons.append(AdaptationReason.CUTOFF)
    if reasons:
        return finish(AdaptationStatus.ABSTAIN)
    if checked >= plan.strategy.expires_at:
        reasons.append(AdaptationReason.STRATEGY_EXPIRED)

    computed_drift = assess_drift(plan=drift_plan,reference=reference,current=current,
        current_rights=current_rights,expected_plan_sha256=drift_plan.sha256,
        expected_current_sha256=current_pin,now=checked)
    if computed_drift.evidence_sha256 != expected_drift_sha256:
        reasons.append(AdaptationReason.PIN_MISMATCH)
        return finish(AdaptationStatus.ABSTAIN)
    drift = computed_drift
    if drift.status is DriftStatus.SUSPENDED:
        reasons.append(AdaptationReason.DRIFT_SEVERE)
    elif drift.status is DriftStatus.ABSTAIN:
        reasons.append(AdaptationReason.DRIFT_UNQUALIFIED)
    if min(drift.reference_mature_count,drift.current_mature_count)<plan.min_mature_support:
        reasons.append(AdaptationReason.MATURE_SUPPORT)

    if (type(series) is not BarSeries or type(replay) is not TradeReplay
            or (series.stream,series.start,series.end)!=(drift_plan.stream,current.start,current.end)
            or type(series.interval) is not timedelta or series.interval != plan.bar_interval
            or series.as_of > current.cutoff or replay.stream != drift_plan.stream):
        reasons.append(AdaptationReason.REGIME_UNQUALIFIED)
    else:
        try:
            computed_regime = classify_regime(series,replay,plan.indicator_config,
                                              plan.regime_config,decision_at=checked)
        except RegimeError:
            reasons.append(AdaptationReason.REGIME_UNQUALIFIED)
        else:
            if computed_regime.provenance_sha256 != expected_regime_sha256:
                reasons.append(AdaptationReason.PIN_MISMATCH)
            else:
                regime_receipt = computed_regime
                if regime_receipt.regime is Regime.ABSTAIN:
                    reasons.append(AdaptationReason.REGIME_UNQUALIFIED)
                elif regime_receipt.regime not in plan.compatible_regimes:
                    reasons.append(AdaptationReason.REGIME_INCOMPATIBLE)

    if drift.status is DriftStatus.SUSPENDED:
        return finish(AdaptationStatus.SUSPENDED)
    return finish(AdaptationStatus.ABSTAIN if reasons else AdaptationStatus.RESEARCH_REVIEW)

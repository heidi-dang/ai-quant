"""Deterministic synthetic regime labels and two-window stability evidence."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time, validate_decimal
from ai_quant.market_data import SyntheticStream, TradeReplay
from ai_quant.paper_bars import BarSeries
from ai_quant.research_indicators import (
    IndicatorConfig, IndicatorError, IndicatorReceipt, compute_indicators,
)


class RegimeError(ValueError):
    """A declared synthetic regime comparison cannot be reproduced."""


class Regime(Enum):
    TREND_UP = "trend-up"
    TREND_DOWN = "trend-down"
    RANGE = "range"
    HIGH_VOLATILITY = "high-relative-range"
    ABSTAIN = "abstain"


class RegimeConfidence(Enum):
    """Evidence category, not a numerical probability or market forecast."""

    SYNTHETIC_RULE_EVIDENCE = "synthetic-rule-evidence"
    INSUFFICIENT_EVIDENCE = "insufficient-evidence"


@dataclass(frozen=True, slots=True)
class RegimeConfig:
    trend_threshold: Decimal
    volatility_threshold: Decimal

    def __post_init__(self) -> None:
        for value in (self.trend_threshold, self.volatility_threshold):
            validate_decimal(value, positive=True)
            if value > 1:
                raise ValueError("Threshold must be a positive relative fraction at most one")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-regime-config-v1",
            "trend_threshold": self.trend_threshold,
            "volatility_threshold": self.volatility_threshold,
            "priority": ["high-relative-range", "trend-up", "trend-down", "range"],
            "boundary": "inclusive-at-reported-indicator-precision",
        })


@dataclass(frozen=True, slots=True)
class RegimeReceipt:
    regime: Regime
    confidence: RegimeConfidence
    config_sha256: str
    indicators: IndicatorReceipt
    provenance_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def classify_regime(
    series: BarSeries,
    replay: TradeReplay,
    indicator_config: IndicatorConfig,
    regime_config: RegimeConfig,
    *,
    decision_at: datetime,
) -> RegimeReceipt:
    """Label closed synthetic history using fixed, predeclared thresholds.

    Elevated mean true range relative to last close takes priority over
    relative fast/slow SMA spread. Threshold comparisons operate on the
    explicitly rounded reported indicators, including exact equality.
    Missing/stale/insufficient evidence abstains. This conveys only whether
    a deterministic rule can be evaluated, not a prediction or confidence
    probability about future price, returns, or model suitability.
    """
    if type(regime_config) is not RegimeConfig:
        raise RegimeError("Explicit regime configuration required")
    try:
        indicators = compute_indicators(
            series, replay, indicator_config, decision_at=decision_at
        )
    except IndicatorError as error:
        raise RegimeError("Causal indicator evidence failed verification") from error
    values = indicators.values
    if values is None:
        regime = Regime.ABSTAIN
        confidence = RegimeConfidence.INSUFFICIENT_EVIDENCE
    else:
        confidence = RegimeConfidence.SYNTHETIC_RULE_EVIDENCE
        if values.relative_true_range >= regime_config.volatility_threshold:
            regime = Regime.HIGH_VOLATILITY
        elif values.relative_sma_spread >= regime_config.trend_threshold:
            regime = Regime.TREND_UP
        elif values.relative_sma_spread <= regime_config.trend_threshold.copy_negate():
            regime = Regime.TREND_DOWN
        else:
            regime = Regime.RANGE
    digest = canonical_hash({
        "schema": "synthetic-regime-receipt-v1",
        "config_sha256": regime_config.sha256,
        "indicator_sha256": indicators.provenance_sha256,
        "regime": regime.value,
        "confidence": confidence.value,
    })
    return RegimeReceipt(regime, confidence, regime_config.sha256, indicators, digest)


@dataclass(frozen=True, slots=True)
class StabilityPlan:
    """Declared disjoint calibration and later holdout windows for fixed rules.

    Registration is a fixture assertion, not independently locked precommitment.
    No fitting is done on either window.
    """

    stream: SyntheticStream
    indicator_config: IndicatorConfig
    regime_config: RegimeConfig
    interval: timedelta
    calibration_start: datetime
    calibration_end: datetime
    calibration_decision_at: datetime
    registered_at: datetime
    holdout_start: datetime
    holdout_end: datetime
    holdout_decision_at: datetime

    def __post_init__(self) -> None:
        if (type(self.stream) is not SyntheticStream
                or type(self.indicator_config) is not IndicatorConfig
                or type(self.regime_config) is not RegimeConfig):
            raise TypeError("Explicit synthetic scope and configurations required")
        if type(self.interval) is not timedelta or not (
            timedelta(0) < self.interval <= timedelta(days=31)
        ):
            raise ValueError("Explicit positive bounded interval required")
        for field in (
            "calibration_start", "calibration_end", "calibration_decision_at", "registered_at",
            "holdout_start", "holdout_end", "holdout_decision_at",
        ):
            object.__setattr__(self, field, utc_time(getattr(self, field)))
        if not (
            self.calibration_start < self.calibration_end <= self.calibration_decision_at
            <= self.registered_at < self.holdout_start < self.holdout_end
            <= self.holdout_decision_at
        ):
            raise ValueError("Calibration and holdout must be disjoint and predeclared")
        if ((self.calibration_end - self.calibration_start) % self.interval
                or (self.holdout_end - self.holdout_start) % self.interval):
            raise ValueError("Both windows require complete intervals")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-regime-stability-plan-v1",
            "stream": [self.stream.dataset_id, self.stream.venue, self.stream.instrument],
            "indicator_config_sha256": self.indicator_config.sha256,
            "regime_config_sha256": self.regime_config.sha256,
            "interval_us": self.interval // timedelta(microseconds=1),
            "calibration": [self.calibration_start, self.calibration_end,
                            self.calibration_decision_at],
            "registered_at": self.registered_at,
            "holdout": [self.holdout_start, self.holdout_end, self.holdout_decision_at],
        })


class StabilityStatus(Enum):
    SAME_LABEL = "same-synthetic-label"
    CHANGED_LABEL = "changed-synthetic-label"
    ABSTAIN = "abstain-insufficient-window-evidence"


@dataclass(frozen=True, slots=True)
class StabilityReceipt:
    status: StabilityStatus
    plan_sha256: str
    calibration: RegimeReceipt
    holdout: RegimeReceipt
    provenance_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def assess_stability(
    calibration_series: BarSeries,
    calibration_replay: TradeReplay,
    holdout_series: BarSeries,
    holdout_replay: TradeReplay,
    plan: StabilityPlan,
    *,
    expected_plan_sha256: str,
) -> StabilityReceipt:
    """Compare one predeclared pair of nonoverlapping synthetic windows.

    The same rule and indicator configuration is reused without tuning. Both
    inputs must independently reproduce; even their replay source sequences
    and full observation spans may not overlap. This records label agreement
    or change, not whether a label is correct, future predictive performance,
    statistical stability across regimes, or real-world qualification.
    """
    if type(plan) is not StabilityPlan:
        raise RegimeError("Explicit synthetic stability plan required")
    if (type(expected_plan_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", expected_plan_sha256) is None
            or not hmac.compare_digest(plan.sha256, expected_plan_sha256)):
        raise RegimeError("Predeclared stability plan digest mismatch")
    for series, start, end in (
        (calibration_series, plan.calibration_start, plan.calibration_end),
        (holdout_series, plan.holdout_start, plan.holdout_end),
    ):
        if (type(series) is not BarSeries or series.stream != plan.stream
                or series.start != start or series.end != end or series.interval != plan.interval):
            raise RegimeError("Bar window does not match the predeclared scope")
    calibration = classify_regime(
        calibration_series, calibration_replay, plan.indicator_config, plan.regime_config,
        decision_at=plan.calibration_decision_at,
    )
    holdout = classify_regime(
        holdout_series, holdout_replay, plan.indicator_config, plan.regime_config,
        decision_at=plan.holdout_decision_at,
    )
    if (
        calibration_replay.trades[-1].sequence >= holdout_replay.trades[0].sequence
        or calibration_replay.as_of >= holdout_replay.trades[0].source_at
        or plan.registered_at >= holdout_replay.trades[0].source_at
    ):
        raise RegimeError("Holdout replay overlaps prior evidence or registration")
    if Regime.ABSTAIN in (calibration.regime, holdout.regime):
        status = StabilityStatus.ABSTAIN
    elif calibration.regime is holdout.regime:
        status = StabilityStatus.SAME_LABEL
    else:
        status = StabilityStatus.CHANGED_LABEL
    digest = canonical_hash({
        "schema": "synthetic-regime-stability-receipt-v1",
        "plan_sha256": plan.sha256,
        "status": status.value,
        "calibration_sha256": calibration.provenance_sha256,
        "holdout_sha256": holdout.provenance_sha256,
    })
    return StabilityReceipt(status, plan.sha256, calibration, holdout, digest)

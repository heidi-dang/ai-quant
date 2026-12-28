"""Causal indicator receipts over invented closed OHLCV bars."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time
from ai_quant.market_data import TradeReplay
from ai_quant.paper_bars import BarSeries, MissingBar, PaperBar, aggregate_bars


_MAX_HISTORY = 1024
_PRICE_PLACES = 8
_RATIO_PLACES = 12


class IndicatorError(ValueError):
    """The declared synthetic input or cutoff cannot be reproduced."""


class IndicatorStatus(Enum):
    COMPLETE = "complete-synthetic-indicators"
    INSUFFICIENT = "abstain-insufficient-history"
    MISSING = "abstain-missing-bar"
    STALE = "abstain-stale-bar"


def _rounded(value: Fraction, places: int) -> Decimal:
    """Exact rational half-even rounding, independent of Decimal context."""
    magnitude = abs(value.numerator) * 10**places
    units, remainder = divmod(magnitude, value.denominator)
    if 2 * remainder > value.denominator or (
        2 * remainder == value.denominator and units % 2
    ):
        units += 1
    return Decimal((int(value < 0 and units != 0),
                    tuple(int(digit) for digit in str(units)), -places))


@dataclass(frozen=True, slots=True)
class IndicatorConfig:
    fast_period: int
    slow_period: int
    history_bars: int
    max_bar_age: timedelta

    def __post_init__(self) -> None:
        if any(type(value) is not int for value in (
            self.fast_period, self.slow_period, self.history_bars
        )) or not 1 <= self.fast_period < self.slow_period < self.history_bars <= _MAX_HISTORY:
            raise ValueError("Require bounded fast < slow < history for prior-close range")
        if type(self.max_bar_age) is not timedelta or not (
            timedelta(0) < self.max_bar_age <= timedelta(days=31)
        ):
            raise ValueError("Explicit positive bounded bar freshness is required")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-indicator-config-v1",
            "fast": self.fast_period, "slow": self.slow_period, "history": self.history_bars,
            "max_bar_age_us": self.max_bar_age // timedelta(microseconds=1),
            "price_places": _PRICE_PLACES, "ratio_places": _RATIO_PLACES,
            "rounding": "half-even", "ema_seed": "first-slow-period-sma",
            "ema_update": "rounded-at-each-update", "range": "simple-mean-true-range",
        })


@dataclass(frozen=True, slots=True)
class IndicatorValues:
    latest_close: Decimal
    fast_sma: Decimal
    slow_sma: Decimal
    slow_ema: Decimal
    mean_true_range: Decimal
    mean_base_volume: Decimal
    relative_true_range: Decimal
    relative_sma_spread: Decimal

    def payload(self) -> dict[str, str]:
        # Ratios may be signed or have more precision than financial inputs.
        return {field: format(getattr(self, field), "f") for field in (
            "latest_close", "fast_sma", "slow_sma", "slow_ema", "mean_true_range",
            "mean_base_volume", "relative_true_range", "relative_sma_spread",
        )}


@dataclass(frozen=True, slots=True)
class IndicatorReceipt:
    status: IndicatorStatus
    config_sha256: str
    bar_series_sha256: str
    decision_at: datetime
    observed_at: datetime
    history_start: datetime | None
    history_end: datetime
    available_bars: int
    used_bars: int
    values: IndicatorValues | None
    provenance_sha256: str


def _calculate(bars: tuple[PaperBar, ...], config: IndicatorConfig) -> IndicatorValues:
    closes = tuple(Fraction(bar.close) for bar in bars)
    slow, fast = config.slow_period, config.fast_period
    fast_sma = sum(closes[-fast:]) / fast
    slow_sma = sum(closes[-slow:]) / slow
    ema = _rounded(sum(closes[:slow]) / slow, _PRICE_PLACES)
    alpha = Fraction(2, slow + 1)
    for close in closes[slow:]:
        ema = _rounded(alpha * close + (1 - alpha) * Fraction(ema), _PRICE_PLACES)
    ranges = []
    for index in range(len(bars) - slow, len(bars)):
        high, low = Fraction(bars[index].high), Fraction(bars[index].low)
        previous = closes[index - 1]
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    mean_range = sum(ranges) / slow
    mean_volume = sum(Fraction(bar.volume) for bar in bars[-slow:]) / slow
    return IndicatorValues(
        _rounded(closes[-1], _PRICE_PLACES), _rounded(fast_sma, _PRICE_PLACES),
        _rounded(slow_sma, _PRICE_PLACES), ema, _rounded(mean_range, _PRICE_PLACES),
        _rounded(mean_volume, _PRICE_PLACES),
        _rounded(mean_range / closes[-1], _RATIO_PLACES),
        _rounded((fast_sma - slow_sma) / slow_sma, _RATIO_PLACES),
    )


def compute_indicators(
    series: BarSeries,
    replay: TradeReplay,
    config: IndicatorConfig,
    *,
    decision_at: datetime,
) -> IndicatorReceipt:
    """Use exactly the declared trailing closed history at a decision cutoff.

    Rebuild the bar receipt from the upstream replay rather than trusting
    detached values. The whole series is available only at its observed
    cutoff; earlier decisions must supply their own verified prefix replay.
    No unfinished bar, witness price after the window, or later data used
    as input. Abstain for stale, missing, or insufficient trailing evidence.
    The EMA seed and per-step rounding are part of the explicit config hash;
    ratios use unrounded rational means and round only their reported result.
    """
    if type(series) is not BarSeries or type(replay) is not TradeReplay:
        raise IndicatorError("Explicit synthetic bar series and replay required")
    if type(config) is not IndicatorConfig:
        raise IndicatorError("Explicit indicator configuration required")
    decision = utc_time(decision_at)
    try:
        verified = aggregate_bars(
            replay, start=series.start, end=series.end, interval=series.interval
        )
    except (TypeError, ValueError) as error:
        raise IndicatorError("Bar evidence cannot be independently reproduced") from error
    if series != verified:
        raise IndicatorError("Bar receipt does not match the verified replay")
    if decision < verified.as_of:
        raise IndicatorError("Bar evidence was not yet available at the decision cutoff")

    selected = verified.bars[-config.history_bars:]
    status, values = IndicatorStatus.COMPLETE, None
    if decision - verified.end > config.max_bar_age:
        status = IndicatorStatus.STALE
    elif len(selected) < config.history_bars:
        status = IndicatorStatus.INSUFFICIENT
    elif any(type(bar) is MissingBar for bar in selected):
        status = IndicatorStatus.MISSING
    else:
        values = _calculate(selected, config)
    used = len(selected) if values is not None else 0
    start = selected[0].start if selected else None
    digest = canonical_hash({
        "schema": "synthetic-indicator-receipt-v1", "status": status.value,
        "config_sha256": config.sha256, "bar_series_sha256": verified.provenance_sha256,
        "decision_at": decision, "observed_at": verified.as_of,
        "history_start": start, "history_end": verified.end,
        "available_bars": len(selected), "used_bars": used,
        "values": None if values is None else values.payload(),
    })
    return IndicatorReceipt(
        status, config.sha256, verified.provenance_sha256, decision, verified.as_of,
        start, verified.end, len(selected), used, values, digest,
    )

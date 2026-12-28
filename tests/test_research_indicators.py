"""Independent invented OHLCV indicator and causal cutoff oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import aggregate_bars
from ai_quant.research_indicators import (
    IndicatorConfig, IndicatorError, IndicatorStatus, compute_indicators,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
STREAM = SyntheticStream("indicator-a", "synthetic-local", "TEST/AUD")
INTERVAL = timedelta(seconds=10)
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=10))
CONFIG = IndicatorConfig(2, 3, 5, timedelta(seconds=5))


def evidence(closes=(10, 12, 14, 16, 18), *, start=T0, missing=(), witness="999", seq_start=1):
    rows = []

    def append(source, price):
        rows.append(SyntheticTrade(
            STREAM, len(rows) + seq_start, source, source + timedelta(seconds=1),
            Decimal(str(price)), Decimal("1"),
        ))

    append(start - timedelta(seconds=1), "10")
    for index, close in enumerate(closes):
        if index in missing:
            continue
        left = start + index * INTERVAL
        append(left, close - 1)
        append(left + timedelta(seconds=2), close + 1)
        append(left + timedelta(seconds=8), close)
    end = start + len(closes) * INTERVAL
    append(end, witness)
    replay = replay_trades(STREAM, tuple(rows), first_sequence=seq_start,
                           last_sequence=seq_start + len(rows) - 1,
                           as_of=end + timedelta(seconds=2), policy=POLICY)
    return aggregate_bars(replay, start=start, end=end, interval=INTERVAL), replay


def evaluate(closes=(10, 12, 14, 16, 18), *, config=CONFIG, decision_at=None, **kwargs):
    series, replay = evidence(closes, **kwargs)
    return compute_indicators(series, replay, config,
                              decision_at=series.as_of if decision_at is None else decision_at)


class IndicatorTests(unittest.TestCase):
    def test_independent_numeric_oracle(self):
        result = evaluate()
        self.assertEqual(result.status, IndicatorStatus.COMPLETE)
        values = result.values
        self.assertEqual(values.fast_sma, Decimal("17"))
        self.assertEqual(values.slow_sma, Decimal("16"))
        self.assertEqual(values.slow_ema, Decimal("16"))
        self.assertEqual(values.mean_true_range, Decimal("3"))
        self.assertEqual(values.mean_base_volume, Decimal("3"))
        self.assertEqual(values.relative_true_range, Decimal("0.166666666667"))
        self.assertEqual(values.relative_sma_spread, Decimal("0.0625"))
        self.assertEqual(values.latest_close, Decimal("18"))
        self.assertEqual(result.used_bars, 5)
        self.assertEqual(result, evaluate())
        self.assertEqual(
            result.provenance_sha256,
            "2daea32f38481d521ae0fcf4ac84f465f63dffef399c2795310dcaf136a9a367",
        )

    def test_ema_seed_rounding_and_context(self):
        closes = (10, 10, 11, 14, 13)
        result = evaluate(closes)
        # Seed (10+10+11)/3 -> 10.33333333; update 14 -> 12.16666666
        # (half-even), update 13 -> 12.58333333.
        self.assertEqual(result.values.slow_ema, Decimal("12.58333333"))
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            self.assertEqual(result, evaluate(closes))

    def test_no_future_or_current_bar_prices_in_features(self):
        early = evaluate(witness="999")
        alternate = evaluate(witness="1")
        self.assertEqual(early.values, alternate.values)
        self.assertNotEqual(early.provenance_sha256, alternate.provenance_sha256)
        series, replay = evidence()
        with self.assertRaises(IndicatorError):
            compute_indicators(series, replay, CONFIG, decision_at=series.end)
        with self.assertRaises(IndicatorError):
            compute_indicators(
                series, replay, CONFIG, decision_at=series.as_of - timedelta(microseconds=1)
            )
        changed = replace(
            series, bars=(replace(series.bars[0], close=Decimal("999")), *series.bars[1:])
        )
        with self.assertRaises(IndicatorError):
            compute_indicators(changed, replay, CONFIG, decision_at=series.as_of)

    def test_later_replay_cannot_backdate_an_earlier_decision(self):
        early_series, early_replay = evidence()
        early = compute_indicators(early_series, early_replay, CONFIG,
                                   decision_at=early_series.as_of)
        later_series, later_replay = evidence((10, 12, 14, 16, 18, 99))
        with self.assertRaises(IndicatorError):
            compute_indicators(later_series, later_replay, CONFIG,
                               decision_at=early_series.as_of)
        later = compute_indicators(later_series, later_replay, CONFIG,
                                   decision_at=later_series.as_of)
        self.assertNotEqual(early.values, later.values)
        self.assertEqual(early, compute_indicators(
            early_series, early_replay, CONFIG, decision_at=early_series.as_of
        ))

    def test_gaps_staleness_and_insufficient_history(self):
        self.assertEqual(evaluate((10, 12, 14, 16)).status, IndicatorStatus.INSUFFICIENT)
        gap = evaluate(missing=(2,))
        self.assertEqual(gap.status, IndicatorStatus.MISSING)
        self.assertIsNone(gap.values)
        series, replay = evidence()
        stale = compute_indicators(series, replay, CONFIG,
                                   decision_at=series.end + timedelta(seconds=5, microseconds=1))
        self.assertEqual(stale.status, IndicatorStatus.STALE)
        self.assertIsNone(stale.values)
        boundary = compute_indicators(series, replay, CONFIG,
                                      decision_at=series.end + timedelta(seconds=5))
        self.assertEqual(boundary.status, IndicatorStatus.COMPLETE)

    def test_only_declared_trailing_history_used(self):
        a = evaluate((100, 10, 12, 14, 16, 18), missing=(0,))
        b = evaluate((200, 10, 12, 14, 16, 18))
        self.assertEqual(a.values, b.values)
        self.assertEqual(a.status, IndicatorStatus.COMPLETE)
        self.assertNotEqual(a.provenance_sha256, b.provenance_sha256)

    def test_invalid_configuration(self):
        for changes in ({"fast_period": 0}, {"slow_period": 2}, {"history_bars": 3},
                        {"history_bars": 1025}, {"max_bar_age": timedelta(0)},
                        {"fast_period": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(CONFIG, **changes)

    def test_missing_config_or_mismatched_verified_replay(self):
        series, replay = evidence()
        with self.assertRaises(IndicatorError):
            compute_indicators(series, None, CONFIG, decision_at=series.as_of)
        with self.assertRaises(IndicatorError):
            compute_indicators(series, replay, None, decision_at=series.as_of)
        _, shorter_replay = evidence((10, 12, 14))
        with self.assertRaises(IndicatorError):
            compute_indicators(series, shorter_replay, CONFIG, decision_at=series.as_of)

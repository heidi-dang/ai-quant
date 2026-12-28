"""Point-in-time synthetic bars; no real market data."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import BarAggregationError, MissingBar, PaperBar, aggregate_bars


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
STREAM = SyntheticStream("bars-fixture", "synthetic-local", "COIN/AUD")
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=10))
INTERVAL = timedelta(seconds=10)


def event(seq, sec, price="10", quantity="0.1", delay=1):
    source = T0 + timedelta(seconds=sec)
    return SyntheticTrade(
        STREAM, seq, source, source + timedelta(seconds=delay),
        Decimal(price), Decimal(quantity),
    )


def events():
    return (
        event(99, -1),  # preceding boundary witness
        event(100, 0, "12.25", "0.12345678"),
        event(101, 0, "10.1", "0.1"),
        event(102, 9, "14.5", "0.20000001"),
        event(103, 10, "11.0", "0.5"),  # belongs in next interval
        event(104, 19, "9.0", "0.25"),
        event(105, 30, "20.0", "0.75"),  # after empty interval
    )


def verified(trades=None, *, cutoff=32):
    trades = events() if trades is None else trades
    return replay_trades(
        STREAM, trades, first_sequence=trades[0].sequence,
        last_sequence=trades[-1].sequence, as_of=T0 + timedelta(seconds=cutoff),
        policy=POLICY,
    )


def bars(replay=None, *, start=T0, end=T0 + timedelta(seconds=30), interval=INTERVAL):
    return aggregate_bars(verified() if replay is None else replay,
                          start=start, end=end, interval=interval)


class PaperBarsTests(unittest.TestCase):
    def test_exact_ohlcv_boundaries_and_missing_interval(self):
        result = bars()
        first, second, missing = result.bars
        self.assertIsInstance(first, PaperBar)
        self.assertEqual((first.start, first.end), (T0, T0 + INTERVAL))
        self.assertEqual(
            (first.open, first.high, first.low, first.close, first.volume),
            tuple(Decimal(v) for v in ("12.25", "14.5", "10.1", "14.5", "0.42345679")),
        )
        self.assertEqual((first.first_sequence, first.last_sequence, first.trade_count),
                         (100, 102, 3))
        self.assertEqual((first.before_sequence, first.after_sequence), (99, 103))
        self.assertEqual((second.open, second.close, second.volume),
                         (Decimal("11"), Decimal("9"), Decimal("0.75")))
        self.assertEqual((second.first_sequence, second.last_sequence), (103, 104))
        self.assertIsInstance(missing, MissingBar)
        self.assertEqual((missing.before_sequence, missing.after_sequence), (104, 105))
        self.assertEqual(missing.reason, "no-trades")
        self.assertEqual(result.as_of, T0 + timedelta(seconds=32))
        self.assertEqual(result.replay_sha256, verified().provenance_sha256)
        self.assertEqual(result, bars())
        self.assertEqual(
            result.provenance_sha256,
            "d0c26fe6c074cfe135197c87888c9f02943d2cac1a654722dc4cf6eeefb24d2c",
        )
        self.assertNotEqual(result.provenance_sha256, bars(end=T0 + INTERVAL).provenance_sha256)

    def test_multiple_empty_intervals_are_explicit(self):
        replay = verified((event(1, -1), event(2, 30)))
        result = bars(replay)
        self.assertEqual(len(result.bars), 3)
        for bar in result.bars:
            self.assertIsInstance(bar, MissingBar)
            self.assertEqual((bar.before_sequence, bar.after_sequence), (1, 2))

    def test_context_independent_volume_and_evidence(self):
        trades = (
            event(1, -1),
            event(2, 0, quantity="999999999999.99999999"),
            event(3, 1, quantity="999999999999.99999999"),
            event(4, 10),
        )
        replay = verified(trades, cutoff=12)
        normal = bars(replay, end=T0 + INTERVAL)
        with localcontext() as context:
            context.prec = 2
            context.Emax = 2
            context.Emin = -2
            reduced = bars(replay, end=T0 + INTERVAL)
        self.assertEqual(normal, reduced)
        self.assertEqual(normal.bars[0].volume, Decimal("1999999999999.99999998"))

    def test_reject_unclosed_and_unsettled_bar(self):
        for cutoff in (30, 31):
            trades = events()[:-1] + (event(105, 30, delay=0),)
            replay = verified(trades, cutoff=cutoff)
            with self.subTest(cutoff=cutoff), self.assertRaises(BarAggregationError):
                bars(replay)
        with self.assertRaises(BarAggregationError):
            bars(end=T0 + timedelta(seconds=40))

    def test_requires_bracketing_evidence_not_just_empty_input(self):
        without_before = verified(events()[1:])
        without_after = verified(events()[:-1], cutoff=22)
        # Use a range closed by cutoff but with no following source event.
        with self.assertRaises(BarAggregationError):
            bars(without_before)
        with self.assertRaises(BarAggregationError):
            bars(without_after, end=T0 + timedelta(seconds=20))

    def test_reject_forged_or_malformed_replays(self):
        valid = verified()
        for replay in (
            replace(valid, provenance_sha256="0" * 64),
            replace(valid, trades=valid.trades[:2] + (valid.trades[1],) + valid.trades[3:]),
            replace(valid, trades=valid.trades[:2] + valid.trades[3:]),
            replace(valid, trades=tuple(reversed(valid.trades))),
            replace(valid, trades=list(valid.trades)),
            replace(valid, trades=()),
            replace(valid, trades=valid.trades[:-1] + (event(105, 32, delay=1),)),
        ):
            with self.subTest(replay=replay), self.assertRaises(BarAggregationError):
                bars(replay)

    def test_explicit_no_future_observation(self):
        prefix = (
            event(99, -1), event(100, 0, "10"), event(101, 9, "12", delay=2),
            event(102, 10, "99", delay=2),
        )
        known = verified(prefix, cutoff=12)
        result = bars(known, end=T0 + INTERVAL)
        self.assertEqual(result.bars[0].close, Decimal("12"))
        self.assertEqual(result.as_of, T0 + timedelta(seconds=12))
        unavailable = replace(known, as_of=T0 + timedelta(seconds=11))
        with self.assertRaises(BarAggregationError):
            bars(unavailable, end=T0 + INTERVAL)

    def test_invalid_range_interval_and_scope(self):
        for kwargs in (
            {"start": T0.replace(tzinfo=None)}, {"end": T0},
            {"end": T0 + timedelta(seconds=11)}, {"interval": timedelta(0)},
            {"interval": timedelta(seconds=-1)}, {"interval": 10},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises((ValueError, TypeError)):
                bars(**kwargs)
        with self.assertRaises(BarAggregationError):
            bars(replace(
                verified(), stream=SyntheticStream("other", "synthetic-local", "COIN/AUD")
            ))

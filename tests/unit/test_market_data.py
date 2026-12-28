"""Synthetic trade replay tests; no exchange data or services."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import (
    MarketDataError,
    ReplayPolicy,
    SyntheticStream,
    SyntheticTrade,
    replay_trades,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
STREAM = SyntheticStream("fixture-a", "synthetic-x", "COIN/AUD")
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=5))


def trade(seq=100, second=0, *, stream=STREAM):
    return SyntheticTrade(
        stream, seq, T0 + timedelta(seconds=second),
        T0 + timedelta(seconds=second + 1), Decimal("12.25"), Decimal("0.125")
    )


def replay(trades, *, first=100, last=101, as_of=T0 + timedelta(seconds=3), policy=POLICY):
    return replay_trades(
        STREAM, trades, first_sequence=first, last_sequence=last, as_of=as_of, policy=policy
    )


class SyntheticMarketDataTests(unittest.TestCase):
    def test_strict_normalization(self):
        value = SyntheticTrade.from_record(STREAM, {
            "sequence": 100,
            "source_at": "2026-01-01T00:00:00Z",
            "observed_at": "2026-01-01T00:00:01Z",
            "price": "12.25",
            "quantity": "0.125",
        })
        self.assertEqual(value, trade())
        self.assertEqual(type(value.price), Decimal)

    def test_normalization_rejects_malformed_records(self):
        good = {
            "sequence": 100, "source_at": "2026-01-01T00:00:00Z",
            "observed_at": "2026-01-01T00:00:01Z", "price": "12.25", "quantity": "0.125",
        }
        for key, value in (
            ("price", 12.25), ("quantity", "1e-4"), ("sequence", True),
            ("price", "NaN"), ("price", "0"), ("quantity", "-1"),
            ("quantity", "0.000000001"), ("source_at", "2026-01-01T00:00:00"),
            ("observed_at", "2025-12-31T23:59:59Z"),
            ("source_at", "2026-01-01T01:00:00+01:00"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises((TypeError, ValueError)):
                SyntheticTrade.from_record(STREAM, {**good, key: value})
        with self.assertRaises(ValueError):
            SyntheticTrade.from_record(STREAM, {**good, "unknown": 1})
        with self.assertRaises(ValueError):
            SyntheticTrade.from_record(STREAM, {"sequence": 100})

    def test_domain_validation(self):
        for kwargs in (
            {"sequence": -1}, {"sequence": True}, {"sequence": 1 << 64},
            {"source_at": T0.replace(tzinfo=None)},
            {"observed_at": T0 - timedelta(seconds=1)},
            {"price": Decimal("0")}, {"price": float(12.25)},
            {"quantity": Decimal("Infinity")},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                replace(trade(), **kwargs)
        for args in (("", "synthetic-x", "COIN/AUD"), ("a", "", "COIN/AUD"),
                     ("a", "actual-exchange", "COIN/AUD"),
                     ("a", "synthetic-x", "COIN"), ("a", "synthetic-x", "AUD/AUD")):
            with self.assertRaises(ValueError):
                SyntheticStream(*args)

    def test_deterministic_immutable_replay_and_hash(self):
        trades = (trade(), trade(101, 1))
        result = replay(trades)
        self.assertEqual(result.trades, trades)
        self.assertEqual(result.provenance_sha256, replay(tuple(trades)).provenance_sha256)
        self.assertEqual(
            result.provenance_sha256,
            "9d2a8d2ebbbe925f94c157a06bba200e4b782cd05fd59efac1fa86287a6a627a",
        )
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(result.provenance_sha256, replay(trades).provenance_sha256)
        with self.assertRaises(FrozenInstanceError):
            result.as_of = T0
        with self.assertRaises(FrozenInstanceError):
            result.trades[0].price = Decimal("99")
        scaled = (replace(trades[0], price=Decimal("12.2500")), trades[1])
        self.assertEqual(result.provenance_sha256, replay(scaled).provenance_sha256)
        altered = (replace(trades[0], price=Decimal("12.26")), trades[1])
        self.assertNotEqual(result.provenance_sha256, replay(altered).provenance_sha256)
        self.assertNotEqual(result.provenance_sha256, replay(
            trades, as_of=T0 + timedelta(seconds=4)
        ).provenance_sha256)
        self.assertNotEqual(result.provenance_sha256, replay(
            trades, policy=ReplayPolicy(timedelta(seconds=2), timedelta(seconds=6))
        ).provenance_sha256)

    def test_gap_duplicate_reordered_missing_prefix_and_suffix(self):
        for trades in (
            (trade(), trade(102, 1)),
            (trade(), trade()),
            (trade(101, 1), trade()),
            (trade(101, 1),),
            (trade(),),
            (),
        ):
            with self.subTest(trades=trades), self.assertRaises(MarketDataError):
                replay(trades)

    def test_no_lookahead_and_monotonic_times(self):
        pairs = (
            (trade(), trade(101, 3)),  # observed after as_of
            (trade(100, 1), trade(101, 0)),  # source/observation regress
            (replace(trade(), observed_at=T0 + timedelta(seconds=2)),
             replace(trade(101, 1), observed_at=T0 + timedelta(seconds=1))),
        )
        for pair in pairs:
            with self.subTest(pair=pair), self.assertRaises(MarketDataError):
                replay(pair)

    def test_staleness_boundaries(self):
        event = replace(trade(), observed_at=T0 + timedelta(seconds=2))
        replay((event,), last=100, as_of=T0 + timedelta(seconds=5))
        with self.assertRaises(MarketDataError):
            replay((replace(event, observed_at=T0 + timedelta(seconds=2, microseconds=1)),),
                   last=100, as_of=T0 + timedelta(seconds=5))
        with self.assertRaises(MarketDataError):
            replay((event,), last=100, as_of=T0 + timedelta(seconds=5, microseconds=1))

    def test_scope_and_policy_rejections(self):
        other = SyntheticStream("fixture-b", "synthetic-x", "COIN/AUD")
        with self.assertRaises(MarketDataError):
            replay((trade(), trade(101, 1, stream=other)))
        for kwargs in ({"first": -1}, {"last": 99}, {"first": True},
                       {"as_of": T0.replace(tzinfo=None)}):
            with self.assertRaises((TypeError, ValueError)):
                replay((trade(), trade(101, 1)), **kwargs)
        for delay, age in ((timedelta(0), timedelta(seconds=1)),
                           (timedelta(seconds=1), timedelta(seconds=-1))):
            with self.assertRaises(ValueError):
                ReplayPolicy(delay, age)

    def test_reject_mutable_input_and_nontrade(self):
        with self.assertRaises(TypeError):
            replay([trade(), trade(101, 1)])
        with self.assertRaises(TypeError):
            replay((trade(), {}))

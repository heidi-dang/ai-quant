"""Synthetic predetermined benchmark fixtures, not strategy recommendations."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import aggregate_bars
from ai_quant.research_baseline import (
    BaselineError,
    BaselinePlan,
    BaselineStatus,
    evaluate_baselines,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
INTERVAL = timedelta(seconds=10)
STREAM = SyntheticStream("benchmark", "synthetic-local", "COIN/AUD")
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=10))
PLAN = BaselinePlan(
    decision_at=T0 - timedelta(seconds=1),
    start=T0, end=T0 + timedelta(seconds=30), interval=INTERVAL,
    initial_cash_aud=Decimal("1000"), quantity_base=Decimal("2"),
    fee_bps=50, slippage_bps=100,
)


def event(seq, second, price, *, delay=1):
    source_at = T0 + timedelta(seconds=second)
    return SyntheticTrade(STREAM, seq, source_at, source_at + timedelta(seconds=delay),
                          Decimal(price), Decimal("5"))


def trades():
    return (
        event(1, -2, "90"),
        event(2, 0, "100"),
        event(3, 9, "150"),
        event(4, 10, "110"),
        event(5, 19, "105"),
        event(6, 20, "120"),
        event(7, 29, "500"),
        event(8, 30, "140"),
    )


def evidence(events=None):
    events = trades() if events is None else events
    replay = replay_trades(
        STREAM, events, first_sequence=events[0].sequence,
        last_sequence=events[-1].sequence, as_of=T0 + timedelta(seconds=32), policy=POLICY,
    )
    series = aggregate_bars(replay, start=PLAN.start, end=PLAN.end, interval=PLAN.interval)
    return series, replay


def evaluate(events=None, plan=PLAN):
    series, replay = evidence(events)
    return evaluate_baselines(series, replay, plan)


class ResearchBaselineTests(unittest.TestCase):
    def test_exact_after_cost_benchmark_and_no_trade(self):
        result = evaluate()
        self.assertEqual(result.status, BaselineStatus.COMPLETE)
        self.assertEqual(result.no_trade_terminal_cash_aud, Decimal("1000"))
        self.assertEqual(result.no_trade_net_pnl_aud, Decimal("0"))
        self.assertEqual(result.long_terminal_cash_aud, Decimal("1033.402"))
        self.assertEqual(result.long_net_pnl_aud, Decimal("33.402"))
        self.assertEqual(result.long_total_fees_aud, Decimal("2.198"))
        entry, exit = result.fills
        self.assertEqual((entry.side, exit.side), ("buy", "sell"))
        self.assertEqual((entry.source_sequence, exit.source_sequence), (2, 6))
        self.assertEqual((entry.market_price_aud, entry.execution_price_aud),
                         (Decimal("100"), Decimal("101")))
        self.assertEqual((exit.market_price_aud, exit.execution_price_aud),
                         (Decimal("120"), Decimal("118.8")))
        self.assertEqual((entry.notional_aud, entry.fee_aud), (Decimal("202"), Decimal("1.01")))
        self.assertEqual((exit.notional_aud, exit.fee_aud),
                         (Decimal("237.6"), Decimal("1.188")))
        self.assertEqual(result, evaluate())
        self.assertEqual(
            result.provenance_sha256,
            "2ee55dae7bc3940aca1b0e7df822affd8d6ec3af50dbcc2d8b321dc13bc27f37",
        )

    def test_precommitted_quantity_and_open_only_no_hindsight(self):
        original = evaluate()
        changed = tuple(
            replace(trade, price=Decimal("999")) if trade.sequence in (3, 4, 5, 7, 8)
            else trade for trade in trades()
        )
        altered = evaluate(changed)
        self.assertEqual(original.fills, altered.fills)
        self.assertEqual(original.long_net_pnl_aud, altered.long_net_pnl_aud)
        self.assertNotEqual(original.provenance_sha256, altered.provenance_sha256)
        for fill in original.fills:
            self.assertLess(PLAN.decision_at, fill.scheduled_at)
            self.assertLessEqual(fill.scheduled_at, fill.source_at)
            self.assertLessEqual(fill.source_at, fill.observed_at)
            self.assertLessEqual(fill.observed_at, original.as_of)

    def test_no_cost_and_negative_return(self):
        zero_cost = evaluate(plan=replace(PLAN, fee_bps=0, slippage_bps=0))
        self.assertEqual(zero_cost.long_net_pnl_aud, Decimal("40"))
        down = tuple(replace(trade, price=Decimal("80")) if trade.sequence == 6
                     else trade for trade in trades())
        loss = evaluate(down, plan=replace(PLAN, fee_bps=0, slippage_bps=0))
        self.assertEqual(loss.long_net_pnl_aud, Decimal("-40"))

    def test_no_fill_on_insufficient_cash(self):
        result = evaluate(plan=replace(PLAN, initial_cash_aud=Decimal("203")))
        self.assertEqual(result.status, BaselineStatus.INSUFFICIENT_CASH)
        self.assertEqual(result.fills, ())
        self.assertEqual(result.long_net_pnl_aud, Decimal("0"))
        self.assertEqual(result.long_terminal_cash_aud, Decimal("203"))
        boundary = evaluate(plan=replace(PLAN, initial_cash_aud=Decimal("203.01")))
        self.assertEqual(boundary.status, BaselineStatus.COMPLETE)

    def test_insufficient_print_size_is_not_assumed_executable(self):
        small_entry = tuple(replace(trade, quantity=Decimal("1"))
                            if trade.sequence == 2 else trade for trade in trades())
        result = evaluate(small_entry)
        self.assertEqual(result.status, BaselineStatus.INSUFFICIENT_ENTRY_SIZE)
        self.assertEqual(result.long_terminal_cash_aud, PLAN.initial_cash_aud)
        self.assertEqual(result.fills, ())
        small_exit = tuple(replace(trade, quantity=Decimal("1"))
                           if trade.sequence == 6 else trade for trade in trades())
        result = evaluate(small_exit)
        self.assertEqual(result.status, BaselineStatus.EXIT_UNQUALIFIED)
        self.assertEqual(len(result.fills), 1)
        self.assertIsNone(result.long_terminal_cash_aud)
        self.assertIsNone(result.long_net_pnl_aud)

    def test_missing_interval_unqualified_not_false_no_trade(self):
        remaining = tuple(trade for trade in trades() if trade.sequence not in (4, 5))
        contiguous = tuple(replace(trade, sequence=index + 1)
                           for index, trade in enumerate(remaining))
        result = evaluate(contiguous)
        self.assertEqual(result.status, BaselineStatus.MISSING_EVIDENCE)
        self.assertIsNone(result.long_net_pnl_aud)
        self.assertIsNone(result.long_terminal_cash_aud)
        self.assertEqual(result.no_trade_terminal_cash_aud, Decimal("1000"))

    def test_exact_rounding_context_and_low_value(self):
        changed = tuple(
            replace(trade, price=Decimal("1.00000001")) if trade.sequence == 2
            else replace(trade, price=Decimal("1.00000002")) if trade.sequence == 6
            else trade for trade in trades()
        )
        plan = replace(PLAN, quantity_base=Decimal("0.33333333"), fee_bps=1, slippage_bps=1)
        normal = evaluate(changed, plan=plan)
        with localcontext() as context:
            context.prec = 2
            context.Emax = 2
            context.Emin = -2
            reduced = evaluate(changed, plan=plan)
        self.assertEqual(normal, reduced)
        entry, exit = normal.fills
        self.assertEqual(entry.execution_price_aud, Decimal("1.00010002"))
        self.assertEqual(exit.execution_price_aud, Decimal("0.99990001"))
        self.assertEqual(entry.notional_aud, Decimal("0.33336667"))
        self.assertEqual(exit.notional_aud, Decimal("0.3333"))
        self.assertEqual(entry.fee_aud, Decimal("0.00003334"))
        self.assertEqual(exit.fee_aud, Decimal("0.00003333"))
        self.assertEqual(normal.long_net_pnl_aud, Decimal("-0.00013334"))

    def test_invalid_or_posthoc_plan(self):
        for kwargs in (
            {"decision_at": T0}, {"decision_at": T0 + timedelta(seconds=1)},
            {"decision_at": T0.replace(tzinfo=None)}, {"fee_bps": True},
            {"slippage_bps": -1}, {"fee_bps": 10001},
            {"initial_cash_aud": 1000}, {"quantity_base": Decimal("0")},
            {"end": T0 + INTERVAL},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                replace(PLAN, **kwargs)

    def test_inconsistent_or_future_evidence_rejected(self):
        series, replay = evidence()
        for forged in (
            replace(series, bars=(replace(series.bars[0], open=Decimal("0.01")), *series.bars[1:])),
            replace(series, provenance_sha256="0" * 64),
            replace(series, as_of=T0),
            replace(series, stream=None),
        ):
            with self.assertRaises(BaselineError):
                evaluate_baselines(forged, replay, PLAN)
        with self.assertRaises(BaselineError):
            evaluate_baselines(series, replace(replay, as_of=T0), PLAN)
        with self.assertRaises(BaselineError):
            evaluate_baselines(series, replay, replace(PLAN, end=T0 + 2 * INTERVAL))

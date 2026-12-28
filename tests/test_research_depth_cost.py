"""Invented depth-cost benchmark, not an order or market recommendation."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import unittest

from ai_quant.paper_orderbook import BookDelta, BookRecovery, BookSide, BookSnapshot
from ai_quant.research_depth_cost import (
    DepthCostError, DepthCostPlan, DepthReason, DepthStatus, estimate_buy_depth,
)
from tests.test_paper_orderbook import (
    INSTRUMENT, POLICY, at, change, delta, engine, level, ready, snapshot,
)


PLAN = DepthCostPlan(
    INSTRUMENT, Decimal("3"), Decimal("50"), 100, 20, timedelta(seconds=5)
)


def estimate(plan=PLAN):
    recovery, view = ready()
    return estimate_buy_depth(recovery, view, plan, cutoff=view.assessed_at)


class ResearchDepthCostTests(unittest.TestCase):
    def test_independent_multilevel_cost_oracle(self):
        result = estimate()
        self.assertEqual(result.status, DepthStatus.FULL)
        self.assertEqual(result.reason, DepthReason.TARGET_FILLED)
        self.assertEqual(result.filled_base, Decimal("3"))
        self.assertEqual(result.unfilled_base, Decimal("0"))
        self.assertEqual(result.gross_notional_aud, Decimal("30.0475"))
        self.assertEqual(result.fees_aud, Decimal("0.300475"))
        self.assertEqual(result.total_cost_aud, Decimal("30.347975"))
        self.assertEqual(result.cash_remaining_aud, Decimal("19.652025"))
        self.assertEqual(result.reference_ask_aud, Decimal("10.01"))
        self.assertEqual(result.worst_price_aud, Decimal("10.03"))
        self.assertEqual(result.average_price_aud, Decimal("10.01583334"))
        self.assertEqual(result.worst_slippage_bps, Decimal("19.98001999"))
        first, second = result.slices
        self.assertEqual((first.quantity_base, second.quantity_base),
                         (Decimal("2.125"), Decimal("0.875")))
        self.assertEqual((first.fee_aud, second.fee_aud),
                         (Decimal("0.2127125"), Decimal("0.0877625")))
        self.assertEqual(result, estimate())
        self.assertEqual(
            result.provenance_sha256,
            "a7331ab9c0f506059b768a87e630a02e343efe74c6289705358c000b49328f5f",
        )
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            self.assertEqual(result, estimate())
        self.assertEqual(
            result.provenance_sha256,
            "a7331ab9c0f506059b768a87e630a02e343efe74c6289705358c000b49328f5f",
        )

    def test_exact_cash_budget_and_lot_rounding(self):
        result = estimate(replace(PLAN, target_base=Decimal("2"), cash_aud=Decimal("10.11")))
        self.assertEqual(result.status, DepthStatus.PARTIAL)
        self.assertEqual(result.reason, DepthReason.CASH_LIMIT)
        self.assertEqual(result.filled_base, Decimal("0.999"))
        self.assertEqual(result.unfilled_base, Decimal("1.001"))
        self.assertEqual(result.total_cost_aud, Decimal("10.0999899"))
        self.assertEqual(result.cash_remaining_aud, Decimal("0.0100101"))
        boundary = estimate(replace(PLAN, target_base=Decimal("1"), cash_aud=Decimal("10.1101")))
        self.assertEqual(boundary.status, DepthStatus.FULL)
        self.assertEqual(boundary.cash_remaining_aud, Decimal("0"))

    def test_eight_place_conservative_rounding_and_cash_search(self):
        tick = Decimal("0.00000001")
        instrument = replace(
            INSTRUMENT, price_precision=8, quantity_precision=8, tick_size=tick,
            lot_size=tick, min_quantity=tick, min_notional_aud=tick,
        )
        recovery = BookRecovery(instrument, POLICY, epoch=1, started_at=at(0))
        recovery.apply(BookSnapshot(
            instrument, 1, 100, at(0), at(1),
            (level("1", "1"),), (level("1.00000001", "0.33333333"),),
        ), as_of=at(1))
        view = recovery.apply(BookDelta(
            instrument, 1, 101, at(1), at(2), (change(BookSide.BID, "1", "2"),)
        ), as_of=at(2))
        plan = DepthCostPlan(instrument, Decimal("0.33333333"),
                             Decimal("0.33336668"), 1, 0, timedelta(seconds=5))
        full = estimate_buy_depth(recovery, view, plan, cutoff=at(2))
        self.assertEqual(full.status, DepthStatus.FULL)
        self.assertEqual(full.gross_notional_aud, Decimal("0.33333334"))
        self.assertEqual(full.fees_aud, Decimal("0.00003334"))
        self.assertEqual(full.total_cost_aud, plan.cash_aud)
        partial = estimate_buy_depth(
            recovery, view, replace(plan, cash_aud=Decimal("0.33336667")), cutoff=at(2)
        )
        self.assertEqual(partial.status, DepthStatus.PARTIAL)
        self.assertEqual(partial.filled_base, Decimal("0.33333332"))
        self.assertEqual(partial.cash_remaining_aud, Decimal("0"))

    def test_partial_slippage_depth_and_no_fill(self):
        slip = estimate(replace(PLAN, max_slippage_bps=19))
        self.assertEqual((slip.status, slip.reason),
                         (DepthStatus.PARTIAL, DepthReason.SLIPPAGE_LIMIT))
        self.assertEqual(slip.filled_base, Decimal("2.125"))
        depth = estimate(replace(PLAN, target_base=Decimal("10"), cash_aud=Decimal("1000")))
        self.assertEqual(depth.reason, DepthReason.DEPTH_LIMIT)
        self.assertEqual(depth.filled_base, Decimal("6.125"))
        no_fill = estimate(replace(PLAN, cash_aud=Decimal("0.001")))
        self.assertEqual(no_fill.status, DepthStatus.NO_FILL)
        self.assertEqual(no_fill.filled_base, Decimal("0"))
        self.assertEqual(no_fill.cash_remaining_aud, Decimal("0.001"))
        self.assertEqual(no_fill.slices, ())
        self.assertIsNone(no_fill.worst_price_aud)

    def test_gap_stale_and_unready_books_abstain(self):
        recovery = engine()
        waiting = recovery.apply(snapshot(), as_of=at(1))
        result = estimate_buy_depth(recovery, waiting, PLAN, cutoff=at(1))
        self.assertEqual((result.status, result.reason),
                         (DepthStatus.ABSTAIN, DepthReason.BOOK_UNAVAILABLE))
        gap = recovery.apply(delta(seq=102), as_of=at(2))
        result = estimate_buy_depth(recovery, gap, PLAN, cutoff=at(2))
        self.assertEqual(result.status, DepthStatus.ABSTAIN)
        self.assertIsNone(result.filled_base)
        self.assertIsNone(result.cash_remaining_aud)
        recovery, view = ready()
        result = estimate_buy_depth(recovery, view, PLAN, cutoff=at(7))
        self.assertEqual((result.status, result.reason), (DepthStatus.ABSTAIN, DepthReason.STALE))
        self.assertIsNone(result.total_cost_aud)

    def test_stricter_plan_staleness_and_fresh_cutoff(self):
        strict = replace(PLAN, max_source_age=timedelta(microseconds=999999))
        result = estimate(strict)
        self.assertEqual(result.reason, DepthReason.STALE)
        recovery, view = ready()
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(recovery, view, PLAN, cutoff=at(3))
        fresh = recovery.view(as_of=at(3))
        result = estimate_buy_depth(recovery, fresh, PLAN, cutoff=at(3))
        self.assertEqual(result.status, DepthStatus.FULL)
        self.assertNotEqual(result.provenance_sha256, estimate().provenance_sha256)
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(recovery, fresh, PLAN, cutoff=at(2))

    def test_tampered_book_view_and_scope_denied(self):
        recovery, view = ready()
        for tampered in (
            replace(view, asks=(level("1", "100"),)),
            replace(view, provenance_sha256="0" * 64),
            replace(view, sequence=999),
        ):
            with self.assertRaises(DepthCostError):
                estimate_buy_depth(recovery, tampered, PLAN, cutoff=at(2))
        other = replace(PLAN, instrument=replace(INSTRUMENT, base="OTHER"))
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(recovery, view, other, cutoff=at(2))

    def test_invalid_plan_and_target_lattice(self):
        for changes in (
            {"cash_aud": Decimal("0")}, {"target_base": Decimal("0.0001")},
            {"fee_bps": True}, {"max_slippage_bps": -1},
            {"max_source_age": timedelta(0)}, {"target_base": Decimal("101")},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(PLAN, **changes)

    def test_non_synthetic_scope_and_missing_verified_inputs(self):
        with self.assertRaises(ValueError):
            replace(PLAN, instrument=replace(INSTRUMENT, venue="external"))
        recovery, view = ready()
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(None, view, PLAN, cutoff=at(2))
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(recovery, view, None, cutoff=at(2))
        other = BookRecovery(replace(INSTRUMENT, base="OTHER"), POLICY,
                             epoch=1, started_at=at(0))
        with self.assertRaises(DepthCostError):
            estimate_buy_depth(other, view, PLAN, cutoff=at(2))
        self.assertTrue(estimate().research_only)

"""WP77 synthetic cashflow-adjusted HWM and breaker fixtures F51-F53."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Mandate, Scope
from ai_quant.paper_breakers import (
    BreakerReason, BreakerStatus, CashFlow, CashFlowDirection, CorrelationBucketRisk,
    EquityHistory, EquityObservation, OwnerReviewEvidence, RiskBudgetEvidence,
    evaluate_breakers, initial_breaker_state, review_breakers,
)


D = Decimal
T = datetime(2026, 1, 5, tzinfo=timezone.utc)  # Monday UTC
SCOPE = Scope("fixture", Environment.PAPER)
MANDATE = Mandate(D("0.7"), D("1000"), D("10"), D("1"))


def observation(sequence, stamp, equity, realized="0", unrealized="0", **overrides):
    values = dict(scope=SCOPE, sequence=sequence, observed_at=stamp, equity_aud=D(equity),
                  realized_delta_aud=D(realized), unrealized_delta_aud=D(unrealized),
                  flows=(), reconciled=True, unknown_liabilities=False,
                  unknown_commitments=False, evidence_sha256="a" * 64)
    values.update(overrides)
    return EquityObservation(**values)


OPENING = observation(1, T, "1000")


def flow(identity, direction, amount, stamp):
    return CashFlow(SCOPE, identity, direction, D(amount), stamp, "b" * 64)


def history(*observations, **overrides):
    values = dict(schema_version=1, scope=SCOPE, observations=(OPENING, *observations),
                  complete=True, evidence_sha256="c" * 64)
    values.update(overrides)
    return EquityHistory(**values)


def bucket(identity, open_risk="0", candidate="0", **overrides):
    values = dict(bucket_id=identity, open_planned_risk_aud=D(open_risk),
                  candidate_planned_risk_aud=D(candidate), verified=True,
                  evidence_sha256="d" * 64)
    values.update(overrides)
    return CorrelationBucketRisk(**values)


def risk(history_, *, open_risk="0", candidate="0", day="0", week="0", buckets=(),
         **overrides):
    latest = history_.observations[-1]
    values = dict(schema_version=1, scope=SCOPE, observation_sequence=latest.sequence,
                  observed_at=latest.observed_at, history_sha256=history_.sha256,
                  open_planned_risk_aud=D(open_risk), candidate_planned_risk_aud=D(candidate),
                  day_incremental_open_risk_aud=D(day), week_incremental_open_risk_aud=D(week),
                  buckets=buckets, reconciled=True, unknown_liabilities=False,
                  unknown_commitments=False, evidence_sha256="e" * 64)
    values.update(overrides)
    return RiskBudgetEvidence(**values)


def evaluate(history_, risk_=None, state=None, **overrides):
    risk_ = risk(history_) if risk_ is None else risk_
    state = initial_breaker_state(SCOPE, MANDATE, now=T) if state is None else state
    values = dict(expected_history_digest=history_.sha256, expected_risk_digest=risk_.sha256,
                  now=history_.observations[-1].observed_at)
    values.update(overrides)
    return evaluate_breakers(state, history_, risk_, **values)


def review(state, history_, risk_, **overrides):
    stamp = history_.observations[-1].observed_at
    values = dict(schema_version=1, scope=SCOPE, review_id="review-1",
                  state_sha256=state.sha256, history_sha256=history_.sha256,
                  risk_sha256=risk_.sha256, reviewed_at=stamp,
                  expires_at=stamp + timedelta(seconds=30), approved=True, evidence_sha256="f" * 64)
    values.update(overrides)
    return OwnerReviewEvidence(**values)


class BreakerTests(unittest.TestCase):
    def test_f51_eleven_percent_drawdown_latches_and_reduction_review_remains_available(self):
        series = history(observation(2, T + timedelta(seconds=10), "890", realized="-110"))
        state, result = evaluate(series)
        self.assertEqual(result.metrics.high_water_mark_aud, D("1000"))
        self.assertEqual(result.metrics.cashflow_adjusted_equity_aud, D("890"))
        self.assertEqual(result.metrics.drawdown_aud, D("110"))
        self.assertEqual(result.metrics.drawdown_pct, D("11"))
        self.assertIn(BreakerReason.DRAWDOWN_SUSPENSION, state.latched_reasons)
        self.assertEqual(result.status, BreakerStatus.SUSPENDED)
        self.assertFalse(result.paper_ready)
        self.assertTrue(result.risk_reduction_review_available)
        self.assertFalse(result.actionable)

    def test_f52_deposit_does_not_mask_daily_loss_or_reset_high_water(self):
        deposit = flow("deposit-1", CashFlowDirection.DEPOSIT, "50", T + timedelta(seconds=5))
        loss = observation(2, T + timedelta(seconds=10), "1020", realized="-30", flows=(deposit,))
        series = history(loss)
        state, result = evaluate(series)
        self.assertEqual(result.metrics.cashflow_adjusted_equity_aud, D("970"))
        self.assertEqual(result.metrics.daily_realized_pnl_aud, D("-30"))
        self.assertEqual(result.metrics.daily_deterioration_aud, D("30"))
        self.assertEqual(result.metrics.daily_deterioration_pct, D("3"))
        self.assertEqual(result.metrics.high_water_mark_aud, D("1000"))
        self.assertIn(BreakerReason.DAILY_LOSS_LIMIT, state.latched_reasons)
        more_deposit = flow("deposit-2", CashFlowDirection.DEPOSIT, "100", T + timedelta(seconds=15))
        next_series = history(loss, observation(3, T + timedelta(seconds=20), "1120",
                                                flows=(more_deposit,)))
        _, next_result = evaluate(next_series, state=state)
        self.assertFalse(next_result.paper_ready)
        self.assertEqual(next_result.metrics.daily_deterioration_pct, D("3"))
        self.assertEqual(next_result.metrics.high_water_mark_aud, D("1000"))

    def test_f53_correlation_risk_is_separate_from_realized_drawdown(self):
        series = history(observation(2, T + timedelta(seconds=5), "1000"))
        planned = risk(series, open_risk="20", candidate="5",
                       buckets=(bucket("shared", "20", "5"),))
        state, result = evaluate(series, planned)
        self.assertEqual(result.metrics.authorized_equity_aud, D("1000"))
        self.assertEqual(result.metrics.drawdown_aud, D("0"))
        self.assertEqual(result.metrics.aggregate_planned_risk_aud, D("25"))
        self.assertEqual(result.metrics.correlation_max_risk_aud, D("25"))
        self.assertIn(BreakerReason.CORRELATED_RISK_LIMIT, state.latched_reasons)
        self.assertNotIn(BreakerReason.AGGREGATE_RISK_LIMIT, state.latched_reasons)
        self.assertFalse(result.paper_ready)

    def test_withdrawal_is_not_loss_and_gains_are_not_artificial_funding(self):
        withdrawal = flow("withdraw-1", CashFlowDirection.WITHDRAWAL, "200", T + timedelta(seconds=1))
        series = history(observation(2, T + timedelta(seconds=2), "800", flows=(withdrawal,)))
        _, result = evaluate(series)
        self.assertEqual(result.metrics.cashflow_adjusted_equity_aud, D("1000"))
        self.assertEqual(result.metrics.high_water_mark_aud, D("1000"))
        self.assertEqual(result.metrics.authorized_equity_aud, D("800"))
        self.assertTrue(result.paper_ready)
        gained = history(observation(2, T + timedelta(seconds=2), "1010", realized="10"))
        _, result = evaluate(gained)
        self.assertEqual(result.metrics.high_water_mark_aud, D("1010"))
        self.assertEqual(result.metrics.authorized_equity_aud, D("1000"))

    def test_incremental_open_risk_and_candidate_budget_not_counted_twice(self):
        series = history(observation(2, T + timedelta(seconds=2), "995", realized="-5"))
        planned = risk(series, open_risk="8", candidate="7", day="8", week="8",
                       buckets=(bucket("shared", "8", "7"),))
        state, result = evaluate(series, planned)
        self.assertEqual(result.metrics.drawdown_aud, D("5"))
        self.assertEqual(result.metrics.daily_deterioration_aud, D("20"))
        self.assertEqual(result.metrics.aggregate_planned_risk_aud, D("15"))
        self.assertIn(BreakerReason.DAILY_LOSS_LIMIT, state.latched_reasons)

    def test_utc_daily_weekly_anchors_and_boundary_losses(self):
        tuesday = T + timedelta(days=1)
        # The Monday interval ends with a loss at the Tuesday UTC anchor.
        series = history(observation(2, tuesday, "975", realized="-25"),
                         observation(3, tuesday + timedelta(seconds=1), "975"))
        state, result = evaluate(series)
        self.assertEqual(result.metrics.daily_deterioration_aud, D("0"))
        self.assertEqual(result.metrics.weekly_deterioration_aud, D("25"))
        self.assertEqual(result.metrics.daily_start_at, tuesday)
        self.assertEqual(result.metrics.weekly_start_at, T)
        self.assertIn(BreakerReason.DAILY_LOSS_LIMIT, state.latched_reasons)
        self.assertFalse(result.paper_ready)

    def test_replay_latches_historical_breach_even_after_equity_recovers(self):
        loss = observation(2, T + timedelta(seconds=1), "970", realized="-30")
        restored = observation(3, T + timedelta(seconds=2), "1000", realized="30")
        series = history(loss, restored)
        state, result = evaluate(series)
        self.assertFalse(result.paper_ready)
        self.assertEqual(result.metrics.drawdown_aud, 0)
        self.assertEqual(result.metrics.daily_deterioration_aud, 0)
        self.assertEqual(result.current_reasons, ())
        self.assertIn(BreakerReason.DAILY_LOSS_LIMIT, state.latched_reasons)

    def test_explicit_owner_review_clears_only_when_current_evidence_is_clear(self):
        loss = observation(2, T + timedelta(seconds=1), "970", realized="-30")
        first = history(loss)
        state, _ = evaluate(first)
        denied_risk = risk(first)
        state, decision = review_breakers(state, review(state, first, denied_risk), first,
                                          denied_risk, expected_history_digest=first.sha256,
                                          expected_risk_digest=denied_risk.sha256, now=loss.observed_at)
        self.assertFalse(decision.paper_ready)
        restored = observation(3, T + timedelta(seconds=2), "1000", realized="30")
        series = history(loss, restored)
        current_risk = risk(series)
        state, result = evaluate(series, current_risk, state)
        self.assertFalse(result.paper_ready)
        owner = review(state, series, current_risk)
        cleared, result = review_breakers(state, owner, series, current_risk,
                                         expected_history_digest=series.sha256,
                                         expected_risk_digest=current_risk.sha256,
                                         now=restored.observed_at)
        self.assertTrue(result.paper_ready)
        self.assertFalse(result.actionable)
        self.assertEqual(cleared.latched_reasons, ())
        self.assertEqual(cleared.last_review_sha256, owner.sha256)
        self.assertTrue(evaluate(series, current_risk, cleared)[1].paper_ready)
        with self.assertRaises(ValueError):
            review_breakers(cleared, owner, series, current_risk,
                            expected_history_digest=series.sha256,
                            expected_risk_digest=current_risk.sha256, now=restored.observed_at)

    def test_stale_unknown_inconsistent_or_rehashed_incomplete_evidence_denies(self):
        current = observation(2, T + timedelta(seconds=1), "1000")
        valid = history(current)
        cases = (
            (replace(valid, complete=False), BreakerReason.UNKNOWN_EVIDENCE),
            (history(replace(current, unknown_liabilities=True)), BreakerReason.UNKNOWN_EVIDENCE),
            (history(replace(current, equity_aud=D("1001"))), BreakerReason.INCONSISTENT_EVIDENCE),
            (history(replace(current, sequence=3)), BreakerReason.INCONSISTENT_EVIDENCE),
            (history(observation(2, T + timedelta(days=1, seconds=1), "1000")),
             BreakerReason.MISSING_SESSION_ANCHOR),
        )
        for series, reason in cases:
            state, result = evaluate(series)
            self.assertEqual(result.status, BreakerStatus.UNQUALIFIED)
            self.assertIn(reason, state.latched_reasons)
            self.assertFalse(result.paper_ready)
        for budget in (
            risk(valid, open_risk="10"),  # missing correlation allocation
            risk(valid, day="1", week="0"),
            risk(valid, buckets=(bucket("unknown", verified=False),)),
            risk(valid, unknown_commitments=True),
        ):
            _, result = evaluate(valid, budget)
            self.assertEqual(result.status, BreakerStatus.UNQUALIFIED)
        _, result = evaluate(valid, now=current.observed_at + timedelta(seconds=61))
        self.assertIn(BreakerReason.STALE_EVIDENCE, result.current_reasons)
        _, result = evaluate(valid, expected_history_digest="f" * 64)
        self.assertIn(BreakerReason.PIN_MISMATCH, result.current_reasons)

    def test_history_prefix_and_clock_rollback_latch(self):
        series = history(observation(2, T + timedelta(seconds=2), "1000"))
        state, result = evaluate(series)
        self.assertTrue(result.paper_ready)
        altered = history(replace(series.observations[-1], evidence_sha256="f" * 64))
        next_state, result = evaluate(altered, state=state)
        self.assertIn(BreakerReason.HISTORY_CONFLICT, next_state.latched_reasons)
        self.assertFalse(result.paper_ready)
        _, result = evaluate(series, state=state, now=T + timedelta(seconds=1))
        self.assertIn(BreakerReason.CLOCK_REGRESSION, result.current_reasons)

    def test_exact_percent_boundaries_and_low_ambient_precision(self):
        series = history(observation(2, T + timedelta(seconds=1), "980", unrealized="-20"))
        normal = evaluate(series)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(evaluate(series), normal)
        state, result = normal
        self.assertEqual(result.metrics.daily_deterioration_pct, D("2"))
        self.assertIn(BreakerReason.DAILY_LOSS_LIMIT, state.latched_reasons)
        self.assertEqual(result.metrics.daily_realized_pnl_aud, D("0"))
        self.assertEqual(result.metrics.daily_unrealized_pnl_aud, D("-20"))

    def test_invalid_types_and_nonpaper_scope_fail_closed(self):
        current = observation(2, T + timedelta(seconds=1), "1000")
        for obj, changes in (
            (current, {"sequence": True}), (current, {"equity_aud": 1000.0}),
            (current, {"realized_delta_aud": D("-0")}),
            (current, {"scope": Scope("fixture", Environment.DEMO)}),
            (current, {"observed_at": T.replace(tzinfo=None)}),
            (current, {"flows": []}), (current, {"reconciled": 1}),
            (history(current), {"schema_version": True}),
            (risk(history(current)), {"buckets": []}),
            (bucket("shared"), {"verified": "yes"}),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(obj, **changes)
        with self.assertRaises(FrozenInstanceError):
            current.equity_aud = D("0")

    def test_missing_whole_day_cannot_reappear_as_fresh_at_later_anchor(self):
        series = history(observation(2, T + timedelta(days=2), "1000"))
        _, result = evaluate(series)
        self.assertIn(BreakerReason.MISSING_SESSION_ANCHOR, result.current_reasons)
        self.assertFalse(result.paper_ready)

    def test_duplicate_cashflow_and_stale_review_cannot_clear(self):
        deposit = flow("one-deposit", CashFlowDirection.DEPOSIT, "50", T + timedelta(seconds=1))
        first = observation(2, T + timedelta(seconds=2), "1050", flows=(deposit,))
        duplicate = replace(deposit, observed_at=T+timedelta(seconds=3))
        series = history(first, observation(3, T + timedelta(seconds=4), "1100", flows=(duplicate,)))
        _, result = evaluate(series)
        self.assertIn(BreakerReason.INCONSISTENT_EVIDENCE, result.current_reasons)
        valid = history(observation(2, T + timedelta(seconds=2), "1000"))
        state, _ = evaluate(valid)
        current = risk(valid)
        old = review(state, valid, current, reviewed_at=T)
        with self.assertRaises(ValueError):
            review_breakers(state, old, valid, current, expected_history_digest=valid.sha256,
                            expected_risk_digest=current.sha256, now=valid.observations[-1].observed_at)

    def test_invalid_state_construction_rejects_review_without_pin(self):
        state = initial_breaker_state(SCOPE, MANDATE, now=T)
        with self.assertRaises(ValueError):
            replace(state, reviewed_sequence=1)

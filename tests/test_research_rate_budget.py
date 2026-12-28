from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
import random

from ai_quant.research_rate_budget import (
    BudgetLimit, BudgetPolicy, BudgetPurpose, BudgetReason, FixtureScope,
    ResearchRateBudget,
)


A = FixtureScope("fixture-venue", "fixture-account-a", "fixture-ip-a")
B = FixtureScope("fixture-venue", "fixture-account-b", "fixture-ip-a")
C = FixtureScope("fixture-venue", "fixture-account-a", "fixture-ip-b")
D = FixtureScope("fixture-other", "fixture-account-a", "fixture-ip-a")
P = BudgetPurpose.PUBLIC_RESEARCH
R = BudgetPurpose.RECONCILIATION
H = BudgetPurpose.HEALTH


def policy(venue=12, account=8, ip=9, reserved=2):
    return BudgetPolicy((A, B, C, D), 1000, 5000,
                        BudgetLimit(venue, reserved), BudgetLimit(account, reserved),
                        BudgetLimit(ip, reserved))


class ResearchRateBudgetTests(unittest.TestCase):
    def test_priority_reserve_and_exact_weighted_sliding_window(self):
        budget = ResearchRateBudget(policy())
        self.assertTrue(budget.reserve(A, P, 6, 100).allowed)
        self.assertEqual(budget.reserve(A, P, 1, 999).reason, BudgetReason.RESERVED)
        self.assertTrue(budget.reserve(A, R, 1, 999).allowed)
        self.assertTrue(budget.reserve(A, H, 1, 1000).allowed)
        full = budget.reserve(A, R, 1, 1099)
        self.assertEqual(full.reason, BudgetReason.CAPACITY)
        self.assertEqual(full.retry_at_ms, 1100)
        self.assertTrue(budget.reserve(A, P, 4, 1100).allowed)

    def test_scope_dimensions_share_account_and_ip_but_venue_isolated(self):
        budget = ResearchRateBudget(policy())
        self.assertTrue(budget.reserve(A, P, 5, 0).allowed)
        self.assertEqual(budget.reserve(C, P, 2, 0).reason, BudgetReason.RESERVED)
        self.assertEqual(budget.reserve(B, P, 3, 0).reason, BudgetReason.RESERVED)
        self.assertTrue(budget.reserve(B, P, 2, 0).allowed)
        self.assertTrue(budget.reserve(D, P, 6, 0).allowed)
        self.assertTrue(budget.reserve(C, H, 3, 0).allowed)
        self.assertEqual(budget.reserve(B, H, 3, 0).reason, BudgetReason.CAPACITY)

    def test_denied_multi_scope_request_does_not_consume_any_bucket(self):
        budget = ResearchRateBudget(policy())
        self.assertTrue(budget.reserve(A, P, 6, 0).allowed)
        self.assertEqual(budget.reserve(C, P, 2, 0).reason, BudgetReason.RESERVED)
        # Failed C request did not spend venue or IP B's quota.
        self.assertTrue(budget.reserve(B, R, 3, 0).allowed)

    def test_throttle_cooldown_cannot_be_shortened_or_bypassed_by_priority(self):
        budget = ResearchRateBudget(policy())
        budget.record_throttle(A, 10, 3000)
        budget.record_throttle(B, 20, 1)
        self.assertEqual(budget.reserve(B, H, 1, 21).reason, BudgetReason.COOLDOWN)
        self.assertEqual(budget.reserve(C, R, 1, 3009).retry_at_ms, 3010)
        self.assertTrue(budget.reserve(D, P, 1, 3009).allowed)
        self.assertTrue(budget.reserve(A, R, 1, 3010).allowed)

    def test_invalid_feedback_latches_fail_closed_for_shared_venue(self):
        for bad in (None, 0, -1, 5001, True):
            with self.subTest(bad=bad):
                budget = ResearchRateBudget(policy())
                budget.record_throttle(A, 10, bad)
                self.assertEqual(budget.reserve(C, R, 1, 10000).reason, BudgetReason.QUARANTINED)
                self.assertTrue(budget.reserve(D, R, 1, 10000).allowed)

    def test_clock_regression_and_unregistered_scope_never_consume(self):
        budget = ResearchRateBudget(policy())
        self.assertTrue(budget.reserve(A, P, 5, 100).allowed)
        self.assertEqual(budget.reserve(A, H, 1, 99).reason, BudgetReason.CLOCK_REGRESSION)
        self.assertEqual(budget.reserve(FixtureScope("fixture-venue", "fixture-new", "fixture-ip-a"),
                                        H, 1, 100).reason, BudgetReason.UNKNOWN_SCOPE)
        self.assertTrue(budget.reserve(A, P, 1, 100).allowed)

    def test_concurrent_same_tick_is_serialized(self):
        budget = ResearchRateBudget(policy())
        barrier = Barrier(2)

        def compete():
            barrier.wait(timeout=2)
            return budget.reserve(A, P, 4, 100).allowed

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(compete)
            second = pool.submit(compete)
            self.assertEqual(sum((first.result(timeout=3), second.result(timeout=3))), 1)
        self.assertTrue(budget.reserve(A, R, 4, 100).allowed)

    def test_invalid_types_and_policy_bounds(self):
        with self.assertRaises(ValueError):
            FixtureScope("kraken", "fixture-account", "fixture-ip")
        with self.assertRaises(ValueError):
            BudgetLimit(True, 1)
        with self.assertRaises(ValueError):
            BudgetLimit(3, 3)
        with self.assertRaises(ValueError):
            BudgetPolicy((A, A), 1000, 1000, BudgetLimit(5, 1), BudgetLimit(5, 1), BudgetLimit(5, 1))
        budget = ResearchRateBudget(policy())
        for weight in (0, -1, True, 10001):
            with self.assertRaises(ValueError):
                budget.reserve(A, P, weight, 0)
        with self.assertRaises(ValueError):
            budget.reserve(A, "health", 1, 0)
        with self.assertRaises(ValueError):
            budget.reserve(A, P, 1, -1)

    def test_cooldown_does_not_refund_weights_and_stale_feedback_quarantines(self):
        budget = ResearchRateBudget(policy())
        self.assertTrue(budget.reserve(A, P, 6, 100).allowed)
        budget.record_throttle(A, 110, 10)
        self.assertEqual(budget.reserve(A, P, 1, 120).reason, BudgetReason.RESERVED)
        self.assertEqual(budget.record_throttle(A, 119, 10).reason, BudgetReason.CLOCK_REGRESSION)
        self.assertEqual(budget.reserve(A, H, 1, 120).reason, BudgetReason.QUARANTINED)
        budget.record_throttle(A, 121, 10)
        self.assertEqual(budget.reserve(C, H, 1, 1500).reason, BudgetReason.QUARANTINED)
        self.assertEqual(budget.record_throttle(FixtureScope("fixture-venue", "fixture-new",
                                                           "fixture-ip-a"), 1500, 10).reason,
                         BudgetReason.UNKNOWN_SCOPE)

    def test_seeded_independent_weighted_window_oracle(self):
        rng = random.Random(421)
        budget = ResearchRateBudget(policy())
        accepted = []
        now = 0
        for _ in range(1000):
            now += rng.randint(0, 30)
            scope, purpose, weight = rng.choice((A, B, C, D)), rng.choice((P, H, R)), rng.randint(1, 9)
            accepted = [item for item in accepted if item[0] > now - 1000]
            totals = [
                sum(w for _, old, w in accepted if old.venue == scope.venue),
                sum(w for _, old, w in accepted
                    if (old.venue, old.account) == (scope.venue, scope.account)),
                sum(w for _, old, w in accepted
                    if (old.venue, old.ip) == (scope.venue, scope.ip)),
            ]
            caps = (10, 6, 7) if purpose == P else (12, 8, 9)
            expected = all(total + weight <= cap for total, cap in zip(totals, caps))
            got = budget.reserve(scope, purpose, weight, now)
            self.assertEqual(got.allowed, expected)
            if expected:
                accepted.append((now, scope, weight))
            elif got.retry_at_ms is not None:
                self.assertGreater(got.retry_at_ms, now)

    def test_invalid_policy_and_oversized_weight_are_rejected(self):
        limit = BudgetLimit(5, 1)
        with self.assertRaises(ValueError):
            BudgetPolicy((A,), 1000, 1000, limit, None, limit)
        with self.assertRaises(ValueError):
            ResearchRateBudget(None)
        budget = ResearchRateBudget(policy())
        result = budget.reserve(A, P, 7, 0)
        self.assertEqual(result.reason, BudgetReason.WEIGHT_EXCEEDS_LIMIT)
        self.assertIsNone(result.retry_at_ms)
        self.assertTrue(budget.reserve(A, P, 6, 0).allowed)

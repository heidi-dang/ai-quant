"""PR32 synthetic loss-sequence cooldown and independent review requirements."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from ai_quant import paper_breakers as breakers
from ai_quant.domain import Environment, Scope


T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
D = Decimal


class LossDisciplineTests(unittest.TestCase):
    def policy(self):
        self.assertTrue(hasattr(breakers, "DisciplinePolicy"), "missing discipline policy")
        return breakers.DisciplinePolicy(SCOPE, 2, 30)

    def trade(self, sequence, net, **overrides):
        at = T + timedelta(seconds=sequence)
        fields = dict(scope=SCOPE, sequence=sequence, trade_id=f"trade-{sequence}",
                      closed_at=at - timedelta(seconds=1), observed_at=at,
                      net_pnl_aud=D(net), reconciled=True,
                      evidence_sha256=f"{sequence:064x}")
        fields.update(overrides)
        return breakers.ClosedTradeEvidence(**fields)

    def history(self, *trades, **overrides):
        fields = dict(scope=SCOPE, trades=trades, as_of=T + timedelta(seconds=4),
                      complete=True, evidence_sha256="a" * 64)
        fields.update(overrides)
        return breakers.DisciplineHistory(**fields)

    def check(self, policy, history, **overrides):
        fields = dict(expected_policy_digest=policy.sha256,
                      expected_history_digest=history.sha256, now=history.as_of)
        fields.update(overrides)
        return breakers.evaluate_loss_discipline(policy, history, **fields)

    def test_consecutive_losses_require_cooldown_even_after_a_gain(self):
        policy = self.policy()
        history = self.history(self.trade(1, "-1"), self.trade(2, "-2"),
                               self.trade(3, "3"))
        result = self.check(policy, history)
        self.assertIs(result.status, breakers.DisciplineStatus.COOLDOWN)
        self.assertEqual(result.cooldown_until, T + timedelta(seconds=32))
        self.assertEqual(result.consecutive_losses, 0)
        self.assertFalse(result.new_entry_review_available)
        self.assertTrue(result.risk_reduction_review_available)
        self.assertFalse(result.actionable)

    def test_cooldown_expiry_requires_current_bound_review_not_automatic_resume(self):
        policy = self.policy()
        history = self.history(self.trade(1, "-1"), self.trade(2, "-2"),
                               as_of=T + timedelta(seconds=32))
        result = self.check(policy, history)
        self.assertIs(result.status, breakers.DisciplineStatus.REVIEW_REQUIRED)
        review = breakers.DisciplineReview(SCOPE, "review-1", policy.sha256,
                    history.sha256, history.as_of,
                    history.as_of + timedelta(seconds=15), True, "b" * 64)
        self.assertIs(self.check(policy, history, review=review).status,
                      breakers.DisciplineStatus.CLEAR)
        self.assertFalse(self.check(policy, history, review=review).actionable)
        changed = replace(history, as_of=history.as_of + timedelta(seconds=1))
        self.assertIs(self.check(policy, changed, review=review).status,
                      breakers.DisciplineStatus.REVIEW_REQUIRED)
        self.assertIs(self.check(policy, history, review=review,
                    now=review.expires_at).status, breakers.DisciplineStatus.REVIEW_REQUIRED)
        self.assertIs(self.check(policy, history, review=replace(review, approved=False)).status,
                      breakers.DisciplineStatus.REVIEW_REQUIRED)

    def test_reviewed_result_binds_review_and_evaluation_time(self):
        policy = self.policy()
        history = self.history(self.trade(1, "-1"), self.trade(2, "-2"),
                               as_of=T + timedelta(seconds=32))
        review = breakers.DisciplineReview(SCOPE, "review-1", policy.sha256,
                    history.sha256, history.as_of,
                    history.as_of + timedelta(seconds=15), True, "b" * 64)
        result = self.check(policy, history, review=review)
        self.assertEqual(result.review_sha256, review.sha256)
        self.assertEqual(result.evaluated_at, history.as_of)
        self.assertNotEqual(result.sha256, self.check(
            policy, history, review=review, now=history.as_of + timedelta(seconds=1)).sha256)
        with self.assertRaises(ValueError):
            replace(result, review_sha256=None)

    def test_incomplete_stale_mismatched_or_duplicate_evidence_cannot_clear(self):
        policy = self.policy()
        one = self.trade(1, "-1")
        two = self.trade(2, "-2")
        for history in (
            self.history(one, two, complete=False),
            self.history(one, replace(two, trade_id=one.trade_id)),
            self.history(one, replace(two, evidence_sha256=one.evidence_sha256)),
            self.history(two, one),
            self.history(one, replace(two, reconciled=False)),
            self.history(one, replace(two, scope=Scope("other", Environment.PAPER))),
            self.history(one, replace(two, observed_at=one.observed_at)),
        ):
            with self.subTest(history=history):
                result = self.check(policy, history)
                self.assertIs(result.status, breakers.DisciplineStatus.UNQUALIFIED)
                self.assertFalse(result.new_entry_review_available)
        good = self.history(one, two)
        self.assertIs(self.check(policy, good, expected_history_digest="c" * 64).status,
                      breakers.DisciplineStatus.UNQUALIFIED)
        self.assertIs(self.check(policy, good, now=T + timedelta(seconds=65)).status,
                      breakers.DisciplineStatus.UNQUALIFIED)

    def test_invalid_types_and_inconsistent_results_fail_closed(self):
        policy = self.policy()
        history = self.history(self.trade(1, "-1"), self.trade(2, "-2"))
        result = self.check(policy, history)
        for overrides in ({"consecutive_loss_limit": True}, {"cooldown_seconds": 0},
                          {"scope": Scope("other", Environment.HISTORICAL)}):
            with self.subTest(overrides=overrides), self.assertRaises((TypeError, ValueError)):
                replace(policy, **overrides)
        for overrides in ({"status": "clear"}, {"cooldown_until": None},
                          {"evaluated_at": result.cooldown_until}):
            with self.subTest(overrides=overrides), self.assertRaises((TypeError, ValueError)):
                replace(result, **overrides)
        with self.assertRaises(TypeError):
            breakers.evaluate_loss_discipline(None, history, expected_policy_digest=policy.sha256,
                    expected_history_digest=history.sha256, now=history.as_of)
        with self.assertRaises(TypeError):
            self.check(policy, history, review=object())
        self.assertIs(self.check(policy, self.history()).status, breakers.DisciplineStatus.CLEAR)

    def test_delayed_observation_and_time_overflow_never_backdate_cooldown(self):
        policy = self.policy()
        delayed = self.history(self.trade(1, "-1"), self.trade(2, "-2",
                    observed_at=T + timedelta(seconds=20)),
                    as_of=T + timedelta(seconds=21))
        result = self.check(policy, delayed)
        self.assertEqual(result.cooldown_until, T + timedelta(seconds=50))
        extreme = datetime.max.replace(tzinfo=timezone.utc)
        extreme_trade = self.trade(1, "-1", closed_at=extreme - timedelta(seconds=1),
                                   observed_at=extreme)
        extreme_history = self.history(extreme_trade, as_of=extreme)
        result = self.check(replace(policy, consecutive_loss_limit=1), extreme_history)
        self.assertIs(result.status, breakers.DisciplineStatus.UNQUALIFIED)
        self.assertIsNone(result.cooldown_until)

    def test_nonconsecutive_losses_do_not_trigger_and_latest_loss_extends_latch(self):
        policy = self.policy()
        history = self.history(self.trade(1, "-1"), self.trade(2, "0"), self.trade(3, "-1"))
        result = self.check(policy, history)
        self.assertIs(result.status, breakers.DisciplineStatus.CLEAR)
        self.assertEqual(result.consecutive_losses, 1)
        self.assertTrue(result.new_entry_review_available)
        latest = self.history(self.trade(1, "-1"), self.trade(2, "-1"), self.trade(3, "-1"))
        self.assertEqual(self.check(policy, latest).cooldown_until, T + timedelta(seconds=33))


if __name__ == "__main__":
    unittest.main()

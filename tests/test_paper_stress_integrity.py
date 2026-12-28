"""Independent stress accounting, policy and point-in-time regressions."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import unittest

from ai_quant.paper_risk_snapshot import PendingCommitment
from ai_quant.paper_stress import (
    GapStressScenario, StressPolicy, StressReason, StressVerificationError,
    SymbolGap, project_gap_stress,
)
from tests.test_paper_stress import snapshot_fixture, market_scenario, project_market, T, SCOPE, REVISION


class StressIntegrityTests(unittest.TestCase):
    def test_exact_sixteen_place_acquisition_cost_reconciles_and_remains_digest_bound(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "5"),))
        position = replace(snapshot.positions[0], principal_cost_aud=D("99.0000000000000001"),
                           paid_fees_aud=D("0.9999999999999999"))
        snapshot = replace(snapshot, positions=(position,))
        scenario = market_scenario(snapshot, {"bucket-1": "10"})
        result = project_market(snapshot, scenario)
        self.assertEqual(result.original_cost_basis_aud, D("100"))
        self.assertEqual(result.positions[0].original_cost_basis_aud, D("100"))
        self.assertEqual(result.total_stress_loss_aud, D("10"))
        self.assertEqual(len(result.projection_digest), 64)
        self.assertFalse(result.actionable)

    def test_projection_digest_binds_exact_policy_even_when_outcomes_match(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "5"),))
        scenario = market_scenario(snapshot, {"bucket-1": "10"})
        default = StressPolicy()
        tighter = StressPolicy(D("2"), D("1"), D("5"))
        first = project_market(snapshot, scenario, policy=default)
        second = project_market(snapshot, scenario, policy=tighter)
        self.assertEqual(first.reasons, second.reasons)
        self.assertEqual(first.policy_digest, default.sha256)
        self.assertEqual(second.policy_digest, tighter.sha256)
        self.assertNotEqual(first.projection_digest, second.projection_digest)

    def test_stress_scenario_cannot_predate_constituent_evidence(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "5"),))
        scenario = market_scenario(snapshot, {"bucket-1": "0"})
        for altered in (
            replace(scenario, assignments=(replace(scenario.assignments[0],
                                                    observed_at=T + timedelta(seconds=1)),)),
            replace(scenario, shocks=(replace(scenario.shocks[0],
                                              observed_at=T + timedelta(seconds=1)),)),
        ):
            with self.subTest(altered=altered), self.assertRaises(StressVerificationError):
                project_market(snapshot, altered)

    def test_unfilled_pending_reserve_cannot_mask_held_planned_loss_breach(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "1"),))
        pending = PendingCommitment(SCOPE, REVISION, T, "pending", "ETH/AUD", "group",
                                    D("100"), D("10"), "a" * 64)
        balance = replace(snapshot.balance, opening_cash_aud=D("1000"), cash_balance_aud=D("900"),
                          reserved_cash_aud=D("100"), available_cash_before_liabilities_aud=D("800"))
        snapshot = replace(snapshot, commitments=(pending,), balance=balance)
        scenario = market_scenario(snapshot, {"bucket-1": "3"})
        result = project_market(snapshot, scenario)
        self.assertEqual(result.total_stress_loss_aud, D("3"))
        self.assertEqual(result.original_planned_risk_aud, D("11"))
        self.assertEqual(result.held_planned_risk_aud, D("1"))
        self.assertEqual(result.pending_planned_risk_aud, D("10"))
        self.assertIn(StressReason.PLANNED_RISK_EXCEEDED, result.reasons)
        self.assertFalse(result.safe)

    def test_individual_held_breach_cannot_hide_behind_unrelated_held_plan(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "1"),
                                     ("ETH/AUD", "1", "100", "100", "10")))
        balance = replace(snapshot.balance, opening_cash_aud=D("1000"), cash_balance_aud=D("800"),
                          available_cash_before_liabilities_aud=D("800"))
        snapshot = replace(snapshot, balance=balance)
        scenario = market_scenario(snapshot, {"bucket-1": "3", "bucket-2": "0"})
        result = project_market(snapshot, scenario)
        self.assertEqual(result.total_stress_loss_aud, D("3"))
        self.assertEqual(result.held_planned_risk_aud, D("11"))
        self.assertEqual(result.pending_planned_risk_aud, D("0"))
        self.assertIn(StressReason.PLANNED_RISK_EXCEEDED, result.reasons)
        self.assertFalse(result.safe)

    def test_unqualified_gap_correlation_aggregates_jointly_without_invented_independence(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "20"),
                                     ("ETH/AUD", "1", "100", "100", "20")))
        balance = replace(snapshot.balance, opening_cash_aud=D("1000"), cash_balance_aud=D("800"),
                          available_cash_before_liabilities_aud=D("800"))
        snapshot = replace(snapshot, balance=balance)
        gaps = tuple(SymbolGap(SCOPE, REVISION, T, pos.symbol, D("95"), D("87.5"),
                               "a" * 64, True) for pos in snapshot.positions)
        scenario = GapStressScenario(1, "gap", SCOPE, REVISION, T, T + timedelta(minutes=1),
                                     gaps, "b" * 64, True)
        result = project_gap_stress(
            snapshot, scenario, expected_scope=SCOPE, expected_revision=REVISION,
            expected_snapshot_digest=snapshot.sha256, expected_scenario_digest=scenario.sha256,
            now=T,
        )
        self.assertEqual(result.total_stress_loss_aud, D("25"))
        self.assertEqual(len(result.bucket_losses), 1)
        self.assertEqual(result.bucket_losses[0].stress_loss_aud, D("25"))
        self.assertIn(StressReason.CORRELATED_STRESS_LIMIT, result.reasons)
        self.assertNotIn(StressReason.AGGREGATE_STRESS_LIMIT, result.reasons)
        self.assertFalse(result.safe)
        self.assertFalse(result.actionable)

"""Exact synthetic stress projections and fail-closed regression fixtures."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_risk_snapshot import (
    BalanceEvidence, PaperRiskSnapshotEvidence, PositionObservation,
)
from ai_quant.paper_stress import (
    BucketShock, GapStressScenario, HaircutLiabilityScenario,
    HaircutLiabilityProjection, MarketStressScenario, StressAssignment,
    StressKind, StressReason, StressVerificationError, SymbolGap,
    project_gap_stress, project_haircut_liability, project_market_stress,
)


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("stress-fixture", Environment.PAPER)
REVISION = 7


def snapshot_fixture(specifications):
    """Create one fully reconciled, cash-funded synthetic snapshot.

    Each specification is (symbol, quantity, cost, value, planned risk).
    """
    ordered = sorted(specifications)
    cost_total = sum((D(row[2]) for row in ordered), D(0))
    positions = tuple(
        PositionObservation(
            SCOPE, REVISION, T, symbol, (f"settled-{index}",), D(quantity),
            D(cost), D(0), D(value), D(risk), T,
            f"{index:064x}", f"{index + 100:064x}",
        )
        for index, (symbol, quantity, cost, value, risk) in enumerate(ordered, 1)
    )
    balance = BalanceEvidence(
        SCOPE, REVISION, T, cost_total, D(0), cost_total, D(0), D(0), D(0),
        "a" * 64,
    )
    return PaperRiskSnapshotEvidence(
        1, SCOPE, REVISION, T, balance, (), positions, True, False, False, "b" * 64,
    )


def market_scenario(snapshot, declines, *, bucket_by_symbol=None, verified=True,
                    row_verified=True, observed_at=T, expires_at=T + timedelta(minutes=2)):
    bucket_by_symbol = bucket_by_symbol or {
        position.symbol: f"bucket-{index}"
        for index, position in enumerate(snapshot.positions, 1)
    }
    assignments = tuple(
        StressAssignment(
            SCOPE, REVISION, observed_at, position.symbol,
            bucket_by_symbol[position.symbol], f"{index:064x}", row_verified,
        )
        for index, position in enumerate(snapshot.positions, 1)
    )
    buckets = sorted(set(bucket_by_symbol.values()))
    shocks = tuple(
        BucketShock(
            SCOPE, REVISION, observed_at, bucket, D(declines[bucket]),
            f"{index + 200:064x}", row_verified,
        )
        for index, bucket in enumerate(buckets, 1)
    )
    return MarketStressScenario(
        1, "market-fixture", SCOPE, REVISION, observed_at, expires_at,
        assignments, shocks, "c" * 64, verified,
    )


def project_market(snapshot, scenario, **overrides):
    values = dict(
        expected_scope=SCOPE, expected_revision=REVISION,
        expected_snapshot_digest=snapshot.sha256,
        expected_scenario_digest=scenario.sha256, now=T + timedelta(seconds=1),
    )
    values.update(overrides)
    return project_market_stress(snapshot, scenario, **values)


class PaperStressNumericFixtureTests(unittest.TestCase):
    def test_f01_crash_positions_and_equity_match_independent_oracle(self):
        snapshot = snapshot_fixture((
            ("BTC/AUD", "1", "200", "200", "20"),
            ("ETH/AUD", "1", "150", "150", "15"),
            ("SOL/AUD", "1", "150", "150", "15"),
        ))
        scenario = market_scenario(
            snapshot, {"bucket-1": "20", "bucket-2": "25", "bucket-3": "30"})

        projection = project_market(snapshot, scenario)

        self.assertEqual(projection.baseline_equity_aud, D("500"))
        self.assertEqual(
            tuple(row.stressed_value_aud for row in projection.positions),
            (D("160.00000000"), D("112.50000000"), D("105.00000000")),
        )
        self.assertEqual(projection.stressed_equity_aud, D("377.50000000"))
        self.assertEqual(projection.total_stress_loss_aud, D("122.50000000"))
        self.assertEqual(projection.original_cost_basis_aud, D("500"))
        self.assertEqual(projection.original_planned_risk_aud, D("50"))
        self.assertIn(StressReason.DRAWDOWN_BREAKER, projection.reasons)
        self.assertIn(StressReason.AGGREGATE_STRESS_LIMIT, projection.reasons)
        self.assertFalse(projection.safe)

    def test_f02_gap_below_stop_exceeds_planned_risk_without_mutation(self):
        snapshot = snapshot_fixture((("BTC/AUD", "5", "500", "500", "25"),))
        before_digest = snapshot.sha256
        scenario = GapStressScenario(
            1, "gap-fixture", SCOPE, REVISION, T, T + timedelta(minutes=2),
            (SymbolGap(SCOPE, REVISION, T, "BTC/AUD", D("95"), D("70"),
                       "d" * 64, True),),
            "e" * 64, True,
        )

        projection = project_gap_stress(
            snapshot, scenario, expected_scope=SCOPE, expected_revision=REVISION,
            expected_snapshot_digest=snapshot.sha256,
            expected_scenario_digest=scenario.sha256, now=T + timedelta(seconds=1),
        )

        self.assertEqual(projection.scenario_kind, StressKind.GAP)
        self.assertEqual(projection.positions[0].quantity, D("5"))
        self.assertEqual(projection.positions[0].stop_price_aud, D("95"))
        self.assertEqual(projection.positions[0].fill_price_aud, D("70"))
        self.assertEqual(projection.positions[0].stressed_value_aud, D("350.00000000"))
        self.assertEqual(projection.total_stress_loss_aud, D("150.00000000"))
        self.assertEqual(projection.original_cost_basis_aud, D("500"))
        self.assertEqual(projection.original_planned_risk_aud, D("25"))
        self.assertIn(StressReason.PLANNED_RISK_EXCEEDED, projection.reasons)
        self.assertFalse(projection.actionable)
        self.assertFalse(projection.mutates_positions)
        self.assertFalse(projection.leverage_allowed)
        self.assertEqual(snapshot.sha256, before_digest)
        with self.assertRaises(FrozenInstanceError):
            snapshot.positions[0].conservative_value_aud = D("0")

    def test_f03_joint_correlated_shock_is_not_diversification(self):
        snapshot = snapshot_fixture((
            ("BTC/AUD", "1", "100", "100", "5"),
            ("ETH/AUD", "1", "100", "100", "5"),
            ("SOL/AUD", "1", "100", "100", "5"),
        ))
        scenario = market_scenario(
            snapshot, {"bucket-1": "30", "bucket-2": "30", "bucket-3": "30"})

        projection = project_market(snapshot, scenario)

        self.assertEqual(projection.baseline_equity_aud, D("300"))
        self.assertEqual(projection.total_stress_loss_aud, D("90.00000000"))
        self.assertEqual(projection.stressed_equity_aud, D("210.00000000"))
        self.assertEqual(
            tuple(bucket.stress_loss_aud for bucket in projection.bucket_losses),
            (D("30.00000000"), D("30.00000000"), D("30.00000000")),
        )
        self.assertIn(StressReason.AGGREGATE_STRESS_LIMIT, projection.reasons)
        self.assertIn(StressReason.CORRELATED_STRESS_LIMIT, projection.reasons)

    def test_f28_haircut_and_liability_are_separately_typed_and_exact(self):
        scenario = HaircutLiabilityScenario(
            1, "haircut-fixture", SCOPE, REVISION, T, T + timedelta(minutes=2),
            D("100"), D("30"), D("40"), D("0"), D("30"), "f" * 64, True,
        )
        result = project_haircut_liability(
            scenario, expected_scope=SCOPE, expected_revision=REVISION,
            expected_scenario_digest=scenario.sha256, now=T + timedelta(seconds=1),
        )

        self.assertIs(type(result), HaircutLiabilityProjection)
        self.assertEqual(result.gross_collateral_aud, D("100"))
        self.assertEqual(result.eligible_collateral_aud, D("70.00000000"))
        self.assertEqual(result.liability_aud, D("40.00000000"))
        self.assertEqual(result.available_before_reserves_aud, D("30.00000000"))
        self.assertEqual(result.available_after_reserves_aud, D("30.00000000"))
        self.assertEqual(result.shortfall_aud, D("0E-8"))
        self.assertTrue(result.safe)
        self.assertFalse(result.actionable)

        unsafe = replace(scenario, required_buffer_aud=D("31"))
        rejected = project_haircut_liability(
            unsafe, expected_scope=SCOPE, expected_revision=REVISION,
            expected_scenario_digest=unsafe.sha256, now=T + timedelta(seconds=1),
        )
        self.assertIn(StressReason.COLLATERAL_BUFFER_BREACH, rejected.reasons)
        self.assertFalse(rejected.safe)


class PaperStressFailClosedTests(unittest.TestCase):
    def test_incomplete_or_duplicate_market_coverage_is_rejected(self):
        snapshot = snapshot_fixture((
            ("BTC/AUD", "1", "100", "100", "5"),
            ("ETH/AUD", "1", "100", "100", "5"),
        ))
        complete = market_scenario(snapshot, {"bucket-1": "10", "bucket-2": "10"})
        for scenario in (
            replace(complete, assignments=complete.assignments[:-1]),
            replace(complete, shocks=complete.shocks[:-1]),
            replace(complete, assignments=complete.assignments + (complete.assignments[0],)),
        ):
            with self.subTest(scenario=scenario), self.assertRaises(StressVerificationError):
                project_market(snapshot, scenario)

    def test_unknown_stale_unverified_or_mismatched_evidence_fails_closed(self):
        snapshot = snapshot_fixture((("BTC/AUD", "1", "100", "100", "5"),))
        scenario = market_scenario(snapshot, {"bucket-1": "10"})
        for evidence in (
            replace(snapshot, reconciled=False),
            replace(snapshot, unknown_commitments=True),
            replace(snapshot, unknown_liabilities=True),
        ):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                project_market(evidence, scenario)

        bad_scenarios = (
            replace(scenario, verified=False),
            market_scenario(snapshot, {"bucket-1": "10"}, row_verified=False),
            market_scenario(snapshot, {"bucket-1": "10"},
                            observed_at=T - timedelta(seconds=61)),
        )
        for bad in bad_scenarios:
            with self.subTest(scenario=bad), self.assertRaises(StressVerificationError):
                project_market(snapshot, bad)

        with self.assertRaises(ValueError):
            project_market(snapshot, scenario, now=T + timedelta(seconds=61))
        with self.assertRaises(StressVerificationError):
            project_market(snapshot, scenario, expected_scenario_digest="0" * 64)
        with self.assertRaises(ValueError):
            project_market(
                snapshot, scenario,
                expected_scope=Scope("different", Environment.PAPER),
            )

    def test_gap_requires_complete_verified_adverse_rows(self):
        snapshot = snapshot_fixture((
            ("BTC/AUD", "1", "100", "90", "5"),
            ("ETH/AUD", "1", "100", "100", "5"),
        ))
        gaps = (
            SymbolGap(SCOPE, REVISION, T, "BTC/AUD", D("95"), D("95"), "1" * 64, True),
            SymbolGap(SCOPE, REVISION, T, "ETH/AUD", D("95"), D("70"), "2" * 64, True),
        )
        scenario = GapStressScenario(
            1, "gap-complete", SCOPE, REVISION, T, T + timedelta(minutes=2),
            gaps, "3" * 64, True,
        )
        incomplete = replace(scenario, gaps=gaps[:-1])
        with self.assertRaises(StressVerificationError):
            project_gap_stress(
                snapshot, incomplete, expected_scope=SCOPE, expected_revision=REVISION,
                expected_snapshot_digest=snapshot.sha256,
                expected_scenario_digest=incomplete.sha256, now=T + timedelta(seconds=1),
            )
        non_adverse = scenario
        with self.assertRaises(StressVerificationError):
            project_gap_stress(
                snapshot, non_adverse, expected_scope=SCOPE, expected_revision=REVISION,
                expected_snapshot_digest=snapshot.sha256,
                expected_scenario_digest=non_adverse.sha256, now=T + timedelta(seconds=1),
            )

    def test_unknown_haircut_liability_and_expired_or_unverified_data_fail_closed(self):
        scenario = HaircutLiabilityScenario(
            1, "haircut-unknown", SCOPE, REVISION, T, T + timedelta(minutes=2),
            D("100"), D("30"), None, D("0"), D("0"), "4" * 64, True,
        )
        with self.assertRaises(StressVerificationError):
            project_haircut_liability(
                scenario, expected_scope=SCOPE, expected_revision=REVISION,
                expected_scenario_digest=scenario.sha256, now=T + timedelta(seconds=1),
            )

        known = replace(scenario, liability_aud=D("40"))
        for bad in (replace(known, verified=False),
                    replace(known, expires_at=T + timedelta(seconds=1))):
            with self.subTest(scenario=bad), self.assertRaises(StressVerificationError):
                project_haircut_liability(
                    bad, expected_scope=SCOPE, expected_revision=REVISION,
                    expected_scenario_digest=bad.sha256, now=T + timedelta(seconds=1),
                )

    def test_exact_results_do_not_depend_on_decimal_context(self):
        snapshot = snapshot_fixture((("BTC/AUD", "5", "500", "500", "25"),))
        scenario = market_scenario(snapshot, {"bucket-1": "30"})
        expected = project_market(snapshot, scenario)
        with localcontext() as context:
            context.prec = 2
            actual = project_market(snapshot, scenario)
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()

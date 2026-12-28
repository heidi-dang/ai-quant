"""Exact synthetic portfolio projection and abstention regressions (WP55/G18)."""

from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_disposal import derive_disposals
from ai_quant.paper_exposure import (
    CorrelationAssignment, ExposureEvidence, HeldExposure, PendingExposure,
)
from ai_quant.paper_portfolio_report import (
    EvidenceBasis, PortfolioReason, PortfolioStatus, project_portfolio,
)
from ai_quant.paper_positions import derive_positions
from ai_quant.paper_risk_snapshot import (
    BalanceEvidence, PaperRiskSnapshotEvidence, PendingCommitment, PositionObservation,
)
from tests.financial import test_paper_disposal as fifo


D = Decimal
T = fifo.T
SCOPE = fifo.SCOPE
NOW = T + timedelta(seconds=30)
BUYS = (
    fifo.buy(),
    fifo.buy(2, qty="2", price="30", fee="0.02", cash="60.02", start=3),
)
SALE = fifo.sale(qty="4", price="40", fee="0.20", gross="160")


def make_evidence(*, buys=BUYS, sales=(SALE,), pending=True, opening=D("1000"),
                  liabilities=D("5"), upper_price=D("40"), observed_at=T):
    positions_evidence = derive_positions(SCOPE, buys)
    acquisitions = {row.order_id: row for row in positions_evidence.acquisitions}
    held_rows = []
    positions = []
    for position in positions_evidence.positions:
        orders = [acquisitions[order_id] for order_id in position.order_ids]
        for acquisition in orders:
            held_rows.append(HeldExposure(
                SCOPE, 1, observed_at, acquisition.order_id, acquisition.venue,
                acquisition.symbol, "held-group", acquisition.quantity,
                acquisition.principal_cost_aud, upper_price, D("1.25"), observed_at,
                positions_evidence.evidence_digest, "c" * 64,
            ))
        positions.append(PositionObservation(
            SCOPE, 1, observed_at, position.symbol, position.order_ids,
            position.quantity, position.principal_cost_aud, position.fees_aud,
            position.cost_basis_aud + D("5"),
            D("1.25") * len(position.order_ids), observed_at,
            positions_evidence.evidence_digest, "d" * 64,
        ))
    pending_rows = []
    commitments = []
    if pending:
        pending_rows.append(PendingExposure(
            SCOPE, 1, observed_at, "pending-1", "synthetic-fifo", "OTHER/AUD",
            "pending-group", D("1"), D("30"), D("29"), D("0.10"), "a" * 64,
        ))
        commitments.append(PendingCommitment(
            SCOPE, 1, observed_at, "pending-1", "OTHER/AUD", "pending-group",
            D("30.10"), D("1.10"), "a" * 64,
        ))
    consumed = positions_evidence.total_cost_basis_aud
    reserved = sum((row.remaining_cash_aud for row in commitments), D("0"))
    gross_cash = opening - consumed
    balance = BalanceEvidence(
        SCOPE, 1, observed_at, opening, gross_cash, consumed, reserved,
        gross_cash - reserved, liabilities, "b" * 64,
    )
    snapshot = PaperRiskSnapshotEvidence(
        1, SCOPE, 1, observed_at, balance, tuple(commitments), tuple(positions),
        True, False, False, "e" * 64,
    )
    symbols = sorted({row.symbol for row in held_rows + pending_rows})
    correlations = tuple(CorrelationAssignment(
        SCOPE, 1, observed_at, symbol, "shared", "1" * 64, True,
    ) for symbol in symbols)
    exposure = ExposureEvidence(
        1, SCOPE, 1, observed_at, snapshot.sha256,
        tuple(sorted(pending_rows, key=lambda row: row.order_id)),
        tuple(sorted(held_rows, key=lambda row: row.order_id)),
        correlations,
    )
    disposal = derive_disposals(SCOPE, buys, sales)
    return snapshot, exposure, disposal


def project(evidence, **overrides):
    snapshot, exposure, disposal = evidence
    values = dict(
        expected_scope=SCOPE, expected_revision=1,
        expected_snapshot_digest=snapshot.sha256,
        expected_exposure_digest=exposure.sha256,
        expected_disposal_digest=disposal.evidence_digest,
        now=NOW,
    )
    values.update(overrides)
    return project_portfolio(snapshot, exposure, disposal, **values)


class PortfolioProjectionTests(unittest.TestCase):
    def test_exact_aggregate_and_separated_hypothetical_disposal(self):
        snapshot, exposure, disposal = make_evidence()
        result = project((snapshot, exposure, disposal))
        self.assertEqual(result.status, PortfolioStatus.COMPLETE)
        self.assertTrue(result.available)
        self.assertFalse(result.abstained)
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.scope, SCOPE)
        self.assertEqual(result.revision, 1)
        self.assertEqual(result.observed_at, T)
        self.assertEqual(result.checked_at, NOW)
        self.assertEqual(result.snapshot_sha256, snapshot.sha256)
        self.assertEqual(result.exposure_sha256, exposure.sha256)
        self.assertEqual(result.disposal_sha256, disposal.evidence_digest)
        self.assertEqual(len(result.projection_digest), 64)

        actual = result.actual
        self.assertEqual(actual.basis, EvidenceBasis.ACTUAL)
        self.assertEqual(actual.opening_cash_aud, D("1000"))
        self.assertEqual(actual.cash_balance_aud, D("879.97"))
        self.assertEqual(actual.consumed_cash_aud, D("120.03"))
        self.assertEqual(actual.reserved_cash_aud, D("30.10"))
        self.assertEqual(actual.available_cash_before_liabilities_aud, D("849.87"))
        self.assertEqual(actual.available_cash_aud, D("844.87"))
        self.assertEqual(actual.outstanding_liabilities_aud, D("5"))
        self.assertEqual(actual.committed_capital_aud, D("150.13"))
        self.assertEqual(actual.equity_aud, D("1000"))
        self.assertEqual(actual.principal_cost_aud, D("120"))
        self.assertEqual(actual.paid_fees_aud, D("0.03"))
        self.assertEqual(actual.total_cost_basis_aud, D("120.03"))
        self.assertEqual(actual.conservative_position_value_aud, D("125.03"))
        self.assertEqual(actual.planned_loss_aud, D("3.60"))
        self.assertEqual(actual.pending_order_ids, ("pending-1",))
        self.assertEqual(len(actual.positions), 1)
        position = actual.positions[0]
        self.assertEqual(position.symbol, "TEST/AUD")
        self.assertEqual(position.quantity, D("5"))
        self.assertEqual(position.cost_basis_aud, D("120.03"))
        self.assertEqual(position.conservative_value_aud, D("125.03"))
        self.assertEqual(position.planned_loss_aud, D("2.50"))
        self.assertEqual(len(position.order_ids), 2)
        self.assertFalse(hasattr(actual, "realized_pnl_aud"))
        self.assertEqual(actual.exposure.basis, EvidenceBasis.ACTUAL)
        self.assertEqual(actual.exposure.held_notional_aud, D("200"))
        self.assertEqual(actual.exposure.pending_notional_aud, D("30"))
        self.assertEqual(actual.exposure.gross_notional_aud, D("230"))
        self.assertEqual(actual.exposure.net_notional_aud, D("230"))
        self.assertEqual(actual.exposure.planned_loss_aud, D("3.60"))
        self.assertEqual(actual.exposure.bucket_planned_loss_aud,
                         (("shared", D("3.60")),))

        hypothetical = result.hypothetical
        self.assertEqual(hypothetical.basis, EvidenceBasis.HYPOTHETICAL)
        self.assertEqual(hypothetical.disposal_count, 1)
        self.assertEqual(hypothetical.remaining_lot_count, 1)
        self.assertEqual(hypothetical.gross_proceeds_aud, D("160"))
        self.assertEqual(hypothetical.disposal_fees_aud, D("0.20"))
        self.assertEqual(hypothetical.realized_pnl_aud, D("69.78"))
        self.assertEqual(hypothetical.remaining_cost_basis_aud, D("30.01"))
        # The hypothetical sale has not reduced actual cost basis or added cash.
        self.assertEqual(actual.cash_balance_aud, D("879.97"))
        self.assertEqual(actual.total_cost_basis_aud, D("120.03"))
        with self.assertRaises(FrozenInstanceError):
            actual.cash_balance_aud = D("0")
        self.assertEqual(project((snapshot, exposure, disposal)), result)

    def test_actual_section_is_invariant_to_hypothetical_disposal_scenario(self):
        snapshot, exposure, disposal = make_evidence()
        with_sale = project((snapshot, exposure, disposal))
        no_sale = derive_disposals(SCOPE, BUYS, ())
        without_sale = project((snapshot, exposure, no_sale),
                               expected_disposal_digest=no_sale.evidence_digest)
        self.assertTrue(with_sale.available and without_sale.available)
        self.assertEqual(with_sale.actual, without_sale.actual)
        self.assertEqual(with_sale.hypothetical.realized_pnl_aud, D("69.78"))
        self.assertEqual(without_sale.hypothetical.realized_pnl_aud, D("0"))
        self.assertEqual(without_sale.hypothetical.remaining_cost_basis_aud,
                         D("120.03"))
        self.assertNotEqual(with_sale.projection_digest, without_sale.projection_digest)
        self.assertNotEqual(with_sale.disposal_sha256, without_sale.disposal_sha256)

    def test_digest_binds_scope_time_and_all_evidence(self):
        snapshot, exposure, disposal = make_evidence()
        first = project((snapshot, exposure, disposal))
        later = project((snapshot, exposure, disposal), now=NOW + timedelta(seconds=1))
        self.assertNotEqual(first.projection_digest, later.projection_digest)
        changed_exposure = replace(exposure, correlations=tuple(
            replace(row, bucket_id="other-bucket") for row in exposure.correlations))
        rebound = project((snapshot, changed_exposure, disposal),
                          expected_exposure_digest=changed_exposure.sha256)
        self.assertEqual(first.actual.cash_balance_aud, rebound.actual.cash_balance_aud)
        self.assertNotEqual(first.projection_digest, rebound.projection_digest)
        bad_scope = project((snapshot, exposure, disposal),
                            expected_scope=Scope("other", Environment.PAPER))
        self.assertEqual(bad_scope.status, PortfolioStatus.ABSTAINED)
        self.assertNotEqual(first.projection_digest, bad_scope.projection_digest)

    def test_unknown_and_incomplete_flags_abstain_with_no_returns(self):
        snapshot, exposure, disposal = make_evidence()
        cases = []
        for changes in ({"reconciled": False}, {"unknown_commitments": True},
                        {"unknown_liabilities": True}):
            changed = replace(snapshot, **changes)
            cases.append(((changed, exposure, disposal),
                          dict(expected_snapshot_digest=changed.sha256)))
        unverified = replace(exposure, correlations=tuple(
            replace(row, verified=False) for row in exposure.correlations))
        cases.append(((snapshot, unverified, disposal),
                      dict(expected_exposure_digest=unverified.sha256)))
        uncovered = replace(exposure, correlations=())
        cases.append(((snapshot, uncovered, disposal),
                      dict(expected_exposure_digest=uncovered.sha256)))
        unknown_disposal = derive_disposals(SCOPE, (), (SALE,))
        self.assertFalse(unknown_disposal.known)
        cases.append(((snapshot, exposure, unknown_disposal), {}))
        for evidence, overrides in cases:
            with self.subTest(evidence=evidence, overrides=overrides):
                result = project(evidence, **overrides)
                self.assertEqual(result.status, PortfolioStatus.ABSTAINED)
                self.assertTrue(result.abstained)
                self.assertFalse(result.available)
                self.assertIsNone(result.actual)
                self.assertIsNone(result.hypothetical)
                self.assertIn(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE,
                              result.reasons)
                self.assertEqual(len(result.projection_digest), 64)

    def test_stale_future_and_inconsistent_evidence_abstains(self):
        snapshot, exposure, disposal = make_evidence()
        stale_now = project((snapshot, exposure, disposal),
                            now=T + timedelta(seconds=61))
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, stale_now.reasons)
        future_now = project((snapshot, exposure, disposal),
                             now=T - timedelta(seconds=1))
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, future_now.reasons)
        for result in (stale_now, future_now):
            self.assertEqual(result.status, PortfolioStatus.ABSTAINED)
            self.assertIsNone(result.actual)
            self.assertIsNone(result.hypothetical)

        stale_valuation = replace(
            snapshot,
            positions=tuple(replace(row, valuation_observed_at=T - timedelta(seconds=61))
                            for row in snapshot.positions),
        )
        result = project((stale_valuation, exposure, disposal),
                         expected_snapshot_digest=stale_valuation.sha256)
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        stale_mark = replace(
            exposure,
            held=tuple(replace(row, mark_observed_at=T - timedelta(seconds=31))
                       for row in exposure.held),
        )
        result = project((snapshot, stale_mark, disposal),
                         expected_exposure_digest=stale_mark.sha256)
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        future_sale = fifo.sale(qty="4", price="40", fee="0.20", gross="160", start=40)
        future_disposal = derive_disposals(SCOPE, BUYS, (future_sale,))
        self.assertTrue(future_disposal.known)
        result = project((snapshot, exposure, future_disposal))
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, result.reasons)
        self.assertIsNone(result.hypothetical)

        broken_balance = replace(snapshot.balance,
                                 cash_balance_aud=snapshot.balance.cash_balance_aud + D("1"))
        broken_snapshot = replace(snapshot, balance=broken_balance)
        result = project((broken_snapshot, exposure, disposal),
                         expected_snapshot_digest=broken_snapshot.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        forged_disposal = replace(disposal, realized_pnl_aud=D("999"),
                                  evidence_digest="f" * 64)
        result = project((snapshot, exposure, forged_disposal),
                         expected_disposal_digest="f" * 64)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.hypothetical)

    def test_exposure_and_disposal_must_reconcile_to_snapshot(self):
        snapshot, exposure, disposal = make_evidence()
        changed_held = replace(
            exposure,
            held=tuple(replace(row, planned_loss_aud=D("9")) if index == 0 else row
                       for index, row in enumerate(exposure.held)),
        )
        result = project((snapshot, changed_held, disposal),
                         expected_exposure_digest=changed_held.sha256)
        self.assertEqual(result.status, PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

        subset_disposal = derive_disposals(SCOPE, (BUYS[0],), ())
        self.assertTrue(subset_disposal.known)
        result = project((snapshot, exposure, subset_disposal))
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

        unlinked = replace(exposure, snapshot_sha256="0" * 64)
        result = project((snapshot, unlinked, disposal),
                         expected_exposure_digest=unlinked.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

    def test_scope_revision_and_independent_digest_pins(self):
        snapshot, exposure, disposal = make_evidence()
        for overrides, reason in (
            ({"expected_scope": Scope("other", Environment.PAPER)},
             PortfolioReason.SCOPE_MISMATCH),
            ({"expected_revision": 2}, PortfolioReason.REVISION_MISMATCH),
            ({"expected_snapshot_digest": "0" * 64}, PortfolioReason.DIGEST_MISMATCH),
            ({"expected_exposure_digest": "0" * 64}, PortfolioReason.DIGEST_MISMATCH),
            ({"expected_disposal_digest": "0" * 64}, PortfolioReason.DIGEST_MISMATCH),
        ):
            with self.subTest(overrides=overrides):
                result = project((snapshot, exposure, disposal), **overrides)
                self.assertEqual(result.status, PortfolioStatus.ABSTAINED)
                self.assertIn(reason, result.reasons)
                self.assertIsNone(result.actual)
                self.assertIsNone(result.hypothetical)
        mismatched_scope = replace(disposal, scope=Scope("other", Environment.PAPER))
        result = project((snapshot, exposure, mismatched_scope))
        self.assertIn(PortfolioReason.SCOPE_MISMATCH, result.reasons)
        self.assertIsNone(result.actual)

    def test_invalid_arguments_and_malformed_pins_raise(self):
        snapshot, exposure, disposal = make_evidence()
        with self.assertRaises(ValueError):
            project((snapshot, exposure, disposal), expected_snapshot_digest="bad")
        with self.assertRaises(ValueError):
            project((snapshot, exposure, disposal),
                    expected_scope=Scope("fixture", Environment.DEMO))
        with self.assertRaises(ValueError):
            project((snapshot, exposure, disposal), expected_revision=0)
        with self.assertRaises(ValueError):
            project((snapshot, exposure, disposal), now=T.replace(tzinfo=None))
        pins = dict(
            expected_scope=SCOPE, expected_revision=1,
            expected_snapshot_digest=snapshot.sha256,
            expected_exposure_digest=exposure.sha256,
            expected_disposal_digest=disposal.evidence_digest, now=NOW,
        )
        for invalid in (
            (object(), exposure, disposal),
            (snapshot, object(), disposal),
            (snapshot, exposure, object()),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                project_portfolio(*invalid, **pins)

    def test_sixteen_decimal_evidence_and_ambient_context_independence(self):
        buy = fifo.buy(qty="0.12345678", price="19.12345678", fee="0.00000001",
                       cash="2.3609204065279684")
        sale = fifo.sale(qty="0.12345678", price="20.12345678",
                         gross="2.4843771765279684", fee="0.00000001")
        evidence = make_evidence(buys=(buy,), sales=(sale,), pending=False,
                                 liabilities=D("0"), upper_price=D("100"))
        normal = project(evidence)
        self.assertTrue(normal.available)
        self.assertEqual(normal.actual.cash_balance_aud, D("997.6390795934720316"))
        self.assertEqual(normal.actual.total_cost_basis_aud, D("2.3609204065279684"))
        self.assertEqual(normal.hypothetical.realized_pnl_aud, D("0.12345676"))
        self.assertEqual(normal.actual.exposure.gross_notional_aud,
                         D("12.345678"))
        with localcontext() as context:
            context.prec = 3
            result = project(evidence)
        self.assertEqual(result, normal)

    def test_snapshot_and_exposure_component_scope_and_identity_reconcile(self):
        snapshot, exposure, disposal = make_evidence()

        other_scope = Scope("other", Environment.PAPER)
        changed_balance = replace(snapshot.balance, scope=other_scope)
        changed_snapshot = replace(snapshot, balance=changed_balance)
        result = project((changed_snapshot, exposure, disposal),
                         expected_snapshot_digest=changed_snapshot.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        changed_pending = replace(
            exposure.pending[0], position_group_id="different-group")
        changed_exposure = replace(exposure, pending=(changed_pending,))
        result = project((snapshot, changed_exposure, disposal),
                         expected_exposure_digest=changed_exposure.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        duplicate_pending = replace(
            exposure, pending=exposure.pending + exposure.pending)
        result = project((snapshot, duplicate_pending, disposal),
                         expected_exposure_digest=duplicate_pending.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        different_observation = replace(
            exposure, observed_at=T + timedelta(seconds=1))
        result = project((snapshot, different_observation, disposal),
                         expected_exposure_digest=different_observation.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        missing_pending = replace(exposure, pending=())
        result = project((snapshot, missing_pending, disposal),
                         expected_exposure_digest=missing_pending.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        extra_correlation = replace(
            exposure,
            correlations=exposure.correlations + (
                replace(exposure.correlations[0], symbol="EXTRA/AUD"),
            ),
        )
        result = project((snapshot, extra_correlation, disposal),
                         expected_exposure_digest=extra_correlation.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

    def test_correlations_must_be_unique_and_current_for_their_symbols(self):
        snapshot, exposure, disposal = make_evidence()
        duplicate = replace(
            exposure, correlations=exposure.correlations + exposure.correlations[:1])
        result = project((snapshot, duplicate, disposal),
                         expected_exposure_digest=duplicate.sha256)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        stale = replace(
            exposure,
            correlations=tuple(
                replace(row, observed_at=T - timedelta(seconds=61))
                for row in exposure.correlations),
        )
        result = project((snapshot, stale, disposal),
                         expected_exposure_digest=stale.sha256)
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

        future_relative_to_exposure = replace(
            exposure,
            correlations=tuple(
                replace(row, observed_at=T + timedelta(seconds=1))
                for row in exposure.correlations),
        )
        result = project((snapshot, future_relative_to_exposure, disposal),
                         expected_exposure_digest=future_relative_to_exposure.sha256)
        self.assertIn(PortfolioReason.STALE_OR_FUTURE_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)

    def test_receipt_malformed_fields_and_arithmetic_abstain(self):
        snapshot, exposure, disposal = make_evidence()
        receipt = disposal.disposals[0]
        cases = (
            object(),
            replace(receipt, disposal_id="not-a-uuid"),
            replace(receipt, disposal_id="00000000-0000-0000-0000-000000000000"),
            replace(receipt, evidence_digest="A" * 64),
            replace(receipt, venue="venue"),
            replace(receipt, symbol="AUD/AUD"),
            replace(receipt, instrument_digest="bad"),
            replace(receipt, terminal_status="unknown"),
            replace(receipt, terminal_at=T.replace(tzinfo=None)),
            replace(receipt, gross_proceeds_aud=1),
            replace(receipt, gross_proceeds_aud=D("NaN")),
            replace(receipt, gross_proceeds_aud=D("1e-17")),
            replace(receipt, disposal_fees_aud=D("-0")),
            replace(receipt, gross_proceeds_aud=D("1000000000000000000000000000001")),
            replace(receipt, quantity=D("-1")),
            replace(receipt, quantity=D("0")),
            replace(receipt, matches=[]),
            replace(receipt, matches=(object(),)),
            replace(receipt, net_proceeds_aud=D("159.79")),
            replace(receipt, quantity=D("3")),
            replace(receipt, cost_basis_aud=D("90.01")),
            replace(
                receipt,
                matches=(replace(receipt.matches[0], allocated_fees_aud=D("0.02")),
                         receipt.matches[1]),
            ),
            replace(
                receipt,
                matches=(replace(receipt.matches[0], acquisition_fill_id="bad id"),
                         receipt.matches[1]),
            ),
        )
        for malformed in cases:
            with self.subTest(malformed=malformed):
                changed = replace(disposal, disposals=(malformed,))
                result = project((snapshot, exposure, changed))
                self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
                self.assertIsNone(result.actual)
                self.assertIsNone(result.hypothetical)

    def test_remaining_lot_malformed_and_unlinked_basis_abstains(self):
        snapshot, exposure, disposal = make_evidence()
        lot = disposal.remaining_lots[0]
        cases = (
            object(),
            replace(lot, acquisition_order_id="bad id"),
            replace(lot, scope=Scope("other", Environment.PAPER)),
            replace(lot, venue="venue"),
            replace(lot, symbol="AUD/AUD"),
            replace(lot, instrument_digest="bad"),
            replace(lot, acquired_at=T.replace(tzinfo=None)),
            replace(lot, original_quantity=D("0")),
            replace(lot, remaining_quantity=D("3")),
            replace(lot, confirmed_at=T - timedelta(seconds=1)),
        )
        for malformed in cases:
            with self.subTest(malformed=malformed):
                changed = replace(disposal, remaining_lots=(malformed,))
                result = project((snapshot, exposure, changed))
                self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
                self.assertIsNone(result.actual)
                self.assertIsNone(result.hypothetical)

        unlinked = replace(lot, acquisition_order_id="unknown-order")
        changed = replace(disposal, remaining_lots=(unlinked,))
        result = project((snapshot, exposure, changed))
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.hypothetical)

    def test_receipt_matches_must_link_to_actual_acquisition_identity(self):
        snapshot, exposure, disposal = make_evidence()
        receipt = disposal.disposals[0]
        match = receipt.matches[0]
        bad_match = replace(match, acquisition_order_id="unknown-order")
        changed_receipt = replace(receipt, matches=(bad_match,) + receipt.matches[1:])
        changed = replace(disposal, disposals=(changed_receipt,))
        result = project((snapshot, exposure, changed))
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

    def test_disposal_report_metadata_and_totals_are_validated(self):
        snapshot, exposure, disposal = make_evidence()
        cases = (
            replace(disposal, evidence_digest=None),
            replace(disposal, evidence_digest="invalid"),
            replace(disposal, unknown_reason="unexpected"),
            replace(disposal, rounding_policy="different"),
            replace(disposal, acquisition_evidence_digest=None),
            replace(disposal, remaining_cost_basis_aud=1),
            replace(disposal, realized_pnl_aud=1),
            replace(disposal, disposals=[]),
            replace(disposal, remaining_lots=[]),
            replace(disposal, remaining_cost_basis_aud=D("30.02")),
        )
        for malformed in cases:
            with self.subTest(malformed=malformed):
                result = project(
                    (snapshot, exposure, malformed),
                    expected_disposal_digest=disposal.evidence_digest,
                )
                self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
                self.assertIsNone(result.actual)
                self.assertIsNone(result.hypothetical)

    def test_unknown_provenance_and_immutable_projection_receipt(self):
        snapshot, exposure, disposal = make_evidence()
        unknown_type = replace(disposal, known=1)
        result = project((snapshot, exposure, unknown_type))
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIn(PortfolioReason.UNKNOWN_OR_INCOMPLETE_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

        incomplete = replace(disposal, acquisition_evidence_digest=None)
        result = project((snapshot, exposure, incomplete))
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

        complete = project((snapshot, exposure, disposal))
        self.assertTrue(complete.available)
        with self.assertRaises(FrozenInstanceError):
            complete.projection_digest = "0" * 64
        with self.assertRaises(FrozenInstanceError):
            complete.hypothetical.realized_pnl_aud = D("0")
        self.assertEqual(project((snapshot, exposure, disposal)), complete)


if __name__ == "__main__":
    unittest.main()

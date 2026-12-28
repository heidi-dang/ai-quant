"""Regressions for independent FIFO receipt binding and conservation."""
from dataclasses import replace
from decimal import Decimal
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.paper_disposal import _plain
from ai_quant.paper_portfolio_report import PortfolioReason, PortfolioStatus
from tests.test_paper_portfolio_report import make_evidence, project
from tests.financial import test_paper_disposal as fifo

D=Decimal


def repin_report(report):
    """Independent canonical v1 producer format, not a portfolio helper."""
    return replace(report,evidence_digest=canonical_hash({
        "schema_version":1,"kind":"hypothetical_disposal_accounting",
        "scope":_plain(report.scope),"acquisition_evidence_digest":report.acquisition_evidence_digest,
        "rounding_policy":report.rounding_policy,"disposals":_plain(report.disposals),
        "remaining_lots":_plain(report.remaining_lots),
        "remaining_cost_basis_aud":format(report.remaining_cost_basis_aud,"f"),
        "realized_pnl_aud":format(report.realized_pnl_aud,"f"),
    }))


class PaperPortfolioIntegrityTests(unittest.TestCase):
    def test_changed_receipt_cannot_keep_original_hash_or_expected_pin(self):
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        modified=replace(receipt,gross_proceeds_aud=receipt.gross_proceeds_aud+D(100),
            net_proceeds_aud=receipt.net_proceeds_aud+D(100),
            realized_pnl_aud=receipt.realized_pnl_aud+D(100))
        forged=replace(disposal,disposals=(modified,),realized_pnl_aud=modified.realized_pnl_aud)
        for candidate in (forged,repin_report(forged)):
            with self.subTest(candidate=candidate):
                result=project((snapshot,exposure,candidate),expected_disposal_digest=disposal.evidence_digest)
                self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
                self.assertIn(PortfolioReason.DIGEST_MISMATCH,result.reasons)
                self.assertIsNone(result.hypothetical)

    def test_rehashed_disposal_must_bind_exact_acquisition_evidence(self):
        snapshot,exposure,disposal=make_evidence()
        forged=repin_report(replace(disposal,acquisition_evidence_digest="f"*64))
        result=project((snapshot,exposure,forged))
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)

    def test_negative_net_proceeds_are_valid_signed_hypothetical_loss(self):
        sale=fifo.sale(qty="4",price="1",fee="5",gross="4")
        evidence=make_evidence(sales=(sale,))
        result=project(evidence)
        self.assertTrue(result.available)
        self.assertEqual(result.hypothetical.realized_pnl_aud,D("-91.02"))
        self.assertEqual(result.actual.cash_balance_aud,D("879.97"))
        self.assertEqual(result.actual.total_cost_basis_aud,D("120.03"))

    def test_rehashed_partial_lot_must_conserve_quantity_principal_fee(self):
        snapshot,exposure,disposal=make_evidence()
        lot=disposal.remaining_lots[0]
        for changed in (replace(lot,remaining_quantity=lot.remaining_quantity+D("0.1")),
                        replace(lot,remaining_principal_aud=lot.remaining_principal_aud-D("1")),
                        replace(lot,remaining_fees_aud=lot.remaining_fees_aud-D("0.001"))):
            forged=repin_report(replace(disposal,remaining_lots=(changed,),
                remaining_cost_basis_aud=changed.remaining_principal_aud+changed.remaining_fees_aud))
            result=project((snapshot,exposure,forged))
            self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
            self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)

    def test_rehashed_match_identity_cannot_swap_same_symbol_acquisition_orders(self):
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        full,partial=receipt.matches
        # A fully exhausted lot can otherwise masquerade as another same-symbol
        # order while symbol-wide totals remain identical.
        changed=replace(full,acquisition_order_id=partial.acquisition_order_id)
        forged=repin_report(replace(disposal,disposals=(replace(receipt,matches=(changed,partial)),)))
        result=project((snapshot,exposure,forged))
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)

    def test_rehashed_partial_basis_cannot_change_instrument_or_proportional_allocation(self):
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        changed=repin_report(replace(disposal,disposals=(replace(receipt,instrument_digest="f"*64),)))
        result=project((snapshot,exposure,changed))
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)
        lot=disposal.remaining_lots[0]
        full,partial=receipt.matches
        # Preserve quantity, total original cost, receipt total cost and net
        # result while redistributing principal between acquisition fills.
        full=replace(full,allocated_principal_aud=full.allocated_principal_aud-D("1"))
        partial=replace(partial,allocated_principal_aud=partial.allocated_principal_aud+D("1"))
        changed_lot=replace(lot,remaining_principal_aud=lot.remaining_principal_aud-D("1"))
        forged=repin_report(replace(disposal,disposals=(replace(receipt,matches=(full,partial)),),
            remaining_lots=(changed_lot,),remaining_cost_basis_aud=changed_lot.remaining_principal_aud+
            changed_lot.remaining_fees_aud))
        result=project((snapshot,exposure,forged))
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)

    def test_cumulative_floor_required_even_when_all_other_totals_conserve(self):
        snapshot,exposure,disposal=make_evidence()
        lot=disposal.remaining_lots[0]
        receipt=disposal.disposals[0]
        exhausted,partial=receipt.matches
        quantum=D("0.0000000000000001")
        partial=replace(partial,allocated_fees_aud=partial.allocated_fees_aud+quantum)
        changed_lot=replace(lot,remaining_fees_aud=lot.remaining_fees_aud-quantum)
        receipt=replace(receipt,matches=(exhausted,partial),cost_basis_aud=receipt.cost_basis_aud+quantum,
                        realized_pnl_aud=receipt.realized_pnl_aud-quantum)
        forged=repin_report(replace(disposal,disposals=(receipt,),remaining_lots=(changed_lot,),
            remaining_cost_basis_aud=disposal.remaining_cost_basis_aud-quantum,
            realized_pnl_aud=disposal.realized_pnl_aud-quantum))
        result=project((snapshot,exposure,forged))
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)

    def test_valid_fractional_lot_cumulative_floor_under_low_decimal_context(self):
        from decimal import localcontext
        buy=fifo.buy(qty="3",price="20",fee="0.01",cash="60.01")
        sale=fifo.sale(qty="1",price="25",fee="0.01",gross="25")
        evidence=make_evidence(buys=(buy,),sales=(sale,),pending=False)
        result=project(evidence)
        self.assertTrue(result.available)
        self.assertEqual(result.hypothetical.remaining_cost_basis_aud,D("40.0066666666666667"))
        with localcontext() as context:
            context.prec=2
            self.assertEqual(project(evidence),result)

    def assert_inconsistent(self,evidence,**overrides):
        result=project(evidence,**overrides)
        self.assertEqual(result.status,PortfolioStatus.ABSTAINED)
        self.assertIn(PortfolioReason.INCONSISTENT_EVIDENCE,result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.hypothetical)

    def test_duplicate_snapshot_headers_and_pending_held_identity(self):
        snapshot,exposure,disposal=make_evidence()
        for changed in (
            replace(snapshot,commitments=snapshot.commitments*2),
            replace(snapshot,positions=snapshot.positions*2),
            replace(snapshot,commitments=(replace(snapshot.commitments[0],
                order_id=snapshot.positions[0].order_ids[0]),)),
        ):
            with self.subTest(changed=changed):
                self.assert_inconsistent((changed,replace(exposure,snapshot_sha256=changed.sha256),disposal))

    def test_exposure_amount_and_acquisition_digest_independently_reconcile(self):
        snapshot,exposure,disposal=make_evidence()
        for changed in (
            replace(exposure,pending=(replace(exposure.pending[0],quantity=D(2)),)),
            replace(exposure,held=(replace(exposure.held[0],position_evidence_sha256="a"*64),)+exposure.held[1:]),
        ):
            self.assert_inconsistent((snapshot,changed,disposal))

    def test_malformed_external_terminal_time_and_uuid_are_rejected(self):
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        for malformed in (replace(receipt,terminal_at="2026-01-01"),replace(receipt,disposal_id="x"*36)):
            self.assert_inconsistent((snapshot,exposure,replace(disposal,disposals=(malformed,))))

    def test_duplicate_receipt_lot_identity_and_disposal_order_collision(self):
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        for changed in (
            replace(disposal,disposals=(receipt,receipt)),
            replace(disposal,remaining_lots=disposal.remaining_lots*2),
            replace(disposal,disposals=(replace(receipt,disposal_id=snapshot.positions[0].order_ids[0]),)),
        ):
            self.assert_inconsistent((snapshot,exposure,repin_report(changed)))

    def test_cross_order_acquisition_fill_identity_cannot_repeat(self):
        snapshot,exposure,disposal=make_evidence(sales=())
        first,second=disposal.remaining_lots
        # All monetary and quantity totals remain intact. The external report
        # nonetheless asserts one acquisition fill as two independent orders.
        changed=replace(disposal,remaining_lots=(first,replace(second,
            acquisition_fill_id=first.acquisition_fill_id)))
        self.assert_inconsistent((snapshot,exposure,repin_report(changed)))

    def test_confirmation_after_disposal_and_reused_sell_buy_fill_identity(self):
        from datetime import timedelta
        snapshot,exposure,disposal=make_evidence()
        receipt=disposal.disposals[0]
        lot=disposal.remaining_lots[0]
        changed=replace(disposal,remaining_lots=(replace(lot,
            confirmed_at=receipt.terminal_at+timedelta(seconds=1)),))
        self.assert_inconsistent((snapshot,exposure,repin_report(changed)))
        changed=replace(disposal,disposals=(replace(receipt,matches=tuple(
            replace(match,disposal_fill_id=lot.acquisition_fill_id) for match in receipt.matches)),))
        self.assert_inconsistent((snapshot,exposure,repin_report(changed)))

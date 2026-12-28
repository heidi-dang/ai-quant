"""Synthetic financial contract edges and fail-closed evidence reconciliation."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_exposure import ExposureVerificationError
from ai_quant.paper_mandate import ApprovalReceipt, advance_mandate, initial_state
from ai_quant.paper_reconciliation import reconcile_terminal
from ai_quant.paper_valuation import ValuationVerificationError
from tests import test_paper_exposure as exposure
from tests import test_paper_mandate as mandates
from tests import test_paper_valuation as valuation
from tests.financial import test_paper_reconciliation as reconciliation

D = Decimal


class ExposureEvidenceEdges(unittest.TestCase):
    def test_malformed_held_amount_and_evidence_identity_are_rejected(self):
        row=exposure.held("held-1","BTC/AUD","group")
        for field,value,exception in (
            ("acquisition_principal_aud",20,TypeError),
            ("acquisition_principal_aud",D("NaN"),ValueError),
            ("planned_loss_aud",D("0.00000000000000001"),ValueError),
            ("position_evidence_sha256","A"*64,ValueError),
            ("mark_evidence_sha256","short",ValueError),
            ("revision",True,ValueError),
            ("revision",2**63,ValueError),
        ):
            with self.subTest(field=field,value=value),self.assertRaises(exception):
                replace(row,**{field:value})

    def test_untyped_or_unversioned_exposure_evidence_cannot_qualify(self):
        snapshot, evidence, candidate=exposure.fixture()
        assignment=evidence.correlations[0]
        for value in (1,"verified",None):
            with self.subTest(value=value),self.assertRaises(TypeError):
                replace(assignment,verified=value)
        for changes in ({"schema_version":True},{"schema_version":2},
                        {"pending":[]},{"held":(object(),)},{"correlations":list(evidence.correlations)}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(evidence,**changes)
        for changes in ({"mandate":None},{"proposal":object()},{"exposure_evidence":{}}):
            with self.subTest(changes=changes),self.assertRaises(TypeError):
                exposure.assess((snapshot,evidence,candidate),**changes)

    def test_duplicate_or_unsorted_pending_rows_never_increase_exposure(self):
        rows=(exposure.pending("a","BTC/AUD","g",entry="20",stop="19"),
              exposure.pending("b","ETH/AUD","h",entry="25",stop="24"))
        snapshot,evidence,candidate=exposure.fixture(rows)
        accepted=exposure.assess((snapshot,evidence,candidate))
        self.assertEqual(accepted.gross_notional_aud,D("105"))
        for pending_rows in (tuple(reversed(evidence.pending)),(evidence.pending[0],)*2):
            with self.subTest(rows=pending_rows),self.assertRaisesRegex(
                    ExposureVerificationError,"unique and sorted"):
                exposure.assess((snapshot,replace(evidence,pending=pending_rows),candidate))

    def test_held_and_pending_identities_must_match_independent_snapshot(self):
        p=exposure.pending("pending-a","BTC/AUD","g",entry="20",stop="19")
        h=exposure.held("held-b","ETH/AUD","h",principal="20",upper="25")
        snapshot,evidence,candidate=exposure.fixture((p,),(h,))
        self.assertEqual(exposure.assess((snapshot,evidence,candidate)).gross_notional_aud,D("105"))
        changed=replace(evidence,held=(replace(h,order_id=p.order_id),))
        with self.assertRaisesRegex(ExposureVerificationError,"identities overlap"):
            exposure.assess((snapshot,changed,candidate))
        for held_rows in ((),(replace(h,order_id="other"),)):
            with self.subTest(held_rows=held_rows),self.assertRaisesRegex(
                    ExposureVerificationError,"differ from reconciled acquisitions"):
                exposure.assess((snapshot,replace(evidence,held=held_rows),candidate))


class ReconciliationEvidenceEdges(unittest.TestCase):
    def test_canonical_snapshot_and_settlement_identities_are_required(self):
        _, observed=reconciliation.fixture()
        row=observed.settlements[0]
        for obj,field,value in (
            (observed,"snapshot_id","short"),
            (observed,"snapshot_id","00000000-0000-0000-0000-000000000000"),
            (row,"order_id","ABCDEF00-0000-0000-0000-000000000001"),
            (row,"replay_hash","A"*64),
            (observed,"position_evidence_digest","bad"),
            (row,"symbol","TEST/USD"),
            (observed.positions[0],"symbol","not-a-symbol"),
            (observed,"venue","not a venue"),
            (row,"terminal_status","open"),
        ):
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                replace(obj,**{field:value})

    def test_observed_state_does_not_coerce_untyped_or_incomplete_inputs(self):
        source, observed=reconciliation.fixture()
        for changes in ({"scope":"paper"},{"complete":1},{"unknown_commitments":"false"},
                        {"cash":{"available":"77.49875"}}):
            with self.subTest(changes=changes),self.assertRaises(TypeError):
                replace(observed,**changes)
        for scope,venue,snapshot in (
            (Scope("reconcile",Environment.DEMO),reconciliation.VENUE,observed),
            ("paper",reconciliation.VENUE,observed),
            (reconciliation.SCOPE,"real-venue",observed),
            (reconciliation.SCOPE,"synthetic-",observed),
            (reconciliation.SCOPE,reconciliation.VENUE,{}),
        ):
            with self.subTest(scope=scope,venue=venue),self.assertRaises((ValueError,TypeError)):
                reconcile_terminal(scope,venue,reconciliation.OPENING,(source,),snapshot,
                                   now=reconciliation.NOW)
        result=reconcile_terminal(reconciliation.SCOPE,reconciliation.VENUE,
            reconciliation.OPENING,(source,),observed,now=reconciliation.NOW)
        self.assertTrue(result.reconciled)
        self.assertEqual(result.discrepancies,())
        self.assertEqual(observed.cash.available_cash_aud+observed.cash.principal_spent_aud
                         +observed.cash.fees_aud,observed.cash.opening_cash_aud)


class ValuationEvidenceEdges(unittest.TestCase):
    def test_explicit_units_and_rate_direction_have_strict_types(self):
        for obj,changes,exception in (
            (valuation.REQUEST,{"quote":"usd"},ValueError),
            (valuation.REQUEST,{"quote":"$"},ValueError),
            (valuation.MARK,{"form":"linear_spot"},TypeError),
            (valuation.FX,{"lower_rate":D("2"),"upper_rate":D("1")},ValueError),
            (valuation.FX,{"verified":1},TypeError),
        ):
            with self.subTest(changes=changes),self.assertRaises(exception):
                replace(obj,**changes)

    def test_pinned_missing_fx_is_not_a_quote_only_success(self):
        quote_only=valuation.assess(valuation.USDT_REQUEST,valuation.USDT_MARK)
        self.assertFalse(quote_only.aud_assessed)
        self.assertIsNone(quote_only.gross_notional_aud)
        with self.assertRaisesRegex(ValuationVerificationError,"Expected FX record is unavailable"):
            valuation.assess(valuation.USDT_REQUEST,valuation.USDT_MARK,
                             expected_fx_digest=valuation.FX.sha256)
        verified=valuation.assess(valuation.USDT_REQUEST,valuation.USDT_MARK,valuation.FX)
        self.assertTrue(verified.aud_assessed)
        self.assertEqual(verified.liability_aud_upper,D("160"))

    def test_valuation_boundary_rejects_arbitrary_objects_before_calculation(self):
        for request,mark,fx in ((None,valuation.MARK,None),
                                (valuation.REQUEST,{},None),
                                (valuation.USDT_REQUEST,valuation.USDT_MARK,{})):
            with self.subTest(request=request,mark=mark),self.assertRaises(TypeError):
                valuation.assess_valuation(request,mark,fx=fx,
                    expected_mark_digest=valuation.MARK.sha256,now=valuation.T)


class MandateReceiptEdges(unittest.TestCase):
    def test_approval_receipt_requires_evidence_and_half_open_validity_window(self):
        approved=mandates.evidence()
        with self.assertRaises(TypeError):
            ApprovalReceipt(None,mandates.T)
        for recorded in (approved.approved_at-timedelta(microseconds=1),
                         approved.expires_at):
            with self.subTest(recorded=recorded),self.assertRaises(ValueError):
                ApprovalReceipt(approved,recorded)
        earliest=ApprovalReceipt(approved,approved.approved_at)
        latest=ApprovalReceipt(approved,approved.expires_at-timedelta(microseconds=1))
        self.assertTrue(earliest.consumed)
        self.assertTrue(latest.consumed)

    def test_immutable_approval_state_cannot_adopt_untyped_history(self):
        state=initial_state(mandates.MANDATE,now=mandates.T)
        for changes in ({"mandate":None},{"receipts":[]},{"clock_compromised":1},
                        {"receipts":(object(),)}):
            with self.subTest(changes=changes),self.assertRaises(TypeError):
                replace(state,**changes)
        self.assertEqual(state.receipts,())
        self.assertFalse(state.clock_compromised)

    def test_mandate_transition_and_consumption_reject_untyped_arguments(self):
        state=initial_state(mandates.MANDATE,now=mandates.T)
        for before,replacement in ((None,mandates.MANDATE),(state,{})):
            with self.subTest(before=before),self.assertRaises(TypeError):
                advance_mandate(before,replacement,now=mandates.T)
        for before,evidence in (({},mandates.evidence()),(state,object())):
            with self.subTest(before=before),self.assertRaises(TypeError):
                mandates.consume_approval(before,evidence,expected_scope=mandates.SCOPE,
                    expected_intent_digest=mandates.INTENT,
                    expected_intent_expires_at=mandates.EXPIRY,now=mandates.T)
        _, result=mandates.consume(state)
        self.assertTrue(result.newly_consumed)
        self.assertEqual(state.receipts,())


if __name__=="__main__":
    unittest.main()

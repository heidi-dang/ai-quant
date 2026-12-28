"""Regression coverage for scope, status and complete review evidence."""
from dataclasses import replace
from datetime import timedelta
import unittest

from ai_quant.domain import Environment
from ai_quant.paper_admin_view import AdminViewError
from ai_quant.paper_review_record import ReviewReceipt
from tests.test_paper_admin_view import (
    ADMIN_NOW, SCOPE, HEALTH_SCOPE, current_health, mandate, project, review_state,
    MandateStatus, ReviewRegistry, ReviewStatus, initial_review_state, initial_state,
)


class AdminIntegrityTests(unittest.TestCase):
    def test_inactive_mandate_never_reports_entry_ready(self):
        for value in (mandate(status=MandateStatus.PAUSED),
                      mandate(status=MandateStatus.REVOKED),
                      mandate(expires_at=ADMIN_NOW)):
            with self.subTest(status=value.status):
                view=project(mandate_value=value)
                self.assertFalse(view.capabilities.entry_review_ready)
                self.assertTrue(view.capabilities.reduction_review_ready)
                self.assertFalse(view.authorization_granted)

    def test_consumption_is_visible_and_exact_review_pin_required(self):
        state=review_state()
        receipt=ReviewReceipt(state.registry.records[0],state.last_checked_at)
        consumed=replace(state,receipts=(receipt,))
        self.assertNotEqual(project(review=state),project(review=consumed))
        self.assertFalse(project(review=state).reviews[0].consumed)
        self.assertTrue(project(review=consumed).reviews[0].consumed)
        from ai_quant.paper_admin_view import review_state_digest
        with self.assertRaises(AdminViewError):
            project(review=consumed,expected_review_state_digest=review_state_digest(state))

    def test_review_registry_cannot_claim_record_after_state_checkpoint(self):
        original=review_state()
        later=replace(original.registry.records[0],recorded_at=ADMIN_NOW)
        state=initial_review_state(ReviewRegistry((later,)),now=ADMIN_NOW-timedelta(seconds=1))
        with self.assertRaises(AdminViewError):
            project(review=state)

    def test_summary_import_rejects_invalid_identity_authority_and_freshness(self):
        from tests.test_paper_opportunity_report import make_report
        view=project(reports=(make_report(),))
        self.assertTrue(view.verify_digest())
        review=view.reviews[0]
        report=view.reports[0]
        with self.assertRaises(TypeError):
            view.mandate_values["capital_aud"]=0
        for changes in ({"status":"bad"},{"expires_at":review.recorded_at},
                        {"consumed":True,"status":"revoked"},{"digest":"broken"}):
            with self.subTest(changes=changes),self.assertRaises(AdminViewError):
                replace(review,**changes)
        for changes in ({"actionable":True},{"digest":"broken"},{"report_id":""}):
            with self.subTest(changes=changes),self.assertRaises(AdminViewError):
                replace(report,**changes)
        for changes in ({"actionable":True},{"cancel_protection":True},{"reasons":["unknown"]}):
            with self.subTest(changes=changes),self.assertRaises(AdminViewError):
                replace(view.capabilities,**changes)
        for changes in (
            {"schema_version":2},{"scope":replace(SCOPE,environment=Environment.HISTORICAL)},
            {"reviews":list(view.reviews)},{"reports":(object(),)},{"mandate_id":""},
            {"activated_at":ADMIN_NOW+timedelta(seconds=1)},{"status":"unrecognized"},
            {"status":"expired"},{"status":"paused"},{"reviews":(review,review)},
            {"reviews":(replace(review,stale=True),)},{"reports":(replace(report,stale=True),)},
        ):
            with self.subTest(changes=changes),self.assertRaises((AdminViewError,TypeError)):
                replace(view,**changes)

    def test_clock_revisions_and_bounded_review_evidence(self):
        approval=initial_state(mandate(),now=ADMIN_NOW)
        state=review_state()
        for changes in ({"approval_state":replace(approval,clock_compromised=True)},
                        {"review":replace(state,clock_compromised=True)},
                        {"review":replace(state,last_checked_at=ADMIN_NOW-timedelta(seconds=61))},
                        {"review":replace(state,last_checked_at=ADMIN_NOW+timedelta(seconds=1))},
                        {"mandate_value":replace(mandate(),activated_at=ADMIN_NOW+timedelta(seconds=1))}):
            with self.subTest(changes=changes),self.assertRaises(AdminViewError):
                project(**changes)
        record=state.registry.records[0]
        past=replace(record,recorded_at=ADMIN_NOW-timedelta(seconds=30),
                     expires_at=ADMIN_NOW-timedelta(seconds=1))
        stale=initial_review_state(ReviewRegistry((past,)),now=ADMIN_NOW)
        self.assertTrue(project(review=stale).reviews[0].stale)
        revised=replace(record,version=2,status=ReviewStatus.REVOKED,recorded_at=ADMIN_NOW)
        latest=initial_review_state(ReviewRegistry((record,revised)),now=ADMIN_NOW)
        self.assertEqual(project(review=latest).reviews[0].status,"revoked")
        many=tuple(replace(record,review_id=f"fixture-review-{i}") for i in range(129))
        bounded=initial_review_state(ReviewRegistry(many),now=ADMIN_NOW)
        with self.assertRaises(AdminViewError):
            project(review=bounded)

    def test_report_pins_duplicate_future_and_other_scope(self):
        from tests.test_paper_opportunity_report import make_report
        report=make_report()
        for changes in ({"reports":[report]},{"reports":(report,),"expected_report_digests":()},
                        {"reports":(report,),"expected_report_digests":("broken",)},
                        {"reports":(report,report)},
                        {"reports":(make_report(cutoff=ADMIN_NOW+timedelta(seconds=1)),)}):
            with self.subTest(changes=changes),self.assertRaises(AdminViewError):
                project(**changes)
        other=replace(SCOPE,sleeve="other")
        original=mandate()
        state=review_state(scope=other)
        with self.assertRaises(AdminViewError):
            project(mandate_value=replace(original,scope=other),review=state,
                    expected_scope=other,reports=(report,))

    def test_independent_health_and_eligibility_pins(self):
        from ai_quant.paper_admin_view import project_paper_admin, review_state_digest
        from ai_quant.paper_eligibility import EligibilityRegistry
        approval=initial_state(mandate(),now=ADMIN_NOW)
        state=review_state()
        eligibility,health=current_health()
        baseline=dict(approval_state=approval,review_state=state,expected_scope=SCOPE,
                      expected_mandate_digest=approval.mandate.sha256,
                      expected_review_state_digest=review_state_digest(state),
                      eligibility_registry=EligibilityRegistry((eligibility,)),
                      health_evidence=health,expected_health_scope=HEALTH_SCOPE,
                      expected_health_digest=health.sha256,terms_revision=eligibility.terms_revision,
                      expected_eligibility_version=eligibility.version,
                      expected_eligibility_digest=eligibility.sha256,reports=(),
                      expected_report_digests=(),now=ADMIN_NOW)
        for changes in ({"expected_scope":replace(SCOPE,environment=Environment.HISTORICAL)},
                        {"eligibility_registry":None},{"health_evidence":None},
                        {"expected_health_scope":None},{"expected_eligibility_version":2},
                        {"expected_health_digest":"1"*64},{"expected_review_state_digest":"broken"}):
            with self.subTest(changes=changes),self.assertRaises((AdminViewError,TypeError)):
                project_paper_admin(**{**baseline,**changes})
        with self.assertRaises(TypeError):
            review_state_digest(None)

    def test_detached_projection_rejects_noncanonical_utc_fold(self):
        view=project()
        with self.assertRaises(AdminViewError):
            replace(view,checked_at=view.checked_at.replace(fold=1))

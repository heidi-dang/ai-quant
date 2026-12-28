"""WP56 bounded, read-only PAPER administration projection regressions."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from ai_quant.domain import Environment, Mandate, Scope
from ai_quant.paper_degradation import (
    CapabilityHealth, HealthEvidence, ProtectionStatus,
)
from ai_quant.paper_eligibility import EligibilityRegistry, EligibilityScope
from ai_quant.paper_mandate import (
    ApprovalState, MandateStatus, PaperMandate, initial_state,
)
from ai_quant.paper_review_record import (
    HumanReviewRecord, ReviewRegistry, ReviewState, ReviewStatus,
    initial_state as initial_review_state,
)
from ai_quant.paper_admin_view import (
    AdminViewError, PaperAdminProjection, project_paper_admin, review_state_digest,
)
from tests.test_paper_eligibility import R, S
from tests.test_paper_opportunity_report import make_report


UTC = timezone.utc
T = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = Scope("fixture", Environment.PAPER)
ADMIN_NOW = T + timedelta(hours=2, seconds=20)
HEALTH_SCOPE = replace(S, environment=Environment.PAPER)


def mandate(*, status=MandateStatus.ACTIVE, expires_at=None):
    return PaperMandate(
        1, "mandate-fixture", SCOPE, 1, 1,
        Mandate.from_strings("0.72", "1250.00", "7.5", "0.8"),
        T, expires_at or ADMIN_NOW + timedelta(hours=1), status,
    )


def current_health(now=ADMIN_NOW, **changes):
    eligibility = replace(
        R, expires_at=now + timedelta(minutes=5),
    )
    evidence = HealthEvidence(
        HEALTH_SCOPE, now - timedelta(seconds=5), now + timedelta(seconds=20),
        eligibility.sha256, CapabilityHealth.HEALTHY, CapabilityHealth.HEALTHY,
        CapabilityHealth.HEALTHY, CapabilityHealth.HEALTHY,
        CapabilityHealth.HEALTHY, CapabilityHealth.HEALTHY, True,
        ProtectionStatus.QUALIFIED_REDUCTION, "c" * 64,
    )
    return eligibility, replace(evidence, **changes)


def review_state(now=ADMIN_NOW, *, scope=SCOPE, status=ReviewStatus.APPROVED):
    record = HumanReviewRecord(
        1, "review-fixture", scope, "synthetic-reviewer-only", "d" * 64,
        "e" * 64, 1, status, now - timedelta(seconds=10),
        now + timedelta(minutes=5),
    )
    return initial_review_state(ReviewRegistry((record,)), now=now - timedelta(seconds=1))


def project(*, mandate_value=None, now=ADMIN_NOW, health_changes=None,
            review=None, expected_scope=SCOPE, expected_health_scope=HEALTH_SCOPE,
            reports=(), expected_report_digests=None, approval_state=None,
            expected_mandate_digest=None, expected_review_state_digest=None):
    eligibility, health = current_health(now, **(health_changes or {}))
    state = approval_state or initial_state(
        mandate_value or mandate(), now=now - timedelta(seconds=1),
    )
    review = review or review_state(now)
    return project_paper_admin(
        approval_state=state,
        review_state=review,
        expected_review_state_digest=(expected_review_state_digest if expected_review_state_digest is not None else review_state_digest(review)),
        expected_scope=expected_scope,
        expected_mandate_digest=(
            expected_mandate_digest or state.mandate.sha256
        ),
        eligibility_registry=EligibilityRegistry((eligibility,)),
        health_evidence=health,
        expected_health_scope=expected_health_scope,
        expected_health_digest=health.sha256,
        terms_revision=eligibility.terms_revision,
        expected_eligibility_version=eligibility.version,
        expected_eligibility_digest=eligibility.sha256,
        reports=reports,
        expected_report_digests=(
            expected_report_digests if expected_report_digests is not None
            else tuple(getattr(report, "sha256", "0" * 64) for report in reports)
        ),
        now=now,
    )


class PaperAdminProjectionTests(unittest.TestCase):
    def test_exact_four_values_paper_scope_status_and_no_authority_surface(self):
        view = project()
        self.assertIsInstance(view, PaperAdminProjection)
        self.assertEqual(view.scope, SCOPE)
        self.assertEqual(view.environment, Environment.PAPER)
        self.assertEqual(dict(view.mandate_values), {
            "min_win_probability": Decimal("0.72"),
            "capital_aud": Decimal("1250.00"),
            "max_notional_pct": Decimal("7.5"),
            "max_loss_pct": Decimal("0.8"),
        })
        self.assertEqual(view.status, "active")
        self.assertEqual(view.expires_at, ADMIN_NOW + timedelta(hours=1))
        self.assertFalse(view.actionable)
        self.assertFalse(view.authorization_granted)
        self.assertEqual(view.commands, ())
        self.assertNotIn("synthetic-reviewer-only", repr(view))
        with self.assertRaises((FrozenInstanceError, AttributeError)):
            view.status = "active"

    def test_pause_revoke_and_expiry_are_read_only_statuses(self):
        paused = project(mandate_value=mandate(status=MandateStatus.PAUSED))
        revoked = project(mandate_value=mandate(status=MandateStatus.REVOKED))
        expired = project(mandate_value=mandate(expires_at=ADMIN_NOW))
        self.assertEqual(paused.status, "paused")
        self.assertEqual(revoked.status, "revoked")
        self.assertEqual(expired.status, "expired")
        self.assertFalse(any(v.actionable for v in (paused, revoked, expired)))

    def test_degraded_health_is_reported_without_claiming_readiness(self):
        view = project(health_changes={"market": CapabilityHealth.UNKNOWN})
        self.assertFalse(view.capabilities.research_ready)
        self.assertFalse(view.capabilities.entry_review_ready)
        self.assertFalse(view.actionable)
        self.assertFalse(view.capabilities.cancel_protection)

    def test_scope_mismatch_stale_future_or_compromised_context_rejects(self):
        with self.assertRaises((AdminViewError, ValueError)):
            project(expected_scope=Scope("other", Environment.PAPER))
        with self.assertRaises((AdminViewError, ValueError)):
            project(expected_health_scope=replace(HEALTH_SCOPE, account_id="fixture-other"))
        with self.assertRaises((AdminViewError, ValueError)):
            project(expected_mandate_digest="f" * 64)
        stale_health = {
            "observed_at": ADMIN_NOW - timedelta(seconds=30),
            "expires_at": ADMIN_NOW - timedelta(seconds=1),
        }
        with self.assertRaises((AdminViewError, ValueError)):
            project(health_changes=stale_health)
        stale_state = initial_state(mandate(), now=ADMIN_NOW - timedelta(seconds=61))
        with self.assertRaises((AdminViewError, ValueError)):
            project(approval_state=stale_state)
        other_scope_review = review_state(scope=Scope("other", Environment.PAPER))
        self.assertEqual(project(review=other_scope_review).reviews, ())

    def test_projection_digest_is_recomputed_and_report_surface_is_bounded(self):
        view = project()
        self.assertEqual(view.projection_digest, view.recompute_digest())
        self.assertEqual(view.reports, ())
        with_report = project(reports=(make_report(),))
        self.assertEqual(len(with_report.reports), 1)
        self.assertEqual(with_report.reports[0].digest, make_report().sha256)
        self.assertFalse(with_report.reports[0].actionable)
        stale_report = project(
            now=ADMIN_NOW + timedelta(minutes=2), reports=(make_report(),),
        )
        self.assertTrue(stale_report.reports[0].stale)
        self.assertFalse(stale_report.reports[0].actionable)
        with self.assertRaises((AdminViewError, ValueError)):
            project(reports=(make_report(),), expected_report_digests=("f" * 64,))
        with self.assertRaises((AdminViewError, ValueError)):
            replace(view, projection_digest="0" * 64)
        with self.assertRaises((AdminViewError, TypeError, ValueError)):
            project(reports=(object(),))

    def test_malformed_contract_types_reject(self):
        eligibility, health = current_health()
        with self.assertRaises((AdminViewError, TypeError, ValueError)):
            project_paper_admin(
                approval_state=None, review_state=review_state(),
                expected_scope=SCOPE, expected_mandate_digest=mandate().sha256,
                expected_review_state_digest=review_state_digest(review_state()),
                eligibility_registry=EligibilityRegistry((eligibility,)),
                health_evidence=health, expected_health_scope=HEALTH_SCOPE,
                expected_health_digest=health.sha256,
                terms_revision=eligibility.terms_revision,
                expected_eligibility_version=eligibility.version,
                expected_eligibility_digest=eligibility.sha256, reports=(), now=ADMIN_NOW,
                expected_report_digests=(),
            )


if __name__ == "__main__":
    unittest.main()

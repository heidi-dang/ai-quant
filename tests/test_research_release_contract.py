"""Synthetic staged release compatibility and recovery receipt fixtures (WP72/G38)."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.research_release_contract import (
    ExperimentalArtifactPin,
    PreviousResearchStatus,
    RecoveryPlan,
    ReleaseCompatibilityReceipt,
    ReleaseObservation,
    ReleaseReason,
    StagedReleasePlan,
    VersionEvidence,
    VersionState,
    evaluate_release_compatibility,
    experimental_artifacts_sha256,
)

T = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
NOW = T + timedelta(minutes=5)
SCOPE = Scope("fixture-research", Environment.HISTORICAL)
ARTIFACTS = (
    ExperimentalArtifactPin("fixture-features", "b" * 64, 2048),
    ExperimentalArtifactPin("fixture-model", "a" * 64, 1234),
)
ARTIFACT_PIN = experimental_artifacts_sha256(ARTIFACTS)
RECOVERY = RecoveryPlan(
    "fixture-recovery", "c" * 64, "d" * 64, "e" * 64,
    "1" * 64, "2" * 64, "3" * 64,
)
PLAN = StagedReleasePlan(
    1, "fixture-release", SCOPE, 2, 13, "f" * 64, "0" * 64,
    ARTIFACTS, RECOVERY, T, T + timedelta(days=1),
)
OBSERVATION = ReleaseObservation(
    SCOPE, NOW, NOW + timedelta(minutes=5),
    VersionEvidence(VersionState.KNOWN, (2,)),
    VersionEvidence(VersionState.KNOWN, (13,)),
    "f" * 64, "0" * 64, ARTIFACTS, RECOVERY.sha256, True, True,
    "1" * 64, "2" * 64, "3" * 64,
    PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY,
)


def evaluate(plan=PLAN, observation=OBSERVATION, now=NOW, **kwargs):
    return evaluate_release_compatibility(
        plan, observation,
        expected_plan_sha256=kwargs.get("plan_pin", plan.sha256),
        expected_schema_sha256=kwargs.get("schema_pin", plan.schema_sha256),
        expected_source_sha256=kwargs.get("source_pin", plan.source_sha256),
        expected_experimental_artifacts_sha256=kwargs.get("artifact_pin",
                                                            plan.experimental_artifacts_sha256),
        now=now,
    )


def observation(**changes):
    return replace(OBSERVATION, **changes)


class ResearchReleaseContractTests(unittest.TestCase):
    def test_compatible_staged_plan_is_research_only_and_never_executes(self):
        receipt = evaluate()
        self.assertIsInstance(receipt, ReleaseCompatibilityReceipt)
        self.assertTrue(receipt.new_capability_ready)
        self.assertTrue(receipt.previous_research_ready)
        self.assertTrue(receipt.research_ready)
        self.assertFalse(receipt.degraded)
        self.assertFalse(receipt.fallback_active)
        self.assertEqual(receipt.reasons, ())
        self.assertIs(receipt.previous_safe_research,
                      PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY)
        self.assertEqual(receipt.plan_sha256, PLAN.sha256)
        self.assertEqual(receipt.observation_sha256, OBSERVATION.sha256)
        self.assertFalse(receipt.actionable)
        self.assertFalse(receipt.deployment_applied)
        self.assertFalse(receipt.installation_performed)
        self.assertFalse(receipt.rollback_executed)
        self.assertFalse(receipt.authentication_changed)
        self.assertFalse(receipt.live_activation)
        self.assertEqual(receipt, evaluate())

    def test_f38_unknown_and_mixed_versions_deny_new_capability_with_explicit_safe_fallback(self):
        cases = (
            (observation(release_version=VersionEvidence(VersionState.UNKNOWN, ())),
             ReleaseReason.UNKNOWN_RELEASE_VERSION),
            (observation(release_version=VersionEvidence(VersionState.MIXED, (2, 3))),
             ReleaseReason.MIXED_RELEASE_VERSION),
            (observation(schema_revision=VersionEvidence(VersionState.UNKNOWN, ())),
             ReleaseReason.UNKNOWN_SCHEMA_REVISION),
            (observation(schema_revision=VersionEvidence(VersionState.MIXED, (13, 14))),
             ReleaseReason.MIXED_SCHEMA_REVISION),
            (observation(release_version=VersionEvidence(VersionState.KNOWN, (1,))),
             ReleaseReason.RELEASE_VERSION_MISMATCH),
            (observation(schema_revision=VersionEvidence(VersionState.KNOWN, (12,))),
             ReleaseReason.SCHEMA_REVISION_MISMATCH),
        )
        for item, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                receipt = evaluate(observation=item)
                self.assertFalse(receipt.new_capability_ready)
                self.assertTrue(receipt.degraded)
                self.assertIn(expected_reason, receipt.reasons)
                self.assertTrue(receipt.previous_research_ready)
                self.assertTrue(receipt.research_ready)
                self.assertTrue(receipt.fallback_active)
                self.assertIs(receipt.previous_safe_research,
                              PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY)

    def test_exact_plan_schema_source_and_artifact_pin_mismatches_deny(self):
        replacement = (ExperimentalArtifactPin("fixture-features", "9" * 64, 2048), ARTIFACTS[1])
        cases = (
            (evaluate(plan_pin="9" * 64), ReleaseReason.PLAN_PIN_MISMATCH),
            (evaluate(schema_pin="9" * 64), ReleaseReason.SCHEMA_PIN_MISMATCH),
            (evaluate(source_pin="9" * 64), ReleaseReason.SOURCE_PIN_MISMATCH),
            (evaluate(artifact_pin="9" * 64), ReleaseReason.ARTIFACT_PIN_MISMATCH),
            (evaluate(observation=observation(schema_sha256="8" * 64)),
             ReleaseReason.SCHEMA_PIN_MISMATCH),
            (evaluate(observation=observation(source_sha256="8" * 64)),
             ReleaseReason.SOURCE_PIN_MISMATCH),
            (evaluate(observation=observation(experimental_artifacts=replacement)),
             ReleaseReason.ARTIFACT_PIN_MISMATCH),
        )
        for receipt, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                self.assertFalse(receipt.new_capability_ready)
                self.assertTrue(receipt.degraded)
                self.assertIn(expected_reason, receipt.reasons)

        # Expected-pin disagreement invalidates plan identity, so even fallback is off.
        for receipt in (evaluate(schema_pin="9" * 64),
                        evaluate(source_pin="9" * 64),
                        evaluate(artifact_pin="9" * 64)):
            self.assertFalse(receipt.previous_research_ready)
            self.assertFalse(receipt.research_ready)
            self.assertFalse(receipt.fallback_active)
        # A changed observation still denies new capability but preserves prior safe research.
        for receipt in (evaluate(observation=observation(schema_sha256="8" * 64)),
                        evaluate(observation=observation(source_sha256="8" * 64)),
                        evaluate(observation=observation(
                            experimental_artifacts=replacement))):
            self.assertTrue(receipt.previous_research_ready)
            self.assertTrue(receipt.research_ready)
            self.assertTrue(receipt.fallback_active)

    def test_recovery_pins_and_readiness_are_exact(self):
        for item, expected in (
            (observation(recovery_plan_sha256="9" * 64), ReleaseReason.RECOVERY_PIN_MISMATCH),
            (observation(backup_ready=False), ReleaseReason.RECOVERY_UNAVAILABLE),
            (observation(rollback_ready=False), ReleaseReason.RECOVERY_UNAVAILABLE),
        ):
            with self.subTest(reason=expected):
                receipt = evaluate(observation=item)
                self.assertFalse(receipt.new_capability_ready)
                self.assertIn(expected, receipt.reasons)
                self.assertFalse(receipt.previous_research_ready)
                self.assertFalse(receipt.research_ready)
                self.assertFalse(receipt.fallback_active)
                self.assertIs(receipt.previous_safe_research,
                              PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY)

    def test_previous_safe_research_status_is_explicit_and_conservative(self):
        for changes, reason in (
            ({"previous_schema_sha256": "9" * 64}, ReleaseReason.PREVIOUS_PIN_MISMATCH),
            ({"previous_source_sha256": "9" * 64}, ReleaseReason.PREVIOUS_PIN_MISMATCH),
            ({"previous_artifact_sha256": "9" * 64}, ReleaseReason.PREVIOUS_PIN_MISMATCH),
            ({"previous_safe_research": PreviousResearchStatus.UNKNOWN},
             ReleaseReason.PREVIOUS_RESEARCH_UNKNOWN),
            ({"previous_safe_research": PreviousResearchStatus.KNOWN_UNSAFE},
             ReleaseReason.PREVIOUS_RESEARCH_UNSAFE),
        ):
            with self.subTest(reason=reason, changes=changes):
                receipt = evaluate(observation=observation(**changes))
                self.assertFalse(receipt.new_capability_ready)
                self.assertIn(reason, receipt.reasons)
                self.assertFalse(receipt.previous_research_ready)
                self.assertFalse(receipt.research_ready)
                self.assertFalse(receipt.fallback_active)
                self.assertEqual(receipt.previous_safe_research,
                                 changes["previous_safe_research"]
                                 if "previous_safe_research" in changes
                                 else PreviousResearchStatus.KNOWN_SAFE_RESEARCH_ONLY)

    def test_scope_and_time_evidence_fail_closed(self):
        other_scope = Scope("fixture-other", Environment.HISTORICAL)
        demo_scope = Scope("fixture-demo", Environment.DEMO)
        stale_cases = (
            (observation(scope=other_scope), ReleaseReason.SCOPE_MISMATCH),
            (observation(scope=demo_scope), ReleaseReason.EXTERNAL_UNQUALIFIED),
            (observation(scope=demo_scope), ReleaseReason.SCOPE_MISMATCH),
        )
        for item, expected in stale_cases:
            with self.subTest(reason=expected):
                receipt = evaluate(observation=item)
                self.assertFalse(receipt.new_capability_ready)
                self.assertIn(expected, receipt.reasons)
                self.assertFalse(receipt.previous_research_ready)
                self.assertFalse(receipt.research_ready)
                self.assertFalse(receipt.fallback_active)
        expressions = (
            (PLAN, OBSERVATION, T - timedelta(seconds=1), ReleaseReason.PLAN_NOT_CURRENT),
            (PLAN, OBSERVATION, PLAN.expires_at, ReleaseReason.PLAN_NOT_CURRENT),
            (PLAN, OBSERVATION, OBSERVATION.expires_at, ReleaseReason.STALE_EVIDENCE),
            (PLAN, OBSERVATION, OBSERVATION.observed_at - timedelta(seconds=1),
             ReleaseReason.STALE_EVIDENCE),
        )
        for plan, item, checked, expected in expressions:
            receipt = evaluate(plan=plan, observation=item, now=checked)
            self.assertFalse(receipt.new_capability_ready)
            self.assertIn(expected, receipt.reasons)
            self.assertFalse(receipt.previous_research_ready)
            self.assertFalse(receipt.research_ready)
            self.assertFalse(receipt.fallback_active)

    def test_plan_and_recovery_validation_rejects_malformed_or_external_inputs(self):
        for scope in (Scope("fixture-paper", Environment.DEMO),
                      Scope("fixture-live", Environment.SUPERVISED_LIVE),
                      Scope("fixture-auto", Environment.AUTONOMOUS_LIVE)):
            with self.assertRaises(ValueError):
                replace(PLAN, scope=scope)
        for changes in (
            {"schema_version": 2}, {"release_id": "bad id"},
            {"release_version": 0}, {"schema_revision": -1},
            {"schema_sha256": "A" * 64}, {"source_sha256": "bad"},
            {"experimental_artifacts": []},
            {"experimental_artifacts": tuple(reversed(ARTIFACTS))},
            {"experimental_artifacts": (ARTIFACTS[0], ARTIFACTS[0])},
            {"recovery": {"recovery_id": "fixture"}},
            {"expires_at": T}, {"created_at": datetime(2026, 12, 28, 12, 0)},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(PLAN, **changes)
        for changes in (
            {"artifact_id": "bad id"}, {"sha256": "bad"},
            {"size_bytes": 0}, {"size_bytes": 64 * 1024 * 1024 + 1},
            {"size_bytes": True},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(ARTIFACTS[0], **changes)
        for changes in (
            {"recovery_id": "bad id"}, {"migration_plan_sha256": "bad"},
            {"rollback_plan_sha256": "bad"}, {"backup_receipt_sha256": "bad"},
            {"previous_schema_sha256": "bad"}, {"previous_source_sha256": "bad"},
            {"previous_artifact_sha256": "bad"},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(RECOVERY, **changes)

    def test_version_and_observation_validation_and_digest_binding(self):
        for state, versions in (
            (VersionState.KNOWN, ()), (VersionState.KNOWN, (1, 2)),
            (VersionState.MIXED, (1,)), (VersionState.MIXED, ()),
            (VersionState.UNKNOWN, (1,)), (VersionState.UNKNOWN, (1, 2)),
            (VersionState.KNOWN, (2, 1)), (VersionState.MIXED, (2, 2)),
            (VersionState.KNOWN, (0,)), (VersionState.KNOWN, (True,)),
        ):
            with self.subTest(state=state, versions=versions):
                with self.assertRaises((ValueError, TypeError)):
                    VersionEvidence(state, versions)
        with self.assertRaises(TypeError):
            VersionEvidence("known", (1,))
        for changes in (
            {"backup_ready": 1}, {"rollback_ready": 1},
            {"previous_safe_research": "known-safe"},
            {"release_version": (2,)}, {"schema_revision": (13,)},
            {"expires_at": NOW}, {"expires_at": NOW + timedelta(seconds=3601)},
            {"observed_at": datetime(2026, 12, 28, 12, 5)},
            {"schema_sha256": "bad"}, {"source_sha256": "bad"},
            {"recovery_plan_sha256": "bad"}, {"previous_schema_sha256": "bad"},
            {"previous_source_sha256": "bad"}, {"previous_artifact_sha256": "bad"},
            {"experimental_artifacts": ()},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                observation(**changes)

        self.assertEqual(PLAN.sha256, replace(PLAN).sha256)
        self.assertEqual(OBSERVATION.sha256, observation().sha256)
        self.assertNotEqual(PLAN.sha256, replace(PLAN, source_sha256="9" * 64).sha256)
        self.assertNotEqual(PLAN.experimental_artifacts_sha256,
                            experimental_artifacts_sha256(
                                (ExperimentalArtifactPin("fixture-features", "9" * 64, 2048),
                                 ARTIFACTS[1])))
        self.assertNotEqual(OBSERVATION.sha256,
                            observation(previous_safe_research=PreviousResearchStatus.UNKNOWN).sha256)
        with self.assertRaises(FrozenInstanceError):
            PLAN.release_id = "changed"
        with self.assertRaises(FrozenInstanceError):
            OBSERVATION.backup_ready = False

    def test_receipt_validation_and_canonical_hash(self):
        receipt = evaluate()
        expected = canonical_hash({
            "kind": "synthetic-release-compatibility-receipt-v1",
            "plan_sha256": receipt.plan_sha256,
            "observation_sha256": receipt.observation_sha256,
            "previous_safe_research": "known-safe-research-only",
            "new_capability_ready": True,
            "previous_research_ready": True,
            "research_ready": True,
            "degraded": False,
            "fallback_active": False,
            "reasons": [],
            "checked_at": NOW,
            "disposition": "research_only_no_execution",
        })
        self.assertEqual(receipt.sha256, expected)
        self.assertNotEqual(receipt.sha256,
                            evaluate(observation=observation(
                                schema_revision=VersionEvidence(VersionState.MIXED, (13, 14)))).sha256)
        for changes in (
            {"plan_sha256": "bad"}, {"observation_sha256": "bad"},
            {"previous_safe_research": "unknown"}, {"new_capability_ready": 1},
            {"previous_research_ready": 0}, {"research_ready": None},
            {"degraded": 1}, {"fallback_active": 1},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(receipt, **changes)
        with self.assertRaises((ValueError, TypeError)):
            replace(receipt, reasons=("not-a-reason",))
        with self.assertRaises(TypeError):
            evaluate_release_compatibility(
                {"not": "a-plan"}, OBSERVATION,
                expected_plan_sha256=PLAN.sha256,
                expected_schema_sha256=PLAN.schema_sha256,
                expected_source_sha256=PLAN.source_sha256,
                expected_experimental_artifacts_sha256=PLAN.experimental_artifacts_sha256,
                now=NOW)
        with self.assertRaises(TypeError):
            evaluate_release_compatibility(
                PLAN, {"not": "an-observation"},
                expected_plan_sha256=PLAN.sha256,
                expected_schema_sha256=PLAN.schema_sha256,
                expected_source_sha256=PLAN.source_sha256,
                expected_experimental_artifacts_sha256=PLAN.experimental_artifacts_sha256,
                now=NOW)
        with self.assertRaises((ValueError, TypeError)):
            evaluate(plan_pin="bad")
        with self.assertRaises((ValueError, TypeError)):
            evaluate(now=datetime(2026, 12, 28, 12, 5))


if __name__ == "__main__":
    unittest.main()

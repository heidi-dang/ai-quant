"""Pure synthetic learning dashboard projection regressions."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.research_learning_view import (
    EvidenceKind,
    EvidenceProvenance,
    EvidenceStatus,
    LearningEvidence,
    LearningFreshnessPolicy,
    LearningReceiptPin,
    LearningSubject,
    ProvenanceOrigin,
    learning_receipt_pin,
    learning_receipt_roster_sha256,
    project_learning_dashboard,
)


NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SCOPE = Scope("fixture-research", Environment.HISTORICAL)
DIGEST = "a" * 64


def provenance(*, recorded_at=NOW - timedelta(minutes=1), source_id="fixture-source"):
    values = {
        "origin": ProvenanceOrigin.SYNTHETIC,
        "source_id": source_id,
        "source_sha256": DIGEST,
        "recorded_at": recorded_at,
    }
    return EvidenceProvenance(**values, provenance_sha256=canonical_hash({
        "kind": "synthetic-learning-provenance-v1",
        **{key: value.value if isinstance(value, ProvenanceOrigin) else value
           for key, value in values.items()},
    }))


def receipt(*, receipt_id="receipt-1", kind=EvidenceKind.EXERCISE,
            evidence_id="exercise-1", subject_id="subject-1",
            status=EvidenceStatus.VERIFIED, submitted_at=NOW - timedelta(seconds=30),
            scope=SCOPE, source=None, learner_id="synthetic-learner-1",
            worksheet_id=None, worksheet_sha256=None, work_observed_at=None):
    source = (provenance(recorded_at=min(NOW - timedelta(minutes=1), submitted_at))
              if source is None else source)
    if kind is EvidenceKind.EXERCISE:
        worksheet_id = f"fixture-worksheet-{subject_id}-{evidence_id}" \
            if worksheet_id is None else worksheet_id
        worksheet_sha256 = canonical_hash({
            "fixture_worksheet": worksheet_id,
            "exercise_id": evidence_id,
        }) if worksheet_sha256 is None else worksheet_sha256
        work_observed_at = submitted_at - timedelta(seconds=1) \
            if work_observed_at is None else work_observed_at
    else:
        learner_id = worksheet_id = worksheet_sha256 = work_observed_at = None
    values = {
        "receipt_id": receipt_id,
        "kind": kind,
        "evidence_id": evidence_id,
        "subject_id": subject_id if kind is EvidenceKind.EXERCISE else None,
        "scope": scope,
        "status": status,
        "submitted_at": submitted_at,
        "provenance": source,
        "learner_id": learner_id,
        "worksheet_id": worksheet_id,
        "worksheet_sha256": worksheet_sha256,
        "work_observed_at": work_observed_at,
    }
    wire = {
        "kind": "synthetic-learning-evidence-v1",
        "receipt_id": receipt_id,
        "evidence_kind": kind.value,
        "evidence_id": evidence_id,
        "subject_id": values["subject_id"],
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "status": status.value,
        "submitted_at": submitted_at,
        "provenance_sha256": source.provenance_sha256,
        "learner_id": learner_id,
        "worksheet_id": worksheet_id,
        "worksheet_sha256": worksheet_sha256,
        "work_observed_at": work_observed_at,
    }
    return LearningEvidence(**values, receipt_sha256=canonical_hash(wire))


def curriculum():
    return (
        LearningSubject("subject-1", ("exercise-1", "exercise-2")),
        LearningSubject("subject-2", ("exercise-3",)),
    )


def curriculum_digest(subjects, *, scope=SCOPE):
    return canonical_hash({
        "kind": "synthetic-learning-curriculum-v1",
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "subjects": [{
            "subject_id": subject.subject_id,
            "exercise_ids": subject.exercise_ids,
        } for subject in subjects],
    })


def project(receipts=(), *, now=NOW, subjects=None,
            freshness_policy=None, learner_id="synthetic-learner-1", **changes):
    submitted = tuple(receipts)
    declared_subjects = curriculum() if subjects is None else subjects
    freshness_policy = (LearningFreshnessPolicy("fixture-default", timedelta(days=1))
                        if freshness_policy is None else freshness_policy)
    values = dict(
        scope=SCOPE,
        curriculum=declared_subjects,
        expected_curriculum_sha256=curriculum_digest(declared_subjects),
        receipts=submitted,
        expected_receipt_pins=tuple(learning_receipt_pin(item) for item in submitted),
        expected_receipt_roster_sha256=learning_receipt_roster_sha256(
            tuple(learning_receipt_pin(item) for item in submitted)
        ),
        expected_synthetic_learner_id=learner_id,
        freshness_policy=freshness_policy,
        expected_freshness_policy_sha256=getattr(freshness_policy, "sha256", DIGEST),
        now=now,
    )
    values.update(changes)
    return project_learning_dashboard(**values)


class ResearchLearningViewTests(unittest.TestCase):
    def test_exact_progress_counts_come_only_from_current_verified_receipts(self):
        submitted = (
            receipt(receipt_id="r-1"),
            receipt(receipt_id="r-2", evidence_id="exercise-2"),
            receipt(receipt_id="r-3", evidence_id="exercise-3",
                    subject_id="subject-2", status=EvidenceStatus.FAILED),
            receipt(receipt_id="r-4", kind=EvidenceKind.EXPERIMENT,
                    evidence_id="experiment-1", subject_id=None),
            receipt(receipt_id="r-5", kind=EvidenceKind.DRIFT,
                    evidence_id="drift-1", subject_id=None,
                    status=EvidenceStatus.UNQUALIFIED),
            receipt(receipt_id="r-6", kind=EvidenceKind.VALIDATION,
                    evidence_id="validation-1", subject_id=None,
                    status=EvidenceStatus.FAILED),
        )
        result = project(submitted)

        self.assertEqual(result.subject_count, 2)
        self.assertEqual(result.required_exercise_count, 3)
        self.assertEqual(result.verified_exercise_receipt_count, 2)
        self.assertEqual(result.completed_subject_count, 1)
        self.assertEqual([item.complete for item in result.subjects], [True, False])
        self.assertEqual(result.failed_receipt_count, 2)
        self.assertEqual(result.unqualified_receipt_count, 1)
        self.assertEqual(result.stale_receipt_count, 0)
        self.assertEqual(len(result.experiments), 1)
        self.assertEqual(result.drift[0].status, EvidenceStatus.UNQUALIFIED)
        self.assertEqual(result.validation[0].status, EvidenceStatus.FAILED)
        self.assertFalse(result.promotion_enabled)
        self.assertFalse(result.actions_enabled)

    def test_stale_evidence_is_visible_and_never_counts_as_verified_progress(self):
        stale = receipt(submitted_at=NOW - timedelta(days=2))
        result = project((stale,))

        self.assertEqual(result.stale_receipt_count, 1)
        self.assertEqual(result.verified_exercise_receipt_count, 0)
        self.assertEqual(result.subjects[0].verified_exercise_count, 0)
        self.assertEqual(result.receipts[0].status, EvidenceStatus.VERIFIED)
        self.assertEqual(result.receipts[0].freshness.value, "stale")

    def test_failed_and_stale_are_both_preserved_without_hiding_failure(self):
        stale_failure = receipt(status=EvidenceStatus.FAILED,
                                submitted_at=NOW - timedelta(days=2))
        result = project((stale_failure,))

        self.assertEqual(result.failed_receipt_count, 1)
        self.assertEqual(result.stale_receipt_count, 1)
        self.assertEqual(result.receipts[0].status, EvidenceStatus.FAILED)

    def test_provenance_and_receipt_digest_are_recomputed_from_preimage(self):
        good = receipt()
        bad_receipt = replace(good, evidence_id="exercise-2")
        bad_provenance = replace(
            good,
            provenance=replace(good.provenance, source_id="fixture-altered"),
        )

        for malformed in (bad_receipt, bad_provenance):
            with self.subTest(receipt=malformed), self.assertRaises(ValueError):
                project((malformed,))

    def test_rejects_cross_scope_malformed_duplicate_and_future_evidence(self):
        wrong_scope = receipt(scope=Scope("other-fixture", Environment.HISTORICAL))
        duplicate = receipt(receipt_id="receipt-2")
        future = receipt(submitted_at=NOW + timedelta(seconds=1))
        for evidence in (
            (wrong_scope,),
            (receipt(), duplicate),
            (future,),
        ):
            with self.subTest(evidence=evidence), self.assertRaises((TypeError, ValueError)):
                project(evidence)

    def test_rejects_nonhistorical_scope_and_malformed_curriculum(self):
        with self.assertRaises(ValueError):
            project(scope=Scope("fixture-research", Environment.PAPER))
        with self.assertRaises(ValueError):
            project(scope=Scope("unscoped-history", Environment.HISTORICAL))
        with self.assertRaises((TypeError, ValueError)):
            project(subjects=(LearningSubject("subject-1", ("exercise-1",)),) * 2)
        with self.assertRaises((TypeError, ValueError)):
            project(subjects=[LearningSubject("subject-1", ("exercise-1",))])

    def test_independent_curriculum_commitment_rejects_shrink_and_scope_change(self):
        original = curriculum()
        original_digest = curriculum_digest(original)
        smaller = (LearningSubject("subject-1", ("exercise-1",)),)

        with self.assertRaisesRegex(ValueError, "[Cc]urriculum"):
            project(subjects=smaller, expected_curriculum_sha256=original_digest)
        with self.assertRaisesRegex(ValueError, "[Cc]urriculum"):
            project(
                scope=Scope("fixture-other", Environment.HISTORICAL),
                expected_curriculum_sha256=original_digest,
            )

    def test_full_expected_receipt_roster_rejects_omitted_and_rehashed_failure(self):
        passed = receipt(receipt_id="r-passed")
        failed = receipt(
            receipt_id="r-failed",
            evidence_id="exercise-2",
            status=EvidenceStatus.FAILED,
        )
        original_receipts = (passed, failed)
        original_pins = tuple(learning_receipt_pin(item) for item in original_receipts)
        original_roster_digest = learning_receipt_roster_sha256(original_pins)
        expected = {
            "expected_receipt_pins": original_pins,
            "expected_receipt_roster_sha256": original_roster_digest,
        }

        with self.assertRaisesRegex(ValueError, "complete ordered expected roster"):
            project((passed,), **expected)

        # A caller can produce a new valid self-hash after changing FAILED to
        # VERIFIED. The independently retained original pin must still reject it.
        rehashed_as_verified = receipt(
            receipt_id="r-failed",
            evidence_id="exercise-2",
            status=EvidenceStatus.VERIFIED,
        )
        with self.assertRaisesRegex(ValueError, "complete ordered expected roster"):
            project((passed, rehashed_as_verified), **expected)

    def test_receipt_roster_is_ordered_and_pins_are_strictly_typed(self):
        first = receipt(receipt_id="r-1")
        second = receipt(
            receipt_id="r-2",
            evidence_id="exercise-2",
            status=EvidenceStatus.FAILED,
        )
        pins = tuple(learning_receipt_pin(item) for item in (first, second))
        pin_digest = learning_receipt_roster_sha256(pins)
        with self.assertRaisesRegex(ValueError, "complete ordered expected roster"):
            project(
                (second, first),
                expected_receipt_pins=pins,
                expected_receipt_roster_sha256=pin_digest,
            )
        with self.assertRaises(TypeError):
            LearningReceiptPin(
                "r-bad", "exercise", "evidence-1", "subject-1", SCOPE,
                EvidenceStatus.VERIFIED, NOW, DIGEST, DIGEST,
            )
        with self.assertRaises((TypeError, ValueError)):
            project(
                (first,),
                expected_receipt_pins=[learning_receipt_pin(first)],
            )
        with self.assertRaises(ValueError):
            project((first,), expected_receipt_roster_sha256="not-a-sha256")
        with self.assertRaises(ValueError):
            project((first,), expected_curriculum_sha256="not-a-sha256")

    def test_projection_is_deterministic_bounded_and_immutable(self):
        evidence = receipt()
        first = project((evidence,))
        second = project((evidence,))

        self.assertEqual(first, second)
        self.assertEqual(first.sha256, second.sha256)
        with self.assertRaises((FrozenInstanceError, AttributeError)):
            first.promotion_enabled = True
        with self.assertRaises(ValueError):
            LearningFreshnessPolicy("fixture-too-old", timedelta(days=367))
        with self.assertRaises(ValueError):
            LearningFreshnessPolicy(
                "fixture-fractional", timedelta(seconds=1, microseconds=1)
            )
        with self.assertRaises(ValueError):
            replace(first, actions_enabled=True)

    def test_exercise_receipts_require_one_learner_and_distinct_pinned_worksheets(self):
        first = receipt()
        second = receipt(
            receipt_id="receipt-2",
            evidence_id="exercise-2",
            worksheet_id="fixture-worksheet-1",
            worksheet_sha256=first.worksheet_sha256,
        )
        with self.assertRaisesRegex(ValueError, "worksheet"):
            project((first, second))

        expected_unique = receipt(receipt_id="receipt-2", evidence_id="exercise-2")
        expected_pins = (
            learning_receipt_pin(first),
            learning_receipt_pin(expected_unique),
        )
        altered_work = receipt(
            receipt_id="receipt-2",
            evidence_id="exercise-2",
            worksheet_id="fixture-worksheet-altered",
        )
        with self.assertRaisesRegex(ValueError, "complete ordered expected roster"):
            project(
                (first, altered_work),
                expected_receipt_pins=expected_pins,
                expected_receipt_roster_sha256=learning_receipt_roster_sha256(
                    expected_pins
                ),
            )

        for duplicate_work in (
            receipt(
                receipt_id="receipt-2",
                evidence_id="exercise-2",
                worksheet_id=first.worksheet_id,
                worksheet_sha256=canonical_hash({"worksheet": "distinct"}),
            ),
            receipt(
                receipt_id="receipt-2",
                evidence_id="exercise-2",
                worksheet_id="fixture-worksheet-distinct",
                worksheet_sha256=first.worksheet_sha256,
            ),
        ):
            with self.subTest(duplicate_work=duplicate_work), \
                    self.assertRaisesRegex(ValueError, "worksheet"):
                project((first, duplicate_work))

        mixed = receipt(receipt_id="receipt-2", evidence_id="exercise-2",
                        learner_id="synthetic-learner-other")
        with self.assertRaisesRegex(ValueError, "learner"):
            project((first, mixed))

        # Publication provenance can be reused: only per-exercise work sheets
        # must be distinct.
        valid = receipt(receipt_id="receipt-2", evidence_id="exercise-2",
                        source=first.provenance)
        result = project((first, valid))
        self.assertEqual(result.verified_exercise_receipt_count, 2)

    def test_exact_freshness_policy_is_pinned_and_bound_into_projection_digest(self):
        observed_recently = receipt(
            work_observed_at=NOW - timedelta(seconds=10),
            submitted_at=NOW - timedelta(seconds=1),
        )
        strict = LearningFreshnessPolicy("fixture-strict", timedelta(seconds=5))
        relaxed = LearningFreshnessPolicy("fixture-relaxed", timedelta(seconds=20))

        strict_result = project((observed_recently,), freshness_policy=strict)
        self.assertEqual(strict_result.verified_exercise_receipt_count, 0)
        with self.assertRaisesRegex(ValueError, "[Ff]reshness policy"):
            project(
                (observed_recently,),
                freshness_policy=relaxed,
                expected_freshness_policy_sha256=strict.sha256,
            )

        relaxed_result = project((observed_recently,), freshness_policy=relaxed)
        self.assertEqual(relaxed_result.verified_exercise_receipt_count, 1)
        self.assertNotEqual(strict_result.sha256, relaxed_result.sha256)
        self.assertEqual(strict_result.synthetic_learner_id, "synthetic-learner-1")
        self.assertEqual(strict_result.freshness_policy_sha256, strict.sha256)

        same_state_evidence = receipt(
            submitted_at=NOW - timedelta(seconds=1),
            work_observed_at=NOW - timedelta(seconds=1),
        )
        same_state_strict = project((same_state_evidence,), freshness_policy=strict)
        same_state_relaxed = project((same_state_evidence,), freshness_policy=relaxed)
        self.assertEqual(same_state_strict.subjects, same_state_relaxed.subjects)
        self.assertNotEqual(same_state_strict.sha256, same_state_relaxed.sha256)

        no_receipts_default_learner = project(())
        no_receipts_other_learner = project((), learner_id="synthetic-learner-2")
        self.assertNotEqual(no_receipts_default_learner.sha256,
                            no_receipts_other_learner.sha256)

    def test_recent_submission_cannot_refresh_stale_work_observation(self):
        resubmitted = receipt(
            submitted_at=NOW - timedelta(seconds=1),
            work_observed_at=NOW - timedelta(days=2),
            source=provenance(recorded_at=NOW - timedelta(days=3)),
        )
        result = project((resubmitted,))
        self.assertEqual(result.stale_receipt_count, 1)
        self.assertEqual(result.verified_exercise_receipt_count, 0)
        self.assertEqual(result.receipts[0].submitted_at, resubmitted.submitted_at)
        self.assertEqual(result.receipts[0].work_observed_at,
                         resubmitted.work_observed_at)

    def test_projection_requires_well_formed_learner_and_pinned_policy(self):
        evidence = receipt()
        with self.assertRaises((TypeError, ValueError)):
            project((evidence,), learner_id="bad learner")
        with self.assertRaises(TypeError):
            project((evidence,), freshness_policy=object())
        with self.assertRaises(ValueError):
            project(
                (evidence,),
                expected_freshness_policy_sha256="not-a-sha256",
            )


if __name__ == "__main__":
    unittest.main()

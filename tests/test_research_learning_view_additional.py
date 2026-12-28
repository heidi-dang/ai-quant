"""Additional public-contract tests for the synthetic learning projection."""

from dataclasses import replace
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
OTHER_SCOPE = Scope("synthetic-other", Environment.HISTORICAL)
DIGEST = "b" * 64


def make_provenance(*, recorded_at=NOW - timedelta(seconds=10), source_id="fixture-source"):
    values = {
        "kind": "synthetic-learning-provenance-v1",
        "origin": ProvenanceOrigin.SYNTHETIC.value,
        "source_id": source_id,
        "source_sha256": DIGEST,
        "recorded_at": recorded_at,
    }
    return EvidenceProvenance(
        origin=ProvenanceOrigin.SYNTHETIC,
        source_id=source_id,
        source_sha256=DIGEST,
        recorded_at=recorded_at,
        provenance_sha256=canonical_hash(values),
    )


def make_evidence(
    *,
    receipt_id="receipt-1",
    kind=EvidenceKind.EXERCISE,
    evidence_id="exercise-1",
    subject_id="subject-1",
    status=EvidenceStatus.VERIFIED,
    submitted_at=NOW - timedelta(seconds=5),
    scope=SCOPE,
    provenance=None,
    learner_id="synthetic-learner-1",
    worksheet_id=None,
    worksheet_sha256=None,
    work_observed_at=None,
):
    source = make_provenance(recorded_at=min(NOW - timedelta(seconds=10), submitted_at)) \
        if provenance is None else provenance
    named_subject = subject_id if kind is EvidenceKind.EXERCISE else None
    if kind is EvidenceKind.EXERCISE:
        worksheet_id = f"fixture-worksheet-{named_subject}-{evidence_id}" \
            if worksheet_id is None else worksheet_id
        worksheet_sha256 = canonical_hash({
            "fixture_worksheet": worksheet_id,
            "exercise_id": evidence_id,
        }) if worksheet_sha256 is None else worksheet_sha256
        work_observed_at = submitted_at - timedelta(seconds=1) \
            if work_observed_at is None else work_observed_at
    else:
        learner_id = worksheet_id = worksheet_sha256 = work_observed_at = None
    preimage = {
        "kind": "synthetic-learning-evidence-v1",
        "receipt_id": receipt_id,
        "evidence_kind": kind.value,
        "evidence_id": evidence_id,
        "subject_id": named_subject,
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "status": status.value,
        "submitted_at": submitted_at,
        "provenance_sha256": source.provenance_sha256,
        "learner_id": learner_id,
        "worksheet_id": worksheet_id,
        "worksheet_sha256": worksheet_sha256,
        "work_observed_at": work_observed_at,
    }
    return LearningEvidence(
        receipt_id=receipt_id,
        kind=kind,
        evidence_id=evidence_id,
        subject_id=named_subject,
        scope=scope,
        status=status,
        submitted_at=submitted_at,
        provenance=source,
        receipt_sha256=canonical_hash(preimage),
        learner_id=learner_id,
        worksheet_id=worksheet_id,
        worksheet_sha256=worksheet_sha256,
        work_observed_at=work_observed_at,
    )


def make_curriculum(scope=SCOPE):
    subjects = (LearningSubject("subject-1", ("exercise-1",)),)
    digest = canonical_hash({
        "kind": "synthetic-learning-curriculum-v1",
        "scope": {"sleeve": scope.sleeve, "environment": scope.environment.value},
        "subjects": [{
            "subject_id": subject.subject_id,
            "exercise_ids": subject.exercise_ids,
        } for subject in subjects],
    })
    return subjects, digest


def project(receipts=(), *, scope=SCOPE, curriculum=None, max_age=None,
            freshness_policy=None, learner_id="synthetic-learner-1", **changes):
    declared, digest = make_curriculum(scope) if curriculum is None else curriculum
    submitted = tuple(receipts)
    pins = tuple(learning_receipt_pin(item) for item in submitted)
    if freshness_policy is None:
        age = timedelta(days=1) if max_age is None else max_age
        freshness_policy = LearningFreshnessPolicy("fixture-policy", age)
    values = {
        "scope": scope,
        "curriculum": declared,
        "expected_curriculum_sha256": digest,
        "receipts": submitted,
        "expected_receipt_pins": pins,
        "expected_receipt_roster_sha256": learning_receipt_roster_sha256(pins),
        "expected_synthetic_learner_id": learner_id,
        "freshness_policy": freshness_policy,
        "expected_freshness_policy_sha256": freshness_policy.sha256,
        "now": NOW,
    }
    values.update(changes)
    return project_learning_dashboard(**values)


class ResearchLearningViewAdditionalTests(unittest.TestCase):
    def test_public_value_constructors_reject_malformed_and_duplicate_inputs(self):
        with self.assertRaises(ValueError):
            LearningSubject("bad id", ("exercise-1",))
        with self.assertRaises(ValueError):
            LearningSubject("subject-1", [])
        with self.assertRaises(ValueError):
            LearningSubject("subject-1", ())
        with self.assertRaises(ValueError):
            LearningSubject("subject-1", ("exercise-1", "exercise-1"))
        with self.assertRaises(ValueError):
            LearningSubject("subject-1", ("x" * 65,))
        with self.assertRaises(ValueError):
            EvidenceProvenance(
                "synthetic", "fixture-source", DIGEST, NOW, DIGEST,
            )
        with self.assertRaises(ValueError):
            EvidenceProvenance(
                ProvenanceOrigin.SYNTHETIC, "public-source", DIGEST, NOW, DIGEST,
            )
        with self.assertRaises(ValueError):
            make_provenance(source_id="fixture-bad id")
        with self.assertRaises(ValueError):
            EvidenceProvenance(
                ProvenanceOrigin.SYNTHETIC, "fixture-source", "not-a-digest", NOW, DIGEST,
            )
        with self.assertRaises(ValueError):
            EvidenceProvenance(
                ProvenanceOrigin.SYNTHETIC, "fixture-source", DIGEST, NOW, "A" * 64,
            )

    def test_evidence_and_pin_constructors_enforce_explicit_types_and_subject_rules(self):
        evidence = make_evidence()
        with self.assertRaises(ValueError):
            LearningEvidence(
                "receipt-1", EvidenceKind.EXERCISE, "exercise-1", None, SCOPE,
                EvidenceStatus.VERIFIED, NOW, evidence.provenance, DIGEST,
            )
        with self.assertRaises(ValueError):
            LearningEvidence(
                "receipt-1", EvidenceKind.EXPERIMENT, "experiment-1", "subject-1",
                SCOPE, EvidenceStatus.VERIFIED, NOW, evidence.provenance, DIGEST,
            )
        for field, value in (("scope", "fixture-research"),
                             ("status", "verified"),
                             ("provenance", object()),
                             ("receipt_sha256", 12)):
            args = {
                "receipt_id": "receipt-1",
                "kind": EvidenceKind.EXERCISE,
                "evidence_id": "exercise-1",
                "subject_id": "subject-1",
                "scope": SCOPE,
                "status": EvidenceStatus.VERIFIED,
                "submitted_at": NOW,
                "provenance": evidence.provenance,
                "receipt_sha256": DIGEST,
            }
            args[field] = value
            with self.subTest(field=field), self.assertRaises((TypeError, ValueError)):
                LearningEvidence(**args)

        with self.assertRaises(TypeError):
            learning_receipt_pin(object())
        pin = learning_receipt_pin(evidence)
        with self.assertRaises(ValueError):
            LearningReceiptPin(
                "pin-1", EvidenceKind.EXPERIMENT, "experiment-1", "subject-1",
                SCOPE, EvidenceStatus.VERIFIED, NOW, DIGEST, DIGEST,
            )
        with self.assertRaises(TypeError):
            LearningReceiptPin(
                "pin-1", EvidenceKind.EXERCISE, "exercise-1", "subject-1",
                SCOPE, "verified", NOW, DIGEST, DIGEST,
                "synthetic-learner-1", "fixture-worksheet-1", DIGEST, NOW,
            )
        self.assertEqual(pin.receipt_id, evidence.receipt_id)

    def test_work_bindings_and_freshness_policy_reject_malformed_values(self):
        evidence = make_evidence()
        for field, value, error in (
            ("learner_id", "ordinary-user", ValueError),
            ("worksheet_id", "worksheet-unscoped", ValueError),
            ("worksheet_sha256", "not-a-digest", ValueError),
            ("work_observed_at", None, TypeError),
            ("work_observed_at", evidence.submitted_at + timedelta(seconds=1), ValueError),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(error):
                replace(evidence, **{field: value})

        pin = learning_receipt_pin(evidence)
        with self.assertRaises(ValueError):
            replace(pin, worksheet_sha256="not-a-digest")
        with self.assertRaises(ValueError):
            replace(pin, learner_id="ordinary-user")

        experiment = make_evidence(
            kind=EvidenceKind.EXPERIMENT,
            evidence_id="experiment-1",
            subject_id=None,
        )
        with self.assertRaisesRegex(ValueError, "Only exercise evidence"):
            replace(experiment, work_observed_at=NOW)

        with self.assertRaises(ValueError):
            LearningFreshnessPolicy("bad policy id", timedelta(seconds=1))
        with self.assertRaises(TypeError):
            LearningFreshnessPolicy("fixture-policy", 1)

    def test_receipt_roster_requires_a_bounded_tuple_of_validated_pins(self):
        pin = learning_receipt_pin(make_evidence())
        self.assertEqual(learning_receipt_roster_sha256(()),
                         learning_receipt_roster_sha256(tuple()))
        with self.assertRaises(ValueError):
            learning_receipt_roster_sha256([pin])
        with self.assertRaises(TypeError):
            learning_receipt_roster_sha256((object(),))

    def test_maximum_age_and_exact_staleness_cutoff_are_inclusive(self):
        at_cutoff = make_evidence(
            submitted_at=NOW - timedelta(days=366),
            work_observed_at=NOW - timedelta(days=366),
            provenance=make_provenance(recorded_at=NOW - timedelta(days=366)),
        )
        result = project((at_cutoff,), max_age=timedelta(days=366))
        self.assertEqual(result.stale_receipt_count, 0)
        self.assertEqual(result.verified_exercise_receipt_count, 1)

        just_before = make_evidence(
            submitted_at=NOW - timedelta(days=366, microseconds=1),
            work_observed_at=NOW - timedelta(days=366, microseconds=1),
            provenance=make_provenance(
                recorded_at=NOW - timedelta(days=366, microseconds=1)
            ),
        )
        stale = project((just_before,), max_age=timedelta(days=366))
        self.assertEqual(stale.stale_receipt_count, 1)
        self.assertEqual(stale.verified_exercise_receipt_count, 0)

    def test_project_rejects_bad_scope_age_curriculum_and_receipt_containers(self):
        evidence = make_evidence()
        valid_curriculum = make_curriculum()
        for kwargs, error in (
            ({"max_age": 0}, TypeError),
            ({"max_age": timedelta(0)}, ValueError),
            ({"curriculum": ([], DIGEST)}, ValueError),
            ({"curriculum": ((), DIGEST)}, ValueError),
            ({"expected_receipt_pins": [learning_receipt_pin(evidence)]}, ValueError),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(error):
                project((evidence,), **kwargs)

        with self.assertRaises(ValueError):
            project((evidence,), scope="fixture-research", curriculum=valid_curriculum)
        pin = learning_receipt_pin(evidence)
        with self.assertRaises(ValueError):
            project_learning_dashboard(
                scope=SCOPE,
                curriculum=valid_curriculum[0],
                expected_curriculum_sha256=valid_curriculum[1],
                receipts=[evidence],
                expected_receipt_pins=(pin,),
                expected_receipt_roster_sha256=learning_receipt_roster_sha256((pin,)),
                now=NOW,
                expected_synthetic_learner_id="synthetic-learner-1",
                freshness_policy=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ),
                expected_freshness_policy_sha256=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ).sha256,
            )
        with self.assertRaises(TypeError):
            project((object(),))
        with self.assertRaises(ValueError):
            project(curriculum=((), valid_curriculum[1]))
        with self.assertRaises(ValueError):
            project(
                (evidence,),
                expected_receipt_roster_sha256="c" * 64,
            )
        with self.assertRaises(ValueError):
            project(
                (),
                expected_receipt_pins=(learning_receipt_pin(
                    make_evidence(scope=OTHER_SCOPE)
                ),),
                expected_receipt_roster_sha256=learning_receipt_roster_sha256((
                    learning_receipt_pin(make_evidence(scope=OTHER_SCOPE)),
                )),
            )

    def test_project_rejects_chronology_duplicate_receipt_and_out_of_roster_exercise(self):
        postdated_provenance = make_provenance(recorded_at=NOW)
        submitted_before_provenance = make_evidence(
            submitted_at=NOW - timedelta(seconds=1),
            provenance=postdated_provenance,
        )
        with self.assertRaisesRegex(ValueError, "postdate"):
            project((submitted_before_provenance,))

        future_source = make_provenance(recorded_at=NOW + timedelta(seconds=1))
        future_record = make_evidence(
            submitted_at=NOW + timedelta(seconds=1),
            provenance=future_source,
        )
        with self.assertRaisesRegex(ValueError, "Future"):
            project((future_record,))

        two_receipts_same_identity = (
            make_evidence(receipt_id="receipt-1"),
            make_evidence(receipt_id="receipt-1", evidence_id="exercise-2"),
        )
        with self.assertRaisesRegex(ValueError, "Duplicate learning receipt"):
            project(two_receipts_same_identity)

        out_of_roster = make_evidence(evidence_id="not-required")
        with self.assertRaisesRegex(ValueError, "outside the supplied curriculum"):
            project((out_of_roster,))

    def test_project_rejects_oversized_curriculum_and_malformed_expected_pins(self):
        oversized = tuple(
            LearningSubject(f"subject-{index}", tuple(
                f"exercise-{index}-{exercise}" for exercise in range(64)
            ))
            for index in range(65)
        )
        with self.assertRaisesRegex(ValueError, "exceeds the supported bound"):
            project(curriculum=(
                oversized,
                canonical_hash({
                    "kind": "synthetic-learning-curriculum-v1",
                    "scope": {"sleeve": SCOPE.sleeve,
                              "environment": SCOPE.environment.value},
                    "subjects": [{
                        "subject_id": subject.subject_id,
                        "exercise_ids": subject.exercise_ids,
                    } for subject in oversized],
                }),
            ))
        with self.assertRaises(TypeError):
            project(expected_receipt_pins=(object(),))
        with self.assertRaises(ValueError):
            project(expected_receipt_roster_sha256="D" * 64)

    def test_public_contract_rejects_invalid_record_types_and_cross_scope_replay(self):
        source = make_provenance()
        with self.assertRaises(TypeError):
            LearningEvidence(
                "receipt-1", "exercise", "exercise-1", "subject-1", SCOPE,
                EvidenceStatus.VERIFIED, NOW, source, DIGEST,
            )
        with self.assertRaises(TypeError):
            LearningReceiptPin(
                "receipt-1", EvidenceKind.EXERCISE, "exercise-1", "subject-1",
                "fixture-research", EvidenceStatus.VERIFIED, NOW, DIGEST, DIGEST,
                "synthetic-learner-1", "fixture-worksheet-1", DIGEST, NOW,
            )

        subjects, curriculum_sha256 = make_curriculum()
        with self.assertRaises(TypeError):
            project(
                curriculum=((object(),), DIGEST),
            )

        good = make_evidence()
        wrong_scope = make_evidence(scope=OTHER_SCOPE)
        expected_pins = (learning_receipt_pin(good),)
        with self.assertRaises(TypeError):
            project_learning_dashboard(
                scope=SCOPE,
                curriculum=subjects,
                expected_curriculum_sha256=curriculum_sha256,
                receipts=(object(),),
                expected_receipt_pins=(),
                expected_receipt_roster_sha256=learning_receipt_roster_sha256(()),
                now=NOW,
                expected_synthetic_learner_id="synthetic-learner-1",
                freshness_policy=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ),
                expected_freshness_policy_sha256=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ).sha256,
            )
        with self.assertRaisesRegex(ValueError, "evidence scope mismatch"):
            project_learning_dashboard(
                scope=SCOPE,
                curriculum=subjects,
                expected_curriculum_sha256=curriculum_sha256,
                receipts=(wrong_scope,),
                expected_receipt_pins=expected_pins,
                expected_receipt_roster_sha256=learning_receipt_roster_sha256(
                    expected_pins
                ),
                now=NOW,
                expected_synthetic_learner_id="synthetic-learner-1",
                freshness_policy=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ),
                expected_freshness_policy_sha256=LearningFreshnessPolicy(
                    "fixture-policy", timedelta(days=1)
                ).sha256,
            )


    def test_work_evidence_and_public_pins_reject_malformed_identity(self):
        evidence = make_evidence()
        for changes in ({"scope": "fixture-research"}, {"status": "verified"},
                        {"provenance": object()}):
            with self.subTest(changes=changes), self.assertRaises(TypeError):
                replace(evidence, **changes)
        pin = learning_receipt_pin(evidence)
        for changes in ({"worksheet_id": "public-worksheet"},
                        {"work_observed_at": None},
                        {"work_observed_at": evidence.submitted_at + timedelta(seconds=1)}):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(pin, **changes)
        experiment = make_evidence(kind=EvidenceKind.EXPERIMENT)
        with self.assertRaises(ValueError):
            replace(learning_receipt_pin(experiment), learner_id="fixture-learner")
        with self.assertRaises(ValueError):
            project((evidence,), learner_id="public-learner")


if __name__ == "__main__":
    unittest.main()

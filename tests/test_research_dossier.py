"""Invented practitioner dossier evidence; no real identities or source retrieval."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import unittest

from ai_quant.research_dossier import (
    CitationRole, ClaimEvidence, DossierError, DossierState, EvidenceTier, ExerciseResult,
    ExerciseSubmission, PractitionerDossier, SourceCitation, WorksheetExercise,
    assess_dossier,
)
from ai_quant.research_knowledge import (
    CredibilityStatus, DispositionReason, KnowledgePurpose, KnowledgeRegistry,
    register_source, revoke_source, revise_source,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope,
    VerificationStatus,
)
from tests.test_research_knowledge import NOW, PROVENANCE, REGISTERED, SCOPE, source


CHECKED = REGISTERED + timedelta(seconds=4)
LEARNER = "fixture-learner-a"


def fixture():
    support = source(source_id="fixture-source-a", provenance=replace(
        PROVENANCE, author="fixture-practitioner-a"
    ))
    contrary = source(source_id="fixture-source-b", content=b"Invented contrary evidence",
                      content_sha256=sha256(b"Invented contrary evidence").hexdigest(),
                      provenance=replace(PROVENANCE, author="fixture-author-b",
                                         locator="fixture-doc-2"))
    registry = KnowledgeRegistry()
    citations, records = [], []
    for item, role, tier in (
        (support, CitationRole.SUPPORT, EvidenceTier.FIRST_PARTY_PRACTITIONER),
        (contrary, CitationRole.CONTRARY, EvidenceTier.REPRODUCIBLE_EMPIRICAL),
    ):
        registry = register_source(registry, source=item, expected_source_sha256=item.sha256,
                                   now=REGISTERED)
        rights_scope = SourceScope(item.source_id, item.provenance.organization, "AU",
                                   MarketProduct.SPOT, SourceOrigin.SYNTHETIC)
        request = RightsRequest(
            rights_scope, DataPurpose.INTERNAL_RESEARCH, item.rights_revision,
            "fixture-evidence", item.rights_evidence_sha256,
        )
        record = RightsRecord(1, request.scope, request.purpose, VerificationStatus.VERIFIED,
                              request.terms_revision, request.evidence_id,
                              request.evidence_sha256, NOW, NOW + timedelta(days=2))
        citations.append(SourceCitation(item.source_id, item.version, item.sha256,
                                        item.purpose, role, tier, request))
        records.append(record)
    claim = ClaimEvidence(
        "claim-a", "Invented hypothesis: costs alter terminal net change.",
        ("Synthetic arithmetic only; no inference about markets.",), tuple(citations),
    )
    exercise = WorksheetExercise("exercise-a", "claim-a", Decimal("100"),
                                 Decimal("95"), Decimal("2.125"))
    dossier = PractitionerDossier(
        "fixture-dossier-a", "fixture-practitioner-a", SCOPE, REGISTERED,
        REGISTERED + timedelta(seconds=1), "fixture-reviewer-a", "c" * 64,
        NOW + timedelta(days=1), (claim,), (exercise,),
    )
    submission = ExerciseSubmission.from_worksheet(
        dossier, exercise, submitted_by="fixture-learner-a",
        submitted_at=REGISTERED + timedelta(seconds=2),
        gross_change_aud=Decimal("-5"), net_change_aud=Decimal("-7.125"),
    )
    return registry, dossier, tuple(records), submission


def assess(data=None, **kwargs):
    registry, dossier, records, submission = fixture() if data is None else data
    return assess_dossier(
        registry, dossier, records, (submission,), **{
            "expected_dossier_sha256": dossier.sha256,
            "expected_registry_sha256": registry.sha256, "expected_learner_id": LEARNER,
            "now": CHECKED, **kwargs,
        },
    )


class DossierTests(unittest.TestCase):
    def test_evidence_linked_review_and_submitted_work(self):
        result = assess()
        self.assertEqual(result.state, DossierState.RESEARCH_ELIGIBLE)
        self.assertTrue(result.synthetic_exercises_complete)
        self.assertEqual(result.exercises[0].result, ExerciseResult.PASS)
        self.assertEqual(result.claims[0].support_count, 1)
        self.assertEqual(result.claims[0].contrary_count, 1)
        self.assertFalse(result.actionable)
        self.assertFalse(result.professionally_qualified)
        self.assertFalse(result.external_sharing_allowed)
        self.assertEqual(result, assess())
        self.assertEqual(result.expected_learner_id, LEARNER)
        self.assertEqual(
            result.provenance_sha256,
            "c49f54e7b34793fa360c3dd256a8fff6dc678ca54425a8b382471b46754aa332",
        )
        self.assertNotIn("ignored external instruction", repr(result))
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(result, assess())

    def test_reading_does_not_complete_exercise_and_wrong_worksheet_fails(self):
        registry, dossier, records, submission = fixture()
        missing = assess_dossier(registry, dossier, records, (),
                                 expected_dossier_sha256=dossier.sha256,
                                 expected_registry_sha256=registry.sha256,
                                 expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(missing.exercises[0].result, ExerciseResult.MISSING)
        self.assertFalse(missing.synthetic_exercises_complete)
        incorrect = ExerciseSubmission.from_worksheet(
            dossier, dossier.exercises[0], submitted_by=submission.submitted_by,
            submitted_at=submission.submitted_at, gross_change_aud=Decimal("-5"),
            net_change_aud=Decimal("-5"),
        )
        result = assess((registry, dossier, records, incorrect))
        self.assertEqual(result.exercises[0].result, ExerciseResult.INCORRECT)
        self.assertFalse(result.synthetic_exercises_complete)
        with self.assertRaises(DossierError):
            replace(submission, work=b"read and understood")
        future = ExerciseSubmission.from_worksheet(
            dossier, dossier.exercises[0], submitted_by=submission.submitted_by,
            submitted_at=CHECKED + timedelta(seconds=1), gross_change_aud=Decimal("-5"),
            net_change_aud=Decimal("-7.125"),
        )
        self.assertEqual(assess((registry, dossier, records, future)).exercises[0].result,
                         ExerciseResult.UNAVAILABLE)

    def test_missing_contrary_evidence_and_low_tier_abstain(self):
        registry, dossier, records, _ = fixture()
        claim = replace(dossier.claims[0], citations=dossier.claims[0].citations[:1])
        incomplete = replace(dossier, claims=(claim,))
        result = assess_dossier(registry, incomplete, records, (),
                                 expected_dossier_sha256=incomplete.sha256,
                                 expected_registry_sha256=registry.sha256,
                                 expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.ABSTAIN)
        citation = replace(dossier.claims[0].citations[0], tier=EvidenceTier.SECONDARY_LEAD)
        weak = replace(dossier, claims=(replace(dossier.claims[0], citations=(
            citation, dossier.claims[0].citations[1],
        )),))
        result = assess_dossier(registry, weak, records, (), expected_dossier_sha256=weak.sha256,
                                 expected_registry_sha256=registry.sha256,
                                 expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)
        self.assertFalse(result.synthetic_exercises_complete)
        empirical = replace(
            dossier.claims[0].citations[0], tier=EvidenceTier.REPRODUCIBLE_EMPIRICAL
        )
        no_first_party = replace(dossier, claims=(replace(dossier.claims[0], citations=(
            empirical, dossier.claims[0].citations[1],
        )),))
        result = assess_dossier(
            registry, no_first_party, records, (), expected_dossier_sha256=no_first_party.sha256,
            expected_registry_sha256=registry.sha256, expected_learner_id=LEARNER, now=CHECKED,
        )
        self.assertEqual(result.state, DossierState.ABSTAIN)

    def test_first_party_attribution_and_duplicate_source_content(self):
        registry, dossier, records, _ = fixture()
        misattributed = replace(dossier, practitioner_id="fixture-other-practitioner")
        result = assess_dossier(registry, misattributed, records, (),
                                 expected_dossier_sha256=misattributed.sha256,
                                 expected_registry_sha256=registry.sha256,
                                 expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)
        support = registry.entries[0].source
        contrary = replace(registry.entries[1].source, content=support.content,
                           content_sha256=support.content_sha256)
        aliased = register_source(KnowledgeRegistry(), source=support,
                                  expected_source_sha256=support.sha256, now=REGISTERED)
        aliased = register_source(aliased, source=contrary,
                                  expected_source_sha256=contrary.sha256, now=REGISTERED)
        claim = replace(dossier.claims[0], citations=(
            dossier.claims[0].citations[0],
            replace(dossier.claims[0].citations[1], source_sha256=contrary.sha256),
        ))
        changed = replace(dossier, claims=(claim,))
        result = assess_dossier(aliased, changed, records, (),
                                expected_dossier_sha256=changed.sha256,
                                expected_registry_sha256=aliased.sha256,
                                expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)

    def test_current_rights_revocation_source_version_and_expiry(self):
        registry, dossier, records, submission = fixture()
        denied = replace(records[0], status=VerificationStatus.REVOKED)
        result = assess((registry, dossier, (denied, records[1]), submission))
        self.assertEqual(result.state, DossierState.QUARANTINED)
        self.assertFalse(result.synthetic_exercises_complete)
        revoked = revoke_source(
            registry, source_id=registry.entries[0].source.source_id, version=1,
            expected_source_sha256=registry.entries[0].source.sha256,
            reason=DispositionReason.RETRACTED, now=CHECKED,
        )
        self.assertEqual(assess((revoked, dossier, records, submission)).state,
                         DossierState.QUARANTINED)
        original = registry.entries[0].source
        successor = replace(original, version=2, predecessor_sha256=original.sha256)
        revised = revise_source(registry, source=successor,
                                expected_source_sha256=successor.sha256, now=CHECKED)
        self.assertEqual(assess((revised, dossier, records, submission)).state,
                         DossierState.QUARANTINED)
        self.assertEqual(assess(now=NOW + timedelta(days=2)).state, DossierState.ABSTAIN)

    def test_pins_scope_and_source_credibility(self):
        registry, dossier, records, submission = fixture()
        with self.assertRaises(DossierError):
            assess(expected_dossier_sha256="0" * 64)
        with self.assertRaises(DossierError):
            assess(expected_registry_sha256="0" * 64)
        self.assertEqual(assess((registry, dossier, records[:1], submission)).state,
                         DossierState.QUARANTINED)
        with self.assertRaises(DossierError):
            assess((registry, dossier, (*records, records[0]), submission))
        item = replace(registry.entries[0].source, credibility=CredibilityStatus.UNVERIFIED)
        new_registry = register_source(KnowledgeRegistry(), source=item,
                                       expected_source_sha256=item.sha256, now=REGISTERED)
        other = registry.entries[1].source
        new_registry = register_source(new_registry, source=other,
                                       expected_source_sha256=other.sha256, now=REGISTERED)
        changed_citation = replace(dossier.claims[0].citations[0], source_sha256=item.sha256)
        changed_claim = replace(dossier.claims[0], citations=(
            changed_citation, dossier.claims[0].citations[1],
        ))
        changed_dossier = replace(dossier, claims=(changed_claim,))
        result = assess_dossier(new_registry, changed_dossier, records, (),
                                 expected_dossier_sha256=changed_dossier.sha256,
                                 expected_registry_sha256=new_registry.sha256,
                                 expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)

    def test_invalid_dossier_claim_scope_and_submissions(self):
        registry, dossier, records, submission = fixture()
        with self.assertRaises(ValueError):
            replace(dossier, practitioner_id="real-person")
        with self.assertRaises(ValueError):
            replace(dossier.claims[0], limitations=())
        with self.assertRaises(ValueError):
            replace(dossier.claims[0], citations=dossier.claims[0].citations * 2)
        with self.assertRaises(DossierError):
            assess_dossier(registry, dossier, records, (submission, submission),
                            expected_dossier_sha256=dossier.sha256,
                            expected_registry_sha256=registry.sha256,
                            expected_learner_id=LEARNER, now=CHECKED)
        with self.assertRaises(ValueError):
            replace(dossier, reviewed_at=REGISTERED - timedelta(seconds=1))


    def test_review_cannot_use_later_registered_source_or_changed_rights_pin(self):
        registry, dossier, records, _ = fixture()
        later = KnowledgeRegistry()
        for entry in registry.entries:
            later = register_source(later, source=entry.source,
                                    expected_source_sha256=entry.source.sha256, now=CHECKED)
        result = assess_dossier(later, dossier, records, (),
                                expected_dossier_sha256=dossier.sha256,
                                expected_registry_sha256=later.sha256,
                                expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)
        citation = dossier.claims[0].citations[0]
        request = replace(citation.rights_request, evidence_sha256="d" * 64)
        changed = replace(dossier, claims=(replace(dossier.claims[0], citations=(
            replace(citation, rights_request=request), dossier.claims[0].citations[1],
        )),))
        matching = replace(records[0], evidence_sha256="d" * 64)
        result = assess_dossier(registry, changed, (matching, records[1]), (),
                                expected_dossier_sha256=changed.sha256,
                                expected_registry_sha256=registry.sha256,
                                expected_learner_id=LEARNER, now=CHECKED)
        self.assertEqual(result.state, DossierState.QUARANTINED)

    def test_practitioner_cannot_review_own_dossier(self):
        _, dossier, _, _ = fixture()
        with self.assertRaises(ValueError):
            replace(dossier, reviewer=dossier.practitioner_id)

    def test_mixed_learners_cannot_complete_dossier(self):
        registry, dossier, records, _ = fixture()
        another = replace(dossier.exercises[0], exercise_id="exercise-b")
        extended = replace(dossier, exercises=(dossier.exercises[0], another))
        work = tuple(ExerciseSubmission.from_worksheet(
            extended, exercise, submitted_by=learner,
            submitted_at=REGISTERED + timedelta(seconds=2),
            gross_change_aud=Decimal("-5"), net_change_aud=Decimal("-7.125"),
        ) for exercise, learner in zip(extended.exercises, (LEARNER, "fixture-learner-b")))
        result = assess_dossier(registry, extended, records, work,
                                expected_dossier_sha256=extended.sha256,
                                expected_registry_sha256=registry.sha256,
                                expected_learner_id=LEARNER, now=CHECKED)
        self.assertFalse(result.synthetic_exercises_complete)
        self.assertEqual(tuple(item.result for item in result.exercises),
                         (ExerciseResult.PASS, ExerciseResult.LEARNER_MISMATCH))
        corrected = ExerciseSubmission.from_worksheet(
            extended, another, submitted_by=LEARNER,
            submitted_at=REGISTERED + timedelta(seconds=2),
            gross_change_aud=Decimal("-5"), net_change_aud=Decimal("-7.125"),
        )
        completed = assess_dossier(
            registry, extended, records, (work[0], corrected),
            expected_dossier_sha256=extended.sha256, expected_registry_sha256=registry.sha256,
            expected_learner_id=LEARNER, now=CHECKED,
        )
        self.assertTrue(completed.synthetic_exercises_complete)

    def test_expected_learner_required_and_pinned_even_without_work(self):
        registry, dossier, records, submission = fixture()
        other = assess(expected_learner_id="fixture-learner-b")
        self.assertEqual(other.exercises[0].result, ExerciseResult.LEARNER_MISMATCH)
        self.assertFalse(other.synthetic_exercises_complete)
        with self.assertRaises(ValueError):
            assess(expected_learner_id="real-person")
        with self.assertRaises(TypeError):
            assess_dossier(
                registry, dossier, records, (submission,),
                expected_dossier_sha256=dossier.sha256, expected_registry_sha256=registry.sha256,
                now=CHECKED,
            )
        blank = tuple(assess_dossier(
            registry, dossier, records, (), expected_dossier_sha256=dossier.sha256,
            expected_registry_sha256=registry.sha256, expected_learner_id=learner, now=CHECKED,
        ) for learner in (LEARNER, "fixture-learner-b"))
        self.assertNotEqual(blank[0].provenance_sha256, blank[1].provenance_sha256)
        self.assertFalse(blank[0].synthetic_exercises_complete)
        self.assertFalse(blank[1].synthetic_exercises_complete)

    def test_reject_untyped_or_unbounded_dossier_and_worksheet_inputs(self):
        registry, dossier, records, submission = fixture()
        citation, claim, exercise = dossier.claims[0].citations[0], dossier.claims[0], dossier.exercises[0]
        for changes in (
            {"version": True}, {"purpose": KnowledgePurpose.TRAINING}, {"role": "support"},
            {"rights_request": None}, {"source_id": "fixture-other-source"},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(citation, **changes)
        for changes in ({"statement": ""}, {"citations": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(claim, **changes)
        for changes in (
            {"scope": replace(SCOPE, environment=type(SCOPE.environment).PAPER)},
            {"claims": []}, {"exercises": ()},
            {"exercises": (replace(exercise, claim_id="other"),)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(dossier, **changes)
        with self.assertRaises(ValueError):
            replace(exercise, opening_value_aud=Decimal("1000000000000"),
                    closing_value_aud=Decimal("0"), costs_aud=Decimal("1000000000000"))
        for changes in ({"gross_change_aud": 1.0}, {"gross_change_aud": Decimal("-0")},
                        {"work": b""}):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(submission, **changes)
        with self.assertRaises(DossierError):
            ExerciseSubmission.from_worksheet(
                dossier, replace(exercise, exercise_id="other"), submitted_by=LEARNER,
                submitted_at=CHECKED, gross_change_aud=Decimal("-5"),
                net_change_aud=Decimal("-7.125"),
            )
        for changes in ({"expected_learner_id": ""}, {"expected_dossier_sha256": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assess(**changes)
        for invalid_registry, invalid_rights, invalid_work in (
            (None, records, (submission,)), (registry, list(records), (submission,)),
            (registry, records, [submission]),
        ):
            with self.assertRaises(DossierError):
                assess_dossier(
                    invalid_registry, dossier, invalid_rights, invalid_work,
                    expected_dossier_sha256=dossier.sha256,
                    expected_registry_sha256=registry.sha256,
                    expected_learner_id=LEARNER, now=CHECKED,
                )

    def test_missing_source_and_worksheet_for_different_dossier_are_denied(self):
        registry, dossier, records, _ = fixture()
        other = registry.entries[1].source
        partial = register_source(KnowledgeRegistry(), source=other,
                                  expected_source_sha256=other.sha256, now=REGISTERED)
        missing = assess_dossier(
            partial, dossier, records, (), expected_dossier_sha256=dossier.sha256,
            expected_registry_sha256=partial.sha256, expected_learner_id=LEARNER, now=CHECKED,
        )
        self.assertEqual(missing.state, DossierState.QUARANTINED)
        changed = replace(dossier, review_evidence_sha256="d" * 64)
        wrong = ExerciseSubmission.from_worksheet(
            changed, changed.exercises[0], submitted_by=LEARNER, submitted_at=CHECKED,
            gross_change_aud=Decimal("-5"), net_change_aud=Decimal("-7.125"),
        )
        with self.assertRaises(DossierError):
            assess((registry, dossier, records, wrong))

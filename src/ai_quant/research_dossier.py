"""Evidence-linked invented practitioner dossiers; never retrieve or execute text.

All identities are fixtures. A declared citation role or source tier is an
assertion for this educational contract, not independent verification of
meaning, authorship, reputation, professional mastery, or a trading edge.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from hashlib import sha256
import hmac
import re

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.research_knowledge import (
    KnowledgePurpose, KnowledgeRegistry, assess_source,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, evaluate_source_rights,
)


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_CLAIMS = 32
_MAX_CITATIONS = 16
_MAX_EXERCISES = 64
_MAX_RIGHTS = 512
_MAX_TEXT = 2048
_MAX_WORK = 4096


class DossierError(ValueError):
    """Immutable synthetic dossier or submitted evidence is inconsistent."""


class CitationRole(Enum):
    SUPPORT = "support"
    CONTRARY = "contrary"


class EvidenceTier(Enum):
    OFFICIAL_GUIDANCE = "official-guidance"
    REPRODUCIBLE_EMPIRICAL = "reproducible-empirical"
    FIRST_PARTY_PRACTITIONER = "first-party-practitioner"
    SECONDARY_LEAD = "secondary-lead"
    UNTRUSTED_LEAD = "untrusted-lead"


class DossierState(Enum):
    RESEARCH_ELIGIBLE = "synthetic-research-evidence-only"
    ABSTAIN = "abstain"
    QUARANTINED = "quarantined"


class DossierReason(Enum):
    STALE_CONTEXT = "dossier-or-registry-not-current"
    UNQUALIFIED_TIER = "source-tier-not-credible-evidence"
    SOURCE_UNAVAILABLE = "source-version-not-research-eligible"
    SOURCE_SCOPE = "source-scope-or-review-mismatch"
    RIGHTS_DENIED = "current-source-rights-denied"
    DUPLICATE_EVIDENCE = "same-source-content-used-as-distinct-evidence"
    MISSING_SUPPORT = "missing-credible-support"
    MISSING_PRACTITIONER_SUPPORT = "missing-first-party-practitioner-support"
    MISSING_CONTRARY = "missing-credible-contrary-evidence"


class ExerciseResult(Enum):
    PASS = "synthetic-worksheet-pass"
    INCORRECT = "incorrect-worksheet"
    MISSING = "missing-submitted-worksheet"
    UNAVAILABLE = "worksheet-not-available-at-check"
    LEARNER_MISMATCH = "worksheet-submitter-does-not-match-expected-learner"


def _identifier(value: str, *, fixture: bool = False) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded identifier required")
    if fixture and (not value.startswith("fixture-") or value == "fixture-"):
        raise ValueError("Synthetic identity requires the reserved fixture namespace")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _text(value: str) -> None:
    if type(value) is not str or not value.strip() or len(value) > _MAX_TEXT:
        raise ValueError("Bounded nonempty inert text required")


def _signed(value: Decimal) -> None:
    if type(value) is not Decimal:
        raise TypeError("Worksheet requires exact Decimal values")
    if value.is_zero() and value.is_signed():
        raise ValueError("Ambiguous signed zero worksheet value")
    validate_decimal(value.copy_abs())


def _rights_payload(request: RightsRequest) -> dict:
    return {
        "schema": request.schema_version, "scope": request.scope.to_dict(),
        "purpose": request.purpose.value, "terms_revision": request.terms_revision,
        "evidence_id": request.evidence_id, "evidence_sha256": request.evidence_sha256,
    }


@dataclass(frozen=True, slots=True)
class SourceCitation:
    source_id: str
    version: int
    source_sha256: str
    purpose: KnowledgePurpose
    role: CitationRole
    tier: EvidenceTier
    rights_request: RightsRequest

    def __post_init__(self) -> None:
        _identifier(self.source_id, fixture=True)
        if type(self.version) is not int or not 1 <= self.version < 1 << 63:
            raise ValueError("Explicit bounded source version required")
        _digest(self.source_sha256)
        if type(self.purpose) is not KnowledgePurpose or self.purpose not in (
            KnowledgePurpose.RESEARCH, KnowledgePurpose.EDUCATION
        ):
            raise ValueError("Only synthetic research and education citations are supported")
        if type(self.role) is not CitationRole or type(self.tier) is not EvidenceTier:
            raise TypeError("Explicit citation role and evidence tier required")
        if type(self.rights_request) is not RightsRequest:
            raise TypeError("Explicit current rights request required")
        scope = self.rights_request.scope
        if (scope.origin is not SourceOrigin.SYNTHETIC or scope.product is not MarketProduct.SPOT
                or scope.source_id != self.source_id
                or self.rights_request.purpose is not DataPurpose.INTERNAL_RESEARCH):
            raise ValueError("Citation requires matching synthetic internal-research rights")

    def payload(self) -> dict:
        return {
            "source_id": self.source_id, "version": self.version,
            "source_sha256": self.source_sha256,
            "purpose": self.purpose.value, "role": self.role.value, "tier": self.tier.value,
            "rights_request": _rights_payload(self.rights_request),
        }


@dataclass(frozen=True, slots=True)
class ClaimEvidence:
    """An invented, inert hypothesis with explicit limitations and evidence links."""

    claim_id: str
    statement: str
    limitations: tuple[str, ...]
    citations: tuple[SourceCitation, ...]

    def __post_init__(self) -> None:
        _identifier(self.claim_id)
        _text(self.statement)
        if type(self.limitations) is not tuple or not 0 < len(self.limitations) <= 16:
            raise ValueError("Explicit bounded limitations required")
        for value in self.limitations:
            _text(value)
        if (type(self.citations) is not tuple or not 0 < len(self.citations) <= _MAX_CITATIONS
                or any(type(item) is not SourceCitation for item in self.citations)):
            raise ValueError("Bounded immutable citations required")
        keys = tuple(item.source_id for item in self.citations)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("Citation source identities must be sorted and distinct")

    def payload(self) -> dict:
        return {
            "claim_id": self.claim_id, "statement": self.statement, "limitations": self.limitations,
            "citations": [item.payload() for item in self.citations],
        }


@dataclass(frozen=True, slots=True)
class WorksheetExercise:
    """Invented net-after-cost arithmetic; no real market or executable order."""

    exercise_id: str
    claim_id: str
    opening_value_aud: Decimal
    closing_value_aud: Decimal
    costs_aud: Decimal

    def __post_init__(self) -> None:
        _identifier(self.exercise_id)
        _identifier(self.claim_id)
        for value in (self.opening_value_aud, self.closing_value_aud, self.costs_aud):
            validate_decimal(value)
        # Keep signed worksheet answers inside the same bounded domain.
        net = (Fraction(self.closing_value_aud) - Fraction(self.opening_value_aud)
               - Fraction(self.costs_aud))
        if abs(net) > 10**12:
            raise ValueError("Synthetic worksheet result exceeds supported range")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-practitioner-net-worksheet-v1",
            "exercise_id": self.exercise_id, "claim_id": self.claim_id,
            "opening_value_aud": self.opening_value_aud,
            "closing_value_aud": self.closing_value_aud, "costs_aud": self.costs_aud,
        })


@dataclass(frozen=True, slots=True)
class PractitionerDossier:
    dossier_id: str
    practitioner_id: str
    scope: Scope
    created_at: datetime
    reviewed_at: datetime
    reviewer: str
    review_evidence_sha256: str
    expires_at: datetime
    claims: tuple[ClaimEvidence, ...]
    exercises: tuple[WorksheetExercise, ...]

    def __post_init__(self) -> None:
        for value in (self.dossier_id, self.practitioner_id, self.reviewer):
            _identifier(value, fixture=True)
        if self.practitioner_id == self.reviewer:
            raise ValueError("Synthetic practitioner and independent dossier reviewer must differ")
        _digest(self.review_evidence_sha256)
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Explicit historical synthetic dossier scope required")
        for field in ("created_at", "reviewed_at", "expires_at"):
            object.__setattr__(self, field, utc_time(getattr(self, field)))
        if (not self.created_at <= self.reviewed_at < self.expires_at
                or self.expires_at - self.created_at > timedelta(days=366)):
            raise ValueError("Explicit bounded dossier review lifetime required")
        if (type(self.claims) is not tuple or not 0 < len(self.claims) <= _MAX_CLAIMS
                or any(type(item) is not ClaimEvidence for item in self.claims)):
            raise ValueError("Bounded immutable dossier claims required")
        if (type(self.exercises) is not tuple or not 0 < len(self.exercises) <= _MAX_EXERCISES
                or any(type(item) is not WorksheetExercise for item in self.exercises)):
            raise ValueError("Bounded immutable submitted-work exercises required")
        claim_ids = tuple(item.claim_id for item in self.claims)
        exercise_ids = tuple(item.exercise_id for item in self.exercises)
        if (claim_ids != tuple(sorted(set(claim_ids)))
                or exercise_ids != tuple(sorted(set(exercise_ids)))
                or {item.claim_id for item in self.exercises} != set(claim_ids)):
            raise ValueError("Distinct sorted claims/exercises and an exercise per claim required")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-practitioner-dossier-v1",
            "dossier_id": self.dossier_id, "practitioner_id": self.practitioner_id,
            "scope": {"sleeve": self.scope.sleeve, "environment": self.scope.environment.value},
            "created_at": self.created_at, "reviewed_at": self.reviewed_at,
            "reviewer": self.reviewer, "review_evidence_sha256": self.review_evidence_sha256,
            "expires_at": self.expires_at, "claims": [item.payload() for item in self.claims],
            "exercises": [item.sha256 for item in self.exercises],
        })


def _worksheet_payload(dossier_sha256: str, exercise_sha256: str, exercise_id: str,
                       submitted_by: str, submitted_at: datetime,
                       gross: Decimal, net: Decimal) -> bytes:
    return canonical_json({
        "schema": "synthetic-practitioner-worksheet-submission-v1",
        "dossier_sha256": dossier_sha256, "exercise_sha256": exercise_sha256,
        "exercise_id": exercise_id, "submitted_by": submitted_by, "submitted_at": submitted_at,
        "gross_change_aud": format(gross, "f"), "net_change_aud": format(net, "f"),
    })


@dataclass(frozen=True, slots=True)
class ExerciseSubmission:
    """Actual typed numeric work and exact canonical worksheet evidence bytes."""

    dossier_sha256: str
    exercise_sha256: str
    exercise_id: str
    submitted_by: str
    submitted_at: datetime
    gross_change_aud: Decimal
    net_change_aud: Decimal
    work: bytes
    work_sha256: str

    def __post_init__(self) -> None:
        for value in (self.dossier_sha256, self.exercise_sha256, self.work_sha256):
            _digest(value)
        _identifier(self.exercise_id)
        _identifier(self.submitted_by, fixture=True)
        object.__setattr__(self, "submitted_at", utc_time(self.submitted_at))
        _signed(self.gross_change_aud)
        _signed(self.net_change_aud)
        if type(self.work) is not bytes or not 0 < len(self.work) <= _MAX_WORK:
            raise DossierError("Bounded immutable submitted worksheet required")
        expected = _worksheet_payload(
            self.dossier_sha256, self.exercise_sha256, self.exercise_id,
            self.submitted_by, self.submitted_at, self.gross_change_aud, self.net_change_aud,
        )
        if self.work != expected or not hmac.compare_digest(sha256(self.work).hexdigest(),
                                                           self.work_sha256):
            raise DossierError("Submitted worksheet bytes or digest do not match typed work")

    @classmethod
    def from_worksheet(cls, dossier: PractitionerDossier, exercise: WorksheetExercise, *,
                       submitted_by: str, submitted_at: datetime, gross_change_aud: Decimal,
                       net_change_aud: Decimal) -> "ExerciseSubmission":
        if (type(dossier) is not PractitionerDossier or type(exercise) is not WorksheetExercise
                or exercise not in dossier.exercises):
            raise DossierError("Worksheet must belong to the exact dossier")
        stamp = utc_time(submitted_at)
        _signed(gross_change_aud)
        _signed(net_change_aud)
        work = _worksheet_payload(dossier.sha256, exercise.sha256, exercise.exercise_id,
                                  submitted_by, stamp, gross_change_aud, net_change_aud)
        return cls(dossier.sha256, exercise.sha256, exercise.exercise_id, submitted_by, stamp,
                   gross_change_aud, net_change_aud, work, sha256(work).hexdigest())


@dataclass(frozen=True, slots=True)
class ClaimAssessment:
    claim_id: str
    state: DossierState
    reasons: tuple[DossierReason, ...]
    support_count: int
    contrary_count: int
    source_assessment_sha256: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExerciseAssessment:
    exercise_id: str
    result: ExerciseResult
    work_sha256: str | None


@dataclass(frozen=True, slots=True)
class DossierAssessment:
    state: DossierState
    dossier_sha256: str
    registry_sha256: str
    expected_learner_id: str
    checked_at: datetime
    claims: tuple[ClaimAssessment, ...]
    exercises: tuple[ExerciseAssessment, ...]
    provenance_sha256: str

    @property
    def synthetic_exercises_complete(self) -> bool:
        return self.state is DossierState.RESEARCH_ELIGIBLE and all(
            item.result is ExerciseResult.PASS for item in self.exercises
        )

    @property
    def actionable(self) -> bool:
        return False

    @property
    def professionally_qualified(self) -> bool:
        return False

    @property
    def external_sharing_allowed(self) -> bool:
        return False


def _claim(registry: KnowledgeRegistry, dossier: PractitionerDossier, claim: ClaimEvidence,
           indexed: dict, now: datetime) -> ClaimAssessment:
    reasons: set[DossierReason] = set()
    support = contrary = practitioner_support = 0
    decisions = []
    seen_content = set()
    for citation in claim.citations:
        assessed = assess_source(
            registry, source_id=citation.source_id, version=citation.version,
            purpose=citation.purpose, expected_source_sha256=citation.source_sha256, now=now,
        )
        entry = next((entry for entry in registry.entries if (
            entry.source.source_id, entry.source.version
        ) == (citation.source_id, citation.version)), None)
        request = citation.rights_request
        rights = evaluate_source_rights(
            request, indexed.get((request.scope, request.purpose)), checked_at=now
        )
        invalid = set()
        if not assessed.research_usable:
            invalid.add(DossierReason.SOURCE_UNAVAILABLE)
        if (entry is None or entry.source.scope != dossier.scope
                or entry.registered_at > dossier.reviewed_at
                or request.scope.venue_entity != entry.source.provenance.organization
                or request.terms_revision != entry.source.rights_revision
                or request.evidence_sha256 != entry.source.rights_evidence_sha256
                or citation.tier is EvidenceTier.FIRST_PARTY_PRACTITIONER
                and entry.source.provenance.author != dossier.practitioner_id):
            invalid.add(DossierReason.SOURCE_SCOPE)
        if not rights.allowed:
            invalid.add(DossierReason.RIGHTS_DENIED)
        if citation.tier in (EvidenceTier.SECONDARY_LEAD, EvidenceTier.UNTRUSTED_LEAD):
            invalid.add(DossierReason.UNQUALIFIED_TIER)
        if entry is not None:
            if entry.source.content_sha256 in seen_content:
                invalid.add(DossierReason.DUPLICATE_EVIDENCE)
            seen_content.add(entry.source.content_sha256)
        if not invalid:
            if citation.role is CitationRole.SUPPORT:
                support += 1
                if citation.tier is EvidenceTier.FIRST_PARTY_PRACTITIONER:
                    practitioner_support += 1
            else:
                contrary += 1
        reasons.update(invalid)
        decisions.append(canonical_hash({
            "schema": "synthetic-dossier-citation-assessment-v1", "citation": citation.payload(),
            "source_state": assessed.state.value,
            "source_reasons": [reason.value for reason in assessed.reasons],
            "source_sha256": assessed.source_sha256, "registry_sha256": assessed.registry_sha256,
            "rights_record_sha256": rights.record_sha256,
            "rights_reasons": [reason.value for reason in rights.reasons],
            "reasons": [reason.value for reason in DossierReason if reason in invalid],
            "checked_at": now,
        }))
    quarantined = bool(reasons)
    if not support:
        reasons.add(DossierReason.MISSING_SUPPORT)
    if not practitioner_support:
        reasons.add(DossierReason.MISSING_PRACTITIONER_SUPPORT)
    if not contrary:
        reasons.add(DossierReason.MISSING_CONTRARY)
    state = (DossierState.QUARANTINED if quarantined else DossierState.ABSTAIN
             if reasons else DossierState.RESEARCH_ELIGIBLE)
    return ClaimAssessment(claim.claim_id, state,
                           tuple(reason for reason in DossierReason if reason in reasons),
                           support, contrary, tuple(decisions))


def _exercise(dossier: PractitionerDossier, exercise: WorksheetExercise,
              submission: ExerciseSubmission | None, expected_learner_id: str,
              now: datetime) -> ExerciseAssessment:
    if submission is None:
        return ExerciseAssessment(exercise.exercise_id, ExerciseResult.MISSING, None)
    if (submission.dossier_sha256 != dossier.sha256
            or submission.exercise_sha256 != exercise.sha256):
        raise DossierError("Submitted worksheet is not pinned to this dossier and exercise")
    if submission.submitted_by != expected_learner_id:
        result = ExerciseResult.LEARNER_MISMATCH
    elif (not dossier.reviewed_at <= submission.submitted_at < dossier.expires_at
          or submission.submitted_at > now):
        result = ExerciseResult.UNAVAILABLE
    else:
        gross = Fraction(exercise.closing_value_aud) - Fraction(exercise.opening_value_aud)
        net = gross - Fraction(exercise.costs_aud)
        result = (ExerciseResult.PASS if Fraction(submission.gross_change_aud) == gross
                  and Fraction(submission.net_change_aud) == net else ExerciseResult.INCORRECT)
    return ExerciseAssessment(exercise.exercise_id, result, submission.work_sha256)


def assess_dossier(
    registry: KnowledgeRegistry,
    dossier: PractitionerDossier,
    current_rights: tuple[RightsRecord, ...],
    submissions: tuple[ExerciseSubmission, ...],
    *,
    expected_dossier_sha256: str,
    expected_registry_sha256: str,
    expected_learner_id: str,
    now: datetime,
) -> DossierAssessment:
    """Review exact current synthetic citations, contrary evidence and worksheets.

    Current rights are an independently supplied fixture record snapshot with
    no external licence authority. Source registry assessment handles
    supersession, expiry, credibility, revocation and quarantine. No source
    text is decoded, interpreted, copied into the result, or executed.
    Citation role/tier and limitations are declared review metadata, not
    proof of semantic source support. First-party evidence must name the
    invented practitioner exactly; duplicated content is quarantined.
    Missing first-party support or contrary evidence abstains.
    Correct submitted arithmetic is synthetic exercise evidence only; reading,
    attention, reputation and unsupported claims never complete an exercise.
    Each worksheet must belong to the independently expected fixture learner;
    mixed or substituted learner receipts cannot establish completion.
    """
    if type(registry) is not KnowledgeRegistry or type(dossier) is not PractitionerDossier:
        raise DossierError("Explicit immutable registry and synthetic dossier required")
    _digest(expected_dossier_sha256)
    _digest(expected_registry_sha256)
    _identifier(expected_learner_id, fixture=True)
    if (not hmac.compare_digest(dossier.sha256, expected_dossier_sha256)
            or not hmac.compare_digest(registry.sha256, expected_registry_sha256)):
        raise DossierError("Independent dossier or current registry pin mismatch")
    checked = utc_time(now)
    if (type(current_rights) is not tuple or len(current_rights) > _MAX_RIGHTS
            or any(type(record) is not RightsRecord for record in current_rights)):
        raise DossierError("Bounded immutable current rights required")
    indexed = {}
    for record in current_rights:
        key = (record.scope, record.purpose)
        if key in indexed:
            raise DossierError("Ambiguous current rights record")
        indexed[key] = record
    if (type(submissions) is not tuple or len(submissions) > _MAX_EXERCISES
            or any(type(item) is not ExerciseSubmission for item in submissions)):
        raise DossierError("Bounded immutable submitted evidence required")
    by_exercise = {item.exercise_id: item for item in submissions}
    if (len(by_exercise) != len(submissions)
            or set(by_exercise) - {item.exercise_id for item in dossier.exercises}):
        raise DossierError("Duplicate or unknown worksheet submission")
    if (not dossier.reviewed_at <= checked < dossier.expires_at
            or registry.last_changed_at is not None and checked < registry.last_changed_at):
        claims = tuple(ClaimAssessment(
            claim.claim_id, DossierState.ABSTAIN, (DossierReason.STALE_CONTEXT,), 0, 0, (),
        ) for claim in dossier.claims)
    else:
        claims = tuple(
            _claim(registry, dossier, claim, indexed, checked) for claim in dossier.claims
        )
    exercises = tuple(
        _exercise(dossier, item, by_exercise.get(item.exercise_id), expected_learner_id, checked)
        for item in dossier.exercises
    )
    if any(item.state is DossierState.QUARANTINED for item in claims):
        state = DossierState.QUARANTINED
    elif any(item.state is DossierState.ABSTAIN for item in claims):
        state = DossierState.ABSTAIN
    else:
        state = DossierState.RESEARCH_ELIGIBLE
    digest = canonical_hash({
        "schema": "synthetic-practitioner-dossier-assessment-v2",
        "state": state.value, "dossier_sha256": dossier.sha256,
        "registry_sha256": registry.sha256, "expected_learner_id": expected_learner_id,
        "checked_at": checked,
        "claims": [
            [item.claim_id, item.state.value, [reason.value for reason in item.reasons],
             item.support_count, item.contrary_count, item.source_assessment_sha256]
            for item in claims
        ],
        "exercises": [
            [item.exercise_id, item.result.value, item.work_sha256] for item in exercises
        ],
    })
    return DossierAssessment(state, dossier.sha256, registry.sha256, expected_learner_id,
                             checked, claims, exercises, digest)

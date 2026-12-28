"""Pure projection of finite synthetic learning evidence for dashboard use.

The projection reports synthetic work observations and submitted receipts, not
reading or inferred competence. It has no persistence, provider, network,
model-training, promotion or action capability. Digests bind caller-supplied
content; they are not signatures or independent authentication. Expected
curriculum digests, receipt pins, learner identity, and freshness policy must
come from separately maintained fixture expectations; they are assertions,
not authenticated authority or evidence about real users.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_SUBJECTS = 80
_MAX_EXERCISES_PER_SUBJECT = 64
_MAX_EXERCISES = 4096
_MAX_RECEIPTS = 4096
_MAX_STALENESS_SECONDS = 366 * 24 * 60 * 60


class ProvenanceOrigin(Enum):
    """Only locally declared synthetic fixture provenance is accepted."""

    SYNTHETIC = "synthetic"


class EvidenceKind(Enum):
    EXERCISE = "exercise"
    EXPERIMENT = "experiment"
    DRIFT = "drift"
    VALIDATION = "validation"


class EvidenceStatus(Enum):
    VERIFIED = "verified"
    FAILED = "failed"
    UNQUALIFIED = "unqualified"


class EvidenceFreshness(Enum):
    CURRENT = "current"
    STALE = "stale"


def _identifier(value: str, name: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"Bounded {name} identifier required")


def _digest(value: str, name: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError(f"Canonical {name} SHA-256 required")


@dataclass(frozen=True, slots=True)
class LearningFreshnessPolicy:
    """Bounded freshness context whose digest must be pinned independently."""

    policy_id: str
    max_age: timedelta

    def __post_init__(self) -> None:
        _identifier(self.policy_id, "freshness policy")
        if type(self.max_age) is not timedelta:
            raise TypeError("Explicit maximum evidence age required")
        if (self.max_age <= timedelta(0)
                or self.max_age > timedelta(seconds=_MAX_STALENESS_SECONDS)
                or self.max_age % timedelta(seconds=1) != timedelta(0)):
            raise ValueError("Maximum evidence age must be a whole bounded second count")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-learning-freshness-policy-v1",
            "policy_id": self.policy_id,
            "max_age_seconds": self.max_age.days * 86400 + self.max_age.seconds,
        })


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _synthetic_scope(scope: Scope) -> bool:
    return (type(scope) is Scope
            and scope.environment is Environment.HISTORICAL
            and scope.sleeve.startswith(("fixture-", "synthetic-")))


@dataclass(frozen=True, slots=True)
class LearningSubject:
    """One supplied finite curriculum subject and its required exercise IDs."""

    subject_id: str
    exercise_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.subject_id, "curriculum subject")
        if (type(self.exercise_ids) is not tuple
                or not 1 <= len(self.exercise_ids) <= _MAX_EXERCISES_PER_SUBJECT):
            raise ValueError("A bounded immutable required-exercise tuple is required")
        for exercise_id in self.exercise_ids:
            _identifier(exercise_id, "required exercise")
        if len(set(self.exercise_ids)) != len(self.exercise_ids):
            raise ValueError("Required exercise identities must be unique per subject")


@dataclass(frozen=True, slots=True)
class EvidenceProvenance:
    """Content provenance; synthetic identity is a declaration, not authentication."""

    origin: ProvenanceOrigin
    source_id: str
    source_sha256: str
    recorded_at: datetime
    provenance_sha256: str

    def __post_init__(self) -> None:
        if type(self.origin) is not ProvenanceOrigin or self.origin is not ProvenanceOrigin.SYNTHETIC:
            raise ValueError("Synthetic-only evidence provenance required")
        _identifier(self.source_id, "synthetic source")
        if not self.source_id.startswith(("fixture-", "synthetic-")):
            raise ValueError("Synthetic source identifiers must be explicitly fixture-scoped")
        _digest(self.source_sha256, "source")
        _digest(self.provenance_sha256, "provenance")
        object.__setattr__(self, "recorded_at", utc_time(self.recorded_at))

    def preimage(self) -> dict[str, object]:
        return {
            "kind": "synthetic-learning-provenance-v1",
            "origin": self.origin.value,
            "source_id": self.source_id,
            "source_sha256": self.source_sha256,
            "recorded_at": self.recorded_at,
        }

    @property
    def content_sha256(self) -> str:
        return canonical_hash(self.preimage())


@dataclass(frozen=True, slots=True)
class LearningEvidence:
    """Immutable synthetic receipt for an exercise or learning status record."""

    receipt_id: str
    kind: EvidenceKind
    evidence_id: str
    subject_id: str | None
    scope: Scope
    status: EvidenceStatus
    submitted_at: datetime
    provenance: EvidenceProvenance
    receipt_sha256: str
    learner_id: str | None = None
    worksheet_id: str | None = None
    worksheet_sha256: str | None = None
    work_observed_at: datetime | None = None

    def __post_init__(self) -> None:
        _identifier(self.receipt_id, "receipt")
        _identifier(self.evidence_id, "evidence")
        if type(self.kind) is not EvidenceKind:
            raise TypeError("Explicit learning evidence kind required")
        if self.kind is EvidenceKind.EXERCISE:
            _identifier(self.subject_id, "exercise subject")
            _identifier(self.learner_id, "synthetic learner")
            if not self.learner_id.startswith(("fixture-", "synthetic-")):
                raise ValueError("Exercise learner must be explicitly synthetic")
            _identifier(self.worksheet_id, "exercise worksheet")
            if not self.worksheet_id.startswith(("fixture-", "synthetic-")):
                raise ValueError("Exercise worksheet must be explicitly fixture-scoped")
            _digest(self.worksheet_sha256, "worksheet")
            if not isinstance(self.work_observed_at, datetime):
                raise TypeError("Verified work observation timestamp required")
            object.__setattr__(self, "work_observed_at", utc_time(self.work_observed_at))
            if self.work_observed_at > utc_time(self.submitted_at):
                raise ValueError("Verified work observation cannot postdate submission")
        elif self.subject_id is not None:
            raise ValueError("Only exercise evidence may name a curriculum subject")
        elif any(value is not None for value in (
                self.learner_id, self.worksheet_id, self.worksheet_sha256,
                self.work_observed_at)):
            raise ValueError("Only exercise evidence may bind learner work")
        if type(self.scope) is not Scope:
            raise TypeError("Explicit evidence scope required")
        if type(self.status) is not EvidenceStatus:
            raise TypeError("Explicit evidence status required")
        if type(self.provenance) is not EvidenceProvenance:
            raise TypeError("Immutable synthetic provenance required")
        _digest(self.receipt_sha256, "receipt")
        object.__setattr__(self, "submitted_at", utc_time(self.submitted_at))

    def preimage(self) -> dict[str, object]:
        return {
            "kind": "synthetic-learning-evidence-v1",
            "receipt_id": self.receipt_id,
            "evidence_kind": self.kind.value,
            "evidence_id": self.evidence_id,
            "subject_id": self.subject_id,
            "scope": _scope_wire(self.scope),
            "status": self.status.value,
            "submitted_at": self.submitted_at,
            "provenance_sha256": self.provenance.provenance_sha256,
            "learner_id": self.learner_id,
            "worksheet_id": self.worksheet_id,
            "worksheet_sha256": self.worksheet_sha256,
            "work_observed_at": self.work_observed_at,
        }

    @property
    def content_sha256(self) -> str:
        return canonical_hash(self.preimage())


@dataclass(frozen=True, slots=True)
class LearningReceiptPin:
    """Expected identity and content commitment for one synthetic receipt.

    A pin is a fixture assertion. Its digest is not a signature and does not
    authenticate who created or approved the expected roster.
    """

    receipt_id: str
    kind: EvidenceKind
    evidence_id: str
    subject_id: str | None
    scope: Scope
    status: EvidenceStatus
    submitted_at: datetime
    provenance_sha256: str
    receipt_sha256: str
    learner_id: str | None = None
    worksheet_id: str | None = None
    worksheet_sha256: str | None = None
    work_observed_at: datetime | None = None

    def __post_init__(self) -> None:
        _identifier(self.receipt_id, "pinned receipt")
        _identifier(self.evidence_id, "pinned evidence")
        if type(self.kind) is not EvidenceKind:
            raise TypeError("Explicit pinned evidence kind required")
        if self.kind is EvidenceKind.EXERCISE:
            _identifier(self.subject_id, "pinned exercise subject")
            _identifier(self.learner_id, "pinned synthetic learner")
            if not self.learner_id.startswith(("fixture-", "synthetic-")):
                raise ValueError("Pinned exercise learner must be explicitly synthetic")
            _identifier(self.worksheet_id, "pinned exercise worksheet")
            if not self.worksheet_id.startswith(("fixture-", "synthetic-")):
                raise ValueError("Pinned worksheet must be explicitly fixture-scoped")
            _digest(self.worksheet_sha256, "pinned worksheet")
            if not isinstance(self.work_observed_at, datetime):
                raise TypeError("Pinned verified work observation timestamp required")
            object.__setattr__(self, "work_observed_at", utc_time(self.work_observed_at))
            if self.work_observed_at > utc_time(self.submitted_at):
                raise ValueError("Pinned work observation cannot postdate submission")
        elif self.subject_id is not None:
            raise ValueError("Only pinned exercise evidence may name a subject")
        elif any(value is not None for value in (
                self.learner_id, self.worksheet_id, self.worksheet_sha256,
                self.work_observed_at)):
            raise ValueError("Only pinned exercise evidence may bind learner work")
        if type(self.scope) is not Scope:
            raise TypeError("Explicit pinned evidence scope required")
        if type(self.status) is not EvidenceStatus:
            raise TypeError("Explicit pinned evidence status required")
        _digest(self.provenance_sha256, "pinned provenance")
        _digest(self.receipt_sha256, "pinned receipt")
        object.__setattr__(self, "submitted_at", utc_time(self.submitted_at))


def learning_receipt_pin(evidence: LearningEvidence) -> LearningReceiptPin:
    """Build a pin for an independently reviewed synthetic fixture manifest.

    This convenience function does not make the resulting pin independent or
    authenticated; callers must retain expected pins separately from receipts.
    """
    if type(evidence) is not LearningEvidence:
        raise TypeError("Validated immutable learning receipt required")
    return LearningReceiptPin(
        evidence.receipt_id,
        evidence.kind,
        evidence.evidence_id,
        evidence.subject_id,
        evidence.scope,
        evidence.status,
        evidence.submitted_at,
        evidence.provenance.provenance_sha256,
        evidence.receipt_sha256,
        evidence.learner_id,
        evidence.worksheet_id,
        evidence.worksheet_sha256,
        evidence.work_observed_at,
    )


def learning_receipt_roster_sha256(
    pins: tuple[LearningReceiptPin, ...],
) -> str:
    """Hash a bounded, ordered fixture pin roster; this is not authentication."""
    if type(pins) is not tuple or len(pins) > _MAX_RECEIPTS:
        raise ValueError("A bounded immutable expected receipt-pin tuple is required")
    if any(type(pin) is not LearningReceiptPin for pin in pins):
        raise TypeError("Validated immutable expected receipt pins required")
    return canonical_hash({
        "kind": "synthetic-learning-receipt-roster-v1",
        "receipts": [{
            "receipt_id": pin.receipt_id,
            "evidence_kind": pin.kind.value,
            "evidence_id": pin.evidence_id,
            "subject_id": pin.subject_id,
            "scope": _scope_wire(pin.scope),
            "status": pin.status.value,
            "submitted_at": pin.submitted_at,
            "provenance_sha256": pin.provenance_sha256,
            "receipt_sha256": pin.receipt_sha256,
            "learner_id": pin.learner_id,
            "worksheet_id": pin.worksheet_id,
            "worksheet_sha256": pin.worksheet_sha256,
            "work_observed_at": pin.work_observed_at,
        } for pin in pins],
    })


@dataclass(frozen=True, slots=True)
class LearningSubjectProgress:
    subject_id: str
    required_exercise_count: int
    verified_exercise_count: int
    complete: bool


@dataclass(frozen=True, slots=True)
class LearningReceiptView:
    receipt_id: str
    kind: EvidenceKind
    evidence_id: str
    subject_id: str | None
    status: EvidenceStatus
    freshness: EvidenceFreshness
    submitted_at: datetime
    provenance_sha256: str
    receipt_sha256: str
    learner_id: str | None
    worksheet_id: str | None
    worksheet_sha256: str | None
    work_observed_at: datetime | None


@dataclass(frozen=True, slots=True)
class LearningDashboardProjection:
    """Deterministic, immutable view; all authority and action flags stay false."""

    scope: Scope
    generated_at: datetime
    curriculum_sha256: str
    synthetic_learner_id: str
    freshness_policy_sha256: str
    subject_count: int
    required_exercise_count: int
    verified_exercise_receipt_count: int
    completed_subject_count: int
    failed_receipt_count: int
    unqualified_receipt_count: int
    stale_receipt_count: int
    subjects: tuple[LearningSubjectProgress, ...]
    receipts: tuple[LearningReceiptView, ...]
    experiments: tuple[LearningReceiptView, ...]
    drift: tuple[LearningReceiptView, ...]
    validation: tuple[LearningReceiptView, ...]
    promotion_enabled: bool = False
    actions_enabled: bool = False

    def __post_init__(self) -> None:
        if self.promotion_enabled is not False or self.actions_enabled is not False:
            raise ValueError("Learning dashboard projections cannot enable promotion or actions")

    @property
    def sha256(self) -> str:
        """Hash the complete deterministic projection, including all visible states."""
        return canonical_hash({
            "kind": "synthetic-learning-dashboard-projection-v1",
            "scope": _scope_wire(self.scope),
            "generated_at": self.generated_at,
            "curriculum_sha256": self.curriculum_sha256,
            "synthetic_learner_id": self.synthetic_learner_id,
            "freshness_policy_sha256": self.freshness_policy_sha256,
            "subject_count": self.subject_count,
            "required_exercise_count": self.required_exercise_count,
            "verified_exercise_receipt_count": self.verified_exercise_receipt_count,
            "completed_subject_count": self.completed_subject_count,
            "failed_receipt_count": self.failed_receipt_count,
            "unqualified_receipt_count": self.unqualified_receipt_count,
            "stale_receipt_count": self.stale_receipt_count,
            "subjects": [{
                "subject_id": row.subject_id,
                "required_exercise_count": row.required_exercise_count,
                "verified_exercise_count": row.verified_exercise_count,
                "complete": row.complete,
            } for row in self.subjects],
            "receipts": [_receipt_wire(row) for row in self.receipts],
            "experiments": [_receipt_wire(row) for row in self.experiments],
            "drift": [_receipt_wire(row) for row in self.drift],
            "validation": [_receipt_wire(row) for row in self.validation],
            "promotion_enabled": self.promotion_enabled,
            "actions_enabled": self.actions_enabled,
        })


def _receipt_wire(row: LearningReceiptView) -> dict[str, object]:
    return {
        "receipt_id": row.receipt_id,
        "kind": row.kind.value,
        "evidence_id": row.evidence_id,
        "subject_id": row.subject_id,
        "status": row.status.value,
        "freshness": row.freshness.value,
        "submitted_at": row.submitted_at,
        "provenance_sha256": row.provenance_sha256,
        "receipt_sha256": row.receipt_sha256,
        "learner_id": row.learner_id,
        "worksheet_id": row.worksheet_id,
        "worksheet_sha256": row.worksheet_sha256,
        "work_observed_at": row.work_observed_at,
    }


def project_learning_dashboard(
    *,
    scope: Scope,
    curriculum: tuple[LearningSubject, ...],
    expected_curriculum_sha256: str,
    receipts: tuple[LearningEvidence, ...],
    expected_receipt_pins: tuple[LearningReceiptPin, ...],
    expected_receipt_roster_sha256: str,
    expected_synthetic_learner_id: str,
    freshness_policy: LearningFreshnessPolicy,
    expected_freshness_policy_sha256: str,
    now: datetime,
) -> LearningDashboardProjection:
    """Project only verified, current observed exercise work into progress.

    Stale records remain in the returned evidence and contribute to the stale
    count; their original verified/failed/unqualified status is retained too.
    The curriculum, receipt roster, synthetic learner, and exact bounded
    freshness policy are separately pinned fixture inputs. Future, malformed,
    cross-scope, digest-mismatched, omitted, reordered, and duplicate evidence
    is rejected rather than silently omitted. These pins are fixture assertions,
    not authentication.
    """
    if not _synthetic_scope(scope):
        raise ValueError("Explicit historical synthetic dashboard scope required")
    checked_at = utc_time(now)
    _identifier(expected_synthetic_learner_id, "expected synthetic learner")
    if not expected_synthetic_learner_id.startswith(("fixture-", "synthetic-")):
        raise ValueError("Expected learner must be explicitly synthetic")
    if type(freshness_policy) is not LearningFreshnessPolicy:
        raise TypeError("Independently pinned freshness policy required")
    _digest(expected_freshness_policy_sha256, "expected freshness policy")
    if not hmac.compare_digest(freshness_policy.sha256,
                               expected_freshness_policy_sha256):
        raise ValueError("Freshness policy does not match its independently expected pin")
    _digest(expected_curriculum_sha256, "expected curriculum")
    if type(curriculum) is not tuple or not 1 <= len(curriculum) <= _MAX_SUBJECTS:
        raise ValueError("A bounded finite immutable curriculum tuple is required")
    if any(type(subject) is not LearningSubject for subject in curriculum):
        raise TypeError("Validated immutable curriculum subjects required")
    subject_map = {subject.subject_id: subject for subject in curriculum}
    if len(subject_map) != len(curriculum):
        raise ValueError("Curriculum subject identities must be unique")
    required_total = sum(len(subject.exercise_ids) for subject in curriculum)
    if required_total > _MAX_EXERCISES:
        raise ValueError("Curriculum exercise count exceeds the supported bound")
    curriculum_sha256 = canonical_hash({
        "kind": "synthetic-learning-curriculum-v1",
        "scope": _scope_wire(scope),
        "subjects": [{
            "subject_id": subject.subject_id,
            "exercise_ids": subject.exercise_ids,
        } for subject in curriculum],
    })
    if not hmac.compare_digest(curriculum_sha256, expected_curriculum_sha256):
        raise ValueError("Curriculum does not match the independently expected roster")

    if type(receipts) is not tuple or len(receipts) > _MAX_RECEIPTS:
        raise ValueError("A bounded immutable evidence tuple is required")
    _digest(expected_receipt_roster_sha256, "expected receipt roster")
    if (type(expected_receipt_pins) is not tuple
            or len(expected_receipt_pins) > _MAX_RECEIPTS):
        raise ValueError("A bounded immutable expected receipt-pin tuple is required")
    if any(type(pin) is not LearningReceiptPin for pin in expected_receipt_pins):
        raise TypeError("Validated immutable expected receipt pins required")
    if not hmac.compare_digest(
            learning_receipt_roster_sha256(expected_receipt_pins),
            expected_receipt_roster_sha256):
        raise ValueError("Expected receipt pins do not match their roster digest")
    if any(pin.scope != scope for pin in expected_receipt_pins):
        raise ValueError("Expected receipt pin scope mismatch")

    seen_receipts: set[str] = set()
    seen_evidence: set[tuple[EvidenceKind, str | None, str]] = set()
    seen_worksheet_ids: set[str] = set()
    seen_worksheet_digests: set[str] = set()
    checked_views: list[LearningReceiptView] = []
    actual_pins: list[LearningReceiptPin] = []
    successful_exercises: set[tuple[str, str]] = set()
    failed_count = unqualified_count = stale_count = 0
    cutoff = checked_at - freshness_policy.max_age

    for evidence in receipts:
        if type(evidence) is not LearningEvidence:
            raise TypeError("Validated immutable learning receipts required")
        if evidence.scope != scope:
            raise ValueError("Learning evidence scope mismatch")
        if (not hmac.compare_digest(evidence.provenance.content_sha256,
                                    evidence.provenance.provenance_sha256)
                or not hmac.compare_digest(evidence.content_sha256,
                                           evidence.receipt_sha256)):
            raise ValueError("Learning evidence digest does not match its preimage")
        if evidence.provenance.recorded_at > evidence.submitted_at:
            raise ValueError("Evidence provenance cannot postdate its submission")
        if evidence.submitted_at > checked_at or evidence.provenance.recorded_at > checked_at:
            raise ValueError("Future learning evidence is not admissible")
        if evidence.receipt_id in seen_receipts:
            raise ValueError("Duplicate learning receipt identity")
        evidence_key = (evidence.kind, evidence.subject_id, evidence.evidence_id)
        if evidence_key in seen_evidence:
            raise ValueError("Duplicate learning evidence identity")
        seen_receipts.add(evidence.receipt_id)
        seen_evidence.add(evidence_key)
        actual_pins.append(learning_receipt_pin(evidence))

        if evidence.kind is EvidenceKind.EXERCISE:
            if evidence.learner_id != expected_synthetic_learner_id:
                raise ValueError("Exercise receipt learner does not match the expected learner")
            if (evidence.worksheet_id in seen_worksheet_ids
                    or evidence.worksheet_sha256 in seen_worksheet_digests):
                raise ValueError("Per-exercise worksheet identity or digest was aliased")
            seen_worksheet_ids.add(evidence.worksheet_id)
            seen_worksheet_digests.add(evidence.worksheet_sha256)
            subject = subject_map.get(evidence.subject_id)
            if subject is None or evidence.evidence_id not in subject.exercise_ids:
                raise ValueError("Exercise receipt is outside the supplied curriculum")
            if (evidence.status is EvidenceStatus.VERIFIED
                    and evidence.work_observed_at >= cutoff):
                successful_exercises.add((evidence.subject_id, evidence.evidence_id))

        freshness_at = (evidence.work_observed_at
                        if evidence.kind is EvidenceKind.EXERCISE
                        else evidence.submitted_at)
        stale = freshness_at < cutoff
        if stale:
            stale_count += 1
        if evidence.status is EvidenceStatus.FAILED:
            failed_count += 1
        elif evidence.status is EvidenceStatus.UNQUALIFIED:
            unqualified_count += 1
        checked_views.append(LearningReceiptView(
            evidence.receipt_id,
            evidence.kind,
            evidence.evidence_id,
            evidence.subject_id,
            evidence.status,
            EvidenceFreshness.STALE if stale else EvidenceFreshness.CURRENT,
            evidence.submitted_at,
            evidence.provenance.provenance_sha256,
            evidence.receipt_sha256,
            evidence.learner_id,
            evidence.worksheet_id,
            evidence.worksheet_sha256,
            evidence.work_observed_at,
        ))

    if tuple(actual_pins) != expected_receipt_pins:
        raise ValueError(
            "Submitted receipts do not match the complete ordered expected roster"
        )

    progress = tuple(
        LearningSubjectProgress(
            subject.subject_id,
            len(subject.exercise_ids),
            sum((subject.subject_id, exercise_id) in successful_exercises
                for exercise_id in subject.exercise_ids),
            all((subject.subject_id, exercise_id) in successful_exercises
                for exercise_id in subject.exercise_ids),
        )
        for subject in curriculum
    )
    views = tuple(checked_views)
    by_kind = {
        kind: tuple(view for view in views if view.kind is kind)
        for kind in (EvidenceKind.EXPERIMENT, EvidenceKind.DRIFT, EvidenceKind.VALIDATION)
    }
    return LearningDashboardProjection(
        scope=scope,
        generated_at=checked_at,
        curriculum_sha256=curriculum_sha256,
        synthetic_learner_id=expected_synthetic_learner_id,
        freshness_policy_sha256=freshness_policy.sha256,
        subject_count=len(curriculum),
        required_exercise_count=required_total,
        verified_exercise_receipt_count=len(successful_exercises),
        completed_subject_count=sum(subject.complete for subject in progress),
        failed_receipt_count=failed_count,
        unqualified_receipt_count=unqualified_count,
        stale_receipt_count=stale_count,
        subjects=progress,
        receipts=views,
        experiments=by_kind[EvidenceKind.EXPERIMENT],
        drift=by_kind[EvidenceKind.DRIFT],
        validation=by_kind[EvidenceKind.VALIDATION],
    )

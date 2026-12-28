"""Synthetic, predeclared strategy comparison and single-use holdout evidence.

The one-sided sign-tail is an exact toy numerical null (independent fair signs
conditional on nonzero paired differences), not a certified statistical model.
Dependence, sample adequacy, costs, data rights and true preregistration require
independent authority. All results are research hypotheses, never promotions.
No artifact execution, model training, market access or financial action occurs.
"""

from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from math import comb
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.market_data import SyntheticStream
from ai_quant.research_validation import (
    ExperimentPlan, SplitReceipt, SyntheticDataset, ValidationStatus, qualify_experiment,
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_TRIALS = 1000
_MAX_PAIRS = 256
_MAX_HOLDOUTS = 1000
_OBJECTIVE = "positive mean net AUD and paired after-cost AUD advantage; one-sided conditional sign-tail; Bonferroni"


class TrialControlError(ValueError):
    """Experimental evidence is incomplete, incompatible or already consumed."""


class EvidencePartition(Enum):
    DEVELOPMENT = "development-validation"
    HOLDOUT = "locked-holdout"


class TrialStatus(Enum):
    COMPLETE = "complete"
    FAILED = "failed"
    NO_TRADE = "no-trade"


class HypothesisStatus(Enum):
    RESEARCH_HYPOTHESIS = "research-hypothesis-only"
    ABSTAIN = "abstain"


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid explicit trial or sample identity")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _signed_decimal(value: Decimal) -> None:
    if type(value) is not Decimal:
        raise TypeError("Exact synthetic net AUD outcome required")
    if value.is_zero() and value.is_signed():
        raise ValueError("Ambiguous signed zero")
    validate_decimal(value.copy_abs())


def _ids(values: tuple[str, ...]) -> None:
    if type(values) is not tuple or not 0 < len(values) <= _MAX_PAIRS:
        raise TrialControlError("Bounded nonempty immutable sample identities required")
    for value in values:
        _identity(value)
    if len(set(values)) != len(values):
        raise TrialControlError("Duplicate sample identity")


def _exact_receipt_match(expected: object, supplied: object) -> bool:
    """Equality of computed receipt fields, without numeric type coercion."""
    if type(expected) is not type(supplied):
        return False
    if is_dataclass(expected):
        return all(_exact_receipt_match(getattr(expected, field.name), getattr(supplied, field.name))
                   for field in fields(expected))
    if type(expected) is tuple:
        return len(expected) == len(supplied) and all(
            _exact_receipt_match(left, right) for left, right in zip(expected, supplied, strict=True))
    return expected == supplied


def paired_sign_tail(wins: int, nonzero_pairs: int) -> Fraction:
    """Exact upper binomial tail under the declared toy fair-sign null."""
    if (type(wins) is not int or type(nonzero_pairs) is not int
            or not 0 <= wins <= nonzero_pairs <= _MAX_PAIRS):
        raise ValueError("Invalid bounded paired sign counts")
    return Fraction(sum(comb(nonzero_pairs, i) for i in range(wins, nonzero_pairs+1)),
                    2**nonzero_pairs)


def _ratio(value: Fraction | None) -> list[str] | None:
    return None if value is None else [str(value.numerator), str(value.denominator)]


@dataclass(frozen=True, slots=True)
class CandidateSpec:
    candidate_id: str
    strategy_sha256: str

    def __post_init__(self) -> None:
        _identity(self.candidate_id)
        _digest(self.strategy_sha256)


@dataclass(frozen=True, slots=True)
class SampleScore:
    sample_id: str
    net_aud: Decimal

    def __post_init__(self) -> None:
        _identity(self.sample_id)
        _signed_decimal(self.net_aud)


@dataclass(frozen=True, slots=True)
class ScoreEvidence:
    """Common matched protocol and ordered after-cost synthetic score evidence."""

    dataset_sha256: str
    protocol_sha256: str
    partition: EvidencePartition
    scores: tuple[SampleScore, ...]
    observed_at: datetime
    source_sha256: str

    def __post_init__(self) -> None:
        for value in (self.dataset_sha256, self.protocol_sha256, self.source_sha256):
            _digest(value)
        if type(self.partition) is not EvidencePartition:
            raise TypeError("Explicit synthetic score partition required")
        if type(self.scores) is not tuple or any(type(score) is not SampleScore for score in self.scores):
            raise TypeError("Immutable exact synthetic scores required")
        _ids(tuple(score.sample_id for score in self.scores))
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paired-research-score-v1",
            "dataset_sha256": self.dataset_sha256, "protocol_sha256": self.protocol_sha256,
            "partition": self.partition.value,
            "scores": [[score.sample_id, format(score.net_aud, "f")] for score in self.scores],
            "observed_at": self.observed_at, "source_sha256": self.source_sha256})


@dataclass(frozen=True, slots=True)
class TrialPlan:
    """Immutable declaration over reproduced chronological synthetic membership."""

    scope: Scope
    dataset: SyntheticDataset
    experiment: ExperimentPlan
    split: SplitReceipt
    candidates: tuple[CandidateSpec, ...]
    protocol_sha256: str
    development_baseline_sha256: str
    holdout_baseline_sha256: str
    alpha: Decimal
    min_mean_advantage_aud: Decimal
    min_nonzero_pairs: int
    registered_at: datetime

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Explicit historical research scope required")
        if (type(self.dataset) is not SyntheticDataset or type(self.experiment) is not ExperimentPlan
                or type(self.split) is not SplitReceipt):
            raise TypeError("Validated chronological dataset, plan and split required")
        if (type(self.candidates) is not tuple or not 0 < len(self.candidates) <= _MAX_TRIALS
                or any(type(spec) is not CandidateSpec for spec in self.candidates)):
            raise ValueError("Bounded immutable candidate declaration required")
        names = tuple(spec.candidate_id for spec in self.candidates)
        if names != tuple(sorted(set(names))):
            raise ValueError("Candidate identities must be sorted and unique")
        for value in (self.protocol_sha256, self.development_baseline_sha256,
                      self.holdout_baseline_sha256):
            _digest(value)
        validate_decimal(self.alpha, positive=True)
        validate_decimal(self.min_mean_advantage_aud, positive=True)
        if self.alpha > 1:
            raise ValueError("Alpha must be at most one")
        if type(self.min_nonzero_pairs) is not int or not 1 <= self.min_nonzero_pairs <= _MAX_PAIRS:
            raise ValueError("Explicit minimum nonzero paired support required")
        registered = utc_time(self.registered_at)
        object.__setattr__(self, "registered_at", registered)
        reproduced = qualify_experiment(self.dataset, self.experiment,
            expected_plan_sha256=self.experiment.sha256, evaluated_at=self.split.evaluated_at)
        if (not _exact_receipt_match(reproduced, self.split) or self.split.status is not ValidationStatus.COMPLETE
                or registered <= self.split.evaluated_at):
            raise TrialControlError("Incomplete or mismatched chronological evidence")
        _ids(self.split.validation_ids)
        _ids(self.split.holdout_ids)
        if set(self.split.train_ids).intersection(self.split.validation_ids+self.split.holdout_ids) or (
                set(self.split.validation_ids).intersection(self.split.holdout_ids)):
            raise TrialControlError("Chronological sample partitions overlap")
        if self.min_nonzero_pairs > min(len(self.split.validation_ids), len(self.split.holdout_ids)):
            raise TrialControlError("Predeclared support threshold exceeds available paired samples")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "synthetic-research-trial-plan-v1", "objective": _OBJECTIVE,
            "scope": {"sleeve": self.scope.sleeve, "environment": self.scope.environment.value},
            "dataset_sha256": self.dataset.sha256, "experiment_sha256": self.experiment.sha256,
            "split_sha256": self.split.provenance_sha256,
            "candidates": [[spec.candidate_id, spec.strategy_sha256] for spec in self.candidates],
            "protocol_sha256": self.protocol_sha256,
            "development_baseline_sha256": self.development_baseline_sha256,
            "holdout_baseline_sha256": self.holdout_baseline_sha256,
            "alpha": self.alpha, "min_mean_advantage_aud": self.min_mean_advantage_aud,
            "min_nonzero_pairs": self.min_nonzero_pairs, "registered_at": self.registered_at})


@dataclass(frozen=True, slots=True)
class TrialResult:
    candidate_id: str
    strategy_sha256: str
    plan_sha256: str
    status: TrialStatus
    partition: EvidencePartition
    scores: ScoreEvidence | None
    observed_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _identity(self.candidate_id)
        for pin in (self.strategy_sha256, self.plan_sha256, self.evidence_sha256):
            _digest(pin)
        if type(self.status) is not TrialStatus or type(self.partition) is not EvidencePartition:
            raise TypeError("Explicit trial outcome and partition required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if self.status is TrialStatus.COMPLETE:
            if (type(self.scores) is not ScoreEvidence
                    or self.scores.partition is not self.partition
                    or self.scores.observed_at > self.observed_at):
                raise TrialControlError("Complete trial requires observed matched score evidence")
        elif self.scores is not None:
            raise TrialControlError("Failed or no-trade trial cannot invent score evidence")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "synthetic-trial-result-v1", "candidate_id": self.candidate_id,
            "strategy_sha256": self.strategy_sha256, "plan_sha256": self.plan_sha256,
            "status": self.status.value, "partition": self.partition.value,
            "scores_sha256": self.scores.sha256 if self.scores else None,
            "observed_at": self.observed_at, "evidence_sha256": self.evidence_sha256})


@dataclass(frozen=True, slots=True)
class TrialAssessment:
    candidate_id: str
    status: TrialStatus
    mean_advantage_aud: Fraction | None
    mean_net_aud: Fraction | None
    wins: int
    nonzero_pairs: int
    raw_p: Fraction
    adjusted_p: Fraction
    eligible: bool

    def __post_init__(self) -> None:
        _identity(self.candidate_id)
        if type(self.status) is not TrialStatus or type(self.eligible) is not bool:
            raise TypeError("Explicit trial assessment status and eligibility required")
        if (type(self.wins) is not int or type(self.nonzero_pairs) is not int
                or not 0 <= self.wins <= self.nonzero_pairs <= _MAX_PAIRS):
            raise TrialControlError("Invalid exact bounded assessment counts")
        if (type(self.raw_p) is not Fraction or type(self.adjusted_p) is not Fraction
                or not 0 <= self.raw_p <= self.adjusted_p <= 1):
            raise TrialControlError("Exact bounded paired probabilities required")
        if self.status is TrialStatus.COMPLETE:
            if type(self.mean_advantage_aud) is not Fraction or type(self.mean_net_aud) is not Fraction:
                raise TypeError("Complete assessment requires exact rational means")
        elif (self.mean_advantage_aud is not None or self.mean_net_aud is not None
                or self.wins or self.nonzero_pairs or self.raw_p != 1 or self.adjusted_p != 1
                or self.eligible):
            raise TrialControlError("Uncompleted assessment cannot assert a scored outcome")


@dataclass(frozen=True, slots=True)
class DevelopmentSelection:
    status: HypothesisStatus
    winner_id: str | None
    assessments: tuple[TrialAssessment, ...]
    checked_at: datetime
    evidence_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class HoldoutAssessment:
    status: HypothesisStatus
    candidate_id: str
    assessment: TrialAssessment
    checked_at: datetime
    evidence_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def _score_matches(plan: TrialPlan, scores: ScoreEvidence, partition: EvidencePartition) -> None:
    if type(scores) is not ScoreEvidence:
        raise TypeError("Validated paired score evidence required")
    ids = plan.split.validation_ids if partition is EvidencePartition.DEVELOPMENT else plan.split.holdout_ids
    if (scores.dataset_sha256 != plan.dataset.sha256 or scores.protocol_sha256 != plan.protocol_sha256
            or scores.partition is not partition or tuple(score.sample_id for score in scores.scores) != ids
            or scores.observed_at < plan.registered_at):
        raise TrialControlError("Score evidence differs from predeclared protocol or partition")


def _trial_matches(plan: TrialPlan, trial: TrialResult, partition: EvidencePartition) -> None:
    if type(trial) is not TrialResult:
        raise TypeError("Validated trial result required")
    spec = next((spec for spec in plan.candidates if spec.candidate_id == trial.candidate_id), None)
    if (spec is None or trial.strategy_sha256 != spec.strategy_sha256
            or trial.plan_sha256 != plan.sha256 or trial.partition is not partition
            or trial.observed_at < plan.registered_at):
        raise TrialControlError("Undeclared or incompatible trial result")
    if trial.scores is not None:
        _score_matches(plan, trial.scores, partition)


def _assessment(plan: TrialPlan, trial: TrialResult, baseline: ScoreEvidence) -> TrialAssessment:
    if trial.status is not TrialStatus.COMPLETE:
        return TrialAssessment(trial.candidate_id, trial.status, None, None, 0, 0,
                               Fraction(1), Fraction(1), False)
    assert trial.scores is not None
    deltas = tuple(Fraction(actual.net_aud)-Fraction(reference.net_aud)
                   for actual, reference in zip(trial.scores.scores, baseline.scores, strict=True))
    mean = sum(deltas, Fraction(0))/len(deltas)
    mean_net = sum((Fraction(score.net_aud) for score in trial.scores.scores),
                   Fraction(0))/len(deltas)
    wins = sum(delta > 0 for delta in deltas)
    nonzero = sum(delta != 0 for delta in deltas)
    p = paired_sign_tail(wins, nonzero)
    adjusted = min(Fraction(1), p * len(plan.candidates))
    eligible = (mean_net > 0 and nonzero >= plan.min_nonzero_pairs
                and mean >= Fraction(plan.min_mean_advantage_aud)
                and adjusted <= Fraction(plan.alpha))
    return TrialAssessment(trial.candidate_id, trial.status, mean, mean_net,
                           wins, nonzero, p, adjusted, eligible)


def _assessment_wire(item: TrialAssessment) -> list:
    return [item.candidate_id, item.status.value, _ratio(item.mean_advantage_aud), _ratio(item.mean_net_aud),
            item.wins, item.nonzero_pairs, _ratio(item.raw_p), _ratio(item.adjusted_p), item.eligible]


def _selection(plan: TrialPlan, baseline: ScoreEvidence, trials: tuple[TrialResult, ...],
               checked: datetime) -> DevelopmentSelection:
    indexed = {trial.candidate_id: trial for trial in trials}
    if len(indexed) != len(plan.candidates):
        raise TrialControlError("Every declared candidate must have a retained outcome")
    if any(trial.observed_at > checked for trial in trials) or baseline.observed_at > checked:
        raise TrialControlError("Development evidence is not yet available")
    assessments = tuple(_assessment(plan, indexed[spec.candidate_id], baseline)
                        for spec in plan.candidates)
    eligible = [item for item in assessments if item.eligible]
    if eligible:
        # Predeclared exact objective; lower adjusted p and lexicographic ID
        # break ties without selecting a criterion after observing outcomes.
        winner = min(eligible, key=lambda item: (-item.mean_advantage_aud,
                                                 item.adjusted_p, item.candidate_id)).candidate_id
    else:
        winner = None
    status = HypothesisStatus.RESEARCH_HYPOTHESIS if winner else HypothesisStatus.ABSTAIN
    digest = canonical_hash({"kind": "synthetic-development-selection-v1",
        "plan_sha256": plan.sha256, "baseline_sha256": baseline.sha256,
        "trial_hashes": [indexed[spec.candidate_id].sha256 for spec in plan.candidates],
        "assessments": [_assessment_wire(item) for item in assessments],
        "winner_id": winner, "checked_at": checked, "status": status.value})
    return DevelopmentSelection(status, winner, assessments, checked, digest)


def _holdout(plan: TrialPlan, selection: DevelopmentSelection, trial: TrialResult,
             baseline: ScoreEvidence, checked: datetime) -> HoldoutAssessment:
    if selection.winner_id is None or trial.candidate_id != selection.winner_id:
        raise TrialControlError("Only the locked development winner may consume the holdout")
    _trial_matches(plan, trial, EvidencePartition.HOLDOUT)
    _score_matches(plan, baseline, EvidencePartition.HOLDOUT)
    if baseline.sha256 != plan.holdout_baseline_sha256:
        raise TrialControlError("Holdout baseline differs from precommitment")
    if (trial.observed_at <= selection.checked_at or trial.observed_at > checked
            or baseline.observed_at > checked or trial.scores is not None
            and trial.scores.observed_at <= selection.checked_at):
        raise TrialControlError("Holdout observation or check must follow frozen development selection")
    assessment = _assessment(plan, trial, baseline)
    status = HypothesisStatus.RESEARCH_HYPOTHESIS if assessment.eligible else HypothesisStatus.ABSTAIN
    digest = canonical_hash({"kind": "synthetic-locked-holdout-v1",
        "plan_sha256": plan.sha256, "selection_sha256": selection.evidence_sha256,
        "trial_sha256": trial.sha256, "baseline_sha256": baseline.sha256,
        "assessment": _assessment_wire(assessment), "checked_at": checked, "status": status.value})
    return HoldoutAssessment(status, trial.candidate_id, assessment, checked, digest)


@dataclass(frozen=True, slots=True)
class TrialRegistry:
    """Immutable single experiment history; no real registry or access control."""

    plan: TrialPlan
    development_baseline: ScoreEvidence
    trials: tuple[TrialResult, ...] = ()
    selection: DevelopmentSelection | None = None
    holdout_trial: TrialResult | None = None
    holdout_baseline: ScoreEvidence | None = None
    holdout: HoldoutAssessment | None = None

    def __post_init__(self) -> None:
        if type(self.plan) is not TrialPlan:
            raise TypeError("Validated immutable trial plan required")
        _score_matches(self.plan, self.development_baseline, EvidencePartition.DEVELOPMENT)
        if self.development_baseline.sha256 != self.plan.development_baseline_sha256:
            raise TrialControlError("Development baseline differs from precommitment")
        if type(self.trials) is not tuple or len(self.trials) > len(self.plan.candidates):
            raise TrialControlError("Bounded immutable trial history required")
        ids = set()
        previous = self.plan.registered_at
        for trial in self.trials:
            _trial_matches(self.plan, trial, EvidencePartition.DEVELOPMENT)
            if trial.candidate_id in ids or trial.observed_at < previous:
                raise TrialControlError("Duplicate or regressing development history")
            ids.add(trial.candidate_id)
            previous = trial.observed_at
        if self.selection is not None:
            if (type(self.selection) is not DevelopmentSelection
                    or not _exact_receipt_match(
                        _selection(self.plan, self.development_baseline, self.trials, self.selection.checked_at),
                        self.selection)):
                raise TrialControlError("Development selection differs from evidence")
        holdout_fields = (self.holdout_trial, self.holdout_baseline, self.holdout)
        if any(item is not None for item in holdout_fields):
            if (type(self.holdout_trial) is not TrialResult or type(self.holdout_baseline) is not ScoreEvidence
                    or type(self.holdout) is not HoldoutAssessment or self.selection is None
                    or not _exact_receipt_match(
                        _holdout(self.plan, self.selection, self.holdout_trial,
                                 self.holdout_baseline, self.holdout.checked_at), self.holdout)):
                raise TrialControlError("Holdout assessment differs from evidence")


def _check_plan(registry: TrialRegistry, expected_plan_sha256: str) -> None:
    if type(registry) is not TrialRegistry:
        raise TypeError("Validated trial registry required")
    _digest(expected_plan_sha256)
    if registry.plan.sha256 != expected_plan_sha256:
        raise TrialControlError("Experiment precommitment pin changed")


def append_trial(registry: TrialRegistry, trial: TrialResult, *,
                 expected_plan_sha256: str) -> TrialRegistry:
    _check_plan(registry, expected_plan_sha256)
    _trial_matches(registry.plan, trial, EvidencePartition.DEVELOPMENT)
    if registry.selection is not None:
        raise TrialControlError("Development selection is already frozen")
    for prior in registry.trials:
        if prior.candidate_id == trial.candidate_id:
            if prior.sha256 != trial.sha256:
                raise TrialControlError("Conflicting immutable candidate trial")
            return registry
    return replace(registry, trials=registry.trials+(trial,))


def complete_development(registry: TrialRegistry, *, expected_plan_sha256: str,
                         now: datetime) -> TrialRegistry:
    _check_plan(registry, expected_plan_sha256)
    checked = utc_time(now)
    if registry.selection is not None:
        raise TrialControlError("Development selection is already frozen")
    return replace(registry, selection=_selection(registry.plan, registry.development_baseline,
                                                  registry.trials, checked))


@dataclass(frozen=True, slots=True)
class HoldoutClaim:
    """One synthetic holdout consumption; source identity survives plan changes."""

    scope: Scope
    stream_identity: tuple[str, str, str]
    sample_ids: tuple[str, ...]
    plan_sha256: str
    result_sha256: str
    checked_at: datetime

    def __post_init__(self) -> None:
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Historical holdout scope required")
        if type(self.stream_identity) is not tuple or len(self.stream_identity) != 3:
            raise ValueError("Exact synthetic stream identity required")
        SyntheticStream(*self.stream_identity)
        _ids(self.sample_ids)
        _digest(self.plan_sha256)
        _digest(self.result_sha256)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))


@dataclass(frozen=True, slots=True)
class HoldoutLedger:
    """Immutable shared reference history; caller must retain authoritative latest state."""

    claims: tuple[HoldoutClaim, ...] = ()

    def __post_init__(self) -> None:
        if type(self.claims) is not tuple or len(self.claims) > _MAX_HOLDOUTS:
            raise TrialControlError("Bounded immutable holdout claim history required")
        seen = {}
        previous = None
        for claim in self.claims:
            if type(claim) is not HoldoutClaim or previous is not None and claim.checked_at < previous:
                raise TrialControlError("Invalid or regressing holdout claim history")
            key = claim.stream_identity
            used = seen.setdefault(key, set())
            if used.intersection(claim.sample_ids):
                raise TrialControlError("Holdout sample identities already consumed")
            used.update(claim.sample_ids)
            previous = claim.checked_at


def evaluate_holdout(registry: TrialRegistry, ledger: HoldoutLedger, trial: TrialResult,
                     baseline: ScoreEvidence, *, expected_plan_sha256: str,
                     now: datetime) -> tuple[TrialRegistry, HoldoutLedger]:
    """Consume the selected holdout once, even for a failed/no-trade outcome."""
    _check_plan(registry, expected_plan_sha256)
    if type(ledger) is not HoldoutLedger:
        raise TypeError("Explicit current holdout ledger required")
    if registry.selection is None or registry.holdout is not None:
        raise TrialControlError("Unselected or already consumed holdout")
    checked = utc_time(now)
    if checked <= registry.selection.checked_at:
        raise TrialControlError("Holdout evaluation must follow frozen development")
    report = _holdout(registry.plan, registry.selection, trial, baseline, checked)
    stream = registry.plan.dataset.stream
    claim = HoldoutClaim(registry.plan.scope, (stream.dataset_id, stream.venue, stream.instrument),
                        registry.plan.split.holdout_ids, registry.plan.sha256,
                        report.evidence_sha256, checked)
    updated_ledger = replace(ledger, claims=ledger.claims+(claim,))
    return replace(registry, holdout_trial=trial, holdout_baseline=baseline,
                   holdout=report), updated_ledger

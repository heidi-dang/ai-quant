"""Deterministic, bounded synthetic training fixture, not model qualification.

A projection boundary reproduces the split and supplies only mature training
rows to the fitter. It does not expose validation or holdout values or compute
their statistics. A separate training projection commitment binds exact frozen train membership,
window and training content before fitting. The caller must retain its digest
independently of the supplied training view. Caller pins are fixture assertions:
no authenticated data custodian, process isolation, durable lock/burn, signing, promotion or venue
operations exist here. In-sample improvement is not evidence of predictive
performance. Independent review remains separate.
"""
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from enum import Enum
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import re

from ai_quant.contracts import canonical_json, canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_validation import (
    ExperimentPlan, Observation, SplitReceipt, SplitWindow, SyntheticDataset,
    ValidationStatus, qualify_experiment,
)

_MAX_ROWS = 2048
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def _digest(value):
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _identity(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded fixture identity required")


def _ratio(value):
    return None if value is None else [str(value.numerator), str(value.denominator)]


def _same_receipt(expected, supplied):
    if type(expected) is not type(supplied):
        return False
    if is_dataclass(expected):
        return all(_same_receipt(getattr(expected, field.name), getattr(supplied, field.name))
                   for field in fields(expected))
    if type(expected) is tuple:
        return len(expected) == len(supplied) and all(
            _same_receipt(a,b) for a,b in zip(expected,supplied,strict=True))
    return expected == supplied


def _rows_wire(rows):
    return [
        [row.sample_id, row.decision_at,
         [[f.feature_id, f.source_start, f.source_end, f.observed_at,
           _ratio(Fraction(f.value)), f.source_sha256] for f in row.features],
         [row.label.target_id, row.label.outcome_end, row.label.observed_at,
          row.label.target, row.label.source_sha256]]
        for row in rows
    ]


def trainer_code_sha256():
    """Hash actual local fitter module source, not a signed software identity."""
    return sha256(Path(__file__).read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class ChallengerPolicy:
    schema_version: int
    scope: Scope
    feature_id: str
    min_training_samples: int
    min_bucket_samples: int
    min_improvement: Fraction

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported fixture policy version")
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Synthetic historical research scope required")
        _identity(self.feature_id)
        if (type(self.min_training_samples) is not int
                or not 2 <= self.min_training_samples <= _MAX_ROWS
                or type(self.min_bucket_samples) is not int
                or not 1 <= self.min_bucket_samples <= _MAX_ROWS//2):
            raise ValueError("Bounded explicit training and bucket support required")
        if (type(self.min_improvement) is not Fraction or not 0 < self.min_improvement <= 1
                or self.min_improvement.denominator > 10**12):
            raise ValueError("Explicit bounded positive rational Brier improvement required")

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-challenger-policy-v1", "schema_version":self.schema_version,
            "scope":{"sleeve":self.scope.sleeve,"environment":self.scope.environment.value},
            "algorithm":"unconditional empirical prior versus two empirical buckets split at training mean",
            "feature_id":self.feature_id,"min_training_samples":self.min_training_samples,
            "min_bucket_samples":self.min_bucket_samples,"min_improvement":_ratio(self.min_improvement)})


def _training_digest(feature_ids, target_id, window, rows):
    return canonical_hash({"kind":"synthetic-training-content-v1",
        "feature_ids":feature_ids,"target_id":target_id,
        "window":[window.start,window.end],"rows":_rows_wire(rows)})


@dataclass(frozen=True, slots=True)
class TrainingCommitment:
    """Training-only projection precommitment, not a custodian signature.

    Its independently retained digest covers exactly the reproduced training
    window, membership and content. No validation or holdout rows are carried.
    Constructed by the trusted fixture projection boundary before fitting;
    replacing it and also reissuing its independent pin is outside this trust
    model, not proof of independently governed training isolation.
    """

    scope: Scope
    dataset_sha256: str
    experiment_sha256: str
    split_sha256: str
    policy_sha256: str
    feature_ids: tuple[str,...]
    target_id: str
    window: SplitWindow
    qualified_at: datetime
    train_ids: tuple[str,...]
    training_sha256: str

    def __post_init__(self):
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Historical synthetic training commitment required")
        for pin in (self.dataset_sha256,self.experiment_sha256,self.split_sha256,
                    self.policy_sha256,self.training_sha256):
            _digest(pin)
        if (type(self.feature_ids) is not tuple or not 0 < len(self.feature_ids) <= 64
                or tuple(sorted(set(self.feature_ids))) != self.feature_ids):
            raise ValueError("Explicit ordered committed feature schema required")
        for key in self.feature_ids:
            _identity(key)
        _identity(self.target_id)
        if type(self.window) is not SplitWindow:
            raise TypeError("Explicit committed training window required")
        object.__setattr__(self,"qualified_at",utc_time(self.qualified_at))
        if self.qualified_at <= self.window.end:
            raise ValueError("Committed training window must have matured")
        if (type(self.train_ids) is not tuple or not 0 < len(self.train_ids) <= _MAX_ROWS
                or len(set(self.train_ids)) != len(self.train_ids)):
            raise ValueError("Explicit bounded unique committed training membership required")
        for identity in self.train_ids:
            _identity(identity)

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-training-projection-commitment-v1",
            "scope":{"sleeve":self.scope.sleeve,"environment":self.scope.environment.value},
            "dataset_sha256":self.dataset_sha256,"experiment_sha256":self.experiment_sha256,
            "split_sha256":self.split_sha256,"policy_sha256":self.policy_sha256,
            "feature_ids":self.feature_ids,"target_id":self.target_id,
            "window":[self.window.start,self.window.end],"qualified_at":self.qualified_at,
            "train_ids":self.train_ids,"training_sha256":self.training_sha256})


@dataclass(frozen=True, slots=True)
class TrainingView:
    """No non-training observations, statistics or identifiers reach the fitter."""

    scope: Scope
    dataset_sha256: str
    experiment_sha256: str
    split_sha256: str
    policy_sha256: str
    feature_ids: tuple[str,...]
    target_id: str
    window: SplitWindow
    qualified_at: datetime
    rows: tuple[Observation,...]
    commitment: TrainingCommitment

    def __post_init__(self):
        if type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL:
            raise ValueError("Historical synthetic training view required")
        for pin in (self.dataset_sha256,self.experiment_sha256,self.split_sha256,self.policy_sha256):
            _digest(pin)
        if (type(self.feature_ids) is not tuple or not 0 < len(self.feature_ids) <= 64
                or tuple(sorted(set(self.feature_ids))) != self.feature_ids):
            raise ValueError("Explicit ordered feature schema required")
        for key in self.feature_ids:
            _identity(key)
        _identity(self.target_id)
        if type(self.window) is not SplitWindow:
            raise TypeError("Explicit frozen training window required")
        object.__setattr__(self,"qualified_at",utc_time(self.qualified_at))
        if self.qualified_at <= self.window.end:
            raise ValueError("Training window must have matured before qualification")
        if type(self.rows) is not tuple or not 0 < len(self.rows) <= _MAX_ROWS:
            raise ValueError("Bounded immutable training rows required")
        seen = set()
        previous = None
        for row in self.rows:
            if type(row) is not Observation:
                raise TypeError("Exact typed training observations required")
            if (row.sample_id in seen or not self.window.contains(row.decision_at)
                    or row.evidence_start < self.window.start or row.label.observed_at >= self.window.end
                    or previous is not None and row.evidence_start < previous
                    or tuple(f.feature_id for f in row.features) != self.feature_ids
                    or row.label.target_id != self.target_id):
                raise ValueError("Nontraining, overlapping, unavailable or mismatched row")
            seen.add(row.sample_id)
            previous = row.label.observed_at
        commitment=self.commitment
        if type(commitment) is not TrainingCommitment:
            raise TypeError("Independent typed training projection commitment required")
        if (commitment.scope != self.scope or commitment.dataset_sha256 != self.dataset_sha256
                or commitment.experiment_sha256 != self.experiment_sha256
                or commitment.split_sha256 != self.split_sha256 or commitment.policy_sha256 != self.policy_sha256
                or commitment.feature_ids != self.feature_ids or commitment.target_id != self.target_id
                or commitment.window != self.window or commitment.qualified_at != self.qualified_at
                or commitment.train_ids != tuple(row.sample_id for row in self.rows)
                or commitment.training_sha256 != self.training_sha256):
            raise ValueError("Training rows, membership or window differ from committed projection")

    @property
    def training_sha256(self):
        return _training_digest(self.feature_ids,self.target_id,self.window,self.rows)

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-training-view-v1",
            "scope":{"sleeve":self.scope.sleeve,"environment":self.scope.environment.value},
            "dataset_sha256":self.dataset_sha256,"experiment_sha256":self.experiment_sha256,
            "split_sha256":self.split_sha256,"policy_sha256":self.policy_sha256,
            "qualified_at":self.qualified_at,"training_sha256":self.training_sha256,
            "commitment_sha256":self.commitment.sha256})


def prepare_training_view(dataset, experiment, split, policy, *,
                          expected_dataset_sha256, expected_experiment_sha256,
                          expected_split_sha256, expected_policy_sha256):
    """Reproduce the frozen partition separately from fitting model bytes."""
    if (type(dataset) is not SyntheticDataset or type(experiment) is not ExperimentPlan
            or type(split) is not SplitReceipt or type(policy) is not ChallengerPolicy):
        raise TypeError("Typed frozen dataset, experiment, split and policy required")
    for pin in (expected_dataset_sha256,expected_experiment_sha256,
                expected_split_sha256,expected_policy_sha256):
        _digest(pin)
    if (dataset.sha256 != expected_dataset_sha256 or experiment.sha256 != expected_experiment_sha256
            or split.provenance_sha256 != expected_split_sha256 or policy.sha256 != expected_policy_sha256
            or policy.feature_id not in experiment.feature_ids):
        raise ValueError("Training projection pin or feature mismatch")
    reproduced = qualify_experiment(dataset,experiment,expected_plan_sha256=expected_experiment_sha256,
                                   evaluated_at=split.evaluated_at)
    if not _same_receipt(reproduced,split) or split.status is not ValidationStatus.COMPLETE:
        raise ValueError("Frozen split missing or differs from reproduced membership")
    if len(split.train_ids) > _MAX_ROWS or set(split.train_ids).intersection(
            split.validation_ids+split.holdout_ids):
        raise ValueError("Unbounded or compromised training membership")
    members = set(split.train_ids)
    rows = tuple(row for row in dataset.observations if row.sample_id in members)
    if tuple(row.sample_id for row in rows) != split.train_ids:
        raise ValueError("Training membership projection mismatch")
    commitment=TrainingCommitment(policy.scope,dataset.sha256,experiment.sha256,split.provenance_sha256,
        policy.sha256,experiment.feature_ids,experiment.target_id,experiment.train,split.evaluated_at,
        split.train_ids,_training_digest(experiment.feature_ids,experiment.target_id,experiment.train,rows))
    return TrainingView(policy.scope,dataset.sha256,experiment.sha256,split.provenance_sha256,
                        policy.sha256,experiment.feature_ids,experiment.target_id,
                        experiment.train,split.evaluated_at,rows,commitment)


class ChallengerStatus(Enum):
    TRAINING_IMPROVEMENT = "in-sample-improvement-research-only"
    FAILED = "failed-challenger-retained"


@dataclass(frozen=True, slots=True)
class ChallengerReceipt:
    status: ChallengerStatus
    failure_reason: str | None
    scope: Scope
    view_sha256: str
    commitment_sha256: str
    dataset_sha256: str
    experiment_sha256: str
    split_sha256: str
    training_sha256: str
    code_sha256: str
    policy_sha256: str
    fitted_at: datetime
    training_count: int
    baseline_artifact: bytes
    challenger_artifact: bytes | None
    baseline_brier: Fraction
    challenger_brier: Fraction | None

    @property
    def baseline_artifact_sha256(self):
        return sha256(self.baseline_artifact).hexdigest()

    @property
    def challenger_artifact_sha256(self):
        return None if self.challenger_artifact is None else sha256(self.challenger_artifact).hexdigest()

    @property
    def actionable(self):
        return False

    @property
    def model_promoted(self):
        return False

    @property
    def signature_verified(self):
        return False

    @property
    def sha256(self):
        return canonical_hash({"kind":"synthetic-challenger-fit-receipt-v1",
            "status":self.status.value,"failure_reason":self.failure_reason,
            "scope":{"sleeve":self.scope.sleeve,"environment":self.scope.environment.value},
            "view_sha256":self.view_sha256,"commitment_sha256":self.commitment_sha256,
            "dataset_sha256":self.dataset_sha256,
            "experiment_sha256":self.experiment_sha256,"split_sha256":self.split_sha256,
            "training_sha256":self.training_sha256,"code_sha256":self.code_sha256,
            "policy_sha256":self.policy_sha256,"fitted_at":self.fitted_at,
            "training_count":self.training_count,"baseline_artifact_sha256":self.baseline_artifact_sha256,
            "challenger_artifact_sha256":self.challenger_artifact_sha256,
            "baseline_brier":_ratio(self.baseline_brier),"challenger_brier":_ratio(self.challenger_brier)})


def fit_challenger(view, policy, *, expected_view_sha256, expected_commitment_sha256,
                   expected_policy_sha256, expected_code_sha256, fitted_at):
    """Fit only the committed training view, using a separately retained pin.

    expected_commitment_sha256 must originate at the previously verified
    projection boundary, not be recomputed from a potentially substituted
    view. Neither the commitment nor the fitter receives nontraining values.
    """
    if type(view) is not TrainingView or type(policy) is not ChallengerPolicy:
        raise TypeError("Fitter accepts only an isolated typed training view and fixture policy")
    for pin in (expected_view_sha256,expected_commitment_sha256,expected_policy_sha256,expected_code_sha256):
        _digest(pin)
    stamp = utc_time(fitted_at)
    code = trainer_code_sha256()
    if (view.sha256 != expected_view_sha256 or view.commitment.sha256 != expected_commitment_sha256
            or policy.sha256 != expected_policy_sha256
            or view.policy_sha256 != policy.sha256 or view.scope != policy.scope
            or policy.feature_id not in view.feature_ids or code != expected_code_sha256
            or stamp <= view.qualified_at):
        raise ValueError("Training view, policy, code or fit chronology mismatch")
    n = len(view.rows)
    idx = view.feature_ids.index(policy.feature_id)
    samples = tuple((Fraction(row.features[idx].value), int(row.label.target)) for row in view.rows)
    prior = Fraction(sum(y for _,y in samples),n)
    baseline_brier = sum((prior-y)**2 for _,y in samples)/n
    common = {"training_sha256":view.training_sha256,"policy_sha256":policy.sha256,
              "code_sha256":code,"training_count":n}
    baseline = canonical_json({"kind":"synthetic-empirical-prior-v1",**common,
                               "probability":_ratio(prior)})
    candidate = score = None
    reason = None
    threshold = sum(x for x,_ in samples)/n
    lower = tuple(y for x,y in samples if x < threshold)
    upper = tuple(y for x,y in samples if x >= threshold)
    if n < policy.min_training_samples:
        reason = "insufficient-training-support"
    elif min(len(lower),len(upper)) < policy.min_bucket_samples:
        reason = "insufficient-bucket-support"
    else:
        lp,up = Fraction(sum(lower),len(lower)),Fraction(sum(upper),len(upper))
        score = (sum((lp-y)**2 for y in lower)+sum((up-y)**2 for y in upper))/n
        candidate = canonical_json({"kind":"synthetic-mean-split-empirical-v1",**common,
            "feature_id":policy.feature_id,"threshold":_ratio(threshold),
            "lower_count":len(lower),"upper_count":len(upper),
            "lower_probability":_ratio(lp),"upper_probability":_ratio(up)})
        if baseline_brier-score < policy.min_improvement:
            reason = "insufficient-in-sample-improvement"
    status = ChallengerStatus.TRAINING_IMPROVEMENT if reason is None else ChallengerStatus.FAILED
    return ChallengerReceipt(status,reason,view.scope,view.sha256,view.commitment.sha256,view.dataset_sha256,
        view.experiment_sha256,view.split_sha256,view.training_sha256,code,policy.sha256,stamp,
        n,baseline,candidate,baseline_brier,score)


def verify_challenger_receipt(receipt, view, policy, *, expected_receipt_sha256,
                              expected_view_sha256, expected_commitment_sha256,
                              expected_policy_sha256, expected_code_sha256):
    """Recompute exact fixture results; no external authority or holdout access."""
    _digest(expected_receipt_sha256)
    if type(receipt) is not ChallengerReceipt:
        return False
    try:
        expected = fit_challenger(view,policy,expected_view_sha256=expected_view_sha256,
            expected_commitment_sha256=expected_commitment_sha256,expected_policy_sha256=expected_policy_sha256,expected_code_sha256=expected_code_sha256,
            fitted_at=receipt.fitted_at)
        return (_same_receipt(expected,receipt) and expected.sha256 == expected_receipt_sha256)
    except (TypeError,ValueError):
        return False

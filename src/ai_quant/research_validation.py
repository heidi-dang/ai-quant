"""Chronological synthetic experiment manifests and point-in-time split receipts.

No model is fitted or promoted. A pinned local receipt supports reproducibility,
not independent pre-registration, rights verification, or holdout access control.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import hmac
import json
import re

from ai_quant.domain import utc_time, validate_decimal
from ai_quant.market_data import SyntheticStream


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_OBSERVATIONS = 100_000
_MAX_FEATURES = 64


class ResearchValidationError(ValueError):
    """Experiment identity, schema or point-in-time evidence is invalid."""


def _identifier(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid experiment evidence identifier")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _hash(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


def _time(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _number(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _ordered_ids(values: tuple[str, ...]) -> None:
    if type(values) is not tuple or not 0 < len(values) <= _MAX_FEATURES:
        raise ValueError("A bounded immutable feature schema is required")
    for value in values:
        _identifier(value)
    if values != tuple(sorted(set(values))):
        raise ValueError("Feature identifiers must be sorted and unique")


@dataclass(frozen=True, slots=True)
class FeatureEvidence:
    feature_id: str
    source_start: datetime
    source_end: datetime
    observed_at: datetime
    value: Decimal
    source_sha256: str

    def __post_init__(self) -> None:
        _identifier(self.feature_id)
        _digest(self.source_sha256)
        for field in ("source_start", "source_end", "observed_at"):
            object.__setattr__(self, field, utc_time(getattr(self, field)))
        if not self.source_start <= self.source_end <= self.observed_at:
            raise ValueError("Feature observation cannot precede its source evidence")
        if type(self.value) is not Decimal:
            raise TypeError("Feature value must be an exact Decimal")
        if self.value.is_zero() and self.value.is_signed():
            raise ValueError("Ambiguous signed zero feature")
        validate_decimal(self.value.copy_abs())


@dataclass(frozen=True, slots=True)
class LabelEvidence:
    target_id: str
    outcome_end: datetime
    observed_at: datetime
    target: bool
    source_sha256: str

    def __post_init__(self) -> None:
        _identifier(self.target_id)
        _digest(self.source_sha256)
        for field in ("outcome_end", "observed_at"):
            object.__setattr__(self, field, utc_time(getattr(self, field)))
        if self.outcome_end > self.observed_at:
            raise ValueError("Label availability cannot precede its outcome")
        if type(self.target) is not bool:
            raise TypeError("An explicit binary synthetic target is required")


@dataclass(frozen=True, slots=True)
class Observation:
    sample_id: str
    decision_at: datetime
    features: tuple[FeatureEvidence, ...]
    label: LabelEvidence

    def __post_init__(self) -> None:
        _identifier(self.sample_id)
        object.__setattr__(self, "decision_at", utc_time(self.decision_at))
        if type(self.features) is not tuple or any(
            type(feature) is not FeatureEvidence for feature in self.features
        ):
            raise TypeError("Immutable feature evidence is required")
        _ordered_ids(tuple(feature.feature_id for feature in self.features))
        if any(feature.observed_at > self.decision_at for feature in self.features):
            raise ValueError("A feature was not available at the decision time")
        if type(self.label) is not LabelEvidence or self.label.outcome_end <= self.decision_at:
            raise ValueError("A label must describe a strictly future outcome")

    @property
    def evidence_start(self) -> datetime:
        return min(feature.source_start for feature in self.features)


@dataclass(frozen=True, slots=True)
class SyntheticDataset:
    stream: SyntheticStream
    as_of: datetime
    observations: tuple[Observation, ...]

    def __post_init__(self) -> None:
        if type(self.stream) is not SyntheticStream:
            raise TypeError("An explicit synthetic stream is required")
        object.__setattr__(self, "as_of", utc_time(self.as_of))
        if type(self.observations) is not tuple or not (
            0 < len(self.observations) <= _MAX_OBSERVATIONS
        ):
            raise ValueError("Bounded immutable observations required")
        seen = set()
        last = None
        for row in self.observations:
            if type(row) is not Observation:
                raise TypeError("Invalid observation evidence")
            if row.sample_id in seen or last is not None and row.decision_at <= last:
                raise ValueError("Duplicate identity or non-increasing decision timestamps")
            if row.label.observed_at > self.as_of:
                raise ValueError("Dataset includes a label not yet available at its cutoff")
            seen.add(row.sample_id)
            last = row.decision_at

    @property
    def sha256(self) -> str:
        return _hash({
            "schema": "synthetic-chronological-dataset-v1",
            "stream": [self.stream.dataset_id, self.stream.venue, self.stream.instrument],
            "as_of": _time(self.as_of),
            "observations": [
                [
                    row.sample_id,
                    _time(row.decision_at),
                    [
                        [feature.feature_id, _time(feature.source_start), _time(feature.source_end),
                         _time(feature.observed_at), _number(feature.value), feature.source_sha256]
                        for feature in row.features
                    ],
                    [row.label.target_id, _time(row.label.outcome_end),
                     _time(row.label.observed_at), row.label.target, row.label.source_sha256],
                ]
                for row in self.observations
            ],
        })


@dataclass(frozen=True, slots=True)
class SplitWindow:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", utc_time(self.start))
        object.__setattr__(self, "end", utc_time(self.end))
        if self.start >= self.end:
            raise ValueError("A nonempty half-open split window is required")

    def contains(self, value: datetime) -> bool:
        return self.start <= value < self.end


@dataclass(frozen=True, slots=True)
class ExperimentPlan:
    """A declared experiment over frozen historical synthetic evidence.

    A caller can pin the digest before evaluation without exposing outcomes to
    a researcher. This module receives the data, so it cannot enforce that
    separation or prove the registration timestamp was independently recorded.
    """

    experiment_id: str
    dataset_sha256: str
    feature_ids: tuple[str, ...]
    target_id: str
    seed: int
    registered_at: datetime
    train: SplitWindow
    validation: SplitWindow
    holdout: SplitWindow
    embargo: timedelta

    def __post_init__(self) -> None:
        _identifier(self.experiment_id)
        _digest(self.dataset_sha256)
        _ordered_ids(self.feature_ids)
        _identifier(self.target_id)
        if type(self.seed) is not int or not 0 <= self.seed < 1 << 64:
            raise ValueError("An explicit unsigned 64-bit experiment seed is required")
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))
        if type(self.embargo) is not timedelta or self.embargo < timedelta(0):
            raise ValueError("A nonnegative embargo duration is required")
        windows = (self.train, self.validation, self.holdout)
        if any(type(window) is not SplitWindow for window in windows):
            raise TypeError("Explicit chronological split windows required")
        for previous, following in zip(windows, windows[1:]):
            if following.start - previous.end < self.embargo:
                raise ValueError("Split windows overlap or violate the declared embargo")

    @property
    def sha256(self) -> str:
        return _hash({
            "schema": "synthetic-chronological-experiment-v1",
            "experiment_id": self.experiment_id,
            "dataset_sha256": self.dataset_sha256,
            "feature_ids": self.feature_ids,
            "target_id": self.target_id,
            "seed": self.seed,
            "registered_at": _time(self.registered_at),
            "windows": [[_time(window.start), _time(window.end)]
                        for window in (self.train, self.validation, self.holdout)],
            "embargo_us": self.embargo // timedelta(microseconds=1),
        })


class Partition(Enum):
    TRAIN = "train"
    VALIDATION = "validation"
    HOLDOUT = "holdout"


class PurgeReason(Enum):
    FEATURE_HISTORY = "feature-history-outside-split"
    LABEL_NOT_AVAILABLE = "label-not-available-within-split"
    OVERLAP = "evidence-overlaps-previous-retained-observation"
    EMBARGO = "embargo-gap"
    OUTSIDE_RANGE = "outside-experiment-range"


class ValidationStatus(Enum):
    COMPLETE = "complete-synthetic-split"
    INSUFFICIENT = "insufficient-retained-observations"


@dataclass(frozen=True, slots=True)
class PurgedObservation:
    sample_id: str
    partition: Partition | None
    reason: PurgeReason


@dataclass(frozen=True, slots=True)
class SplitReceipt:
    status: ValidationStatus
    plan_sha256: str
    dataset_sha256: str
    seed: int
    evaluated_at: datetime
    train_ids: tuple[str, ...]
    validation_ids: tuple[str, ...]
    holdout_ids: tuple[str, ...]
    purged: tuple[PurgedObservation, ...]
    provenance_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def qualify_experiment(
    dataset: SyntheticDataset,
    plan: ExperimentPlan,
    *,
    expected_plan_sha256: str,
    evaluated_at: datetime,
) -> SplitReceipt:
    """Produce a deterministic split receipt without returning features or labels.

    Reject unknown, unavailable or mismatched source/target schema. Partition
    by decision time, not outcome direction or feature values. Purge any
    observation whose earliest source starts outside its split or whose label
    is unavailable strictly before its split's end. Within every split retain
    non-overlapping half-open evidence envelopes from earliest feature source
    to label availability; when envelopes overlap retain the earlier row.
    Contiguous envelope boundaries are permitted. Gaps are excluded explicitly.
    No minimum statistical sample size, cross-validation folds, lock service,
    model fitting, or promotion gate is established by this fixture.
    """
    if type(dataset) is not SyntheticDataset or type(plan) is not ExperimentPlan:
        raise ResearchValidationError("Explicit synthetic dataset and experiment required")
    evaluated = utc_time(evaluated_at)
    _digest(expected_plan_sha256)
    plan_hash, dataset_hash = plan.sha256, dataset.sha256
    if not hmac.compare_digest(plan_hash, expected_plan_sha256):
        raise ResearchValidationError("Experiment precommitment digest mismatch")
    if not hmac.compare_digest(dataset_hash, plan.dataset_sha256):
        raise ResearchValidationError("Frozen dataset digest mismatch")
    if not dataset.as_of <= plan.registered_at < evaluated:
        raise ResearchValidationError(
            "Registration must follow dataset cutoff and precede evaluation"
        )
    if dataset.as_of < plan.holdout.end:
        raise ResearchValidationError("Holdout window is not complete at dataset cutoff")

    windows = ((Partition.TRAIN, plan.train), (Partition.VALIDATION, plan.validation),
               (Partition.HOLDOUT, plan.holdout))
    retained = {part: [] for part, _ in windows}
    last_label = {}
    purged = []
    for row in dataset.observations:
        if (tuple(feature.feature_id for feature in row.features) != plan.feature_ids
                or row.label.target_id != plan.target_id):
            raise ResearchValidationError(
                "Observation schema does not match the declared experiment"
            )
        selected = next(((part, window) for part, window in windows
                         if window.contains(row.decision_at)), None)
        if selected is None:
            reason = (
                PurgeReason.EMBARGO
                if plan.train.start <= row.decision_at < plan.holdout.end
                else PurgeReason.OUTSIDE_RANGE
            )
            purged.append(PurgedObservation(row.sample_id, None, reason))
            continue
        part, window = selected
        if row.evidence_start < window.start:
            reason = PurgeReason.FEATURE_HISTORY
        elif row.label.observed_at >= window.end:
            reason = PurgeReason.LABEL_NOT_AVAILABLE
        elif part in last_label and row.evidence_start < last_label[part]:
            reason = PurgeReason.OVERLAP
        else:
            retained[part].append(row.sample_id)
            last_label[part] = row.label.observed_at
            continue
        purged.append(PurgedObservation(row.sample_id, part, reason))

    status = (
        ValidationStatus.COMPLETE if all(retained.values()) else ValidationStatus.INSUFFICIENT
    )
    provenance = _hash({
        "schema": "synthetic-chronological-receipt-v1",
        "status": status.value,
        "plan_sha256": plan_hash,
        "dataset_sha256": dataset_hash,
        "seed": plan.seed,
        "evaluated_at": _time(evaluated),
        "retained": {part.value: retained[part] for part, _ in windows},
        "purged": [
            [row.sample_id, None if row.partition is None else row.partition.value,
             row.reason.value]
            for row in purged
        ],
    })
    return SplitReceipt(
        status, plan_hash, dataset_hash, plan.seed, evaluated,
        tuple(retained[Partition.TRAIN]), tuple(retained[Partition.VALIDATION]),
        tuple(retained[Partition.HOLDOUT]), tuple(purged), provenance,
    )

"""Deterministic synthetic training-prior calibration, not model qualification."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, ROUND_HALF_EVEN
from enum import Enum
from fractions import Fraction
from hashlib import sha256
import hmac
import json
import re

from ai_quant.domain import utc_time, validate_decimal
from ai_quant.research_validation import (
    ExperimentPlan, SplitReceipt, SyntheticDataset, ValidationStatus, qualify_experiment,
)


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_OBSERVATIONS = 100_000
_OUTPUT_QUANTUM = Decimal("0.000000000001")
_LOG_PRECISION = 60
_DEFINITION = "win iff filled and terminal net AUD P&L strictly positive"
# Fractions are exact for rates and Brier; output rounding is 12 decimal places.
# Natural log is evaluated at 60 decimal digits, then rounded to 12 places.
# Tests require agreement with independent analytic examples to 1e-12.


class ResearchMetricsError(ValueError):
    """Synthetic calibration inputs do not match the declared precommitment."""


class MetricStatus(Enum):
    COMPLETE = "complete-synthetic-metrics"
    ABSTAIN_TRAINING_SUPPORT = "abstain-training-support"
    ABSTAIN_EVALUATION_SUPPORT = "abstain-evaluation-support"
    ABSTAIN_BIN_SUPPORT = "abstain-reliability-bin-support"
    UNBOUNDED_LOG_LOSS = "unbounded-log-loss"


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _time(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _number(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _hash(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


def _context() -> Context:
    return Context(prec=_LOG_PRECISION, rounding=ROUND_HALF_EVEN)


def _rounded(value: Fraction) -> Decimal:
    context = _context()
    quotient = context.divide(Decimal(value.numerator), Decimal(value.denominator))
    return context.quantize(quotient, _OUTPUT_QUANTUM)


def _rate(numerator: int, denominator: int) -> Decimal | None:
    return _rounded(Fraction(numerator, denominator)) if denominator else None


@dataclass(frozen=True, slots=True)
class OutcomeRecord:
    """Declared terminal synthetic evidence; no-fill has no conditional P&L."""

    sample_id: str
    filled: bool
    net_pnl_aud: Decimal | None
    observed_at: datetime
    source_sha256: str

    def __post_init__(self) -> None:
        if type(self.sample_id) is not str or _ID.fullmatch(self.sample_id) is None:
            raise ValueError("Invalid outcome sample identifier")
        _digest(self.source_sha256)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if type(self.filled) is not bool:
            raise ValueError("An explicit fill outcome is required")
        if not self.filled:
            if self.net_pnl_aud is not None:
                raise ValueError("No-fill must not invent conditional terminal P&L")
        else:
            if type(self.net_pnl_aud) is not Decimal:
                raise ValueError("A filled outcome requires exact terminal net P&L")
            if self.net_pnl_aud.is_zero() and self.net_pnl_aud.is_signed():
                raise ValueError("Ambiguous signed zero P&L")
            validate_decimal(self.net_pnl_aud.copy_abs())

    @property
    def won(self) -> bool:
        return self.filled and self.net_pnl_aud is not None and self.net_pnl_aud > 0


@dataclass(frozen=True, slots=True)
class OutcomeDataset:
    dataset_sha256: str
    records: tuple[OutcomeRecord, ...]

    def __post_init__(self) -> None:
        _digest(self.dataset_sha256)
        if (type(self.records) is not tuple or not 0 < len(self.records) <= _MAX_OBSERVATIONS
                or any(type(record) is not OutcomeRecord for record in self.records)):
            raise ValueError("A bounded immutable outcome dataset is required")
        if len({record.sample_id for record in self.records}) != len(self.records):
            raise ValueError("Duplicate outcome sample")

    @property
    def sha256(self) -> str:
        return _hash({
            "schema": "synthetic-terminal-outcomes-v1",
            "definition": _DEFINITION,
            "dataset_sha256": self.dataset_sha256,
            "records": [
                [record.sample_id, record.filled, _number(record.net_pnl_aud),
                 _time(record.observed_at), record.source_sha256]
                for record in self.records
            ],
        })


@dataclass(frozen=True, slots=True)
class MetricPlan:
    """Declared before evaluation; source and split digests must be pinned."""

    split_sha256: str
    outcomes_sha256: str
    registered_at: datetime
    bins: tuple[Decimal, ...]
    min_train_fills: int
    min_eval_fills: int
    min_bin_fills: int

    def __post_init__(self) -> None:
        _digest(self.split_sha256)
        _digest(self.outcomes_sha256)
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))
        if type(self.bins) is not tuple or not 2 <= len(self.bins) <= 21:
            raise ValueError("Explicit immutable reliability bin edges required")
        for value in self.bins:
            validate_decimal(value)
            if value > 1:
                raise ValueError("Reliability edges must be probabilities")
        if self.bins[0] != 0 or self.bins[-1] != 1 or any(
            right <= left for left, right in zip(self.bins, self.bins[1:])
        ):
            raise ValueError("Reliability edges must increase strictly from zero to one")
        for value in (self.min_train_fills, self.min_eval_fills, self.min_bin_fills):
            if type(value) is not int or not 0 < value <= _MAX_OBSERVATIONS:
                raise ValueError("Positive bounded support thresholds required")

    @property
    def sha256(self) -> str:
        return _hash({
            "schema": "synthetic-training-prior-plan-v1",
            "definition": _DEFINITION,
            "split_sha256": self.split_sha256,
            "outcomes_sha256": self.outcomes_sha256,
            "registered_at": _time(self.registered_at),
            "bins": [_number(value) for value in self.bins],
            "support": [self.min_train_fills, self.min_eval_fills, self.min_bin_fills],
            "output_decimal_places": 12,
            "log_working_precision": _LOG_PRECISION,
            "rounding": ROUND_HALF_EVEN,
            "calibration": "unsmoothed-filled-training-prior",
        })


@dataclass(frozen=True, slots=True)
class OutcomeCounts:
    total: int
    filled: int
    no_fill: int
    wins: int
    fill_rate: Decimal | None
    unconditional_win_rate: Decimal | None


@dataclass(frozen=True, slots=True)
class ReliabilityBin:
    lower: Decimal
    upper: Decimal
    upper_inclusive: bool
    count: int
    wins: int
    supported: bool
    forecast_mean: Decimal | None
    observed_win_rate: Decimal | None


@dataclass(frozen=True, slots=True)
class HeldOutMetrics:
    status: MetricStatus
    counts: OutcomeCounts
    brier_score: Decimal | None
    log_loss: Decimal | None
    reliability_bins: tuple[ReliabilityBin, ...]


@dataclass(frozen=True, slots=True)
class CalibrationReceipt:
    definition: str
    dataset_sha256: str
    split_sha256: str
    outcomes_sha256: str
    plan_sha256: str
    split_status: ValidationStatus
    evaluated_at: datetime
    training: OutcomeCounts
    training_probability: Decimal | None
    validation: HeldOutMetrics
    holdout: HeldOutMetrics
    provenance_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def _counts(ids: tuple[str, ...], indexed: dict[str, OutcomeRecord]) -> OutcomeCounts:
    records = tuple(indexed[identity] for identity in ids)
    total = len(records)
    filled = sum(record.filled for record in records)
    wins = sum(record.won for record in records)
    return OutcomeCounts(total, filled, total - filled, wins,
                         _rate(filled, total), _rate(wins, total))


def _loss(probability: Fraction, wins: int, filled: int) -> Decimal | None:
    losses = filled - wins
    if probability == 0:
        return _rounded(Fraction(0)) if wins == 0 else None
    if probability == 1:
        return _rounded(Fraction(0)) if losses == 0 else None
    context = _context()
    p = context.divide(Decimal(probability.numerator), Decimal(probability.denominator))
    q = context.divide(Decimal((1 - probability).numerator),
                       Decimal((1 - probability).denominator))
    total = context.add(context.multiply(Decimal(wins), context.ln(p)),
                        context.multiply(Decimal(losses), context.ln(q)))
    result = context.divide(context.minus(total), Decimal(filled))
    return context.quantize(result, _OUTPUT_QUANTUM)


def _report(counts: OutcomeCounts, prior: Fraction | None, plan: MetricPlan) -> HeldOutMetrics:
    bins = []
    active_supported = False
    for index, (lower, upper) in enumerate(zip(plan.bins, plan.bins[1:])):
        last = index == len(plan.bins) - 2
        active = (
            prior is not None
            and Fraction(lower) <= prior
            and (prior < Fraction(upper) or last and prior == Fraction(upper))
        )
        count = counts.filled if active else 0
        wins = counts.wins if active else 0
        supported = count >= plan.min_bin_fills
        active_supported = active_supported or supported
        bins.append(ReliabilityBin(
            lower, upper, last, count, wins, supported,
            _rounded(prior) if active and count else None,
            _rate(wins, count) if supported else None,
        ))
    brier = log_loss = None
    if prior is None:
        status = MetricStatus.ABSTAIN_TRAINING_SUPPORT
    elif counts.filled < plan.min_eval_fills:
        status = MetricStatus.ABSTAIN_EVALUATION_SUPPORT
    elif not active_supported:
        status = MetricStatus.ABSTAIN_BIN_SUPPORT
    else:
        brier = _rounded(
            (counts.wins * (1 - prior) ** 2 + (counts.filled - counts.wins) * prior ** 2)
            / counts.filled
        )
        log_loss = _loss(prior, counts.wins, counts.filled)
        status = MetricStatus.COMPLETE if log_loss is not None else MetricStatus.UNBOUNDED_LOG_LOSS
    return HeldOutMetrics(status, counts, brier, log_loss, tuple(bins))


def _counts_payload(counts: OutcomeCounts) -> list:
    return [counts.total, counts.filled, counts.no_fill, counts.wins,
            _number(counts.fill_rate), _number(counts.unconditional_win_rate)]


def _report_payload(report: HeldOutMetrics) -> dict:
    return {
        "status": report.status.value,
        "counts": _counts_payload(report.counts),
        "brier": _number(report.brier_score),
        "log_loss": _number(report.log_loss),
        "bins": [
            [_number(bin.lower), _number(bin.upper), bin.upper_inclusive, bin.count, bin.wins,
             bin.supported, _number(bin.forecast_mean), _number(bin.observed_win_rate)]
            for bin in report.reliability_bins
        ],
    }


def evaluate_training_prior(
    dataset: SyntheticDataset,
    experiment: ExperimentPlan,
    split: SplitReceipt,
    outcomes: OutcomeDataset,
    plan: MetricPlan,
    *,
    expected_plan_sha256: str,
    evaluated_at: datetime,
) -> CalibrationReceipt:
    """Fit a constant prior only on retained filled training observations.

    A win is positive terminal net P&L given fill; ties/losses are non-wins.
    No-fill records count toward fill and unconditional win rates but never
    toward the conditional prior, Brier score, natural log loss, or reliability
    bins. The outcome evidence must match each synthetic label's source,
    availability and binary target. Reproduce the split before computing.
    Zero/one probabilities are not clipped: an opposing outcome yields
    unbounded log loss represented by a distinct status and absent finite value.

    This is a descriptive baseline: fixed raw count thresholds do not establish
    effective sample size, dependence-aware intervals, holdout lock enforcement,
    externally verified net P&L, real-world calibration, or promotion readiness.
    The caller's pinned receipt/registration is not independent access control.
    """
    if (type(dataset) is not SyntheticDataset or type(experiment) is not ExperimentPlan
            or type(split) is not SplitReceipt or type(outcomes) is not OutcomeDataset
            or type(plan) is not MetricPlan):
        raise ResearchMetricsError("Explicit immutable synthetic calibration evidence required")
    evaluated = utc_time(evaluated_at)
    _digest(expected_plan_sha256)
    plan_hash, dataset_hash, outcomes_hash = plan.sha256, dataset.sha256, outcomes.sha256
    if not hmac.compare_digest(plan_hash, expected_plan_sha256):
        raise ResearchMetricsError("Metric plan precommitment digest mismatch")
    if not hmac.compare_digest(outcomes_hash, plan.outcomes_sha256):
        raise ResearchMetricsError("Outcome evidence digest mismatch")
    if not hmac.compare_digest(dataset_hash, outcomes.dataset_sha256):
        raise ResearchMetricsError("Outcome dataset identity mismatch")
    if not hmac.compare_digest(split.provenance_sha256, plan.split_sha256):
        raise ResearchMetricsError("Metric split identity mismatch")
    try:
        verified = qualify_experiment(dataset, experiment, expected_plan_sha256=split.plan_sha256,
                                      evaluated_at=split.evaluated_at)
    except (ValueError, TypeError) as error:
        raise ResearchMetricsError("Chronological split failed independent verification") from error
    if split != verified:
        raise ResearchMetricsError("Chronological split receipt does not reproduce")
    if not split.evaluated_at <= plan.registered_at < evaluated:
        raise ResearchMetricsError("Metric registration must precede evaluation and follow split")
    if len(outcomes.records) != len(dataset.observations):
        raise ResearchMetricsError("Outcome evidence is incomplete")
    indexed = {}
    for row, record in zip(dataset.observations, outcomes.records):
        if (row.sample_id != record.sample_id or row.label.source_sha256 != record.source_sha256
                or row.label.observed_at != record.observed_at or row.label.target != record.won):
            raise ResearchMetricsError("Outcome evidence contradicts the frozen synthetic label")
        indexed[record.sample_id] = record

    training = _counts(verified.train_ids, indexed)
    prior = (
        Fraction(training.wins, training.filled)
        if training.filled >= plan.min_train_fills else None
    )
    validation = _report(_counts(verified.validation_ids, indexed), prior, plan)
    holdout = _report(_counts(verified.holdout_ids, indexed), prior, plan)
    probability = _rounded(prior) if prior is not None else None
    provenance = _hash({
        "schema": "synthetic-training-prior-receipt-v1",
        "definition": _DEFINITION,
        "dataset_sha256": dataset_hash,
        "split_sha256": verified.provenance_sha256,
        "outcomes_sha256": outcomes_hash,
        "plan_sha256": plan_hash,
        "split_status": verified.status.value,
        "evaluated_at": _time(evaluated),
        "training": _counts_payload(training),
        "training_probability": _number(probability),
        "validation": _report_payload(validation),
        "holdout": _report_payload(holdout),
    })
    return CalibrationReceipt(
        _DEFINITION, dataset_hash, verified.provenance_sha256, outcomes_hash, plan_hash,
        verified.status, evaluated, training, probability, validation, holdout, provenance,
    )

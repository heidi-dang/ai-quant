"""Seeded moving-block uncertainty on invented chronological outcome evidence."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from hashlib import sha256
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time, validate_decimal
from ai_quant.research_metrics import OutcomeDataset, OutcomeRecord
from ai_quant.research_validation import (
    ExperimentPlan, SplitReceipt, SyntheticDataset, ValidationStatus, qualify_experiment,
)


_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_OBSERVATIONS = 100_000
_MAX_BLOCK = 256
_MAX_REPLICATES = 4096
_MAX_DRAWS = 1_000_000
_PLACES = 12
_SCALE = 10**_PLACES
_DEFINITION = "conditional win iff filled and terminal net AUD P&L strictly positive"


class UncertaintyError(ValueError):
    """Synthetic uncertainty evidence cannot be independently reproduced."""


class BootstrapStatus(Enum):
    COMPLETE = "complete-synthetic-percentiles"
    ABSTAIN_TRAIN_SUPPORT = "abstain-training-block-support"
    ABSTAIN_EMPTY = "abstain-empty-partition"
    ABSTAIN_NO_FILLS = "abstain-no-filled-observations"
    ABSTAIN_SHORT_BLOCK = "abstain-partition-shorter-than-block"
    ABSTAIN_SUPPORT = "abstain-effective-support-proxy"
    ABSTAIN_UNDEFINED_RESAMPLE = "abstain-zero-filled-resample"
    ABSTAIN_WORK_LIMIT = "abstain-bootstrap-work-limit"


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 digest is required")


def _rounded(value: Fraction, mode: str = "nearest") -> Decimal:
    """Nonnegative exact fraction; lower endpoints down, upper endpoints up."""
    units, remainder = divmod(value.numerator * _SCALE, value.denominator)
    if mode == "up" and remainder:
        units += 1
    elif mode == "nearest" and (
        remainder * 2 > value.denominator
        or remainder * 2 == value.denominator and units % 2
    ):
        units += 1
    return Decimal((0, tuple(int(digit) for digit in str(units)), -_PLACES))


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _floor(value: Fraction) -> int:
    return value.numerator // value.denominator


def _ceil(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


@dataclass(frozen=True, slots=True)
class BootstrapPlan:
    """Predeclared fixed block length, seed, support thresholds and confidence.

    Fixed blocks are a deliberately limited synthetic approximation. This
    module does not estimate a dependence-optimal length from data, including
    from held-out outcomes, or attest independent pre-registration.
    """

    split_sha256: str
    outcomes_sha256: str
    registered_at: datetime
    seed: int
    block_length: int
    replicates: int
    confidence_level: Decimal
    min_train_support: int
    min_eval_support: int

    def __post_init__(self) -> None:
        _digest(self.split_sha256)
        _digest(self.outcomes_sha256)
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))
        if type(self.seed) is not int or not 0 <= self.seed < 1 << 63:
            raise ValueError("An explicit nonnegative signed 63-bit seed is required")
        if type(self.block_length) is not int or not 0 < self.block_length <= _MAX_BLOCK:
            raise ValueError("Explicit bounded positive block length required")
        if type(self.replicates) is not int or not 32 <= self.replicates <= _MAX_REPLICATES:
            raise ValueError("Explicit bounded resample count required")
        validate_decimal(self.confidence_level, positive=True)
        if self.confidence_level >= 1:
            raise ValueError("Confidence must be strictly between zero and one")
        for value in (self.min_train_support, self.min_eval_support):
            if type(value) is not int or not 0 < value <= _MAX_OBSERVATIONS:
                raise ValueError("Explicit positive bounded support thresholds required")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-moving-block-bootstrap-plan-v1",
            "split_sha256": self.split_sha256, "outcomes_sha256": self.outcomes_sha256,
            "registered_at": self.registered_at, "seed": self.seed,
            "block_length": self.block_length, "replicates": self.replicates,
            "confidence_level": self.confidence_level,
            "min_train_support": self.min_train_support,
            "min_eval_support": self.min_eval_support,
            "definition": _DEFINITION,
            "sampling": "overlapping-contiguous-row-blocks-with-replacement-truncated",
            "random": "sha256-counter-rejection-v1",
            "support": "floor-filled-over-declared-block-length",
            "percentiles": "outward-rank-and-twelve-place-rounding",
            "max_draws": _MAX_DRAWS,
        })


@dataclass(frozen=True, slots=True)
class BlockSupport:
    observations: int
    filled: int
    no_fill: int
    wins: int
    block_length: int
    effective_support_proxy: int


@dataclass(frozen=True, slots=True)
class BootstrapReport:
    status: BootstrapStatus
    support: BlockSupport
    point_rate: Decimal | None
    lower: Decimal | None
    upper: Decimal | None
    one_sided_lower: Decimal | None
    completed_resamples: int
    zero_fill_resamples: int


@dataclass(frozen=True, slots=True)
class UncertaintyReceipt:
    definition: str
    plan_sha256: str
    split_sha256: str
    dataset_sha256: str
    outcomes_sha256: str
    split_status: ValidationStatus
    evaluated_at: datetime
    training: BlockSupport
    validation: BootstrapReport
    holdout: BootstrapReport
    provenance_sha256: str

    @property
    def model_promoted(self) -> bool:
        return False


def uncertainty_receipt_digest(receipt: UncertaintyReceipt) -> str:
    """Reconstruct the v1 receipt content hash, not its stored provenance stamp."""
    if type(receipt) is not UncertaintyReceipt:
        raise TypeError("Typed uncertainty receipt required")
    return canonical_hash({
        "schema": "synthetic-moving-block-bootstrap-receipt-v1",
        "definition": receipt.definition, "plan_sha256": receipt.plan_sha256,
        "split_sha256": receipt.split_sha256, "dataset_sha256": receipt.dataset_sha256,
        "outcomes_sha256": receipt.outcomes_sha256, "split_status": receipt.split_status.value,
        "evaluated_at": receipt.evaluated_at, "training": _support_payload(receipt.training),
        "validation": _report_payload(receipt.validation), "holdout": _report_payload(receipt.holdout),
    })


def _support(rows: tuple[OutcomeRecord, ...], length: int) -> BlockSupport:
    filled = sum(row.filled for row in rows)
    return BlockSupport(len(rows), filled, len(rows) - filled, sum(row.won for row in rows),
                        length, filled // length)


def _draw(seed: int, partition: str, replicate: int, draw: int, bound: int) -> int:
    """Unbiased seed-derived integer independent of the Python PRNG version."""
    maximum = 1 << 256
    usable = maximum - maximum % bound
    attempt = 0
    while True:
        value = int.from_bytes(sha256(
            f"{seed}:{partition}:{replicate}:{draw}:{attempt}".encode("ascii")
        ).digest(), "big")
        if value < usable:
            return value % bound
        attempt += 1


def _bootstrap(
    rows: tuple[OutcomeRecord, ...], plan: BootstrapPlan, partition: str,
) -> tuple[list[Fraction], int]:
    total, length = len(rows), plan.block_length
    block_count = (total + length - 1) // length
    fill_prefix, win_prefix = [0], [0]
    for row in rows:
        fill_prefix.append(fill_prefix[-1] + int(row.filled))
        win_prefix.append(win_prefix[-1] + int(row.won))
    samples = []
    zero = 0
    for replicate in range(plan.replicates):
        filled = wins = 0
        for draw in range(block_count):
            start = _draw(plan.seed, partition, replicate, draw, total - length + 1)
            size = min(length, total - draw * length)
            stop = start + size
            filled += fill_prefix[stop] - fill_prefix[start]
            wins += win_prefix[stop] - win_prefix[start]
        if filled:
            samples.append(Fraction(wins, filled))
        else:
            zero += 1
    return sorted(samples), zero


def _report(
    rows: tuple[OutcomeRecord, ...], training: BlockSupport, plan: BootstrapPlan,
    partition: str,
) -> BootstrapReport:
    support = _support(rows, plan.block_length)
    if training.effective_support_proxy < plan.min_train_support:
        status = BootstrapStatus.ABSTAIN_TRAIN_SUPPORT
    elif not support.observations:
        status = BootstrapStatus.ABSTAIN_EMPTY
    elif not support.filled:
        status = BootstrapStatus.ABSTAIN_NO_FILLS
    elif support.observations < plan.block_length:
        status = BootstrapStatus.ABSTAIN_SHORT_BLOCK
    elif support.effective_support_proxy < plan.min_eval_support:
        status = BootstrapStatus.ABSTAIN_SUPPORT
    elif plan.replicates * _ceil(Fraction(support.observations, plan.block_length)) > _MAX_DRAWS:
        status = BootstrapStatus.ABSTAIN_WORK_LIMIT
    else:
        samples, zero = _bootstrap(rows, plan, partition)
        if zero:
            # Discarding zero-denominator samples would condition on resample
            # success and hide instability in the conditional estimate.
            return BootstrapReport(
                BootstrapStatus.ABSTAIN_UNDEFINED_RESAMPLE, support,
                None, None, None, None, len(samples), zero,
            )
        alpha = 1 - Fraction(plan.confidence_level)
        last = len(samples) - 1
        lower = samples[_floor(alpha * last / 2)]
        upper = samples[_ceil((1 - alpha / 2) * last)]
        one = samples[_floor(alpha * last)]
        return BootstrapReport(
            BootstrapStatus.COMPLETE, support, _rounded(Fraction(support.wins, support.filled)),
            _rounded(lower, "down"), _rounded(upper, "up"), _rounded(one, "down"),
            len(samples), 0,
        )
    return BootstrapReport(status, support, None, None, None, None, 0, 0)


def _support_payload(support: BlockSupport) -> list[int]:
    return [support.observations, support.filled, support.no_fill, support.wins,
            support.block_length, support.effective_support_proxy]


def _report_payload(report: BootstrapReport) -> dict:
    return {
        "status": report.status.value, "support": _support_payload(report.support),
        "point_rate": _text(report.point_rate), "lower": _text(report.lower),
        "upper": _text(report.upper), "one_sided_lower": _text(report.one_sided_lower),
        "completed_resamples": report.completed_resamples,
        "zero_fill_resamples": report.zero_fill_resamples,
    }


def evaluate_uncertainty(
    dataset: SyntheticDataset,
    experiment: ExperimentPlan,
    split: SplitReceipt,
    outcomes: OutcomeDataset,
    plan: BootstrapPlan,
    *,
    expected_plan_sha256: str,
    evaluated_at: datetime,
) -> UncertaintyReceipt:
    """Estimate empirical block-bootstrap bands for retained synthetic outcomes.

    Reproduce the chronological split and require each outcome to match its
    frozen label's identity, source, maturity and binary target. Training
    support is a separate prerequisite, never fitted to held-out outcomes.
    Full observation rows (including no-fill) are sampled in contiguous
    moving blocks to preserve their order and relative frequency within each
    sampled block; no-fill is excluded from the conditional rate denominator.
    The complete row sequence need not be evenly spaced in time, so block
    length measures observations, not elapsed minutes.

    Floor(filled / declared block length) is a conservative within-block
    *support proxy*, not a statistically established effective sample size:
    dependence across blocks is unknown. No actual market probability,
    validated coverage, OOS inference, independent holdout lock, train-fitted
    block length, sensitivity analysis or model promotion is asserted. The
    percentile endpoints are deterministic finite-resample estimates, not
    guarantees that any future outcome falls within them.
    """
    if (type(dataset) is not SyntheticDataset or type(experiment) is not ExperimentPlan
            or type(split) is not SplitReceipt or type(outcomes) is not OutcomeDataset
            or type(plan) is not BootstrapPlan):
        raise UncertaintyError("Explicit immutable synthetic uncertainty evidence required")
    evaluated = utc_time(evaluated_at)
    _digest(expected_plan_sha256)
    plan_hash, dataset_hash, outcomes_hash = plan.sha256, dataset.sha256, outcomes.sha256
    if not hmac.compare_digest(plan_hash, expected_plan_sha256):
        raise UncertaintyError("Bootstrap plan precommitment mismatch")
    if not hmac.compare_digest(outcomes_hash, plan.outcomes_sha256):
        raise UncertaintyError("Outcome evidence mismatch")
    if not hmac.compare_digest(dataset_hash, outcomes.dataset_sha256):
        raise UncertaintyError("Frozen dataset identity mismatch")
    if not hmac.compare_digest(split.provenance_sha256, plan.split_sha256):
        raise UncertaintyError("Declared split receipt mismatch")
    try:
        verified = qualify_experiment(
            dataset, experiment, expected_plan_sha256=split.plan_sha256,
            evaluated_at=split.evaluated_at,
        )
    except (TypeError, ValueError) as error:
        raise UncertaintyError("Split cannot be independently reproduced") from error
    if split != verified:
        raise UncertaintyError("Split receipt does not reproduce")
    if not verified.evaluated_at <= plan.registered_at < evaluated:
        raise UncertaintyError("Registration must follow the split and precede evaluation")
    if len(outcomes.records) != len(dataset.observations):
        raise UncertaintyError("Incomplete outcome evidence")
    indexed = {}
    for row, outcome in zip(dataset.observations, outcomes.records):
        if (row.sample_id != outcome.sample_id or row.label.source_sha256 != outcome.source_sha256
                or row.label.observed_at != outcome.observed_at or row.label.target != outcome.won):
            raise UncertaintyError("Outcome contradicts frozen point-in-time label evidence")
        indexed[row.sample_id] = outcome

    training = _support(tuple(indexed[key] for key in verified.train_ids), plan.block_length)
    validation = _report(tuple(indexed[key] for key in verified.validation_ids),
                         training, plan, "validation")
    holdout = _report(tuple(indexed[key] for key in verified.holdout_ids),
                      training, plan, "holdout")
    digest = canonical_hash({
        "schema": "synthetic-moving-block-bootstrap-receipt-v1",
        "definition": _DEFINITION, "plan_sha256": plan_hash,
        "split_sha256": verified.provenance_sha256, "dataset_sha256": dataset_hash,
        "outcomes_sha256": outcomes_hash, "split_status": verified.status.value,
        "evaluated_at": evaluated, "training": _support_payload(training),
        "validation": _report_payload(validation), "holdout": _report_payload(holdout),
    })
    return UncertaintyReceipt(
        _DEFINITION, plan_hash, verified.provenance_sha256, dataset_hash, outcomes_hash,
        verified.status, evaluated, training, validation, holdout, digest,
    )

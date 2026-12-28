"""Independent, synthetic-only signal evidence review for WP79/G34.

Reproduce the exact composed report and typed rule/strategy/calibration/
uncertainty/depth preimages. Neither the fixture receipts nor caller pins are
authenticated independent authority or model qualification. Existing venue
namespaces are not translated. Unresolved conditions, contradictory evidence
and missing challenge reviews deny readiness. No result can be actionable or
promote/recommend a strategy.
"""
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
import hmac
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.paper_exposure import ExposureEvidence
from ai_quant.paper_opportunity_report import OpportunityReport, verify_opportunity_report
from ai_quant.paper_orderbook import BookDelta, BookPolicy, BookRecovery, BookSnapshot
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence
from ai_quant.professional_rules import (
    EvidenceStatus, GapEvidence, PaperRuleRequest, ProbabilityEvidence, RuleId,
    RULEBOOK_SHA256, RuleStatus, ScenarioEvidence, evaluate_professional_rules,
)
from ai_quant.research_depth_cost import DepthCostPlan, DepthStatus, estimate_buy_depth
from ai_quant.research_metrics import (
    CalibrationReceipt, MetricPlan, MetricStatus, OutcomeDataset, evaluate_training_prior,
)
from ai_quant.research_uncertainty import BootstrapPlan, BootstrapStatus, evaluate_uncertainty
from ai_quant.research_validation import (
    ExperimentPlan, SplitReceipt, SyntheticDataset, ValidationStatus, qualify_experiment,
)
from ai_quant.strategy_contract import EvidenceFrame, StrategySpec, StrategyStatus, evaluate_strategy

_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MAX_SAMPLES = 2048
_MAX_BOOK_EVENTS = 128


def _digest(value):
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _count(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded count required")


def _wire(value):
    if isinstance(value, Enum):
        return value.value
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is timedelta:
        return value // timedelta(microseconds=1)
    if type(value) is tuple:
        return [_wire(item) for item in value]
    if is_dataclass(value):
        return {field.name: _wire(getattr(value, field.name)) for field in fields(value)}
    return value


def _exact_reproduction(expected, supplied):
    """Compare evaluator output structurally, not Python numeric equality.

    Canonical wire digests remain independent content pins; they do not encode
    every runtime type (for example Decimal and its string wire representation).
    The trusted reconstruction defines the exact expected types throughout.
    """
    kind = type(expected)
    if type(supplied) is not kind:
        return False
    if kind is Decimal:
        return expected.as_tuple() == supplied.as_tuple()
    if kind is datetime:
        return (supplied.tzinfo is timezone.utc and supplied.fold == 0
                and expected == supplied)
    if isinstance(expected, Enum):
        return expected is supplied
    if kind is tuple:
        return len(expected) == len(supplied) and all(
            _exact_reproduction(left, right) for left, right in zip(expected, supplied)
        )
    if is_dataclass(expected):
        return all(_exact_reproduction(getattr(expected, field.name), getattr(supplied, field.name))
                   for field in fields(expected))
    return expected == supplied


def _hash(kind, value):
    return canonical_hash({"kind": kind, "schema_version": 1, "evidence": _wire(value)})


def _fresh(stamp, now, seconds):
    return timedelta(0) <= now - utc_time(stamp) <= timedelta(seconds=seconds)


@dataclass(frozen=True, slots=True)
class SignalPolicy:
    version: int
    scope: Scope
    max_report_age_seconds: int
    max_calibration_age_seconds: int
    min_filled: int
    min_effective_support: int
    min_resamples: int
    max_brier_score: Decimal
    max_log_loss: Decimal

    def __post_init__(self):
        _count(self.version, 1, 2**63-1)
        if type(self.scope) is not Scope or self.scope.environment is not Environment.PAPER:
            raise ValueError("Explicit paper-only review policy required")
        _count(self.max_report_age_seconds, 1, 60)
        _count(self.max_calibration_age_seconds, 1, 30*86400)
        _count(self.min_filled, 1, _MAX_SAMPLES)
        _count(self.min_effective_support, 1, _MAX_SAMPLES)
        _count(self.min_resamples, 32, 10000)
        validate_decimal(self.max_brier_score)
        validate_decimal(self.max_log_loss)
        if self.max_brier_score > 1:
            raise ValueError("Brier threshold must be bounded by one")

    @property
    def sha256(self):
        return canonical_hash({"kind": "synthetic-signal-review-policy-v1",
                               "rulebook_sha256": RULEBOOK_SHA256, "policy": _wire(self)})


@dataclass(frozen=True, slots=True)
class RulePreimage:
    request: PaperRuleRequest
    snapshot: PaperRiskSnapshotEvidence | None
    exposure: ExposureEvidence | None
    instrument: SpotInstrument | None
    instrument_observed_at: datetime | None
    scenarios: ScenarioEvidence | None
    gap: GapEvidence | None
    probability: ProbabilityEvidence | None
    expected_pins: tuple[str | None, ...]

    def __post_init__(self):
        if type(self.request) is not PaperRuleRequest:
            raise TypeError("Typed professional rule request required")
        for val, kind in ((self.snapshot, PaperRiskSnapshotEvidence),
                          (self.exposure, ExposureEvidence), (self.instrument, SpotInstrument),
                          (self.scenarios, ScenarioEvidence), (self.gap, GapEvidence),
                          (self.probability, ProbabilityEvidence)):
            if val is not None and type(val) is not kind:
                raise TypeError("Typed optional rule preimage required")
        if self.instrument_observed_at is not None:
            object.__setattr__(self, "instrument_observed_at", utc_time(self.instrument_observed_at))
        if type(self.expected_pins) is not tuple or len(self.expected_pins) != 6:
            raise ValueError("Exact ordered rule evidence pins required")
        for digest in self.expected_pins:
            if digest is not None:
                _digest(digest)

    @property
    def sha256(self):
        return canonical_hash({"kind": "synthetic-signal-rule-preimage-v1",
            "request": self.request.sha256,
            "snapshot": self.snapshot.sha256 if self.snapshot is not None else None,
            "exposure": self.exposure.sha256 if self.exposure is not None else None,
            "instrument": canonical_hash(self.instrument.to_dict()) if self.instrument is not None else None,
            "instrument_observed_at": self.instrument_observed_at,
            "scenarios": self.scenarios.sha256 if self.scenarios is not None else None,
            "gap": self.gap.sha256 if self.gap is not None else None,
            "probability": self.probability.sha256 if self.probability is not None else None,
            "pins": self.expected_pins})

    def reproduce(self):
        snapshot, exposure, instrument, scenarios, gap, probability = self.expected_pins
        return evaluate_professional_rules(self.request, snapshot_evidence=self.snapshot,
            expected_snapshot_digest=snapshot, exposure_evidence=self.exposure,
            expected_exposure_digest=exposure, instrument=self.instrument,
            instrument_observed_at=self.instrument_observed_at, expected_instrument_digest=instrument,
            scenarios=self.scenarios, expected_scenarios_digest=scenarios,
            gap=self.gap, expected_gap_digest=gap, probability=self.probability,
            expected_probability_digest=probability)


@dataclass(frozen=True, slots=True)
class CalibrationPreimage:
    dataset: SyntheticDataset
    experiment: ExperimentPlan
    split: SplitReceipt
    outcomes: OutcomeDataset
    metric_plan: MetricPlan
    receipt: CalibrationReceipt
    bootstrap_plan: BootstrapPlan

    def __post_init__(self):
        for value, kind in ((self.dataset, SyntheticDataset), (self.experiment, ExperimentPlan),
                            (self.split, SplitReceipt), (self.outcomes, OutcomeDataset),
                            (self.metric_plan, MetricPlan), (self.receipt, CalibrationReceipt),
                            (self.bootstrap_plan, BootstrapPlan)):
            if type(value) is not kind:
                raise TypeError("Typed calibration and bootstrap preimage required")
        if (len(self.dataset.observations) > _MAX_SAMPLES
                or len(self.outcomes.records) > _MAX_SAMPLES):
            raise ValueError("Signal review calibration evidence exceeds bounded fixture size")

    @property
    def sha256(self):
        return canonical_hash({"kind": "synthetic-signal-calibration-preimage-v1",
            "dataset": self.dataset.sha256, "experiment": self.experiment.sha256,
            "split": _wire(self.split), "outcomes": self.outcomes.sha256,
            "metric_plan": self.metric_plan.sha256, "bootstrap_plan": self.bootstrap_plan.sha256,
            "receipt": _wire(self.receipt)})

    def reproduce(self, report):
        # Both upstream evaluators compare their reconstructed split using
        # dataclass equality. Verify exact typed split evidence here as well.
        split = qualify_experiment(
            self.dataset, self.experiment, expected_plan_sha256=self.split.plan_sha256,
            evaluated_at=self.split.evaluated_at,
        )
        if not _exact_reproduction(split, self.split):
            raise ValueError("Chronological split does not reproduce exactly")
        calibration = evaluate_training_prior(self.dataset, self.experiment, self.split,
            self.outcomes, self.metric_plan, expected_plan_sha256=self.metric_plan.sha256,
            evaluated_at=self.receipt.evaluated_at)
        uncertainty = evaluate_uncertainty(self.dataset, self.experiment, self.split,
            self.outcomes, self.bootstrap_plan, expected_plan_sha256=self.bootstrap_plan.sha256,
            evaluated_at=report.uncertainty.evaluated_at)
        return calibration, uncertainty


@dataclass(frozen=True, slots=True)
class DepthPreimage:
    plan: DepthCostPlan
    policy: BookPolicy
    epoch: int
    started_at: datetime
    events: tuple[BookSnapshot | BookDelta, ...]

    def __post_init__(self):
        if type(self.plan) is not DepthCostPlan or type(self.policy) is not BookPolicy:
            raise TypeError("Typed depth plan and book policy required")
        _count(self.epoch, 1, 2**63-1)
        object.__setattr__(self, "started_at", utc_time(self.started_at))
        if (type(self.events) is not tuple or len(self.events) > _MAX_BOOK_EVENTS
                or any(type(event) not in (BookSnapshot, BookDelta) for event in self.events)):
            raise ValueError("Bounded immutable synthetic book events required")

    @property
    def sha256(self):
        return _hash("synthetic-signal-depth-preimage-v1", self)

    def reproduce(self, cutoff):
        book = BookRecovery(self.plan.instrument, self.policy, epoch=self.epoch,
                            started_at=self.started_at)
        for event in self.events:
            book.apply(event, as_of=event.observed_at)
        return estimate_buy_depth(book, book.view(as_of=cutoff), self.plan, cutoff=cutoff)


class ChallengeStatus(Enum):
    REVIEWED_SYNTHETIC = "reviewed-synthetic-only"
    UNKNOWN = "unknown"
    ADVERSE = "adverse"


@dataclass(frozen=True, slots=True)
class ChallengeEvidence:
    risk_id: str
    risk_evidence_sha256: str
    status: ChallengeStatus
    source_sha256: str
    observed_at: datetime

    def __post_init__(self):
        if type(self.risk_id) is not str or _ID.fullmatch(self.risk_id) is None:
            raise ValueError("Explicit contrary evidence identity required")
        _digest(self.risk_evidence_sha256)
        _digest(self.source_sha256)
        if type(self.status) is not ChallengeStatus:
            raise TypeError("Explicit contrary review state required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))


@dataclass(frozen=True, slots=True)
class SignalEvidence:
    report_sha256: str
    scope: Scope
    rule_inputs: RulePreimage
    strategy_spec: StrategySpec
    strategy_frame: EvidenceFrame | None
    calibration: CalibrationPreimage
    depth: DepthPreimage
    challenges: tuple[ChallengeEvidence, ...]

    def __post_init__(self):
        _digest(self.report_sha256)
        if type(self.scope) is not Scope or self.scope.environment is not Environment.PAPER:
            raise ValueError("Paper-only signal evidence scope required")
        for value, kind in ((self.rule_inputs, RulePreimage), (self.strategy_spec, StrategySpec),
                            (self.calibration, CalibrationPreimage), (self.depth, DepthPreimage)):
            if type(value) is not kind:
                raise TypeError("Typed independent signal preimages required")
        if self.strategy_frame is not None and type(self.strategy_frame) is not EvidenceFrame:
            raise TypeError("Typed strategy frame or missing frame required")
        if (type(self.challenges) is not tuple or len(self.challenges) > 64
                or any(type(item) is not ChallengeEvidence for item in self.challenges)):
            raise ValueError("Bounded immutable contrary review tuple required")
        if len({item.risk_id for item in self.challenges}) != len(self.challenges):
            raise ValueError("Duplicate contrary review identity")

    @property
    def sha256(self):
        return canonical_hash({"kind": "synthetic-signal-evidence-v1", "report": self.report_sha256,
            "scope": _wire(self.scope), "rules": self.rule_inputs.sha256,
            "strategy_spec": self.strategy_spec.sha256,
            "strategy_frame": None if self.strategy_frame is None else self.strategy_frame.sha256,
            "calibration": self.calibration.sha256, "depth": self.depth.sha256,
            "challenges": _wire(tuple(sorted(self.challenges,key=lambda row:row.risk_id)))})


class SignalStatus(Enum):
    INVALID = "invalid-evidence"
    REJECTED = "rejected"
    UNQUALIFIED = "unqualified"
    REVIEWED_SYNTHETIC = "reviewed-synthetic-only"


class SignalReason(Enum):
    POLICY_PIN_MISMATCH = "policy-pin-mismatch"
    REPORT_PIN_MISMATCH = "report-pin-mismatch"
    EVIDENCE_PIN_MISMATCH = "evidence-pin-mismatch"
    SCOPE_MISMATCH = "scope-mismatch"
    REPORT_MISSING = "report-missing"
    EVIDENCE_MISSING = "evidence-missing"
    REPORT_PREIMAGE_INVALID = "report-preimage-invalid"
    STALE_COMPONENT = "stale-component"
    RULES_FAILED = "rules-failed"
    RULES_UNQUALIFIED = "rules-unqualified"
    RULE_PREIMAGE_MISMATCH = "rule-preimage-mismatch"
    STRATEGY_PREIMAGE_MISMATCH = "strategy-preimage-mismatch"
    CALIBRATION_PREIMAGE_MISMATCH = "calibration-preimage-mismatch"
    UNCERTAINTY_PREIMAGE_MISMATCH = "uncertainty-preimage-mismatch"
    DEPTH_PREIMAGE_MISMATCH = "depth-preimage-mismatch"
    CROSS_EVIDENCE_SCOPE_MISMATCH = "cross-evidence-scope-mismatch"
    STRATEGY_UNQUALIFIED = "strategy-unqualified"
    DEPTH_UNQUALIFIED = "depth-unqualified"
    EXPECTANCY_UNQUALIFIED = "expectancy-unqualified"
    PROBABILITY_BINDING_MISMATCH = "probability-binding-mismatch"
    PROBABILITY_UNQUALIFIED = "probability-unqualified"
    CALIBRATION_SUPPORT = "calibration-support-unqualified"
    CALIBRATION_ERROR_LIMIT = "calibration-error-limit"
    CHALLENGE_MISSING = "challenge-missing"
    CHALLENGE_MISMATCH = "challenge-mismatch"
    CHALLENGE_UNRESOLVED = "challenge-unresolved"
    CHALLENGE_STALE = "challenge-stale"


@dataclass(frozen=True, slots=True)
class SignalReview:
    status: SignalStatus
    reasons: tuple[SignalReason, ...]
    scope: Scope
    checked_at: datetime
    policy_sha256: str
    expected_policy_sha256: str
    report_sha256: str | None
    expected_report_sha256: str
    evidence_sha256: str | None
    expected_evidence_sha256: str | None
    failed_rules: tuple[RuleId, ...]
    unqualified_rules: tuple[RuleId, ...]

    @property
    def sha256(self):
        return _hash("synthetic-signal-review-v1", self)

    @property
    def actionable(self):
        return False

    @property
    def model_promoted(self):
        return False

    @property
    def recommended(self):
        return False


def review_signal(report: OpportunityReport | None, policy: SignalPolicy,
                  evidence: SignalEvidence | None, *, expected_scope: Scope,
                  expected_policy_sha256: str, expected_report_sha256: str,
                  expected_evidence_sha256: str | None, now: datetime) -> SignalReview:
    if type(policy) is not SignalPolicy or type(expected_scope) is not Scope:
        raise TypeError("Typed policy and independent scope required")
    if report is not None and type(report) is not OpportunityReport:
        raise TypeError("Typed synthetic opportunity report required")
    if evidence is not None and type(evidence) is not SignalEvidence:
        raise TypeError("Typed independent signal evidence required")
    for digest in (expected_policy_sha256, expected_report_sha256):
        _digest(digest)
    if expected_evidence_sha256 is not None:
        _digest(expected_evidence_sha256)
    checked = utc_time(now)
    reasons = []
    report_hash = evidence_hash = None
    failed = unresolved = ()

    def finish(status):
        return SignalReview(status, tuple(dict.fromkeys(reasons)), expected_scope, checked,
            policy.sha256, expected_policy_sha256, report_hash, expected_report_sha256,
            evidence_hash, expected_evidence_sha256, failed, unresolved)

    if policy.scope != expected_scope:
        reasons.append(SignalReason.SCOPE_MISMATCH)
    if not hmac.compare_digest(policy.sha256, expected_policy_sha256):
        reasons.append(SignalReason.POLICY_PIN_MISMATCH)
    if report is not None:
        try:
            report = replace(report, rule_report=replace(report.rule_report,
                receipts=tuple(replace(row) for row in report.rule_report.receipts)))
            report_hash = report.sha256
        except (TypeError, ValueError):
            reasons.append(SignalReason.REPORT_PREIMAGE_INVALID)
        else:
            if report.scope != expected_scope:
                reasons.append(SignalReason.SCOPE_MISMATCH)
            if not verify_opportunity_report(report, expected_report_sha256=expected_report_sha256):
                reasons.append(SignalReason.REPORT_PIN_MISMATCH)
    if evidence is not None:
        evidence_hash = evidence.sha256
        if (expected_evidence_sha256 is None or
                not hmac.compare_digest(evidence_hash, expected_evidence_sha256)
                or evidence.report_sha256 != expected_report_sha256):
            reasons.append(SignalReason.EVIDENCE_PIN_MISMATCH)
        if evidence.scope != expected_scope:
            reasons.append(SignalReason.SCOPE_MISMATCH)
    if reasons:
        return finish(SignalStatus.INVALID)
    if report is None:
        reasons.append(SignalReason.REPORT_MISSING)
        return finish(SignalStatus.UNQUALIFIED)
    failed = report.failed_rules
    unresolved = report.missing_rules
    if failed:
        reasons.append(SignalReason.RULES_FAILED)
    if unresolved:
        reasons.append(SignalReason.RULES_UNQUALIFIED)
    if not all(_fresh(stamp, checked, policy.max_report_age_seconds)
               for stamp in (report.cutoff, report.rule_report.checked_at,
                             report.strategy.decision_at, report.depth.cutoff)):
        reasons.append(SignalReason.STALE_COMPONENT)
    if not _fresh(report.uncertainty.evaluated_at, checked, policy.max_calibration_age_seconds):
        reasons.append(SignalReason.STALE_COMPONENT)
    if report.strategy.status is not StrategyStatus.ENTRY_HYPOTHESIS or report.strategy.entry is not True:
        reasons.append(SignalReason.STRATEGY_UNQUALIFIED)
    if report.depth.status is not DepthStatus.FULL:
        reasons.append(SignalReason.DEPTH_UNQUALIFIED)
    expectancy = report.rule_report.receipt(RuleId.PR13)
    expected_net = {metric.name: metric.value for metric in expectancy.metrics}.get("expected_net_aud")
    if expectancy.status is not RuleStatus.PASS or expected_net is None or expected_net <= 0:
        reasons.append(SignalReason.EXPECTANCY_UNQUALIFIED)
    if evidence is None:
        reasons.append(SignalReason.EVIDENCE_MISSING)
        return finish(SignalStatus.REJECTED if failed else SignalStatus.UNQUALIFIED)

    invalid = []
    try:
        if not _exact_reproduction(evidence.rule_inputs.reproduce(), report.rule_report):
            invalid.append(SignalReason.RULE_PREIMAGE_MISMATCH)
    except (ValueError, TypeError):
        invalid.append(SignalReason.RULE_PREIMAGE_MISMATCH)
    try:
        strategy = evaluate_strategy(evidence.strategy_spec, evidence.strategy_frame,
            expected_spec_sha256=report.pins.strategy_sha256,
            expected_frame_sha256=report.pins.strategy_frame_sha256,
            decision_at=report.strategy.decision_at, holding_since=report.strategy.holding_since)
        if not _exact_reproduction(strategy, report.strategy):
            invalid.append(SignalReason.STRATEGY_PREIMAGE_MISMATCH)
    except (ValueError, TypeError):
        invalid.append(SignalReason.STRATEGY_PREIMAGE_MISMATCH)
    calibration = None
    try:
        calibration, interval = evidence.calibration.reproduce(report)
        if not _exact_reproduction(calibration, evidence.calibration.receipt):
            invalid.append(SignalReason.CALIBRATION_PREIMAGE_MISMATCH)
        if not _exact_reproduction(interval, report.uncertainty):
            invalid.append(SignalReason.UNCERTAINTY_PREIMAGE_MISMATCH)
    except (ValueError, TypeError):
        invalid.append(SignalReason.CALIBRATION_PREIMAGE_MISMATCH)
    try:
        if not _exact_reproduction(evidence.depth.reproduce(report.depth.cutoff), report.depth):
            invalid.append(SignalReason.DEPTH_PREIMAGE_MISMATCH)
    except (ValueError, TypeError):
        invalid.append(SignalReason.DEPTH_PREIMAGE_MISMATCH)

    request = evidence.rule_inputs.request
    spec = evidence.strategy_spec
    plan = evidence.depth.plan
    if (request.scope != expected_scope or request.proposal.scope != expected_scope
            or spec.scope != expected_scope
            or (evidence.strategy_frame is not None and evidence.strategy_frame.scope != expected_scope)
            or request.venue != spec.venue or request.venue != plan.instrument.venue
            or request.proposal.symbol != f"{spec.base}/{spec.quote}"
            or request.proposal.symbol != plan.instrument.symbol
            or request.proposal.quantity != plan.target_base
            or spec.dataset_sha256 != evidence.calibration.dataset.sha256):
        reasons.append(SignalReason.CROSS_EVIDENCE_SCOPE_MISMATCH)
    probability = evidence.rule_inputs.probability
    if calibration is not None:
        support = (calibration.validation, calibration.holdout)
        bootstrap = (report.uncertainty.validation, report.uncertainty.holdout)
        if (calibration.split_status is not ValidationStatus.COMPLETE
                or report.uncertainty.split_status is not ValidationStatus.COMPLETE
                or calibration.training.filled < policy.min_filled
                or report.uncertainty.training.effective_support_proxy < policy.min_effective_support
                or any(metric.status is not MetricStatus.COMPLETE or metric.counts.filled < policy.min_filled
                       for metric in support)
                or any(interval.status is not BootstrapStatus.COMPLETE
                       or interval.support.effective_support_proxy < policy.min_effective_support
                       or interval.completed_resamples < policy.min_resamples
                       or interval.zero_fill_resamples != 0
                       for interval in bootstrap)):
            reasons.append(SignalReason.CALIBRATION_SUPPORT)
        if any(metric.brier_score is None or metric.log_loss is None
               or metric.brier_score > policy.max_brier_score
               or metric.log_loss > policy.max_log_loss for metric in support):
            reasons.append(SignalReason.CALIBRATION_ERROR_LIMIT)
        if (not _fresh(calibration.evaluated_at, checked, policy.max_calibration_age_seconds)
                or calibration.evaluated_at > report.cutoff):
            reasons.append(SignalReason.STALE_COMPONENT)
        if probability is None:
            reasons.append(SignalReason.PROBABILITY_UNQUALIFIED)
        elif (probability.scope != expected_scope or probability.proposal_sha256 != request.proposal_sha256
                or probability.calibration_sha256 != calibration.provenance_sha256
                or probability.point_estimate != calibration.training_probability
                or probability.sha256 not in report.rule_report.receipt(RuleId.PR33).evidence_sha256
                or not calibration.evaluated_at <= probability.observed_at <= report.rule_report.checked_at
                or report.uncertainty.evaluated_at > probability.observed_at):
            reasons.append(SignalReason.PROBABILITY_BINDING_MISMATCH)
        elif (probability.status is not EvidenceStatus.VERIFIED
                or probability.lower_bound < request.mandate.min_win_probability
                or any(interval.one_sided_lower is None or probability.lower_bound > interval.one_sided_lower
                       for interval in bootstrap)):
            reasons.append(SignalReason.PROBABILITY_UNQUALIFIED)
    risks = {risk.risk_id: risk for risk in report.contrarian_risks}
    challenges = {row.risk_id: row for row in evidence.challenges}
    if set(risks) - set(challenges):
        reasons.append(SignalReason.CHALLENGE_MISSING)
    if set(challenges) - set(risks) or any(row.risk_evidence_sha256 != risks[name].evidence_sha256
            for name, row in challenges.items() if name in risks):
        reasons.append(SignalReason.CHALLENGE_MISMATCH)
    if any(row.status is not ChallengeStatus.REVIEWED_SYNTHETIC for row in challenges.values()):
        reasons.append(SignalReason.CHALLENGE_UNRESOLVED)
    if any(not report.cutoff <= row.observed_at <= checked
           or not _fresh(row.observed_at, checked, policy.max_report_age_seconds)
           for row in challenges.values()):
        reasons.append(SignalReason.CHALLENGE_STALE)
    reasons.extend(invalid)
    if invalid:
        return finish(SignalStatus.INVALID)
    if failed or any(row.status is ChallengeStatus.ADVERSE for row in challenges.values()):
        return finish(SignalStatus.REJECTED)
    return finish(SignalStatus.UNQUALIFIED if reasons else SignalStatus.REVIEWED_SYNTHETIC)

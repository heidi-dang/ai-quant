"""Pure synthetic matched-protocol feasibility and Pareto analysis.

No model execution, training, strategy recommendation, promotion, order action,
or market access occurs. Typed caller-provided risk and uncertainty receipts
are content-bound but not independently authenticated statistical or mandate
authority. The worst observed net loss is a bounded sample proxy, not a
guarantee about future tails. Every result remains non-actionable.
"""

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_CANDIDATES = 64
_MAX_SAMPLES = 512


def _identity(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded synthetic identity required")


def _digest(value):
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _count(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Explicit bounded support count required")


def _signed(value):
    if type(value) is not Decimal:
        raise TypeError("Exact Decimal outcome required")
    if value.is_zero() and value.is_signed():
        raise ValueError("Ambiguous signed zero")
    validate_decimal(value.copy_abs())


def _wire(value):
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if isinstance(value, Enum):
        return value.value
    if type(value) is Decimal:
        return format(value, "f")
    if type(value) is Fraction:
        return [str(value.numerator), str(value.denominator)]
    if type(value) is tuple:
        return [_wire(item) for item in value]
    if is_dataclass(value):
        return {field.name: _wire(getattr(value, field.name)) for field in fields(value)}
    return value


def _hash(kind, evidence):
    return canonical_hash({"kind": kind, "schema_version": 1, "evidence": _wire(evidence)})


@dataclass(frozen=True, slots=True)
class CandidateSpec:
    candidate_id: str
    strategy_sha256: str

    def __post_init__(self):
        _identity(self.candidate_id)
        _digest(self.strategy_sha256)


@dataclass(frozen=True, slots=True)
class OptimizationPlan:
    scope: Scope
    dataset_sha256: str
    split_sha256: str
    protocol_sha256: str
    cost_policy_sha256: str
    risk_policy_sha256: str
    uncertainty_method_sha256: str
    sample_ids: tuple[str, ...]
    candidates: tuple[CandidateSpec, ...]
    registered_at: datetime
    min_filled: int
    min_effective_support: int
    min_lower_expectancy_aud: Decimal
    max_mean_cost_aud: Decimal
    max_worst_loss_aud: Decimal
    max_planned_risk_aud: Decimal
    max_notional_aud: Decimal

    def __post_init__(self):
        if (type(self.scope) is not Scope or self.scope.environment is not Environment.HISTORICAL
                or not self.scope.sleeve.startswith("fixture-") or self.scope.sleeve == "fixture-"):
            raise ValueError("Explicit historical synthetic fixture scope required")
        for digest in (self.dataset_sha256, self.split_sha256, self.protocol_sha256,
                       self.cost_policy_sha256, self.risk_policy_sha256,
                       self.uncertainty_method_sha256):
            _digest(digest)
        if type(self.sample_ids) is not tuple or not 1 <= len(self.sample_ids) <= _MAX_SAMPLES:
            raise ValueError("Nonempty bounded ordered samples required")
        for identity in self.sample_ids:
            _identity(identity)
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("Duplicate matched sample identity")
        if (type(self.candidates) is not tuple or not 1 <= len(self.candidates) <= _MAX_CANDIDATES
                or any(type(spec) is not CandidateSpec for spec in self.candidates)):
            raise ValueError("Nonempty bounded immutable candidate declaration required")
        if len({spec.candidate_id for spec in self.candidates}) != len(self.candidates):
            raise ValueError("Duplicate declared candidate")
        if len({spec.strategy_sha256 for spec in self.candidates}) != len(self.candidates):
            raise ValueError("Duplicate declared strategy evidence")
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))
        _count(self.min_filled, 1, len(self.sample_ids))
        _count(self.min_effective_support, 1, len(self.sample_ids))
        validate_decimal(self.min_lower_expectancy_aud, positive=True)
        for ceiling in (self.max_mean_cost_aud, self.max_worst_loss_aud,
                        self.max_planned_risk_aud, self.max_notional_aud):
            validate_decimal(ceiling)

    @property
    def sha256(self):
        return _hash("synthetic-optimization-plan-v1", self)


@dataclass(frozen=True, slots=True)
class SampleOutcome:
    sample_id: str
    filled: bool
    gross_pnl_aud: Decimal
    cost_aud: Decimal
    planned_risk_aud: Decimal
    notional_aud: Decimal

    def __post_init__(self):
        _identity(self.sample_id)
        if type(self.filled) is not bool:
            raise TypeError("Explicit fill evidence required")
        _signed(self.gross_pnl_aud)
        for value in (self.cost_aud, self.planned_risk_aud, self.notional_aud):
            validate_decimal(value)
        if not self.filled and self.gross_pnl_aud != 0:
            raise ValueError("An unfilled synthetic observation cannot realize gross P&L")
        if self.filled and self.notional_aud == 0:
            raise ValueError("A filled synthetic observation requires positive notional")


@dataclass(frozen=True, slots=True)
class CandidateSamples:
    candidate_id: str
    strategy_sha256: str
    plan_sha256: str
    outcomes: tuple[SampleOutcome, ...]
    observed_at: datetime
    source_sha256: str

    def __post_init__(self):
        _identity(self.candidate_id)
        for digest in (self.strategy_sha256, self.plan_sha256, self.source_sha256):
            _digest(digest)
        if (type(self.outcomes) is not tuple or not 1 <= len(self.outcomes) <= _MAX_SAMPLES
                or any(type(row) is not SampleOutcome for row in self.outcomes)):
            raise ValueError("Bounded immutable synthetic sample outcomes required")
        if len({row.sample_id for row in self.outcomes}) != len(self.outcomes):
            raise ValueError("Duplicate outcome identity")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))

    @property
    def sha256(self):
        return _hash("synthetic-optimization-samples-v1", self)


class RiskStatus(Enum):
    SUPPORTED = "independent-risk-evidence-supported"
    DENIED = "independent-risk-evidence-denied"
    UNKNOWN = "independent-risk-evidence-unknown"


@dataclass(frozen=True, slots=True)
class RiskEvidence:
    samples_sha256: str
    risk_policy_sha256: str
    status: RiskStatus
    source_sha256: str
    observed_at: datetime

    def __post_init__(self):
        for digest in (self.samples_sha256, self.risk_policy_sha256, self.source_sha256):
            _digest(digest)
        if type(self.status) is not RiskStatus:
            raise TypeError("Explicit independent risk evidence status required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))


@dataclass(frozen=True, slots=True)
class UncertaintyEvidence:
    samples_sha256: str
    method_sha256: str
    effective_support: int
    lower_net_expectancy_aud: Decimal
    source_sha256: str
    observed_at: datetime

    def __post_init__(self):
        for digest in (self.samples_sha256, self.method_sha256, self.source_sha256):
            _digest(digest)
        _count(self.effective_support, 0, _MAX_SAMPLES)
        _signed(self.lower_net_expectancy_aud)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))


@dataclass(frozen=True, slots=True)
class CandidateEvidence:
    samples: CandidateSamples
    risk: RiskEvidence
    uncertainty: UncertaintyEvidence | None

    def __post_init__(self):
        if type(self.samples) is not CandidateSamples or type(self.risk) is not RiskEvidence:
            raise TypeError("Explicit matched samples and independent risk evidence required")
        if self.uncertainty is not None and type(self.uncertainty) is not UncertaintyEvidence:
            raise TypeError("Explicit typed uncertainty evidence or abstention required")

    @property
    def sha256(self):
        return _hash("synthetic-optimization-candidate-v1", self)


class OptimizationStatus(Enum):
    FEASIBLE = "feasible-synthetic-research-only"
    INFEASIBLE = "infeasible"
    ABSTAIN = "abstain"


class OptimizationReason(Enum):
    NONPOSITIVE_EXPECTANCY = "nonpositive-net-expectancy"
    COST_LIMIT = "mean-cost-limit"
    TAIL_LIMIT = "worst-observed-net-loss-limit"
    PLANNED_RISK_LIMIT = "peak-planned-risk-limit"
    NOTIONAL_LIMIT = "peak-notional-limit"
    RISK_DENIED = "independent-risk-denial"
    RISK_UNCERTAIN = "independent-risk-unknown"
    INSUFFICIENT_FILLED_SUPPORT = "insufficient-filled-support"
    INSUFFICIENT_EFFECTIVE_SUPPORT = "insufficient-effective-support"
    UNCERTAINTY_UNAVAILABLE = "uncertainty-unavailable"
    LOWER_EXPECTANCY_LIMIT = "lower-net-expectancy-insufficient"
    INCONSISTENT_UNCERTAINTY = "inconsistent-uncertainty"


@dataclass(frozen=True, slots=True)
class Assessment:
    candidate_id: str
    evidence_sha256: str
    status: OptimizationStatus
    reasons: tuple[OptimizationReason, ...]
    samples: int
    filled: int
    conditional_win_rate: Fraction | None
    gross_expectancy_aud: Fraction
    net_expectancy_aud: Fraction
    mean_cost_aud: Fraction
    worst_loss_aud: Fraction
    peak_planned_risk_aud: Fraction
    peak_notional_aud: Fraction
    lower_net_expectancy_aud: Fraction | None

    def _objectives(self):
        # All oriented toward maximization. Win rate and gross return are
        # deliberately descriptive only, never optimization objectives.
        if self.status is not OptimizationStatus.FEASIBLE or self.lower_net_expectancy_aud is None:
            raise ValueError("Only feasible, bounded research evidence has objectives")
        return (self.lower_net_expectancy_aud, self.net_expectancy_aud,
                -self.mean_cost_aud, -self.worst_loss_aud,
                -self.peak_planned_risk_aud, -self.peak_notional_aud)


@dataclass(frozen=True, slots=True)
class OptimizationReceipt:
    plan_sha256: str
    checked_at: datetime
    assessments: tuple[Assessment, ...]
    fronts: tuple[tuple[str, ...], ...]

    @property
    def sha256(self):
        return _hash("synthetic-feasible-pareto-v1", self)

    @property
    def actionable(self):
        return False

    @property
    def model_promoted(self):
        return False


def _assessment(plan, evidence):
    outcomes = evidence.samples.outcomes
    count = len(outcomes)
    filled = sum(row.filled for row in outcomes)
    gross = tuple(Fraction(row.gross_pnl_aud) for row in outcomes)
    costs = tuple(Fraction(row.cost_aud) for row in outcomes)
    net = tuple(g - c for g, c in zip(gross, costs, strict=True))
    win_count = sum(row.filled and result > 0 for row, result in zip(outcomes, net, strict=True))
    gross_mean, net_mean, mean_cost = sum(gross) / count, sum(net) / count, sum(costs) / count
    worst = max(Fraction(0), -min(net))
    peak_risk = max(Fraction(row.planned_risk_aud) for row in outcomes)
    peak_notional = max(Fraction(row.notional_aud) for row in outcomes)
    hard = tuple(reason for violated, reason in (
        (net_mean <= 0, OptimizationReason.NONPOSITIVE_EXPECTANCY),
        (mean_cost > Fraction(plan.max_mean_cost_aud), OptimizationReason.COST_LIMIT),
        (worst > Fraction(plan.max_worst_loss_aud), OptimizationReason.TAIL_LIMIT),
        (peak_risk > Fraction(plan.max_planned_risk_aud), OptimizationReason.PLANNED_RISK_LIMIT),
        (peak_notional > Fraction(plan.max_notional_aud), OptimizationReason.NOTIONAL_LIMIT),
        (evidence.risk.status is RiskStatus.DENIED, OptimizationReason.RISK_DENIED),
    ) if violated)
    unknown = []
    if filled < plan.min_filled:
        unknown.append(OptimizationReason.INSUFFICIENT_FILLED_SUPPORT)
    if evidence.risk.status is RiskStatus.UNKNOWN:
        unknown.append(OptimizationReason.RISK_UNCERTAIN)
    uncertainty = evidence.uncertainty
    lower = None
    if uncertainty is None:
        unknown.append(OptimizationReason.UNCERTAINTY_UNAVAILABLE)
    else:
        lower = Fraction(uncertainty.lower_net_expectancy_aud)
        if uncertainty.effective_support > count or lower > net_mean:
            unknown.append(OptimizationReason.INCONSISTENT_UNCERTAINTY)
        if uncertainty.effective_support < plan.min_effective_support:
            unknown.append(OptimizationReason.INSUFFICIENT_EFFECTIVE_SUPPORT)
        if lower < Fraction(plan.min_lower_expectancy_aud):
            unknown.append(OptimizationReason.LOWER_EXPECTANCY_LIMIT)
    status = (OptimizationStatus.INFEASIBLE if hard else OptimizationStatus.ABSTAIN
              if unknown else OptimizationStatus.FEASIBLE)
    return Assessment(evidence.samples.candidate_id, evidence.sha256, status,
                      hard + tuple(unknown), count, filled, Fraction(win_count, filled) if filled else None,
                      gross_mean, net_mean, mean_cost, worst, peak_risk, peak_notional, lower)


def _fronts(assessments):
    """Feasible-only exact nondominated sorting; equal vectors share a front."""
    remaining = {row.candidate_id: row._objectives() for row in assessments
                 if row.status is OptimizationStatus.FEASIBLE}
    result = []
    while remaining:
        front = tuple(sorted(name for name, vector in remaining.items()
                             if not any(other != name
                                        and all(a >= b for a, b in zip(values, vector, strict=True))
                                        and values != vector
                                        for other, values in remaining.items())))
        if not front:
            raise RuntimeError("Pareto sorting invariant failed")
        result.append(front)
        for name in front:
            del remaining[name]
    return tuple(result)


def optimize(plan: OptimizationPlan, candidates: tuple[CandidateEvidence, ...], *,
             expected_plan_sha256: str, expected_candidate_digests: tuple[tuple[str, str], ...],
             now: datetime) -> OptimizationReceipt:
    """Require the declared universe, matched pins and causal cutoffs; never select a winner."""
    if type(plan) is not OptimizationPlan:
        raise TypeError("Validated synthetic optimization plan required")
    _digest(expected_plan_sha256)
    if not hmac.compare_digest(expected_plan_sha256, plan.sha256):
        raise ValueError("Optimization plan pin mismatch")
    checked = utc_time(now)
    if checked <= plan.registered_at:
        raise ValueError("Evaluation must follow plan registration")
    if (type(candidates) is not tuple or len(candidates) != len(plan.candidates)
            or any(type(item) is not CandidateEvidence for item in candidates)):
        raise ValueError("Exact complete declared candidate evidence required")
    if type(expected_candidate_digests) is not tuple or len(expected_candidate_digests) != len(candidates):
        raise ValueError("Explicit candidate evidence pins required")
    pins = {}
    for entry in expected_candidate_digests:
        if type(entry) is not tuple or len(entry) != 2:
            raise ValueError("Candidate pin must bind identity and SHA-256")
        name, digest = entry
        _identity(name)
        _digest(digest)
        if name in pins:
            raise ValueError("Duplicate candidate pin")
        pins[name] = digest
    specs = {spec.candidate_id: spec.strategy_sha256 for spec in plan.candidates}
    if set(pins) != set(specs) or {item.samples.candidate_id for item in candidates} != set(specs):
        raise ValueError("Candidate universe differs from predeclared plan")
    assessments = []
    for item in sorted(candidates, key=lambda evidence: evidence.samples.candidate_id):
        sample = item.samples
        if (not hmac.compare_digest(pins[sample.candidate_id], item.sha256)
                or sample.strategy_sha256 != specs[sample.candidate_id]
                or sample.plan_sha256 != plan.sha256
                or tuple(row.sample_id for row in sample.outcomes) != plan.sample_ids
                or not plan.registered_at < sample.observed_at <= checked):
            raise ValueError("Mismatched candidate pin, protocol, sample order or causal cutoff")
        if (item.risk.samples_sha256 != sample.sha256
                or item.risk.risk_policy_sha256 != plan.risk_policy_sha256
                or not sample.observed_at <= item.risk.observed_at <= checked):
            raise ValueError("Independent risk evidence does not match candidate/policy/cutoff")
        if item.uncertainty is not None and (
                item.uncertainty.samples_sha256 != sample.sha256
                or item.uncertainty.method_sha256 != plan.uncertainty_method_sha256
                or not sample.observed_at <= item.uncertainty.observed_at <= checked):
            raise ValueError("Uncertainty evidence does not match candidate/method/cutoff")
        assessments.append(_assessment(plan, item))
    results = tuple(assessments)
    return OptimizationReceipt(plan.sha256, checked, results, _fronts(results))

"""Immutable synthetic feature, outcome, score and cost drift evidence.

Exact arithmetic on declared fixture windows is not a claim about actual
markets or statistical independence. The caller must authenticate current
scope/rights, model, source observations, frozen reference and clock. Delayed
labels are not losses. Severe measured drift suspends this research evidence;
no assessment promotes a model, retrains it or confers financial authority.
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.market_data import SyntheticStream
from ai_quant.research_model_registry import ModelRegistryError, rights_binding_digest
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, evaluate_source_rights,
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_FEATURES = 32
_MAX_EDGES = 32
_MAX_ROWS = 4096
_PURPOSES = (DataPurpose.INTERNAL_RESEARCH, DataPurpose.TRAINING)


class DriftStatus(Enum):
    CLEAR = "synthetic-monitor-clear"
    ABSTAIN = "abstain"
    SUSPENDED = "suspended-research-readiness"


class DriftReason(Enum):
    PIN_MISMATCH = "immutable-evidence-pin-mismatch"
    CONTEXT_MISMATCH = "scope-model-window-or-feature-mismatch"
    STALE_EVIDENCE = "stale-or-future-evidence"
    RIGHTS_UNAVAILABLE = "rights-unavailable"
    FEATURE_SUPPORT = "insufficient-feature-support"
    LABEL_SUPPORT = "insufficient-mature-label-support"
    COST_SUPPORT = "insufficient-known-cost-support"
    FEATURE_SHIFT = "feature-total-variation-exceeded"
    FEATURE_MISSINGNESS = "feature-missingness-exceeded"
    OUTCOME_SHIFT = "outcome-rate-shift-exceeded"
    BRIER_DETERIORATION = "brier-deterioration-exceeded"
    BASELINE_DETERIORATION = "fixed-prior-baseline-deterioration"
    CALIBRATION_BIAS = "calibration-bias-exceeded"
    COST_DETERIORATION = "mean-cost-increase-exceeded"


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit observation or feature identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _scope(scope: Scope, stream: SyntheticStream) -> None:
    if (type(scope) is not Scope or scope.environment is not Environment.HISTORICAL
            or type(stream) is not SyntheticStream):
        raise ValueError("Explicit historical synthetic research scope required")


def _signed(value: Decimal) -> None:
    if type(value) is not Decimal:
        raise TypeError("Exact feature Decimal required")
    if value.is_zero() and value.is_signed():
        raise ValueError("Ambiguous signed zero")
    validate_decimal(value.copy_abs())


def _unit(value: Decimal) -> None:
    validate_decimal(value)
    if value > 1:
        raise ValueError("Probability or proportion outside [0, 1]")


def _number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _ratio(value: Fraction | None) -> list[str] | None:
    return None if value is None else [str(value.numerator), str(value.denominator)]


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _stream_wire(stream: SyntheticStream) -> list[str]:
    return [stream.dataset_id, stream.venue, stream.instrument]


@dataclass(frozen=True, slots=True)
class FeatureControl:
    """Predeclared numeric bin edges and maximum shift/missing proportions.

    Bins are left-closed at an edge (an exact value on an edge enters the
    upper bin), with unbounded end bins and a distinct missing-value bucket.
    """

    feature_id: str
    edges: tuple[Decimal, ...]
    max_total_variation: Decimal
    max_missing_rate: Decimal

    def __post_init__(self) -> None:
        _identity(self.feature_id)
        if type(self.edges) is not tuple or not 1 <= len(self.edges) <= _MAX_EDGES:
            raise ValueError("Bounded immutable feature edges required")
        for edge in self.edges:
            _signed(edge)
        if any(right <= left for left, right in zip(self.edges, self.edges[1:])):
            raise ValueError("Feature edges must strictly increase")
        _unit(self.max_total_variation)
        _unit(self.max_missing_rate)


@dataclass(frozen=True, slots=True)
class DriftObservation:
    """One scheduled prediction and optional mature terminal synthetic label."""

    sample_id: str
    decision_at: datetime
    feature_observed_at: datetime
    features: tuple[Decimal | None, ...]
    probability: Decimal
    label_due_at: datetime
    outcome: bool | None
    outcome_observed_at: datetime | None
    cost_aud: Decimal | None

    def __post_init__(self) -> None:
        _identity(self.sample_id)
        decision, observed, due = (utc_time(value) for value in
                                  (self.decision_at, self.feature_observed_at, self.label_due_at))
        if observed > decision or due <= decision:
            raise ValueError("Feature availability or label horizon is not causal")
        object.__setattr__(self, "decision_at", decision)
        object.__setattr__(self, "feature_observed_at", observed)
        object.__setattr__(self, "label_due_at", due)
        if type(self.features) is not tuple or not 0 < len(self.features) <= _MAX_FEATURES:
            raise ValueError("Bounded immutable feature values required")
        for value in self.features:
            if value is not None:
                _signed(value)
        _unit(self.probability)
        if self.outcome is None:
            if self.outcome_observed_at is not None or self.cost_aud is not None:
                raise ValueError("Pending outcome must not invent terminal observations or cost")
        else:
            if type(self.outcome) is not bool or self.outcome_observed_at is None:
                raise TypeError("Explicit binary outcome and maturity time required")
            matured = utc_time(self.outcome_observed_at)
            if matured < due:
                raise ValueError("Outcome observation precedes declared maturity")
            object.__setattr__(self, "outcome_observed_at", matured)
            if self.cost_aud is not None:
                validate_decimal(self.cost_aud)


@dataclass(frozen=True, slots=True)
class DriftWindow:
    """Complete caller-asserted synthetic observations within one decision range."""

    scope: Scope
    stream: SyntheticStream
    model_sha256: str
    feature_schema_sha256: str
    dataset_sha256: str
    start: datetime
    end: datetime
    cutoff: datetime
    observations: tuple[DriftObservation, ...]

    def __post_init__(self) -> None:
        _scope(self.scope, self.stream)
        for digest in (self.model_sha256, self.feature_schema_sha256, self.dataset_sha256):
            _digest(digest)
        start, end, cutoff = (utc_time(value) for value in (self.start, self.end, self.cutoff))
        if not start < end <= cutoff:
            raise ValueError("Explicit completed decision window required")
        for field, value in (("start",start),("end",end),("cutoff",cutoff)):
            object.__setattr__(self, field, value)
        if (type(self.observations) is not tuple or not 0 < len(self.observations) <= _MAX_ROWS
                or any(type(row) is not DriftObservation for row in self.observations)):
            raise ValueError("Bounded nonempty immutable drift observations required")
        ids = set()
        previous = None
        width = len(self.observations[0].features)
        for row in self.observations:
            if (row.sample_id in ids or not start <= row.decision_at < end
                    or previous is not None and row.decision_at <= previous
                    or len(row.features) != width
                    or row.outcome_observed_at is not None and row.outcome_observed_at > cutoff):
                raise ValueError("Invalid window identity, chronology, width or future outcome")
            ids.add(row.sample_id)
            previous = row.decision_at

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind":"synthetic-drift-window-v1", "scope":_scope_wire(self.scope),
            "stream":_stream_wire(self.stream), "model_sha256":self.model_sha256,
            "feature_schema_sha256":self.feature_schema_sha256, "dataset_sha256":self.dataset_sha256,
            "start":self.start, "end":self.end, "cutoff":self.cutoff,
            "observations":[[row.sample_id,row.decision_at,row.feature_observed_at,
                [_number(value) for value in row.features],_number(row.probability),
                row.label_due_at,row.outcome,row.outcome_observed_at,_number(row.cost_aud)]
                for row in self.observations]})


@dataclass(frozen=True, slots=True)
class DriftPlan:
    """Frozen reference identity, current decision interval and exact controls."""

    scope: Scope
    stream: SyntheticStream
    model_sha256: str
    feature_schema_sha256: str
    reference_sha256: str
    features: tuple[FeatureControl, ...]
    rights_requests: tuple[RightsRequest, ...]
    rights_sha256: str
    registered_at: datetime
    current_start: datetime
    current_end: datetime
    max_observation_age: timedelta
    min_feature_support: int
    min_mature_support: int
    max_pending_rate: Decimal
    max_brier_increase: Decimal
    max_baseline_disadvantage: Decimal
    max_calibration_bias: Decimal
    max_outcome_shift: Decimal
    max_mean_cost_increase_aud: Decimal

    def __post_init__(self) -> None:
        _scope(self.scope,self.stream)
        for digest in (self.model_sha256,self.feature_schema_sha256,
                       self.reference_sha256,self.rights_sha256):
            _digest(digest)
        if (type(self.features) is not tuple or not 0 < len(self.features) <= _MAX_FEATURES
                or any(type(control) is not FeatureControl for control in self.features)):
            raise ValueError("Explicit immutable feature controls required")
        if len({control.feature_id for control in self.features}) != len(self.features):
            raise ValueError("Duplicate feature control identity")
        if (type(self.rights_requests) is not tuple or len(self.rights_requests) != 2
                or any(type(request) is not RightsRequest for request in self.rights_requests)
                or tuple(request.purpose for request in self.rights_requests) != _PURPOSES
                or self.rights_requests[0].scope != self.rights_requests[1].scope):
            raise ValueError("Exact ordered research and training rights required")
        rights_scope = self.rights_requests[0].scope
        if (rights_scope.origin is not SourceOrigin.SYNTHETIC or rights_scope.product is not MarketProduct.SPOT
                or rights_scope.source_id != "fixture-"+self.stream.dataset_id
                or rights_scope.venue_entity != "fixture-"+self.stream.venue):
            raise ValueError("Rights scope differs from declared synthetic stream")
        registered,start,end = (utc_time(value) for value in
                                 (self.registered_at,self.current_start,self.current_end))
        if not registered < start < end:
            raise ValueError("Drift plan must precede the current observation interval")
        for field,value in (("registered_at",registered),("current_start",start),("current_end",end)):
            object.__setattr__(self,field,value)
        if (type(self.max_observation_age) is not timedelta
                or not timedelta(0) < self.max_observation_age <= timedelta(days=7)):
            raise ValueError("Explicit bounded monitoring freshness required")
        for support in (self.min_feature_support,self.min_mature_support):
            if type(support) is not int or not 1 <= support <= _MAX_ROWS:
                raise ValueError("Positive bounded monitoring support required")
        for value in (self.max_pending_rate,self.max_brier_increase,self.max_baseline_disadvantage,
                      self.max_calibration_bias,self.max_outcome_shift):
            _unit(value)
        validate_decimal(self.max_mean_cost_increase_aud)

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind":"synthetic-drift-plan-v1", "scope":_scope_wire(self.scope),
            "stream":_stream_wire(self.stream),"model_sha256":self.model_sha256,
            "feature_schema_sha256":self.feature_schema_sha256,"reference_sha256":self.reference_sha256,
            "features":[[control.feature_id,[_number(edge) for edge in control.edges],
                         control.max_total_variation,control.max_missing_rate] for control in self.features],
            "rights_requests":[[request.scope.to_dict(),request.purpose.value,request.terms_revision,
                                request.evidence_id,request.evidence_sha256] for request in self.rights_requests],
            "rights_sha256":self.rights_sha256,"registered_at":self.registered_at,
            "current_start":self.current_start,"current_end":self.current_end,
            "max_observation_age_us":self.max_observation_age//timedelta(microseconds=1),
            "min_feature_support":self.min_feature_support,"min_mature_support":self.min_mature_support,
            "max_pending_rate":self.max_pending_rate,"max_brier_increase":self.max_brier_increase,
            "max_baseline_disadvantage":self.max_baseline_disadvantage,
            "max_calibration_bias":self.max_calibration_bias,"max_outcome_shift":self.max_outcome_shift,
            "max_mean_cost_increase_aud":self.max_mean_cost_increase_aud})


def total_variation(first: tuple[int, ...], second: tuple[int, ...]) -> Fraction:
    """Exact discrete total-variation distance including the missing bucket."""
    if (type(first) is not tuple or type(second) is not tuple
            or not 1 <= len(first) == len(second) <= _MAX_EDGES+2
            or any(type(value) is not int or value < 0 or value > _MAX_ROWS for value in first+second)
            or not 0 < sum(first) <= _MAX_ROWS or not 0 < sum(second) <= _MAX_ROWS):
        raise ValueError("Invalid bounded histogram counts")
    return sum((abs(Fraction(a,sum(first))-Fraction(b,sum(second)))
                for a,b in zip(first,second,strict=True)),Fraction(0))/2


@dataclass(frozen=True, slots=True)
class FeatureDrift:
    feature_id: str
    reference_counts: tuple[int, ...]
    current_counts: tuple[int, ...]
    reference_missing_rate: Fraction
    current_missing_rate: Fraction
    total_variation: Fraction | None


@dataclass(frozen=True, slots=True)
class DriftAssessment:
    status: DriftStatus
    reasons: tuple[DriftReason, ...]
    features: tuple[FeatureDrift, ...]
    reference_mature_count: int
    current_mature_count: int
    reference_prior: Fraction | None
    reference_brier: Fraction | None
    current_brier: Fraction | None
    current_prior_brier: Fraction | None
    current_calibration_bias: Fraction | None
    outcome_shift: Fraction | None
    cost_increase_aud: Fraction | None
    checked_at: datetime
    evidence_sha256: str

    @property
    def promotion_suspended(self) -> bool:
        return self.status is DriftStatus.SUSPENDED

    @property
    def requalification_required(self) -> bool:
        return self.status is not DriftStatus.CLEAR

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False


def _histogram(window: DriftWindow, index: int, edges: tuple[Decimal, ...]) -> tuple[int, ...]:
    counts = [0]*(len(edges)+2)
    for row in window.observations:
        value = row.features[index]
        counts[-1 if value is None else bisect_right(edges,value)] += 1
    return tuple(counts)


def _brier(rows: tuple[DriftObservation, ...], prior: Fraction | None = None) -> Fraction:
    return sum(((Fraction(row.probability) if prior is None else prior)-int(row.outcome))**2
               for row in rows)/len(rows)


def _rights_current(plan: DriftPlan, records: tuple[RightsRecord, ...], now: datetime) -> bool:
    try:
        if rights_binding_digest(plan.rights_requests,records) != plan.rights_sha256:
            return False
        index = {(record.scope,record.purpose):record for record in records}
        return all(evaluate_source_rights(request,index[(request.scope,request.purpose)],
                                          checked_at=stamp).allowed
                   for request in plan.rights_requests for stamp in (plan.registered_at,now))
    except (ModelRegistryError,ValueError,TypeError):
        return False


def assess_drift(*, plan: DriftPlan, reference: DriftWindow, current: DriftWindow,
                 current_rights: tuple[RightsRecord, ...], expected_plan_sha256: str,
                 expected_current_sha256: str, now: datetime) -> DriftAssessment:
    """Compare pinned, disjoint synthetic windows using exact declared controls.

    Reference prior is fixed from mature reference outcomes; current baseline
    score uses that same prior, never a current/future fitted probability.
    Current incomplete labels are excluded, with support and pending gates.
    A clear result concerns this fixture only and cannot promote a model.
    """
    if type(plan) is not DriftPlan or type(reference) is not DriftWindow or type(current) is not DriftWindow:
        raise TypeError("Validated drift plan and windows required")
    _digest(expected_plan_sha256)
    _digest(expected_current_sha256)
    checked = utc_time(now)
    reasons = []
    feature_reports = []
    ref_rows = tuple(row for row in reference.observations if row.outcome is not None)
    cur_rows = tuple(row for row in current.observations if row.outcome is not None)
    prior = ref_brier = cur_brier = prior_brier = bias = outcome_shift = cost_increase = None

    def finish(status, *, include_counts=True):
        counts = (len(ref_rows),len(cur_rows)) if include_counts else (0,0)
        metrics = (prior,ref_brier,cur_brier,prior_brier,bias,outcome_shift,cost_increase)
        digest = canonical_hash({"kind":"synthetic-drift-assessment-v1","plan_sha256":plan.sha256,
            "reference_sha256":reference.sha256,"current_sha256":current.sha256,
            "expected_plan_sha256":expected_plan_sha256,"expected_current_sha256":expected_current_sha256,
            "checked_at":checked,"status":status.value,"reasons":[reason.value for reason in reasons],
            "features":[[item.feature_id,item.reference_counts,item.current_counts,
                         _ratio(item.reference_missing_rate),_ratio(item.current_missing_rate),
                         _ratio(item.total_variation)] for item in feature_reports],
            "mature_counts":counts,"metrics":[_ratio(value) for value in metrics]})
        return DriftAssessment(status,tuple(reasons),tuple(feature_reports),*counts,*metrics,checked,digest)

    if plan.sha256 != expected_plan_sha256 or reference.sha256 != plan.reference_sha256 or current.sha256 != expected_current_sha256:
        reasons.append(DriftReason.PIN_MISMATCH)
    wanted = (plan.scope,plan.stream,plan.model_sha256,plan.feature_schema_sha256)
    if (any((window.scope,window.stream,window.model_sha256,window.feature_schema_sha256) != wanted
            or any(len(row.features)!=len(plan.features) for row in window.observations)
            for window in (reference,current))
            or reference.cutoff >= plan.registered_at
            or (current.start,current.end)!=(plan.current_start,plan.current_end)
            or set(row.sample_id for row in reference.observations).intersection(
                row.sample_id for row in current.observations)):
        reasons.append(DriftReason.CONTEXT_MISMATCH)
    if not timedelta(0) <= checked-current.cutoff <= plan.max_observation_age:
        reasons.append(DriftReason.STALE_EVIDENCE)
    if not _rights_current(plan,current_rights,checked):
        reasons.append(DriftReason.RIGHTS_UNAVAILABLE)
    if reasons:
        return finish(DriftStatus.ABSTAIN,include_counts=False)

    severe = False
    for index,control in enumerate(plan.features):
        first,second = (_histogram(window,index,control.edges) for window in (reference,current))
        first_missing,second_missing=Fraction(first[-1],sum(first)),Fraction(second[-1],sum(second))
        supported = (sum(first[:-1]) >= plan.min_feature_support
                     and sum(second[:-1]) >= plan.min_feature_support
                     and first_missing <= Fraction(control.max_missing_rate))
        distance = total_variation(first,second) if supported else None
        if not supported and DriftReason.FEATURE_SUPPORT not in reasons:
            reasons.append(DriftReason.FEATURE_SUPPORT)
        if (sum(second)>=plan.min_feature_support and second_missing>Fraction(control.max_missing_rate)):
            severe = True
            if DriftReason.FEATURE_MISSINGNESS not in reasons:
                reasons.append(DriftReason.FEATURE_MISSINGNESS)
        if distance is not None and distance>Fraction(control.max_total_variation):
            severe=True
            if DriftReason.FEATURE_SHIFT not in reasons:
                reasons.append(DriftReason.FEATURE_SHIFT)
        feature_reports.append(FeatureDrift(control.feature_id,first,second,first_missing,
                                            second_missing,distance))

    supported = (min(len(ref_rows),len(cur_rows))>=plan.min_mature_support
                 and all(Fraction(len(window.observations)-len(mature),len(window.observations))
                         <=Fraction(plan.max_pending_rate) for window,mature in
                         ((reference,ref_rows),(current,cur_rows))))
    if not supported:
        reasons.append(DriftReason.LABEL_SUPPORT)
    else:
        prior=Fraction(sum(row.outcome for row in ref_rows),len(ref_rows))
        current_rate=Fraction(sum(row.outcome for row in cur_rows),len(cur_rows))
        ref_brier,cur_brier=_brier(ref_rows),_brier(cur_rows)
        prior_brier=_brier(cur_rows,prior)
        bias=abs(sum((Fraction(row.probability) for row in cur_rows),Fraction(0))/len(cur_rows)-current_rate)
        outcome_shift=abs(current_rate-prior)
        for breached,reason in (
            (cur_brier-ref_brier>Fraction(plan.max_brier_increase),DriftReason.BRIER_DETERIORATION),
            (cur_brier-prior_brier>Fraction(plan.max_baseline_disadvantage),DriftReason.BASELINE_DETERIORATION),
            (bias>Fraction(plan.max_calibration_bias),DriftReason.CALIBRATION_BIAS),
            (outcome_shift>Fraction(plan.max_outcome_shift),DriftReason.OUTCOME_SHIFT),
        ):
            if breached:
                reasons.append(reason)
                severe=True
        if any(row.cost_aud is None for row in ref_rows+cur_rows):
            reasons.append(DriftReason.COST_SUPPORT)
        else:
            cost_increase=(sum((Fraction(row.cost_aud) for row in cur_rows),Fraction(0))/len(cur_rows)
                           -sum((Fraction(row.cost_aud) for row in ref_rows),Fraction(0))/len(ref_rows))
            if cost_increase>Fraction(plan.max_mean_cost_increase_aud):
                reasons.append(DriftReason.COST_DETERIORATION)
                severe=True
    return finish(DriftStatus.SUSPENDED if severe else DriftStatus.ABSTAIN if reasons else DriftStatus.CLEAR)

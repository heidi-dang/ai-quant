"""Immutable, hypothetical outcome-learning reference journal (WP87).

A caller pins the decision-time plan and each later observation. Mature
terminal synthetic outcomes can carry an exact net label; declined, unfilled,
unknown and pending records never acquire a fictitious zero or win. Each
journal has one explicit outcome kind and environment. Even DEMO denotes a
synthetic fixture here, not an exchange-hosted account. Digests bind content,
not independent source authenticity: no execution, ledger writes, provider
access, calibration, model promotion or authority is available in this module.

Gross is a pre-cost reference-path result. Signed fee, execution shortfall and
funding costs are distinct components (negative means rebate/improvement).
Net is supplied independently and must equal gross minus those three amounts.
Component and terminal evidence digests identify unique outcome-specific
receipts within a journal, not reusable raw market/model/feature artifacts.
Distinct component evidence identities prevent simple duplicate attribution;
economic non-overlap and terminal reconciliation are asserted by the fixture
caller and would require independent evidence in an authoritative system.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hmac
import re
from typing import Iterable

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[a-f0-9]{64}")
_SCALE = 16
_MAX_UNITS = 10**28
_MAX_PLANS = 1000
_MAX_EVENTS = 10000
_MAX_HORIZON = timedelta(days=365)
_MAX_TOTAL_UNITS = _MAX_PLANS * _MAX_UNITS


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded outcome identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 outcome pin required")


def _units(value: Decimal) -> int:
    if type(value) is not Decimal:
        raise TypeError("Exact signed Decimal AUD attribution required")
    if not value.is_finite():
        raise ValueError("Nonfinite outcome attribution")
    sign, digits, exponent = value.as_tuple()
    if not -_SCALE <= exponent <= 12 or len(digits) > 29:
        raise ValueError("Outcome attribution outside bounded 16-place AUD lattice")
    magnitude = 0
    for digit in digits:
        magnitude = magnitude * 10 + digit
    units = magnitude * 10**(exponent + _SCALE)
    if units > _MAX_UNITS or (sign and not units):
        raise ValueError("Outcome attribution outside exact bounds or signed zero")
    return -units if sign else units


def _decimal(units: int) -> Decimal:
    if abs(units) > _MAX_TOTAL_UNITS:
        raise ValueError("Outcome aggregate outside supported bounds")
    return Decimal((int(units < 0), tuple(map(int, str(abs(units)))), -_SCALE))


def _wire(value: Decimal) -> str:
    return format(_decimal(_units(value)), "f")


class OutcomeKind(Enum):
    PAPER = "paper-simulation"
    DEMO = "demo-simulation"
    DECLINED = "declined"
    COUNTERFACTUAL = "counterfactual"


_ENVIRONMENTS = {
    OutcomeKind.PAPER: Environment.PAPER,
    OutcomeKind.DEMO: Environment.DEMO,
    OutcomeKind.DECLINED: Environment.HISTORICAL,
    OutcomeKind.COUNTERFACTUAL: Environment.HISTORICAL,
}


@dataclass(frozen=True, slots=True)
class OutcomeScope:
    scope: Scope
    kind: OutcomeKind

    def __post_init__(self) -> None:
        if (type(self.scope) is not Scope or type(self.kind) is not OutcomeKind
                or self.scope.environment is not _ENVIRONMENTS[self.kind]):
            raise ValueError("Explicit disjoint synthetic outcome scope required; real fills unsupported")

    def to_dict(self) -> dict:
        return {"sleeve": self.scope.sleeve, "environment": self.scope.environment.value,
                "outcome_kind": self.kind.value}


class OutcomeState(Enum):
    PENDING = "pending"
    UNKNOWN = "unknown"
    UNFILLED = "unfilled"
    DECLINED = "declined"
    LABELLED = "labelled-synthetic-terminal"


class OutcomeLabel(Enum):
    WIN = "win"
    LOSS = "loss"
    BREAKEVEN = "breakeven"


_TERMINAL = frozenset((OutcomeState.UNFILLED, OutcomeState.DECLINED, OutcomeState.LABELLED))


@dataclass(frozen=True, slots=True)
class Attribution:
    gross_before_costs_aud: Decimal
    fee_cost_aud: Decimal
    shortfall_cost_aud: Decimal
    funding_cost_aud: Decimal
    net_aud: Decimal
    gross_evidence_digest: str
    fee_evidence_digest: str
    shortfall_evidence_digest: str
    funding_evidence_digest: str
    net_evidence_digest: str

    def __post_init__(self) -> None:
        gross, fee, shortfall, funding, net = self.units
        if gross - fee - shortfall - funding != net:
            raise ValueError("Independent net outcome does not reconcile to distinct attribution terms")
        for evidence in self.evidence_digests:
            _digest(evidence)
        if len(set(self.evidence_digests)) != 5:
            raise ValueError("Attribution terms require distinct component evidence identities")

    @property
    def units(self) -> tuple[int, int, int, int, int]:
        return tuple(_units(value) for value in (
            self.gross_before_costs_aud, self.fee_cost_aud, self.shortfall_cost_aud,
            self.funding_cost_aud, self.net_aud))

    @property
    def evidence_digests(self) -> tuple[str, ...]:
        return (self.gross_evidence_digest, self.fee_evidence_digest, self.shortfall_evidence_digest,
                self.funding_evidence_digest, self.net_evidence_digest)

    @property
    def label(self) -> OutcomeLabel:
        net = _units(self.net_aud)
        return OutcomeLabel.WIN if net > 0 else (OutcomeLabel.LOSS if net < 0 else OutcomeLabel.BREAKEVEN)

    def to_dict(self) -> dict:
        return {
            "basis": "pre-cost-reference-path-minus-distinct-costs",
            "gross_before_costs_aud": _wire(self.gross_before_costs_aud),
            "fee_cost_aud": _wire(self.fee_cost_aud),
            "shortfall_cost_aud": _wire(self.shortfall_cost_aud),
            "funding_cost_aud": _wire(self.funding_cost_aud),
            "net_aud": _wire(self.net_aud),
            "gross_evidence_digest": self.gross_evidence_digest,
            "fee_evidence_digest": self.fee_evidence_digest,
            "shortfall_evidence_digest": self.shortfall_evidence_digest,
            "funding_evidence_digest": self.funding_evidence_digest,
            "net_evidence_digest": self.net_evidence_digest,
        }


@dataclass(frozen=True, slots=True)
class OutcomePlan:
    scope: OutcomeScope
    outcome_id: str
    proposal_id: str
    proposal_version: int
    scenario_id: str
    decision_at: datetime
    horizon_end: datetime
    model_digest: str
    feature_digest: str
    policy_digest: str
    proposal_digest: str
    decision_digest: str

    def __post_init__(self) -> None:
        if type(self.scope) is not OutcomeScope:
            raise TypeError("Explicit synthetic outcome scope required")
        for identity in (self.outcome_id, self.proposal_id, self.scenario_id):
            _identity(identity)
        if type(self.proposal_version) is not int or not 1 <= self.proposal_version <= 2**63-1:
            raise ValueError("Explicit positive proposal version required")
        decision = utc_time(self.decision_at)
        horizon = utc_time(self.horizon_end)
        if not timedelta(0) < horizon-decision <= _MAX_HORIZON:
            raise ValueError("Predeclared bounded future label horizon required")
        object.__setattr__(self, "decision_at", decision)
        object.__setattr__(self, "horizon_end", horizon)
        for evidence in (self.model_digest, self.feature_digest, self.policy_digest,
                         self.proposal_digest, self.decision_digest):
            _digest(evidence)

    @property
    def digest(self) -> str:
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic-outcome-plan",
            "scope": self.scope.to_dict(), "outcome_id": self.outcome_id,
            "proposal_id": self.proposal_id, "proposal_version": self.proposal_version,
            "scenario_id": self.scenario_id, "decision_at": self.decision_at,
            "horizon_end": self.horizon_end, "model_digest": self.model_digest,
            "feature_digest": self.feature_digest, "policy_digest": self.policy_digest,
            "proposal_digest": self.proposal_digest, "decision_digest": self.decision_digest,
        })


@dataclass(frozen=True, slots=True)
class OutcomeObservation:
    scope: OutcomeScope
    outcome_id: str
    plan_digest: str
    event_id: str
    source_id: str
    sequence: int
    observed_at: datetime
    state: OutcomeState
    evidence_digest: str
    attribution: Attribution | None
    terminal_evidence_verified: bool

    def __post_init__(self) -> None:
        if type(self.scope) is not OutcomeScope or type(self.state) is not OutcomeState:
            raise TypeError("Explicit synthetic outcome scope and state required")
        for identity in (self.outcome_id, self.event_id, self.source_id):
            _identity(identity)
        for digest in (self.plan_digest, self.evidence_digest):
            _digest(digest)
        if type(self.sequence) is not int or not 1 <= self.sequence <= _MAX_EVENTS:
            raise ValueError("Bounded positive outcome sequence required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        if type(self.terminal_evidence_verified) is not bool or self.terminal_evidence_verified != (self.state in _TERMINAL):
            raise ValueError("Terminal states require explicit complete fixture evidence")
        if self.state is OutcomeState.LABELLED:
            if type(self.attribution) is not Attribution:
                raise ValueError("Synthetic terminal label requires complete attribution")
            if self.evidence_digest in self.attribution.evidence_digests:
                raise ValueError("Terminal evidence must be distinct from attribution component identities")
        elif self.attribution is not None:
            raise ValueError("Nonlabelled outcomes cannot manufacture a financial outcome")

    @property
    def digest(self) -> str:
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic-outcome-observation",
            "scope": self.scope.to_dict(), "outcome_id": self.outcome_id,
            "plan_digest": self.plan_digest, "event_id": self.event_id,
            "source_id": self.source_id, "sequence": self.sequence,
            "observed_at": self.observed_at, "state": self.state.value,
            "evidence_digest": self.evidence_digest, "terminal_evidence_verified": self.terminal_evidence_verified,
            "attribution": self.attribution.to_dict() if self.attribution is not None else None,
        })


@dataclass(frozen=True, slots=True)
class PinnedPlan:
    plan: OutcomePlan
    expected_digest: str

    def __post_init__(self) -> None:
        if type(self.plan) is not OutcomePlan:
            raise TypeError("Explicit immutable outcome plan required")
        _digest(self.expected_digest)


@dataclass(frozen=True, slots=True)
class PinnedObservation:
    observation: OutcomeObservation
    expected_digest: str

    def __post_init__(self) -> None:
        if type(self.observation) is not OutcomeObservation:
            raise TypeError("Explicit immutable outcome observation required")
        _digest(self.expected_digest)


@dataclass(frozen=True, slots=True)
class OutcomeProjection:
    outcome_id: str
    proposal_id: str
    proposal_version: int
    scenario_id: str
    decision_at: datetime
    horizon_end: datetime
    last_observed_at: datetime | None
    plan_digest: str
    observation_digests: tuple[str, ...]
    state: OutcomeState
    label: OutcomeLabel | None
    attribution: Attribution | None


@dataclass(frozen=True, slots=True)
class ScenarioTotals:
    scenario_id: str
    labelled_count: int
    gross_before_costs_aud: Decimal
    fee_cost_aud: Decimal
    shortfall_cost_aud: Decimal
    funding_cost_aud: Decimal
    net_aud: Decimal


@dataclass(frozen=True, slots=True)
class OutcomeReport:
    scope: OutcomeScope
    checked_at: datetime
    outcomes: tuple[OutcomeProjection, ...]
    scenario_totals: tuple[ScenarioTotals, ...]
    labelled_count: int
    pending_count: int
    unknown_count: int
    unlabelled_terminal_count: int
    total_gross_before_costs_aud: Decimal | None
    total_fee_cost_aud: Decimal | None
    total_shortfall_cost_aud: Decimal | None
    total_funding_cost_aud: Decimal | None
    total_net_aud: Decimal | None
    digest: str
    hypothetical: bool = field(default=True, init=False)
    admission_ready: bool = field(default=False, init=False)
    calibration_ready: bool = field(default=False, init=False)


def replay_outcomes(scope: OutcomeScope, plans: Iterable[PinnedPlan],
                    observations: Iterable[PinnedObservation], *, now: datetime) -> OutcomeReport:
    """Rebuild a bounded immutable journal; conflicting evidence rejects it.

    Pending count includes unknown rows (also reported separately). No mature
    sample is inferred from elapsed time alone. An independently asserted
    terminal label must be observed no earlier than its plan horizon. A
    terminal observation is immutable; corrections require a distinct reviewed
    journal rather than silently rewriting this result. Alternatives are
    summarized separately; no total is returned across multiple scenarios.
    Sums describe labels, not portfolio returns or effective independent
    sample size; overlapping outcomes are not a capital simulation.
    """
    if type(scope) is not OutcomeScope:
        raise TypeError("Explicit synthetic journal scope required")
    checked = utc_time(now)
    by_id = {}
    unique_plans = set()
    proposal_contexts = {}
    proposal_digest_owners = {}
    decision_digest_owners = {}
    scenario_ids = set()
    for index, pin in enumerate(plans):
        if index >= 2*_MAX_PLANS or type(pin) is not PinnedPlan:
            raise ValueError("Bounded pinned outcome plans required")
        plan = pin.plan
        if (plan.scope != scope or plan.decision_at > checked
                or not hmac.compare_digest(plan.digest, pin.expected_digest)):
            raise ValueError("Plan scope, time or digest mismatch")
        previous = by_id.get(plan.outcome_id)
        if previous is not None:
            if previous.digest != plan.digest:
                raise ValueError("Conflicting immutable outcome plan")
            continue
        # Revisions of one proposal/scenario cannot masquerade as independent
        # samples; only explicitly separate counterfactual alternatives coexist.
        key = (plan.proposal_id, plan.scenario_id if scope.kind is OutcomeKind.COUNTERFACTUAL else None)
        if key in unique_plans or len(by_id) >= _MAX_PLANS:
            raise ValueError("Duplicate proposal scenario or too many outcome plans")
        context = (plan.proposal_version, plan.decision_at, plan.horizon_end, plan.model_digest,
                   plan.feature_digest, plan.policy_digest, plan.proposal_digest, plan.decision_digest)
        if proposal_contexts.setdefault(plan.proposal_id, context) != context:
            raise ValueError("Counterfactual alternatives require the same decision-time context and horizon")
        # A caller-assigned identity cannot rename an immutable causal pin.
        # Counterfactual alternatives share the original proposal identity and
        # context, but the existing scenario key still keeps each alternative unique.
        if (proposal_digest_owners.setdefault(plan.proposal_digest, plan.proposal_id) != plan.proposal_id
                or decision_digest_owners.setdefault(plan.decision_digest, plan.proposal_id) != plan.proposal_id):
            raise ValueError("Proposal or decision evidence reused under another proposal identity")
        unique_plans.add(key)
        scenario_ids.add(plan.scenario_id)
        by_id[plan.outcome_id] = plan

    events = {}
    used_sources = set()
    terminal_receipts = set()
    per_plan = defaultdict(dict)
    for index, pin in enumerate(observations):
        if index >= 2*_MAX_EVENTS or type(pin) is not PinnedObservation:
            raise ValueError("Bounded pinned outcome observations required")
        event = pin.observation
        plan = by_id.get(event.outcome_id)
        if (event.scope != scope or plan is None or event.plan_digest != plan.digest
                or not plan.decision_at <= event.observed_at <= checked
                or not hmac.compare_digest(event.digest, pin.expected_digest)):
            raise ValueError("Observation plan, scope, chronology or digest mismatch")
        previous = events.get(event.event_id)
        if previous is not None:
            if previous.digest != event.digest:
                raise ValueError("Conflicting immutable observation identity")
            continue
        if (event.source_id in used_sources or event.sequence in per_plan[event.outcome_id]
                or len(events) >= _MAX_EVENTS):
            raise ValueError("Duplicate observation source/sequence or too many observations")
        if ((scope.kind is OutcomeKind.DECLINED and event.state not in (
                OutcomeState.PENDING, OutcomeState.UNKNOWN, OutcomeState.DECLINED))
                or (scope.kind is not OutcomeKind.DECLINED and event.state is OutcomeState.DECLINED)):
            raise ValueError("Outcome state does not belong to this synthetic scope")
        if event.state is OutcomeState.LABELLED and event.observed_at < plan.horizon_end:
            raise ValueError("Delayed outcome label has not matured")
        if event.state in _TERMINAL:
            # Terminal and component receipt identities are exclusive across
            # all distinct terminal events in this exact scope, including
            # alternatives. Shared raw artifacts may underlie those receipts.
            receipts = {event.evidence_digest}
            if event.attribution is not None:
                receipts.update(event.attribution.evidence_digests)
            if terminal_receipts.intersection(receipts):
                raise ValueError("Terminal or component receipt evidence reused")
            terminal_receipts.update(receipts)
        used_sources.add(event.source_id)
        events[event.event_id] = event
        per_plan[event.outcome_id][event.sequence] = event

    projections = []
    scenario_sums = {}
    pending = unknown = terminal_without_label = labelled = 0
    for outcome_id, plan in sorted(by_id.items()):
        previous_time = plan.decision_at
        state = OutcomeState.PENDING
        attribution = None
        hashes = []
        for sequence, (actual_sequence, event) in enumerate(sorted(per_plan[outcome_id].items()), 1):
            if (actual_sequence != sequence or event.observed_at < previous_time or state in _TERMINAL):
                raise ValueError("Outcome chronology, sequence gap or immutable terminal conflict")
            previous_time = event.observed_at
            state = event.state
            attribution = event.attribution
            hashes.append(event.digest)
        label = attribution.label if attribution is not None else None
        if label is not None:
            amounts, count = scenario_sums.setdefault(plan.scenario_id, ([0]*5, 0))
            for index, amount in enumerate(attribution.units):
                amounts[index] += amount
            scenario_sums[plan.scenario_id] = (amounts, count+1)
            labelled += 1
        elif state in _TERMINAL:
            terminal_without_label += 1
        else:
            pending += 1
            unknown += int(state is OutcomeState.UNKNOWN)
        projections.append(OutcomeProjection(outcome_id, plan.proposal_id, plan.proposal_version,
            plan.scenario_id, plan.decision_at, plan.horizon_end, previous_time if hashes else None,
            plan.digest, tuple(hashes), state, label, attribution))

    summaries = tuple(ScenarioTotals(scenario, count, *map(_decimal, amounts))
        for scenario, (amounts, count) in sorted(scenario_sums.items()))
    totals = (None,)*5
    if len(scenario_ids) == 1 and summaries:
        summary = summaries[0]
        totals = (summary.gross_before_costs_aud, summary.fee_cost_aud,
                  summary.shortfall_cost_aud, summary.funding_cost_aud, summary.net_aud)
    digest = canonical_hash({
        "schema_version": 1, "kind": "synthetic-outcome-journal", "scope": scope.to_dict(),
        "checked_at": checked, "hypothetical": True, "admission_ready": False, "calibration_ready": False,
        "outcomes": [{"outcome_id": row.outcome_id, "plan_digest": row.plan_digest,
                      "observation_digests": row.observation_digests, "state": row.state.value,
                      "decision_at": row.decision_at, "horizon_end": row.horizon_end,
                      "last_observed_at": row.last_observed_at,
                      "label": row.label.value if row.label is not None else None,
                      "attribution": row.attribution.to_dict() if row.attribution is not None else None}
                     for row in projections],
        "scenario_totals": [[row.scenario_id, row.labelled_count, format(row.gross_before_costs_aud,"f"),
                             format(row.fee_cost_aud,"f"),format(row.shortfall_cost_aud,"f"),
                             format(row.funding_cost_aud,"f"),format(row.net_aud,"f")] for row in summaries],
        "labelled_count": labelled, "pending_count": pending, "unknown_count": unknown,
        "unlabelled_terminal_count": terminal_without_label,
        "totals": [format(value,"f") if value is not None else None for value in totals],
    })
    return OutcomeReport(scope, checked, tuple(projections), summaries, labelled, pending, unknown,
                         terminal_without_label, *totals, digest)

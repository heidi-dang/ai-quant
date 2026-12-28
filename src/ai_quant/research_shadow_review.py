"""Observation-ledger review for one invented shadow scenario, never live shadow.

Reproduce the existing paper portfolio and synthetic outcome journals from
pinned typed evidence. Actual paper observations are displayed separately;
hypothetical label sums are not equity, portfolio returns, wins or executable
orders. Caller-supplied clocks, rights and hashes are fixture assertions.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.market_data import SyntheticStream
from ai_quant.paper_disposal import DisposalReport
from ai_quant.paper_exposure import ExposureEvidence
from ai_quant.paper_portfolio_report import PortfolioStatus, project_portfolio
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence
from ai_quant.research_outcomes import (
    OutcomeKind, OutcomePlan, OutcomeScope, OutcomeState, PinnedObservation, PinnedPlan,
    replay_outcomes,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, evaluate_source_rights,
)


_SHA = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MAX_PLANS = 1000
_MAX_EVENTS = 20000
_MAX_RIGHTS = 512
_PURPOSES = (DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH)
_ATTRIBUTION_SCALE = 16


class ShadowStatus(Enum):
    DESCRIPTIVE = "synthetic-shadow-observation-review-only"
    ABSTAIN = "abstain"


class ShadowReason(Enum):
    PIN_MISMATCH = "independent-evidence-pin-mismatch"
    RIGHTS = "current-synthetic-rights-unavailable"
    PORTFOLIO_UNAVAILABLE = "actual-paper-reference-unavailable"
    OUTCOME_INVALID = "hypothetical-journal-unqualified"
    CHECKPOINT_MISMATCH = "prior-checkpoint-or-history-mismatch"
    CUTOFF = "review-cutoff-regressed-or-not-available"
    STALE_OBSERVATION = "new-observation-evidence-stale"


class ShadowRowState(Enum):
    HYPOTHETICAL = "hypothetical-terminal-label"
    NO_TRADE = "no-hypothetical-fill"
    PENDING = "pending"
    UNKNOWN = "unknown"


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded synthetic scenario identity required")


def _scope_wire(scope: Scope) -> list[str]:
    return [scope.sleeve, scope.environment.value]


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _amount(units: int) -> Decimal:
    """Construct the outcome journal's exact signed 16-place AUD sum."""
    return Decimal((int(units < 0), tuple(int(digit) for digit in str(abs(units))),
                    -_ATTRIBUTION_SCALE))


def _request_wire(request: RightsRequest) -> dict:
    return {
        "scope": request.scope.to_dict(), "purpose": request.purpose.value,
        "terms_revision": request.terms_revision, "evidence_id": request.evidence_id,
        "evidence_sha256": request.evidence_sha256, "schema_version": request.schema_version,
    }


@dataclass(frozen=True, slots=True)
class ShadowPlan:
    paper_scope: Scope
    stream: SyntheticStream
    scenario_id: str
    outcome_plans: tuple[OutcomePlan, ...]
    rights_requests: tuple[RightsRequest, ...]
    rights_record_sha256s: tuple[str, ...]
    registered_at: datetime
    max_observation_age: timedelta

    def __post_init__(self) -> None:
        if (type(self.paper_scope) is not Scope
                or self.paper_scope.environment is not Environment.PAPER
                or type(self.stream) is not SyntheticStream
                or not self.stream.instrument.endswith("/AUD")):
            raise ValueError("Explicit synthetic AUD paper reference and stream required")
        _identity(self.scenario_id)
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))
        if type(self.max_observation_age) is not timedelta or not (
            timedelta(0) < self.max_observation_age <= timedelta(days=7)
        ):
            raise ValueError("Explicit positive bounded new-observation freshness required")
        if (type(self.outcome_plans) is not tuple or not 0 < len(self.outcome_plans) <= _MAX_PLANS
                or any(type(item) is not OutcomePlan for item in self.outcome_plans)):
            raise ValueError("Bounded immutable predeclared outcome roster required")
        identities = tuple(item.outcome_id for item in self.outcome_plans)
        if identities != tuple(sorted(set(identities))):
            raise ValueError("Outcome roster must contain distinct sorted identities")
        first = self.outcome_plans[0]
        for item in self.outcome_plans:
            if (item.scope != self.outcome_scope or item.scenario_id != self.scenario_id
                    or item.decision_at <= self.registered_at
                    or (item.model_digest, item.feature_digest, item.policy_digest)
                    != (first.model_digest, first.feature_digest, first.policy_digest)):
                raise ValueError("One predeclared shadow scenario, model and policy required")
        intervals = sorted(self.outcome_plans, key=lambda item: item.decision_at)
        if any(left.horizon_end > right.decision_at
               for left, right in zip(intervals, intervals[1:])):
            raise ValueError("Overlapping hypothetical decision intervals are not comparable")
        if (type(self.rights_requests) is not tuple or len(self.rights_requests) != 2
                or any(type(request) is not RightsRequest for request in self.rights_requests)
                or tuple(request.purpose for request in self.rights_requests) != _PURPOSES
                or self.rights_requests[0].scope != self.rights_requests[1].scope):
            raise ValueError("Exact synthetic retention and internal research rights required")
        scope = self.rights_requests[0].scope
        if (scope.origin is not SourceOrigin.SYNTHETIC or scope.product is not MarketProduct.SPOT
                or scope.source_id != "fixture-" + self.stream.dataset_id
                or scope.venue_entity != "fixture-" + self.stream.venue):
            raise ValueError("Rights scope differs from declared synthetic stream")
        if type(self.rights_record_sha256s) is not tuple or len(self.rights_record_sha256s) != 2:
            raise ValueError("Exact original rights record pins required")
        for digest in self.rights_record_sha256s:
            _digest(digest)

    @property
    def outcome_scope(self) -> OutcomeScope:
        return OutcomeScope(Scope(self.paper_scope.sleeve, Environment.HISTORICAL),
                            OutcomeKind.COUNTERFACTUAL)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-shadow-plan-v1", "paper_scope": _scope_wire(self.paper_scope),
            "stream": [self.stream.dataset_id, self.stream.venue, self.stream.instrument],
            "scenario_id": self.scenario_id,
            "outcome_plans": [item.digest for item in self.outcome_plans],
            "rights_requests": [_request_wire(item) for item in self.rights_requests],
            "rights_record_sha256s": self.rights_record_sha256s,
            "registered_at": self.registered_at,
            "max_observation_age_us": self.max_observation_age // timedelta(microseconds=1),
        })


@dataclass(frozen=True, slots=True)
class PortfolioInput:
    snapshot: PaperRiskSnapshotEvidence
    exposure: ExposureEvidence
    disposal: DisposalReport
    expected_revision: int
    expected_snapshot_sha256: str
    expected_exposure_sha256: str
    expected_disposal_sha256: str
    expected_projection_sha256: str

    def __post_init__(self) -> None:
        if (type(self.snapshot) is not PaperRiskSnapshotEvidence
                or type(self.exposure) is not ExposureEvidence
                or type(self.disposal) is not DisposalReport):
            raise TypeError("Explicit typed paper reference evidence required")
        if type(self.expected_revision) is not int or not 1 <= self.expected_revision < 1 << 63:
            raise ValueError("Explicit bounded portfolio revision required")
        for pin in (
            self.expected_snapshot_sha256, self.expected_exposure_sha256,
            self.expected_disposal_sha256, self.expected_projection_sha256,
        ):
            _digest(pin)


def _ledger_basis(portfolio: PortfolioInput) -> str:
    """Bind immutable ledger/reservation/acquisition identity without fresh marks."""
    snapshot, exposure, disposal = portfolio.snapshot, portfolio.exposure, portfolio.disposal

    def row_wire(row, omitted=()):
        result = {}
        for field in fields(row):
            if field.name in ("observed_at", *omitted):
                continue
            value = getattr(row, field.name)
            if type(value) is Decimal:
                value = format(value, "f")
                if "." in value:
                    value = value.rstrip("0").rstrip(".")
            elif type(value) is Scope:
                value = _scope_wire(value)
            result[field.name] = value
        return result

    return canonical_hash({
        "schema": "synthetic-shadow-ledger-basis-v1",
        "scope": _scope_wire(snapshot.scope), "revision": snapshot.revision,
        "balance": row_wire(snapshot.balance),
        "commitments": [row_wire(row) for row in snapshot.commitments],
        "positions": [row_wire(row, (
            "conservative_value_aud", "valuation_observed_at", "valuation_evidence_sha256",
        )) for row in snapshot.positions],
        "reconciliation_evidence_sha256": snapshot.reconciliation_evidence_sha256,
        "held": [row_wire(row, (
            "upper_mark_price_aud", "mark_observed_at", "mark_evidence_sha256",
        )) for row in exposure.held],
        "pending": [row_wire(row) for row in exposure.pending],
        "correlations": [row_wire(row) for row in exposure.correlations],
        "disposal_acquisition_digest": disposal.acquisition_evidence_digest,
        "disposal_digest": disposal.evidence_digest,
    })


@dataclass(frozen=True, slots=True)
class ActualReference:
    """Separate reconciled paper balance observation; never a return."""

    revision: int
    observed_at: datetime
    snapshot_sha256: str
    projection_sha256: str
    cash_balance_aud: Decimal
    available_cash_aud: Decimal
    equity_aud: Decimal
    committed_capital_aud: Decimal
    planned_loss_aud: Decimal


@dataclass(frozen=True, slots=True)
class ShadowCheckpoint:
    """Independently retained prior journal and actual-reference identity."""

    plan_sha256: str
    checked_at: datetime
    outcome_digest: str
    actual_revision: int
    actual_observed_at: datetime
    actual_snapshot_sha256: str
    actual_ledger_basis_sha256: str
    actual_exposure_sha256: str
    actual_disposal_sha256: str

    def __post_init__(self) -> None:
        for pin in (self.plan_sha256, self.outcome_digest, self.actual_snapshot_sha256,
                    self.actual_ledger_basis_sha256, self.actual_exposure_sha256,
                    self.actual_disposal_sha256):
            _digest(pin)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))
        object.__setattr__(self, "actual_observed_at", utc_time(self.actual_observed_at))
        if (type(self.actual_revision) is not int or not 1 <= self.actual_revision < 1 << 63
                or self.actual_observed_at > self.checked_at):
            raise ValueError("Invalid prior actual-reference identity")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-shadow-checkpoint-v2", "plan_sha256": self.plan_sha256,
            "checked_at": self.checked_at, "outcome_digest": self.outcome_digest,
            "actual_revision": self.actual_revision, "actual_observed_at": self.actual_observed_at,
            "actual_snapshot_sha256": self.actual_snapshot_sha256,
            "actual_ledger_basis_sha256": self.actual_ledger_basis_sha256,
            "actual_exposure_sha256": self.actual_exposure_sha256,
            "actual_disposal_sha256": self.actual_disposal_sha256,
        })


@dataclass(frozen=True, slots=True)
class ShadowRow:
    outcome_id: str
    plan_digest: str
    state: ShadowRowState
    hypothetical_net_aud: Decimal | None
    last_observed_at: datetime | None
    observation_digests: tuple[str, ...]
    new_observation_count: int


@dataclass(frozen=True, slots=True)
class ShadowReview:
    status: ShadowStatus
    reasons: tuple[ShadowReason, ...]
    plan_sha256: str
    checked_at: datetime
    actual: ActualReference | None
    rows: tuple[ShadowRow, ...]
    labelled_observation_net_aud: Decimal | None
    newly_labelled_net_aud: Decimal | None
    checkpoint: ShadowCheckpoint | None
    provenance_sha256: str

    @property
    def no_trade_reference_aud(self) -> Decimal:
        """The hypothetical no-trade comparator, not an account result."""
        return Decimal(0)

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def risk_expanded(self) -> bool:
        return False

    @property
    def model_promoted(self) -> bool:
        return False


def _rights_allowed(plan: ShadowPlan, current: tuple[RightsRecord, ...], checked: datetime) -> bool:
    if (type(current) is not tuple or len(current) > _MAX_RIGHTS
            or any(type(item) is not RightsRecord for item in current)):
        return False
    index = {(item.scope, item.purpose): item for item in current}
    if len(index) != len(current):
        return False
    for request, pin in zip(plan.rights_requests, plan.rights_record_sha256s, strict=True):
        record = index.get((request.scope, request.purpose))
        if record is None or not hmac.compare_digest(record.sha256, pin) or not all(
            evaluate_source_rights(request, record, checked_at=stamp).allowed
            for stamp in (plan.registered_at, checked)
        ):
            return False
    return True


def review_shadow(
    plan: ShadowPlan,
    portfolio: PortfolioInput,
    observations: tuple[PinnedObservation, ...],
    current_rights: tuple[RightsRecord, ...],
    *,
    expected_plan_sha256: str,
    expected_outcome_digest: str,
    previous: ShadowCheckpoint | None,
    expected_previous_sha256: str | None,
    now: datetime,
) -> ShadowReview:
    """Recompute one shadow journal and prior cutoff from exact pinned inputs.

    First review occurs after all declared decisions; later reviews cannot
    regress the cutoff, rewrite prior observations or regress the actual
    paper-reference revision/time or change immutable basis within a revision.
    Fresh valuation marks may change at a later observation of the same revision.
    Older immutable terminal observations are
    retained; newly observed evidence must meet the declared freshness limit.
    Nonoverlapping plans share one scenario and model/policy. Label sums are
    observation descriptions, not cash flows, portfolio performance or a
    capital simulation. Pending/unknown/no-fill never receive a labelled zero.
    No order, actual P&L, win claim, risk expansion or live source is provided.
    """
    if type(plan) is not ShadowPlan or type(portfolio) is not PortfolioInput:
        raise TypeError("Explicit synthetic shadow plan and paper reference required")
    for pin in (expected_plan_sha256, expected_outcome_digest):
        _digest(pin)
    if expected_previous_sha256 is not None:
        _digest(expected_previous_sha256)
    if previous is not None and type(previous) is not ShadowCheckpoint:
        raise TypeError("Explicit prior shadow checkpoint required")
    checked = utc_time(now)
    actual = checkpoint = None
    rows = ()
    labelled = newly_labelled = None
    rights_digest = canonical_hash(sorted(record.sha256 for record in current_rights)) if (
        type(current_rights) is tuple and len(current_rights) <= _MAX_RIGHTS
        and all(type(record) is RightsRecord for record in current_rights)
    ) else None
    reasons = []

    def finish():
        status = ShadowStatus.ABSTAIN if reasons else ShadowStatus.DESCRIPTIVE
        digest = canonical_hash({
            "schema": "synthetic-shadow-review-v2", "status": status.value,
            "reasons": [reason.value for reason in reasons], "plan_sha256": plan.sha256,
            "expected_plan_sha256": expected_plan_sha256,
            "expected_outcome_digest": expected_outcome_digest,
            "expected_previous_sha256": expected_previous_sha256,
            "previous_sha256": previous.sha256 if previous is not None else None,
            "current_rights_sha256": rights_digest, "checked_at": checked,
            "expected_portfolio_sha256": portfolio.expected_projection_sha256,
            "actual": None if actual is None else [
                actual.revision, actual.observed_at, actual.snapshot_sha256,
                actual.projection_sha256,
                _text(actual.cash_balance_aud), _text(actual.available_cash_aud),
                _text(actual.equity_aud), _text(actual.committed_capital_aud),
                _text(actual.planned_loss_aud),
            ],
            "rows": [[row.outcome_id, row.plan_digest, row.state.value,
                      _text(row.hypothetical_net_aud), row.last_observed_at,
                      row.observation_digests, row.new_observation_count] for row in rows],
            "labelled_observation_net_aud": _text(labelled),
            "newly_labelled_net_aud": _text(newly_labelled),
            "checkpoint_sha256": None if checkpoint is None else checkpoint.sha256,
            "no_trade_reference_aud": "0", "execution_authorized": False,
            "risk_expanded": False, "model_promoted": False,
        })
        return ShadowReview(status, tuple(reasons), plan.sha256, checked, actual, rows,
                            labelled, newly_labelled, checkpoint, digest)

    if not hmac.compare_digest(plan.sha256, expected_plan_sha256):
        reasons.append(ShadowReason.PIN_MISMATCH)
    if checked < max(item.decision_at for item in plan.outcome_plans) or (
        previous is not None and checked < previous.checked_at
    ):
        reasons.append(ShadowReason.CUTOFF)
    if ((previous is None) != (expected_previous_sha256 is None)
            or previous is not None and (
                previous.plan_sha256 != plan.sha256
                or previous.sha256 != expected_previous_sha256)):
        reasons.append(ShadowReason.CHECKPOINT_MISMATCH)
    if not _rights_allowed(plan, current_rights, checked):
        reasons.append(ShadowReason.RIGHTS)
    if reasons:
        return finish()

    portfolio_report = project_portfolio(
        portfolio.snapshot, portfolio.exposure, portfolio.disposal, expected_scope=plan.paper_scope,
        expected_revision=portfolio.expected_revision,
        expected_snapshot_digest=portfolio.expected_snapshot_sha256,
        expected_exposure_digest=portfolio.expected_exposure_sha256,
        expected_disposal_digest=portfolio.expected_disposal_sha256, now=checked,
    )
    if portfolio_report.projection_digest != portfolio.expected_projection_sha256:
        reasons.append(ShadowReason.PIN_MISMATCH)
        return finish()
    if portfolio_report.status is not PortfolioStatus.COMPLETE or portfolio_report.actual is None:
        reasons.append(ShadowReason.PORTFOLIO_UNAVAILABLE)
        return finish()

    if (type(observations) is not tuple or len(observations) > _MAX_EVENTS
            or any(type(item) is not PinnedObservation for item in observations)):
        reasons.append(ShadowReason.OUTCOME_INVALID)
        return finish()
    pinned_plans = tuple(PinnedPlan(item, item.digest) for item in plan.outcome_plans)
    try:
        report = replay_outcomes(plan.outcome_scope, pinned_plans, observations, now=checked)
    except (TypeError, ValueError):
        reasons.append(ShadowReason.OUTCOME_INVALID)
        return finish()
    if report.digest != expected_outcome_digest:
        reasons.append(ShadowReason.PIN_MISMATCH)
        return finish()
    ledger_basis = _ledger_basis(portfolio)
    prior_rows = {}
    if previous is not None:
        try:
            prior = replay_outcomes(
                plan.outcome_scope, pinned_plans,
                tuple(item for item in observations
                      if item.observation.observed_at <= previous.checked_at),
                now=previous.checked_at,
            )
        except (TypeError, ValueError):
            reasons.append(ShadowReason.CHECKPOINT_MISMATCH)
            return finish()
        if (prior.digest != previous.outcome_digest
                or portfolio_report.revision < previous.actual_revision
                or portfolio_report.observed_at < previous.actual_observed_at
                or (portfolio_report.revision == previous.actual_revision and
                    ledger_basis != previous.actual_ledger_basis_sha256)
                or ((portfolio_report.revision, portfolio_report.observed_at)
                    == (previous.actual_revision, previous.actual_observed_at) and (
                        portfolio_report.snapshot_sha256 != previous.actual_snapshot_sha256
                        or portfolio_report.exposure_sha256 != previous.actual_exposure_sha256
                        or portfolio_report.disposal_sha256 != previous.actual_disposal_sha256))):
            reasons.append(ShadowReason.CHECKPOINT_MISMATCH)
            return finish()
        prior_rows = {row.outcome_id: row for row in prior.outcomes}

    if any(
        (previous is None or item.observation.observed_at > previous.checked_at)
        and checked - item.observation.observed_at > plan.max_observation_age
        for item in observations
    ):
        reasons.append(ShadowReason.STALE_OBSERVATION)
        return finish()

    states = {
        OutcomeState.LABELLED: ShadowRowState.HYPOTHETICAL,
        OutcomeState.UNFILLED: ShadowRowState.NO_TRADE,
        OutcomeState.PENDING: ShadowRowState.PENDING, OutcomeState.UNKNOWN: ShadowRowState.UNKNOWN,
    }
    parsed, total_units, new_units = [], [], []
    for row in report.outcomes:
        prior_row = prior_rows.get(row.outcome_id)
        prior_count = 0 if prior_row is None else len(prior_row.observation_digests)
        amount = None
        if row.attribution is not None:
            units = row.attribution.units[-1]
            amount = _amount(units)
            total_units.append(units)
            if prior_row is None or prior_row.attribution is None:
                new_units.append(units)
        parsed.append(ShadowRow(
            row.outcome_id, row.plan_digest, states[row.state], amount, row.last_observed_at,
            row.observation_digests, len(row.observation_digests) - prior_count,
        ))
    rows = tuple(parsed)
    labelled = _amount(sum(total_units)) if total_units else None
    newly_labelled = _amount(sum(new_units)) if new_units else None
    p = portfolio_report.actual
    actual = ActualReference(
        portfolio_report.revision, portfolio_report.observed_at, portfolio_report.snapshot_sha256,
        portfolio_report.projection_digest, p.cash_balance_aud, p.available_cash_aud,
        p.equity_aud, p.committed_capital_aud, p.planned_loss_aud,
    )
    checkpoint = ShadowCheckpoint(plan.sha256, checked, report.digest, actual.revision,
                                  actual.observed_at, actual.snapshot_sha256, ledger_basis,
                                  portfolio_report.exposure_sha256, portfolio_report.disposal_sha256)
    return finish()

"""Versioned professional-rule evidence for offline synthetic paper research.

The catalog follows roadmap section 5. A PASS refers only to the implemented
fixture condition, not product qualification or a professional recommendation.
Where a rule requires evidence this fixture cannot establish (for example
validated stop logic, stress, calibrated models or independent review), a
passing numerical subcheck remains UNQUALIFIED. No external route, approval
or promotion follows from a report.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Mandate, Scope, SpotProposal, utc_time, validate_decimal
from ai_quant.paper_exposure import ExposureEvidence, ExposureReason, assess_exposure
from ai_quant.paper_risk_snapshot import PaperRiskSnapshotEvidence, reconcile_snapshot
from ai_quant.paper_valuation import InstrumentForm
from ai_quant.risk import Reason, evaluate_paper


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_AGE = timedelta(seconds=60)
RULEBOOK_VERSION = "paper-professional-v1"


RuleId = Enum("RuleId", {f"PR{i:02d}": f"PR{i:02d}" for i in range(1, 41)})


class RuleStatus(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNQUALIFIED = "UNQUALIFIED"
    NOT_APPLICABLE = "N/A"


class RuleApplicability(Enum):
    APPLICABLE = "applicable"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"


class EvidenceStatus(Enum):
    VERIFIED = "verified"
    UNKNOWN = "unknown"
    REVOKED = "revoked"


class OutcomeKind(Enum):
    WIN = "win"
    LOSS = "loss"
    NO_FILL = "no_fill"


@dataclass(frozen=True, slots=True)
class RuleDefinition:
    rule_id: RuleId
    title: str
    hard: bool
    fixture_pass_supported: bool
    spot_not_applicable: bool


_TITLES = (
    "Capital preservation", "Fixed allocation", "Percentage risk", "Position size",
    "Risk sizing", "Drawdown adjustment", "Portfolio risk", "Daily/weekly loss protection",
    "Defined entry", "Logical stop", "Exit plan", "Reward/risk", "Net expectancy",
    "No risk-expanding stop widening", "No martingale", "Proposal expiry", "Regime relevance",
    "Multi-horizon relevance", "Liquidity capacity", "Spread", "Slippage", "All costs",
    "Event risks", "Execution feasibility", "Leverage rationality", "Liquidation buffer",
    "Margin isolation", "Correlation", "Diversification", "Funding/basis", "Stress testing",
    "No revenge/overtrading", "Calibrated probability", "Evidence sufficiency", "OOS evaluation",
    "Selection-bias control", "Drift suspension", "Journal all outcomes",
    "Independent qualification", "Abstention",
)
_FIXTURE_PASS = {RuleId.PR02, RuleId.PR03, RuleId.PR04, RuleId.PR12, RuleId.PR13,
                 RuleId.PR16, RuleId.PR40}
_SPOT_NA = {RuleId.PR25, RuleId.PR26, RuleId.PR27, RuleId.PR30}
RULEBOOK = tuple(RuleDefinition(rule, title, True, rule in _FIXTURE_PASS, rule in _SPOT_NA)
                 for rule, title in zip(RuleId, _TITLES, strict=True))
_RULES = {definition.rule_id: definition for definition in RULEBOOK}
RULEBOOK_SHA256 = canonical_hash({
    "version": RULEBOOK_VERSION,
    "rules": [{"id": definition.rule_id.value, "title": definition.title, "hard": definition.hard,
               "fixture_pass_supported": definition.fixture_pass_supported,
               "spot_not_applicable": definition.spot_not_applicable}
              for definition in RULEBOOK],
    "policy": {"notional_pct_max": "10", "loss_pct_max": "1",
               "aggregate_loss_pct_max": "3", "correlation_loss_pct_max": "2",
               "reward_risk_min": "2", "freshness_seconds": 60, "disposition": "research_only"},
})


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid professional-rule fixture identity")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 is required")


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported professional-rule evidence schema")


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("Explicit rule evidence scope required")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _wire(value: object) -> dict[str, object]:
    result = {}
    for field in fields(value):
        item = getattr(value, field.name)
        if type(item) is Scope:
            item = _scope_wire(item)
        elif type(item) in (InstrumentForm, EvidenceStatus, OutcomeKind):
            item = item.value
        elif type(item) in (Mandate, SpotProposal):
            item = _wire(item)
        elif type(item) is tuple and item and type(item[0]) is OutcomeScenario:
            item = [_wire(row) for row in item]
        result[field.name] = item
    return result


@dataclass(frozen=True, slots=True)
class PaperRuleRequest:
    schema_version: int
    scope: Scope
    mandate: Mandate
    proposal: SpotProposal
    form: InstrumentForm
    venue: str
    order_id: str
    checked_at: datetime

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        if (type(self.mandate) is not Mandate or type(self.proposal) is not SpotProposal
                or type(self.form) is not InstrumentForm):
            raise TypeError("Validated mandate, proposal and explicit instrument form required")
        _identity(self.venue)
        _identity(self.order_id)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))

    @property
    def proposal_sha256(self) -> str:
        return canonical_hash({"kind": "paper_rule_proposal", **_wire(self.proposal)})

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_rule_request", **_wire(self)})


@dataclass(frozen=True, slots=True)
class OutcomeScenario:
    """One mutually exclusive terminal fixture scenario, inclusive of costs."""

    kind: OutcomeKind
    probability: Decimal
    gross_profit_aud: Decimal
    gross_loss_aud: Decimal
    transaction_cost_aud: Decimal

    def __post_init__(self) -> None:
        if type(self.kind) is not OutcomeKind:
            raise TypeError("Explicit terminal scenario kind required")
        for value in (self.probability, self.gross_profit_aud, self.gross_loss_aud,
                      self.transaction_cost_aud):
            validate_decimal(value)
        if self.probability > 1 or (self.gross_profit_aud and self.gross_loss_aud):
            raise ValueError("Invalid probability or ambiguous gross outcome")
        if self.kind is OutcomeKind.WIN and self.net <= 0:
            raise ValueError("Win scenario must be net positive after costs")
        if self.kind is OutcomeKind.LOSS and self.net > 0:
            raise ValueError("Loss or tie scenario cannot be net positive")
        if self.kind is OutcomeKind.NO_FILL and (self.gross_profit_aud or self.gross_loss_aud):
            raise ValueError("No-fill scenario cannot invent gross trading P&L")

    @property
    def net(self) -> Fraction:
        return (Fraction(self.gross_profit_aud) - Fraction(self.gross_loss_aud)
                - Fraction(self.transaction_cost_aud))


def _evidence_header(record: object) -> None:
    _schema(record.schema_version)
    _scope(record.scope)
    _digest(record.proposal_sha256)
    _digest(record.evidence_sha256)
    if type(record.status) is not EvidenceStatus:
        raise TypeError("Explicit independent evidence status required")
    object.__setattr__(record, "observed_at", utc_time(record.observed_at))


@dataclass(frozen=True, slots=True)
class ScenarioEvidence:
    """Exactly one win, loss/tie and no-fill scenario with total probability one."""

    schema_version: int
    scope: Scope
    proposal_sha256: str
    observed_at: datetime
    evidence_sha256: str
    status: EvidenceStatus
    scenarios: tuple[OutcomeScenario, ...]

    def __post_init__(self) -> None:
        _evidence_header(self)
        if (type(self.scenarios) is not tuple or len(self.scenarios) != 3
                or any(type(row) is not OutcomeScenario for row in self.scenarios)
                or tuple(row.kind for row in self.scenarios) != tuple(OutcomeKind)
                or sum((Fraction(row.probability) for row in self.scenarios), Fraction(0)) != 1):
            raise ValueError("Explicit ordered win/loss/no-fill outcomes must sum to one")

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_terminal_scenarios", **_wire(self)})


@dataclass(frozen=True, slots=True)
class GapEvidence:
    schema_version: int
    scope: Scope
    proposal_sha256: str
    observed_at: datetime
    evidence_sha256: str
    status: EvidenceStatus
    adverse_fill_price_aud: Decimal
    costs_aud: Decimal

    def __post_init__(self) -> None:
        _evidence_header(self)
        validate_decimal(self.adverse_fill_price_aud)
        validate_decimal(self.costs_aud)

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_adverse_gap", **_wire(self)})


@dataclass(frozen=True, slots=True)
class ProbabilityEvidence:
    """Asserted synthetic point and conservative bound, not model validation."""

    schema_version: int
    scope: Scope
    proposal_sha256: str
    observed_at: datetime
    evidence_sha256: str
    status: EvidenceStatus
    point_estimate: Decimal
    lower_bound: Decimal
    model_sha256: str
    calibration_sha256: str

    def __post_init__(self) -> None:
        _evidence_header(self)
        validate_decimal(self.point_estimate)
        validate_decimal(self.lower_bound)
        if not self.lower_bound <= self.point_estimate <= 1:
            raise ValueError("Invalid point estimate or conservative bound")
        _digest(self.model_sha256)
        _digest(self.calibration_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "paper_probability_evidence", **_wire(self)})


@dataclass(frozen=True, slots=True)
class RuleMetric:
    name: str
    value: Fraction

    def __post_init__(self) -> None:
        _identity(self.name)
        if type(self.value) is not Fraction:
            raise TypeError("Rule metrics must retain exact rational values")


@dataclass(frozen=True, slots=True)
class RuleReceipt:
    rule_id: RuleId
    status: RuleStatus
    applicability: RuleApplicability
    hard: bool
    evidence_sha256: tuple[str, ...]
    explanation: str
    metrics: tuple[RuleMetric, ...] = ()

    def __post_init__(self) -> None:
        if (type(self.rule_id) is not RuleId or type(self.status) is not RuleStatus
                or type(self.applicability) is not RuleApplicability or type(self.hard) is not bool):
            raise TypeError("Explicit rule identity, status, applicability and hardness required")
        if type(self.explanation) is not str or not self.explanation:
            raise ValueError("Explicit rule outcome explanation required")
        if (type(self.evidence_sha256) is not tuple
                or self.evidence_sha256 != tuple(sorted(set(self.evidence_sha256)))):
            raise ValueError("Rule evidence identities must be unique and sorted")
        for digest in self.evidence_sha256:
            _digest(digest)
        if self.status in (RuleStatus.PASS, RuleStatus.FAIL, RuleStatus.NOT_APPLICABLE):
            if not self.evidence_sha256:
                raise ValueError("Explicit evidence required for a resolved rule outcome")
        if (type(self.metrics) is not tuple or any(type(item) is not RuleMetric for item in self.metrics)
                or len({item.name for item in self.metrics}) != len(self.metrics)):
            raise ValueError("Rule metrics must be immutable and unique")

    def to_dict(self) -> dict[str, object]:
        return {"id": self.rule_id.value, "status": self.status.value,
                "applicability": self.applicability.value, "hard": self.hard,
                "evidence_sha256": self.evidence_sha256, "explanation": self.explanation,
                "metrics": [{"name": item.name, "exact": str(item.value)} for item in self.metrics]}


@dataclass(frozen=True, slots=True)
class RuleReport:
    """Complete immutable research receipt; never an actionable opportunity.

    Scope and check time are recoverable, typed and digest-bound independently
    from the rule catalog version. Earlier context-only report digests are not
    interchangeable with this explicit report schema.
    """

    schema_version: int
    rulebook_version: str
    rulebook_sha256: str
    context_sha256: str
    scope: Scope
    checked_at: datetime
    form: InstrumentForm
    receipts: tuple[RuleReceipt, ...]

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))
        if (type(self.rulebook_version) is not str or self.rulebook_version != RULEBOOK_VERSION
                or type(self.rulebook_sha256) is not str or self.rulebook_sha256 != RULEBOOK_SHA256):
            raise ValueError("Unrecognized professional rulebook")
        _digest(self.context_sha256)
        if type(self.form) is not InstrumentForm:
            raise TypeError("Explicit report instrument form required")
        if (type(self.receipts) is not tuple or any(type(row) is not RuleReceipt for row in self.receipts)
                or tuple(row.rule_id for row in self.receipts) != tuple(RuleId)):
            raise ValueError("Report must contain exactly one ordered receipt for every rule")
        for row in self.receipts:
            definition = _RULES[row.rule_id]
            if row.hard is not definition.hard:
                raise ValueError("Rule hardness cannot be changed")
            if self.context_sha256 not in row.evidence_sha256:
                raise ValueError("Rule receipt lacks the exact report context")
            if row.status is RuleStatus.PASS and not definition.fixture_pass_supported:
                raise ValueError("Unsupported rule cannot be asserted PASS")
            if row.status is RuleStatus.NOT_APPLICABLE:
                if (self.form is not InstrumentForm.LINEAR_SPOT or not definition.spot_not_applicable
                        or row.applicability is not RuleApplicability.NOT_APPLICABLE):
                    raise ValueError("Rule has no supported not-applicable exception")
            elif row.applicability is RuleApplicability.NOT_APPLICABLE:
                raise ValueError("Not-applicable justification does not match rule status")
            elif row.status is RuleStatus.PASS and row.applicability is not RuleApplicability.APPLICABLE:
                raise ValueError("Unknown applicability cannot pass")

    def receipt(self, rule_id: RuleId) -> RuleReceipt:
        if type(rule_id) is not RuleId:
            raise TypeError("Explicit rule identity required")
        return self.receipts[int(rule_id.value[2:]) - 1]

    @property
    def hard_rules_pass(self) -> bool:
        return all(not row.hard or row.status in (RuleStatus.PASS, RuleStatus.NOT_APPLICABLE)
                   for row in self.receipts)

    @property
    def actionable(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "professional_rule_report",
            "version": self.rulebook_version, "rulebook_sha256": self.rulebook_sha256,
            "context_sha256": self.context_sha256, "scope": _scope_wire(self.scope),
            "checked_at": self.checked_at, "form": self.form.value,
            "receipts": [row.to_dict() for row in self.receipts], "disposition": "research_only",
        })


def verify_rule_report(report: RuleReport, *, expected_report_digest: str,
                       expected_context_digest: str) -> bool:
    """Check a complete report against independently pinned content identities.

    This verifies content equality, not the origin or qualification of a
    caller's evidence. It cannot create an actionable result.
    """
    if type(report) is not RuleReport:
        raise TypeError("Validated professional-rule report required")
    _digest(expected_report_digest)
    _digest(expected_context_digest)
    return (hmac.compare_digest(report.sha256, expected_report_digest)
            and hmac.compare_digest(report.context_sha256, expected_context_digest))


def _fresh(stamp: datetime, now: datetime) -> bool:
    return timedelta(0) <= now - stamp <= _MAX_AGE


def _pin_status(actual: str | None, expected: str | None) -> RuleStatus:
    if expected is not None:
        _digest(expected)
    if actual is None or expected is None:
        return RuleStatus.UNQUALIFIED
    return RuleStatus.PASS if hmac.compare_digest(actual, expected) else RuleStatus.FAIL


def _independent_status(request: PaperRuleRequest, record: object | None,
                        actual: str | None, expected: str | None) -> RuleStatus:
    if (request.form is not InstrumentForm.LINEAR_SPOT
            or request.scope.environment is not Environment.PAPER
            or request.proposal.scope != request.scope):
        return RuleStatus.FAIL
    status = _pin_status(actual, expected)
    if status is not RuleStatus.PASS:
        return status
    if (record.scope != request.scope or record.proposal_sha256 != request.proposal_sha256
            or not _fresh(record.observed_at, request.checked_at)
            or record.status is EvidenceStatus.REVOKED):
        return RuleStatus.FAIL
    return RuleStatus.PASS if record.status is EvidenceStatus.VERIFIED else RuleStatus.UNQUALIFIED


def evaluate_professional_rules(
    request: PaperRuleRequest, *,
    snapshot_evidence: PaperRiskSnapshotEvidence | None = None,
    expected_snapshot_digest: str | None = None,
    exposure_evidence: ExposureEvidence | None = None,
    expected_exposure_digest: str | None = None,
    instrument: SpotInstrument | None = None,
    instrument_observed_at: datetime | None = None,
    expected_instrument_digest: str | None = None,
    scenarios: ScenarioEvidence | None = None, expected_scenarios_digest: str | None = None,
    gap: GapEvidence | None = None, expected_gap_digest: str | None = None,
    probability: ProbabilityEvidence | None = None, expected_probability_digest: str | None = None,
) -> RuleReport:
    """Recompute supported exact synthetic checks and retain all unresolved rules.

    Pin mismatches and proven violations fail; missing/unknown evidence stays
    unqualified. Caller-provided verification flags and digests are fixture
    assertions, never authenticated independent production evidence.
    """
    if type(request) is not PaperRuleRequest:
        raise TypeError("Validated paper rule request required")
    records = (
        (snapshot_evidence, PaperRiskSnapshotEvidence, expected_snapshot_digest),
        (exposure_evidence, ExposureEvidence, expected_exposure_digest),
        (instrument, SpotInstrument, expected_instrument_digest),
        (scenarios, ScenarioEvidence, expected_scenarios_digest),
        (gap, GapEvidence, expected_gap_digest),
        (probability, ProbabilityEvidence, expected_probability_digest),
    )
    actuals = []
    for record, kind, expected in records:
        if record is not None and type(record) is not kind:
            raise TypeError("Wrong independent rule evidence type")
        if expected is not None:
            _digest(expected)
        actuals.append(None if record is None else (
            canonical_hash(record.to_dict()) if kind is SpotInstrument else record.sha256))
    snapshot_hash, exposure_hash, instrument_hash, scenarios_hash, gap_hash, probability_hash = actuals
    observed = utc_time(instrument_observed_at) if instrument_observed_at is not None else None
    context = canonical_hash({
        "request_sha256": request.sha256, "rulebook_sha256": RULEBOOK_SHA256,
        "pins": [{"actual": actual, "expected": record[2]}
                 for actual, record in zip(actuals, records, strict=True)],
        "instrument_observed_at": observed,
    })

    rows = {}

    def put(rule: RuleId, status: RuleStatus, explanation: str, *,
            evidence: tuple[str | None, ...] = (), metrics: dict | None = None,
            applicability: RuleApplicability = RuleApplicability.APPLICABLE) -> None:
        rows[rule] = RuleReceipt(
            rule, status, applicability, True,
            tuple(sorted({context, *(item for item in evidence if item is not None)})),
            explanation,
            tuple(RuleMetric(name, Fraction(value)) for name, value in (metrics or {}).items()),
        )

    for definition in RULEBOOK:
        put(definition.rule_id, RuleStatus.UNQUALIFIED,
            f"Independent {definition.title.lower()} evidence is not qualified by this fixture.",
            applicability=(RuleApplicability.UNKNOWN if definition.rule_id is RuleId.PR18
                           else RuleApplicability.APPLICABLE))

    paper_spot = (request.scope.environment is Environment.PAPER
                  and request.proposal.scope == request.scope
                  and request.form is InstrumentForm.LINEAR_SPOT)
    proposal = request.proposal
    mandate = request.mandate
    now = request.checked_at
    snapshot_status = _pin_status(snapshot_hash, expected_snapshot_digest)
    exposure_status = _pin_status(exposure_hash, expected_exposure_digest)
    instrument_status = _pin_status(instrument_hash, expected_instrument_digest)
    state = risk = exposure = None
    if not paper_spot:
        snapshot_status = exposure_status = instrument_status = RuleStatus.FAIL
    if snapshot_status is RuleStatus.PASS:
        try:
            state = reconcile_snapshot(snapshot_evidence, expected_scope=request.scope,
                                       expected_revision=snapshot_evidence.revision,
                                       expected_digest=expected_snapshot_digest, now=now)
            risk = evaluate_paper(mandate, state, proposal, now)
        except ValueError:
            snapshot_status = RuleStatus.FAIL
    if exposure_status is RuleStatus.PASS:
        if snapshot_status is not RuleStatus.PASS:
            exposure_status = snapshot_status
        else:
            try:
                exposure = assess_exposure(
                    mandate, snapshot_evidence, exposure_evidence, proposal,
                    candidate_venue=request.venue, candidate_order_id=request.order_id,
                    expected_scope=request.scope, expected_revision=snapshot_evidence.revision,
                    expected_snapshot_digest=expected_snapshot_digest,
                    expected_exposure_digest=expected_exposure_digest, now=now,
                )
            except ValueError:
                exposure_status = RuleStatus.FAIL
    if instrument_status is RuleStatus.PASS:
        if observed is None:
            instrument_status = RuleStatus.UNQUALIFIED
        elif (instrument.symbol != proposal.symbol or instrument.venue != request.venue
              or not _fresh(observed, now)):
            instrument_status = RuleStatus.FAIL
        else:
            try:
                instrument.validate_price_quantity(proposal.entry_price_aud, proposal.quantity)
                instrument.validate_price_quantity(proposal.stop_price_aud, proposal.quantity)
            except ValueError:
                instrument_status = RuleStatus.FAIL

    base_reasons = set(risk.reasons) if risk is not None else set()
    exposure_reasons = set(exposure.reasons) if exposure is not None else set()
    financial_evidence = (snapshot_hash, exposure_hash)
    equity_metrics = ({"authorized_equity_aud": min(state.equity_aud, mandate.capital_aud)}
                      if state is not None else {})
    allocation_status = snapshot_status
    if Reason.CAPITAL_LIMIT in base_reasons:
        allocation_status = RuleStatus.FAIL
    put(RuleId.PR02, allocation_status,
        "Reconciled sleeve and exact min(allocation, equity) ceiling; no gain-based cap increase."
        if allocation_status is RuleStatus.PASS else "Current reconciled allocation unavailable or breached.",
        evidence=(snapshot_hash,), metrics=equity_metrics)
    financial_veto = bool(base_reasons.intersection({
        Reason.INSUFFICIENT_CASH, Reason.CAPITAL_LIMIT, Reason.AGGREGATE_RISK_LIMIT,
    }) or exposure_reasons.intersection({
        ExposureReason.PORTFOLIO_GROSS_LIMIT, ExposureReason.AGGREGATE_RISK_LIMIT,
        ExposureReason.CORRELATED_RISK_LIMIT,
    }))
    if snapshot_status is RuleStatus.FAIL or exposure_status is RuleStatus.FAIL or financial_veto:
        put(RuleId.PR01, RuleStatus.FAIL, "Capital, evidence or portfolio safety limit rejected.",
            evidence=financial_evidence, metrics=equity_metrics)

    gap_status = _independent_status(request, gap, gap_hash, expected_gap_digest)
    loss_metrics = {}
    if risk is not None:
        loss_metrics["planned_loss_aud"] = risk.planned_loss_aud
    if exposure is not None:
        loss_metrics["linked_planned_loss_aud"] = exposure.linked_planned_loss_aud
    if gap_status is RuleStatus.PASS:
        if gap.adverse_fill_price_aud > proposal.stop_price_aud or gap.costs_aud < proposal.cost_buffer_aud:
            gap_status = RuleStatus.FAIL
        else:
            loss_metrics["gap_loss_aud"] = (
                Fraction(proposal.quantity) * (Fraction(proposal.entry_price_aud)
                                               - Fraction(gap.adverse_fill_price_aud))
                + Fraction(gap.costs_aud))
    loss_fail = (Reason.PLANNED_LOSS_LIMIT in base_reasons
                 or ExposureReason.GROUP_LOSS_LIMIT in exposure_reasons)
    loss_status = (RuleStatus.FAIL if loss_fail or RuleStatus.FAIL in
                   (snapshot_status, exposure_status, gap_status) else
                   RuleStatus.PASS if all(status is RuleStatus.PASS for status in
                                          (snapshot_status, exposure_status, gap_status))
                   else RuleStatus.UNQUALIFIED)
    put(RuleId.PR03, loss_status,
        "Exact planned loss including cost and separate adverse gap scenario; stop is not a guarantee."
        if loss_status is RuleStatus.PASS else "Planned-loss cap or adverse-gap evidence unavailable or failed.",
        evidence=(*financial_evidence, gap_hash), metrics=loss_metrics)

    notional_fail = (Reason.NOTIONAL_LIMIT in base_reasons
                     or ExposureReason.GROUP_NOTIONAL_LIMIT in exposure_reasons)
    notional_status = RuleStatus.FAIL if notional_fail else exposure_status
    notional_metrics = ({"linked_notional_aud": exposure.linked_notional_aud,
                         "gross_notional_aud": exposure.gross_notional_aud}
                        if exposure is not None else {})
    put(RuleId.PR04, notional_status,
        "Exact full grouped notional and transitive split-order limit checked."
        if notional_status is RuleStatus.PASS else "Group notional limit or reconciled evidence failed or missing.",
        evidence=financial_evidence, metrics=notional_metrics)
    if (instrument_status is RuleStatus.FAIL or financial_veto or loss_fail or notional_fail
            or exposure_status is RuleStatus.FAIL or snapshot_status is RuleStatus.FAIL):
        put(RuleId.PR05, RuleStatus.FAIL, "Exact lattice, affordability or grouped sizing bound rejected.",
            evidence=(*financial_evidence, instrument_hash))
    else:
        put(RuleId.PR05, RuleStatus.UNQUALIFIED,
            "Lattice and affordability checks alone cannot establish strategy stop invalidation.",
            evidence=(*financial_evidence, instrument_hash))
    if (exposure_status is RuleStatus.FAIL or financial_veto or exposure_reasons):
        put(RuleId.PR07, RuleStatus.FAIL, "Open or pending portfolio exposure safety check rejected.",
            evidence=financial_evidence)
    if ExposureReason.CORRELATED_RISK_LIMIT in exposure_reasons or exposure_status is RuleStatus.FAIL:
        put(RuleId.PR28, RuleStatus.FAIL, "Correlation bucket or supporting evidence rejected.",
            evidence=financial_evidence)
    if ExposureReason.GROUP_NOTIONAL_LIMIT in exposure_reasons:
        put(RuleId.PR29, RuleStatus.FAIL, "Concentration exceeds linked notional limit.",
            evidence=financial_evidence)

    scenario_status = _independent_status(request, scenarios, scenarios_hash, expected_scenarios_digest)
    if scenario_status is RuleStatus.PASS:
        win, loss, no_fill = scenarios.scenarios
        net = sum((Fraction(row.probability) * row.net for row in scenarios.scenarios), Fraction(0))
        downside = max(-loss.net, -no_fill.net)
        put(RuleId.PR13, RuleStatus.PASS if net > 0 else RuleStatus.FAIL,
            "Exact probability-weighted net fixture expectancy including no-fill costs.",
            evidence=(scenarios_hash,), metrics={"expected_net_aud": net})
        reward_status = (RuleStatus.UNQUALIFIED if downside <= 0 else
                         RuleStatus.PASS if win.net >= 2 * downside else RuleStatus.FAIL)
        put(RuleId.PR12, reward_status,
            "Net fixture reward/loss 2:1 screening; no qualified exception applied.",
            evidence=(scenarios_hash,),
            metrics={"minimum_net_reward_aud": win.net, "maximum_net_loss_aud": downside})
    else:
        for rule in (RuleId.PR12, RuleId.PR13):
            put(rule, scenario_status, "Pinned, current complete terminal outcome scenarios unavailable.",
                evidence=(scenarios_hash,))

    temporal_fail = (not _fresh(proposal.observed_at, now) or now >= proposal.expires_at
                     or (observed is not None and not _fresh(observed, now))
                     or (snapshot_evidence is not None and not _fresh(snapshot_evidence.observed_at, now)))
    expiry_status = (RuleStatus.FAIL if temporal_fail or RuleStatus.FAIL in
                     (snapshot_status, instrument_status) else
                     RuleStatus.PASS if snapshot_status is instrument_status is RuleStatus.PASS
                     else RuleStatus.UNQUALIFIED)
    put(RuleId.PR16, expiry_status,
        "Explicit synthetic proposal expiry, observation and instrument freshness checked."
        if expiry_status is RuleStatus.PASS else "Synthetic proposal or supporting evidence is stale or unavailable.",
        evidence=(snapshot_hash, instrument_hash))
    if not paper_spot or instrument_status is RuleStatus.FAIL or financial_veto:
        put(RuleId.PR24, RuleStatus.FAIL, "Unsupported product, venue lattice or available-capital check failed.",
            evidence=(*financial_evidence, instrument_hash))

    for rule in _SPOT_NA:
        if paper_spot:
            put(rule, RuleStatus.NOT_APPLICABLE,
                "Explicit cash-funded paper linear spot fixture; no leverage, margin or derivative funding.",
                evidence=(request.sha256,), applicability=RuleApplicability.NOT_APPLICABLE)
        else:
            put(rule, RuleStatus.FAIL, "Unsupported non-paper or derivative contract cannot waive this rule.",
                evidence=(request.sha256,))

    probability_status = _independent_status(request, probability, probability_hash,
                                             expected_probability_digest)
    probability_metrics = {"point_estimate": proposal.win_probability,
                           "mandate_threshold": mandate.min_win_probability}
    if probability_status is RuleStatus.PASS:
        probability_metrics["lower_bound"] = probability.lower_bound
        if (probability.point_estimate != proposal.win_probability
                or probability.lower_bound < mandate.min_win_probability):
            probability_status = RuleStatus.FAIL
    if proposal.win_probability < mandate.min_win_probability:
        probability_status = RuleStatus.FAIL
    put(RuleId.PR33, RuleStatus.FAIL if probability_status is RuleStatus.FAIL else RuleStatus.UNQUALIFIED,
        "Point or conservative lower-bound threshold rejected."
        if probability_status is RuleStatus.FAIL else
        "Threshold arithmetic is not independent calibration, model validation or outcome qualification.",
        evidence=(probability_hash,), metrics=probability_metrics)
    put(RuleId.PR40, RuleStatus.PASS,
        "Unresolved and failed hard rules remain in research; no approval or execution is emitted.",
        evidence=(request.sha256,))
    return RuleReport(
        schema_version=1, rulebook_version=RULEBOOK_VERSION, rulebook_sha256=RULEBOOK_SHA256,
        context_sha256=context, scope=request.scope, checked_at=request.checked_at,
        form=request.form, receipts=tuple(rows[rule] for rule in RuleId),
    )

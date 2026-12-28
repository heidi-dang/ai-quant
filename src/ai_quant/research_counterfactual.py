"""Descriptive, synthetic no-trade comparisons, never realized accounting.

The interval is a rectangle of hypothetical fill, price and per-base cost
assumptions, not a statistical confidence interval or a causal estimator.
All inputs and their hashes are caller-supplied fixture material. They cannot
authenticate a real event, establish overlap or confer trading authority.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.market_data import SyntheticStream


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_HORIZON = timedelta(days=7)


class CandidateDisposition(Enum):
    DECLINED = "declined-unexecuted"
    MISSED = "missed-unexecuted"


class ComparisonClaim(Enum):
    DESCRIPTIVE = "descriptive-simulation-only"
    CAUSAL = "causal"
    OFF_POLICY = "off-policy"
    OVERLAP = "selection-overlap"


class CounterfactualStatus(Enum):
    DESCRIPTIVE = "descriptive-hypothetical-interval"
    ABSTAIN = "abstain"


class CounterfactualReason(Enum):
    MISSING = "missing-hypothetical-evidence"
    PIN_MISMATCH = "content-pin-mismatch"
    CONTEXT_MISMATCH = "decision-scope-stream-or-schedule-mismatch"
    NOT_AVAILABLE = "post-decision-evidence-not-yet-available"
    EVIDENCE_REUSED = "decision-and-hypothetical-evidence-not-distinct"
    ENTRY_LIMIT = "declared-entry-limit-exceeded"
    COST_LIMIT = "declared-conservative-cost-floor-not-met"
    QUANTITY_LIMIT = "declared-quantity-limit-exceeded"
    CAPITAL_LIMIT = "declared-available-capital-exceeded"


def _digest(value: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError("Explicit canonical SHA-256 required")


def _context(scope: Scope, stream: SyntheticStream) -> None:
    if (type(scope) is not Scope or scope.environment not in
            (Environment.HISTORICAL, Environment.PAPER)
            or type(stream) is not SyntheticStream or not stream.instrument.endswith("/AUD")):
        raise ValueError("Explicit synthetic historical or paper AUD scope required")


def _wire_context(scope: Scope, stream: SyntheticStream) -> dict:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value,
            "stream": [stream.dataset_id, stream.venue, stream.instrument]}


@dataclass(frozen=True, slots=True)
class CounterfactualDecision:
    """Immutable, unexecuted decision with a predeclared simulation envelope.

    Capital means the declared available sleeve capacity at decision time,
    not an account balance. The entry and horizon schedule is fixed before
    subsequent observations. Neither the plan nor its evaluation reserves it.
    """

    scope: Scope
    stream: SyntheticStream
    candidate_id: str
    disposition: CandidateDisposition
    decision_at: datetime
    entry_at: datetime
    horizon_end: datetime
    decision_evidence_sha256: str
    target_base: Decimal
    max_entry_aud: Decimal
    cost_floor_aud_per_base: Decimal
    capital_aud: Decimal
    logged_propensity: Decimal | None
    propensity_evidence_sha256: str | None

    def __post_init__(self) -> None:
        _context(self.scope, self.stream)
        if type(self.candidate_id) is not str or _ID.fullmatch(self.candidate_id) is None:
            raise ValueError("Explicit bounded candidate identity required")
        if type(self.disposition) is not CandidateDisposition:
            raise TypeError("Only explicitly unexecuted dispositions supported")
        _digest(self.decision_evidence_sha256)
        decision, entry, end = (utc_time(value) for value in
                                (self.decision_at, self.entry_at, self.horizon_end))
        if not decision < entry < end or end - decision > _MAX_HORIZON:
            raise ValueError("Predeclared bounded post-decision entry and horizon required")
        for field, value in (("decision_at", decision), ("entry_at", entry), ("horizon_end", end)):
            object.__setattr__(self, field, value)
        validate_decimal(self.target_base, positive=True)
        validate_decimal(self.max_entry_aud, positive=True)
        validate_decimal(self.cost_floor_aud_per_base)
        validate_decimal(self.capital_aud)
        if (self.logged_propensity is None) != (self.propensity_evidence_sha256 is None):
            raise ValueError("Logged propensity requires its own decision-time evidence")
        if self.logged_propensity is not None:
            validate_decimal(self.logged_propensity)
            if self.logged_propensity > 1:
                raise ValueError("Propensity must lie in [0, 1]")
            _digest(self.propensity_evidence_sha256)
            if self.propensity_evidence_sha256 == self.decision_evidence_sha256:
                raise ValueError("Independent propensity evidence must differ from decision evidence")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-counterfactual-decision-v1",
            "context": _wire_context(self.scope, self.stream),
            "candidate_id": self.candidate_id, "disposition": self.disposition.value,
            "decision_at": self.decision_at, "entry_at": self.entry_at,
            "horizon_end": self.horizon_end, "decision_evidence_sha256": self.decision_evidence_sha256,
            "target_base": self.target_base, "max_entry_aud": self.max_entry_aud,
            "cost_floor_aud_per_base": self.cost_floor_aud_per_base, "capital_aud": self.capital_aud,
            "logged_propensity": self.logged_propensity,
            "propensity_evidence_sha256": self.propensity_evidence_sha256,
        })


@dataclass(frozen=True, slots=True)
class CounterfactualEvidence:
    """Post-decision invented bounds at the frozen entry and exit schedule.

    Fill quantity includes zero if non-fill remains possible. Price and cost
    assumptions are AUD per base unit; costs include all hypothetical impact
    and round-trip charges. No trade or actual fill receipt may be supplied.
    Observed_at is the time the complete post-horizon fixture was available.
    """

    scope: Scope
    stream: SyntheticStream
    decision_sha256: str
    entry_at: datetime
    horizon_end: datetime
    observed_at: datetime
    source_sha256: str
    fill_low_base: Decimal
    fill_high_base: Decimal
    entry_low_aud: Decimal
    entry_high_aud: Decimal
    exit_low_aud: Decimal
    exit_high_aud: Decimal
    cost_low_aud_per_base: Decimal
    cost_high_aud_per_base: Decimal

    def __post_init__(self) -> None:
        _context(self.scope, self.stream)
        _digest(self.decision_sha256)
        _digest(self.source_sha256)
        entry, end, observed = (utc_time(value) for value in
                                (self.entry_at, self.horizon_end, self.observed_at))
        if not entry < end <= observed or end - entry > _MAX_HORIZON:
            raise ValueError("Complete bounded hypothetical observation required")
        for field, value in (("entry_at",entry),("horizon_end",end),("observed_at",observed)):
            object.__setattr__(self, field, value)
        for low, high, positive in (
            (self.fill_low_base,self.fill_high_base,False),
            (self.entry_low_aud,self.entry_high_aud,True),
            (self.exit_low_aud,self.exit_high_aud,False),
            (self.cost_low_aud_per_base,self.cost_high_aud_per_base,False),
        ):
            validate_decimal(low, positive=positive)
            validate_decimal(high, positive=positive)
            if low > high:
                raise ValueError("Hypothetical lower bound exceeds upper bound")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-counterfactual-evidence-v1",
            "context": _wire_context(self.scope, self.stream),
            "decision_sha256": self.decision_sha256, "source_sha256": self.source_sha256,
            "entry_at": self.entry_at, "horizon_end": self.horizon_end,
            "observed_at": self.observed_at,
            "fill_base": [self.fill_low_base,self.fill_high_base],
            "entry_aud_per_base": [self.entry_low_aud,self.entry_high_aud],
            "exit_aud_per_base": [self.exit_low_aud,self.exit_high_aud],
            "cost_aud_per_base": [self.cost_low_aud_per_base,self.cost_high_aud_per_base],
        })


def _ratio(value: Fraction) -> list[str]:
    return [str(value.numerator),str(value.denominator)]


@dataclass(frozen=True, slots=True)
class CounterfactualComparison:
    """Descriptive bounds for one candidate, not an aggregate portfolio result."""

    status: CounterfactualStatus
    reasons: tuple[CounterfactualReason, ...]
    decision_sha256: str
    evidence_sha256: str | None
    expected_decision_sha256: str
    expected_evidence_sha256: str | None
    decision_at: datetime
    checked_at: datetime
    hypothetical_fill_base: tuple[Decimal, Decimal] | None
    hypothetical_net_aud: tuple[Fraction, Fraction] | None

    @property
    def no_trade_net_aud(self) -> Fraction:
        return Fraction(0)

    @property
    def actual_candidate_net_aud(self) -> Fraction | None:
        # Only an already-observed, correctly pinned unexecuted candidate
        # can have a zero contribution attributed. Never an account claim.
        if (self.checked_at < self.decision_at
                or self.decision_sha256 != self.expected_decision_sha256
                or self.evidence_sha256 != self.expected_evidence_sha256):
            return None
        return Fraction(0)

    @property
    def actual_win(self) -> bool | None:
        return None if self.actual_candidate_net_aud is None else False

    @property
    def balance_changed(self) -> bool:
        return False

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def causal_estimate(self) -> bool:
        return False

    @property
    def selection_overlap_established(self) -> bool:
        return False

    @property
    def selection_bias_unresolved(self) -> bool:
        return True

    @property
    def hypothetical_only(self) -> bool:
        return True

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema": "synthetic-counterfactual-comparison-v1",
            "status": self.status.value, "reasons": [reason.value for reason in self.reasons],
            "decision_sha256": self.decision_sha256, "evidence_sha256": self.evidence_sha256,
            "expected_decision_sha256": self.expected_decision_sha256,
            "expected_evidence_sha256": self.expected_evidence_sha256,
            "decision_at": self.decision_at, "checked_at": self.checked_at,
            "hypothetical_fill_base": self.hypothetical_fill_base,
            "hypothetical_net_aud": None if self.hypothetical_net_aud is None else
                [_ratio(value) for value in self.hypothetical_net_aud],
            "no_trade_net_aud": "0",
            "actual_candidate_net_aud": None if self.actual_candidate_net_aud is None else "0",
            "actual_win": self.actual_win,
            "balance_changed": False, "causal_estimate": False,
            "selection_overlap_established": False, "model_promoted": False,
            "execution_authorized": False, "selection_bias_unresolved": True,
            "hypothetical_only": True,
        })


def compare_no_trade(*, decision: CounterfactualDecision,
                     evidence: CounterfactualEvidence | None,
                     expected_decision_sha256: str, expected_evidence_sha256: str | None,
                     checked_at: datetime, claim: ComparisonClaim) -> CounterfactualComparison:
    """Compare an unexecuted candidate with no trade without imputing real fills.

    The interval is the exact minimum and maximum net contribution across
    the declared rectangular assumptions. No propensity, however recorded,
    can establish selection overlap, statistical confidence or causal effect.
    The declared capacity and price/cost bounds are not mandate or risk
    qualification, and separate candidates cannot be summed as a portfolio.
    """
    if (type(decision) is not CounterfactualDecision
            or evidence is not None and type(evidence) is not CounterfactualEvidence):
        raise TypeError("Explicit synthetic decision and optional hypothetical evidence required")
    if claim is not ComparisonClaim.DESCRIPTIVE:
        raise ValueError("Only descriptive simulation is supported; attribution is not identified")
    _digest(expected_decision_sha256)
    if expected_evidence_sha256 is not None:
        _digest(expected_evidence_sha256)
    checked = utc_time(checked_at)
    decision_pin = decision.sha256
    evidence_pin = None if evidence is None else evidence.sha256
    reasons = []

    def abstain():
        return CounterfactualComparison(CounterfactualStatus.ABSTAIN,tuple(reasons),
                                        decision_pin,evidence_pin,expected_decision_sha256,
                                        expected_evidence_sha256,decision.decision_at,checked,None,None)

    if decision_pin != expected_decision_sha256 or evidence_pin != expected_evidence_sha256:
        reasons.append(CounterfactualReason.PIN_MISMATCH)
    if checked < decision.horizon_end:
        reasons.append(CounterfactualReason.NOT_AVAILABLE)
    if evidence is None:
        reasons.append(CounterfactualReason.MISSING)
        return abstain()
    if (evidence.scope,evidence.stream,evidence.decision_sha256,evidence.entry_at,evidence.horizon_end) != (
            decision.scope,decision.stream,decision_pin,decision.entry_at,decision.horizon_end):
        reasons.append(CounterfactualReason.CONTEXT_MISMATCH)
    if evidence.source_sha256 in (decision.decision_evidence_sha256,
                                  decision.propensity_evidence_sha256):
        reasons.append(CounterfactualReason.EVIDENCE_REUSED)
    if checked < evidence.observed_at and CounterfactualReason.NOT_AVAILABLE not in reasons:
        reasons.append(CounterfactualReason.NOT_AVAILABLE)
    if evidence.entry_high_aud > decision.max_entry_aud:
        reasons.append(CounterfactualReason.ENTRY_LIMIT)
    if evidence.cost_low_aud_per_base < decision.cost_floor_aud_per_base:
        reasons.append(CounterfactualReason.COST_LIMIT)
    if evidence.fill_high_base > decision.target_base:
        reasons.append(CounterfactualReason.QUANTITY_LIMIT)
    if Fraction(evidence.fill_high_base) * (Fraction(evidence.entry_high_aud) +
            Fraction(evidence.cost_high_aud_per_base)) > Fraction(decision.capital_aud):
        reasons.append(CounterfactualReason.CAPITAL_LIMIT)
    if reasons:
        return abstain()
    fill = (evidence.fill_low_base,evidence.fill_high_base)
    margin_low = (Fraction(evidence.exit_low_aud) - Fraction(evidence.entry_high_aud)
                  - Fraction(evidence.cost_high_aud_per_base))
    margin_high = (Fraction(evidence.exit_high_aud) - Fraction(evidence.entry_low_aud)
                   - Fraction(evidence.cost_low_aud_per_base))
    corners = tuple(Fraction(quantity)*margin for quantity in fill
                    for margin in (margin_low,margin_high))
    return CounterfactualComparison(CounterfactualStatus.DESCRIPTIVE,(),decision_pin,evidence_pin,
                                    expected_decision_sha256,expected_evidence_sha256,
                                    decision.decision_at,checked,fill,(min(corners),max(corners)))

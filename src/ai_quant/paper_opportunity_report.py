"""Immutable synthetic opportunity-report receipt for WP52/G34.

This module composes existing typed rule, strategy, uncertainty and depth
receipts into one research-only report. Every component is required to match
caller-supplied exact SHA-256 pins, and the report is bound to a normalized
UTC cutoff and explicit contrarian risks. Missing/unqualified and failed rule
IDs are exposed directly for inspection.

The declared report scope is bound to the rule report. Strategy, uncertainty
and depth receipts do not carry recoverable scope fields, so this module
does not infer or claim cross-receipt scope equivalence. Content pins attest to fixture
values only; they do not authenticate model quality, promote a strategy, or
create an order, authorization, reservation or trading capability.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal
from ai_quant.professional_rules import (
    RuleId, RuleReport, RuleStatus, verify_rule_report,
)
from ai_quant.research_depth_cost import (
    DepthCostReceipt, DepthReason, DepthSlice, DepthStatus, depth_receipt_digest,
)
from ai_quant.research_uncertainty import (
    BlockSupport, BootstrapReport, BootstrapStatus, UncertaintyReceipt, uncertainty_receipt_digest,
)
from ai_quant.research_validation import ValidationStatus
from ai_quant.strategy_contract import (
    StrategyEvaluation, StrategyReason, StrategyStatus,
)


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_STATEMENT = 1024
_MAX_RISKS = 64
_MAX_VERSION = 2**63 - 1


class OpportunityReportError(ValueError):
    """Opportunity-report evidence is mismatched, stale or inconsistent."""


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Explicit bounded identity required")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 digest is required")


def _optional_digest(value: str | None) -> None:
    if value is not None:
        _digest(value)


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope:
        raise TypeError("An explicit report scope is required")
    if scope.environment not in (Environment.PAPER, Environment.HISTORICAL):
        raise ValueError("Only synthetic paper or historical research scope is supported")


@dataclass(frozen=True, slots=True)
class ContrarianRisk:
    """One explicit, evidence-linked counterargument retained in the report."""

    risk_id: str
    statement: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        _identity(self.risk_id)
        if type(self.statement) is not str:
            raise TypeError("Contrarian risk statement must be text")
        if not self.statement.strip() or len(self.statement) > _MAX_STATEMENT:
            raise ValueError("Contrarian risk statement must be bounded nonempty text")
        _digest(self.evidence_sha256)

    def to_dict(self) -> dict[str, str]:
        return {
            "risk_id": self.risk_id,
            "statement": self.statement,
            "evidence_sha256": self.evidence_sha256,
        }


@dataclass(frozen=True, slots=True)
class OpportunityPins:
    """Exact caller-supplied digest pins for every composed evidence receipt."""

    rule_report_sha256: str
    rule_context_sha256: str
    strategy_sha256: str
    strategy_frame_sha256: str | None
    strategy_evaluation_sha256: str
    uncertainty_provenance_sha256: str
    depth_provenance_sha256: str

    def __post_init__(self) -> None:
        for name in (
            "rule_report_sha256", "rule_context_sha256", "strategy_sha256",
            "strategy_evaluation_sha256", "uncertainty_provenance_sha256",
            "depth_provenance_sha256",
        ):
            _digest(getattr(self, name))
        _optional_digest(self.strategy_frame_sha256)

    def to_dict(self) -> dict[str, str | None]:
        return {
            "rule_report_sha256": self.rule_report_sha256,
            "rule_context_sha256": self.rule_context_sha256,
            "strategy_sha256": self.strategy_sha256,
            "strategy_frame_sha256": self.strategy_frame_sha256,
            "strategy_evaluation_sha256": self.strategy_evaluation_sha256,
            "uncertainty_provenance_sha256": self.uncertainty_provenance_sha256,
            "depth_provenance_sha256": self.depth_provenance_sha256,
        }


def _validate_risks(risks: tuple[ContrarianRisk, ...]) -> None:
    if type(risks) is not tuple:
        raise TypeError("Explicit immutable contrarian-risk tuple required")
    if not 0 < len(risks) <= _MAX_RISKS:
        raise ValueError("At least one bounded explicit contrarian risk is required")
    if any(type(risk) is not ContrarianRisk for risk in risks):
        raise TypeError("Typed contrarian-risk entries required")
    identifiers = tuple(risk.risk_id for risk in risks)
    if len(set(identifiers)) != len(identifiers) or identifiers != tuple(sorted(identifiers)):
        raise ValueError("Contrarian risks must have unique sorted identities")


def _receipt_time(value: datetime) -> datetime:
    # Evaluators emit canonical UTC. Retaining arbitrary tzinfo objects would
    # make an ostensibly immutable nested receipt depend on mutable state.
    if type(value) is not datetime or value.tzinfo is not timezone.utc or value.fold != 0:
        raise ValueError("Nested receipt requires canonical immutable UTC timestamp")
    return value


def _validate_strategy(evaluation: StrategyEvaluation) -> None:
    _digest(evaluation.strategy_sha256)
    _optional_digest(evaluation.expected_strategy_sha256)
    _optional_digest(evaluation.frame_sha256)
    _optional_digest(evaluation.expected_frame_sha256)
    decision_at = _receipt_time(evaluation.decision_at)
    if evaluation.holding_since is not None:
        holding = _receipt_time(evaluation.holding_since)
        if holding > decision_at:
            raise ValueError("Strategy holding time cannot follow decision time")
    if type(evaluation.status) is not StrategyStatus:
        raise TypeError("Typed strategy status required")
    if (type(evaluation.reasons) is not tuple
            or any(type(reason) is not StrategyReason for reason in evaluation.reasons)):
        raise TypeError("Typed strategy reasons required")
    for name in ("entry", "invalidation", "exit"):
        value = getattr(evaluation, name)
        if value is not None and type(value) is not bool:
            raise TypeError("Strategy decisions must be explicit booleans or unknown")


def _validate_support(support: BlockSupport) -> None:
    if type(support) is not BlockSupport:
        raise TypeError("Typed block support required")
    for name in ("observations", "filled", "no_fill", "wins",
                 "block_length", "effective_support_proxy"):
        value = getattr(support, name)
        if type(value) is not int or value < 0:
            raise ValueError("Block support counts must be nonnegative integers")
    if support.filled + support.no_fill != support.observations:
        raise ValueError("Block support outcomes do not match observation count")


def _validate_bootstrap(report: BootstrapReport) -> None:
    if type(report) is not BootstrapReport:
        raise TypeError("Typed bootstrap report required")
    if type(report.status) is not BootstrapStatus:
        raise TypeError("Typed bootstrap status required")
    _validate_support(report.support)
    for name in ("point_rate", "lower", "upper", "one_sided_lower"):
        value = getattr(report, name)
        if value is not None:
            if type(value) is not Decimal or not value.is_finite():
                raise TypeError("Bootstrap rates must be finite Decimal values")
            if (not Decimal(0) <= value <= Decimal(1) or value.is_signed()
                    or not -12 <= value.as_tuple().exponent <= 0):
                raise ValueError("Bootstrap rate must lie in [0, 1] with at most twelve decimal places")
    for name in ("completed_resamples", "zero_fill_resamples"):
        value = getattr(report, name)
        if type(value) is not int or value < 0:
            raise ValueError("Bootstrap resample counts must be nonnegative integers")


def _validate_uncertainty(receipt: UncertaintyReceipt) -> None:
    if (type(receipt.definition) is not str or not receipt.definition.strip()
            or len(receipt.definition) > _MAX_STATEMENT):
        raise ValueError("Explicit uncertainty definition required")
    for name in ("plan_sha256", "split_sha256", "dataset_sha256",
                 "outcomes_sha256", "provenance_sha256"):
        _digest(getattr(receipt, name))
    _receipt_time(receipt.evaluated_at)
    if type(receipt.split_status) is not ValidationStatus:
        raise TypeError("Typed validation split status required")
    _validate_support(receipt.training)
    _validate_bootstrap(receipt.validation)
    _validate_bootstrap(receipt.holdout)


def _validate_depth(receipt: DepthCostReceipt) -> None:
    if type(receipt.status) is not DepthStatus:
        raise TypeError("Typed depth status required")
    if type(receipt.reason) is not DepthReason:
        raise TypeError("Typed depth reason required")
    _receipt_time(receipt.cutoff)
    for name in ("view_sha256", "plan_sha256", "provenance_sha256"):
        _digest(getattr(receipt, name))
    validate_decimal(receipt.requested_base, positive=True)
    for name in (
        "filled_base", "unfilled_base", "gross_notional_aud", "fees_aud",
        "total_cost_aud", "cash_remaining_aud", "reference_ask_aud",
        "worst_price_aud", "average_price_aud", "worst_slippage_bps",
    ):
        value = getattr(receipt, name)
        if value is not None:
            validate_decimal(value)
    if (type(receipt.slices) is not tuple
            or any(type(row) is not DepthSlice for row in receipt.slices)):
        raise TypeError("Typed immutable depth slices required")
    for row in receipt.slices:
        validate_decimal(row.price_aud, positive=True)
        validate_decimal(row.quantity_base, positive=True)
        validate_decimal(row.notional_aud)
        validate_decimal(row.fee_aud)


def _compare_digest(actual: str, expected: str, label: str) -> None:
    if not hmac.compare_digest(actual, expected):
        raise OpportunityReportError(f"{label} does not match its exact digest pin")


def _compare_optional_digest(actual: str | None, expected: str | None,
                             label: str) -> None:
    if actual is None or expected is None:
        if actual is not None or expected is not None:
            raise OpportunityReportError(f"{label} does not match its exact digest pin")
        return
    _compare_digest(actual, expected, label)


@dataclass(frozen=True, slots=True)
class OpportunityReport:
    """Immutable, non-actionable receipt for one synthetic opportunity.

    The report retains the exact typed evidence objects, their caller pins,
    the explicit UTC cutoff and contrarian risks. Rule failures and missing
    or unqualified rule evidence are always visible. No method here grants
    promotion, authorization or trading permission, and `actionable` is
    unconditionally false.
    """

    schema_version: int
    report_id: str
    report_version: int
    scope: Scope
    cutoff: datetime
    pins: OpportunityPins
    rule_report: RuleReport
    strategy: StrategyEvaluation
    uncertainty: UncertaintyReceipt
    depth: DepthCostReceipt
    contrarian_risks: tuple[ContrarianRisk, ...]

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported opportunity-report schema version")
        _identity(self.report_id)
        if (type(self.report_version) is not int
                or not 1 <= self.report_version <= _MAX_VERSION):
            raise ValueError("Explicit positive bounded report version required")
        _scope(self.scope)
        cutoff = utc_time(self.cutoff)
        object.__setattr__(self, "cutoff", cutoff.replace(tzinfo=timezone.utc, fold=0))
        if type(self.pins) is not OpportunityPins:
            raise TypeError("Explicit exact opportunity evidence pins required")
        if type(self.rule_report) is not RuleReport:
            raise TypeError("Validated professional-rule report required")
        if type(self.strategy) is not StrategyEvaluation:
            raise TypeError("Typed strategy evaluation evidence required")
        if type(self.uncertainty) is not UncertaintyReceipt:
            raise TypeError("Typed uncertainty receipt required")
        if type(self.depth) is not DepthCostReceipt:
            raise TypeError("Typed depth-cost receipt required")
        _validate_risks(self.contrarian_risks)
        _validate_strategy(self.strategy)
        _validate_uncertainty(self.uncertainty)
        _validate_depth(self.depth)

        if self.rule_report.scope != self.scope:
            raise OpportunityReportError("Rule report scope differs from opportunity scope")
        if self.rule_report.checked_at > self.cutoff:
            raise OpportunityReportError("Rule report evidence follows the report cutoff")
        if utc_time(self.strategy.decision_at) > self.cutoff:
            raise OpportunityReportError("Strategy evidence follows the report cutoff")
        if utc_time(self.uncertainty.evaluated_at) > self.cutoff:
            raise OpportunityReportError("Uncertainty evidence follows the report cutoff")
        if utc_time(self.depth.cutoff) > self.cutoff:
            raise OpportunityReportError("Depth evidence follows the report cutoff")

        if not verify_rule_report(
            self.rule_report,
            expected_report_digest=self.pins.rule_report_sha256,
            expected_context_digest=self.pins.rule_context_sha256,
        ):
            raise OpportunityReportError("Rule report does not match its exact digest pins")
        _compare_digest(self.strategy.sha256, self.pins.strategy_evaluation_sha256,
                        "Strategy evaluation")
        _compare_digest(self.strategy.strategy_sha256, self.pins.strategy_sha256,
                        "Strategy specification")
        _compare_optional_digest(self.strategy.frame_sha256, self.pins.strategy_frame_sha256,
                                 "Strategy evidence frame")
        _compare_digest(uncertainty_receipt_digest(self.uncertainty),
                        self.uncertainty.provenance_sha256, "Uncertainty receipt content")
        _compare_digest(depth_receipt_digest(self.depth),
                        self.depth.provenance_sha256, "Depth-cost receipt content")
        _compare_digest(self.uncertainty.provenance_sha256,
                        self.pins.uncertainty_provenance_sha256, "Uncertainty receipt")
        _compare_digest(self.depth.provenance_sha256, self.pins.depth_provenance_sha256,
                        "Depth-cost receipt")

    @property
    def failed_rules(self) -> tuple[RuleId, ...]:
        return tuple(row.rule_id for row in self.rule_report.receipts
                     if row.status is RuleStatus.FAIL)

    @property
    def missing_rules(self) -> tuple[RuleId, ...]:
        """Rule IDs whose applicable evidence is missing or unqualified."""
        return tuple(row.rule_id for row in self.rule_report.receipts
                     if row.status is RuleStatus.UNQUALIFIED)

    @property
    def passed_rules(self) -> tuple[RuleId, ...]:
        return tuple(row.rule_id for row in self.rule_report.receipts
                     if row.status is RuleStatus.PASS)

    @property
    def not_applicable_rules(self) -> tuple[RuleId, ...]:
        return tuple(row.rule_id for row in self.rule_report.receipts
                     if row.status is RuleStatus.NOT_APPLICABLE)

    @property
    def actionable(self) -> bool:
        return False

    @property
    def model_promoted(self) -> bool:
        return False

    @property
    def research_only(self) -> bool:
        return True

    @property
    def sha256(self) -> str:
        scope = {"sleeve": self.scope.sleeve, "environment": self.scope.environment.value}
        return canonical_hash({
            "kind": "synthetic_paper_opportunity_report",
            "schema_version": self.schema_version,
            "report_id": self.report_id,
            "report_version": self.report_version,
            "scope": scope,
            "cutoff": self.cutoff,
            "pins": self.pins.to_dict(),
            "evidence": {
                "rulebook_version": self.rule_report.rulebook_version,
                "rulebook_sha256": self.rule_report.rulebook_sha256,
                "rule_report_sha256": self.rule_report.sha256,
                "rule_context_sha256": self.rule_report.context_sha256,
                "strategy_evaluation_sha256": self.strategy.sha256,
                "strategy_sha256": self.strategy.strategy_sha256,
                "strategy_frame_sha256": self.strategy.frame_sha256,
                "uncertainty_provenance_sha256": self.uncertainty.provenance_sha256,
                "depth_provenance_sha256": self.depth.provenance_sha256,
            },
            "rules": {
                "failed": [rule.value for rule in self.failed_rules],
                "missing": [rule.value for rule in self.missing_rules],
                "passed": [rule.value for rule in self.passed_rules],
                "not_applicable": [rule.value for rule in self.not_applicable_rules],
            },
            "contrarian_risks": [risk.to_dict() for risk in self.contrarian_risks],
            "disposition": "research_only",
            "actionable": False,
            "model_promoted": False,
            "trading": False,
        })


def build_opportunity_report(
    *,
    report_id: str,
    report_version: int,
    scope: Scope,
    cutoff: datetime,
    rule_report: RuleReport,
    strategy: StrategyEvaluation,
    uncertainty: UncertaintyReceipt,
    depth: DepthCostReceipt,
    pins: OpportunityPins,
    contrarian_risks: tuple[ContrarianRisk, ...],
) -> OpportunityReport:
    """Build an immutable, non-actionable synthetic opportunity-report receipt."""
    return OpportunityReport(
        1, report_id, report_version, scope, cutoff, pins, rule_report,
        strategy, uncertainty, depth, contrarian_risks,
    )


def verify_opportunity_report(report: OpportunityReport, *,
                              expected_report_sha256: str) -> bool:
    """Compare a constructed report against an independently pinned digest."""
    if type(report) is not OpportunityReport:
        raise TypeError("Validated opportunity report required")
    _digest(expected_report_sha256)
    return hmac.compare_digest(report.sha256, expected_report_sha256)

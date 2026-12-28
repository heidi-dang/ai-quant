"""Offline policy reference for the roadmap's 48 research-facing tools.

The registry declares contracts, not installed endpoints. It grants no
financial mutation, account entitlement, runtime identity, or tunnel access.
The future service must supply an independently authenticated session, a
verified capability configuration and bounded typed request validation.
"""

from dataclasses import dataclass
from enum import Enum

from ai_quant.domain import Environment, Scope


class Operation(Enum):
    READ = "read"
    RESEARCH_JOB = "research_job"
    REVIEW_RECORD = "review_record"


class ResearchRole(Enum):
    READER = "reader"
    RESEARCHER = "researcher"


class PolicyStatus(Enum):
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    ALLOWED = "allowed"


@dataclass(frozen=True, slots=True)
class ToolContract:
    name: str
    operation: Operation
    environments: frozenset[Environment]


_H = Environment.HISTORICAL
_P = Environment.PAPER
_HP = frozenset((_H, _P))
_PAPER = frozenset((_P,))
_NONE = frozenset()
# Ordered exact public design catalogue. The account-dependent capabilities
# intentionally have no admitted environment in this offline candidate.
_ROWS = (
    ("market_scan", Operation.RESEARCH_JOB, _HP),
    ("market_snapshot", Operation.READ, _HP),
    ("market_candles", Operation.READ, _HP),
    ("market_depth", Operation.READ, _HP),
    ("exchange_compare", Operation.RESEARCH_JOB, _HP),
    ("instrument_details", Operation.READ, _HP),
    ("market_regime", Operation.RESEARCH_JOB, _HP),
    ("market_health", Operation.READ, _HP),
    ("research_summary", Operation.RESEARCH_JOB, _HP),
    ("indicator_analysis", Operation.RESEARCH_JOB, _HP),
    ("probability_evaluate", Operation.RESEARCH_JOB, _HP),
    ("strategy_list", Operation.READ, _HP),
    ("strategy_evaluate", Operation.RESEARCH_JOB, _HP),
    ("backtest_request", Operation.RESEARCH_JOB, _HP),
    ("experiment_status", Operation.READ, _HP),
    ("model_calibration", Operation.READ, _HP),
    ("opportunity_list", Operation.READ, _HP),
    ("opportunity_get", Operation.READ, _HP),
    ("opportunity_explain", Operation.READ, _HP),
    ("opportunity_counterargument", Operation.RESEARCH_JOB, _HP),
    ("opportunity_simulate", Operation.RESEARCH_JOB, _HP),
    ("opportunity_compare", Operation.READ, _HP),
    ("opportunity_status", Operation.READ, _HP),
    ("opportunity_watch", Operation.RESEARCH_JOB, _HP),
    ("portfolio_snapshot", Operation.READ, _PAPER),
    ("exposure_report", Operation.READ, _PAPER),
    ("performance_report", Operation.READ, _HP),
    ("risk_assess", Operation.RESEARCH_JOB, _PAPER),
    ("position_list", Operation.READ, _PAPER),
    ("order_status", Operation.READ, _PAPER),
    ("funding_status", Operation.READ, _NONE),
    ("earn_products", Operation.READ, _NONE),
    ("paper_portfolio", Operation.READ, _PAPER),
    ("paper_simulation_request", Operation.RESEARCH_JOB, _PAPER),
    ("paper_trade_history", Operation.READ, _PAPER),
    ("demo_status", Operation.READ, _NONE),
    ("demo_history", Operation.READ, _NONE),
    ("mandate_status", Operation.READ, _PAPER),
    ("authorization_status", Operation.READ, _PAPER),
    ("operation_proposal", Operation.REVIEW_RECORD, _HP),
    ("system_health", Operation.READ, _HP),
    ("job_list", Operation.READ, _HP),
    ("job_status", Operation.READ, _HP),
    ("audit_query", Operation.READ, _HP),
    ("exchange_accounts", Operation.READ, _NONE),
    ("subaccount_list", Operation.READ, _NONE),
    ("auth_status", Operation.READ, _HP),
    ("incident_status", Operation.READ, _HP),
)
CATALOG = tuple(ToolContract(*row) for row in _ROWS)
_CONTRACTS = {row.name: row for row in CATALOG}
# No actual MCP server or qualified advertised implementations exist yet.
# Tests can qualify artificial configurations via an explicitly constructed
# fixture. Production may never use a caller-supplied availability set.
OFFLINE_AVAILABLE = frozenset()


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    status: PolicyStatus
    operation: Operation | None
    reason: str


def assess_tool(name: str, *, role: ResearchRole, session_scope: Scope,
                requested_scope: Scope, available: frozenset[str] = OFFLINE_AVAILABLE,
                data_rights_verified: bool = False) -> PolicyDecision:
    """Evaluate a fixture role, exact scope, rights and capability selection.

    This is a negative permission matrix, not authentication or an execution
    handler. Default and unknown capabilities remain unavailable.
    """
    if (type(name) is not str or type(role) is not ResearchRole
            or type(session_scope) is not Scope or type(requested_scope) is not Scope
            or type(available) is not frozenset or type(data_rights_verified) is not bool
            or any(type(item) is not str or item not in _CONTRACTS for item in available)):
        return PolicyDecision(PolicyStatus.DENIED, None, "invalid contract context")
    contract = _CONTRACTS.get(name)
    if contract is None or requested_scope != session_scope:
        return PolicyDecision(PolicyStatus.DENIED, None, "unknown tool or scope mismatch")
    if requested_scope.environment not in contract.environments:
        return PolicyDecision(PolicyStatus.DENIED, contract.operation, "environment not qualified")
    if role is ResearchRole.READER and contract.operation is not Operation.READ:
        return PolicyDecision(PolicyStatus.DENIED, contract.operation, "role cannot create records")
    if not data_rights_verified:
        return PolicyDecision(PolicyStatus.DENIED, contract.operation, "data rights not verified")
    if name not in available:
        return PolicyDecision(PolicyStatus.UNAVAILABLE, contract.operation, "implementation not qualified")
    return PolicyDecision(PolicyStatus.ALLOWED, contract.operation, "fixture policy allows nonfinancial operation")

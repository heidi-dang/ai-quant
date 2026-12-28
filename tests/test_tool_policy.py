"""Pure policy checks; no MCP server, external account or execution route."""
from pathlib import Path
import re
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.tool_policy import CATALOG, Operation, PolicyStatus, ResearchRole, assess_tool


class ToolPolicyTests(unittest.TestCase):
    def test_exact_48_catalogue_names(self):
        roadmap = (Path(__file__).resolve().parents[1] / "docs/MASTER_ROADMAP.md").read_text()
        section = roadmap.split("### 10.1 Initial tool contract catalog (48)", 1)[1].split("Extensions are versioned", 1)[0]
        names = re.findall(r"\b([a-z][a-z_]+)\(", section)
        self.assertEqual(len(names), 48)
        self.assertEqual([tool.name for tool in CATALOG], names)
        self.assertEqual(len(set(names)), 48)

    def test_full_fixture_role_environment_matrix(self):
        all_tools = frozenset(tool.name for tool in CATALOG)
        checked = 0
        for role in ResearchRole:
            for env in Environment:
                scope = Scope("fixture", env)
                for tool in CATALOG:
                    with self.subTest(tool=tool.name, role=role, env=env):
                        decision = assess_tool(tool.name, role=role, session_scope=scope,
                                               requested_scope=scope, available=all_tools,
                                               data_rights_verified=True)
                        expected = env in tool.environments and (
                            role is ResearchRole.RESEARCHER or tool.operation is Operation.READ)
                        self.assertEqual(decision.status is PolicyStatus.ALLOWED, expected)
                        if env in (Environment.DEMO, Environment.SUPERVISED_LIVE, Environment.AUTONOMOUS_LIVE):
                            self.assertIs(decision.status, PolicyStatus.DENIED)
                        checked += 1
        self.assertEqual(checked, 480)

    def test_default_no_advertised_implementations(self):
        for tool in CATALOG:
            for env in tool.environments:
                scope = Scope("fixture", env)
                decision = assess_tool(tool.name, role=ResearchRole.RESEARCHER,
                                       session_scope=scope, requested_scope=scope,
                                       data_rights_verified=True)
                self.assertIs(decision.status, PolicyStatus.UNAVAILABLE)

    def test_scope_rights_and_invalid_context_are_denied(self):
        scope = Scope("fixture", Environment.PAPER)
        for changes in (
                {"requested_scope": Scope("other", Environment.PAPER)},
                {"requested_scope": Scope("fixture", Environment.HISTORICAL)},
                {"data_rights_verified": False},
                {"data_rights_verified": 1},
                {"role": "researcher"},
                {"available": frozenset({"unknown"})},
                {"available": {"paper_portfolio"}},
                {"name": "unknown_tool"}):
            args = {"name": "paper_portfolio", "role": ResearchRole.RESEARCHER,
                    "session_scope": scope, "requested_scope": scope,
                    "available": frozenset({"paper_portfolio"}), "data_rights_verified": True}
            args.update(changes)
            self.assertIs(assess_tool(**args).status, PolicyStatus.DENIED)

    def test_nonbinding_review_record_is_not_financial_authorization(self):
        scope = Scope("fixture", Environment.PAPER)
        decision = assess_tool("operation_proposal", role=ResearchRole.RESEARCHER,
                               session_scope=scope, requested_scope=scope,
                               available=frozenset({"operation_proposal"}),
                               data_rights_verified=True)
        self.assertIs(decision.operation, Operation.REVIEW_RECORD)
        self.assertIs(decision.status, PolicyStatus.ALLOWED)
        self.assertIs(assess_tool("operation_proposal", role=ResearchRole.READER,
                                   session_scope=scope, requested_scope=scope,
                                   available=frozenset({"operation_proposal"}),
                                   data_rights_verified=True).status, PolicyStatus.DENIED)

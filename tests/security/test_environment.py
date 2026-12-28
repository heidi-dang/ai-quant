from dataclasses import replace
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.risk import PaperReservationBook, evaluate_paper, Reason
from tests.financial.test_paper_risk import MANDATE, NOW, proposal, snapshot


class EnvironmentTests(unittest.TestCase):
    def test_live_demo_and_historical_orders_are_never_accepted(self):
        for environment in (Environment.HISTORICAL, Environment.DEMO,
                            Environment.SUPERVISED_LIVE, Environment.AUTONOMOUS_LIVE):
            with self.subTest(environment=environment):
                scope = Scope("fixture", environment)
                decision = evaluate_paper(MANDATE, snapshot(scope=scope), proposal(scope=scope), NOW)
                self.assertFalse(decision.allowed)
                self.assertIn(Reason.ENVIRONMENT_DISABLED, decision.reasons)
                with self.assertRaises(ValueError):
                    PaperReservationBook(snapshot(scope=scope), MANDATE)

    def test_cross_scope_proposals_are_denied(self):
        other = Scope("another-sleeve", Environment.PAPER)
        result = evaluate_paper(MANDATE, snapshot(), replace(proposal(), scope=other), NOW)
        self.assertIn(Reason.SCOPE_MISMATCH, result.reasons)

    def test_future_or_expired_evidence_is_denied(self):
        from datetime import timedelta
        result = evaluate_paper(MANDATE, snapshot(observed_at=NOW+timedelta(seconds=1)), proposal(), NOW)
        self.assertIn(Reason.STALE_SNAPSHOT, result.reasons)
        result = evaluate_paper(MANDATE, snapshot(), proposal(), NOW+timedelta(seconds=10))
        self.assertIn(Reason.STALE_PROPOSAL, result.reasons)

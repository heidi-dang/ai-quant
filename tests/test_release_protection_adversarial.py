"""Boundary evidence for staged release and hypothetical protection contracts."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import unittest

from ai_quant.paper_protection import ProtectionReason, StopState
from tests import test_paper_protection as protection
from tests import test_research_release_contract as release

D = Decimal


class ReleaseScopeAdversarialTests(unittest.TestCase):
    def test_scope_must_be_explicit_for_staged_plan_and_observation(self):
        # Neither an absent scope nor an arbitrary scope-shaped mapping can
        # establish prior safe research or a new release capability.
        for invalid in (None, "historical", {"sleeve":"fixture-research","environment":"historical"}):
            with self.subTest(invalid=invalid),self.assertRaises(TypeError):
                replace(release.PLAN,scope=invalid)
            with self.subTest(invalid=invalid),self.assertRaises(TypeError):
                replace(release.OBSERVATION,scope=invalid)


class ProtectionAdversarialTests(unittest.TestCase):
    def test_version_and_scope_cannot_be_implicit_or_confused(self):
        for evidence in (protection.POSITION,protection.STOP,protection.REQUEST):
            for version in (True,0,2):
                with self.subTest(evidence=type(evidence),version=version),self.assertRaises(ValueError):
                    replace(evidence,schema_version=version)
            for scope in (None,{"environment":"paper","sleeve":protection.SCOPE.sleeve}):
                with self.subTest(evidence=type(evidence),scope=scope),self.assertRaises(TypeError):
                    replace(evidence,scope=scope)
        with self.assertRaises(TypeError):
            protection.assess(request={"request_id":"not-typed"})

    def test_active_triggered_and_partial_stop_inconsistent_quantities_fail_closed(self):
        cases=(
            (StopState.ACTIVE,D("1"),D("4")),
            (StopState.TRIGGERED,D("0"),D("0")),
            (StopState.PARTIALLY_FILLED,D("0"),D("3")),
            (StopState.PARTIALLY_FILLED,D("2"),D("0")),
        )
        position=protection.make_position(quantity="3",intended="5")
        for state,filled,protected in cases:
            with self.subTest(state=state,filled=filled,protected=protected):
                stop=protection.make_stop(position,stop_state=state,
                                          filled_quantity=filled,protected_quantity=protected)
                report=protection.derive(position,stop)
                decision=report.decisions[0]
                self.assertIn(ProtectionReason.STOP_EVIDENCE_INCONSISTENT,decision.reasons)
                self.assertTrue(decision.review_required)
                self.assertTrue(decision.entry_paused)
                self.assertEqual(decision.qualified_protective_quantity,0)
                self.assertEqual(decision.hypothetical_reduce_quantity,0)
                self.assertEqual(report.remaining_position_quantity,D("3"))
                self.assertFalse(report.actionable)

    def test_inactive_stop_must_not_claim_remaining_protection(self):
        position=protection.make_position(quantity="3",intended="5")
        cases=(
            (StopState.FILLED,D("0"),D("0")),
            (StopState.FILLED,D("2"),D("1")),
            (StopState.CANCELLED,D("0"),D("1")),
        )
        for state,filled,protected in cases:
            with self.subTest(state=state,filled=filled,protected=protected):
                stop=protection.make_stop(position,stop_state=state,
                                          filled_quantity=filled,protected_quantity=protected)
                decision=protection.assess(position,stop)
                self.assertIn(ProtectionReason.STOP_NOT_ACTIVE,decision.reasons)
                self.assertIn(ProtectionReason.STOP_EVIDENCE_INCONSISTENT,decision.reasons)
                self.assertEqual(decision.hypothetical_remaining_position_quantity,D("3"))
                self.assertFalse(decision.automatic_sell)

    def test_partial_stop_total_must_not_exceed_original_intent(self):
        position=protection.make_position(quantity="3",intended="5")
        stop=protection.make_stop(position,stop_state=StopState.PARTIALLY_FILLED,
                                  filled_quantity=D("2"),protected_quantity=D("4"))
        decision=protection.assess(position,stop)
        self.assertIn(ProtectionReason.STOP_EVIDENCE_INCONSISTENT,decision.reasons)
        self.assertEqual(decision.hypothetical_reduce_quantity,0)
        self.assertEqual(decision.hypothetical_remaining_position_quantity,D("3"))

    def test_fresh_stop_does_not_requalify_stale_or_future_position(self):
        for confirmed_at in (protection.NOW-timedelta(seconds=61),
                             protection.NOW+timedelta(seconds=1)):
            with self.subTest(confirmed_at=confirmed_at):
                position=protection.make_position(confirmed_at=confirmed_at)
                stop=protection.make_stop(position,observed_at=protection.NOW,
                                          expires_at=protection.NOW+timedelta(seconds=20))
                decision=protection.assess(position,stop)
                self.assertIn(ProtectionReason.STALE_EVIDENCE,decision.reasons)
                self.assertEqual(decision.hypothetical_reduce_quantity,0)
                self.assertTrue(decision.entry_paused)
        # Exactly the declared freshness boundary remains valid.
        position=protection.make_position(confirmed_at=protection.NOW-timedelta(seconds=60))
        stop=protection.make_stop(position,observed_at=protection.NOW,
                                  expires_at=protection.NOW+timedelta(seconds=20))
        # A request at this boundary must not predate the fresh stop receipt.
        request=protection.make_request(position,stop,observed_at=protection.NOW)
        decision=protection.assess(position,stop,request)
        self.assertNotIn(ProtectionReason.STALE_EVIDENCE,decision.reasons)
        self.assertEqual(decision.hypothetical_reduce_quantity,D("5"))
        self.assertFalse(decision.actionable)


if __name__ == "__main__":
    unittest.main()

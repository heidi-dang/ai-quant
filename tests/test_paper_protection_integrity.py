"""Independent protection integrity regressions from causal read-only review."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D, localcontext
import unittest

from ai_quant.paper_protection import ProtectionReason, StopState
from tests.test_paper_protection import make_position, make_stop, make_request, derive, assess, T


class ProtectionIntegrityTests(unittest.TestCase):
    def test_ambient_precision_cannot_expand_total_or_reverse_confirmed_position(self):
        position = make_position(quantity="0.12999999", intended="0.2")
        stop = make_stop(position)
        request = make_request(position, stop, quantity="0.13")
        expected = derive(position, stop, (request,))
        with localcontext() as context:
            context.prec = 2
            result = derive(position, stop, (request,))
        self.assertEqual(result, expected)
        self.assertEqual(result.total_hypothetical_reduce_quantity, D("0.12999999"))
        self.assertEqual(result.remaining_position_quantity, D("0"))
        self.assertFalse(result.actionable)

    def test_ambient_precision_cannot_hide_inconsistent_stop_fill_and_coverage(self):
        position = make_position(quantity="2", intended="5.001")
        stop = make_stop(position, stop_state=StopState.PARTIALLY_FILLED,
                         filled_quantity=D("0.001"), protected_quantity=D("5.001"))
        expected = assess(position, stop)
        with localcontext() as context:
            context.prec = 2
            result = assess(position, stop)
        self.assertEqual(result, expected)
        self.assertIn(ProtectionReason.STOP_EVIDENCE_INCONSISTENT, result.reasons)
        self.assertEqual(result.hypothetical_reduce_quantity, D("0"))

    def test_remaining_protection_is_consumed_once_across_hypothetical_requests(self):
        position = make_position()
        stop = make_stop(position, protected_quantity=D("2"))
        first = make_request(position, stop, request_id="first", quantity="2")
        second = make_request(position, stop, request_id="second", quantity="2")
        result = derive(position, stop, (first, second))
        self.assertEqual(result.qualified_coverage_quantity, D("2"))
        self.assertEqual(result.total_hypothetical_reduce_quantity, D("2"))
        self.assertEqual(result.remaining_position_quantity, D("3"))
        self.assertEqual(result.decisions[1].qualified_protective_quantity, D("0"))
        self.assertEqual(result.decisions[1].hypothetical_reduce_quantity, D("0"))
        self.assertEqual(result.decisions[1].uncovered_position_quantity, D("3"))
        self.assertFalse(result.actionable)

    def test_original_loss_cap_mismatch_alone_pauses_entry(self):
        stop = make_stop(approved_planned_loss_aud=D("4"), proposed_stop_price_aud=D("19.5"))
        result = assess(stop=stop)
        self.assertEqual(result.reasons, (ProtectionReason.PLANNED_LOSS_MISMATCH,))
        self.assertTrue(result.entry_paused)
        self.assertTrue(result.review_required)
        self.assertEqual(result.hypothetical_reduce_quantity, D("0"))
        self.assertFalse(result.cancel_protection)

    def test_request_cannot_predate_its_position_and_stop_evidence(self):
        position = make_position(confirmed_at=T + timedelta(seconds=1))
        stop = make_stop(position, observed_at=T + timedelta(seconds=2))
        request = make_request(position, stop, observed_at=T)
        result = assess(position, stop, request)
        self.assertIn(ProtectionReason.STALE_EVIDENCE, result.reasons)
        self.assertTrue(result.entry_paused)
        self.assertEqual(result.hypothetical_reduce_quantity, D("0"))

    def test_report_binds_exact_request_evidence_and_observation_time(self):
        position = make_position()
        stop = make_stop(position)
        request = make_request(position, stop)
        original = derive(position, stop, (request,))
        self.assertEqual(original.decisions[0].request_sha256, request.sha256)
        self.assertEqual(original.decisions[0].request_observed_at, request.observed_at)
        for altered in (replace(request, evidence_sha256="f" * 64),
                        replace(request, observed_at=T + timedelta(seconds=1))):
            result = derive(position, stop, (altered,))
            self.assertEqual(result.decisions[0].request_sha256, altered.sha256)
            self.assertEqual(result.decisions[0].request_observed_at, altered.observed_at)
            self.assertNotEqual(result.sha256, original.sha256)
            self.assertFalse(result.actionable)

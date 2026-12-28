"""Exact synthetic fixtures for hypothetical protective quantity/coverage evidence."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from ai_quant.domain import Environment, Mandate, Scope
from ai_quant.paper_protection import (
    ConfirmedSpotPosition, ProtectionReason, ProtectiveReductionRequest,
    ProtectiveStopEvidence, ProtectiveTrigger, ReduceSemantics, StopState,
    assess_protection, derive_protection,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
NOW = T + timedelta(seconds=10)
SCOPE = Scope("fixture-protection", Environment.PAPER)
VENUE = "synthetic-protection-venue"
SYMBOL = "TEST/AUD"
MANDATE = Mandate.from_strings("0.8", "1000", "10", "1")
_DEFAULT_REQUESTS = object()


def make_position(*, quantity="5", intended="5", **changes):
    values = dict(
        schema_version=1, scope=SCOPE, venue=VENUE, symbol=SYMBOL,
        quantity=D(quantity), intended_quantity=D(intended), confirmed_at=T,
        evidence_sha256="a" * 64,
    )
    values.update(changes)
    return ConfirmedSpotPosition(**values)


POSITION = make_position()


def make_stop(position=POSITION, **changes):
    values = dict(
        schema_version=1, scope=position.scope, venue=position.venue, symbol=position.symbol,
        position_sha256=position.sha256, observed_at=T, expires_at=T + timedelta(seconds=30),
        reduce_semantics=ReduceSemantics.QUALIFIED_REDUCE_ONLY, stop_state=StopState.ACTIVE,
        stop_order_id="stop-1", protected_quantity=position.quantity, filled_quantity=D(0),
        entry_price_aud=D("20"), approved_stop_price_aud=D("18"),
        proposed_stop_price_aud=D("18"), cost_buffer_aud=D("0"),
        approved_planned_loss_aud=(D("20") - D("18")) * position.quantity,
        disconnect_timer_active=False, evidence_sha256="b" * 64,
    )
    values.update(changes)
    return ProtectiveStopEvidence(**values)


STOP = make_stop()


def make_request(position=POSITION, stop=STOP, *, request_id="request-1", quantity=None,
                 trigger=ProtectiveTrigger.INVALIDATION, observed_at=T, **changes):
    values = dict(
        schema_version=1, request_id=request_id, scope=position.scope, venue=position.venue,
        symbol=position.symbol, position_sha256=position.sha256, stop_sha256=stop.sha256,
        trigger=trigger, requested_quantity=position.quantity if quantity is None else D(quantity),
        observed_at=observed_at, evidence_sha256="c" * 64,
    )
    values.update(changes)
    return ProtectiveReductionRequest(**values)


REQUEST = make_request()


def derive(position=POSITION, stop=STOP, requests=_DEFAULT_REQUESTS, *, now=NOW, **kwargs):
    if requests is _DEFAULT_REQUESTS:
        requests = (make_request(position, stop),)
    return derive_protection(
        position, stop, requests, now=now,
        expected_position_digest=kwargs.pop("position_pin", position.sha256),
        expected_stop_digest=kwargs.pop("stop_pin", stop.sha256), **kwargs,
    )


def assess(position=POSITION, stop=STOP, request=None, *, now=NOW, **kwargs):
    if request is None:
        request = make_request(position, stop)
    return assess_protection(
        position, stop, request, now=now,
        expected_position_digest=kwargs.pop("position_pin", position.sha256),
        expected_stop_digest=kwargs.pop("stop_pin", stop.sha256), **kwargs,
    )


class ProtectionEvidenceTests(unittest.TestCase):
    def test_research_only_evidence_never_authorizes_action(self):
        decision = assess()
        report = derive()
        self.assertTrue(decision.risk_reduction_qualified)
        self.assertFalse(decision.review_required)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("5"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertEqual(decision.reasons, ())
        for result in (decision, report):
            self.assertFalse(result.actionable)
            self.assertFalse(result.automatic_sell)
            self.assertFalse(result.automatic_cancel)
            self.assertFalse(result.cancel_protection)
            self.assertFalse(result.unconditional_risk_reduction)
        self.assertTrue(report.hypothetical_only)
        self.assertEqual(len(report.sha256), 64)
        self.assertEqual(report.sha256, derive().sha256)
        self.assertEqual(decision.alerts, ())

    def test_f22_unknown_stop_with_disconnect_timer_alerts_review_no_blanket_cancel(self):
        stop = make_stop(stop_state=StopState.UNKNOWN, disconnect_timer_active=True)
        decision = assess(stop=stop)
        report = derive(stop=stop)
        self.assertIn(ProtectionReason.UNKNOWN_STOP_STATE, decision.reasons)
        self.assertIn(ProtectionReason.DISCONNECT_CANCEL_RISK, decision.reasons)
        self.assertTrue(decision.review_required)
        self.assertTrue(decision.entry_paused)
        self.assertTrue(report.review_required)
        self.assertTrue(report.entry_paused)
        self.assertIn("unknown_stop_state", decision.alerts)
        self.assertIn("disconnect_cancel_risk", report.alerts)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
        self.assertEqual(decision.qualified_protective_quantity, D("0"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("5"))
        for result in (decision, report):
            self.assertFalse(result.actionable)
            self.assertFalse(result.automatic_sell)
            self.assertFalse(result.automatic_cancel)
            self.assertFalse(result.cancel_protection)
            self.assertFalse(result.unconditional_risk_reduction)

    def test_unknown_and_unsupported_venue_semantics_block_and_review(self):
        for semantics, reason in (
            (ReduceSemantics.UNKNOWN, ProtectionReason.UNKNOWN_VENUE_SEMANTICS),
            (ReduceSemantics.UNSUPPORTED, ProtectionReason.UNSUPPORTED_VENUE_SEMANTICS),
        ):
            with self.subTest(semantics=semantics):
                stop = make_stop(reduce_semantics=semantics, disconnect_timer_active=True)
                decision = assess(stop=stop)
                self.assertIn(reason, decision.reasons)
                self.assertIn(ProtectionReason.DISCONNECT_CANCEL_RISK, decision.reasons)
                self.assertTrue(decision.review_required)
                self.assertTrue(decision.entry_paused)
                self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
                self.assertFalse(decision.automatic_sell)
                self.assertFalse(decision.automatic_cancel)
                self.assertFalse(decision.cancel_protection)

    def test_disconnect_timer_blocks_even_when_other_fixture_flags_look_healthy(self):
        stop = make_stop(disconnect_timer_active=True)
        decision = assess(stop=stop)
        self.assertIn(ProtectionReason.DISCONNECT_CANCEL_RISK, decision.reasons)
        self.assertTrue(decision.review_required)
        self.assertTrue(decision.entry_paused)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
        self.assertFalse(decision.cancel_protection)
        self.assertFalse(decision.automatic_cancel)

    def test_f46_stop_widening_rejects_original_planned_loss_expansion(self):
        position = make_position(quantity="4", intended="4")
        stop = make_stop(position, proposed_stop_price_aud=D("16"))
        decision = assess(position, stop)
        report = derive(position, stop)
        self.assertIn(ProtectionReason.STOP_WIDENING, decision.reasons)
        self.assertIn(ProtectionReason.PLANNED_LOSS_EXPANSION, decision.reasons)
        self.assertTrue(decision.review_required)
        self.assertTrue(decision.entry_paused)
        self.assertTrue(report.review_required)
        self.assertEqual(decision.original_planned_loss_aud, D("8"))
        self.assertEqual(decision.proposed_planned_loss_aud, D("16"))
        self.assertEqual(decision.qualified_protective_quantity, D("0"))
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("4"))
        self.assertFalse(decision.actionable)
        self.assertFalse(decision.automatic_sell)
        self.assertFalse(decision.unconditional_risk_reduction)

    def test_tightening_stop_reduces_planned_loss_and_remains_hypothetical(self):
        position = make_position(quantity="4", intended="4")
        stop = make_stop(position, proposed_stop_price_aud=D("19"))
        decision = assess(position, stop)
        self.assertNotIn(ProtectionReason.STOP_WIDENING, decision.reasons)
        self.assertNotIn(ProtectionReason.PLANNED_LOSS_EXPANSION, decision.reasons)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.original_planned_loss_aud, D("8"))
        self.assertEqual(decision.proposed_planned_loss_aud, D("4"))
        self.assertTrue(decision.risk_reduction_qualified)
        self.assertFalse(decision.actionable)

    def test_planned_loss_cap_below_original_planned_loss_is_rejected(self):
        stop = make_stop(approved_planned_loss_aud=D("4"))
        decision = assess(stop=stop)
        self.assertIn(ProtectionReason.PLANNED_LOSS_MISMATCH, decision.reasons)
        self.assertTrue(decision.review_required)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))

    def test_f48_loss_reducing_exit_ignores_entry_probability_threshold(self):
        stop = make_stop(stop_state=StopState.TRIGGERED)
        decision = assess(stop=stop, mandate=MANDATE, entry_win_probability=D("0.2"))
        report = derive(stop=stop, mandate=MANDATE, entry_win_probability=D("0.2"))
        self.assertTrue(decision.entry_probability_below_threshold)
        self.assertFalse(decision.entry_probability_threshold_applied)
        self.assertEqual(decision.reasons, ())
        self.assertTrue(decision.risk_reduction_qualified)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("5"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertEqual(report.total_hypothetical_reduce_quantity, D("5"))
        self.assertFalse(decision.actionable)
        self.assertFalse(decision.automatic_sell)
        self.assertFalse(decision.unconditional_risk_reduction)

        blocked = assess(stop=make_stop(stop_state=StopState.UNKNOWN), mandate=MANDATE,
                         entry_win_probability=D("0.2"))
        self.assertIn(ProtectionReason.UNKNOWN_STOP_STATE, blocked.reasons)
        self.assertEqual(blocked.hypothetical_reduce_quantity, D("0"))
        self.assertTrue(blocked.review_required)

    def test_f54_concurrent_close_requests_never_reverse_confirmed_position(self):
        stop = make_stop(stop_state=StopState.TRIGGERED)
        first = make_request(stop=stop, request_id="close-1", quantity="4")
        second = make_request(stop=stop, request_id="close-2", quantity="4",
                              trigger=ProtectiveTrigger.PARTIAL_FILL)
        report = derive(stop=stop, requests=(first, second))
        first_decision, second_decision = report.decisions
        self.assertEqual(first_decision.hypothetical_reduce_quantity, D("4"))
        self.assertEqual(first_decision.available_position_quantity, D("5"))
        self.assertEqual(first_decision.hypothetical_remaining_position_quantity, D("1"))
        self.assertEqual(first_decision.excess_quantity_prevented, D("0"))
        self.assertEqual(second_decision.prior_hypothetical_reduction_quantity, D("4"))
        self.assertEqual(second_decision.available_position_quantity, D("1"))
        self.assertEqual(second_decision.hypothetical_reduce_quantity, D("1"))
        self.assertEqual(second_decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertEqual(second_decision.excess_quantity_prevented, D("3"))
        self.assertTrue(second_decision.reversal_prevented)
        self.assertEqual(report.total_hypothetical_reduce_quantity, D("5"))
        self.assertEqual(report.remaining_position_quantity, D("0"))
        self.assertTrue(report.reversal_prevented)
        self.assertEqual(report.reasons, ())
        self.assertGreaterEqual(second_decision.hypothetical_remaining_position_quantity, D("0"))
        for decision in report.decisions:
            self.assertGreaterEqual(decision.hypothetical_reduce_quantity, D("0"))
            self.assertFalse(decision.actionable)
            self.assertFalse(decision.automatic_sell)
            self.assertFalse(decision.automatic_cancel)

        third = make_request(stop=stop, request_id="close-3", quantity="4")
        exhausted = derive(stop=stop, requests=(first, second, third))
        self.assertEqual(exhausted.decisions[2].available_position_quantity, D("0"))
        self.assertEqual(exhausted.decisions[2].hypothetical_reduce_quantity, D("0"))
        self.assertEqual(exhausted.decisions[2].hypothetical_remaining_position_quantity, D("0"))
        self.assertEqual(exhausted.decisions[2].excess_quantity_prevented, D("4"))
        self.assertEqual(exhausted.total_hypothetical_reduce_quantity, D("5"))

    def test_partial_acquisition_protects_only_confirmed_quantity(self):
        position = make_position(quantity="2", intended="5")
        stop = make_stop(position, protected_quantity=D("5"))
        request = make_request(position, stop, quantity="5",
                               trigger=ProtectiveTrigger.PARTIAL_FILL)
        decision = assess(position, stop, request)
        self.assertTrue(position.partial_fill)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.qualified_protective_quantity, D("2"))
        self.assertEqual(decision.hypothetical_reduce_quantity, D("2"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertEqual(decision.excess_quantity_prevented, D("3"))
        self.assertTrue(decision.reversal_prevented)
        self.assertFalse(decision.automatic_sell)

    def test_partial_protective_fill_and_invalidation_use_confirmed_remaining(self):
        position = make_position(quantity="3", intended="5")
        stop = make_stop(position, stop_state=StopState.PARTIALLY_FILLED,
                         filled_quantity=D("2"), protected_quantity=D("3"))
        request = make_request(position, stop, quantity="3",
                               trigger=ProtectiveTrigger.PARTIAL_FILL)
        decision = assess(position, stop, request)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.hypothetical_reduce_quantity, D("3"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertFalse(decision.automatic_sell)

        triggered_position = make_position(quantity="3", intended="3")
        triggered_stop = make_stop(triggered_position, stop_state=StopState.TRIGGERED,
                                   protected_quantity=D("3"))
        triggered_request = make_request(triggered_position, triggered_stop, quantity="3",
                                         trigger=ProtectiveTrigger.INVALIDATION)
        decision = assess(triggered_position, triggered_stop, triggered_request)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.hypothetical_reduce_quantity, D("3"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("0"))
        self.assertFalse(decision.automatic_sell)

    def test_partial_protective_fill_must_reconcile_to_confirmed_position(self):
        position = make_position(quantity="5", intended="5")
        stop = make_stop(position, stop_state=StopState.PARTIALLY_FILLED,
                         filled_quantity=D("2"), protected_quantity=D("3"))
        decision = assess(position, stop)
        self.assertIn(ProtectionReason.STOP_EVIDENCE_INCONSISTENT, decision.reasons)
        self.assertTrue(decision.review_required)
        self.assertTrue(decision.entry_paused)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))

    def test_incomplete_stop_coverage_leaves_uncovered_exposure(self):
        stop = make_stop(protected_quantity=D("3"))
        decision = assess(stop=stop)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.qualified_protective_quantity, D("3"))
        self.assertEqual(decision.hypothetical_reduce_quantity, D("3"))
        self.assertEqual(decision.hypothetical_remaining_position_quantity, D("2"))
        self.assertEqual(decision.uncovered_position_quantity, D("2"))
        self.assertFalse(decision.unconditional_risk_reduction)

    def test_inactive_or_unknown_stop_state_blocks_action_and_reviews(self):
        for stop, expected in (
            (make_stop(stop_state=StopState.UNKNOWN), ProtectionReason.UNKNOWN_STOP_STATE),
            (make_stop(stop_state=StopState.CANCELLED, protected_quantity=D("0")),
             ProtectionReason.STOP_NOT_ACTIVE),
        ):
            with self.subTest(expected=expected):
                decision = assess(stop=stop)
                self.assertIn(expected, decision.reasons)
                self.assertTrue(decision.review_required)
                self.assertTrue(decision.entry_paused)
                self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
                self.assertFalse(decision.cancel_protection)
                self.assertFalse(decision.automatic_cancel)

        filled_position = make_position(quantity="3", intended="4")
        filled_stop = make_stop(filled_position, stop_state=StopState.FILLED,
                                filled_quantity=D("1"), protected_quantity=D("0"))
        decision = assess(filled_position, filled_stop)
        self.assertIn(ProtectionReason.STOP_NOT_ACTIVE, decision.reasons)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))

    def test_scope_instrument_position_pin_and_freshness_mismatches_block(self):
        other_scope = replace(POSITION, scope=Scope("fixture-other", Environment.PAPER))
        cases = (
            (POSITION, make_stop(scope=other_scope.scope), NOW, ProtectionReason.SCOPE_MISMATCH),
            (POSITION, make_stop(venue="synthetic-other-venue"), NOW,
             ProtectionReason.INSTRUMENT_MISMATCH),
            (POSITION, make_stop(symbol="OTHER/AUD"), NOW,
             ProtectionReason.INSTRUMENT_MISMATCH),
            (POSITION, replace(STOP, position_sha256="f" * 64), NOW,
             ProtectionReason.POSITION_MISMATCH),
            (POSITION, STOP, STOP.expires_at, ProtectionReason.STALE_EVIDENCE),
        )
        for position, stop, now, expected in cases:
            with self.subTest(expected=expected, stop=stop):
                decision = assess(position, stop, make_request(position, stop), now=now)
                self.assertIn(expected, decision.reasons)
                self.assertTrue(decision.review_required)
                self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
                self.assertFalse(decision.actionable)

        pin = assess(position_pin="d" * 64)
        self.assertIn(ProtectionReason.PIN_MISMATCH, pin.reasons)
        stop_pin = assess(stop_pin="e" * 64)
        self.assertIn(ProtectionReason.PIN_MISMATCH, stop_pin.reasons)

        position_before_stop = make_position(confirmed_at=T + timedelta(seconds=5))
        stop_before_position = make_stop(position_before_stop, observed_at=T,
                                         expires_at=T + timedelta(seconds=30))
        # Rebind the digest because replacement changes content.
        stop_before_position = replace(stop_before_position,
                                       position_sha256=position_before_stop.sha256)
        decision = assess(position_before_stop, stop_before_position,
                          make_request(position_before_stop, stop_before_position))
        self.assertIn(ProtectionReason.POSITION_MISMATCH, decision.reasons)

    def test_request_mismatch_staleness_and_identity_conflicts(self):
        wrong_stop = replace(REQUEST, stop_sha256="f" * 64)
        decision = assess(request=wrong_stop)
        self.assertIn(ProtectionReason.REQUEST_MISMATCH, decision.reasons)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))
        self.assertTrue(decision.review_required)

        wrong_venue = make_request(venue="synthetic-other-venue")
        decision = assess(request=wrong_venue)
        self.assertIn(ProtectionReason.REQUEST_MISMATCH, decision.reasons)

        stale = make_request(observed_at=T - timedelta(seconds=120))
        decision = assess(request=stale)
        self.assertIn(ProtectionReason.STALE_EVIDENCE, decision.reasons)
        self.assertEqual(decision.hypothetical_reduce_quantity, D("0"))

        # Identical replay is idempotent and cannot consume position twice.
        report = derive(requests=(REQUEST, REQUEST))
        self.assertEqual(len(report.decisions), 1)
        self.assertEqual(report.total_hypothetical_reduce_quantity, D("5"))
        # Conflicting evidence under the same request identity is denied.
        conflict = make_request(request_id="request-1", quantity="1")
        report = derive(requests=(REQUEST, conflict))
        self.assertEqual(len(report.decisions), 2)
        self.assertIn(ProtectionReason.REQUEST_ID_CONFLICT, report.decisions[1].reasons)
        self.assertEqual(report.decisions[1].hypothetical_reduce_quantity, D("0"))
        self.assertEqual(report.total_hypothetical_reduce_quantity, D("5"))
        self.assertEqual(report.remaining_position_quantity, D("0"))

    def test_malformed_inputs_and_evidence_bounds_reject(self):
        for changes in (
            {"quantity": D("0")}, {"quantity": D("6")}, {"quantity": 5.0},
            {"venue": "real-venue"}, {"symbol": "AUD/AUD"}, {"evidence_sha256": "bad"},
            {"scope": Scope("fixture-protection", Environment.DEMO)},
        ):
            with self.subTest(position_changes=changes), \
                    self.assertRaises((TypeError, ValueError)):
                replace(POSITION, **changes)

        for changes in (
            {"expires_at": T}, {"expires_at": T + timedelta(seconds=61)},
            {"approved_stop_price_aud": D("20")}, {"proposed_stop_price_aud": D("20")},
            {"protected_quantity": D("-1")}, {"cost_buffer_aud": D("-1")},
            {"disconnect_timer_active": 1}, {"reduce_semantics": "reduce-only"},
            {"stop_state": "unknown"}, {"evidence_sha256": "bad"},
        ):
            with self.subTest(stop_changes=changes), \
                    self.assertRaises((TypeError, ValueError)):
                make_stop(**changes)

        for changes in (
            {"requested_quantity": D("0")}, {"request_id": "bad id"},
            {"trigger": "invalidation"}, {"evidence_sha256": "bad"},
        ):
            with self.subTest(request_changes=changes), \
                    self.assertRaises((TypeError, ValueError)):
                make_request(**changes)

        with self.assertRaises(TypeError):
            derive_protection(None, STOP, (), now=NOW, expected_position_digest=POSITION.sha256,
                              expected_stop_digest=STOP.sha256)
        with self.assertRaises(TypeError):
            derive(requests=(object(),))
        with self.assertRaises(TypeError):
            derive_protection(POSITION, STOP, None, now=NOW,
                              expected_position_digest=POSITION.sha256,
                              expected_stop_digest=STOP.sha256)
        with self.assertRaises(ValueError):
            derive(mandate=MANDATE, entry_win_probability=D("1.1"))
        with self.assertRaises(TypeError):
            derive(mandate=object(), entry_win_probability=D("0.2"))
        with self.assertRaises(ValueError):
            derive(requests=(REQUEST,) * 1001)


if __name__ == "__main__":
    unittest.main()

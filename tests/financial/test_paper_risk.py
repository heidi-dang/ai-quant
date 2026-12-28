from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Mandate, Scope, SpotProposal, FinancialSnapshot
from ai_quant.risk import PaperReservationBook, evaluate_paper, Reason

D = Decimal
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
MANDATE = Mandate.from_strings("0.55", "10000", "10", "1")


def snapshot(**changes):
    value = FinancialSnapshot(
        scope=SCOPE, equity_aud=D("10000"), available_cash_aud=D("10000"),
        committed_capital_aud=D("0"), open_planned_risk_aud=D("0"), observed_at=NOW, reconciled=True,
        unknown_commitments=False,
    )
    return replace(value, **changes)


def proposal(**changes):
    value = SpotProposal(
        proposal_id="p-1", position_group_id="group-1", scope=SCOPE, symbol="FIXTURE/AUD",
        quantity=D("5"), entry_price_aud=D("100"), stop_price_aud=D("90"),
        cost_buffer_aud=D("5"), win_probability=D("0.6"),
        observed_at=NOW, expires_at=NOW + timedelta(seconds=10),
    )
    return replace(value, **changes)


class PaperRiskTests(unittest.TestCase):
    def test_calculates_exact_notional_loss_and_cash_commitment(self):
        decision = evaluate_paper(MANDATE, snapshot(), proposal(), NOW)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.notional_aud, D("500"))
        self.assertEqual(decision.planned_loss_aud, D("55"))
        self.assertEqual(decision.cash_commitment_aud, D("505"))

    def test_mandate_caps_equity_and_policy_tightens_user_limits(self):
        decision = evaluate_paper(
            Mandate.from_strings("0.55", "1000", "100", "100"),
            snapshot(equity_aud=D("2000")), proposal(quantity=D("2")), NOW,
        )
        self.assertFalse(decision.allowed)
        self.assertIn(Reason.NOTIONAL_LIMIT, decision.reasons)
        self.assertIn(Reason.PLANNED_LOSS_LIMIT, decision.reasons)

    def test_loss_and_cash_limits_are_independent(self):
        risk = evaluate_paper(MANDATE, snapshot(), proposal(stop_price_aud=D("70")), NOW)
        self.assertIn(Reason.PLANNED_LOSS_LIMIT, risk.reasons)
        cash = evaluate_paper(MANDATE, snapshot(available_cash_aud=D("500")), proposal(), NOW)
        self.assertIn(Reason.INSUFFICIENT_CASH, cash.reasons)

    def test_probability_threshold_is_inclusive(self):
        self.assertTrue(evaluate_paper(MANDATE, snapshot(), proposal(win_probability=D("0.55")), NOW).allowed)
        result = evaluate_paper(MANDATE, snapshot(), proposal(win_probability=D("0.54")), NOW)
        self.assertIn(Reason.PROBABILITY_LIMIT, result.reasons)

    def test_aggregate_risk_is_independent_of_per_trade_limit(self):
        result = evaluate_paper(MANDATE, snapshot(open_planned_risk_aud=D("250")), proposal(), NOW)
        self.assertIn(Reason.AGGREGATE_RISK_LIMIT, result.reasons)

    def test_stale_and_unreconciled_data_fail_closed(self):
        cases = (
            (snapshot(observed_at=NOW-timedelta(minutes=3)), proposal(), Reason.STALE_SNAPSHOT),
            (snapshot(reconciled=False), proposal(), Reason.UNRECONCILED),
            (snapshot(unknown_commitments=True), proposal(), Reason.UNKNOWN_COMMITMENTS),
            (snapshot(), proposal(observed_at=NOW-timedelta(minutes=3)), Reason.STALE_PROPOSAL),
        )
        for state, candidate, reason in cases:
            with self.subTest(reason=reason):
                self.assertIn(reason, evaluate_paper(MANDATE, state, candidate, NOW).reasons)

    def test_calculation_ignores_ambient_decimal_precision(self):
        candidate = proposal(quantity=D("1.23456789"), entry_price_aud=D("23.45678901"),
                             stop_price_aud=D("20.12345678"), cost_buffer_aud=D("0.00000001"))
        with localcontext() as context:
            context.prec = 6
            result = evaluate_paper(MANDATE, snapshot(), candidate, NOW)
        integer_product = 123456789 * 2345678901
        self.assertEqual(result.notional_aud, D(integer_product).scaleb(-16))

    def test_reservation_is_atomic_and_duplicate_id_is_idempotent(self):
        book = PaperReservationBook(snapshot(available_cash_aud=D("600")), MANDATE)
        first = book.reserve(proposal(), NOW)
        self.assertTrue(first.allowed)
        self.assertEqual(book.reserve(proposal(), NOW), first)
        self.assertEqual(book.reserved_cash_aud, D("505"))
        second = book.reserve(proposal(proposal_id="p-2"), NOW)
        self.assertFalse(second.allowed)
        self.assertIn(Reason.INSUFFICIENT_CASH, second.reasons)
        with self.assertRaises(ValueError):
            book.reserve(proposal(quantity=D("4")), NOW)

    def test_concurrent_reservations_cannot_overspend(self):
        book = PaperReservationBook(snapshot(available_cash_aud=D("600")), MANDATE)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: book.reserve(proposal(proposal_id=f"p-{i}"), NOW), range(8)))
        self.assertEqual(sum(result.allowed for result in results), 1)
        self.assertEqual(book.reserved_cash_aud, D("505"))

    def test_related_entries_share_aggregate_capacity(self):
        book = PaperReservationBook(snapshot(open_planned_risk_aud=D("220")), MANDATE)
        self.assertTrue(book.reserve(proposal(), NOW).allowed)
        self.assertIn(Reason.AGGREGATE_RISK_LIMIT,
                      book.reserve(proposal(proposal_id="other"), NOW).reasons)

    def test_split_group_cannot_bypass_same_instrument_cap(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        self.assertTrue(book.reserve(proposal(), NOW).allowed)
        second = proposal(proposal_id="split", position_group_id="new-group")
        self.assertIn(Reason.PLANNED_LOSS_LIMIT, book.reserve(second, NOW).reasons)

    def test_existing_capital_is_deducted_from_authorized_equity(self):
        state = snapshot(committed_capital_aud=D("9600"))
        result = evaluate_paper(MANDATE, state, proposal(), NOW)
        self.assertIn(Reason.CAPITAL_LIMIT, result.reasons)

    def test_mandate_and_snapshot_costs_are_independent(self):
        for changes in ({"cost_buffer_aud": D("0")}, {"stop_price_aud": D("100")},
                        {"symbol": "FIXTURE/USD"}, {"quantity": 1.5}):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                proposal(**changes)

    def test_transitive_groups_cannot_split_related_exposure(self):
        book = PaperReservationBook(snapshot(equity_aud=D("1000"), available_cash_aud=D("1000")), MANDATE)
        def entry(identifier, group, symbol, quantity="0.2"):
            return proposal(proposal_id=identifier, position_group_id=group, symbol=symbol,
                            quantity=D(quantity), stop_price_aud=D("99"), cost_buffer_aud=D("0.1"))
        for candidate in (entry("a", "group-a", "A/AUD"), entry("b", "group-b", "B/AUD"),
                          entry("bridge", "group-a", "B/AUD")):
            self.assertTrue(book.reserve(candidate, NOW).allowed)
        result = book.reserve(entry("split", "group-b", "A/AUD", "0.5"), NOW)
        self.assertIn(Reason.NOTIONAL_LIMIT, result.reasons)

    def test_clock_regression_latches_new_reservations_closed(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        self.assertTrue(book.reserve(proposal(), NOW).allowed)
        self.assertFalse(book.reserve(proposal(proposal_id="late"), NOW+timedelta(seconds=61)).allowed)
        denied = book.reserve(proposal(proposal_id="backwards"), NOW+timedelta(seconds=1))
        self.assertIn(Reason.CLOCK_REGRESSION, denied.reasons)
        fresh = proposal(proposal_id="fresh", observed_at=NOW+timedelta(seconds=61),
                         expires_at=NOW+timedelta(seconds=120))
        self.assertIn(Reason.CLOCK_REGRESSION, book.reserve(fresh, NOW+timedelta(seconds=61)).reasons)

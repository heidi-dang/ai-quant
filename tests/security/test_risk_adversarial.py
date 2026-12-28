"""Seeded, offline adversarial checks of the paper-risk reference."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, Rounded, ROUND_DOWN, localcontext
from fractions import Fraction
from random import Random
import subprocess
import sys
import textwrap
from threading import Barrier
import unittest

from ai_quant.domain import (
    Environment, FinancialSnapshot, Mandate, Scope, SpotProposal, exact_decimal,
)
from ai_quant.risk import PaperReservationBook, Reason, evaluate_paper


D = Decimal
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("synthetic", Environment.PAPER)
MANDATE = Mandate.from_strings("0.55", "1000", "10", "1")
SEED = 20261228


def snapshot(**changes):
    return replace(FinancialSnapshot(
        SCOPE, D("1000"), D("1000"), D("0"), D("0"), NOW, True, False,
    ), **changes)


def candidate(**changes):
    return replace(SpotProposal(
        "proposal-0", "group-0", SCOPE, "TEST/AUD", D("3"), D("20"),
        D("19"), D("0.10"), D("0.55"), NOW, NOW + timedelta(seconds=60),
    ), **changes)


def decision(state=None, proposal=None, mandate=MANDATE, now=NOW):
    return evaluate_paper(mandate, state or snapshot(), proposal or candidate(), now)


def fixed(units, places):
    """Construct fixed-point values without the ambient decimal context."""
    divisor = 10 ** places
    return D(f"{units // divisor}.{units % divisor:0{places}d}")


class PaperRiskAdversarialTests(unittest.TestCase):
    def test_seeded_exact_amounts_and_independent_limit_oracle(self):
        rng = Random(SEED)
        for case in range(1000):
            equity = fixed(rng.randrange(1, 400000), 2)
            cash = fixed(rng.randrange(0, 400000), 2)
            committed = fixed(rng.randrange(0, 400000), 2)
            risk = fixed(rng.randrange(0, 5000), 2)
            capital = fixed(rng.randrange(1, 400000), 2)
            notional_pct = fixed(rng.randrange(1, 10001), 2)
            loss_pct = fixed(rng.randrange(1, 10001), 2)
            price_units = rng.randrange(2, 50000000000)
            entry = fixed(price_units, 8)
            stop = fixed(rng.randrange(1, price_units), 8)
            qty = fixed(rng.randrange(1, 300000000), 8)
            buffer = fixed(rng.randrange(1, 1000000000), 8)
            probability = fixed(rng.randrange(0, 101), 2)
            state = snapshot(
                equity_aud=equity, available_cash_aud=cash,
                committed_capital_aud=committed, open_planned_risk_aud=risk,
            )
            proposal = candidate(
                quantity=qty, entry_price_aud=entry, stop_price_aud=stop,
                cost_buffer_aud=buffer, win_probability=probability,
            )
            mandate = Mandate(D("0.55"), capital, notional_pct, loss_pct)
            # Fraction performs exact rational arithmetic independently of Decimal.
            e = min(Fraction(equity), Fraction(capital))
            n = Fraction(qty) * Fraction(entry)
            loss = Fraction(qty) * (Fraction(entry) - Fraction(stop)) + Fraction(buffer)
            commitment = n + Fraction(buffer)
            expected = set()
            if Fraction(probability) < Fraction(55, 100):
                expected.add(Reason.PROBABILITY_LIMIT)
            if n > e * min(Fraction(notional_pct), 10) / 100:
                expected.add(Reason.NOTIONAL_LIMIT)
            if loss > e * min(Fraction(loss_pct), 1) / 100:
                expected.add(Reason.PLANNED_LOSS_LIMIT)
            if Fraction(risk) + loss > e * 3 / 100:
                expected.add(Reason.AGGREGATE_RISK_LIMIT)
            if commitment > Fraction(cash):
                expected.add(Reason.INSUFFICIENT_CASH)
            if Fraction(committed) + commitment > e:
                expected.add(Reason.CAPITAL_LIMIT)
            with self.subTest(case=case):
                with localcontext() as context:
                    context.prec = 2
                    context.Emax = 9
                    context.Emin = -9
                    context.rounding = ROUND_DOWN
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                    result = decision(state, proposal, mandate)
                self.assertEqual(set(result.reasons), expected)
                self.assertEqual(result.allowed, not expected)
                self.assertEqual(Fraction(result.notional_aud), n)
                self.assertEqual(Fraction(result.planned_loss_aud), loss)
                self.assertEqual(Fraction(result.cash_commitment_aud), commitment)

    def test_fixed_context_ignores_mutated_import_time_decimal_defaults(self):
        # Import in a fresh interpreter to avoid changing other tests' state.
        script = textwrap.dedent("""
            from decimal import DefaultContext, Decimal, ROUND_DOWN
            DefaultContext.prec = 2
            DefaultContext.Emax = 9
            DefaultContext.Emin = -9
            DefaultContext.rounding = ROUND_DOWN
            from tests.security.test_risk_adversarial import candidate, decision
            proposal = candidate(quantity=Decimal("1000000000000"),
                                 entry_price_aud=Decimal("1000000000000"),
                                 stop_price_aud=Decimal("999999999999.99999999"),
                                 cost_buffer_aud=Decimal("0.00000001"))
            result = decision(proposal=proposal)
            assert result.notional_aud == Decimal("1000000000000000000000000")
            assert result.planned_loss_aud == Decimal("10000.00000001")
            assert result.cash_commitment_aud == Decimal("1000000000000000000000000.00000001")
            assert not result.allowed
        """)
        result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_independent_group_and_instrument_admit_when_limits_fit(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        self.assertTrue(book.reserve(candidate(), NOW).allowed)
        second = candidate(proposal_id="proposal-1", symbol="OTHER/AUD",
                           position_group_id="group-1")
        self.assertTrue(book.reserve(second, NOW).allowed)
        self.assertEqual(book.reserved_cash_aud, D("120.2"))

    def test_accepted_receipt_replay_does_not_reserve_again_after_expiry(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        original = book.reserve(candidate(), NOW)
        self.assertTrue(original.allowed)
        after_expiry = NOW + timedelta(seconds=61)
        self.assertEqual(book.reserve(candidate(), after_expiry), original)
        self.assertEqual(book.reserved_cash_aud, D("60.1"))
        self.assertFalse(book.reserve(candidate(proposal_id="new"), after_expiry).allowed)
        self.assertEqual(book.reserved_cash_aud, D("60.1"))

    def test_exact_boundary_and_smallest_input_increment(self):
        base = candidate(quantity=D("5"), entry_price_aud=D("20"),
                         stop_price_aud=D("18.02"), cost_buffer_aud=D("0.1"))
        self.assertTrue(decision(proposal=base).allowed)
        self.assertEqual(decision(proposal=base).planned_loss_aud, D("10"))
        above_notional = replace(base, quantity=D("5.00000001"))
        self.assertIn(Reason.NOTIONAL_LIMIT, decision(proposal=above_notional).reasons)
        above_loss = replace(base, cost_buffer_aud=D("0.10000001"))
        self.assertIn(Reason.PLANNED_LOSS_LIMIT, decision(proposal=above_loss).reasons)

    def test_fee_buffer_prevents_principal_only_reservation(self):
        state = snapshot(available_cash_aud=D("100"))
        proposal = candidate(quantity=D("5"), entry_price_aud=D("20"),
                             stop_price_aud=D("19.9"), cost_buffer_aud=D("1"))
        book = PaperReservationBook(state, MANDATE)
        result = book.reserve(proposal, NOW)
        self.assertEqual(result.reasons, (Reason.INSUFFICIENT_CASH,))
        self.assertEqual(book.reserved_cash_aud, D("0"))

    def test_gain_cannot_expand_cap_and_loss_reduces_cap(self):
        threshold = candidate(quantity=D("5"))
        self.assertTrue(decision(snapshot(equity_aud=D("1200")), threshold).allowed)
        self.assertIn(Reason.NOTIONAL_LIMIT, decision(
            snapshot(equity_aud=D("1200")), replace(threshold, quantity=D("5.1")),
        ).reasons)
        self.assertIn(Reason.NOTIONAL_LIMIT, decision(
            snapshot(equity_aud=D("800")), threshold,
        ).reasons)
        result = decision(snapshot(equity_aud=D("0")), threshold)
        self.assertFalse(result.allowed)
        self.assertIn(Reason.CAPITAL_LIMIT, result.reasons)

    def test_committed_capital_and_aggregate_risk_independently_restrict_admission(self):
        self.assertEqual(decision(snapshot(committed_capital_aud=D("940"))).reasons,
                         (Reason.CAPITAL_LIMIT,))
        self.assertEqual(decision(snapshot(open_planned_risk_aud=D("27"))).reasons,
                         (Reason.AGGREGATE_RISK_LIMIT,))
        self.assertTrue(decision(snapshot(committed_capital_aud=D("939.9"),
                                          open_planned_risk_aud=D("26.9"))).allowed)

    def test_scope_matrix_denies_every_non_paper_or_mismatched_sleeve(self):
        scopes = [Scope(sleeve, env) for sleeve in ("synthetic", "other")
                  for env in Environment]
        for state_scope in scopes:
            for proposal_scope in scopes:
                with self.subTest(state=state_scope, proposal=proposal_scope):
                    state = snapshot(scope=state_scope)
                    proposal = candidate(scope=proposal_scope)
                    result = decision(state, proposal)
                    expected = (state_scope == proposal_scope
                                and state_scope.environment is Environment.PAPER)
                    self.assertEqual(result.allowed, expected)
                    if state_scope.environment is not Environment.PAPER:
                        with self.assertRaises(ValueError):
                            PaperReservationBook(state, MANDATE)
                    else:
                        book = PaperReservationBook(state, MANDATE)
                        self.assertEqual(book.reserve(proposal, NOW).allowed, expected)
                        self.assertEqual(book.reserved_cash_aud,
                                         D("60.1") if expected else D("0"))

    def test_malformed_values_fail_before_reservation(self):
        malformed = (
            "NaN", "sNaN", "Infinity", "-Infinity", "-0", "+1", "1e2",
            "0.000000001", "1000000000000.00000001", "01", " 1", "1\n",
            "", "١", "1_000",
        )
        for raw in malformed:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                exact_decimal(raw)
        for value in (True, 1, 0.1, None, D("NaN"), D("-0"), D("1E-9")):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                candidate(quantity=value)
        for flags in ({"reconciled": 1}, {"unknown_commitments": "false"}):
            with self.subTest(flags=flags), self.assertRaises(TypeError):
                snapshot(**flags)

    def test_freshness_boundaries_and_unknown_evidence(self):
        instant = NOW - timedelta(seconds=60)
        older = instant - timedelta(microseconds=1)
        future = NOW + timedelta(microseconds=1)
        self.assertTrue(decision(snapshot(observed_at=instant)).allowed)
        self.assertTrue(decision(proposal=candidate(observed_at=instant)).allowed)
        cases = (
            (snapshot(observed_at=older), candidate(), Reason.STALE_SNAPSHOT),
            (snapshot(observed_at=future), candidate(), Reason.STALE_SNAPSHOT),
            (snapshot(), candidate(observed_at=older), Reason.STALE_PROPOSAL),
            (snapshot(), candidate(observed_at=future), Reason.STALE_PROPOSAL),
            (snapshot(), candidate(observed_at=instant, expires_at=NOW), Reason.STALE_PROPOSAL),
            (snapshot(reconciled=False), candidate(), Reason.UNRECONCILED),
            (snapshot(unknown_commitments=True), candidate(), Reason.UNKNOWN_COMMITMENTS),
        )
        for state, proposal, reason in cases:
            with self.subTest(reason=reason, state=state, proposal=proposal):
                book = PaperReservationBook(state, MANDATE)
                result = book.reserve(proposal, NOW)
                self.assertIn(reason, result.reasons)
                self.assertFalse(result.allowed)
                self.assertEqual(book.reserved_cash_aud, D("0"))

    def test_same_group_cannot_evade_notional_cap_by_switching_symbols(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        self.assertTrue(book.reserve(candidate(), NOW).allowed)
        second = candidate(proposal_id="proposal-1", symbol="OTHER/AUD")
        self.assertIn(Reason.NOTIONAL_LIMIT, book.reserve(second, NOW).reasons)
        self.assertEqual(book.reserved_cash_aud, D("60.1"))

    def test_same_group_cannot_evade_loss_cap_by_switching_symbols(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        first = candidate(quantity=D("2"), stop_price_aud=D("17"))
        self.assertTrue(book.reserve(first, NOW).allowed)
        second = replace(first, proposal_id="proposal-1", symbol="OTHER/AUD")
        self.assertIn(Reason.PLANNED_LOSS_LIMIT, book.reserve(second, NOW).reasons)
        self.assertEqual(book.reserved_cash_aud, D("40.1"))

    def test_clock_regression_cannot_revalidate_expired_admission(self):
        book = PaperReservationBook(snapshot(), MANDATE)
        late = NOW + timedelta(seconds=61)
        self.assertFalse(book.reserve(candidate(), late).allowed)
        regressed = book.reserve(candidate(proposal_id="proposal-1"),
                                  NOW + timedelta(seconds=1))
        self.assertFalse(regressed.allowed)
        self.assertIn(Reason.CLOCK_REGRESSION, regressed.reasons)
        self.assertEqual(book.reserved_cash_aud, D("0"))

    def test_seeded_concurrency_and_duplicate_reservations(self):
        rng = Random(SEED + 1)
        # Each distinct valid request would cost 300; only one fits in 500 cash.
        mandate = Mandate.from_strings("0.55", "10000", "10", "1")
        state = snapshot(equity_aud=D("10000"), available_cash_aud=D("500"))
        for round_number in range(40):
            book = PaperReservationBook(state, mandate)
            first = candidate(quantity=D("10"), entry_price_aud=D("29.99"),
                              stop_price_aud=D("29"), symbol="FIRST/AUD")
            second = replace(first, proposal_id="proposal-1", symbol="SECOND/AUD",
                             position_group_id="group-1")
            requests = [first, second] * 4
            rng.shuffle(requests)
            barrier = Barrier(len(requests))

            def reserve(proposal):
                barrier.wait(timeout=10)
                return proposal.proposal_id, book.reserve(proposal, NOW)

            with self.subTest(round=round_number):
                with ThreadPoolExecutor(max_workers=len(requests)) as pool:
                    results = list(pool.map(reserve, requests))
                admitted = {identity for identity, result in results if result.allowed}
                self.assertEqual(len(admitted), 1)
                self.assertEqual(sum(result.allowed for _, result in results), 4)
                self.assertEqual(book.reserved_cash_aud, D("300"))
                winner = first if first.proposal_id in admitted else second
                with self.assertRaises(ValueError):
                    book.reserve(replace(winner, quantity=D("9")), NOW)
                self.assertEqual(book.reserved_cash_aud, D("300"))


if __name__ == "__main__":
    unittest.main()

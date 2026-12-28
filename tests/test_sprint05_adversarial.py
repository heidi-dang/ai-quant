"""Synthetic authorization and position provenance adversarial boundaries."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
import os
from pathlib import Path
from random import Random
import unittest
from uuid import uuid4

from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_positions import PositionInput, derive_positions
from ai_quant.paper_workflow import _admit
from ai_quant.research_baseline import BaselineStatus
from tests.integration import test_paper_authorized as driver_tests
from tests.security.test_sprint02_adversarial import (
    INTENT, INSTRUMENT, SCOPE, event, partial_cancel, full_fill, final_full,
)
from tests.test_paper_mandate import MANDATE, T, consume, evidence
from ai_quant.paper_mandate import ApprovalReason, MandateStatus, advance_mandate, initial_state
from tests.test_research_baseline import PLAN, evaluate, trades


D = Decimal


def position_input(events, *, instrument=INSTRUMENT):
    # A terminal receipt is internally coherent, but this part deliberately
    # does not claim an instrument-qualified replay.
    receipt = replay_order(INTENT, events).settlement
    wire = tuple(serialize_event_wire(*pair) for pair in events)
    return PositionInput(INTENT, receipt, wire, instrument=instrument)


class Sprint05AdversarialTests(unittest.TestCase):
    def test_positions_reject_terminal_receipt_with_off_lattice_fills(self):
        for quantity, price in ((D("0.01"), D("19.001")),
                                (D("0.005"), D("19"))):
            with self.subTest(quantity=quantity, price=price):
                with self.assertRaises(ValueError):
                    derive_positions(SCOPE, (position_input(partial_cancel(quantity, price)),))

    def test_positions_aligned_subminimum_fill_and_exact_cost_basis(self):
        item = position_input(partial_cancel(D("0.01"), D("19")))
        result = derive_positions(SCOPE, (item, item))
        self.assertEqual(result.positions[0].quantity, D("0.01"))
        self.assertEqual(result.total_cost_basis_aud, D("0.19"))
        self.assertEqual(len(result.acquisitions), 1)

    def test_positions_evidence_cannot_silently_substitute_instrument_venue(self):
        pairs = (full_fill(), final_full())
        item = position_input(pairs)
        result = derive_positions(SCOPE, (item,))
        changed = replace(item, instrument=replace(INSTRUMENT, venue="synthetic-other"))
        # Either reject the different instrument as conflicting evidence
        # or bind it into a distinct provenance receipt.
        try:
            other = derive_positions(SCOPE, (changed,))
        except ValueError:
            pass
        else:
            self.assertNotEqual(result.evidence_digest, other.evidence_digest)

    def test_historical_approval_after_mandate_change_never_creates_new_consumption(self):
        state, first = consume(initial_state(MANDATE, now=T))
        revised_at = T + timedelta(seconds=1)
        revised = replace(MANDATE, version=2, epoch=2,
                          activated_at=revised_at, status=MandateStatus.PAUSED)
        state = advance_mandate(state, revised, now=revised_at)
        state, historical = consume(state, now=T + timedelta(seconds=31))
        self.assertFalse(historical.newly_consumed)
        self.assertEqual(historical.receipt, first.receipt)
        self.assertIn(ApprovalReason.DUPLICATE_APPROVAL, historical.reasons)
        _, denied = consume(state, evidence(revised, approval_id="new",
                                           approved_at=revised_at),
                            now=revised_at+timedelta(seconds=30))
        self.assertFalse(denied.newly_consumed)
        self.assertIn(ApprovalReason.MANDATE_INACTIVE, denied.reasons)

    def test_seeded_baseline_rounding_against_fraction_oracle(self):
        rng = Random(20270101)
        unit = 10**8

        def ceil(value):
            return -(-value.numerator // value.denominator)

        for index in range(100):
            entry = D(f"{rng.randrange(1, 100)}.{rng.randrange(0, unit):08d}")
            exit = D(f"{rng.randrange(1, 100)}.{rng.randrange(0, unit):08d}")
            q = D(f"0.{rng.randrange(1, unit):08d}")
            fee_bps = rng.randrange(0, 10000)
            slip_bps = rng.randrange(0, 1000)
            plan = replace(PLAN, quantity_base=q, fee_bps=fee_bps,
                           slippage_bps=slip_bps)
            rows = tuple(replace(row, price=entry if row.sequence == 2 else exit)
                         if row.sequence in (2, 6) else row for row in trades())
            buy = Fraction(ceil(Fraction(entry)*unit*(10000+slip_bps)/10000), unit)
            sell_raw = Fraction(exit)*unit*(10000-slip_bps)/10000
            sell = Fraction(sell_raw.numerator//sell_raw.denominator, unit)
            principal_buy = Fraction(ceil(buy*Fraction(q)*unit), unit)
            sell_notional = sell*Fraction(q)*unit
            principal_sell = Fraction(sell_notional.numerator//sell_notional.denominator, unit)
            fees = (Fraction(ceil(principal_buy*unit*fee_bps/10000), unit)
                    + Fraction(ceil(principal_sell*unit*fee_bps/10000), unit))
            expected_pnl = principal_sell-principal_buy-fees
            with self.subTest(index=index), localcontext() as context:
                context.prec = 2
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                result = evaluate(rows, plan)
                self.assertEqual(result.status, BaselineStatus.COMPLETE)
                self.assertEqual(Fraction(result.long_net_pnl_aud), expected_pnl)
                self.assertEqual(Fraction(result.long_total_fees_aud), fees)
                self.assertEqual(Fraction(result.long_terminal_cash_aud),
                                 Fraction(plan.initial_cash_aud)+expected_pnl)
                self.assertEqual(result.no_trade_net_pnl_aud, 0)


@unittest.skipUnless(os.environ.get("AI_QUANT_DRIVER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL driver authority fixture")
class Sprint05AuthorizedDriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.psycopg = psycopg
        cls.socket = str(Path(os.environ["AI_QUANT_DRIVER_TEST_ROOT"]) / "socket")
        cls.db = "ai_quant_paper_authority_fixture"
        with psycopg.connect(host=cls.socket, dbname="postgres", user="paper_driver_fixture",
                             autocommit=True) as conn:
            exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (cls.db,)).fetchone()
        if not exists:
            driver_tests.PaperAuthorizedWorkflowTests.setUpClass.__func__(cls)

    connect = classmethod(driver_tests.PaperAuthorizedWorkflowTests.connect.__func__)
    fixture = driver_tests.PaperAuthorizedWorkflowTests.fixture
    count = driver_tests.PaperAuthorizedWorkflowTests.count
    activate = driver_tests.PaperAuthorizedWorkflowTests.activate
    authorize = driver_tests.PaperAuthorizedWorkflowTests.authorize
    consume = driver_tests.PaperAuthorizedWorkflowTests.consume

    def test_active_mandate_higher_probability_cannot_be_relaxed_by_request(self):
        req = self.fixture()
        strict = replace(req, mandate=replace(req.mandate, min_win_probability=D("0.9")))
        epoch = self.activate(strict)
        auth = str(uuid4())
        # The original request passes its own .55 threshold, but the actual
        # independently held active mandate requires .9.
        self.assertTrue(self.authorize(req, auth, epoch))
        with self.assertRaises((ValueError, self.psycopg.Error)):
            self.consume(req, auth, epoch)
        self.assertEqual(self.count(req), 0)

    def test_candidate_expiry_during_reservation_write_rolls_back(self):
        req = self.fixture()
        # Grant and mandate outlive the candidate itself. Force the actual
        # reservation write to cross that earlier deadline deterministically.
        epoch = self.activate(req)
        candidate = replace(req, proposal=replace(
            req.proposal, expires_at=req.admission_at + timedelta(seconds=4)))
        auth = str(uuid4())
        admitted = _admit(candidate)
        with self.connect("paper_authorized_authorizer_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_authorizer")
            self.assertTrue(conn.execute(
                "SELECT paper_ledger.authorize_intent(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper", req.proposal.scope.sleeve, auth, req.order_id,
                 admitted.intent_digest, 1, epoch, req.proposal.expires_at,
                 admitted.risk.cash_commitment_aud)).fetchone()[0])
        function = "fixture_candidate_expiry_" + uuid4().hex
        trigger = function
        sleeve = req.proposal.scope.sleeve
        with self.connect() as conn:
            conn.execute(f"CREATE FUNCTION paper_ledger.{function}() RETURNS trigger "
                         "LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(4.5); RETURN NEW; END $$")
            conn.execute(f"CREATE TRIGGER {trigger} BEFORE INSERT ON paper_ledger.reservations "
                         f"FOR EACH ROW WHEN (NEW.sleeve_id = '{sleeve}') "
                         f"EXECUTE FUNCTION paper_ledger.{function}()")
        try:
            with self.connect() as conn:
                database_time = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            self.assertLess(database_time, candidate.proposal.expires_at,
                            "Fixture setup must finish while candidate is still fresh")
            with self.assertRaises((ValueError, self.psycopg.Error)):
                self.consume(candidate, auth, epoch)
            self.assertEqual(self.count(req), 0)
        finally:
            with self.connect() as conn:
                conn.execute(f"DROP TRIGGER {trigger} ON paper_ledger.reservations")
                conn.execute(f"DROP FUNCTION paper_ledger.{function}()")


if __name__ == "__main__":
    unittest.main()

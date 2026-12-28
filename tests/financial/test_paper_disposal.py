"""Exact FIFO hypothetical disposal accounting fixtures."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_disposal import DisposalInput, SellFill, TerminalDisposal, derive_disposals
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent, PaperOrderIntent
from ai_quant.paper_positions import PositionInput

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fifo", Environment.PAPER)
INSTRUMENT = SpotInstrument("synthetic-fifo", "TEST", "AUD", 8, 8, D("0.00000001"),
                            D("0.00000001"), D("0.00000001"), D("1000"), D("0.00000001"))


def buy(number=1, *, qty="3", price="20", fee="0.01", cash="60.01", start=1):
    order = str(UUID(int=number * 1000))
    proposal = SpotProposal(f"proposal-{number}", f"group-{number}", SCOPE, "TEST/AUD",
                            D(qty), D(price), D("19"), D("1.25"), D("0.8"),
                            T, T + timedelta(seconds=30))
    intent = PaperOrderIntent(order, proposal, T)
    events = (
        FillEvent(str(UUID(int=number * 1000 + 1)), SCOPE, order, 1,
                  T + timedelta(seconds=start), f"buy-{number}", D(qty), D(price), D(fee)),
        FinalizeEvent(str(UUID(int=number * 1000 + 2)), SCOPE, order, 2,
                      T + timedelta(seconds=start + 1), D(qty), D(fee), D(cash)),
    )
    evidence = tuple(encode_event(event, observed_at=event.occurred_at) for event in events)
    receipt = replay_order(intent, evidence, instrument=INSTRUMENT).settlement
    return PositionInput(intent, receipt, tuple(serialize_event_wire(*pair) for pair in evidence),
                         INSTRUMENT)


def sale(number=1, *, qty="1", price="25", fee="0.10", gross="25", start=10,
         intended=None, status="filled", scope=SCOPE, instrument=INSTRUMENT):
    fill = SellFill(f"sell-fill-{number}", 1, T + timedelta(seconds=start),
                    D(qty), D(price), D(fee))
    evidence = TerminalDisposal(
        str(UUID(int=100000 + number)), scope, instrument, D(intended or qty),
        status, T + timedelta(seconds=start + 1), (fill,), D(qty), D(gross), D(fee),
    )
    return DisposalInput(evidence, evidence.evidence_digest)


class PaperDisposalTests(unittest.TestCase):
    def test_fifo_two_lots_and_exact_fee_conservation(self):
        first = buy()
        second = buy(2, qty="2", price="30", fee="0.02", cash="60.02", start=3)
        sold = sale(qty="4", price="40", fee="0.2", gross="160")
        report = derive_disposals(SCOPE, (second, first), (sold,))
        self.assertTrue(report.known)
        receipt = report.disposals[0]
        self.assertEqual(receipt.gross_proceeds_aud, D("160"))
        self.assertEqual(receipt.disposal_fees_aud, D("0.2"))
        self.assertEqual(receipt.net_proceeds_aud, D("159.8"))
        self.assertEqual(receipt.cost_basis_aud, D("90.02"))
        self.assertEqual(receipt.realized_pnl_aud, D("69.78"))
        self.assertEqual([match.acquisition_order_id for match in receipt.matches],
                         [first.intent.order_id, second.intent.order_id])
        self.assertEqual(len(report.remaining_lots), 1)
        self.assertEqual(report.remaining_lots[0].remaining_quantity, D("1"))
        self.assertEqual(report.remaining_lots[0].remaining_principal_aud, D("30"))
        self.assertEqual(report.remaining_lots[0].remaining_fees_aud, D("0.01"))
        self.assertEqual(report.remaining_cost_basis_aud + receipt.cost_basis_aud, D("120.03"))

    def test_repeating_fee_fraction_rounding_residual_and_split_invariance(self):
        first = buy()
        a, b, c = sale(), sale(2, start=12), sale(3, start=14)
        partial = derive_disposals(SCOPE, (first,), (a,b))
        self.assertEqual(partial.disposals[0].matches[0].allocated_fees_aud,
                         D("0.0033333333333333"))
        self.assertEqual(partial.disposals[1].matches[0].allocated_fees_aud,
                         D("0.0033333333333333"))
        self.assertEqual(partial.remaining_lots[0].remaining_fees_aud,
                         D("0.0033333333333334"))
        full = derive_disposals(SCOPE, (first,), (c,b,a,b))
        self.assertTrue(full.known)
        self.assertEqual(full.remaining_lots, ())
        self.assertEqual(full.disposals[2].matches[0].allocated_fees_aud,
                         D("0.0033333333333334"))
        self.assertEqual(full.realized_pnl_aud, D("14.69"))
        combined = derive_disposals(SCOPE, (first,),
                                     (sale(qty="3", gross="75", fee="0.30"),))
        self.assertEqual(full.realized_pnl_aud, combined.realized_pnl_aud)
        self.assertEqual(full.remaining_cost_basis_aud, combined.remaining_cost_basis_aud)

    def test_partial_cancelled_disposal_uses_only_verified_fills(self):
        report = derive_disposals(SCOPE, (buy(),),
                                 (sale(qty="1", intended="2", status="cancelled"),))
        self.assertTrue(report.known)
        self.assertEqual(report.disposals[0].quantity, D("1"))
        self.assertEqual(report.disposals[0].terminal_status, "cancelled")
        self.assertEqual(report.remaining_lots[0].remaining_quantity, D("2"))

    def test_unknown_basis_oversold_future_scope_and_instrument(self):
        first = buy()
        invalid = (
            sale(qty="4", gross="100"),
            sale(start=1),
            sale(scope=Scope("other", Environment.PAPER)),
            sale(instrument=replace(INSTRUMENT, venue="synthetic-other")),
            sale(instrument=replace(INSTRUMENT, tick_size=D("0.01"))),
        )
        for item in invalid:
            with self.subTest(item=item):
                report = derive_disposals(SCOPE, (first,), (item,))
                self.assertFalse(report.known)
                self.assertIsNone(report.realized_pnl_aud)
                self.assertEqual(report.remaining_lots, ())
        report = derive_disposals(SCOPE, (), (sale(),))
        self.assertFalse(report.known)
        self.assertIsNone(report.realized_pnl_aud)

    def test_digest_conflicting_duplicate_and_cross_disposal_fill_id(self):
        first, a = buy(), sale()
        invalid = replace(a, expected_digest="0"*64)
        self.assertFalse(derive_disposals(SCOPE, (first,), (invalid,)).known)
        conflict = sale(price="26", gross="26")
        self.assertFalse(derive_disposals(SCOPE, (first,), (a,conflict)).known)
        other = sale(2)
        event = replace(other.evidence.fills[0], fill_id=a.evidence.fills[0].fill_id)
        body = replace(other.evidence, fills=(event,))
        self.assertFalse(derive_disposals(SCOPE, (first,),
            (a, DisposalInput(body, body.evidence_digest))).known)
        self.assertEqual(derive_disposals(SCOPE, (first,), (a,a)),
                         derive_disposals(SCOPE, (first,), (a,)))

    def test_terminal_totals_and_fill_lattice_fail_closed(self):
        original = sale().evidence
        for changes in (
            {"terminal_status": "open"}, {"filled_quantity": D("0")},
            {"gross_proceeds_aud": D("24.99")}, {"fees_aud": D("0.11")},
            {"intended_quantity": D("2")}, {"terminal_at": T},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(original, **changes)
        with self.assertRaises(ValueError):
            replace(original, fills=(replace(original.fills[0], sequence=2),))

    def test_zero_fill_cancellation_and_later_inventory_not_usable(self):
        evidence = replace(sale().evidence, terminal_status="cancelled", fills=(),
                           filled_quantity=D("0"), gross_proceeds_aud=D("0"), fees_aud=D("0"))
        result = derive_disposals(SCOPE, (buy(),), (DisposalInput(
            evidence, evidence.evidence_digest),))
        self.assertTrue(result.known)
        self.assertEqual(result.disposals[0].quantity, 0)
        self.assertEqual(result.realized_pnl_aud, 0)
        self.assertEqual(result.remaining_cost_basis_aud, D("60.01"))
        # Later terminal inventory cannot cover an earlier hypothetical sell.
        report = derive_disposals(SCOPE, (buy(start=20),), (sale(start=10),))
        self.assertFalse(report.known)
        self.assertIsNone(report.realized_pnl_aud)

    def test_exact_sixteen_decimal_product(self):
        first = buy(qty="0.12345678", price="19.12345678", fee="0.00000001",
                    cash="2.3609204065279684")
        evidence = sale(qty="0.12345678", price="20.12345678",
                        gross="2.4843771765279684", fee="0.00000001")
        result = derive_disposals(SCOPE, (first,), (evidence,))
        self.assertTrue(result.known)
        self.assertEqual(result.realized_pnl_aud, D("0.12345676"))
        self.assertEqual(result.remaining_cost_basis_aud, 0)

    def test_acquisition_tamper_and_negative_profit_and_context(self):
        first = buy()
        broken = replace(first, wire_records=first.wire_records[:-1])
        self.assertFalse(derive_disposals(SCOPE, (broken,), (sale(),)).known)
        item = sale(qty="1", price="10", gross="10", fee="0.10")
        expected = derive_disposals(SCOPE, (first,), (item,))
        self.assertTrue(expected.known)
        self.assertEqual(expected.realized_pnl_aud, D("-10.1033333333333333"))
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(derive_disposals(SCOPE, (first,), (item,)), expected)

    def test_multifill_disposals_are_chronological_not_terminal_order(self):
        first = buy()
        first_sale = sale()
        a = first_sale.evidence.fills[0]
        b = SellFill("sell-late", 2, T+timedelta(seconds=15), D("1"), D("25"), D("0.10"))
        evidence = replace(first_sale.evidence, intended_quantity=D("2"), fills=(a,b),
                           terminal_at=T+timedelta(seconds=16), filled_quantity=D("2"),
                           gross_proceeds_aud=D("50"), fees_aud=D("0.2"))
        other = sale(2, start=12)
        report = derive_disposals(SCOPE, (first,), (other, DisposalInput(
            evidence, evidence.evidence_digest)))
        self.assertTrue(report.known)
        # First disposal is split around the other; its second fill gets final residual.
        receipt = next(row for row in report.disposals if row.disposal_id == evidence.disposal_id)
        self.assertEqual(receipt.matches[1].allocated_fees_aud,D("0.0033333333333334"))


if __name__ == "__main__":
    unittest.main()

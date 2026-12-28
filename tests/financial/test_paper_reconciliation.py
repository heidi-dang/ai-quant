"""Synthetic terminal inventory and cash reconciliation oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest
from uuid import UUID

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, Scope, SpotProposal
from ai_quant.event_wire import serialize_event_wire
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent, PaperOrderIntent
from ai_quant.paper_positions import PositionInput, derive_positions
from ai_quant.paper_reconciliation import (
    ObservedCash, ObservedPosition, ObservedSettlement, ObservedSnapshot,
    ReconciliationStatus, reconcile_terminal,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("reconcile", Environment.PAPER)
VENUE = "synthetic-fixture"
ORDER = str(UUID(int=100))
FINAL = str(UUID(int=102))
NOW = T + timedelta(seconds=5)
OPENING = D("100")


def fixture():
    proposal = SpotProposal("proposal", "group", SCOPE, "TEST/AUD", D("1.125"),
                            D("20.12"), D("19"), D("1.25"), D("0.8"),
                            T, T + timedelta(seconds=30))
    intent = PaperOrderIntent(ORDER, proposal, T)
    fill = FillEvent(str(UUID(int=101)), SCOPE, ORDER, 1, T + timedelta(seconds=1),
                     "fill-1", D("1.125"), D("19.85"), D("0.17"))
    final = FinalizeEvent(FINAL, SCOPE, ORDER, 2, T + timedelta(seconds=2),
                          D("1.125"), D("0.17"), D("22.50125"))
    evidence = tuple(encode_event(event, observed_at=event.occurred_at)
                     for event in (fill, final))
    receipt = replay_order(intent, evidence).settlement
    instrument = SpotInstrument(VENUE, "TEST", "AUD", 2, 3, D("0.01"), D("0.001"),
                                D("0.001"), D("10"), D("0.01"))
    source = PositionInput(intent, receipt, tuple(serialize_event_wire(*pair)
                                                  for pair in evidence), instrument)
    position_digest = derive_positions(SCOPE, (source,)).evidence_digest
    position = ObservedPosition("TEST/AUD", D("1.125"), D("22.33125"),
                                D("0.17"), D("22.50125"))
    settlement = ObservedSettlement(
        ORDER, FINAL, "filled", receipt.replay_hash, "TEST/AUD", D("1.125"),
        D("22.33125"), D("0.17"), D("23.885"), D("1.38375"),
    )
    cash = ObservedCash(OPENING, D("77.49875"), D("0"), D("22.33125"), D("0.17"))
    snapshot = ObservedSnapshot(str(UUID(int=200)), SCOPE, VENUE, T + timedelta(seconds=3),
                                position_digest, True, False, (position,), (settlement,), cash)
    return source, snapshot


class PaperReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.source, self.observed = fixture()

    def reconcile(self, observed=None, inputs=None, now=NOW):
        return reconcile_terminal(SCOPE, VENUE, OPENING,
                                  (self.source,) if inputs is None else inputs,
                                  self.observed if observed is None else observed, now=now)

    def test_exact_terminal_snapshot_reconciles_deterministically(self):
        report = self.reconcile()
        self.assertEqual(report.status, ReconciliationStatus.RECONCILED)
        self.assertTrue(report.reconciled)
        self.assertEqual(report.discrepancies, ())
        self.assertEqual(report.opening_cash_aud, OPENING)
        self.assertEqual(report.position_evidence_digest, self.observed.position_evidence_digest)
        self.assertEqual(len(report.observed_digest), 64)
        self.assertEqual(len(report.report_digest), 64)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(self.reconcile(), report)

    def test_quantity_cost_fees_cash_and_reservation_discrepancies(self):
        position = self.observed.positions[0]
        row = self.observed.settlements[0]
        cash = self.observed.cash
        observed = replace(self.observed, positions=(replace(
            position, quantity=D("1.124"), principal_cost_aud=D("22"),
            fees_aud=D("0.18"), cost_basis_aud=D("22.18")),),
            settlements=(replace(row, releasable_aud=D("1.0")),),
            cash=replace(cash, available_cash_aud=D("78"), reserved_cash_aud=D("1")))
        report = self.reconcile(observed)
        self.assertEqual(report.status, ReconciliationStatus.DISCREPANCY)
        self.assertFalse(report.reconciled)
        fields = {item.field for item in report.discrepancies}
        self.assertTrue({"quantity", "principal_cost_aud", "fees_aud", "cost_basis_aud",
                         "releasable_aud", "available_cash_aud", "reserved_cash_aud"} <= fields)

    def test_missing_and_extra_order_and_inventory_detected_bidirectionally(self):
        other_position = replace(self.observed.positions[0], symbol="OTHER/AUD")
        other_order = replace(self.observed.settlements[0], order_id=str(UUID(int=300)),
                              settlement_event_id=str(UUID(int=301)), symbol="OTHER/AUD")
        report = self.reconcile(replace(self.observed, positions=(other_position,),
                                        settlements=(other_order,)))
        self.assertEqual(report.status, ReconciliationStatus.DISCREPANCY)
        codes = {item.code for item in report.discrepancies}
        self.assertTrue({"missing_position", "extra_position", "missing_settlement",
                         "extra_settlement"} <= codes)

    def test_acquisition_venue_cannot_be_relabelled_by_observed_snapshot(self):
        changed = replace(self.source, instrument=replace(self.source.instrument, venue="synthetic-other"))
        digest = derive_positions(SCOPE, (changed,)).evidence_digest
        report = self.reconcile(replace(self.observed, position_evidence_digest=digest), inputs=(changed,))
        self.assertEqual(report.status, ReconciliationStatus.UNKNOWN)
        self.assertIn("acquisition_venue_mismatch", {item.code for item in report.discrepancies})

    def test_stale_future_incomplete_unknown_scope_venue_digest_denied(self):
        cases = (
            (replace(self.observed, observed_at=T - timedelta(seconds=60)), "stale_snapshot"),
            (replace(self.observed, observed_at=NOW+timedelta(seconds=1)), "future_snapshot"),
            (replace(self.observed, observed_at=T + timedelta(seconds=1)), "snapshot_before_evidence"),
            (replace(self.observed, complete=False), "incomplete_snapshot"),
            (replace(self.observed, unknown_commitments=True), "unknown_commitments"),
            (replace(self.observed, scope=Scope("other", Environment.PAPER)), "scope_mismatch"),
            (replace(self.observed, scope=Scope("reconcile", Environment.DEMO)), "scope_mismatch"),
            (replace(self.observed, venue="synthetic-other"), "venue_mismatch"),
            (replace(self.observed, position_evidence_digest="0"*64), "position_digest_mismatch"),
        )
        for observed, code in cases:
            with self.subTest(code=code):
                report = self.reconcile(observed)
                self.assertEqual(report.status, ReconciliationStatus.UNKNOWN)
                self.assertIn(code, {item.code for item in report.discrepancies})

    def test_duplicate_observed_rows_fail_unknown(self):
        observed = replace(self.observed, positions=self.observed.positions*2,
                           settlements=self.observed.settlements*2)
        report = self.reconcile(observed)
        self.assertEqual(report.status, ReconciliationStatus.UNKNOWN)
        self.assertTrue({"duplicate_position", "duplicate_settlement"} <=
                        {item.code for item in report.discrepancies})

    def test_invalid_expected_replay_is_unknown_not_zero_state(self):
        report = self.reconcile(inputs=(replace(self.source,
                                                wire_records=self.source.wire_records[:-1]),))
        self.assertEqual(report.status, ReconciliationStatus.UNKNOWN)
        self.assertIn("invalid_position_evidence", {item.code for item in report.discrepancies})

    def test_observed_settlement_replay_and_terminal_identity_mismatch(self):
        row = replace(self.observed.settlements[0], replay_hash="0"*64,
                      terminal_status="cancelled", settlement_event_id=str(UUID(int=500)))
        report = self.reconcile(replace(self.observed, settlements=(row,)))
        self.assertEqual(report.status, ReconciliationStatus.DISCREPANCY)
        self.assertTrue({"replay_hash", "terminal_status", "settlement_event_id"} <=
                        {item.field for item in report.discrepancies})

    def test_no_opening_capital_assumption_and_cash_conservation(self):
        report = reconcile_terminal(SCOPE, VENUE, D("10"), (self.source,),
                                    self.observed, now=NOW)
        self.assertFalse(report.reconciled)
        self.assertIn("insufficient_opening_cash", {item.code for item in report.discrepancies})
        with self.assertRaises((TypeError, ValueError)):
            reconcile_terminal(SCOPE, VENUE, 100.0, (self.source,), self.observed, now=NOW)

    def test_missing_cash_and_unknown_settlement_are_unknown(self):
        unknown = replace(self.observed.settlements[0], terminal_status="unknown")
        observed = replace(self.observed, cash=None, settlements=(unknown,))
        report = self.reconcile(observed)
        self.assertEqual(report.status, ReconciliationStatus.UNKNOWN)
        self.assertTrue({"missing_cash", "unknown_settlement"} <=
                        {item.code for item in report.discrepancies})
        other_opening = reconcile_terminal(SCOPE, VENUE, D("99"), (self.source,),
                                           observed, now=NOW)
        self.assertNotEqual(other_opening.report_digest, report.report_digest)

    def test_same_settlement_id_across_distinct_orders_is_unknown(self):
        row = self.observed.settlements[0]
        observed = replace(self.observed, settlements=(
            row, replace(row, order_id=str(UUID(int=300))),
        ))
        self.assertEqual(self.reconcile(observed).status, ReconciliationStatus.UNKNOWN)

    def test_exact_value_contract_and_immutable_snapshot(self):
        for value in (1.0, D("NaN"), D("-1"), D("0.00000000000000001")):
            with self.assertRaises((TypeError, ValueError)):
                replace(self.observed.cash, available_cash_aud=value)
        with self.assertRaises((TypeError, ValueError)):
            replace(self.observed, positions=list(self.observed.positions))
        with self.assertRaises((TypeError, ValueError)):
            replace(self.observed, observed_at=T.replace(tzinfo=None))

    def test_empty_terminal_snapshot_requires_explicit_complete_cash(self):
        empty_digest = derive_positions(SCOPE, ()).evidence_digest
        observed = replace(self.observed, position_evidence_digest=empty_digest,
                           positions=(), settlements=(),
                           cash=ObservedCash(OPENING, OPENING, D("0"), D("0"), D("0")))
        self.assertTrue(self.reconcile(observed, inputs=()).reconciled)
        self.assertFalse(self.reconcile(replace(observed, complete=False), inputs=()).reconciled)


if __name__ == "__main__":
    unittest.main()

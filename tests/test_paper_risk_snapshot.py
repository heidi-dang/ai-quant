"""Exact, fail-closed synthetic capital and position reconciliation fixtures."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import unittest

from ai_quant.domain import Environment, Mandate, Scope, SpotProposal
from ai_quant.paper_risk_snapshot import (
    BalanceEvidence, PaperRiskSnapshotEvidence, PendingCommitment,
    PositionObservation, SnapshotVerificationError, reconcile_snapshot,
)
from ai_quant.risk import evaluate_paper


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
BALANCE = BalanceEvidence(
    SCOPE, 7, T, D("1000"), D("900"), D("100"), D("100"),
    D("800"), D("5"), "a" * 64,
)
POSITION = PositionObservation(
    SCOPE, 7, T, "BTC/AUD", ("settled-1",), D("0.25"), D("99"), D("1"),
    D("80"), D("3"), T, "b" * 64, "c" * 64,
)
COMMITMENT = PendingCommitment(
    SCOPE, 7, T, "pending-1", "BTC/AUD", "group-1", D("100"), D("4"), "d" * 64,
)
SNAPSHOT = PaperRiskSnapshotEvidence(
    1, SCOPE, 7, T, BALANCE, (COMMITMENT,), (POSITION,), True, False, False, "e" * 64,
)


def verify(evidence=SNAPSHOT, **overrides):
    values = dict(expected_scope=SCOPE, expected_revision=7,
                  expected_digest=evidence.sha256, now=T)
    values.update(overrides)
    return reconcile_snapshot(evidence, **values)


class SnapshotTests(unittest.TestCase):
    def test_paid_fees_and_outstanding_liabilities_are_counted_once(self):
        state = verify()
        self.assertEqual(state.scope, SCOPE)
        self.assertEqual(state.equity_aud, D("975"))
        self.assertEqual(state.available_cash_aud, D("795"))
        self.assertEqual(state.committed_capital_aud, D("200"))
        self.assertEqual(state.open_planned_risk_aud, D("7"))
        self.assertTrue(state.reconciled)
        self.assertFalse(state.unknown_commitments)
        self.assertEqual(state.observed_at, T)
        with self.assertRaises(FrozenInstanceError):
            SNAPSHOT.revision = 8

    def test_risk_bridge_does_not_create_authority(self):
        state = verify()
        proposal = SpotProposal("new", "new-group", SCOPE, "TEST/AUD", D("1"),
                                D("20"), D("19"), D("0.1"), D("0.9"), T,
                                T + timedelta(seconds=30))
        mandate = Mandate(D("0.8"), D("1000"), D("10"), D("1"))
        decision = evaluate_paper(mandate, state, proposal, T)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.cash_commitment_aud, D("20.1"))

    def test_context_independent_exact_values_and_explicit_marks(self):
        evidence = replace(SNAPSHOT, positions=(replace(
            POSITION, conservative_value_aud=D("120.12345678")),))
        expected = verify(evidence)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(verify(evidence), expected)
            self.assertEqual(expected.equity_aud, D("1015.12345678"))
            self.assertEqual(expected.available_cash_aud, D("795"))
        worthless = replace(SNAPSHOT, positions=(replace(POSITION, conservative_value_aud=D("0")),))
        self.assertEqual(verify(worthless).equity_aud, D("895"))

    def test_exact_ledger_reconciliation_is_required(self):
        for changes in (
            dict(opening_cash_aud=D("1001")), dict(cash_balance_aud=D("901")),
            dict(consumed_cash_aud=D("99")), dict(reserved_cash_aud=D("99")),
            dict(available_cash_before_liabilities_aud=D("799")),
            dict(outstanding_liabilities_aud=D("801")),
        ):
            with self.subTest(changes=changes), self.assertRaises(SnapshotVerificationError):
                verify(replace(SNAPSHOT, balance=replace(BALANCE, **changes)))
        with self.assertRaises(SnapshotVerificationError):
            verify(replace(SNAPSHOT, positions=()))
        with self.assertRaises(SnapshotVerificationError):
            verify(replace(SNAPSHOT, commitments=()))

    def test_unknown_unreconciled_and_mismatched_snapshot_denied(self):
        for change in (dict(reconciled=False), dict(unknown_commitments=True),
                       dict(unknown_liabilities=True)):
            with self.subTest(change=change), self.assertRaises(SnapshotVerificationError):
                verify(replace(SNAPSHOT, **change))
        for changes in (
            dict(expected_scope=Scope("different", Environment.PAPER)),
            dict(expected_scope=Scope("fixture", Environment.DEMO)),
            dict(expected_revision=6), dict(expected_digest="f" * 64),
        ):
            with self.subTest(changes=changes), self.assertRaises(SnapshotVerificationError):
                verify(**changes)

    def test_scope_revision_observation_and_position_mark_must_be_current(self):
        for row_name, row in (("balance", BALANCE), ("commitments", COMMITMENT),
                              ("positions", POSITION)):
            for changes in (dict(scope=Scope("other", Environment.PAPER)), dict(revision=8),
                            dict(observed_at=T - timedelta(seconds=1))):
                changed = replace(row, **changes)
                value = changed if row_name == "balance" else (changed,)
                with self.subTest(row=row_name, changes=changes), self.assertRaises(
                    SnapshotVerificationError
                ):
                    verify(replace(SNAPSHOT, **{row_name: value}))
        for offset in (-61, 1):
            evidence = replace(SNAPSHOT, positions=(replace(
                POSITION, valuation_observed_at=T + timedelta(seconds=offset)),))
            with self.assertRaises(SnapshotVerificationError):
                verify(evidence)
        self.assertEqual(verify(now=T + timedelta(seconds=60)).equity_aud, D("975"))
        for offset in (-1, 61):
            with self.assertRaises(SnapshotVerificationError):
                verify(now=T + timedelta(seconds=offset))

    def test_duplicate_or_overlapping_order_evidence_cannot_double_count(self):
        duplicate = replace(COMMITMENT)
        overlap = replace(COMMITMENT, order_id="settled-1")
        other_position = replace(POSITION, symbol="ETH/AUD")
        for changes in (
            dict(commitments=(COMMITMENT, duplicate)),
            dict(commitments=(overlap,)),
            dict(positions=(POSITION, other_position)),
            dict(positions=(POSITION, POSITION)),
        ):
            with self.subTest(changes=changes), self.assertRaises(
                (ValueError, SnapshotVerificationError)
            ):
                verify(replace(SNAPSHOT, **changes))

    def test_bridge_rejects_unrepresentable_exact_amounts_without_rounding(self):
        evidence = replace(SNAPSHOT, positions=(replace(
            POSITION, conservative_value_aud=D("80.0000000000000001")),))
        with self.assertRaises(SnapshotVerificationError):
            verify(evidence)
        evidence = replace(SNAPSHOT, positions=(replace(
            POSITION, conservative_value_aud=D("80.0000000000000000")),))
        self.assertEqual(verify(evidence).equity_aud, D("975"))
        evidence = replace(SNAPSHOT, positions=(replace(
            POSITION, conservative_value_aud=D("1000000000000")),))
        with self.assertRaises(SnapshotVerificationError):
            verify(evidence)

    def test_empty_and_fully_liability_encumbered_cash(self):
        balance = replace(BALANCE, cash_balance_aud=D("1000"), consumed_cash_aud=D("0"),
                          reserved_cash_aud=D("0"),
                          available_cash_before_liabilities_aud=D("1000"),
                          outstanding_liabilities_aud=D("1000"))
        evidence = replace(SNAPSHOT, balance=balance, commitments=(), positions=())
        state = verify(evidence)
        self.assertEqual(state.equity_aud, 0)
        self.assertEqual(state.available_cash_aud, 0)
        self.assertEqual(state.committed_capital_aud, 0)
        self.assertEqual(state.open_planned_risk_aud, 0)

    def test_sixteen_place_inputs_reconcile_exactly_when_bridge_representable(self):
        position = replace(POSITION, principal_cost_aud=D("99.0000000000000001"),
                           paid_fees_aud=D("0.9999999999999999"))
        evidence = replace(SNAPSHOT, positions=(position,))
        self.assertEqual(verify(evidence), verify())
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(verify(evidence), verify())

    def test_independent_snapshot_digest_oracle(self):
        scope = {"sleeve": "fixture", "environment": "paper"}
        header = {"scope": scope, "revision": 7, "observed_at": "2026-01-01T00:00:00.000000Z"}
        body = {
            "schema_version": 1, "kind": "paper_risk_snapshot", **header,
            "balance": {**header, "opening_cash_aud": "1000", "cash_balance_aud": "900",
                        "consumed_cash_aud": "100", "reserved_cash_aud": "100",
                        "available_cash_before_liabilities_aud": "800",
                        "outstanding_liabilities_aud": "5", "evidence_sha256": "a" * 64},
            "commitments": [{**header, "order_id": "pending-1", "symbol": "BTC/AUD",
                             "position_group_id": "group-1", "remaining_cash_aud": "100",
                             "planned_loss_aud": "4", "evidence_sha256": "d" * 64}],
            "positions": [{**header, "symbol": "BTC/AUD", "order_ids": ["settled-1"],
                           "quantity": "0.25", "principal_cost_aud": "99", "paid_fees_aud": "1",
                           "conservative_value_aud": "80", "planned_loss_aud": "3",
                           "valuation_observed_at": header["observed_at"],
                           "position_evidence_sha256": "b" * 64,
                           "valuation_evidence_sha256": "c" * 64}],
            "reconciled": True, "unknown_commitments": False, "unknown_liabilities": False,
            "reconciliation_evidence_sha256": "e" * 64,
        }
        expected = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(SNAPSHOT.sha256, expected)

    def test_digest_changes_for_every_kind_of_evidence(self):
        for changes in (
            dict(balance=replace(BALANCE, evidence_sha256="f" * 64)),
            dict(commitments=(replace(COMMITMENT, planned_loss_aud=D("4.1")),)),
            dict(positions=(replace(POSITION, conservative_value_aud=D("81")),)),
            dict(positions=(replace(POSITION, valuation_evidence_sha256="f" * 64),)),
            dict(reconciliation_evidence_sha256="f" * 64),
            dict(unknown_liabilities=True),
        ):
            changed = replace(SNAPSHOT, **changes)
            self.assertNotEqual(changed.sha256, SNAPSHOT.sha256)
            with self.assertRaises(SnapshotVerificationError):
                verify(changed, expected_digest=SNAPSHOT.sha256)

    def test_malformed_types_and_nonpaper_values_rejected(self):
        for obj, changes in (
            (BALANCE, dict(opening_cash_aud=1000.0)),
            (BALANCE, dict(reserved_cash_aud=D("NaN"))),
            (BALANCE, dict(outstanding_liabilities_aud=D("-0"))),
            (BALANCE, dict(evidence_sha256="A" * 64)),
            (COMMITMENT, dict(planned_loss_aud=D("0"))),
            (COMMITMENT, dict(order_id="")),
            (POSITION, dict(quantity=D("0"))),
            (POSITION, dict(symbol="AUD/AUD")),
            (POSITION, dict(planned_loss_aud=D("0"))),
            (POSITION, dict(order_ids=("a", "a"))),
            (POSITION, dict(order_ids=["a"])),
            (POSITION, dict(valuation_observed_at=T.replace(tzinfo=None))),
            (SNAPSHOT, dict(schema_version=True)),
            (SNAPSHOT, dict(revision=True)),
            (SNAPSHOT, dict(reconciled=1)),
            (SNAPSHOT, dict(commitments=[])),
            (SNAPSHOT, dict(scope=Scope("fixture", Environment.DEMO))),
        ):
            with self.subTest(obj=obj, changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(obj, **changes)

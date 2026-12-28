"""Offline integration checks for non-binding paper candidate admission."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import unittest

from ai_quant.contracts import SpotInstrument
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.paper_candidate import CandidateReason, evaluate_candidate
from ai_quant.risk import Reason, evaluate_paper


D = Decimal
T = datetime(2026, 1, 2, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
MANDATE = Mandate(D("0.6"), D("10000"), D("10"), D("1"))
SNAPSHOT = FinancialSnapshot(SCOPE, D("10000"), D("10000"), D("0"),
                             D("0"), T, True, False)
PROPOSAL = SpotProposal("proposal-1", "group-1", SCOPE, "TEST/AUD",
                        D("3.125"), D("20.12"), D("19"), D("1.25"), D("0.8"),
                        T, T + timedelta(seconds=120))
INSTRUMENT = SpotInstrument("fixture-venue", "TEST", "AUD", 2, 8,
                            D("0.01"), D("0.00000001"), D("0.00000001"),
                            D("100"), D("5"))


def assess(**overrides):
    values = dict(mandate=MANDATE, snapshot=SNAPSHOT, proposal=PROPOSAL,
                  instrument=INSTRUMENT, expected_venue="fixture-venue",
                  instrument_observed_at=T, order_id="order-1", now=T)
    values.update(overrides)
    return evaluate_candidate(**values)


class CandidateTests(unittest.TestCase):
    def assert_rejected(self, result):
        self.assertFalse(result.allowed)
        self.assertIsNone(result.intent)
        self.assertIsNone(result.intent_digest)

    def test_allowed_returns_nonbinding_intent_and_risk(self):
        result = assess()
        self.assertTrue(result.allowed)
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.intent.proposal, PROPOSAL)
        self.assertEqual(result.intent.order_id, "order-1")
        self.assertEqual(result.intent.cash_commitment_aud, D("64.125"))
        self.assertEqual(result.risk, evaluate_paper(MANDATE, SNAPSHOT, PROPOSAL, T))
        self.assertRegex(result.intent_digest, r"^[0-9a-f]{64}$")
        self.assertEqual(result, assess())
        with self.assertRaises(FrozenInstanceError):
            result.intent_digest = "0" * 64

    def test_digest_matches_independent_wire_oracle(self):
        timestamp = "2026-01-02T00:00:00.000000Z"
        scope = {"sleeve": "fixture", "environment": "paper"}
        body = {
            "contract": "paper-candidate", "schema_version": 1,
            "risk_policy": "paper-fixture-v1", "expected_venue": "fixture-venue",
            "instrument_observed_at": timestamp,
            "order": {"order_id": "order-1", "created_at": timestamp, "proposal": {
                "proposal_id": "proposal-1", "position_group_id": "group-1", "scope": scope,
                "symbol": "TEST/AUD", "quantity": "3.125", "entry_price_aud": "20.12",
                "stop_price_aud": "19", "cost_buffer_aud": "1.25", "win_probability": "0.8",
                "observed_at": timestamp, "expires_at": "2026-01-02T00:02:00.000000Z",
            }},
            "mandate": {"min_win_probability": "0.6", "capital_aud": "10000",
                        "max_notional_pct": "10", "max_loss_pct": "1"},
            "snapshot": {"scope": scope, "equity_aud": "10000", "available_cash_aud": "10000",
                         "committed_capital_aud": "0", "open_planned_risk_aud": "0",
                         "observed_at": timestamp, "reconciled": True, "unknown_commitments": False},
            "instrument": {"schema_version": 1, "venue": "fixture-venue", "base": "TEST",
                           "quote": "AUD", "product": "spot", "settlement": "AUD",
                           "multiplier": "1", "inverse": False, "price_precision": 2,
                           "quantity_precision": 8, "tick_size": "0.01",
                           "lot_size": "0.00000001", "min_quantity": "0.00000001",
                           "max_quantity": "100", "min_notional_aud": "5"},
            "risk": {"notional_aud": "62.87500", "planned_loss_aud": "4.75000",
                     "cash_commitment_aud": "64.12500"},
        }
        wire = json.dumps(body, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")
        self.assertEqual(assess().intent_digest, hashlib.sha256(wire).hexdigest())

    def test_digest_binds_every_candidate_context(self):
        original = assess().intent_digest
        changes = (
            dict(order_id="order-2"),
            dict(proposal=replace(PROPOSAL, proposal_id="proposal-2")),
            dict(proposal=replace(PROPOSAL, position_group_id="group-2")),
            dict(proposal=replace(PROPOSAL, quantity=D("3.126"))),
            dict(proposal=replace(PROPOSAL, entry_price_aud=D("20.13"))),
            dict(proposal=replace(PROPOSAL, stop_price_aud=D("19.01"))),
            dict(proposal=replace(PROPOSAL, cost_buffer_aud=D("1.24"))),
            dict(proposal=replace(PROPOSAL, win_probability=D("0.81"))),
            dict(proposal=replace(PROPOSAL, observed_at=T - timedelta(seconds=1))),
            dict(proposal=replace(PROPOSAL, expires_at=T + timedelta(seconds=119))),
            dict(mandate=replace(MANDATE, min_win_probability=D("0.61"))),
            dict(mandate=replace(MANDATE, capital_aud=D("9999"))),
            dict(mandate=replace(MANDATE, max_notional_pct=D("9"))),
            dict(mandate=replace(MANDATE, max_loss_pct=D("0.9"))),
            dict(snapshot=replace(SNAPSHOT, equity_aud=D("9999"))),
            dict(snapshot=replace(SNAPSHOT, available_cash_aud=D("9999"))),
            dict(snapshot=replace(SNAPSHOT, committed_capital_aud=D("1"))),
            dict(snapshot=replace(SNAPSHOT, open_planned_risk_aud=D("1"))),
            dict(snapshot=replace(SNAPSHOT, observed_at=T - timedelta(seconds=1))),
            dict(instrument=replace(INSTRUMENT, venue="other"), expected_venue="other"),
            dict(instrument=replace(INSTRUMENT, min_notional_aud=D("6"))),
            dict(instrument_observed_at=T - timedelta(seconds=1)),
            dict(now=T + timedelta(seconds=1)),
        )
        for change in changes:
            with self.subTest(change=change):
                result = assess(**change)
                self.assertTrue(result.allowed)
                self.assertNotEqual(result.intent_digest, original)
        scope = Scope("different", Environment.PAPER)
        result = assess(snapshot=replace(SNAPSHOT, scope=scope),
                        proposal=replace(PROPOSAL, scope=scope))
        self.assertTrue(result.allowed)
        self.assertNotEqual(result.intent_digest, original)
        result = assess(proposal=replace(PROPOSAL, symbol="OTHER/AUD"),
                        instrument=replace(INSTRUMENT, base="OTHER"))
        self.assertTrue(result.allowed)
        self.assertNotEqual(result.intent_digest, original)

    def test_freshness_and_scope_fail_closed(self):
        cases = (
            (dict(snapshot=replace(SNAPSHOT, observed_at=T - timedelta(seconds=61))),
             Reason.STALE_SNAPSHOT),
            (dict(snapshot=replace(SNAPSHOT, observed_at=T + timedelta(seconds=1))),
             Reason.STALE_SNAPSHOT),
            (dict(proposal=replace(PROPOSAL, observed_at=T - timedelta(seconds=61))),
             Reason.STALE_PROPOSAL),
            (dict(now=PROPOSAL.expires_at), Reason.STALE_PROPOSAL),
            (dict(snapshot=replace(SNAPSHOT, scope=Scope("other", Environment.PAPER))),
             Reason.SCOPE_MISMATCH),
            (dict(snapshot=replace(SNAPSHOT, reconciled=False)), Reason.UNRECONCILED),
            (dict(snapshot=replace(SNAPSHOT, unknown_commitments=True)), Reason.UNKNOWN_COMMITMENTS),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes):
                result = assess(**changes)
                self.assert_rejected(result)
                self.assertIn(reason, result.risk.reasons)
        for env in Environment:
            if env is not Environment.PAPER:
                scope = Scope("fixture", env)
                result = assess(snapshot=replace(SNAPSHOT, scope=scope),
                                proposal=replace(PROPOSAL, scope=scope))
                self.assert_rejected(result)
                self.assertIn(Reason.ENVIRONMENT_DISABLED, result.risk.reasons)

    def test_instrument_freshness_boundary(self):
        for offset in (-61, 1):
            result = assess(instrument_observed_at=T + timedelta(seconds=offset))
            self.assert_rejected(result)
            self.assertIn(CandidateReason.STALE_INSTRUMENT, result.reasons)
        self.assertTrue(assess(instrument_observed_at=T - timedelta(seconds=60)).allowed)

    def test_symbol_and_venue_must_match(self):
        for changes, reason in (
            (dict(instrument=replace(INSTRUMENT, base="OTHER")), CandidateReason.SYMBOL_MISMATCH),
            (dict(expected_venue="other"), CandidateReason.VENUE_MISMATCH),
        ):
            result = assess(**changes)
            self.assert_rejected(result)
            self.assertIn(reason, result.reasons)

    def test_entry_and_stop_constraints(self):
        for changes, reason in (
            (dict(proposal=replace(PROPOSAL, entry_price_aud=D("20.121"))),
             CandidateReason.INVALID_ENTRY),
            (dict(proposal=replace(PROPOSAL, stop_price_aud=D("19.001"))),
             CandidateReason.INVALID_STOP),
            (dict(instrument=replace(INSTRUMENT, lot_size=D("0.01"), min_quantity=D("0.01"))),
             CandidateReason.INVALID_ENTRY),
            (dict(instrument=replace(INSTRUMENT, max_quantity=D("3"))),
             CandidateReason.INVALID_ENTRY),
            (dict(instrument=replace(INSTRUMENT, min_notional_aud=D("63"))),
             CandidateReason.INVALID_ENTRY),
            (dict(instrument=replace(INSTRUMENT, min_notional_aud=D("60"))),
             CandidateReason.INVALID_STOP),
        ):
            with self.subTest(changes=changes):
                result = assess(**changes)
                self.assert_rejected(result)
                self.assertIn(reason, result.reasons)

    def test_low_probability_and_capital_are_independent_vetoes(self):
        result = assess(proposal=replace(PROPOSAL, win_probability=D("0.59")))
        self.assert_rejected(result)
        self.assertIn(Reason.PROBABILITY_LIMIT, result.risk.reasons)
        result = assess(snapshot=replace(SNAPSHOT, available_cash_aud=D("0")))
        self.assert_rejected(result)
        self.assertIn(Reason.INSUFFICIENT_CASH, result.risk.reasons)

    def test_malformed_inputs_rejected_before_intent_creation(self):
        for changes in (
            dict(order_id=""), dict(order_id="x" * 65), dict(order_id=True),
            dict(expected_venue=""), dict(expected_venue="not a venue"),
            dict(instrument_observed_at=T.replace(tzinfo=None)),
            dict(now=T.replace(tzinfo=None)), dict(instrument=object()),
            dict(mandate=object()), dict(snapshot=object()), dict(proposal=object()),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                assess(**changes)

    def test_digest_and_financial_decision_ignore_ambient_precision(self):
        proposal = replace(PROPOSAL, quantity=D("3.12345678"))
        normal = assess(proposal=proposal)
        with localcontext() as context:
            context.prec = 2
            result = assess(proposal=proposal)
        self.assertTrue(result.allowed)
        self.assertEqual(result, normal)
        self.assertEqual(result.risk.notional_aud, D("62.8439504136"))

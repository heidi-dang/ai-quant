"""Offline independent exposure and mandate-cap adversarial oracles."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Mandate, Scope, SpotProposal
from ai_quant.paper_exposure import (
    CorrelationAssignment, ExposureEvidence, ExposureReason, ExposureVerificationError,
    HeldExposure, PendingExposure, assess_exposure,
)
from ai_quant.paper_risk_snapshot import (
    BalanceEvidence, PaperRiskSnapshotEvidence, PendingCommitment, PositionObservation,
    SnapshotVerificationError,
)


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
MANDATE = Mandate(D("0.7"), D("1000"), D("10"), D("1"))


def pending(order_id, symbol, group, *, venue="fixture-venue", quantity="1",
            entry="60", stop="59", cost="0.1"):
    return PendingExposure(SCOPE, 1, T, order_id, venue, symbol, group, D(quantity),
                           D(entry), D(stop), D(cost), "a" * 64)


def held(order_id, symbol, group, *, venue="fixture-venue", quantity="1",
         principal="20", upper="80", loss="2"):
    return HeldExposure(SCOPE, 1, T, order_id, venue, symbol, group, D(quantity),
                        D(principal), D(upper), D(loss), T, "b" * 64, "c" * 64)


def proposal(symbol="BTC/AUD", group="candidate-group", quantity="1", entry="60",
             stop="59", cost="0.1"):
    return SpotProposal("proposal-1", group, SCOPE, symbol, D(quantity), D(entry), D(stop),
                        D(cost), D("0.8"), T, T + timedelta(seconds=60))


def fixture(pending_rows=(), held_rows=(), *, candidate=None, buckets=None,
            lower_marks=None, opening="1000"):
    candidate = candidate or proposal()
    commitments = tuple(PendingCommitment(
        row.scope, row.revision, row.observed_at, row.order_id, row.symbol,
        row.position_group_id, row.quantity * row.max_fill_price_aud + row.cost_buffer_aud,
        row.quantity * (row.max_fill_price_aud - row.stop_price_aud) + row.cost_buffer_aud,
        row.evidence_sha256,
    ) for row in sorted(pending_rows, key=lambda row: row.order_id))
    positions = []
    for symbol in sorted({row.symbol for row in held_rows}):
        orders = [row for row in held_rows if row.symbol == symbol]
        positions.append(PositionObservation(
            SCOPE, 1, T, symbol, tuple(sorted(row.order_id for row in orders)),
            sum((row.quantity for row in orders), D("0")),
            sum((row.acquisition_principal_aud for row in orders), D("0")), D("0"),
            D(lower_marks[symbol]) if lower_marks and symbol in lower_marks
            else sum((row.quantity * row.upper_mark_price_aud for row in orders), D("0")),
            sum((row.planned_loss_aud for row in orders), D("0")), T, "b" * 64, "d" * 64,
        ))
    reserved = sum((row.remaining_cash_aud for row in commitments), D("0"))
    consumed = sum((row.principal_cost_aud for row in positions), D("0"))
    gross_cash = D(opening) - consumed
    balance = BalanceEvidence(SCOPE, 1, T, D(opening), gross_cash, consumed, reserved,
                              gross_cash - reserved, D("0"), "e" * 64)
    snapshot = PaperRiskSnapshotEvidence(
        1, SCOPE, 1, T, balance, commitments, tuple(positions), True, False, False, "f" * 64)
    symbols = {candidate.symbol} | {row.symbol for row in pending_rows + held_rows}
    correlations = tuple(CorrelationAssignment(
        SCOPE, 1, T, symbol, buckets[symbol] if buckets else "bucket-" + symbol.split("/")[0],
        "1" * 64, True,
    ) for symbol in sorted(symbols))
    exposure = ExposureEvidence(
        1, SCOPE, 1, T, snapshot.sha256,
        tuple(sorted(pending_rows, key=lambda row: row.order_id)),
        tuple(sorted(held_rows, key=lambda row: row.order_id)), correlations,
    )
    return snapshot, exposure, candidate


def assess(fixture_values, **overrides):
    snapshot, exposure, candidate = fixture_values
    values = dict(mandate=MANDATE, snapshot_evidence=snapshot, exposure_evidence=exposure,
                  proposal=candidate, candidate_venue="fixture-venue",
                  candidate_order_id="candidate-1", expected_scope=SCOPE,
                  expected_revision=1, expected_snapshot_digest=snapshot.sha256,
                  expected_exposure_digest=exposure.sha256, now=T)
    values.update(overrides)
    return assess_exposure(**values)


class ExposureTests(unittest.TestCase):
    def test_authorized_equity_never_expands_with_gains_and_shrinks_with_loss(self):
        for opening, expected in (("1200", D("1000")), ("800", D("800"))):
            result = assess(fixture(opening=opening))
            self.assertTrue(result.allowed)
            self.assertEqual(result.authorized_equity_aud, expected)
            self.assertEqual(result.gross_notional_aud, D("60"))
            self.assertEqual(result.linked_notional_aud, D("60"))

    def test_split_same_instrument_across_groups_and_venues_denied(self):
        row = pending("pending-1", "BTC/AUD", "other-group", venue="other-venue")
        result = assess(fixture((row,)))
        self.assertTrue(result.base_risk.allowed)
        self.assertFalse(result.allowed)
        self.assertIn(ExposureReason.GROUP_NOTIONAL_LIMIT, result.reasons)
        self.assertEqual(result.linked_notional_aud, D("120"))

    def test_group_linkage_transitive_across_symbols(self):
        rows = (
            pending("a", "BTC/AUD", "group-1", entry="30", stop="29"),
            pending("b", "ETH/AUD", "group-1", entry="30", stop="29"),
            pending("c", "ETH/AUD", "group-2", entry="30", stop="29"),
        )
        candidate = proposal("TEST/AUD", "group-2", entry="20", stop="19")
        result = assess(fixture(rows, candidate=candidate))
        self.assertFalse(result.allowed)
        self.assertIn(ExposureReason.GROUP_NOTIONAL_LIMIT, result.reasons)
        self.assertEqual(result.linked_notional_aud, D("110"))

    def test_held_upper_mark_and_paid_cost_conservative_notional(self):
        row = held("held-1", "BTC/AUD", "held-group")
        candidate = proposal(entry="30", stop="29")
        result = assess(fixture(held_rows=(row,), candidate=candidate,
                                lower_marks={"BTC/AUD": "50"}))
        self.assertTrue(result.base_risk.allowed)
        self.assertFalse(result.allowed)
        self.assertEqual(result.linked_notional_aud, D("110"))
        # A depressed mark does not create headroom below acquisition principal.
        row = held("held-1", "BTC/AUD", "held-group", principal="80", upper="20")
        result = assess(fixture(held_rows=(row,), candidate=candidate,
                                lower_marks={"BTC/AUD": "20"}))
        self.assertFalse(result.allowed)
        self.assertEqual(result.linked_notional_aud, D("110"))

    def test_correlated_risk_is_independent_of_group_and_aggregate(self):
        rows = (
            pending("a", "BTC/AUD", "one", entry="50", stop="42", cost="1"),
            pending("b", "ETH/AUD", "two", entry="50", stop="42", cost="1"),
        )
        candidate = proposal("TEST/AUD", "three", entry="30", stop="28", cost="1")
        result = assess(fixture(rows, candidate=candidate,
                                buckets={"BTC/AUD": "shared", "ETH/AUD": "shared",
                                         "TEST/AUD": "shared"}))
        self.assertTrue(result.base_risk.allowed)
        self.assertEqual(result.gross_notional_aud, D("130"))
        self.assertEqual(result.aggregate_planned_loss_aud, D("21"))
        self.assertEqual(result.correlation_bucket_loss_aud, D("21"))
        self.assertIn(ExposureReason.CORRELATED_RISK_LIMIT, result.reasons)
        self.assertFalse(result.allowed)
        independent = assess(fixture(rows, candidate=candidate))
        self.assertTrue(independent.allowed)
        self.assertEqual(independent.gross_notional_aud, D("130"))
        self.assertEqual(independent.linked_notional_aud, D("30"))

    def test_user_caps_stricter_than_independent_hard_caps(self):
        row = pending("a", "BTC/AUD", "group", entry="40", stop="38")
        candidate = proposal(entry="40", stop="38")
        values = fixture((row,), candidate=candidate)
        result = assess(values, mandate=replace(MANDATE, max_notional_pct=D("7")))
        self.assertIn(ExposureReason.GROUP_NOTIONAL_LIMIT, result.reasons)
        result = assess(values, mandate=replace(MANDATE, max_loss_pct=D("0.4")))
        self.assertIn(ExposureReason.GROUP_LOSS_LIMIT, result.reasons)
        result = assess(fixture((pending("a", "BTC/AUD", "group"),)),
                        mandate=replace(MANDATE, max_notional_pct=D("100")))
        self.assertIn(ExposureReason.GROUP_NOTIONAL_LIMIT, result.reasons)

    def test_exact_arithmetic_no_ambient_context_or_fee_double_counting(self):
        row = pending("a", "BTC/AUD", "group", quantity="0.12345678",
                      entry="20", stop="19", cost="0.1")
        candidate = proposal(quantity="0.12345678", entry="20", stop="19", cost="0.1")
        values = fixture((row,), candidate=candidate)
        normal = assess(values)
        with localcontext() as context:
            context.prec = 2
            result = assess(values)
        self.assertEqual(result, normal)
        self.assertEqual(result.gross_notional_aud, D("4.93827120"))
        self.assertEqual(result.aggregate_planned_loss_aud, D("0.44691356"))
        self.assertTrue(result.allowed)

    def test_unknown_correlation_and_future_stale_marks_fail_closed(self):
        values = fixture(held_rows=(held("held-1", "BTC/AUD", "x"),))
        snapshot, exposure, candidate = values
        for changed in (
            replace(exposure, correlations=()),
            replace(exposure, correlations=(replace(exposure.correlations[0],
                                                     observed_at=T + timedelta(seconds=1)),)),
            replace(exposure, correlations=(replace(exposure.correlations[0],
                                                     observed_at=T - timedelta(seconds=61)),)),
            replace(exposure, held=(replace(exposure.held[0],
                                            mark_observed_at=T + timedelta(seconds=1)),)),
            replace(exposure, held=(replace(exposure.held[0],
                                            mark_observed_at=T - timedelta(seconds=61)),)),
        ):
            with self.subTest(changed=changed), self.assertRaises(ExposureVerificationError):
                assess((snapshot, changed, candidate))

    def test_exact_scope_and_reconciled_evidence_matching(self):
        values = fixture((pending("a", "BTC/AUD", "group"),))
        snapshot, exposure, candidate = values
        for changed in (
            replace(exposure, pending=()),
            replace(exposure, pending=(replace(exposure.pending[0], position_group_id="other"),)),
            replace(exposure, pending=(replace(exposure.pending[0], max_fill_price_aud=D("59.5")),)),
            replace(exposure, pending=(replace(exposure.pending[0], evidence_sha256="9" * 64),)),
            replace(exposure, pending=(replace(exposure.pending[0], scope=Scope("other", Environment.PAPER)),)),
            replace(exposure, pending=(replace(exposure.pending[0], revision=2),)),
            replace(exposure, snapshot_sha256="9" * 64),
        ):
            with self.subTest(changed=changed), self.assertRaises(ExposureVerificationError):
                assess((snapshot, changed, candidate))
        for overrides in (dict(expected_exposure_digest="9" * 64), dict(candidate_order_id="a"),
                          dict(proposal=replace(candidate, scope=Scope("other", Environment.PAPER)))):
            with self.subTest(overrides=overrides), self.assertRaises(ExposureVerificationError):
                assess(values, **overrides)
        with self.assertRaises(SnapshotVerificationError):
            assess(values, snapshot_evidence=replace(snapshot, unknown_liabilities=True),
                   expected_snapshot_digest=replace(snapshot, unknown_liabilities=True).sha256)

    def test_held_position_quantities_risks_and_marks_reconcile(self):
        values = fixture(held_rows=(held("held-1", "BTC/AUD", "x"),))
        snapshot, exposure, candidate = values
        for changes in (
            dict(quantity=D("0.5")), dict(acquisition_principal_aud=D("19")),
            dict(planned_loss_aud=D("1")), dict(upper_mark_price_aud=D("79")),
            dict(position_evidence_sha256="9" * 64), dict(symbol="ETH/AUD"),
        ):
            with self.subTest(changes=changes), self.assertRaises(ExposureVerificationError):
                assess((snapshot, replace(exposure, held=(replace(exposure.held[0], **changes),)),
                        candidate))

    def test_unknown_correlation_status_is_not_an_assignment(self):
        snapshot, exposure, candidate = fixture()
        unknown = replace(exposure.correlations[0], verified=False)
        with self.assertRaises(ExposureVerificationError):
            assess((snapshot, replace(exposure, correlations=(unknown,)), candidate))

    def test_aggregate_and_gross_caps_independent_of_committed_cash(self):
        held_rows = tuple(held(f"h{i}", f"ASSET{i}/AUD", f"g{i}", principal="1",
                               upper="90") for i in range(11))
        candidate = proposal("TEST/AUD", "new", entry="20", stop="19")
        result = assess(fixture(held_rows=held_rows, candidate=candidate,
                                lower_marks={row.symbol: "1" for row in held_rows}))
        self.assertTrue(result.base_risk.allowed)
        self.assertEqual(result.gross_notional_aud, D("1010"))
        self.assertEqual(result.net_notional_aud, D("1010"))
        self.assertIn(ExposureReason.PORTFOLIO_GROSS_LIMIT, result.reasons)
        pending_rows = tuple(pending(f"p{i}", f"ASSET{i}/AUD", f"g{i}", entry="50",
                                     stop="42", cost="1") for i in range(4))
        result = assess(fixture(pending_rows, candidate=candidate))
        self.assertIn(ExposureReason.AGGREGATE_RISK_LIMIT, result.reasons)
        self.assertFalse(result.allowed)

    def test_venue_and_group_metadata_are_digest_bound(self):
        snapshot, exposure, candidate = fixture((pending("a", "BTC/AUD", "group"),))
        original = exposure.sha256
        for changes in (dict(venue="other-venue"), dict(position_group_id="other")):
            mutated = replace(exposure, pending=(replace(exposure.pending[0], **changes),))
            self.assertNotEqual(mutated.sha256, original)
            with self.assertRaises(ExposureVerificationError):
                assess((snapshot, mutated, candidate), expected_exposure_digest=original)

    def test_malformed_inputs_and_immutable_assessment(self):
        values = fixture()
        result = assess(values)
        with self.assertRaises(FrozenInstanceError):
            result.gross_notional_aud = D("0")
        row = pending("a", "BTC/AUD", "group")
        for changes in (
            dict(venue=""), dict(symbol="AUD/AUD"), dict(quantity=1.0),
            dict(max_fill_price_aud=D("NaN")), dict(stop_price_aud=D("61")),
            dict(cost_buffer_aud=D("0")), dict(scope=Scope("fixture", Environment.DEMO)),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(row, **changes)

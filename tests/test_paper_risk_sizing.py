"""Independent exact synthetic sizing oracles for WP74/F41-F45."""

from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
import random
import unittest

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.paper_risk_sizing import (
    SizingConstraint, SizingCostModel, SizingReason, SizingRequest, SizingStatus,
    size_paper_position,
)
from ai_quant.paper_valuation import InstrumentForm
from tests.test_paper_exposure import fixture, held, pending, proposal, MANDATE, SCOPE, T


D = Decimal
REQUEST = SizingRequest(
    1, SCOPE, "proposal-size", "candidate-size", "new-group", "fixture-venue", "BTC/AUD",
    InstrumentForm.LINEAR_SPOT, D("5"), D("20"), D("18"), D("18"),
    SizingCostModel(0, 0, D("0"), D("0.2")), D("0.8"), T, T + timedelta(seconds=60),
)
INSTRUMENT = SpotInstrument("fixture-venue", "BTC", "AUD", 2, 0, D("0.01"),
                            D("1"), D("1"), D("100"), D("1"))


def evidence(request=REQUEST, *, pending_rows=(), held_rows=(), opening="1000", buckets=None):
    candidate = proposal(request.symbol, request.position_group_id)
    snapshot, exposure, _ = fixture(pending_rows, held_rows, candidate=candidate,
                                   opening=opening, buckets=buckets)
    return snapshot, exposure


def size(request=REQUEST, instrument=INSTRUMENT, **overrides):
    snapshot, exposure = evidence(request)
    values = dict(mandate=MANDATE, snapshot_evidence=snapshot, exposure_evidence=exposure,
                  instrument=instrument, expected_snapshot_digest=snapshot.sha256,
                  expected_exposure_digest=exposure.sha256,
                  expected_instrument_digest=canonical_hash(instrument.to_dict()),
                  instrument_observed_at=T, now=T)
    values.update(overrides)
    return size_paper_position(request, **values)


def fixture_overrides(snapshot, exposure):
    return dict(snapshot_evidence=snapshot, exposure_evidence=exposure,
                expected_snapshot_digest=snapshot.sha256, expected_exposure_digest=exposure.sha256)


def ceil8(value):
    units = value * 100000000
    return Fraction(-(-units.numerator // units.denominator), 100000000)


class SizingTests(unittest.TestCase):
    def test_f41_gains_do_not_increase_allocation_and_losses_reduce_capacity(self):
        request = replace(REQUEST, strategy_stop_aud=D("19"), adverse_stop_fill_aud=D("19"))
        for opening, equity, quantity in (("1200", D("1000"), D("5")), ("800", D("800"), D("4"))):
            snapshot, exposure = evidence(request, opening=opening)
            result = size(request, **fixture_overrides(snapshot, exposure))
            self.assertEqual(result.status, SizingStatus.SIZED_FIXTURE)
            self.assertEqual(result.authorized_equity_aud, equity)
            self.assertEqual(result.quantity_base, quantity)
            self.assertFalse(result.actionable)

    def test_f42_full_notional_not_margin_and_request_never_expands(self):
        request = replace(REQUEST, requested_max_quantity=D("7.5"), strategy_stop_aud=D("19"),
                          adverse_stop_fill_aud=D("19"))
        instrument = replace(INSTRUMENT, quantity_precision=1, lot_size=D("0.5"),
                             min_quantity=D("0.5"))
        result = size(request, instrument)
        self.assertEqual(result.quantity_base, D("5"))
        self.assertEqual(result.notional_aud, D("100"))
        self.assertIn(SizingConstraint.GROUP_NOTIONAL, result.next_lot_constraints)
        small = size(replace(request, requested_max_quantity=D("1.4")), instrument)
        self.assertEqual(small.quantity_base, D("1"))
        self.assertIn(SizingConstraint.REQUESTED_MAX, small.next_lot_constraints)

    def test_f43_planned_loss_with_per_unit_costs_exact_four_lots(self):
        result = size()
        self.assertEqual(result.status, SizingStatus.SIZED_FIXTURE)
        self.assertEqual(result.quantity_base, D("4"))
        self.assertEqual(result.notional_aud, D("80"))
        self.assertEqual(result.planned_loss_aud, D("8.8"))
        self.assertEqual(result.cost_buffer_aud, D("0.8"))
        self.assertEqual(result.cash_commitment_aud, D("80.8"))
        self.assertIn(SizingConstraint.GROUP_PLANNED_LOSS, result.next_lot_constraints)
        self.assertEqual(result.modeled_adverse_stop_aud, D("18"))
        self.assertEqual(result.strategy_stop_aud, D("18"))
        self.assertFalse(result.actionable)
        with self.assertRaises(FrozenInstanceError):
            result.quantity_base = D("5")

    def test_f44_minimum_lot_not_rounded_up(self):
        request = replace(REQUEST, requested_max_quantity=D("1"))
        instrument = replace(INSTRUMENT, quantity_precision=1, lot_size=D("0.1"),
                             min_quantity=D("0.1"))
        mandate = replace(MANDATE, max_notional_pct=D("0.08"))
        result = size(request, instrument, mandate=mandate)
        self.assertEqual(result.status, SizingStatus.NO_FEASIBLE_SIZE)
        self.assertIsNone(result.quantity_base)
        self.assertIn(SizingReason.NO_FEASIBLE_LOT, result.reasons)

    def test_f45_same_symbol_across_venue_and_group_cannot_split_cap(self):
        request = replace(REQUEST, requested_max_quantity=D("3"), strategy_stop_aud=D("19"),
                          adverse_stop_fill_aud=D("19"))
        snapshot, exposure = evidence(
            request, pending_rows=(pending("existing", "BTC/AUD", "other-group", venue="other-venue"),))
        result = size(request, **fixture_overrides(snapshot, exposure))
        self.assertEqual(result.quantity_base, D("2"))
        self.assertEqual(result.notional_aud, D("40"))
        self.assertIn(SizingConstraint.GROUP_NOTIONAL, result.next_lot_constraints)

    def test_adverse_stop_is_not_squeezed_to_fit_size(self):
        result = size(replace(REQUEST, adverse_stop_fill_aud=D("16")))
        self.assertEqual(result.quantity_base, D("2"))
        self.assertEqual(result.strategy_stop_aud, D("18"))
        self.assertEqual(result.modeled_adverse_stop_aud, D("16"))
        self.assertEqual(result.planned_loss_aud, D("8.4"))

    def test_tick_rounding_and_fee_rounding_are_conservative_and_exact(self):
        request = replace(REQUEST, requested_max_quantity=D("0.337"), entry_bound_aud=D("10.001"),
                          strategy_stop_aud=D("9.9"), adverse_stop_fill_aud=D("9.899"),
                          costs=SizingCostModel(5, 7, D("0.00000001"), D("0.01234567")))
        instrument = replace(INSTRUMENT, quantity_precision=2, lot_size=D("0.01"),
                             min_quantity=D("0.01"), min_notional_aud=D("0.01"))
        result = size(request, instrument)
        self.assertEqual(result.quantity_base, D("0.33"))
        self.assertEqual(result.modeled_entry_price_aud, D("10.01"))
        self.assertEqual(result.modeled_adverse_stop_aud, D("9.89"))
        qty, price = Fraction(33, 100), Fraction(1001, 100)
        entry_fee = ceil8(qty * price * Fraction(5, 10000))
        exit_fee = ceil8(qty * price * Fraction(7, 10000))
        costs = ceil8(entry_fee + exit_fee + Fraction(1, 100000000)
                      + qty * Fraction(1234567, 100000000))
        self.assertEqual(Fraction(result.entry_fee_aud), entry_fee)
        self.assertEqual(Fraction(result.exit_fee_buffer_aud), exit_fee)
        self.assertEqual(Fraction(result.cost_buffer_aud), costs)
        self.assertEqual(Fraction(result.planned_loss_aud), qty * Fraction(12, 100) + costs)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(size(request, instrument), result)
        self.assertEqual(result.sha256, size(request, instrument).sha256)

    def test_cash_and_capital_are_independent_of_principal_notional(self):
        request = replace(REQUEST, strategy_stop_aud=D("19"), adverse_stop_fill_aud=D("19"))
        holdings = tuple(held(f"h{i}", f"ASSET{i}/AUD", f"g{i}", principal="90",
                              upper="90", loss="1") for i in range(10))
        snapshot, exposure = evidence(request, held_rows=holdings)
        result = size(request, **fixture_overrides(snapshot, exposure))
        self.assertEqual(result.quantity_base, D("4"))
        self.assertIn(SizingConstraint.AVAILABLE_CASH, result.next_lot_constraints)
        self.assertIn(SizingConstraint.CAPITAL_COMMITMENT, result.next_lot_constraints)

    def test_minimum_notional_rejects_without_increasing_quantity(self):
        instrument = replace(INSTRUMENT, min_notional_aud=D("85"))
        result = size(instrument=instrument)
        self.assertEqual(result.status, SizingStatus.NO_FEASIBLE_SIZE)
        self.assertIn(SizingReason.VENUE_MINIMUM, result.reasons)
        self.assertIsNone(result.quantity_base)

    def test_scope_pins_stale_or_unknown_evidence_and_unsupported_form_deny(self):
        for overrides in (
            dict(expected_snapshot_digest="f" * 64),
            dict(expected_exposure_digest="f" * 64),
            dict(expected_instrument_digest="f" * 64),
            dict(instrument_observed_at=T - timedelta(seconds=61)),
            dict(now=T + timedelta(seconds=60)),
        ):
            result = size(**overrides)
            self.assertEqual(result.status, SizingStatus.UNQUALIFIED)
            self.assertIsNone(result.quantity_base)
        snapshot, exposure = evidence()
        invalid = replace(snapshot, unknown_liabilities=True)
        invalid_exposure = replace(exposure, snapshot_sha256=invalid.sha256)
        self.assertEqual(size(**fixture_overrides(invalid, invalid_exposure)).status,
                         SizingStatus.UNQUALIFIED)
        self.assertEqual(size(replace(REQUEST, form=InstrumentForm.INVERSE)).status,
                         SizingStatus.UNQUALIFIED)
        self.assertEqual(size(instrument=replace(INSTRUMENT, venue="other")).status,
                         SizingStatus.UNQUALIFIED)

    def test_malformed_inputs_and_unrepresentable_adverse_stop_reject(self):
        for changes in (
            dict(requested_max_quantity=5.0), dict(entry_bound_aud=D("NaN")),
            dict(strategy_stop_aud=D("21")), dict(adverse_stop_fill_aud=D("19")),
            dict(observed_at=T.replace(tzinfo=None)), dict(costs=object()),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(REQUEST, **changes)
        result = size(replace(REQUEST, adverse_stop_fill_aud=D("0.001")))
        self.assertEqual(result.status, SizingStatus.UNQUALIFIED)
        self.assertIn(SizingReason.PRICE_LATTICE, result.reasons)

    def test_seeded_small_exact_oracle_proves_maximal_feasible_number_of_lots(self):
        rng = random.Random(7401)
        instrument = replace(INSTRUMENT, quantity_precision=1, lot_size=D("0.1"),
                             min_quantity=D("0.1"), min_notional_aud=D("0.01"))
        for _ in range(20):
            entry = rng.randrange(10, 41)
            stop = entry - rng.randrange(1, 7)
            requested_tenths = rng.randrange(1, 101)
            loss_tenths = rng.randrange(1, 11)
            requested = Fraction(requested_tenths, 10)
            loss_pct = Fraction(loss_tenths, 10)
            request = replace(REQUEST, entry_bound_aud=D(entry), strategy_stop_aud=D(stop),
                              adverse_stop_fill_aud=D(stop),
                              requested_max_quantity=D(f"{requested_tenths // 10}.{requested_tenths % 10}"))
            mandate = replace(MANDATE, max_loss_pct=D(f"{loss_tenths // 10}.{loss_tenths % 10}"))
            candidates = []
            for lots in range(1, int(requested * 10) + 1):
                qty = Fraction(lots, 10)
                costs = ceil8(qty * Fraction(1, 5))
                if qty * entry <= 100 and qty * (entry - stop) + costs <= 10 * loss_pct:
                    candidates.append(qty)
            result = size(request, instrument, mandate=mandate)
            expected = max(candidates) if candidates else None
            self.assertEqual(Fraction(result.quantity_base) if result.quantity_base is not None else None,
                             expected)

    def test_aggregate_and_correlated_headroom_are_independent_limits(self):
        request = replace(REQUEST, strategy_stop_aud=D("19"), adverse_stop_fill_aud=D("19"))
        rows = (
            pending("a", "ETH/AUD", "one", entry="50", stop="43", cost="1"),
            pending("b", "TEST/AUD", "two", entry="50", stop="42", cost="1"),
        )
        snapshot, exposure = evidence(request, pending_rows=rows, buckets={
            "ETH/AUD": "shared", "TEST/AUD": "shared", "BTC/AUD": "shared",
        })
        result = size(request, **fixture_overrides(snapshot, exposure))
        self.assertEqual(result.quantity_base, D("2"))
        self.assertIn(SizingConstraint.CORRELATED_RISK, result.next_lot_constraints)
        rows = tuple(pending(f"p{i}", f"ASSET{i}/AUD", f"group{i}", entry="50",
                             stop="42", cost="1") for i in range(3))
        snapshot, exposure = evidence(request, pending_rows=rows)
        result = size(request, **fixture_overrides(snapshot, exposure))
        self.assertEqual(result.quantity_base, D("2"))
        self.assertIn(SizingConstraint.AGGREGATE_RISK, result.next_lot_constraints)

    def test_fixed_fee_applies_once_and_venue_max_never_expanded(self):
        request = replace(REQUEST, costs=SizingCostModel(0, 0, D("1"), D("0")))
        instrument = replace(INSTRUMENT, max_quantity=D("3"))
        result = size(request, instrument)
        self.assertEqual(result.quantity_base, D("3"))
        self.assertEqual(result.cost_buffer_aud, D("1"))
        self.assertEqual(result.planned_loss_aud, D("7"))
        self.assertIn(SizingConstraint.VENUE_MAX, result.next_lot_constraints)
        result = size(instrument=replace(INSTRUMENT, min_quantity=D("5")))
        self.assertIn(SizingReason.VENUE_MINIMUM, result.reasons)
        self.assertIsNone(result.quantity_base)
        self.assertIn(SizingReason.NO_FEASIBLE_LOT,
                      size(replace(REQUEST, requested_max_quantity=D("0.5"))).reasons)

    def test_unknown_correlation_and_low_model_threshold_are_not_sizing_permissions(self):
        snapshot, exposure = evidence()
        unknown = replace(exposure, correlations=(replace(exposure.correlations[0], verified=False),))
        result = size(**fixture_overrides(snapshot, unknown))
        self.assertEqual(result.status, SizingStatus.UNQUALIFIED)
        self.assertIsNone(result.quantity_base)
        result = size(replace(REQUEST, win_probability=D("0.69")))
        self.assertEqual(result.status, SizingStatus.UNQUALIFIED)
        self.assertIn(SizingReason.RISK_VETO, result.reasons)

    def test_domain_maximum_quantity_search_is_bounded_and_next_lot_rejected(self):
        request = replace(REQUEST, requested_max_quantity=D("1000000000000"))
        instrument = replace(INSTRUMENT, quantity_precision=8, lot_size=D("0.00000001"),
                             min_quantity=D("0.00000001"), max_quantity=D("1000000000000"),
                             min_notional_aud=D("0.01"))
        result = size(request, instrument)
        self.assertEqual(result.quantity_base, D("4.54545454"))
        self.assertLessEqual(result.search_iterations, 67)
        self.assertLessEqual(result.planned_loss_aud, D("10"))
        self.assertIn(SizingConstraint.GROUP_PLANNED_LOSS, result.next_lot_constraints)
        next_qty = Fraction(result.quantity_base) + Fraction(1, 100000000)
        self.assertGreater(next_qty * 2 + ceil8(next_qty * Fraction(1, 5)), 10)


class SizingAdditionalEdgeTests(unittest.TestCase):
    def test_invalid_explicit_identity_scope_probability_and_expiry(self):
        from ai_quant.domain import Environment, Scope

        for changes, diagnostic in (
            ({"schema_version": True}, "schema version"),
            ({"scope": Scope("fixture", Environment.DEMO)}, "paper sizing scope"),
            ({"proposal_id": ""}, "sizing identity"),
            ({"order_id": "space id"}, "sizing identity"),
            ({"venue": "other-venue"}, "synthetic fixture namespace"),
            ({"symbol": "AUD/AUD"}, "distinct base assets"),
            ({"symbol": None}, "distinct base assets"),
            ({"win_probability": D("1.01")}, "probability input"),
            ({"expires_at": T}, "expiry must follow"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, diagnostic):
                replace(REQUEST, **changes)
        with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
            size(expected_snapshot_digest="not-a-digest")
        with self.assertRaisesRegex(TypeError, "Validated synthetic sizing domain"):
            size(mandate=None)

    def test_cost_bounds_and_unrepresentable_total_never_size_up(self):
        for entry, exit_ in ((True, 1), (10001, 0), (0, -1)):
            with self.subTest(entry=entry, exit=exit_), self.assertRaisesRegex(
                    ValueError, "whole basis points"):
                SizingCostModel(entry, exit_, D("1"), D("0"))
        with self.assertRaisesRegex(ValueError, "positive prospective cost"):
            SizingCostModel(0, 0, D("0"), D("0"))
        # Each supplied cost is within the domain, but even at one lot their
        # rounded sum exceeds the exact nonnegative cash representation bound.
        request = replace(REQUEST, costs=SizingCostModel(10000, 10000, D("1000000000000"), D("1")))
        result = size(request)
        self.assertEqual(result.status, SizingStatus.NO_FEASIBLE_SIZE)
        self.assertEqual(result.reasons, (SizingReason.NO_FEASIBLE_LOT,))
        self.assertEqual(result.next_lot_constraints, (SizingConstraint.COST_DOMAIN,))
        self.assertIsNone(result.quantity_base)
        self.assertFalse(result.actionable)

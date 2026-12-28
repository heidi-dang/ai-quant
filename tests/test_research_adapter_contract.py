"""Golden synthetic fixtures for the WP09 normalized adapter contract.

All venues, instruments and values are invented offline fixtures. These tests
make no CCXT import, network request, account lookup or order operation.
"""

from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext
import unittest

from ai_quant.research_adapter_contract import (
    AdapterReason, CapabilityFlag, DisabledInstrument, FixtureInstrumentStatus,
    InstrumentParseResult, Liquidity, NormalizedSpotInstrument,
    NormalizedVenueAdapterContract, NormalizedVenueCapability, OperationDecision,
    ProductKind, ProductMetadata, SpotFeeSchedule, VenueOperation,
    parse_instrument_fixture,
)


D = Decimal


def capability_wire(venue="fixture-alpha", **overrides):
    operations = {
        "load_markets": "supported",
        "fetch_ticker": "supported",
        "fetch_order_book": "supported",
        "fetch_trades": "unsupported",
        "fetch_candles": "unsupported",
    }
    operations.update(overrides)
    return {"schema_version": 1, "venue": venue, "operations": operations}


def instrument_wire(**overrides):
    value = {
        "schema_version": 1,
        "venue": "fixture-alpha",
        "base": "SYN",
        "quote": "AUD",
        "product": "spot",
        "settlement": "AUD",
        "multiplier": "1",
        "inverse": False,
        "price_precision": 2,
        "quantity_precision": 6,
        "tick_size": "0.01",
        "lot_size": "0.001",
        "min_quantity": "0.001",
        "max_quantity": "100.000",
        "min_notional_aud": "10",
        "maker_fee_bps": 5,
        "taker_fee_bps": 15,
    }
    value.update(overrides)
    return value


def contract(capability=None, instruments=None):
    if capability is None:
        capability = capability_wire()
    if instruments is None:
        instruments = (instrument_wire(),)
    return NormalizedVenueAdapterContract.from_wire(capability, instruments)


class CapabilityFixtureTests(unittest.TestCase):
    def test_explicit_supported_and_unsupported_flags_match_fixture_semantics(self):
        capability = NormalizedVenueCapability.from_wire(capability_wire())
        self.assertEqual(capability.to_wire(), capability_wire())
        self.assertIs(capability.flag_for(VenueOperation.LOAD_MARKETS),
                      CapabilityFlag.SUPPORTED)
        self.assertIs(capability.flag_for(VenueOperation.FETCH_TRADES),
                      CapabilityFlag.UNSUPPORTED)
        self.assertTrue(capability.supports(VenueOperation.FETCH_ORDER_BOOK))
        self.assertFalse(capability.supports(VenueOperation.FETCH_CANDLES))
        self.assertFalse(capability.supports("fetch_ticker"))
        self.assertFalse(capability.supports(VenueOperation.FETCH_TRADES))
        self.assertIsNone(capability.flag_for("unknown-operation"))
        with self.assertRaises(FrozenInstanceError):
            capability.venue = "fixture-other"

        other = NormalizedVenueCapability.from_wire(capability_wire(
            venue="fixture-beta", fetch_ticker="unsupported", fetch_trades="supported"))
        self.assertIs(other.flag_for(VenueOperation.FETCH_TICKER),
                      CapabilityFlag.UNSUPPORTED)
        self.assertIs(other.flag_for(VenueOperation.FETCH_TRADES),
                      CapabilityFlag.SUPPORTED)

    def test_every_operation_requires_an_explicit_valid_flag_and_unknown_keys_deny(self):
        missing = capability_wire()
        del missing["operations"]["fetch_candles"]
        unknown = capability_wire()
        unknown["operations"]["create_order"] = "supported"
        for malformed in (
            missing, unknown,
            capability_wire(venue="venue-alpha"),
            capability_wire(venue="fixture-"),
            capability_wire(venue="fixture-Alpha"),
            capability_wire(fetch_ticker="yes"),
            capability_wire(fetch_ticker=True),
            capability_wire(schema_version=2),
            capability_wire(schema_version=True),
            capability_wire(extra="field"),
            {"operations": capability_wire()["operations"]},
            {"schema_version": 1, "venue": "fixture-alpha",
             "operations": list(capability_wire()["operations"].items())},
            "fixture-alpha",
        ):
            with self.subTest(malformed=malformed), self.assertRaises((ValueError, TypeError)):
                NormalizedVenueCapability.from_wire(malformed)
        broken_schema = capability_wire()
        broken_schema["operations"] = dict(broken_schema["operations"])
        del broken_schema["operations"]["load_markets"]
        with self.assertRaises(ValueError):
            NormalizedVenueCapability.from_wire(broken_schema)

    def test_direct_capability_rejects_missing_duplicate_or_mistyped_flags(self):
        from ai_quant.research_adapter_contract import OperationFlag

        flags = tuple(OperationFlag(operation, CapabilityFlag.SUPPORTED)
                      for operation in VenueOperation)
        parsed = NormalizedVenueCapability("fixture-alpha", flags)
        self.assertTrue(parsed.supports(VenueOperation.FETCH_TRADES))
        mistyped_flags = flags[:1] + ("not-an-operation-flag",) + flags[2:]
        for malformed in (flags[:-1], flags + (flags[0],), list(flags), mistyped_flags):
            with self.subTest(malformed=malformed), self.assertRaises((ValueError, TypeError)):
                NormalizedVenueCapability("fixture-alpha", malformed)
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueCapability("fixture-alpha", flags[0])
        with self.assertRaises((ValueError, TypeError)):
            OperationFlag("fetch_ticker", CapabilityFlag.SUPPORTED)
        with self.assertRaises((ValueError, TypeError)):
            OperationFlag(VenueOperation.FETCH_TICKER, "supported")


class SpotProductFixtureTests(unittest.TestCase):
    def test_exact_spot_precision_lot_fee_and_product_metadata_roundtrip(self):
        result = parse_instrument_fixture(instrument_wire())
        self.assertIs(result.status, FixtureInstrumentStatus.ENABLED)
        self.assertIs(result.reason, AdapterReason.SUPPORTED)
        self.assertTrue(result.accepted)
        instrument = result.instrument
        self.assertIsInstance(instrument, NormalizedSpotInstrument)
        self.assertEqual(instrument.symbol, "SYN/AUD")
        self.assertEqual(instrument.product.product, ProductKind.SPOT)
        self.assertEqual(instrument.product.settlement, "AUD")
        self.assertEqual(instrument.product.multiplier, D("1"))
        self.assertIs(instrument.product.inverse, False)
        self.assertEqual(instrument.price_precision, 2)
        self.assertEqual(instrument.quantity_precision, 6)
        self.assertEqual(instrument.tick_size, D("0.01"))
        self.assertEqual(instrument.lot_size, D("0.001"))
        self.assertEqual(instrument.min_quantity, D("0.001"))
        self.assertEqual(instrument.max_quantity, D("100.000"))
        self.assertEqual(instrument.min_notional_aud, D("10"))
        self.assertEqual(instrument.fees.maker_bps, 5)
        self.assertEqual(instrument.fees.taker_bps, 15)
        self.assertEqual(instrument.to_wire(), instrument_wire())
        self.assertEqual(parse_instrument_fixture(instrument.to_wire()).instrument,
                         instrument)

        instrument.validate_price_quantity(D("500000.01"), D("0.001"))
        instrument.validate_price_quantity(D("500000.00"), D("100.000"))
        for price, quantity in (
            ("500000.00", "0.0011"), ("500000.00", "0.0001"),
            ("500000.00", "100.001"), ("500000.01", "0.000"),
            ("0.01", "0.001"),
        ):
            with self.subTest(price=price, quantity=quantity):
                with self.assertRaises(ValueError):
                    instrument.validate_price_quantity(D(price), D(quantity))

    def test_exact_fee_calculation_ceilings_and_context_independence(self):
        fees = SpotFeeSchedule(5, 15)
        self.assertEqual(fees.bps(Liquidity.MAKER), 5)
        self.assertEqual(fees.bps(Liquidity.TAKER), 15)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(fees.fee_aud(D("100"), Liquidity.MAKER), D("0.05000000"))
            self.assertEqual(fees.fee_aud(D("100"), Liquidity.TAKER), D("0.15000000"))
            self.assertEqual(fees.fee_aud(D("123.45678901"), Liquidity.TAKER),
                             D("0.18518519"))
            self.assertEqual(fees.fee_aud(D("0.00000001"), Liquidity.TAKER),
                             D("0.00000001"))
            self.assertEqual(SpotFeeSchedule(0, 0).fee_aud(D("100"), Liquidity.TAKER),
                             D("0.00000000"))
        for malformed in (
            lambda: SpotFeeSchedule(True, 1), lambda: SpotFeeSchedule(1, -1),
            lambda: SpotFeeSchedule(1, 10_001), lambda: SpotFeeSchedule(1.0, 1),
            lambda: fees.fee_aud(D("0"), Liquidity.MAKER),
            lambda: fees.fee_aud(D("1"), "maker"), lambda: fees.bps("taker"),
        ):
            with self.subTest(malformed=malformed), self.assertRaises((ValueError, TypeError)):
                malformed()

    def test_missing_multiplier_is_schema_mismatch_never_defaulted_and_recertification(self):
        broken = instrument_wire(base="ALT")
        del broken["multiplier"]
        valid = instrument_wire()
        parsed = parse_instrument_fixture(broken)
        self.assertIs(parsed.status, FixtureInstrumentStatus.DISABLED)
        self.assertIs(parsed.reason, AdapterReason.SCHEMA_MISMATCH)
        self.assertIsNone(parsed.instrument)
        self.assertFalse(parsed.accepted)

        golden = contract(instruments=(valid, broken))
        self.assertEqual(tuple(item.symbol for item in golden.instruments), ("SYN/AUD",))
        self.assertEqual(len(golden.disabled), 1)
        self.assertEqual(golden.disabled[0],
                         DisabledInstrument("fixture-alpha", "ALT", "AUD",
                                            AdapterReason.SCHEMA_MISMATCH))
        self.assertEqual(golden.disabled[0].symbol, "ALT/AUD")
        allowed = golden.admit(VenueOperation.FETCH_TICKER, "SYN/AUD")
        self.assertTrue(allowed.allowed)
        self.assertIs(allowed.reason, AdapterReason.SUPPORTED)
        denied = golden.admit(VenueOperation.FETCH_TICKER, "ALT/AUD")
        self.assertFalse(denied.allowed)
        self.assertIs(denied.reason, AdapterReason.SCHEMA_MISMATCH)
        self.assertIsNone(golden.instrument("ALT/AUD"))

        recertified = contract(instruments=(valid, instrument_wire(base="ALT")))
        self.assertTrue(recertified.admit(
            VenueOperation.FETCH_TICKER, "ALT/AUD").allowed)
        self.assertEqual(recertified.disabled, ())

    def test_no_implicit_product_or_multiplier_default_in_typed_constructors(self):
        with self.assertRaises(TypeError):
            ProductMetadata(ProductKind.SPOT, "AUD", inverse=False)
        with self.assertRaises(TypeError):
            NormalizedSpotInstrument(
                "fixture-alpha", "SYN", "AUD", ProductMetadata(
                    ProductKind.SPOT, "AUD", D("1"), False),
                2, 6, D("0.01"), D("0.001"), D("0.001"), D("100"), D("10"))
        for values in (
            (ProductKind.SPOT, "USD", D("1"), False),
            (ProductKind.SPOT, "AUD", D("2"), False),
            (ProductKind.SPOT, "AUD", D("1"), True),
            (ProductKind.SPOT, "AUD", 1, False),
            (ProductKind.SPOT, "AUD", D("1"), 0),
            ("spot", "AUD", D("1"), False),
        ):
            with self.subTest(values=values), self.assertRaises((ValueError, TypeError)):
                ProductMetadata(*values)
        fees = SpotFeeSchedule(5, 15)
        product = ProductMetadata(ProductKind.SPOT, "AUD", D("1"), False)
        for overrides in (
            {"venue": "venue-alpha"}, {"quote": "USD"}, {"base": "AUD"},
            {"price_precision": True}, {"price_precision": 9},
            {"tick_size": D("0.001")}, {"lot_size": D("0.0000001")},
            {"min_quantity": D("0.0011")}, {"max_quantity": D("0.0001")},
            {"min_notional_aud": D("0")}, {"fees": (5, 15)},
            {"product": "spot"},
        ):
            values = dict(venue="fixture-alpha", base="SYN", quote="AUD",
                          product=product, price_precision=2, quantity_precision=6,
                          tick_size=D("0.01"), lot_size=D("0.001"),
                          min_quantity=D("0.001"), max_quantity=D("100"),
                          min_notional_aud=D("10"), fees=fees)
            values.update(overrides)
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                NormalizedSpotInstrument(**values)

    def test_malformed_and_unknown_spot_metadata_is_disabled(self):
        missing_multiplier = instrument_wire()
        del missing_multiplier["multiplier"]
        missing_other = instrument_wire()
        del missing_other["tick_size"]
        cases = (
            (missing_multiplier, AdapterReason.SCHEMA_MISMATCH),
            (missing_other, AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(multiplier=1), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(multiplier="1e0"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(multiplier="2"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(product="future"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(product="perpetual"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(product="option"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(product="prediction"), AdapterReason.UNKNOWN_PRODUCT),
            (instrument_wire(inverse=True), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(inverse=0), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(settlement="USDT"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(maker_fee_bps=True), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(taker_fee_bps=10_001), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(tick_size=0.01), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(lot_size="0.0000001"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(schema_version=2), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(extra="unknown"), AdapterReason.SCHEMA_MISMATCH),
            (dict(instrument_wire(), venue="venue-alpha"),
             AdapterReason.SCHEMA_MISMATCH),
            ("not-a-map", AdapterReason.SCHEMA_MISMATCH),
            (None, AdapterReason.SCHEMA_MISMATCH),
        )
        for raw, reason in cases:
            with self.subTest(raw=raw):
                parsed = parse_instrument_fixture(raw)
                self.assertIs(parsed.status, FixtureInstrumentStatus.DISABLED)
                self.assertIs(parsed.reason, reason)
                self.assertIsNone(parsed.instrument)
        with self.assertRaises(FrozenInstanceError):
            parsed = parse_instrument_fixture(instrument_wire())
            parsed.reason = AdapterReason.UNKNOWN_PRODUCT

    def test_malformed_identity_decimal_and_product_metadata_is_disabled(self):
        cases = (
            (instrument_wire(base=""), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(base="bad asset"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(quote="USD"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(product=None), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(settlement=None), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(product="swap"), AdapterReason.UNSUPPORTED_PRODUCT),
            (instrument_wire(base=1), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(quote=None), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(tick_size="0"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(tick_size="NaN"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(lot_size="Infinity"), AdapterReason.SCHEMA_MISMATCH),
            (instrument_wire(min_quantity="1.001", max_quantity="1.000"),
             AdapterReason.SCHEMA_MISMATCH),
        )
        for raw, reason in cases:
            with self.subTest(raw=raw):
                parsed = parse_instrument_fixture(raw)
                self.assertIs(parsed.status, FixtureInstrumentStatus.DISABLED)
                self.assertIs(parsed.reason, reason)
                self.assertIsNone(parsed.instrument)

    def test_price_quantity_validation_uses_exact_tick_lot_and_notional_boundaries(self):
        instrument = parse_instrument_fixture(instrument_wire()).instrument

        instrument.validate_price_quantity(D("10000.00"), D("0.001"))
        with self.assertRaises(ValueError):
            instrument.validate_price_quantity(D("10000.005"), D("0.001"))
        with self.assertRaises(ValueError):
            instrument.validate_price_quantity(D("10000.00"), D("0.0011"))
        with self.assertRaises(ValueError):
            instrument.validate_price_quantity(D("10000.00"), D("100.001"))
        for price, quantity in (
            (D("0"), D("0.001")),
            (D("100.00"), D("0")),
            (100.0, D("0.001")),
        ):
            with self.subTest(price=price, quantity=quantity):
                with self.assertRaises((ValueError, TypeError)):
                    instrument.validate_price_quantity(price, quantity)

        with self.assertRaises(ValueError):
            instrument.validate_price_quantity(D("9999.99"), D("0.001"))


class OperationContractTests(unittest.TestCase):
    def test_supported_unsupported_and_unknown_operations_are_explicit_denials(self):
        golden = contract()
        allowed = golden.admit(VenueOperation.FETCH_TICKER, "SYN/AUD")
        self.assertEqual(allowed, OperationDecision(
            True, AdapterReason.SUPPORTED, "fixture-alpha",
            VenueOperation.FETCH_TICKER, "SYN/AUD"))
        self.assertTrue(golden.admit(VenueOperation.LOAD_MARKETS).allowed)
        self.assertTrue(golden.admit(VenueOperation.FETCH_ORDER_BOOK, "SYN/AUD").allowed)
        for operation in (VenueOperation.FETCH_TRADES, VenueOperation.FETCH_CANDLES):
            decision = golden.admit(operation, "SYN/AUD")
            self.assertFalse(decision.allowed)
            self.assertIs(decision.reason, AdapterReason.UNSUPPORTED_OPERATION)
        for request in (
            ("fetch_ticker", "SYN/AUD"), ("create_order", "SYN/AUD"),
            (None, "SYN/AUD"), (1, "SYN/AUD"),
        ):
            decision = golden.admit(*request)
            self.assertFalse(decision.allowed)
            self.assertIs(decision.reason, AdapterReason.UNKNOWN_OPERATION)
            self.assertIsNone(decision.operation)
        for operation, symbol, expected in (
            (VenueOperation.FETCH_TICKER, None, AdapterReason.INSTRUMENT_REQUIRED),
            (VenueOperation.FETCH_ORDER_BOOK, None, AdapterReason.INSTRUMENT_REQUIRED),
            (VenueOperation.LOAD_MARKETS, "SYN/AUD", AdapterReason.INVALID_REQUEST),
            (VenueOperation.FETCH_TICKER, "", AdapterReason.INVALID_REQUEST),
            (VenueOperation.FETCH_TICKER, 123, AdapterReason.INVALID_REQUEST),
            (VenueOperation.FETCH_TICKER, ["SYN/AUD"], AdapterReason.INVALID_REQUEST),
            (VenueOperation.FETCH_TICKER, "SYN/USD", AdapterReason.UNKNOWN_INSTRUMENT),
            (VenueOperation.FETCH_TICKER, "ALT/AUD", AdapterReason.UNKNOWN_INSTRUMENT),
        ):
            decision = golden.admit(operation, symbol)
            self.assertFalse(decision.allowed)
            self.assertIs(decision.reason, expected, (operation, symbol))

    def test_contract_registration_rejects_cross_venue_and_duplicate_fixtures(self):
        wrong_venue = instrument_wire(venue="fixture-beta", base="ALT")
        golden = contract(instruments=(instrument_wire(), wrong_venue))
        self.assertEqual(len(golden.disabled), 1)
        self.assertEqual(golden.disabled[0].reason, AdapterReason.VENUE_MISMATCH)
        self.assertEqual(golden.disabled[0].symbol, "ALT/AUD")
        self.assertTrue(golden.admit(VenueOperation.FETCH_TICKER, "SYN/AUD").allowed)
        denied = golden.admit(VenueOperation.FETCH_TICKER, "ALT/AUD")
        self.assertFalse(denied.allowed)
        self.assertIs(denied.reason, AdapterReason.VENUE_MISMATCH)

        broken_alt = instrument_wire(base="ALT")
        del broken_alt["multiplier"]
        for instruments in (
            (instrument_wire(), instrument_wire()),
            (instrument_wire(), instrument_wire(base="ALT"),
             instrument_wire(base="ALT")),
            (instrument_wire(), instrument_wire(base="ALT"), broken_alt),
        ):
            with self.subTest(instruments=instruments), self.assertRaises(ValueError):
                contract(instruments=instruments)
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueAdapterContract.from_wire(capability_wire(), "not-a-list")
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueAdapterContract.from_wire(capability_wire(), None)
        capability = NormalizedVenueCapability.from_wire(capability_wire())
        valid = parse_instrument_fixture(instrument_wire()).instrument
        disabled = DisabledInstrument("fixture-alpha", "SYN", "AUD",
                                      AdapterReason.SCHEMA_MISMATCH)
        for bad_instruments, bad_disabled in (
            ((valid,), (disabled,)),
            ((valid,), (DisabledInstrument("fixture-beta", "ALT", "AUD",
                                           AdapterReason.SCHEMA_MISMATCH),)),
            ((), (DisabledInstrument("fixture-alpha", "A", "AUD",
                                     AdapterReason.SCHEMA_MISMATCH),) * 2),
            ((), ("not-an-instrument",)),
            ((valid,), "not-a-disabled-tuple"),
        ):
            with self.subTest(bad_instruments=bad_instruments,
                              bad_disabled=bad_disabled):
                with self.assertRaises((ValueError, TypeError)):
                    NormalizedVenueAdapterContract(
                        capability, bad_instruments, bad_disabled)
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueAdapterContract("not-a-capability", (), ())
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueAdapterContract(capability, ["not-a-tuple"], ())
        with self.assertRaises((ValueError, TypeError)):
            NormalizedVenueAdapterContract(capability, ("not-an-instrument",), ())
        self.assertIsNone(golden.instrument(["SYN/AUD"]))
        wrong_venue_valid = parse_instrument_fixture(wrong_venue).instrument
        with self.assertRaises(ValueError):
            NormalizedVenueAdapterContract(capability, (wrong_venue_valid,), ())
        with self.assertRaises((ValueError, TypeError)):
            DisabledInstrument("fixture-alpha", None, "AUD",
                              AdapterReason.SCHEMA_MISMATCH)
        self.assertIsNone(DisabledInstrument(
            "fixture-alpha", None, None, AdapterReason.SCHEMA_MISMATCH).symbol)
        with self.assertRaises((ValueError, TypeError)):
            DisabledInstrument("fixture-alpha", "SYN", "AUD",
                              AdapterReason.SUPPORTED)
        with self.assertRaises((ValueError, TypeError)):
            OperationDecision(True, AdapterReason.UNSUPPORTED_OPERATION, "fixture-alpha",
                              VenueOperation.FETCH_TICKER, "SYN/AUD")
        with self.assertRaises((ValueError, TypeError)):
            OperationDecision(False, AdapterReason.SUPPORTED, "fixture-alpha",
                              VenueOperation.FETCH_TICKER, "SYN/AUD")
        with self.assertRaises((ValueError, TypeError)):
            OperationDecision(False, "unknown", "fixture-alpha",
                              VenueOperation.FETCH_TICKER, "SYN/AUD")
        for invalid_decision in (
            (1, AdapterReason.SUPPORTED, "fixture-alpha",
             VenueOperation.FETCH_TICKER, "SYN/AUD"),
            (False, AdapterReason.UNKNOWN_OPERATION, "venue-alpha", None, None),
            (False, AdapterReason.UNKNOWN_OPERATION, "fixture-alpha",
             "fetch_ticker", None),
            (False, AdapterReason.UNKNOWN_OPERATION, "fixture-alpha", None, 1),
            (True, AdapterReason.SUPPORTED, "fixture-alpha", None, None),
        ):
            with self.subTest(invalid_decision=invalid_decision):
                with self.assertRaises((ValueError, TypeError)):
                    OperationDecision(*invalid_decision)
        with self.assertRaises((ValueError, TypeError)):
            InstrumentParseResult(FixtureInstrumentStatus.ENABLED,
                                  AdapterReason.UNKNOWN_PRODUCT, None)
        with self.assertRaises((ValueError, TypeError)):
            InstrumentParseResult(FixtureInstrumentStatus.DISABLED,
                                  AdapterReason.SCHEMA_MISMATCH, valid)
        for invalid_result in (
            ("enabled", AdapterReason.SUPPORTED, valid),
            (FixtureInstrumentStatus.DISABLED, "schema_mismatch", None),
            (FixtureInstrumentStatus.DISABLED, AdapterReason.SCHEMA_MISMATCH, "invalid"),
        ):
            with self.subTest(invalid_result=invalid_result):
                with self.assertRaises((ValueError, TypeError)):
                    InstrumentParseResult(*invalid_result)
        with self.assertRaises((ValueError, TypeError)):
            DisabledInstrument("fixture-alpha", "SYN", "AUD", "schema_mismatch")
        with self.assertRaises((ValueError, TypeError)):
            DisabledInstrument("venue-alpha", "SYN", "AUD",
                               AdapterReason.SCHEMA_MISMATCH)
        with self.assertRaises((ValueError, TypeError)):
            DisabledInstrument("fixture-alpha", 1, "AUD",
                               AdapterReason.SCHEMA_MISMATCH)
        identityless = contract(instruments=(None,)).disabled
        self.assertEqual(len(identityless), 1)
        self.assertIsNone(identityless[0].symbol)

    def test_golden_fixture_mixed_capabilities_and_unknown_venue_are_denied(self):
        alpha = contract()
        beta = contract(
            capability=capability_wire(
                venue="fixture-beta", fetch_ticker="unsupported",
                fetch_trades="supported", fetch_candles="supported"),
            instruments=(instrument_wire(venue="fixture-beta", base="ALT"),),
        )
        self.assertTrue(alpha.admit(VenueOperation.FETCH_TICKER, "SYN/AUD").allowed)
        self.assertFalse(alpha.admit(VenueOperation.FETCH_TRADES, "SYN/AUD").allowed)
        self.assertFalse(alpha.admit(VenueOperation.FETCH_TRADES, "ALT/AUD").allowed)
        self.assertIs(alpha.admit(VenueOperation.FETCH_TICKER, "ALT/AUD").reason,
                      AdapterReason.UNKNOWN_INSTRUMENT)
        self.assertFalse(beta.admit(VenueOperation.FETCH_TICKER, "ALT/AUD").allowed)
        self.assertTrue(beta.admit(VenueOperation.FETCH_TRADES, "ALT/AUD").allowed)
        self.assertTrue(beta.admit(VenueOperation.FETCH_CANDLES, "ALT/AUD").allowed)
        self.assertTrue(alpha.admit(VenueOperation.LOAD_MARKETS).allowed)
        self.assertFalse(beta.admit(VenueOperation.FETCH_TICKER, "SYN/AUD").allowed)

    def test_declared_unsupported_fixture_operations_deny_registered_instrument(self):
        denied_operations = (
            VenueOperation.FETCH_TICKER,
            VenueOperation.FETCH_ORDER_BOOK,
            VenueOperation.FETCH_TRADES,
            VenueOperation.FETCH_CANDLES,
        )
        capability = capability_wire(**{
            operation.value: "unsupported" for operation in denied_operations
        })
        golden = contract(capability=capability)

        for operation in denied_operations:
            with self.subTest(operation=operation):
                decision = golden.admit(operation, "SYN/AUD")
                self.assertFalse(decision.allowed)
                self.assertIs(decision.reason, AdapterReason.UNSUPPORTED_OPERATION)
                self.assertIs(decision.operation, operation)
                self.assertEqual(decision.symbol, "SYN/AUD")


if __name__ == "__main__":
    unittest.main()

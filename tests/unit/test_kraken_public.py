"""Project-authored synthetic fixtures for the offline Kraken-shaped contract."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json
import unittest

from ai_quant.kraken_public import (
    KrakenDataError,
    KrakenResponseError,
    KrakenSpotMapping,
    KrakenStaleError,
    normalize_trade_page,
    parse_epoch_seconds,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
EPOCH = 1767225600
MAPPING = KrakenSpotMapping("kraken-spot", "TESTAUD", "TESTZAUD", "TEST/AUD")


def fixture():
    # Fictional instrument and identifiers, not captured exchange data.
    return {
        "error": [],
        "result": {
            "TESTZAUD": [
                ["12.2500", "0.12345678", Decimal("1767225600.123456"), "b", "l", "", 12],
                ["12.50", "0.25", EPOCH + 1, "s", "m", "", 89],
            ],
            "last": "1767225601000000000",
        },
    }


def normalize(payload=None, **kwargs):
    return normalize_trade_page(
        fixture() if payload is None else payload,
        **{
            "mapping": MAPPING,
            "fixture_id": "synthetic-trades-a",
            "observed_at": T0 + timedelta(seconds=2),
            "as_of": T0 + timedelta(seconds=3),
            "max_source_age": timedelta(seconds=3),
            **kwargs,
        },
    )


class KrakenPublicTests(unittest.TestCase):
    def test_exact_timestamp_parsing(self):
        self.assertEqual(parse_epoch_seconds(EPOCH), T0)
        self.assertEqual(parse_epoch_seconds(Decimal("1767225600.123456")),
                         T0 + timedelta(microseconds=123456))
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(parse_epoch_seconds(Decimal("1767225600.123456")),
                             T0 + timedelta(microseconds=123456))
        for value in (
            True, 1767225600.1, "1767225600.1", Decimal("NaN"), Decimal("Infinity"),
            Decimal("-0"), Decimal("-1"), Decimal("1767225600.1234567"),
            Decimal("1E+30"), Decimal("1E+9"), 999999999999999999999,
        ):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                parse_epoch_seconds(value)

    def test_normalization_and_non_gapless_identity(self):
        result = normalize()
        self.assertEqual(result.mapping, MAPPING)
        self.assertEqual(result.fixture_id, "synthetic-trades-a")
        self.assertEqual(result.cursor, "1767225601000000000")
        self.assertEqual([trade.trade_id for trade in result.trades], [12, 89])
        trade = result.trades[0]
        self.assertEqual(trade.price, Decimal("12.25"))
        self.assertEqual(trade.quantity, Decimal("0.12345678"))
        self.assertEqual(trade.source_at, T0 + timedelta(microseconds=123456))
        self.assertEqual((trade.side, trade.order_type), ("b", "l"))
        self.assertEqual(result.observed_at, T0 + timedelta(seconds=2))
        self.assertEqual(result.as_of, T0 + timedelta(seconds=3))
        self.assertEqual(result, normalize())
        with self.assertRaises(FrozenInstanceError):
            trade.price = Decimal("999")

    def test_exact_json_numeric_capture_without_binary_float(self):
        # Standard JSON decoder defaults to float: callers must use parse_float=Decimal.
        encoded = (
            '{"error":[],"result":{"TESTZAUD":'
            '[["12.25","0.125",1767225600.125,"b","l","",12]],'
            '"last":"1767225600125000000"}}'
        )
        with self.assertRaises(KrakenDataError):
            normalize(json.loads(encoded))
        page = normalize(json.loads(encoded, parse_float=Decimal))
        self.assertEqual(page.trades[0].source_at, T0 + timedelta(microseconds=125000))

    def test_provenance_changes_and_immutability(self):
        payload = fixture()
        first = normalize(payload)
        payload["result"]["TESTZAUD"][0][0] = "99.9"
        self.assertNotEqual(first.source_sha256, normalize(payload).source_sha256)
        self.assertEqual(first.trades[0].price, Decimal("12.25"))
        self.assertNotEqual(first.source_sha256, normalize(
            observed_at=T0 + timedelta(seconds=3)
        ).source_sha256)
        self.assertEqual(
            first.source_sha256,
            "b5603c0d493c17900395e1f7eafabff754dbf117cfee2fde6353e0dfb0f42a7f",
        )
        scaled = fixture()
        scaled["result"]["TESTZAUD"][0][0] = "12.25"
        self.assertEqual(first.source_sha256, normalize(scaled).source_sha256)

    def test_error_envelope_fails_closed(self):
        for error in ("EQuery:Unknown asset pair", "EAPI:Rate limit exceeded",
                      "EService:Unavailable", "WGeneral:Warning"):
            with self.subTest(error=error), self.assertRaises(KrakenResponseError):
                normalize({"error": [error]})
        for malformed in ({}, {"error": ""}, {"error": [1]}, {"error": []}):
            with self.assertRaises(KrakenDataError):
                normalize(malformed)

    def test_staleness_and_future_data(self):
        normalize(as_of=T0 + timedelta(seconds=4))  # exact freshness bound
        with self.assertRaises(KrakenStaleError):
            normalize(as_of=T0 + timedelta(seconds=4, microseconds=1))
        with self.assertRaises(KrakenDataError):
            normalize(observed_at=T0)
        with self.assertRaises(KrakenDataError):
            normalize(as_of=T0)
        payload = fixture()
        payload["result"]["TESTZAUD"] = []
        with self.assertRaises(KrakenStaleError):
            normalize(payload)

    def test_malformed_and_duplicate_rows(self):
        for index, value in (
            (0, 12.25), (0, "NaN"), (0, "0"), (1, "-1"), (1, "1e-5"),
            (2, 1767225600.125), (3, "unknown"), (4, "unknown"),
            (5, None), (6, True), (6, 0),
        ):
            payload = fixture()
            payload["result"]["TESTZAUD"][0][index] = value
            with self.subTest(index=index, value=value), self.assertRaises(KrakenDataError):
                normalize(payload)
        payload = fixture()
        payload["result"]["TESTZAUD"][1][6] = 12
        with self.assertRaises(KrakenDataError):
            normalize(payload)
        payload = fixture()
        payload["result"]["TESTZAUD"].reverse()
        with self.assertRaises(KrakenDataError):
            normalize(payload)
        payload = fixture()
        payload["result"]["TESTZAUD"][0].pop()
        with self.assertRaises(KrakenDataError):
            normalize(payload)

    def test_identity_is_not_used_as_ordering_or_cursor(self):
        payload = fixture()
        payload["result"]["TESTZAUD"][0][6] = 900
        payload["result"]["last"] = "8000000000000000000"
        result = normalize(payload)
        self.assertEqual([trade.trade_id for trade in result.trades], [900, 89])
        self.assertEqual(result.cursor, "8000000000000000000")

    def test_bounded_page_and_policy(self):
        payload = fixture()
        payload["result"]["TESTZAUD"] *= 501
        with self.assertRaises(KrakenDataError):
            normalize(payload)
        with self.assertRaises(ValueError):
            normalize(max_source_age=timedelta(0))

    def test_explicit_mapping_and_cursor(self):
        for args in (
            ("other", "TESTAUD", "TESTZAUD", "TEST/AUD"),
            ("kraken-spot", "", "TESTZAUD", "TEST/AUD"),
            ("kraken-spot", "TESTAUD", "last", "TEST/AUD"),
            ("kraken-spot", "TESTAUD", "TESTZAUD", "TEST/USD"),
            ("kraken-spot", "TESTAUD", "TESTZAUD", "AUD/AUD"),
        ):
            with self.assertRaises(ValueError):
                KrakenSpotMapping(*args)
        for value in (1767225601000000000, "", "1e9", " -1", "x"):
            payload = fixture()
            payload["result"]["last"] = value
            with self.assertRaises(KrakenDataError):
                normalize(payload)
        with self.assertRaises(KrakenDataError):
            normalize(mapping=KrakenSpotMapping("kraken-spot", "TESTAUD", "OTHER", "TEST/AUD"))
        with self.assertRaises(ValueError):
            normalize(fixture_id="actual-feed")

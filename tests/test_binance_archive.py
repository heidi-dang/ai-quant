"""Invented archive bytes shaped like Binance Vision spot klines."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import unittest
from unittest.mock import patch

from ai_quant.binance_archive import (
    BinanceArchiveError,
    BinanceArchiveSpec,
    PeriodKind,
    TimestampUnit,
    normalize_archive,
)


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
UTC = timezone.utc


def fixture_spec(day=date(2025, 1, 1), interval="1h", period=PeriodKind.DAY):
    return BinanceArchiveSpec("binance-spot-archive", "TESTUSDT", "TEST/USDT",
                              interval, day, period)


def epoch_us(value):
    delta = value - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def rows(spec):
    scale = 1000 if spec.timestamp_unit is TimestampUnit.MILLISECONDS else 1
    result = []
    starts = spec.start
    while starts < spec.end:
        ends = starts + spec.interval_delta
        result.append([
            str(epoch_us(starts) // scale),
            "12.25", "14.5", "10.1", "13.0", "20.5",
            str(epoch_us(ends) // scale - 1),
            "250.1", "7", "10.25", "125.05", "0",
        ])
        starts = ends
    return result


def csv_bytes(data):
    return ("\n".join(",".join(row) for row in data) + "\n").encode("ascii")


def zipped(spec, data=None, *, member=None, extra=False):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        info = ZipInfo(spec.csv_name if member is None else member, (2025, 1, 1, 0, 0, 0))
        info.compress_type = ZIP_DEFLATED
        archive.writestr(info, csv_bytes(rows(spec)) if data is None else data)
        if extra:
            archive.writestr("extra.csv", b"unrelated")
    return buffer.getvalue()


def normalize(spec=None, payload=None, **kwargs):
    spec = fixture_spec() if spec is None else spec
    payload = zipped(spec) if payload is None else payload
    return normalize_archive(
        payload, **{
            "spec": spec,
            "archive_name": spec.zip_name,
            "expected_archive_sha256": sha256(payload).hexdigest(),
            "fixture_id": "synthetic-vision-a",
            "observed_at": spec.end + timedelta(hours=1),
            "as_of": spec.end + timedelta(hours=2),
            **kwargs,
        },
    )


class BinanceArchiveTests(unittest.TestCase):
    def test_timestamp_change_and_close_semantics(self):
        for day, unit in ((date(2024, 12, 31), TimestampUnit.MILLISECONDS),
                          (date(2025, 1, 1), TimestampUnit.MICROSECONDS)):
            spec = fixture_spec(day)
            with self.subTest(day=day):
                result = normalize(spec)
                self.assertEqual(result.timestamp_unit, unit)
                self.assertEqual(len(result.candles), 24)
                first = result.candles[0]
                self.assertEqual(first.start, spec.start)
                self.assertEqual(first.end, spec.start + timedelta(hours=1))
                precision = (timedelta(milliseconds=1) if unit is TimestampUnit.MILLISECONDS
                             else timedelta(microseconds=1))
                self.assertEqual(first.source_close_at, first.end - precision)
                self.assertEqual(first.available_at, result.observed_at)
                self.assertEqual((first.open, first.high, first.low, first.close),
                                 tuple(Decimal(v) for v in ("12.25", "14.5", "10.1", "13.0")))
                self.assertEqual(first.base_volume, Decimal("20.5"))
                self.assertEqual(first.quote_volume_usdt, Decimal("250.1"))
                self.assertEqual(first.trade_count, 7)
                self.assertTrue(result.research_only)
                self.assertEqual(result.spec.instrument, "TEST/USDT")
                self.assertEqual(result.candles[-1].end, spec.end)

    def test_monthly_calendar_period(self):
        spec = fixture_spec(date(2024, 2, 1), "1d", PeriodKind.MONTH)
        self.assertEqual(spec.zip_name, "TESTUSDT-1d-2024-02.zip")
        result = normalize(spec)
        self.assertEqual(len(result.candles), 29)
        self.assertEqual(result.candles[-1].end, datetime(2024, 3, 1, tzinfo=UTC))

    def test_exact_zip_and_csv_checksums(self):
        spec = fixture_spec()
        payload = zipped(spec)
        result = normalize(spec, payload)
        self.assertEqual(result.archive_sha256, sha256(payload).hexdigest())
        self.assertEqual(result.csv_sha256, sha256(csv_bytes(rows(spec))).hexdigest())
        self.assertEqual(result, normalize(spec, payload))
        self.assertEqual(payload, zipped(spec))
        self.assertEqual(len(result.provenance_sha256), 64)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(result, normalize(spec, payload))
        self.assertEqual(payload, zipped(spec))
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, payload, expected_archive_sha256="0" * 64)
        self.assertNotEqual(result.provenance_sha256, normalize(
            spec, payload, as_of=spec.end + timedelta(hours=3)
        ).provenance_sha256)

    def test_missing_duplicate_out_of_order_partial_and_wrong_time_unit(self):
        spec = fixture_spec()
        data = rows(spec)
        wrong_unit = [list(row) for row in data]
        wrong_unit[0][0] = str(int(wrong_unit[0][0]) // 1000)
        wrong_close = [list(row) for row in data]
        wrong_close[0][6] = str(int(wrong_close[0][6]) + 1)
        for broken in (data[:-1], [data[0], *data[:-1]], list(reversed(data)),
                       [*data, data[-1]], wrong_unit, wrong_close):
            with self.assertRaises(BinanceArchiveError):
                normalize(spec, zipped(spec, csv_bytes(broken)))

    def test_financial_values_invariants_and_malformed_csv(self):
        spec = fixture_spec()
        for index, changed in (
            (1, "0"), (2, "10"), (3, "15"), (4, "20"), (5, "-1"),
            (5, "1e-2"), (7, "NaN"), (8, "1.0"), (9, "21"), (10, "251"),
            (11, "1"), (1, "12.000000001"), (1, " 12"),
        ):
            data = rows(spec)
            data[0][index] = changed
            with self.subTest(index=index, value=changed), self.assertRaises(BinanceArchiveError):
                normalize(spec, zipped(spec, csv_bytes(data)))
        for data in (b"header,open,high\n", b"\xff\n", b"\n"):
            with self.assertRaises(BinanceArchiveError):
                normalize(spec, zipped(spec, data))
        data = rows(spec)
        data[0][8] = "0"
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, zipped(spec, csv_bytes(data)))

    def test_no_trade_candle_is_explicit(self):
        spec = fixture_spec()
        data = rows(spec)
        data[0][1:6] = ["12", "12", "12", "12", "0"]
        data[0][7:11] = ["0", "0", "0", "0"]
        result = normalize(spec, zipped(spec, csv_bytes(data)))
        self.assertEqual(result.candles[0].trade_count, 0)
        self.assertEqual(result.candles[0].base_volume, Decimal("0"))

    def test_zip_member_scope_and_safety(self):
        spec = fixture_spec()
        for payload in (
            b"not a zip", zipped(spec, member="../" + spec.csv_name),
            zipped(spec, member="wrong.csv"), zipped(spec, extra=True),
        ):
            with self.assertRaises(BinanceArchiveError):
                normalize(spec, payload)
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            link = ZipInfo(spec.csv_name)
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            archive.writestr(link, b"target")
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, buffer.getvalue())
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, archive_name="wrong.zip")

    def test_crc_and_decompression_bounds(self):
        spec = fixture_spec()
        content = csv_bytes(rows(spec))
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr(spec.csv_name, content)
        damaged = bytearray(buffer.getvalue())
        offset = bytes(damaged).index(content)
        damaged[offset] ^= 1
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, bytes(damaged))
        with patch("ai_quant.binance_archive._MAX_CSV_BYTES", 32):
            with self.assertRaises(BinanceArchiveError):
                normalize(spec)
        with patch("ai_quant.binance_archive._MAX_ARCHIVE_BYTES", 32):
            with self.assertRaises(BinanceArchiveError):
                normalize(spec)
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, zipped(spec, b"1" * 513 + b"\n"))

    def test_availability_and_explicit_scope(self):
        spec = fixture_spec()
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, observed_at=spec.end - timedelta(microseconds=1))
        with self.assertRaises(BinanceArchiveError):
            normalize(spec, as_of=spec.end)
        with self.assertRaises(ValueError):
            normalize(spec, fixture_id="actual-data")
        for changes in (
            {"instrument": "TEST/AUD"}, {"symbol": "OTHERUSDT"},
            {"venue": "other"}, {"interval": "1M"},
            {"period": PeriodKind.MONTH, "period_start": date(2025, 1, 2)},
        ):
            with self.assertRaises(ValueError):
                replace(spec, **changes)

"""Offline parser for project-authored Binance Vision SPOT kline fixtures.

The timestamp contract follows the supplied Binance public-data specification:
spot archive timestamps use milliseconds before 2025, microseconds starting
2025-01-01. Reference for future independent endpoint qualification:
https://github.com/binance/binance-public-data/blob/65789b9bdaf74e065f9db6540296b148be0eac0a/README.md. No actual archive data or
territorial/data-rights verification is performed here.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import hmac
from io import BytesIO
import json
import re
import stat
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
import zlib

from ai_quant.domain import exact_decimal, utc_time, validate_decimal


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND_START = date(2025, 1, 1)
_ASSET = re.compile(r"[A-Z0-9]{1,24}")
_INTEGER = re.compile(r"(?:0|[1-9][0-9]{0,19})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FIXTURE = re.compile(r"synthetic-[A-Za-z0-9][A-Za-z0-9_.-]{0,53}")
_INTERVAL_MINUTES = {
    "1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
    "1h": 60, "2h": 120, "4h": 240, "6h": 360, "8h": 480, "12h": 720,
    "1d": 1440,
}
_MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
_MAX_CSV_BYTES = 32 * 1024 * 1024
_MAX_ROW_BYTES = 512
_MAX_TRADES = (1 << 63) - 1


class BinanceArchiveError(ValueError):
    """The synthetic archive is invalid, incomplete, or unavailable in time."""


class PeriodKind(Enum):
    DAY = "day"
    MONTH = "month"


class TimestampUnit(Enum):
    MILLISECONDS = "milliseconds"
    MICROSECONDS = "microseconds"


def _epoch_us(value: datetime) -> int:
    delta = value - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _integer(value: str) -> int:
    if _INTEGER.fullmatch(value) is None:
        raise BinanceArchiveError("Invalid canonical archive integer")
    return int(value)


@dataclass(frozen=True, slots=True)
class BinanceArchiveSpec:
    """Explicit single symbol, period and supported fixed UTC interval.

    USDT is the quote unit, never treated as AUD or another currency.
    """

    venue: str
    symbol: str
    instrument: str
    interval: str
    period_start: date
    period: PeriodKind

    def __post_init__(self) -> None:
        if type(self.venue) is not str or self.venue != "binance-spot-archive":
            raise ValueError("Explicit Binance spot archive venue required")
        if type(self.instrument) is not str or self.instrument.count("/") != 1:
            raise ValueError("Explicit BASE/USDT instrument required")
        base, quote = self.instrument.split("/")
        if _ASSET.fullmatch(base) is None or base == quote or quote != "USDT":
            raise ValueError("Only separate USDT-quoted synthetic research is supported")
        if type(self.symbol) is not str or self.symbol != base + quote:
            raise ValueError("Declared archive symbol and instrument disagree")
        if type(self.interval) is not str or self.interval not in _INTERVAL_MINUTES:
            raise ValueError("Unsupported fixed UTC archive interval")
        if type(self.period_start) is not date or not (
            date(1970, 1, 1) <= self.period_start <= date(9998, 12, 31)
        ):
            raise ValueError("Explicit bounded UTC period date required")
        if type(self.period) is not PeriodKind:
            raise ValueError("Explicit daily or monthly archive period required")
        if self.period is PeriodKind.MONTH and self.period_start.day != 1:
            raise ValueError("Monthly archive must begin on the first UTC day")

    @property
    def interval_delta(self) -> timedelta:
        return timedelta(minutes=_INTERVAL_MINUTES[self.interval])

    @property
    def start(self) -> datetime:
        return datetime(self.period_start.year, self.period_start.month,
                        self.period_start.day, tzinfo=timezone.utc)

    @property
    def end(self) -> datetime:
        if self.period is PeriodKind.DAY:
            return self.start + timedelta(days=1)
        month = self.period_start.month
        return datetime(self.period_start.year + int(month == 12), month % 12 + 1, 1,
                        tzinfo=timezone.utc)

    @property
    def timestamp_unit(self) -> TimestampUnit:
        return (
            TimestampUnit.MILLISECONDS
            if self.period_start < _MICROSECOND_START else TimestampUnit.MICROSECONDS
        )

    @property
    def _stem(self) -> str:
        suffix = self.period_start.isoformat()
        if self.period is PeriodKind.MONTH:
            suffix = suffix[:7]
        return f"{self.symbol}-{self.interval}-{suffix}"

    @property
    def zip_name(self) -> str:
        return self._stem + ".zip"

    @property
    def csv_name(self) -> str:
        return self._stem + ".csv"


@dataclass(frozen=True, slots=True)
class BinanceCandle:
    """Source kline normalized to a half-open UTC interval and native units."""

    start: datetime
    end: datetime
    source_open_timestamp: int
    source_close_timestamp: int
    source_close_at: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    base_volume: Decimal
    quote_volume_usdt: Decimal
    trade_count: int
    taker_buy_base_volume: Decimal
    taker_buy_quote_volume_usdt: Decimal


@dataclass(frozen=True, slots=True)
class BinanceArchive:
    spec: BinanceArchiveSpec
    fixture_id: str
    timestamp_unit: TimestampUnit
    observed_at: datetime
    as_of: datetime
    archive_sha256: str
    csv_sha256: str
    candles: tuple[BinanceCandle, ...]
    provenance_sha256: str

    @property
    def research_only(self) -> bool:
        return True


def _member(payload: bytes, spec: BinanceArchiveSpec) -> bytes:
    try:
        with ZipFile(BytesIO(payload), "r") as archive:
            members = archive.infolist()
            if len(members) != 1:
                raise BinanceArchiveError("Archive must contain exactly one declared CSV")
            member = members[0]
            if (member.filename != spec.csv_name or member.orig_filename != spec.csv_name
                    or member.is_dir()):
                raise BinanceArchiveError("Archive member identity mismatch")
            unix_type = stat.S_IFMT(member.external_attr >> 16)
            if (member.create_system == 3 and unix_type not in (0, stat.S_IFREG)
                    or member.external_attr & 0x10):
                raise BinanceArchiveError("Archive member is not a regular file")
            if member.flag_bits & 1 or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                raise BinanceArchiveError("Unsupported encrypted or compressed archive member")
            if not 0 < member.file_size <= _MAX_CSV_BYTES:
                raise BinanceArchiveError("Declared CSV exceeds the bounded read limit")
            with archive.open(member, "r") as handle:
                content = handle.read(_MAX_CSV_BYTES + 1)
            if len(content) != member.file_size or len(content) > _MAX_CSV_BYTES:
                raise BinanceArchiveError("CSV size mismatch")
            return content
    except (BadZipFile, RuntimeError, OSError, NotImplementedError, EOFError,
            zlib.error) as error:
        raise BinanceArchiveError("Malformed or unsupported ZIP archive") from error


def _candle(
    line: str,
    spec: BinanceArchiveSpec,
    start: datetime,
    observed_at: datetime,
) -> BinanceCandle:
    if len(line) > _MAX_ROW_BYTES:
        raise BinanceArchiveError("Archive CSV row exceeds the bounded size")
    fields = line.removesuffix("\r").split(",")
    if len(fields) != 12:
        raise BinanceArchiveError("CSV does not match the expected 12-field spot kline shape")
    end = start + spec.interval_delta
    scale = 1000 if spec.timestamp_unit is TimestampUnit.MILLISECONDS else 1
    source_open, source_close = _integer(fields[0]), _integer(fields[6])
    if source_open != _epoch_us(start) // scale or source_close != _epoch_us(end) // scale - 1:
        raise BinanceArchiveError("Missing, duplicate, ordered incorrectly, or invalid kline time")

    try:
        opened, high, low, closed = (
            validate_decimal(exact_decimal(value), positive=True) for value in fields[1:5]
        )
        base_volume, quote_volume, taker_base, taker_quote = (
            exact_decimal(fields[index]) for index in (5, 7, 9, 10)
        )
        ignored = exact_decimal(fields[11])
    except (TypeError, ValueError) as error:
        raise BinanceArchiveError("Invalid bounded exact kline value") from error
    trades = _integer(fields[8])
    if trades > _MAX_TRADES or ignored != 0:
        raise BinanceArchiveError("Unexpected kline count or reserved field")
    if not low <= opened <= high or not low <= closed <= high:
        raise BinanceArchiveError("Contradictory OHLC range")
    if taker_base > base_volume or taker_quote > quote_volume:
        raise BinanceArchiveError("Taker buy volume exceeds total volume")
    if trades == 0:
        if any(value != 0 for value in (base_volume, quote_volume, taker_base, taker_quote)):
            raise BinanceArchiveError("Zero-trade kline contains nonzero volume")
        if not opened == high == low == closed:
            raise BinanceArchiveError("Zero-trade kline has a changing price range")
    elif base_volume <= 0 or quote_volume <= 0:
        raise BinanceArchiveError("Trade-bearing kline must contain positive total volumes")

    return BinanceCandle(
        start, end, source_open, source_close, end - timedelta(microseconds=scale),
        observed_at, opened, high, low, closed, base_volume, quote_volume, trades,
        taker_base, taker_quote,
    )


def normalize_archive(
    payload: bytes,
    *,
    spec: BinanceArchiveSpec,
    archive_name: str,
    expected_archive_sha256: str,
    fixture_id: str,
    observed_at: datetime,
    as_of: datetime,
) -> BinanceArchive:
    """Validate exact invented ZIP bytes for a complete daily/monthly period.

    This is a strict bounded subset: no extraction or path writes, one expected
    member, headerless ASCII CSV, no imputation or sorting. All periods must
    be complete, including the exchange-shaped zero-trade rows if present.
    Candles are available only from the caller's archive observation time, not
    retroactively at source close. An expected digest must come from a trusted
    fixture manifest; it is not proof of source authenticity or data rights.

    No networking, account interaction, trade/ordering action, AUD conversion,
    real archive permission, or territorial qualification is implemented here.
    """
    if type(spec) is not BinanceArchiveSpec:
        raise TypeError("Explicit archive contract required")
    if type(fixture_id) is not str or _FIXTURE.fullmatch(fixture_id) is None:
        raise ValueError("Only explicitly identified synthetic fixtures are supported")
    if type(payload) is not bytes or not 0 < len(payload) <= _MAX_ARCHIVE_BYTES:
        raise BinanceArchiveError("Archive must contain bounded immutable bytes")
    if type(archive_name) is not str or archive_name != spec.zip_name:
        raise BinanceArchiveError("Declared archive filename mismatch")
    if (type(expected_archive_sha256) is not str
            or _DIGEST.fullmatch(expected_archive_sha256) is None):
        raise ValueError("Explicit lowercase archive SHA-256 required")
    archive_hash = sha256(payload).hexdigest()
    if not hmac.compare_digest(archive_hash, expected_archive_sha256):
        raise BinanceArchiveError("Archive checksum mismatch")
    observed, cutoff = utc_time(observed_at), utc_time(as_of)
    if not spec.end <= observed <= cutoff:
        raise BinanceArchiveError("Complete period is not yet available at the declared cutoff")

    content = _member(payload, spec)
    expected_count = (spec.end - spec.start) // spec.interval_delta
    candles = []
    # Bound the row scan as well as decompression: a malformed CSV consisting
    # solely of newlines must not allocate a huge list of empty strings.
    with BytesIO(content) as handle:
        for index in range(expected_count):
            raw = handle.readline(_MAX_ROW_BYTES + 2)
            if not raw:
                raise BinanceArchiveError("Archive period has a missing kline")
            try:
                line = raw.removesuffix(b"\n").decode("ascii")
            except UnicodeDecodeError as error:
                raise BinanceArchiveError("Expected headerless ASCII kline CSV") from error
            candles.append(_candle(line, spec, spec.start + index * spec.interval_delta, observed))
        if handle.read(1):
            raise BinanceArchiveError("Archive period has an extra kline")
    csv_hash = sha256(content).hexdigest()
    receipt = {
        "schema": "synthetic-binance-spot-archive-v1",
        "fixture_id": fixture_id,
        "venue": spec.venue,
        "instrument": spec.instrument,
        "symbol": spec.symbol,
        "period": spec.period.value,
        "period_start": spec.period_start.isoformat(),
        "interval": spec.interval,
        "timestamp_unit": spec.timestamp_unit.value,
        "archive_name": spec.zip_name,
        "archive_sha256": archive_hash,
        "csv_sha256": csv_hash,
        "observed_at": observed.isoformat(timespec="microseconds"),
        "as_of": cutoff.isoformat(timespec="microseconds"),
    }
    encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("ascii")
    return BinanceArchive(
        spec, fixture_id, spec.timestamp_unit, observed, cutoff, archive_hash, csv_hash,
        tuple(candles), sha256(encoded).hexdigest(),
    )

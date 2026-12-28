"""Offline normalization of synthetic Kraken-shaped public spot trade pages.

Contract reference: Kraken's historical-data guide (Trade ticks section),
https://docs.kraken.com/exchange/guides/general/historical-data, and Spot REST
introduction, https://docs.kraken.com/exchange/guides/rest/introduction.
Reviewed 2026-12-28. No endpoint client, request, or data licensing is included.

Trade identifiers identify trades, not a certified contiguous sequence. The
pagination cursor must be preserved as supplied, and pages can overlap. This
module validates one page only; it does not recover gaps or combine pages.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re

from ai_quant.domain import exact_decimal, utc_time, validate_decimal


_PAIR_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}")
_AUD_SPOT = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_FIXTURE_ID = re.compile(r"synthetic-[A-Za-z0-9][A-Za-z0-9_.-]{0,53}")
_CURSOR = re.compile(r"(?:0|[1-9][0-9]{0,29})")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_EPOCH = 253402300799
_MAX_ID = (1 << 63) - 1
_MAX_TRADES = 1000


class KrakenDataError(ValueError):
    """Synthetic page structure, scope, or ordering is invalid."""


class KrakenResponseError(KrakenDataError):
    """The response reported an error or warning and must not be used."""


class KrakenStaleError(KrakenDataError):
    """The page contains no current market evidence."""


def parse_epoch_seconds(value: int | Decimal) -> datetime:
    """Convert exact JSON epoch seconds to UTC, rejecting floats or rounding.

    Decode a JSON fractional number with parse_float=Decimal. The supported
    subset has at most microsecond precision and no positive decimal exponent.
    The Python datetime precision limit must not silently discard source data.
    """
    if type(value) is int:
        if not 0 <= value <= _MAX_EPOCH:
            raise ValueError("Epoch seconds outside supported range")
        return _EPOCH + timedelta(seconds=value)
    if type(value) is not Decimal:
        raise TypeError("Epoch seconds require an integer or exact Decimal JSON number")
    if not value.is_finite() or value.is_signed():
        raise ValueError("Invalid epoch seconds")
    _, digits, exponent = value.as_tuple()
    if not -6 <= exponent <= 0 or len(digits) > 18:
        raise ValueError("Ambiguous epoch representation or unsupported precision")
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    microseconds = coefficient * 10 ** (exponent + 6)
    seconds, remainder = divmod(microseconds, 1_000_000)
    if seconds > _MAX_EPOCH:
        raise ValueError("Epoch seconds outside supported range")
    return _EPOCH + timedelta(seconds=seconds, microseconds=remainder)


def _fixed_positive(value: str) -> Decimal:
    return validate_decimal(exact_decimal(value), positive=True)


def _canonical_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _time_text(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


@dataclass(frozen=True, slots=True)
class KrakenSpotMapping:
    """Explicit caller-supplied mapping; never inferred from Kraken aliases."""

    venue: str
    request_pair: str
    response_key: str
    instrument: str

    def __post_init__(self) -> None:
        if self.venue != "kraken-spot" or type(self.venue) is not str:
            raise ValueError("Explicit kraken-spot venue required")
        for value in (self.request_pair, self.response_key):
            if type(value) is not str or _PAIR_KEY.fullmatch(value) is None:
                raise ValueError("Invalid explicit Kraken pair alias")
        if self.response_key == "last":
            raise ValueError("Pair alias conflicts with cursor field")
        if (type(self.instrument) is not str
                or _AUD_SPOT.fullmatch(self.instrument) is None
                or self.instrument == "AUD/AUD"):
            raise ValueError("Explicit AUD-quoted spot instrument required")


@dataclass(frozen=True, slots=True)
class KrakenTrade:
    trade_id: int
    source_at: datetime
    price: Decimal
    quantity: Decimal
    side: str
    order_type: str
    miscellaneous: str


@dataclass(frozen=True, slots=True)
class KrakenTradePage:
    """Immutable synthetic schema-validation evidence, not a live feed receipt."""

    mapping: KrakenSpotMapping
    fixture_id: str
    observed_at: datetime
    as_of: datetime
    max_source_age: timedelta
    cursor: str
    trades: tuple[KrakenTrade, ...]
    source_sha256: str


def _trade(row: list) -> KrakenTrade:
    if type(row) is not list or len(row) != 7:
        raise KrakenDataError("Unexpected public trade row shape")
    price, quantity, timestamp, side, order_type, misc, identity = row
    if type(identity) is not int or not 0 < identity <= _MAX_ID:
        raise KrakenDataError("Invalid public trade identifier")
    if type(side) is not str or side not in ("b", "s"):
        raise KrakenDataError("Invalid public trade side")
    if type(order_type) is not str or order_type not in ("m", "l"):
        raise KrakenDataError("Invalid public trade order type")
    if (type(misc) is not str or len(misc) > 64
            or any(not 32 <= ord(character) <= 126 for character in misc)):
        raise KrakenDataError("Invalid public trade miscellaneous field")
    try:
        return KrakenTrade(identity, parse_epoch_seconds(timestamp),
                           _fixed_positive(price), _fixed_positive(quantity),
                           side, order_type, misc)
    except (TypeError, ValueError, OverflowError) as error:
        raise KrakenDataError("Invalid exact trade value") from error


def normalize_trade_page(
    payload: dict,
    *,
    mapping: KrakenSpotMapping,
    fixture_id: str,
    observed_at: datetime,
    as_of: datetime,
    max_source_age: timedelta,
) -> KrakenTradePage:
    """Validate one project-generated fixture shaped like a REST Trades response.

    Use only synthetic fixtures until rights, mapping/capability evidence, and
    actual endpoint access are independently approved. A synthetic fixture ID
    is a caller assertion, not an authenticity or licensing proof. A nonempty
    error array (including warnings) denies use. Empty pages and old latest
    trades do not establish current evidence. Older rows in a historical page
    are allowed; this is not a real-time feed completeness check.
    """
    if type(mapping) is not KrakenSpotMapping:
        raise TypeError("Explicit Kraken spot mapping required")
    if type(fixture_id) is not str or _FIXTURE_ID.fullmatch(fixture_id) is None:
        raise ValueError("Only explicitly identified synthetic fixtures are supported")
    observed, cutoff = utc_time(observed_at), utc_time(as_of)
    if observed > cutoff:
        raise KrakenDataError("Page observation is after the cutoff")
    if type(max_source_age) is not timedelta or max_source_age <= timedelta(0):
        raise ValueError("Positive maximum source age required")

    if type(payload) is not dict or type(payload.get("error")) is not list:
        raise KrakenDataError("Invalid response envelope")
    errors = payload["error"]
    if any(type(error) is not str or not error for error in errors):
        raise KrakenDataError("Invalid response error field")
    if errors:
        # No raw venue error text or untrusted content is returned.
        raise KrakenResponseError("Public response reported an error or warning")
    if payload.keys() != {"error", "result"}:
        raise KrakenDataError("Unexpected response envelope fields")
    result = payload["result"]
    if type(result) is not dict or result.keys() != {mapping.response_key, "last"}:
        raise KrakenDataError("Response pair does not match the explicit mapping")
    cursor = result["last"]
    if type(cursor) is not str or _CURSOR.fullmatch(cursor) is None:
        raise KrakenDataError("Invalid opaque pagination cursor")
    rows = result[mapping.response_key]
    if type(rows) is not list or len(rows) > _MAX_TRADES:
        raise KrakenDataError("Invalid bounded trade page")
    if not rows:
        raise KrakenStaleError("Empty page provides no current trade evidence")

    trades = []
    seen_ids = set()
    for row in rows:
        trade = _trade(row)
        if trade.trade_id in seen_ids:
            raise KrakenDataError("Duplicate trade identity within page")
        if trade.source_at > observed:
            raise KrakenDataError("Trade source time is after page observation")
        if trades and trade.source_at < trades[-1].source_at:
            raise KrakenDataError("Source timestamps moved backwards")
        trades.append(trade)
        seen_ids.add(trade.trade_id)
    if cutoff - trades[-1].source_at > max_source_age:
        raise KrakenStaleError("Latest trade is stale at the decision cutoff")

    # Identity is canonical normalized evidence, not a raw HTTP byte signature.
    # Cursor and trade IDs remain separate; no arithmetic or continuity claim.
    source = {
        "schema": "synthetic-kraken-rest-trades-v1",
        "fixture_id": fixture_id,
        "mapping": [mapping.venue, mapping.request_pair, mapping.response_key, mapping.instrument],
        "observed_at": _time_text(observed),
        "as_of": _time_text(cutoff),
        "max_source_age_us": max_source_age // timedelta(microseconds=1),
        "cursor": cursor,
        "trades": [
            [trade.trade_id, _time_text(trade.source_at), _canonical_decimal(trade.price),
             _canonical_decimal(trade.quantity), trade.side, trade.order_type, trade.miscellaneous]
            for trade in trades
        ],
    }
    encoded = json.dumps(source, sort_keys=True, separators=(",", ":")).encode("ascii")
    return KrakenTradePage(mapping, fixture_id, observed, cutoff, max_source_age, cursor,
                           tuple(trades), sha256(encoded).hexdigest())

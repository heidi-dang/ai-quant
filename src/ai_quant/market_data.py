"""Offline synthetic spot trade normalization and replay; not a venue adapter."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re

from ai_quant.domain import exact_decimal, utc_time, validate_decimal


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/[A-Z0-9][A-Z0-9.-]{0,31}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z")
_RECORD_KEYS = {"sequence", "source_at", "observed_at", "price", "quantity"}
_MAX_SEQUENCE = (1 << 63) - 1


class MarketDataError(ValueError):
    """Replay evidence is incomplete, inconsistent, or stale."""


def _sequence(value: int) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_SEQUENCE:
        raise ValueError("An explicit nonnegative 63-bit sequence is required")
    return value


def _utc(value: datetime) -> datetime:
    return utc_time(value).astimezone(timezone.utc)


def _parse_time(value: str) -> datetime:
    if type(value) is not str or _TIMESTAMP.fullmatch(value) is None:
        raise ValueError("A UTC ISO timestamp ending in Z is required")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _decimal_text(value: Decimal) -> str:
    # Unlike Decimal.normalize(), this does not depend on the active decimal context.
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _micros(value: timedelta) -> int:
    return (value.days * 86400 + value.seconds) * 1000000 + value.microseconds


@dataclass(frozen=True, slots=True)
class SyntheticStream:
    """Identity of a single synthetic dataset, venue and spot instrument.

    A caller must provide generated fixture data, never external venue records.
    The venue prefix makes accidental use of ordinary exchange IDs invalid.
    """

    dataset_id: str
    venue: str
    instrument: str

    def __post_init__(self) -> None:
        for value in (self.dataset_id, self.venue):
            if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
                raise ValueError("Invalid synthetic dataset or venue identifier")
        if not self.venue.startswith("synthetic-") or self.venue == "synthetic-":
            raise ValueError("Only synthetic venues are supported")
        if type(self.instrument) is not str or _SYMBOL.fullmatch(self.instrument) is None:
            raise ValueError("A BASE/QUOTE spot instrument is required")
        base, quote = self.instrument.split("/")
        if base == quote:
            raise ValueError("Base and quote must differ")


@dataclass(frozen=True, slots=True)
class SyntheticTrade:
    """A normalized trade with quantity in base units and price in quote/base."""

    stream: SyntheticStream
    sequence: int
    source_at: datetime
    observed_at: datetime
    price: Decimal
    quantity: Decimal

    def __post_init__(self) -> None:
        if type(self.stream) is not SyntheticStream:
            raise TypeError("A synthetic stream identity is required")
        _sequence(self.sequence)
        source = _utc(self.source_at)
        observed = _utc(self.observed_at)
        if source > observed:
            raise ValueError("Observation cannot precede the source event")
        object.__setattr__(self, "source_at", source)
        object.__setattr__(self, "observed_at", observed)
        validate_decimal(self.price, positive=True)
        validate_decimal(self.quantity, positive=True)

    @classmethod
    def from_record(cls, stream: SyntheticStream, record: dict) -> "SyntheticTrade":
        """Normalize one strict synthetic record without floating-point conversion."""
        if type(record) is not dict or record.keys() != _RECORD_KEYS:
            raise ValueError("Unexpected synthetic trade record fields")
        return cls(
            stream, _sequence(record["sequence"]),
            _parse_time(record["source_at"]), _parse_time(record["observed_at"]),
            exact_decimal(record["price"]), exact_decimal(record["quantity"]),
        )


@dataclass(frozen=True, slots=True)
class ReplayPolicy:
    max_observation_delay: timedelta
    max_source_age: timedelta

    def __post_init__(self) -> None:
        for value in (self.max_observation_delay, self.max_source_age):
            if type(value) is not timedelta or value <= timedelta(0):
                raise ValueError("Replay freshness bounds must be positive timedeltas")


@dataclass(frozen=True, slots=True)
class TradeReplay:
    """Immutable local result, not an authenticated feed or risk certificate."""

    stream: SyntheticStream
    trades: tuple[SyntheticTrade, ...]
    as_of: datetime
    policy: ReplayPolicy
    provenance_sha256: str


def replay_trades(
    stream: SyntheticStream,
    trades: tuple[SyntheticTrade, ...],
    *,
    first_sequence: int,
    last_sequence: int,
    as_of: datetime,
    policy: ReplayPolicy,
) -> TradeReplay:
    """Validate a complete inclusive sequence range as known at an explicit time.

    The bounds must come from the expected synthetic fixture range rather than
    be inferred from received events. No sorting, deduplication or partial
    success is permitted. Historical rows need not be fresh at the cutoff;
    each row must have been observed promptly, and the final row must be fresh
    at the cutoff. Equal timestamps are allowed; sequence is authoritative.
    """
    if type(stream) is not SyntheticStream or type(policy) is not ReplayPolicy:
        raise TypeError("Explicit synthetic stream and replay policy are required")
    if type(trades) is not tuple:
        raise TypeError("Replay requires an immutable tuple of trade records")
    first = _sequence(first_sequence)
    last = _sequence(last_sequence)
    cutoff = _utc(as_of)
    if first > last:
        raise ValueError("Invalid inclusive sequence range")
    if len(trades) != last - first + 1:
        raise MarketDataError("Sequence range is incomplete or contains extra events")

    # Canonical versioned receipt includes identities, bounds, policy and cutoff.
    rows = []
    previous = None
    for index, trade in enumerate(trades):
        if type(trade) is not SyntheticTrade:
            raise TypeError("Invalid normalized trade")
        if trade.stream != stream:
            raise MarketDataError("Trade belongs to a different synthetic stream")
        if trade.sequence != first + index:
            raise MarketDataError("Trade gap, duplicate, or out-of-order sequence")
        if trade.observed_at > cutoff:
            raise MarketDataError("Trade was not yet observed at the replay cutoff")
        if trade.observed_at - trade.source_at > policy.max_observation_delay:
            raise MarketDataError("Trade was stale when observed")
        if previous is not None and (
            trade.source_at < previous.source_at or trade.observed_at < previous.observed_at
        ):
            raise MarketDataError("Trade timestamps moved backwards")
        rows.append([
            trade.sequence, _timestamp(trade.source_at), _timestamp(trade.observed_at),
            _decimal_text(trade.price), _decimal_text(trade.quantity),
        ])
        previous = trade

    if cutoff - trades[-1].source_at > policy.max_source_age:
        raise MarketDataError("Latest trade is stale at the replay cutoff")
    evidence = {
        "schema": "synthetic-spot-trades-v1",
        "stream": [stream.dataset_id, stream.venue, stream.instrument],
        "range": [first, last],
        "as_of": _timestamp(cutoff),
        "policy_us": [_micros(policy.max_observation_delay), _micros(policy.max_source_age)],
        "trades": rows,
    }
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return TradeReplay(stream, trades, cutoff, policy, sha256(encoded.encode("ascii")).hexdigest())

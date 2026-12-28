"""Point-in-time synthetic OHLCV derived from validated local trade replays."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import hmac
import json

from ai_quant.domain import utc_time
from ai_quant.market_data import SyntheticStream, SyntheticTrade, TradeReplay, replay_trades


_MAX_BARS = 100_000
_MAX_TRADES = 1_000_000
_QUANTITY_SCALE = 8  # Domain trade inputs are bounded to eight decimal places.


class BarAggregationError(ValueError):
    """A complete point-in-time bar cannot be established."""


@dataclass(frozen=True, slots=True)
class PaperBar:
    """Closed interval [start, end), quantity measured in base units."""

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    trade_count: int
    first_sequence: int
    last_sequence: int
    before_sequence: int
    after_sequence: int


@dataclass(frozen=True, slots=True)
class MissingBar:
    """A proven empty interval, not a fabricated candle or an unknown feed gap."""

    start: datetime
    end: datetime
    before_sequence: int
    after_sequence: int
    reason: str = "no-trades"


@dataclass(frozen=True, slots=True)
class BarSeries:
    """All bars are available only at this replay cutoff, not at their end times."""

    stream: SyntheticStream
    start: datetime
    end: datetime
    interval: timedelta
    as_of: datetime
    bars: tuple[PaperBar | MissingBar, ...]
    replay_sha256: str
    provenance_sha256: str


def _time(value: datetime) -> datetime:
    return utc_time(value).astimezone(timezone.utc)


def _quantity_units(value: Decimal) -> int:
    # Integer conversion avoids the ambient Decimal context (including traps,
    # precision and exponent bounds). The trade domain bounds scale at 8.
    _, digits, exponent = value.as_tuple()
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10 ** (exponent + _QUANTITY_SCALE)


def _quantity_decimal(units: int) -> Decimal:
    return Decimal((0, tuple(int(digit) for digit in str(units)), -_QUANTITY_SCALE))


def _verified_replay(replay: TradeReplay) -> TradeReplay:
    """Reject inconsistent public dataclass construction or altered receipts.

    This validates internal receipt consistency, not an external authenticity
    claim: callers must establish the original complete replay sequence range.
    """
    if type(replay) is not TradeReplay:
        raise BarAggregationError("A verified synthetic TradeReplay is required")
    if type(replay.trades) is not tuple or not 0 < len(replay.trades) <= _MAX_TRADES:
        raise BarAggregationError("Missing or excessive replay input")
    if (type(replay.trades[0]) is not SyntheticTrade
            or type(replay.trades[-1]) is not SyntheticTrade):
        raise BarAggregationError("Malformed replay endpoint")
    try:
        validated = replay_trades(
            replay.stream, replay.trades,
            first_sequence=replay.trades[0].sequence,
            last_sequence=replay.trades[-1].sequence,
            as_of=replay.as_of, policy=replay.policy,
        )
        if type(replay.provenance_sha256) is not str or not hmac.compare_digest(
            replay.provenance_sha256, validated.provenance_sha256
        ):
            raise BarAggregationError("Replay provenance mismatch")
    except (TypeError, ValueError) as error:
        raise BarAggregationError("Replay evidence failed validation") from error
    return validated


def aggregate_bars(
    replay: TradeReplay,
    *,
    start: datetime,
    end: datetime,
    interval: timedelta,
) -> BarSeries:
    """Aggregate a complete, caller-aligned sequence of closed source-time bars.

    The replay cutoff must be at least the final bar's end plus its configured
    observation delay. Require a trade strictly before the range and one at or
    after its end to establish coverage rather than guessing missing intervals.
    Every included event must be known at the replay cutoff. Use a separately
    verified prefix replay for a decision earlier than that cutoff; historical
    bar end times are not their availability timestamps. Sequence gaps,
    inconsistent provenance and partial bars are denied rather than filled.
    """
    first, stop = _time(start), _time(end)
    if type(interval) is not timedelta or interval <= timedelta(0):
        raise ValueError("Bar interval must be a positive timedelta")
    duration = stop - first
    if duration <= timedelta(0) or duration % interval:
        raise ValueError("Bar range must contain an exact number of intervals")
    count = duration // interval
    if count > _MAX_BARS:
        raise ValueError("Requested bar range exceeds the bounded interval count")
    verified = _verified_replay(replay)
    if verified.as_of - stop < verified.policy.max_observation_delay:
        raise BarAggregationError("Final interval is not closed past the observation bound")
    trades = verified.trades
    if not trades[0].source_at < first or trades[-1].source_at < stop:
        raise BarAggregationError("Replay does not bracket the requested bar range")

    cursor = 0
    while trades[cursor].source_at < first:
        cursor += 1
    built = []
    left = first
    for _ in range(count):
        right = left + interval
        begin = cursor
        preceding = trades[cursor - 1].sequence
        while trades[cursor].source_at < right:
            cursor += 1
        following = trades[cursor].sequence
        if begin == cursor:
            built.append(MissingBar(left, right, preceding, following))
        else:
            group = trades[begin:cursor]
            built.append(PaperBar(
                start=left,
                end=right,
                open=group[0].price,
                high=max(trade.price for trade in group),
                low=min(trade.price for trade in group),
                close=group[-1].price,
                volume=_quantity_decimal(sum(_quantity_units(trade.quantity) for trade in group)),
                trade_count=len(group),
                first_sequence=group[0].sequence,
                last_sequence=group[-1].sequence,
                before_sequence=preceding,
                after_sequence=following,
            ))
        left = right

    # The upstream content hash commits to all normalized trades and the cutoff.
    # Bind range and algorithm revision rather than rehashing derived decimals.
    receipt = {
        "schema": "synthetic-paper-bars-v1",
        "replay_sha256": verified.provenance_sha256,
        "start": first.isoformat(timespec="microseconds"),
        "end": stop.isoformat(timespec="microseconds"),
        "interval_us": interval // timedelta(microseconds=1),
    }
    encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("ascii")
    return BarSeries(
        verified.stream, first, stop, interval, verified.as_of, tuple(built),
        verified.provenance_sha256, sha256(encoded).hexdigest(),
    )

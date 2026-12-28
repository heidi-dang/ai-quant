"""Bounded read-only projection of local synthetic market evidence.

This module formats existing bars and recovered books for a terminal view. It
does not acquire data, establish external rights, assess execution eligibility,
or authorize trading.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hmac
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import validate_decimal
from ai_quant.market_data import SyntheticStream
from ai_quant.paper_bars import BarSeries, MissingBar, PaperBar
from ai_quant.paper_orderbook import (
    BookFault, BookLevel, BookStatus, BookView,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceReason, evaluate_source_rights,
)


_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/[A-Z0-9][A-Z0-9.-]{0,31}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_WATCHLIST = 100
_MAX_SOURCES = 256
_MAX_BARS = 100_000
_MAX_PROJECTED_BARS = 128
_MAX_AGE = timedelta(days=30)
_MICROSECOND = timedelta(microseconds=1)


class MarketViewError(ValueError):
    """Malformed, unbounded, future, or cross-scope view evidence."""


@dataclass(frozen=True, slots=True)
class MarketEvidence:
    """One same-venue synthetic bar/book pair and its optional rights receipt."""

    bars: BarSeries | None
    book: BookView | None
    rights_request: RightsRequest | None = None
    current_rights: RightsRecord | None = None


@dataclass(frozen=True, slots=True)
class ProjectedBar:
    start: datetime
    end: datetime
    status: str
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    trade_count: int | None


@dataclass(frozen=True, slots=True)
class ProjectedLevel:
    price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class VenueView:
    venue: str
    badges: tuple[str, ...]
    bars: tuple[ProjectedBar, ...]
    bids: tuple[ProjectedLevel, ...]
    asks: tuple[ProjectedLevel, ...]


@dataclass(frozen=True, slots=True)
class InstrumentView:
    symbol: str
    badges: tuple[str, ...]
    venues: tuple[VenueView, ...]


@dataclass(frozen=True, slots=True)
class MarketView:
    cutoff: datetime
    max_age: timedelta
    instruments: tuple[InstrumentView, ...]
    digest_sha256: str

    def digest_preimage(self) -> dict:
        """Return the complete bounded canonical payload committed by digest."""
        return _preimage(self.cutoff, self.max_age, self.instruments)

    def verify_digest(self) -> bool:
        """Recompute the digest from visible fields; a digest is not authority."""
        try:
            if type(self.digest_sha256) is not str or _SHA256.fullmatch(
                self.digest_sha256
            ) is None:
                return False
            actual = canonical_hash(self.digest_preimage())
        except (TypeError, ValueError, OverflowError):
            return False
        return hmac.compare_digest(self.digest_sha256, actual)


def _utc(value: datetime, field: str) -> datetime:
    if type(value) is not datetime:
        raise MarketViewError(f"{field} must be a timezone-aware datetime")
    try:
        if value.utcoffset() is None:
            raise ValueError("Naive datetime")
        return value.astimezone(timezone.utc).replace(fold=0)
    except (TypeError, ValueError, OverflowError) as error:
        raise MarketViewError(f"{field} must be a timezone-aware datetime") from error


def _sha256(value: object, field: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise MarketViewError(f"{field} must be lowercase SHA-256 hexadecimal")


def _symbol(value: object) -> str:
    if type(value) is not str or _SYMBOL.fullmatch(value) is None:
        raise MarketViewError("A canonical BASE/QUOTE watchlist symbol is required")
    base, quote = value.split("/")
    if base == quote:
        raise MarketViewError("Base and quote assets must differ")
    return value


def _stream(series: BarSeries) -> SyntheticStream:
    if type(series.stream) is not SyntheticStream:
        raise MarketViewError("Synthetic bar stream identity is required")
    try:
        # Re-run the immutable identity contract instead of trusting a public
        # dataclass instance that may have been forged with object.__new__.
        stream = SyntheticStream(
            series.stream.dataset_id, series.stream.venue, series.stream.instrument,
        )
    except (TypeError, ValueError) as error:
        raise MarketViewError("Malformed synthetic bar stream") from error
    return stream


def _verify_bars(series: BarSeries, cutoff: datetime) -> tuple[str, str, tuple[ProjectedBar, ...]]:
    if type(series) is not BarSeries:
        raise MarketViewError("Typed synthetic BarSeries is required")
    stream = _stream(series)
    symbol = _symbol(stream.instrument)
    start, end, as_of = (
        _utc(series.start, "bar start"),
        _utc(series.end, "bar end"),
        _utc(series.as_of, "bar cutoff"),
    )
    if as_of > cutoff or end > cutoff or start >= end:
        raise MarketViewError("Bars contain future or invalid range evidence")
    if type(series.interval) is not timedelta or series.interval <= timedelta(0):
        raise MarketViewError("A positive bar interval is required")
    duration = end - start
    if duration % series.interval:
        raise MarketViewError("Bar range is not interval-aligned")
    if type(series.bars) is not tuple or len(series.bars) != duration // series.interval:
        raise MarketViewError("Bar series is incomplete or unbounded")
    if len(series.bars) > _MAX_BARS:
        raise MarketViewError("Bar series exceeds the validation bound")
    _sha256(series.replay_sha256, "bar replay digest")
    _sha256(series.provenance_sha256, "bar provenance digest")
    receipt = {
        "schema": "synthetic-paper-bars-v1",
        "replay_sha256": series.replay_sha256,
        "start": start.isoformat(timespec="microseconds"),
        "end": end.isoformat(timespec="microseconds"),
        "interval_us": series.interval // _MICROSECOND,
    }
    if not hmac.compare_digest(canonical_hash(receipt), series.provenance_sha256):
        raise MarketViewError("Bar-series receipt does not match its provenance")

    projected = []
    expected_start = start
    for row in series.bars:
        if type(row) not in (PaperBar, MissingBar):
            raise MarketViewError("Unexpected bar-series row type")
        row_start = _utc(row.start, "bar row start")
        row_end = _utc(row.end, "bar row end")
        if row_start != expected_start or row_end != row_start + series.interval:
            raise MarketViewError("Bar rows contain a gap, overlap, or misalignment")
        expected_start = row_end
        if type(row) is MissingBar:
            if (type(row.before_sequence) is not int or type(row.after_sequence) is not int
                    or row.before_sequence >= row.after_sequence or row.reason != "no-trades"):
                raise MarketViewError("Malformed explicit missing-bar evidence")
            projected.append(ProjectedBar(
                row_start, row_end, "missing", None, None, None, None, None, None,
            ))
            continue
        if type(row.trade_count) is not int or row.trade_count <= 0:
            raise MarketViewError("Malformed bar trade count")
        for value in (row.open, row.high, row.low, row.close, row.volume):
            validate_decimal(value, positive=True)
        if (row.low > min(row.open, row.close) or row.high < max(row.open, row.close)
                or row.low > row.high or row.volume <= 0):
            raise MarketViewError("Inconsistent OHLCV values")
        for sequence in (
            row.first_sequence, row.last_sequence, row.before_sequence, row.after_sequence,
        ):
            if type(sequence) is not int or sequence < 0:
                raise MarketViewError("Malformed bar sequence evidence")
        if not (row.before_sequence < row.first_sequence <= row.last_sequence
                < row.after_sequence):
            raise MarketViewError("Bar sequence bounds are inconsistent")
        projected.append(ProjectedBar(
            row_start, row_end, "bar", row.open, row.high, row.low, row.close,
            row.volume, row.trade_count,
        ))
    if expected_start != end:
        raise MarketViewError("Bar rows do not cover the declared range")
    return stream.venue, symbol, tuple(projected)


def _verify_book(
    book: BookView, cutoff: datetime,
) -> tuple[str, str, datetime | None, tuple[ProjectedLevel, ...], tuple[ProjectedLevel, ...]]:
    if type(book) is not BookView or type(book.instrument) is not SpotInstrument:
        raise MarketViewError("Typed synthetic BookView is required")
    instrument = book.instrument
    if not instrument.venue.startswith("synthetic-"):
        raise MarketViewError("Only synthetic order-book instruments are supported")
    symbol = _symbol(f"{instrument.base}/{instrument.quote}")
    if (type(book.status) is not BookStatus
            or (book.fault is not None and type(book.fault) is not BookFault)):
        raise MarketViewError("Malformed order-book status")
    if ((book.status is BookStatus.READY and book.fault is not None)
            or (book.status is BookStatus.INVALID and book.fault is None)):
        raise MarketViewError("Order-book status and fault disagree")
    _sha256(book.provenance_sha256, "book provenance digest")
    assessed = _utc(book.assessed_at, "book assessment time")
    source_at = None if book.source_at is None else _utc(book.source_at, "book source time")
    observed_at = (
        None if book.observed_at is None else _utc(book.observed_at, "book observation time")
    )
    if assessed > cutoff or (source_at is not None and source_at > cutoff) or (
        observed_at is not None and observed_at > cutoff
    ):
        raise MarketViewError("Order book contains future evidence")
    if source_at is not None and observed_at is not None and (
        source_at > observed_at or observed_at > assessed
    ):
        raise MarketViewError("Order-book event timestamps are inconsistent")
    if book.status is BookStatus.READY:
        if (source_at is None or observed_at is None or type(book.epoch) is not int
                or not 0 < book.epoch < 2**63 or type(book.sequence) is not int
                or not 0 <= book.sequence < 2**63 or type(book.bids) is not tuple
                or type(book.asks) is not tuple or not book.bids or not book.asks):
            raise MarketViewError("Ready book is missing required evidence")
        bids = _levels(book.bids, instrument, reverse=True)
        asks = _levels(book.asks, instrument, reverse=False)
        if bids[0].price >= asks[0].price:
            raise MarketViewError("Ready book is locked or crossed")
    else:
        if book.bids != () or book.asks != ():
            raise MarketViewError("Non-ready order book must not expose levels")
        bids, asks = (), ()
    return instrument.venue, symbol, source_at, bids, asks


def _levels(
    rows: tuple[BookLevel, ...], instrument: SpotInstrument, *, reverse: bool,
) -> tuple[ProjectedLevel, ...]:
    if type(rows) is not tuple or not rows or len(rows) > 1000:
        raise MarketViewError("Malformed or excessive order-book depth")
    output = []
    previous = None
    for row in rows:
        if type(row) is not BookLevel:
            raise MarketViewError("Malformed order-book level")
        validate_decimal(row.price_aud, positive=True)
        validate_decimal(row.quantity_base, positive=True)
        try:
            instrument.validate_fill_price_quantity(row.price_aud, row.quantity_base)
        except (TypeError, ValueError) as error:
            raise MarketViewError("Order-book level is outside its instrument lattice") from error
        if previous is not None and (
            (reverse and row.price_aud >= previous)
            or (not reverse and row.price_aud <= previous)
        ):
            raise MarketViewError("Order-book levels are not strictly price ordered")
        previous = row.price_aud
        output.append(ProjectedLevel(row.price_aud, row.quantity_base))
    return tuple(output)


def _preimage(
    cutoff: datetime, max_age: timedelta, instruments: tuple[InstrumentView, ...],
) -> dict:
    return {
        "schema": "synthetic-market-terminal-view-v1",
        "cutoff": cutoff,
        "max_age_us": max_age // _MICROSECOND,
        "instruments": [{
            "symbol": instrument.symbol,
            "badges": list(instrument.badges),
            "venues": [{
                "venue": venue.venue,
                "badges": list(venue.badges),
                "bars": [{
                    "start": row.start, "end": row.end, "status": row.status,
                    "open": row.open, "high": row.high, "low": row.low,
                    "close": row.close, "volume": row.volume,
                    "trade_count": row.trade_count,
                } for row in venue.bars],
                "bids": [{"price": row.price, "quantity": row.quantity}
                         for row in venue.bids],
                "asks": [{"price": row.price, "quantity": row.quantity}
                         for row in venue.asks],
            } for venue in instrument.venues],
        } for instrument in instruments],
    }


def project_market_view(
    watchlist: tuple[str, ...],
    evidence: tuple[MarketEvidence, ...],
    *,
    cutoff: datetime,
    max_age: timedelta,
    max_bars: int = 64,
) -> MarketView:
    """Build a deterministic read-only view from bounded local synthetic evidence.

    Missing inputs and proven empty intervals remain explicit. Stale values are
    suppressed, sequence-gap books are marked gapped, future evidence and
    cross-venue/instrument pairs are rejected. The projection digest commits to
    all returned fields and is recomputed by ``MarketView.verify_digest``.
    """
    checked = _utc(cutoff, "cutoff")
    if type(max_age) is not timedelta or not timedelta(0) < max_age <= _MAX_AGE:
        raise MarketViewError("A positive freshness bound of at most 30 days is required")
    if (type(max_bars) is not int or not 1 <= max_bars <= _MAX_PROJECTED_BARS):
        raise MarketViewError("Projected bar count must be between 1 and 128")
    if type(watchlist) is not tuple or len(watchlist) > _MAX_WATCHLIST:
        raise MarketViewError("A bounded immutable watchlist is required")
    symbols = tuple(_symbol(symbol) for symbol in watchlist)
    if len(set(symbols)) != len(symbols):
        raise MarketViewError("Duplicate watchlist symbol")
    if type(evidence) is not tuple or len(evidence) > _MAX_SOURCES:
        raise MarketViewError("A bounded immutable synthetic evidence tuple is required")

    by_symbol: dict[str, dict[str, VenueView]] = {symbol: {} for symbol in symbols}
    total_bars = 0
    for source in evidence:
        if type(source) is not MarketEvidence:
            raise MarketViewError("Typed MarketEvidence is required")
        if source.bars is None and source.book is None:
            raise MarketViewError("Market evidence must identify a source venue")
        bar_info = _verify_bars(source.bars, checked) if source.bars is not None else None
        book_info = _verify_book(source.book, checked) if source.book is not None else None
        if bar_info is not None and book_info is not None:
            if bar_info[:2] != book_info[:2]:
                raise MarketViewError("Bars and book cross venue or instrument scope")
        venue, symbol = (
            (bar_info[0], bar_info[1]) if bar_info is not None else
            (book_info[0], book_info[1])
        )
        if symbol not in by_symbol:
            raise MarketViewError("Evidence instrument is outside the requested watchlist")
        if venue in by_symbol[symbol]:
            raise MarketViewError("Duplicate market evidence for a venue and instrument")

        request, record = source.rights_request, source.current_rights
        if request is not None and type(request) is not RightsRequest:
            raise MarketViewError("Malformed source-rights request")
        if record is not None and type(record) is not RightsRecord:
            raise MarketViewError("Malformed current source-rights record")
        rights_allowed = False
        if request is not None:
            if (request.scope.origin is not SourceOrigin.SYNTHETIC
                    or request.scope.product is not MarketProduct.SPOT
                    or request.purpose is not DataPurpose.INTERNAL_RESEARCH):
                raise MarketViewError("Only synthetic spot research rights may be projected")
            if record is not None and record.verified_at > checked:
                raise MarketViewError("Source-rights receipt is from the future")
            decision = evaluate_source_rights(request, record, checked_at=checked)
            rights_allowed = decision.allowed and not any(
                reason in decision.reasons for reason in (
                    SourceReason.EXTERNAL_UNQUALIFIED, SourceReason.NOT_YET_VERIFIED,
                )
            )

        badges: set[str] = set()
        badges.add(
            "source-rights-synthetic-only" if rights_allowed else "source-rights-unqualified"
        )
        bars: tuple[ProjectedBar, ...] = ()
        bids: tuple[ProjectedLevel, ...] = ()
        asks: tuple[ProjectedLevel, ...] = ()
        if bar_info is None:
            badges.add("missing")
        else:
            total_bars += len(bar_info[2])
            if total_bars > _MAX_BARS:
                raise MarketViewError("Total source bar count exceeds the validation bound")
            series = source.bars
            if checked - _utc(series.end, "bar end") > max_age:
                badges.add("stale")
            else:
                all_bars = bar_info[2]
                selected = all_bars[-max_bars:]
                bars = selected
                if any(row.status == "missing" for row in all_bars):
                    badges.add("missing")
        if book_info is None:
            badges.add("missing")
        else:
            _, _, source_at, book_bids, book_asks = book_info
            book = source.book
            if book.status is BookStatus.INVALID and book.fault in (
                BookFault.SEQUENCE_GAP, BookFault.DUPLICATE_OR_OLD,
            ):
                badges.add("gapped")
            elif book.status is BookStatus.INVALID and book.fault is BookFault.STALE:
                badges.add("stale")
            elif book.status is not BookStatus.READY:
                badges.add("missing")
            elif source_at is not None and checked - source_at > max_age:
                badges.add("stale")
            else:
                bids, asks = book_bids, book_asks
        by_symbol[symbol][venue] = VenueView(
            venue, tuple(sorted(badges)), bars, bids, asks,
        )

    instruments = []
    for symbol in sorted(symbols):
        venues = tuple(by_symbol[symbol][venue] for venue in sorted(by_symbol[symbol]))
        badges = () if venues else ("missing",)
        instruments.append(InstrumentView(symbol, badges, venues))
    instrument_rows = tuple(instruments)
    payload = _preimage(checked, max_age, instrument_rows)
    return MarketView(checked, max_age, instrument_rows, canonical_hash(payload))


__all__ = [
    "InstrumentView", "MarketEvidence", "MarketView", "MarketViewError",
    "ProjectedBar", "ProjectedLevel", "VenueView", "project_market_view",
]

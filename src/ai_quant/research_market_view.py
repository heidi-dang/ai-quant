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
from ai_quant.market_data import TradeReplay
from ai_quant.paper_bars import BarSeries, MissingBar, aggregate_bars
from ai_quant.paper_orderbook import (
    BookDelta, BookFault, BookPolicy, BookRecovery, BookSnapshot, BookStatus, BookView,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    evaluate_source_rights,
)


_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/[A-Z0-9][A-Z0-9.-]{0,31}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_WATCHLIST = 100
_MAX_SOURCES = 256
_MAX_BARS = 100_000
_MAX_PROJECTED_BARS = 128
_MAX_TRADES = 1_000_000
_MAX_BOOK_STEPS = 1024
_MAX_BOOK_EVENTS = 4096
_MAX_BOOK_LEVELS = 100_000
_MAX_AGE = timedelta(days=30)
_MICROSECOND = timedelta(microseconds=1)


class MarketViewError(ValueError):
    """Malformed, unbounded, future, or cross-scope view evidence."""


@dataclass(frozen=True, slots=True)
class BookReplayStep:
    """One caller-declared fixture step, with either a batch, reconnect or view."""

    as_of: datetime
    events: tuple[BookSnapshot | BookDelta, ...] = ()
    reconnect_epoch: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", _utc(self.as_of, "book step cutoff"))
        if (type(self.events) is not tuple or len(self.events) > _MAX_BOOK_EVENTS
                or any(type(event) not in (BookSnapshot,BookDelta) for event in self.events)):
            raise MarketViewError("Bounded typed book batch required")
        if self.reconnect_epoch is not None and (
                self.events or type(self.reconnect_epoch) is not int
                or not 0 < self.reconnect_epoch < 2**63):
            raise MarketViewError("Explicit reconnect cannot also contain events")


@dataclass(frozen=True, slots=True)
class BookReplayProof:
    """Bounded recovery history, not independently authenticated market data."""

    policy: BookPolicy
    epoch: int
    started_at: datetime
    steps: tuple[BookReplayStep, ...]

    def __post_init__(self) -> None:
        if type(self.policy) is not BookPolicy or type(self.epoch) is not int or not 0 < self.epoch < 2**63:
            raise MarketViewError("Explicit book recovery policy and epoch required")
        object.__setattr__(self, "started_at", _utc(self.started_at, "book recovery start"))
        if (type(self.steps) is not tuple or len(self.steps) > _MAX_BOOK_STEPS
                or any(type(step) is not BookReplayStep for step in self.steps)):
            raise MarketViewError("Bounded immutable recovery steps required")
        if sum(len(step.events) for step in self.steps) > _MAX_BOOK_EVENTS:
            raise MarketViewError("Book event proof exceeds validation bound")


@dataclass(frozen=True, slots=True)
class MarketEvidence:
    """Same-venue synthetic pair with full causal proofs and optional rights receipt."""

    bars: BarSeries | None
    book: BookView | None
    rights_request: RightsRequest | None = None
    current_rights: RightsRecord | None = None
    bar_replay: TradeReplay | None = None
    book_proof: BookReplayProof | None = None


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
    bar_sha256: str | None
    book_sha256: str | None
    bar_end: datetime | None
    bar_observed_at: datetime | None
    book_source_at: datetime | None
    book_assessed_at: datetime | None
    rights_context_sha256: str | None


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
        except (AttributeError, TypeError, ValueError, OverflowError):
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


def _verify_bars(series: BarSeries, replay: TradeReplay, cutoff: datetime) -> tuple[str, str, tuple[ProjectedBar, ...]]:
    if type(series) is not BarSeries or type(replay) is not TradeReplay:
        raise MarketViewError("Typed BarSeries and underlying TradeReplay are required")
    if (type(series.bars) is not tuple or len(series.bars) > _MAX_BARS
            or type(replay.trades) is not tuple or len(replay.trades) > _MAX_TRADES):
        raise MarketViewError("Bar and trade replay proof exceeds validation bound")
    start, end, as_of = (_utc(series.start, "bar start"), _utc(series.end, "bar end"),
                         _utc(series.as_of, "bar cutoff"))
    if not start < end <= as_of <= cutoff:
        raise MarketViewError("Bars contain future or invalid range evidence")
    _sha256(series.provenance_sha256, "bar provenance digest")
    try:
        rebuilt = aggregate_bars(replay,start=start,end=end,interval=series.interval)
    except (TypeError,ValueError,OverflowError) as error:
        raise MarketViewError("Bar evidence cannot be independently reconstructed") from error
    if series != rebuilt:
        raise MarketViewError("Bar rows, identity or observation time differ from replay")
    projected = []
    for row in rebuilt.bars:
        if type(row) is MissingBar:
            projected.append(ProjectedBar(row.start,row.end,"missing",None,None,None,None,None,None))
        else:
            for value in (row.open,row.high,row.low,row.close,row.volume):
                validate_decimal(value,positive=True)
            projected.append(ProjectedBar(row.start,row.end,"bar",row.open,row.high,row.low,
                                          row.close,row.volume,row.trade_count))
    return rebuilt.stream.venue,_symbol(rebuilt.stream.instrument),tuple(projected)


def _verify_book(book: BookView, proof: BookReplayProof, cutoff: datetime) -> tuple:
    if (type(book) is not BookView or type(book.instrument) is not SpotInstrument
            or type(proof) is not BookReplayProof):
        raise MarketViewError("Typed synthetic BookView and recovery proof required")
    _sha256(book.provenance_sha256,"book provenance digest")
    assessed = _utc(book.assessed_at,"book assessment time")
    if assessed > cutoff or proof.started_at > cutoff:
        raise MarketViewError("Order book contains future evidence")
    recovery = BookRecovery(book.instrument,proof.policy,epoch=proof.epoch,started_at=proof.started_at)
    result = recovery.view(as_of=proof.started_at)
    total_levels = 0
    for step in proof.steps:
        if step.as_of > cutoff:
            raise MarketViewError("Book recovery step follows view cutoff")
        for event in step.events:
            if (_utc(event.source_at,"book source time") > cutoff
                    or _utc(event.observed_at,"book observation time") > cutoff):
                raise MarketViewError("Book event follows view cutoff")
            rows = (event.bids,event.asks) if type(event) is BookSnapshot else (event.changes,)
            if any(type(part) is not tuple for part in rows):
                raise MarketViewError("Immutable book event levels required")
            total_levels += sum(len(part) for part in rows)
            if total_levels > _MAX_BOOK_LEVELS:
                raise MarketViewError("Book event level proof exceeds validation bound")
        if step.reconnect_epoch is not None:
            result = recovery.reconnect(epoch=step.reconnect_epoch,as_of=step.as_of)
        elif step.events:
            result = recovery.apply_batch(step.events,as_of=step.as_of)
        else:
            result = recovery.view(as_of=step.as_of)
    if result != book:
        raise MarketViewError("Book view does not match its recovered history")
    # Reassess the proved history under its own recovery policy at the actual
    # projection cutoff. The caller's max_age cannot override that policy.
    current = recovery.view(as_of=cutoff)
    bids = tuple(ProjectedLevel(row.price_aud,row.quantity_base) for row in current.bids)
    asks = tuple(ProjectedLevel(row.price_aud,row.quantity_base) for row in current.asks)
    return (current.instrument.venue,_symbol(f"{current.instrument.base}/{current.instrument.quote}"),
            current.source_at,bids,asks,current.status,current.fault,current.provenance_sha256)


def _preimage(
    cutoff: datetime, max_age: timedelta, instruments: tuple[InstrumentView, ...],
) -> dict:
    return {
        "schema": "synthetic-market-terminal-view-v2",
        "cutoff": cutoff,
        "max_age_us": max_age // _MICROSECOND,
        "instruments": [{
            "symbol": instrument.symbol,
            "badges": list(instrument.badges),
            "venues": [{
                "venue": venue.venue,
                "badges": list(venue.badges),
                "bar_sha256": venue.bar_sha256, "book_sha256": venue.book_sha256,
                "bar_end": venue.bar_end, "bar_observed_at": venue.bar_observed_at,
                "book_source_at": venue.book_source_at, "book_assessed_at": venue.book_assessed_at,
                "rights_context_sha256": venue.rights_context_sha256,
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
    all returned fields, verified source digests and observation times, and is
    recomputed by ``MarketView.verify_digest``. Rights remain unqualified until
    an authoritative binding between the fixture rights and stream namespaces
    exists. No external content or actual market entitlement is represented.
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
    total_bars = total_trades = total_book_events = 0
    for source in evidence:
        if type(source) is not MarketEvidence:
            raise MarketViewError("Typed MarketEvidence is required")
        if source.bars is None and source.book is None:
            raise MarketViewError("Market evidence must identify a source venue")
        if (source.bars is None) != (source.bar_replay is None) or (
                source.book is None) != (source.book_proof is None):
            raise MarketViewError("Every present market receipt needs its exact causal proof")
        bar_info = _verify_bars(source.bars,source.bar_replay,checked) if source.bars is not None else None
        book_info = _verify_book(source.book,source.book_proof,checked) if source.book is not None else None
        if source.bar_replay is not None:
            total_trades += len(source.bar_replay.trades)
            if total_trades > _MAX_TRADES:
                raise MarketViewError("Total trade proof exceeds validation bound")
        if source.book_proof is not None:
            total_book_events += sum(len(step.events) for step in source.book_proof.steps)
            if total_book_events > _MAX_BOOK_EVENTS:
                raise MarketViewError("Total book replay exceeds validation bound")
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
        rights_context_sha256 = None
        badges: set[str] = {"source-rights-unqualified"}
        if request is not None:
            if (request.scope.origin is not SourceOrigin.SYNTHETIC
                    or request.scope.product is not MarketProduct.SPOT
                    or request.purpose is not DataPurpose.INTERNAL_RESEARCH):
                raise MarketViewError("Only synthetic spot research rights may be projected")
            if record is not None and record.verified_at > checked:
                raise MarketViewError("Source-rights receipt is from the future")
            decision = evaluate_source_rights(request,record,checked_at=checked)
            rights_context_sha256 = canonical_hash({
                "scope":request.scope.to_dict(),"purpose":request.purpose.value,
                "terms":request.terms_revision,"evidence_id":request.evidence_id,
                "evidence_sha256":request.evidence_sha256,"record_sha256":decision.record_sha256,
                "reasons":[reason.value for reason in decision.reasons],
            })
            # The rights namespace uses fixture-* entities; recovery and trade
            # streams use synthetic-* venues. No authoritative mapping exists.
            if decision.allowed:
                badges.add("source-rights-scope-unbound")
        elif record is not None:
            if record.verified_at > checked:
                raise MarketViewError("Source-rights receipt is from the future")
            rights_context_sha256 = record.sha256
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
            _, _, source_at, book_bids, book_asks, status, fault, _ = book_info
            if status is BookStatus.INVALID and fault in (
                BookFault.SEQUENCE_GAP, BookFault.DUPLICATE_OR_OLD,
            ):
                badges.add("gapped")
            elif status is BookStatus.INVALID and fault is BookFault.STALE:
                badges.add("stale")
            elif status is not BookStatus.READY:
                badges.add("missing")
            elif source_at is not None and checked - source_at > max_age:
                badges.add("stale")
            else:
                bids, asks = book_bids, book_asks
        by_symbol[symbol][venue] = VenueView(
            venue, tuple(sorted(badges)), bars, bids, asks,
            None if bar_info is None else source.bars.provenance_sha256,
            None if book_info is None else book_info[-1],
            None if bar_info is None else _utc(source.bars.end,"bar end"),
            None if bar_info is None else _utc(source.bars.as_of,"bar cutoff"),
            None if book_info is None else book_info[2],
            None if book_info is None else checked,
            rights_context_sha256,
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
    "BookReplayProof", "BookReplayStep", "InstrumentView", "MarketEvidence", "MarketView", "MarketViewError",
    "ProjectedBar", "ProjectedLevel", "VenueView", "project_market_view",
]

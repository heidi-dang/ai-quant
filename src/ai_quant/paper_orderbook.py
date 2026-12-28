"""Single-threaded synthetic order-book snapshot/delta recovery fixture.

The sequence is an invented contiguous book protocol, not a Kraken trade ID,
venue cursor, actual WebSocket sequence, feed or order execution contract.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import utc_time, validate_decimal


_MAX_SEQUENCE = (1 << 63) - 1


class BookSide(Enum):
    BID = "bid"
    ASK = "ask"


class BookStatus(Enum):
    WAITING_SNAPSHOT = "waiting-snapshot"
    SYNCING = "syncing"
    READY = "ready-synthetic"
    INVALID = "invalid"


class BookFault(Enum):
    SEQUENCE_GAP = "sequence-gap"
    DUPLICATE_OR_OLD = "duplicate-or-old-sequence"
    EPOCH_MISMATCH = "epoch-mismatch"
    INSTRUMENT_MISMATCH = "instrument-mismatch"
    STALE = "stale"
    FUTURE = "future"
    CLOCK_REGRESSION = "clock-regression"
    MALFORMED_EVENT = "malformed-event"
    INVALID_LEVEL = "invalid-level"
    DUPLICATE_LEVEL = "duplicate-level"
    UNKNOWN_LEVEL = "unknown-level"
    EMPTY_SIDE = "empty-side"
    CROSSED = "locked-or-crossed"
    DEPTH_LIMIT = "depth-limit"
    QUEUE_LIMIT = "queue-limit"
    SNAPSHOT_REQUIRED = "snapshot-required"
    UNEXPECTED_SNAPSHOT = "unexpected-snapshot"


class _Rejected(ValueError):
    def __init__(self, fault: BookFault):
        self.fault = fault
        super().__init__(fault.value)


def _sequence(value: int) -> bool:
    return type(value) is int and 0 <= value <= _MAX_SEQUENCE


@dataclass(frozen=True, slots=True)
class BookPolicy:
    max_depth: int
    max_updates: int
    max_batch: int
    max_observation_delay: timedelta
    max_source_age: timedelta

    def __post_init__(self) -> None:
        for value, ceiling in (
            (self.max_depth, 1000), (self.max_updates, 2000), (self.max_batch, 1024)
        ):
            if type(value) is not int or not 0 < value <= ceiling:
                raise ValueError("Explicit bounded book limits required")
        for value in (self.max_observation_delay, self.max_source_age):
            if type(value) is not timedelta or not timedelta(0) < value <= timedelta(days=1):
                raise ValueError("Explicit positive bounded freshness limits required")


@dataclass(frozen=True, slots=True)
class BookLevel:
    price_aud: Decimal
    quantity_base: Decimal


@dataclass(frozen=True, slots=True)
class LevelChange:
    side: BookSide
    price_aud: Decimal
    quantity_base: Decimal  # Absolute size; zero is deletion, never a relative decrement.


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    instrument: SpotInstrument
    epoch: int
    sequence: int
    source_at: datetime
    observed_at: datetime
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]


@dataclass(frozen=True, slots=True)
class BookDelta:
    instrument: SpotInstrument
    epoch: int
    sequence: int
    source_at: datetime
    observed_at: datetime
    changes: tuple[LevelChange, ...]


@dataclass(frozen=True, slots=True)
class BookView:
    instrument: SpotInstrument
    status: BookStatus
    fault: BookFault | None
    epoch: int
    sequence: int | None
    source_at: datetime | None
    observed_at: datetime | None
    assessed_at: datetime
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    provenance_sha256: str

    @property
    def usable(self) -> bool:
        """Only a current synthetic recovery view is usable; never a risk permit."""
        return self.status is BookStatus.READY


class BookRecovery:
    """Fail-closed in-memory state for a single synthetic instrument.

    The caller must serialize transitions and obtain a fresh view at each
    decision cutoff; a historical READY view is not continuing authorization.
    Reconnect clears state and increases the epoch. A valid snapshot is only
    SYNCING until a contiguous delta verifies the synthetic sequence. No
    asynchronous queue is retained; batches are explicitly bounded and any
    rejected event invalidates the entire currently visible book. Recovery
    requires a new epoch, not replaying a late delta into a stale state.
    """

    def __init__(self, instrument: SpotInstrument, policy: BookPolicy,
                 *, epoch: int, started_at: datetime):
        if (type(instrument) is not SpotInstrument
                or not instrument.venue.startswith("synthetic-")):
            raise ValueError("Explicit synthetic spot instrument required")
        if type(policy) is not BookPolicy:
            raise TypeError("Explicit book policy required")
        if not _sequence(epoch) or epoch == 0:
            raise ValueError("A positive bounded connection epoch is required")
        self._instrument = instrument
        self._policy = policy
        self._epoch = epoch
        self._clock = utc_time(started_at)
        self._epoch_started = self._clock
        self._status = BookStatus.WAITING_SNAPSHOT
        self._fault = None
        self._seq = None
        self._source_at = None
        self._observed_at = None
        self._bids: dict[Decimal, Decimal] = {}
        self._asks: dict[Decimal, Decimal] = {}
        self._head = canonical_hash({
            "schema": "synthetic-book-recovery-v1",
            "instrument": instrument.to_dict(),
            "epoch": epoch,
            "started_at": self._clock,
            "limits": [policy.max_depth, policy.max_updates, policy.max_batch,
                       policy.max_observation_delay // timedelta(microseconds=1),
                       policy.max_source_age // timedelta(microseconds=1)],
        })

    def _chain(self, payload: dict) -> None:
        self._head = canonical_hash({"previous": self._head, "transition": payload})

    def _invalidate(self, fault: BookFault) -> None:
        self._status = BookStatus.INVALID
        self._fault = fault
        self._bids.clear()
        self._asks.clear()
        self._chain({"kind": "invalid", "fault": fault.value, "epoch": self._epoch,
                     "last_sequence": self._seq, "at": self._clock})

    def _advance(self, as_of: datetime) -> bool:
        try:
            value = utc_time(as_of)
        except (TypeError, ValueError):
            self._invalidate(BookFault.CLOCK_REGRESSION)
            return False
        if value < self._clock:
            self._invalidate(BookFault.CLOCK_REGRESSION)
            return False
        self._clock = value
        return True

    def _check_fresh(self) -> None:
        if (self._status in (BookStatus.SYNCING, BookStatus.READY)
                and self._source_at is not None
                and self._clock - self._source_at > self._policy.max_source_age):
            self._invalidate(BookFault.STALE)

    def _view(self) -> BookView:
        usable = self._status is BookStatus.READY
        bids = tuple(BookLevel(price, self._bids[price])
                     for price in sorted(self._bids, reverse=True)) if usable else ()
        asks = tuple(BookLevel(price, self._asks[price])
                     for price in sorted(self._asks)) if usable else ()
        digest = canonical_hash({
            "schema": "synthetic-book-view-v1", "history_sha256": self._head,
            "status": self._status.value, "epoch": self._epoch, "sequence": self._seq,
            "assessed_at": self._clock,
            "bids": [(row.price_aud, row.quantity_base) for row in bids],
            "asks": [(row.price_aud, row.quantity_base) for row in asks],
        })
        return BookView(self._instrument, self._status, self._fault, self._epoch, self._seq,
                        self._source_at, self._observed_at, self._clock, bids, asks, digest)

    def view(self, *, as_of: datetime) -> BookView:
        if self._advance(as_of):
            self._check_fresh()
        return self._view()

    def reconnect(self, *, epoch: int, as_of: datetime) -> BookView:
        if not self._advance(as_of):
            return self._view()
        if not _sequence(epoch) or epoch <= self._epoch:
            self._invalidate(BookFault.EPOCH_MISMATCH)
            return self._view()
        self._epoch, self._epoch_started = epoch, self._clock
        self._status, self._fault = BookStatus.WAITING_SNAPSHOT, None
        self._seq = self._source_at = self._observed_at = None
        self._bids.clear()
        self._asks.clear()
        self._chain({"kind": "reconnect", "epoch": epoch, "at": self._clock})
        return self._view()

    def _level(self, price: Decimal, quantity: Decimal, *, zero: bool = False) -> None:
        try:
            validate_decimal(quantity, positive=not zero)
            # The fixture uses the instrument fill lattice, not the order
            # minimum. A per-level cap is deliberately conservative.
            checked_qty = self._instrument.lot_size if quantity == 0 else quantity
            self._instrument.validate_fill_price_quantity(price, checked_qty)
        except (TypeError, ValueError) as error:
            raise _Rejected(BookFault.INVALID_LEVEL) from error

    def _snapshot_side(self, rows: tuple[BookLevel, ...], side: BookSide) -> dict:
        if type(rows) is not tuple:
            raise _Rejected(BookFault.INVALID_LEVEL)
        if not rows:
            raise _Rejected(BookFault.EMPTY_SIDE)
        if len(rows) > self._policy.max_depth:
            raise _Rejected(BookFault.DEPTH_LIMIT)
        result = {}
        previous = None
        for row in rows:
            if type(row) is not BookLevel:
                raise _Rejected(BookFault.INVALID_LEVEL)
            self._level(row.price_aud, row.quantity_base)
            if row.price_aud in result:
                raise _Rejected(BookFault.DUPLICATE_LEVEL)
            if previous is not None and (
                (side is BookSide.BID and row.price_aud >= previous)
                or (side is BookSide.ASK and row.price_aud <= previous)
            ):
                raise _Rejected(BookFault.INVALID_LEVEL)
            result[row.price_aud] = row.quantity_base
            previous = row.price_aud
        return result

    def _changed(self, event: BookDelta) -> tuple[dict, dict]:
        if type(event.changes) is not tuple or not event.changes:
            raise _Rejected(BookFault.INVALID_LEVEL)
        if len(event.changes) > self._policy.max_updates:
            raise _Rejected(BookFault.QUEUE_LIMIT)
        bids, asks = self._bids.copy(), self._asks.copy()
        seen = set()
        for row in event.changes:
            if type(row) is not LevelChange or type(row.side) is not BookSide:
                raise _Rejected(BookFault.INVALID_LEVEL)
            self._level(row.price_aud, row.quantity_base, zero=True)
            identity = (row.side, row.price_aud)
            if identity in seen:
                raise _Rejected(BookFault.DUPLICATE_LEVEL)
            seen.add(identity)
            side = bids if row.side is BookSide.BID else asks
            if row.quantity_base == 0:
                if row.price_aud not in side:
                    raise _Rejected(BookFault.UNKNOWN_LEVEL)
                del side[row.price_aud]
            else:
                side[row.price_aud] = row.quantity_base
        return bids, asks

    def _validate_book(self, bids: dict, asks: dict) -> None:
        if not bids or not asks:
            raise _Rejected(BookFault.EMPTY_SIDE)
        if len(bids) > self._policy.max_depth or len(asks) > self._policy.max_depth:
            raise _Rejected(BookFault.DEPTH_LIMIT)
        if max(bids) >= min(asks):
            raise _Rejected(BookFault.CROSSED)

    def _apply(self, event: BookSnapshot | BookDelta) -> None:
        if type(event) not in (BookSnapshot, BookDelta):
            raise _Rejected(BookFault.MALFORMED_EVENT)
        if type(event.instrument) is not SpotInstrument or event.instrument != self._instrument:
            raise _Rejected(BookFault.INSTRUMENT_MISMATCH)
        if not _sequence(event.epoch) or event.epoch != self._epoch:
            raise _Rejected(BookFault.EPOCH_MISMATCH)
        if not _sequence(event.sequence):
            raise _Rejected(BookFault.MALFORMED_EVENT)

        snapshot = type(event) is BookSnapshot
        if snapshot and self._status is not BookStatus.WAITING_SNAPSHOT:
            raise _Rejected(BookFault.UNEXPECTED_SNAPSHOT)
        if not snapshot:
            if self._seq is None:
                raise _Rejected(BookFault.SNAPSHOT_REQUIRED)
            if event.sequence <= self._seq:
                raise _Rejected(BookFault.DUPLICATE_OR_OLD)
            if event.sequence != self._seq + 1:
                raise _Rejected(BookFault.SEQUENCE_GAP)
        try:
            source, observed = utc_time(event.source_at), utc_time(event.observed_at)
        except (TypeError, ValueError) as error:
            raise _Rejected(BookFault.MALFORMED_EVENT) from error
        if source > observed or observed > self._clock:
            raise _Rejected(BookFault.FUTURE)
        if (observed < self._epoch_started
                or self._source_at is not None and source < self._source_at
                or self._observed_at is not None and observed < self._observed_at):
            raise _Rejected(BookFault.CLOCK_REGRESSION)
        if (observed - source > self._policy.max_observation_delay
                or self._clock - source > self._policy.max_source_age
                or self._source_at is not None
                and observed - self._source_at > self._policy.max_source_age):
            raise _Rejected(BookFault.STALE)

        if snapshot:
            bids = self._snapshot_side(event.bids, BookSide.BID)
            asks = self._snapshot_side(event.asks, BookSide.ASK)
            update = {"bids": [(row.price_aud, row.quantity_base) for row in event.bids],
                      "asks": [(row.price_aud, row.quantity_base) for row in event.asks]}
        else:
            bids, asks = self._changed(event)
            update = {"changes": [(row.side.value, row.price_aud, row.quantity_base)
                                  for row in event.changes]}
        self._validate_book(bids, asks)
        self._chain({
            "kind": "snapshot" if snapshot else "delta", "epoch": self._epoch,
            "sequence": event.sequence, "source_at": source, "observed_at": observed,
            "update": update,
        })
        self._bids, self._asks = bids, asks
        self._seq, self._source_at, self._observed_at = event.sequence, source, observed
        self._status = BookStatus.SYNCING if snapshot else BookStatus.READY

    def apply(self, event: BookSnapshot | BookDelta, *, as_of: datetime) -> BookView:
        return self.apply_batch((event,), as_of=as_of)

    def apply_batch(self, events: tuple[BookSnapshot | BookDelta, ...],
                    *, as_of: datetime) -> BookView:
        if not self._advance(as_of) or self._status is BookStatus.INVALID:
            return self._view()
        if type(events) is not tuple or not 0 < len(events) <= self._policy.max_batch:
            self._invalidate(BookFault.QUEUE_LIMIT)
            return self._view()
        for event in events:
            try:
                self._apply(event)
            except _Rejected as error:
                self._invalidate(error.fault)
                break
        return self._view()

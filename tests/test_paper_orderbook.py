"""Synthetic snapshot-plus-delta recovery oracles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.contracts import SpotInstrument
from ai_quant.paper_orderbook import (
    BookDelta, BookFault, BookLevel, BookPolicy, BookRecovery, BookSide,
    BookSnapshot, BookStatus, LevelChange,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
INSTRUMENT = SpotInstrument(
    "synthetic-book", "TEST", "AUD", 2, 3, Decimal("0.01"), Decimal("0.001"),
    Decimal("0.01"), Decimal("100"), Decimal("1"),
)
POLICY = BookPolicy(4, 8, 3, timedelta(seconds=2), timedelta(seconds=5))


def at(second):
    return T0 + timedelta(seconds=second)


def level(price, qty):
    return BookLevel(Decimal(price), Decimal(qty))


def change(side, price, qty):
    return LevelChange(side, Decimal(price), Decimal(qty))


def snapshot(epoch=1, seq=100, second=0):
    return BookSnapshot(
        INSTRUMENT, epoch, seq, at(second), at(second + 1),
        (level("10.00", "2"), level("9.99", "3")),
        (level("10.02", "1"), level("10.03", "4")),
    )


def delta(epoch=1, seq=101, second=1, changes=None):
    return BookDelta(
        INSTRUMENT, epoch, seq, at(second), at(second + 1),
        changes if changes is not None else (
            change(BookSide.BID, "10.00", "1.5"),
            change(BookSide.ASK, "10.02", "0"),
            change(BookSide.ASK, "10.01", "2.125"),
        ),
    )


def engine(policy=POLICY):
    return BookRecovery(INSTRUMENT, policy, epoch=1, started_at=T0)


def ready():
    book = engine()
    book.apply(snapshot(), as_of=at(1))
    view = book.apply(delta(), as_of=at(2))
    return book, view


class PaperOrderBookTests(unittest.TestCase):
    def test_snapshot_delta_oracle_and_provenance(self):
        book = engine()
        waiting = book.view(as_of=T0)
        self.assertEqual(waiting.status, BookStatus.WAITING_SNAPSHOT)
        syncing = book.apply(snapshot(), as_of=at(1))
        self.assertEqual(syncing.status, BookStatus.SYNCING)
        self.assertFalse(syncing.usable)
        self.assertEqual(syncing.bids, ())
        view = book.apply(delta(), as_of=at(2))
        self.assertTrue(view.usable)
        self.assertEqual(view.sequence, 101)
        self.assertEqual(view.bids, (level("10", "1.5"), level("9.99", "3")))
        self.assertEqual(view.asks, (level("10.01", "2.125"), level("10.03", "4")))
        self.assertEqual(view.provenance_sha256, ready()[1].provenance_sha256)
        self.assertEqual(
            view.provenance_sha256,
            "d51b9c2fdfb3aff0af64f4e2b85e498b603af768bc3fe1041de229639ff1f4a1",
        )
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            self.assertEqual(view, ready()[1])

    def test_gap_requires_new_epoch_snapshot_and_delta(self):
        book = engine()
        book.apply(snapshot(), as_of=at(1))
        gap = book.apply(delta(seq=102), as_of=at(2))
        self.assertEqual(gap.status, BookStatus.INVALID)
        self.assertEqual(gap.fault, BookFault.SEQUENCE_GAP)
        self.assertEqual(gap.bids, ())
        self.assertFalse(book.apply(delta(seq=101), as_of=at(2)).usable)
        self.assertFalse(book.apply(snapshot(second=2), as_of=at(3)).usable)
        reset = book.reconnect(epoch=2, as_of=at(3))
        self.assertEqual(reset.status, BookStatus.WAITING_SNAPSHOT)
        self.assertFalse(book.apply(snapshot(epoch=2, seq=900, second=3), as_of=at(4)).usable)
        recovered = book.apply(delta(epoch=2, seq=901, second=4), as_of=at(5))
        self.assertTrue(recovered.usable)
        self.assertEqual((recovered.epoch, recovered.sequence), (2, 901))

    def test_duplicate_conflict_old_epoch_and_delta_before_snapshot(self):
        for bad, fault in (
            (delta(seq=101), BookFault.DUPLICATE_OR_OLD),
            (delta(seq=101, changes=(change(BookSide.BID, "10", "5"),)),
             BookFault.DUPLICATE_OR_OLD),
            (delta(epoch=0, seq=102), BookFault.EPOCH_MISMATCH),
            (replace(delta(seq=102), instrument=replace(INSTRUMENT, base="OTHER")),
             BookFault.INSTRUMENT_MISMATCH),
            (snapshot(seq=102, second=2), BookFault.UNEXPECTED_SNAPSHOT),
        ):
            book, _ = ready()
            with self.subTest(fault=fault):
                result = book.apply(bad, as_of=at(3))
                self.assertEqual(result.fault, fault)
                self.assertFalse(result.usable)
        book = engine()
        result = book.apply(delta(), as_of=at(2))
        self.assertEqual(result.fault, BookFault.SNAPSHOT_REQUIRED)

    def test_stale_future_and_clock_regression(self):
        book, _ = ready()
        self.assertTrue(book.view(as_of=at(6)).usable)  # exact source age bound
        result = book.view(as_of=at(7))
        self.assertEqual(result.fault, BookFault.STALE)
        self.assertFalse(book.apply(delta(seq=102, second=7), as_of=at(8)).usable)
        for event, cutoff, fault in (
            (delta(seq=102, second=3), at(3), BookFault.FUTURE),
            (replace(delta(seq=102, second=2), observed_at=at(5)), at(5), BookFault.STALE),
            (delta(seq=102, second=0), at(3), BookFault.CLOCK_REGRESSION),
        ):
            book, _ = ready()
            self.assertEqual(book.apply(event, as_of=cutoff).fault, fault)
        book, _ = ready()
        self.assertEqual(book.view(as_of=at(1)).fault, BookFault.CLOCK_REGRESSION)

    def test_invalid_lattice_crossed_empty_and_duplicate_updates_are_atomic(self):
        for changes, fault in (
            ((change(BookSide.BID, "10.001", "1"),), BookFault.INVALID_LEVEL),
            ((change(BookSide.BID, "10", "0.0001"),), BookFault.INVALID_LEVEL),
            ((change(BookSide.BID, "10.01", "1"),), BookFault.CROSSED),
            ((change(BookSide.BID, "10", "0"), change(BookSide.BID, "9.99", "0")),
             BookFault.EMPTY_SIDE),
            ((change(BookSide.BID, "10", "1"), change(BookSide.BID, "10.00", "2")),
             BookFault.DUPLICATE_LEVEL),
            ((change(BookSide.BID, "9.98", "0"),), BookFault.UNKNOWN_LEVEL),
        ):
            book, _ = ready()
            with self.subTest(changes=changes):
                invalid = book.apply(delta(seq=102, second=2, changes=changes), as_of=at(3))
                self.assertEqual(invalid.fault, fault)
                self.assertEqual((invalid.bids, invalid.asks), ((), ()))

    def test_malformed_snapshot_and_depth_limits(self):
        for snap, fault in (
            (replace(snapshot(), bids=tuple(reversed(snapshot().bids))), BookFault.INVALID_LEVEL),
            (replace(snapshot(), bids=(level("10", "1"), level("10.00", "2"))),
             BookFault.DUPLICATE_LEVEL),
            (replace(snapshot(), asks=(level("9", "1"),)), BookFault.CROSSED),
            (replace(snapshot(), bids=(level("10", "0"),)), BookFault.INVALID_LEVEL),
            (replace(snapshot(), bids=()), BookFault.EMPTY_SIDE),
        ):
            self.assertEqual(engine().apply(snap, as_of=at(1)).fault, fault)
        book = engine(replace(POLICY, max_depth=1))
        result = book.apply(snapshot(), as_of=at(1))
        self.assertEqual(result.fault, BookFault.DEPTH_LIMIT)
        book = engine(replace(POLICY, max_updates=1))
        book.apply(snapshot(), as_of=at(1))
        self.assertEqual(book.apply(delta(), as_of=at(2)).fault, BookFault.QUEUE_LIMIT)

    def test_atomic_final_depth_and_locked_intermediate(self):
        book, _ = ready()
        changes = (
            change(BookSide.BID, "10.02", "1"),
            change(BookSide.ASK, "10.01", "0"),
            change(BookSide.ASK, "10.04", "1"),
        )
        final = book.apply(delta(seq=102, second=2, changes=changes), as_of=at(3))
        self.assertTrue(final.usable)
        self.assertEqual(final.bids[0], level("10.02", "1"))
        self.assertEqual(final.asks[0], level("10.03", "4"))
        limited = engine(replace(POLICY, max_depth=2))
        limited.apply(snapshot(), as_of=at(1))
        limited.apply(delta(), as_of=at(2))
        excess = limited.apply(delta(seq=102, second=2, changes=(
            change(BookSide.BID, "9.98", "1"),
        )), as_of=at(3))
        self.assertEqual(excess.fault, BookFault.DEPTH_LIMIT)

    def test_stale_gap_cannot_resume_without_reconnect(self):
        book, _ = ready()
        fresh_but_late = delta(seq=102, second=6)
        result = book.apply(fresh_but_late, as_of=at(7))
        self.assertEqual(result.fault, BookFault.STALE)
        self.assertFalse(result.usable)

    def test_bounded_batch_all_or_invalid(self):
        book = engine()
        result = book.apply_batch((snapshot(), delta()), as_of=at(2))
        self.assertTrue(result.usable)
        self.assertEqual(result.bids, ready()[1].bids)
        book = engine(replace(POLICY, max_batch=1))
        self.assertEqual(book.apply_batch((snapshot(), delta()), as_of=at(2)).fault,
                         BookFault.QUEUE_LIMIT)
        book = engine()
        result = book.apply_batch((snapshot(), delta(), delta(seq=103, second=2)), as_of=at(3))
        self.assertEqual(result.fault, BookFault.SEQUENCE_GAP)
        self.assertFalse(result.usable)

    def test_explicit_epoch_and_synthetic_instrument(self):
        book, _ = ready()
        self.assertEqual(book.reconnect(epoch=1, as_of=at(3)).fault, BookFault.EPOCH_MISMATCH)
        self.assertFalse(book.reconnect(epoch=2, as_of=at(4)).usable)
        with self.assertRaises(ValueError):
            BookRecovery(replace(INSTRUMENT, venue="kraken"), POLICY, epoch=1, started_at=T0)
        with self.assertRaises(ValueError):
            replace(POLICY, max_batch=0)

    def test_malformed_feed_payloads_fail_closed(self):
        # Reject decoded mutable collections and incorrectly typed rows rather
        # than retaining the last apparently usable state.
        malformed_snapshots = (
            replace(snapshot(), bids=list(snapshot().bids)),
            replace(snapshot(), bids=(("10.00", "2"),)),
        )
        for event in malformed_snapshots:
            with self.subTest(event=event):
                result = engine().apply(event, as_of=at(1))
                self.assertEqual(result.fault, BookFault.INVALID_LEVEL)
                self.assertFalse(result.usable)
        malformed_deltas = (
            replace(delta(seq=102, second=2), changes=()),
            replace(delta(seq=102, second=2), changes=list(delta().changes)),
            replace(delta(seq=102, second=2), changes=(("bid", "10.00", "1"),)),
            replace(delta(seq=102, second=2), changes=(
                LevelChange("bid", Decimal("10.00"), Decimal("1")),
            )),
        )
        for event in malformed_deltas:
            with self.subTest(event=event):
                book, _ = ready()
                result = book.apply(event, as_of=at(3))
                self.assertEqual(result.fault, BookFault.INVALID_LEVEL)
                self.assertEqual((result.bids, result.asks), ((), ()))
        for event in ({"sequence": 102}, delta(seq=True, second=2),
                      delta(seq=-1, second=2), delta(seq=1 << 63, second=2)):
            with self.subTest(event=event):
                book, _ = ready()
                result = book.apply(event, as_of=at(3))
                self.assertEqual(result.fault, BookFault.MALFORMED_EVENT)
                self.assertFalse(result.usable)

    def test_invalid_policy_and_initial_epoch_rejected(self):
        for change in (
            {"max_observation_delay": timedelta(0)},
            {"max_source_age": timedelta(days=2)},
            {"max_source_age": 5},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(POLICY, **change)
        with self.assertRaises(TypeError):
            BookRecovery(INSTRUMENT, None, epoch=1, started_at=T0)
        for epoch in (0, True, -1, 1 << 63):
            with self.subTest(epoch=epoch), self.assertRaises(ValueError):
                BookRecovery(INSTRUMENT, POLICY, epoch=epoch, started_at=T0)

    def test_reconnect_with_regressed_clock_does_not_advance_epoch(self):
        book, _ = ready()
        refused = book.reconnect(epoch=2, as_of=at(1))
        self.assertEqual(refused.fault, BookFault.CLOCK_REGRESSION)
        self.assertEqual(refused.epoch, 1)
        self.assertEqual(refused.assessed_at, at(2))
        self.assertFalse(refused.usable)
        recovered = book.reconnect(epoch=2, as_of=at(3))
        self.assertEqual(recovered.status, BookStatus.WAITING_SNAPSHOT)
        self.assertEqual(recovered.epoch, 2)

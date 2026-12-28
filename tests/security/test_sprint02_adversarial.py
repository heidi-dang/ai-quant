"""Adversarial checks of synthetic candidate, wire replay and workflow composition."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from itertools import repeat
from random import Random
from unittest.mock import patch
import unittest
from uuid import UUID

from ai_quant.contracts import EventEnvelope, SpotInstrument
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import BarAggregationError, MissingBar, PaperBar, aggregate_bars
from ai_quant.paper_event_replay import decode_event, encode_event, replay_order
from ai_quant.paper_lifecycle import CancelEvent, CancelPhase, FillEvent, FinalizeEvent, PaperOrderIntent
from ai_quant.paper_workflow import FixtureRequest, PaperAdmissionDenied, reserve_fixture, settle_fixture


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
ORDER = str(UUID(int=1000))
PROPOSAL = SpotProposal("proposal", "group", SCOPE, "COIN/AUD", D("2"), D("20"),
                        D("19"), D("1"), D("0.8"), T, T + timedelta(seconds=60))
INTENT = PaperOrderIntent(ORDER, PROPOSAL, T)
INSTRUMENT = SpotInstrument("synthetic-local", "COIN", "AUD", 2, 2,
                            D("0.01"), D("0.01"), D("1"), D("10"), D("10"))
REQUEST = FixtureRequest(
    Mandate.from_strings("0.55", "1000", "10", "1"),
    FinancialSnapshot(SCOPE, D("1000"), D("1000"), D("0"), D("0"), T, True, False),
    PROPOSAL, INSTRUMENT, "synthetic-local", T, ORDER, T,
)


def event(sequence, kind, *args, observed=None):
    occurred = T + timedelta(seconds=sequence)
    item = kind(str(UUID(int=sequence)), SCOPE, ORDER, sequence, occurred, *args)
    return encode_event(item, observed_at=occurred if observed is None else observed)


def full_fill(observed=None):
    return event(1, FillEvent, "fill-1", D("2"), D("19"), D("0.5"), observed=observed)


def final_full(observed=None):
    return event(2, FinalizeEvent, D("2"), D("0.5"), D("38.5"), observed=observed)


def partial_cancel(quantity, price):
    cash = quantity * price
    return (
        event(1, FillEvent, "fill-1", quantity, price, D("0")),
        event(2, CancelEvent, CancelPhase.REQUESTED),
        event(3, CancelEvent, CancelPhase.ACKNOWLEDGED),
        event(4, FinalizeEvent, quantity, D("0"), cash),
    )


class RecordingStore:
    """Observe the workflow's side-effect boundary without any database."""

    def __init__(self):
        self.reservations = []
        self.settlements = []

    def reserve(self, *args):
        self.reservations.append(args)
        return True

    @contextmanager
    def lock_reservation(self, *args):
        yield

    def read_events(self, *args):
        return ()

    def settle(self, *args):
        self.settlements.append(args)
        return True


class Sprint02AdversarialTests(unittest.TestCase):
    def test_terminal_evidence_cannot_predate_observation_of_fill(self):
        fill = full_fill(observed=T + timedelta(seconds=10))
        final = final_full(observed=T + timedelta(seconds=3))
        with self.subTest(boundary="replay"), self.assertRaises(ValueError):
            replay_order(INTENT, (fill, final))
        with self.subTest(boundary="workflow"):
            store = RecordingStore()
            reserve_fixture(store, REQUEST)
            with self.assertRaises(ValueError):
                settle_fixture(store, REQUEST, (fill, final))
            self.assertEqual(store.settlements, [])

    def test_observation_monotonicity_allows_equal_and_exact_late_retransmission(self):
        stamp = T + timedelta(seconds=10)
        fill, final = full_fill(stamp), final_full(stamp)
        result = replay_order(INTENT, (fill, final))
        self.assertIsNotNone(result.settlement)
        self.assertEqual(replay_order(INTENT, (fill, final, fill, final)), result)

    def test_verified_event_payload_is_snapshotted_before_parsing(self):
        envelope, payload = full_fill()
        original_verify = EventEnvelope.verify_payload

        def verify_then_mutate(instance, checked_payload):
            valid = original_verify(instance, checked_payload)
            # Deterministic injection at the hash/parse boundary stands in for
            # another holder of the mutable caller dictionary.
            payload["quantity"] = "1"
            payload["price_aud"] = "1"
            return valid

        with patch.object(EventEnvelope, "verify_payload", verify_then_mutate):
            decoded = decode_event(envelope, payload)
        self.assertEqual(decoded.quantity, D("2"))
        self.assertEqual(decoded.price_aud, D("19"))
        self.assertFalse(original_verify(envelope, payload))

    def test_replay_total_input_bound_includes_duplicate_events(self):
        fill = full_fill()
        with self.assertRaises(ValueError):
            replay_order(INTENT, repeat(fill, 20_001))

    def test_workflow_rejects_off_tick_and_off_lot_partial_fills(self):
        for quantity, price in ((D("0.01"), D("19.001")),
                                (D("0.005"), D("19"))):
            with self.subTest(quantity=quantity, price=price):
                store = RecordingStore()
                reserve_fixture(store, REQUEST)
                with self.assertRaises(ValueError):
                    settle_fixture(store, REQUEST, partial_cancel(quantity, price))
                self.assertEqual(store.settlements, [])

    def test_workflow_partial_fill_below_order_minimum_remains_valid_if_aligned(self):
        store = RecordingStore()
        reserve_fixture(store, REQUEST)
        events = partial_cancel(D("0.01"), D("19"))
        receipt = settle_fixture(store, REQUEST, events).receipt
        self.assertEqual(receipt.spend_aud, D("0.19"))
        self.assertEqual(receipt.releasable_aud, D("40.81"))
        self.assertEqual(len(store.settlements), 1)

    def test_stale_risk_and_unknown_evidence_never_reach_workflow_store(self):
        for changes in (
            {"snapshot": replace(REQUEST.snapshot, observed_at=T-timedelta(seconds=61))},
            {"snapshot": replace(REQUEST.snapshot, unknown_commitments=True)},
            {"instrument_observed_at": T-timedelta(seconds=61)},
            {"admission_at": T+timedelta(seconds=60)},
        ):
            with self.subTest(changes=changes):
                store = RecordingStore()
                invalid = replace(REQUEST, **changes)
                with self.assertRaises(PaperAdmissionDenied):
                    reserve_fixture(store, invalid)
                with self.assertRaises(PaperAdmissionDenied):
                    settle_fixture(store, invalid, (full_fill(), final_full()))
                self.assertEqual(store.reservations, [])
                self.assertEqual(store.settlements, [])

    def test_settlement_digest_binds_evidence_and_candidate_and_replay_is_exact(self):
        store = RecordingStore()
        reservation = reserve_fixture(store, REQUEST)
        events = (full_fill(), final_full())
        first = settle_fixture(store, REQUEST, events)
        retry = settle_fixture(store, REQUEST, (*events, *events))
        self.assertEqual(first.evidence_digest, retry.evidence_digest)
        self.assertEqual(first.receipt, retry.receipt)
        self.assertEqual(store.settlements[0], store.settlements[1])
        self.assertEqual(store.settlements[0][2], reservation.proposal_digest)
        changed = replace(REQUEST, proposal=replace(PROPOSAL, win_probability=D("0.81")))
        other = settle_fixture(store, changed, events)
        self.assertNotEqual(other.evidence_digest, first.evidence_digest)
        self.assertNotEqual(store.settlements[0][2], store.settlements[-1][2])
        self.assertEqual(Fraction(first.receipt.spent_aud) + Fraction(first.receipt.releasable_aud),
                         Fraction(first.receipt.reservation_aud))

    def test_seeded_bar_alignment_and_volume_against_independent_oracle(self):
        rng = Random(20261230)
        stream = SyntheticStream("fixture", "synthetic-local", "COIN/AUD")
        policy = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=10))
        for index in range(100):
            offsets = sorted(rng.randrange(0, 30) for _ in range(rng.randrange(0, 30)))
            offsets = [-1, *offsets, 30]
            rows = tuple(SyntheticTrade(
                stream, seq, T+timedelta(seconds=sec), T+timedelta(seconds=sec+1),
                D(rng.randrange(1, 100)), D(f"0.{rng.randrange(1, 100000000):08d}"),
            ) for seq, sec in enumerate(offsets, 1))
            replay = replay_trades(stream, rows, first_sequence=1,
                                   last_sequence=len(rows), as_of=T+timedelta(seconds=32),
                                   policy=policy)
            with self.subTest(index=index), localcontext() as context:
                context.prec = 2
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                result = aggregate_bars(replay, start=T, end=T+timedelta(seconds=30),
                                        interval=timedelta(seconds=10))
                self.assertEqual(result.as_of, T+timedelta(seconds=32))
                for position, bar in enumerate(result.bars):
                    start = T + timedelta(seconds=position*10)
                    end = start + timedelta(seconds=10)
                    contained = [row for row in rows if start <= row.source_at < end]
                    before = max(row.sequence for row in rows if row.source_at < start)
                    after = min(row.sequence for row in rows if row.source_at >= end)
                    self.assertEqual((bar.before_sequence, bar.after_sequence), (before, after))
                    if not contained:
                        self.assertIsInstance(bar, MissingBar)
                    else:
                        self.assertIsInstance(bar, PaperBar)
                        prices = [row.price for row in contained]
                        self.assertEqual((bar.open, bar.high, bar.low, bar.close),
                                         (prices[0], max(prices), min(prices), prices[-1]))
                        self.assertEqual(bar.trade_count, len(contained))
                        self.assertEqual(Fraction(bar.volume),
                                         sum(Fraction(row.quantity) for row in contained))
                with self.assertRaises(BarAggregationError):
                    aggregate_bars(replace(replay, as_of=T+timedelta(seconds=31)), start=T,
                                   end=T+timedelta(seconds=30), interval=timedelta(seconds=10))


if __name__ == "__main__":
    unittest.main()

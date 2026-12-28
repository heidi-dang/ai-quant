"""Bounded read-only synthetic market terminal projection."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from ai_quant.contracts import SpotInstrument
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import MissingBar, aggregate_bars
from ai_quant.paper_orderbook import (
    BookDelta, BookLevel, BookPolicy, BookRecovery, BookSide, BookSnapshot,
    BookStatus, LevelChange,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceScope, VerificationStatus,
)
from ai_quant.research_market_view import (
    BookReplayProof, BookReplayStep, MarketEvidence, project_market_view,
)


NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
STREAM = SyntheticStream("fixture-market", "synthetic-local", "COIN/AUD")
INSTRUMENT = SpotInstrument(
    "synthetic-local", "COIN", "AUD", 2, 3, Decimal("0.01"),
    Decimal("0.001"), Decimal("0.01"), Decimal("100"), Decimal("1"),
)
BOOK_POLICY = BookPolicy(4, 8, 3, timedelta(seconds=2), timedelta(seconds=10))
SCOPE = SourceScope(
    "fixture-market", "fixture-provider", "AU", MarketProduct.SPOT, SourceOrigin.SYNTHETIC,
)
REQUEST = RightsRequest(
    SCOPE, DataPurpose.INTERNAL_RESEARCH, "terms-v1", "fixture-evidence", "a" * 64,
)


def at(seconds: int) -> datetime:
    return NOW + timedelta(seconds=seconds)


def bar_material(*, venue="synthetic-local", missing=False):
    stream=replace(STREAM,venue=venue)
    samples=((-2,"8"),(0,"10"),(5,"11"),(10,"12"),(15,"13"),(20,"14"))
    if missing:
        samples=tuple(row for row in samples if row[0] not in (0,5))
    rows=tuple(SyntheticTrade(stream,sequence,at(second),at(second+1),Decimal(price),Decimal("2"))
               for sequence,(second,price) in enumerate(samples,1))
    replay=replay_trades(stream,rows,first_sequence=1,last_sequence=len(rows),as_of=at(22),
        policy=ReplayPolicy(timedelta(seconds=2),timedelta(seconds=30)))
    return aggregate_bars(replay,start=NOW,end=at(20),interval=timedelta(seconds=10)),replay


def bar_series(**kwargs):
    return bar_material(**kwargs)[0]


def book_material(*, venue="synthetic-local", gap=False):
    instrument=replace(INSTRUMENT,venue=venue)
    recovery=BookRecovery(instrument,BOOK_POLICY,epoch=1,started_at=NOW)
    snap=BookSnapshot(instrument,1,100,at(20),at(21),
        (BookLevel(Decimal("10"),Decimal("2")),),(BookLevel(Decimal("11"),Decimal("3")),))
    delta=BookDelta(instrument,1,102 if gap else 101,at(21),at(22),
                    (LevelChange(BookSide.BID,Decimal("10"),Decimal("1")),))
    recovery.apply(snap,as_of=at(21))
    book=recovery.apply(delta,as_of=at(22))
    proof=BookReplayProof(BOOK_POLICY,1,NOW,(BookReplayStep(at(21),(snap,)),BookReplayStep(at(22),(delta,))))
    return book,proof


def ready_book(*, venue="synthetic-local"):
    return book_material(venue=venue)[0]


def rights_record(*, status=VerificationStatus.VERIFIED):
    return RightsRecord(
        1, SCOPE, REQUEST.purpose, status, REQUEST.terms_revision,
        REQUEST.evidence_id, REQUEST.evidence_sha256,
        at(-10), at(3600),
    )


def evidence(series=None, book=None, request=REQUEST, record=None):
    replay=None if series is None else bar_material(venue=series.stream.venue,
        missing=any(type(row) is MissingBar for row in series.bars))[1]
    proof=None if book is None else book_material(venue=book.instrument.venue,
        gap=book.status is BookStatus.INVALID)[1]
    return MarketEvidence(series,book,request,record,replay,proof)


class ResearchMarketViewTests(unittest.TestCase):
    def test_projects_bars_book_rights_and_venue_comparison_deterministically(self):
        series = bar_series()
        book_a = ready_book()
        book_b = ready_book(venue="synthetic-alt")
        series_b = bar_series(venue="synthetic-alt")
        projected = project_market_view(
            ("COIN/AUD",), (
                evidence(series, book_a, record=rights_record()),
                evidence(series_b, book_b, record=rights_record()),
            ),
            cutoff=at(30), max_age=timedelta(seconds=60),
        )
        item = projected.instruments[0]
        self.assertEqual(item.symbol, "COIN/AUD")
        self.assertEqual(tuple(row.venue for row in item.venues),
                         ("synthetic-alt", "synthetic-local"))
        self.assertEqual(item.venues[0].bars[-1].close, Decimal("13"))
        self.assertEqual(item.venues[0].bids[0].price, Decimal("10"))
        self.assertIn("source-rights-unqualified", item.venues[0].badges)
        self.assertIn("source-rights-scope-unbound", item.venues[0].badges)
        self.assertEqual(projected.cutoff, at(30))
        self.assertTrue(projected.verify_digest())
        self.assertEqual(projected, project_market_view(
            ("COIN/AUD",), (
                evidence(series_b, book_b, record=rights_record()),
                evidence(series, book_a, record=rights_record()),
            ),
            cutoff=at(30), max_age=timedelta(seconds=60),
        ))

    def test_missing_and_unqualified_rights_are_explicit_without_fake_values(self):
        projected = project_market_view(
            ("COIN/AUD", "EMPTY/AUD"), (evidence(bar_series()),),
            cutoff=at(30), max_age=timedelta(seconds=60),
        )
        coin = projected.instruments[0].venues[0]
        self.assertIn("source-rights-unqualified", coin.badges)
        self.assertTrue(coin.bars)
        self.assertEqual(coin.bids, ())
        self.assertEqual(coin.asks, ())
        self.assertEqual(projected.instruments[1].venues, ())
        self.assertIn("missing", projected.instruments[1].badges)

    def test_stale_data_is_badged_and_not_projected_as_current_values(self):
        projected = project_market_view(
            ("COIN/AUD",), (evidence(bar_series(), ready_book(), record=rights_record()),),
            cutoff=at(1000), max_age=timedelta(seconds=60),
        )
        venue = projected.instruments[0].venues[0]
        self.assertIn("stale", venue.badges)
        self.assertEqual(venue.bars, ())
        self.assertEqual(venue.bids, ())
        self.assertEqual(venue.asks, ())

    def test_missing_bar_and_book_sequence_gap_are_distinguished(self):
        series=bar_series(missing=True)
        gapped,_=book_material(gap=True)
        self.assertEqual(gapped.status, BookStatus.INVALID)
        projected = project_market_view(
            ("COIN/AUD",), (evidence(series, gapped, record=rights_record()),),
            cutoff=at(30), max_age=timedelta(seconds=60),
        )
        venue = projected.instruments[0].venues[0]
        self.assertIn("gapped", venue.badges)
        self.assertIn("missing", venue.badges)

    def test_projection_digest_is_recomputed_from_visible_preimage(self):
        projected = project_market_view(
            ("COIN/AUD",), (evidence(bar_series(), ready_book(), record=rights_record()),),
            cutoff=at(30), max_age=timedelta(seconds=60),
        )
        self.assertTrue(projected.verify_digest())
        tampered_row = replace(projected.instruments[0].venues[0], bars=())
        tampered_item = replace(projected.instruments[0], venues=(tampered_row,))
        tampered = replace(projected, instruments=(tampered_item,))
        self.assertFalse(tampered.verify_digest())

    def test_cutoff_is_normalized_to_utc_and_future_market_or_rights_evidence_rejected(self):
        projected = project_market_view(
            ("COIN/AUD",), (evidence(bar_series(), ready_book(), record=rights_record()),),
            cutoff=at(30).astimezone(timezone(timedelta(hours=2))),
            max_age=timedelta(seconds=60),
        )
        self.assertEqual(projected.cutoff, at(30))
        for future in (
            evidence(replace(bar_series(), as_of=at(31)), ready_book()),
            evidence(bar_series(), replace(ready_book(), assessed_at=at(31))),
            evidence(bar_series(), ready_book(), record=replace(
                rights_record(), verified_at=at(31),
            )),
        ):
            with self.subTest(future=future), self.assertRaises(ValueError):
                project_market_view(
                    ("COIN/AUD",), (future,), cutoff=at(30),
                    max_age=timedelta(seconds=60),
                )

    def test_rejects_cross_instrument_venue_scope_and_malformed_inputs(self):
        series, book = bar_series(), ready_book()
        mismatched_book = replace(book, instrument=replace(INSTRUMENT, venue="synthetic-other"))
        for rows, watchlist in (
            ((evidence(series, mismatched_book),), ("COIN/AUD",)),
            ((evidence(series, book),), ("OTHER/AUD",)),
            ((evidence(replace(series, provenance_sha256="0" * 64), book),), ("COIN/AUD",)),
            ((evidence(series, book, request=replace(
                REQUEST, scope=replace(SCOPE, origin=SourceOrigin.EXTERNAL),
            )),), ("COIN/AUD",)),
        ):
            with self.subTest(rows=rows), self.assertRaises((TypeError, ValueError)):
                project_market_view(
                    watchlist, rows, cutoff=at(30), max_age=timedelta(seconds=60),
                )

    def test_bounds_and_exact_input_types(self):
        params = dict(cutoff=at(30), max_age=timedelta(seconds=60))
        for watchlist, rows, overrides in (
            (["COIN/AUD"], (), {}),
            (("COIN/AUD", "COIN/AUD"), (), {}),
            (("COIN/AUD",), (evidence(bar_series(), ready_book()),) * 1001, {}),
            (("COIN/AUD",), (), {"max_age": timedelta(0)}),
            (("COIN/AUD",), (), {"max_bars": 0}),
            (("COIN/AUD",), (), {"cutoff": 1}),
        ):
            with self.subTest(watchlist=watchlist, overrides=overrides), self.assertRaises(
                (TypeError, ValueError)
            ):
                project_market_view(watchlist, rows, **(params | overrides))


if __name__ == "__main__":
    unittest.main()

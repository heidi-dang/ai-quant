"""Detached synthetic receipts cannot establish their own source evidence."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import unittest

from ai_quant.research_market_view import MarketEvidence, project_market_view
from tests.test_research_market_view import at, bar_series, ready_book, REQUEST, rights_record, evidence, bar_material, book_material


def view(source,**changes):
    return project_market_view(("COIN/AUD",),(source,),
        **({"cutoff":at(30),"max_age":timedelta(seconds=60)}|changes))


class MarketViewIntegrityTests(unittest.TestCase):
    def test_detached_bar_values_and_cutoff_are_not_provenance(self):
        series=bar_series()
        changed=replace(series,bars=(replace(series.bars[0],close=Decimal("10")),*series.bars[1:]))
        for receipt in (changed,replace(series,as_of=at(19))):
            with self.subTest(receipt=receipt),self.assertRaises(ValueError):
                view(evidence(receipt,None))

    def test_detached_book_levels_are_not_provenance(self):
        book=ready_book()
        changed=replace(book,bids=(replace(book.bids[0],quantity_base=Decimal("2")),))
        with self.assertRaises(ValueError):
            view(evidence(None,changed))

    def test_rights_for_unrelated_scope_do_not_qualify_actual_market(self):
        projected=view(evidence(bar_series(),ready_book(),REQUEST,rights_record()))
        self.assertIn("source-rights-unqualified",projected.instruments[0].venues[0].badges)
        self.assertNotIn("source-rights-synthetic-only",projected.instruments[0].venues[0].badges)

    def test_ready_book_is_not_fresh_beyond_original_recovery_policy(self):
        projected=view(evidence(None,ready_book()),cutoff=at(40))
        venue=projected.instruments[0].venues[0]
        self.assertEqual(venue.bids,())
        self.assertIn("stale",venue.badges)

    def test_missing_or_mismatched_causal_proofs(self):
        series,replay=bar_material()
        book,proof=book_material()
        for source in (
            MarketEvidence(series,None),
            MarketEvidence(None,book),
            MarketEvidence(series,None,bar_replay=object()),
            MarketEvidence(None,book,book_proof=object()),
            MarketEvidence(replace(series,bars=list(series.bars)),None,bar_replay=replay),
            MarketEvidence(series,None,bar_replay=replace(replay,provenance_sha256="f"*64)),
            MarketEvidence(series,None,bar_replay=bar_material(venue="synthetic-alt")[1]),
            MarketEvidence(replace(series,provenance_sha256="bad"),None,bar_replay=replay),
            MarketEvidence(None,book,book_proof=book_material(venue="synthetic-alt")[1]),
            MarketEvidence(None,None),
        ):
            with self.subTest(source=source),self.assertRaises(ValueError):
                view(source)

    def test_proof_step_contract_and_future_observations(self):
        from ai_quant.research_market_view import BookReplayStep, BookReplayProof
        book,proof=book_material()
        step=proof.steps[0]
        for obj,changes in (
            (step,{"events":[]}), (step,{"events":(None,)}),
            (step,{"reconnect_epoch":2}), (step,{"events":(),"reconnect_epoch":0}),
            (proof,{"policy":None}), (proof,{"epoch":True}),
            (proof,{"steps":list(proof.steps)}), (proof,{"steps":(step,)*1025}),
            (proof,{"steps":(replace(step,events=step.events*4096),step)}),
        ):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(obj,**changes)
        events=step.events
        for changed in (replace(step,as_of=at(31)),
                        replace(step,events=(replace(events[0],source_at=at(31)),)),
                        replace(step,events=(replace(events[0],bids=list(events[0].bids)),)),
                        replace(step,events=(replace(events[0],bids=events[0].bids*100001),))):
            with self.subTest(as_of=changed.as_of),self.assertRaises(ValueError):
                view(MarketEvidence(None,book,book_proof=replace(proof,steps=(changed,*proof.steps[1:]))))

    def test_reconnect_and_waiting_snapshot_are_not_ready(self):
        from ai_quant.paper_orderbook import BookRecovery
        from ai_quant.research_market_view import BookReplayStep
        book,proof=book_material()
        recovery=BookRecovery(book.instrument,proof.policy,epoch=proof.epoch,started_at=proof.started_at)
        for step in proof.steps:
            recovery.apply_batch(step.events,as_of=step.as_of)
        recovery.reconnect(epoch=2,as_of=at(24))
        waiting=recovery.view(as_of=at(25))
        proof=replace(proof,steps=proof.steps+(BookReplayStep(at(24),reconnect_epoch=2),
                                               BookReplayStep(at(25))))
        venue=view(MarketEvidence(None,waiting,book_proof=proof)).instruments[0].venues[0]
        self.assertIn("missing",venue.badges)
        self.assertEqual(venue.bids,())
        self.assertEqual(venue.asks,())

    def test_exact_freshness_and_tighter_display_age(self):
        book,proof=book_material()
        source=MarketEvidence(None,book,book_proof=proof)
        boundary=view(source,cutoff=at(31),max_age=timedelta(seconds=10)).instruments[0].venues[0]
        self.assertEqual(boundary.bids[0].quantity,Decimal("1"))
        self.assertEqual(boundary.book_source_at,at(21))
        self.assertEqual(boundary.book_assessed_at,at(31))
        strict=view(source,cutoff=at(30),max_age=timedelta(seconds=8)).instruments[0].venues[0]
        self.assertEqual(strict.bids,())
        self.assertIn("stale",strict.badges)

    def test_rights_status_is_explicit_and_provenance_changes(self):
        from ai_quant.source_policy import VerificationStatus, DataPurpose
        series,replay=bar_material()
        baseline=view(MarketEvidence(series,None,REQUEST,rights_record(),replay))
        self.assertIn("source-rights-scope-unbound",baseline.instruments[0].venues[0].badges)
        for record in (rights_record(status=VerificationStatus.REVOKED),
                       rights_record(status=VerificationStatus.UNKNOWN),
                       replace(rights_record(),expires_at=at(30))):
            projected=view(MarketEvidence(series,None,REQUEST,record,replay))
            venue=projected.instruments[0].venues[0]
            self.assertIn("source-rights-unqualified",venue.badges)
            self.assertNotIn("source-rights-scope-unbound",venue.badges)
            self.assertNotEqual(projected.digest_sha256,baseline.digest_sha256)
        projected=view(MarketEvidence(series,None,None,rights_record(),replay))
        self.assertEqual(projected.instruments[0].venues[0].rights_context_sha256,rights_record().sha256)
        for source in (
            MarketEvidence(series,None,object(),None,replay),
            MarketEvidence(series,None,REQUEST,object(),replay),
            MarketEvidence(series,None,replace(REQUEST,purpose=DataPurpose.TRAINING),None,replay),
            MarketEvidence(series,None,None,replace(rights_record(),verified_at=at(31)),replay),
        ):
            with self.subTest(source=source),self.assertRaises(ValueError):
                view(source)

    def test_projection_input_types_and_digest_diagnostics(self):
        from datetime import datetime
        series,replay=bar_material()
        source=MarketEvidence(series,None,bar_replay=replay)
        for watchlist,rows,cutoff in (
            (("bad",),(source,),at(30)), (("AUD/AUD",),(source,),at(30)),
            (("COIN/AUD",),(None,),at(30)), (("COIN/AUD",),(source,source),at(30)),
            (("COIN/AUD",),(source,),datetime(2026,12,28)),
        ):
            with self.subTest(watchlist=watchlist),self.assertRaises(ValueError):
                project_market_view(watchlist,rows,cutoff=cutoff,max_age=timedelta(seconds=60))
        result=view(source)
        self.assertFalse(replace(result,digest_sha256="bad").verify_digest())
        self.assertFalse(replace(result,max_age="bad").verify_digest())
        venue=result.instruments[0].venues[0]
        self.assertEqual(venue.bar_sha256,series.provenance_sha256)
        self.assertEqual(venue.bar_observed_at,series.as_of)
        self.assertFalse(replace(result,instruments=(replace(result.instruments[0],
            venues=(replace(venue,bar_sha256="f"*64),)),)).verify_digest())

    def test_independently_reproduced_cross_venue_proofs_cannot_be_combined(self):
        series,replay=bar_material()
        book,proof=book_material(venue="synthetic-alt")
        with self.assertRaises(ValueError):
            view(MarketEvidence(series,book,bar_replay=replay,book_proof=proof))
        result=view(MarketEvidence(series,None,bar_replay=replay))
        self.assertFalse(replace(result,instruments=(None,)).verify_digest())

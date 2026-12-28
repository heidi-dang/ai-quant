"""Synthetic adversarial review of bound SQL, positions and chronological evidence."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
import json
import os
from random import Random
import unittest
from uuid import uuid4

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.paper_event_replay import encode_event, replay_order
from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent
from ai_quant.paper_risk_snapshot import SnapshotVerificationError
from ai_quant.paper_workflow import _admit
from ai_quant.research_validation import PurgeReason
from tests.test_paper_risk_snapshot import (
    BALANCE, COMMITMENT, POSITION, SNAPSHOT, T, verify,
)
from tests.test_research_validation import at, fixture, qualify
from tests import test_sprint05_adversarial as driver_fixture


D = Decimal


class Sprint06AdversarialTests(unittest.TestCase):
    def test_snapshot_rejects_pinned_revision_or_observation_tampering(self):
        changed = replace(SNAPSHOT, positions=(replace(POSITION,
            valuation_observed_at=T+timedelta(microseconds=1)),))
        with self.assertRaises(SnapshotVerificationError):
            verify(changed)
        changed = replace(SNAPSHOT, balance=replace(BALANCE, evidence_sha256="f"*64))
        with self.assertRaises(SnapshotVerificationError):
            verify(changed, expected_digest=SNAPSHOT.sha256)
        with self.assertRaises(SnapshotVerificationError):
            verify(expected_revision=SNAPSHOT.revision+1)
        with self.assertRaises(SnapshotVerificationError):
            verify(now=T+timedelta(seconds=60, microseconds=1))

    def test_seeded_snapshot_cash_equity_and_commitment_oracle(self):
        rng = Random(20270102)
        for case in range(100):
            consumed = D(rng.randrange(1, 300))
            reserve = D(rng.randrange(1, 300))
            fee = D("0.1")
            opening = D("1000")
            cash = opening-consumed
            available = cash-reserve
            liabilities = D(rng.randrange(0, 100))
            value = D(rng.randrange(0, 400))
            evidence = replace(SNAPSHOT, balance=replace(BALANCE,
                opening_cash_aud=opening, cash_balance_aud=cash,
                consumed_cash_aud=consumed, reserved_cash_aud=reserve,
                available_cash_before_liabilities_aud=available,
                outstanding_liabilities_aud=liabilities),
                commitments=(replace(COMMITMENT, remaining_cash_aud=reserve),),
                positions=(replace(POSITION, principal_cost_aud=consumed-fee,
                                   paid_fees_aud=fee, conservative_value_aud=value),))
            with self.subTest(case=case), localcontext() as context:
                context.prec=2
                context.traps[Inexact]=True
                context.traps[Rounded]=True
                result=verify(evidence)
                self.assertEqual(Fraction(result.equity_aud),
                    Fraction(opening)-Fraction(consumed)+Fraction(value)-Fraction(liabilities))
                self.assertEqual(Fraction(result.available_cash_aud),
                    Fraction(opening)-Fraction(consumed)-Fraction(reserve)-Fraction(liabilities))
                self.assertEqual(Fraction(result.committed_capital_aud),
                                 Fraction(consumed)+Fraction(reserve))
                self.assertEqual(result.open_planned_risk_aud,D("7"))

    def test_chronological_split_membership_independent_of_label_and_feature_values(self):
        original=fixture()
        baseline=qualify(original)
        rows=tuple(replace(row, label=replace(row.label,target=not row.label.target),
                           features=tuple(replace(feature, value=-feature.value)
                                          for feature in row.features))
                   for row in original.observations)
        changed=qualify(replace(original, observations=rows))
        self.assertEqual((baseline.train_ids,baseline.validation_ids,baseline.holdout_ids,
                          baseline.purged),(changed.train_ids,changed.validation_ids,
                          changed.holdout_ids,changed.purged))
        self.assertNotEqual(baseline.dataset_sha256,changed.dataset_sha256)
        self.assertNotEqual(baseline.provenance_sha256,changed.provenance_sha256)
        # A train label observed exactly at the split end is unavailable.
        rows=tuple(replace(row,label=replace(row.label,observed_at=at(10)))
                   if row.sample_id=="train-b" else row for row in original.observations)
        purged=qualify(replace(original,observations=rows))
        self.assertNotIn("train-b",purged.train_ids)
        self.assertIn(PurgeReason.LABEL_NOT_AVAILABLE,{row.reason for row in purged.purged})


@unittest.skipUnless(os.environ.get("AI_QUANT_DRIVER_TEST_ROOT"),
                     "Requires the isolated PostgreSQL driver authority fixture")
class Sprint06BoundSQLTests(unittest.TestCase):
    setUpClass=classmethod(driver_fixture.Sprint05AuthorizedDriverTests.setUpClass.__func__)
    connect=classmethod(driver_fixture.Sprint05AuthorizedDriverTests.connect.__func__)
    fixture=driver_fixture.Sprint05AuthorizedDriverTests.fixture
    activate=driver_fixture.Sprint05AuthorizedDriverTests.activate
    authorize=driver_fixture.Sprint05AuthorizedDriverTests.authorize
    consume=driver_fixture.Sprint05AuthorizedDriverTests.consume
    count=driver_fixture.Sprint05AuthorizedDriverTests.count

    def _raw_grant(self, req, auth, epoch, digest, commitment):
        with self.connect("paper_authorized_authorizer_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_authorizer")
            return conn.execute("SELECT paper_ledger.authorize_intent(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",req.proposal.scope.sleeve,auth,req.order_id,digest,1,epoch,
                 req.proposal.expires_at,commitment)).fetchone()[0]

    def _raw_consume(self, req, auth, epoch, digest, commitment, wire):
        with self.connect("paper_authorized_admitter_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_admitter")
            return conn.execute("SELECT paper_ledger.consume_bound_authorization(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",req.proposal.scope.sleeve,auth,req.order_id,digest,1,epoch,
                 commitment,wire.decode())).fetchone()[0]

    def test_bound_sql_rejects_incomplete_and_wrong_typed_candidate_preimage(self):
        for mode in ("missing-fields","integer-instead-of-financial-string","false-risk-totals"):
            with self.subTest(mode=mode):
                req=self.fixture()
                epoch=self.activate(req)
                auth=str(uuid4())
                admission=_admit(req)
                original=json.loads(admission.intent_wire)
                if mode=="missing-fields":
                    original.pop("instrument")
                    original["order"]["proposal"].pop("quantity")
                    original["order"]["proposal"].pop("entry_price_aud")
                    original["risk"].pop("planned_loss_aud")
                elif mode=="integer-instead-of-financial-string":
                    original["mandate"]["capital_aud"]=1000
                    original["risk"]["cash_commitment_aud"]=41
                else:
                    original["risk"]["planned_loss_aud"]="0.01"
                    original["risk"]["notional_aud"]="1"
                wire=canonical_json(original)
                digest=canonical_hash(original)
                self.assertTrue(self._raw_grant(req,auth,epoch,digest,D("41")))
                with self.assertRaises(self.psycopg.Error):
                    self._raw_consume(req,auth,epoch,digest,D("41"),wire)
                self.assertEqual(self.count(req),0)

    def test_bound_admission_cannot_reuse_stale_snapshot_for_grouped_exposure(self):
        first=self.fixture()
        first=replace(first,proposal=replace(first.proposal,quantity=D("5"),
                      stop_price_aud=D("19")))
        second=replace(first,order_id=str(uuid4()),proposal=replace(first.proposal,
                       proposal_id="proposal-second"))
        # Each proposal independently consumes the full 10% notional budget.
        self.assertEqual(_admit(first).risk.notional_aud,D("100"))
        self.assertEqual(_admit(second).risk.notional_aud,D("100"))
        epoch=self.activate(first)
        first_auth,second_auth=str(uuid4()),str(uuid4())
        self.assertTrue(self.authorize(first,first_auth,epoch))
        self.assertTrue(self.authorize(second,second_auth,epoch))
        self.assertTrue(self.consume(first,first_auth,epoch).created)
        with self.assertRaises((ValueError,self.psycopg.Error)):
            self.consume(second,second_auth,epoch)
        self.assertEqual(self.count(first),1)

    def test_bound_admission_cannot_exceed_group_cap_with_refreshed_cash(self):
        first=self.fixture()
        first=replace(first,proposal=replace(first.proposal,quantity=D("5"),
                      stop_price_aud=D("19")))
        epoch=self.activate(first)
        auth=str(uuid4())
        self.assertTrue(self.authorize(first,auth,epoch))
        self.assertTrue(self.consume(first,auth,epoch).created)
        # Cash, commitment and open planned risk exactly incorporate the first
        # order. This isolates the grouped exposure cap from snapshot staleness.
        second=replace(first,order_id=str(uuid4()),proposal=replace(first.proposal,
                       proposal_id="proposal-refreshed"),snapshot=replace(first.snapshot,
                       available_cash_aud=D("899"),committed_capital_aud=D("101"),
                       open_planned_risk_aud=D("6")))
        self.assertEqual(_admit(second).risk.notional_aud,D("100"))
        second_auth=str(uuid4())
        self.assertTrue(self.authorize(second,second_auth,epoch))
        with self.assertRaises((ValueError,self.psycopg.Error)):
            self.consume(second,second_auth,epoch)
        self.assertEqual(self.count(first),1)

    def _prepare_position(self, req, fill_id):
        admission=_admit(req)
        scope=req.proposal.scope
        fill=FillEvent(str(uuid4()),scope,req.order_id,1,
                       req.admission_at+timedelta(seconds=1),fill_id,D("2"),D("19"),D("0.5"))
        final=FinalizeEvent(str(uuid4()),scope,req.order_id,2,
                            req.admission_at+timedelta(seconds=2),D("2"),D("0.5"),D("38.5"))
        evidence=tuple(encode_event(item,observed_at=item.occurred_at) for item in (fill,final))
        receipt=replay_order(admission.intent,evidence,instrument=req.instrument).settlement
        digest=canonical_hash({"kind":"paper-fixture-settlement","schema_version":1,
               "intent_digest":admission.intent_digest,"replay_hash":receipt.replay_hash,
               "settlement_event_id":receipt.settlement_event_id})
        with self.connect() as conn:
            self.assertTrue(conn.execute("SELECT paper_ledger.reserve(%s,%s,%s,%s,%s)",
                ("paper",scope.sleeve,req.order_id,admission.intent_digest,
                 admission.risk.cash_commitment_aud)).fetchone()[0])
            for envelope,payload in evidence:
                self.assertTrue(conn.execute("SELECT paper_ledger.append_event(%s,%s,%s,%s,%s,%s)",
                    ("paper",scope.sleeve,req.order_id,canonical_json(envelope.to_dict()).decode(),
                     canonical_hash(envelope.to_dict()),canonical_json(payload).decode())).fetchone()[0])
            self.assertTrue(conn.execute("SELECT paper_ledger.settle(%s,%s,%s,%s,%s,%s,%s,%s)",
                ("paper",scope.sleeve,req.order_id,receipt.settlement_event_id,digest,
                 receipt.terminal_status,receipt.spend_aud,receipt.fee_aud)).fetchone()[0])
        return ("paper",scope.sleeve,req.order_id,receipt.settlement_event_id,
                admission.intent_wire.decode())

    def test_position_projection_cannot_reuse_fill_id_across_orders(self):
        first=self.fixture()
        second=replace(first,order_id=str(uuid4()),proposal=replace(first.proposal,
                       proposal_id="proposal-other",position_group_id="other-group"))
        first_args=self._prepare_position(first,"same-fill")
        second_args=self._prepare_position(second,"same-fill")
        with self.connect("paper_authorized_recorder_fixture") as conn:
            conn.execute("SET ROLE ai_quant_paper_position_recorder")
            query="SELECT paper_ledger.acquire_position(%s,%s,%s,%s,%s)"
            self.assertTrue(conn.execute(query,first_args).fetchone()[0])
            with self.assertRaises(self.psycopg.Error):
                conn.execute(query,second_args)
            row=conn.execute("SELECT acquired_quantity,acquisition_count "
                "FROM paper_ledger.position_balances WHERE sleeve_id=%s",
                (first.proposal.scope.sleeve,)).fetchone()
            self.assertEqual(row,(D("2"),1))


if __name__=="__main__":
    unittest.main()

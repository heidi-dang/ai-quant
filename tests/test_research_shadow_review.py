"""Invented observation-ledger shadow review, never real portfolio performance."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.market_data import SyntheticStream
from ai_quant.paper_portfolio_report import project_portfolio
from ai_quant.research_outcomes import (
    OutcomeKind, OutcomeScope, OutcomeState, PinnedObservation, PinnedPlan, replay_outcomes,
)
from ai_quant.research_shadow_review import (
    PortfolioInput, ShadowCheckpoint, ShadowPlan, ShadowReason, ShadowRowState, ShadowStatus,
    review_shadow,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope,
    VerificationStatus,
)
from tests.test_paper_portfolio_report import SCOPE, T, make_evidence
from tests.test_research_outcomes import attribution, observation, plan as outcome_plan


D = Decimal
STREAM = SyntheticStream("shadow-fixture", "synthetic-fifo", "TEST/AUD")
SHADOW = OutcomeScope(Scope(SCOPE.sleeve, Environment.HISTORICAL), OutcomeKind.COUNTERFACTUAL)
NOW = T + timedelta(seconds=30)
LATER = T + timedelta(seconds=40)


def at(seconds):
    return T + timedelta(seconds=seconds)


def fixture():
    plans = tuple(replace(outcome_plan(index, SHADOW),
                          decision_at=at(1 + (index-1)*5), horizon_end=at(5 + (index-1)*5))
                  for index in range(1, 4))
    rights_scope = SourceScope("fixture-" + STREAM.dataset_id, "fixture-" + STREAM.venue,
                               "AU", MarketProduct.SPOT, SourceOrigin.SYNTHETIC)
    requests = tuple(RightsRequest(
        rights_scope, purpose, "fixture-v1", "fixture-proof", "a" * 64
    ) for purpose in (DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH))
    rights = tuple(RightsRecord(
        1, req.scope, req.purpose, VerificationStatus.VERIFIED, req.terms_revision,
        req.evidence_id, req.evidence_sha256, T-timedelta(days=1), T+timedelta(days=1),
    ) for req in requests)
    plan = ShadowPlan(SCOPE, STREAM, "baseline", plans, requests,
                      tuple(record.sha256 for record in rights), T, timedelta(seconds=30))
    earlier = (
        observation(plans[0], observed=at(5)),
        observation(plans[1], state=OutcomeState.PENDING, observed=at(7)),
        observation(plans[2], state=OutcomeState.UNKNOWN, observed=at(12)),
    )
    later = (*earlier,
             observation(plans[1], 2, observed=at(35),
                         costs=attribution(gross="-4", fees="1", shortfall="0",
                                           funding="0", net="-5", receipt=plans[1].digest)),
             observation(plans[2], 2, state=OutcomeState.UNFILLED, observed=at(36)))
    return plan, rights, earlier, later


def portfolio(now=NOW, evidence=None):
    snapshot, exposure, disposal = make_evidence() if evidence is None else evidence
    report = project_portfolio(
        snapshot, exposure, disposal, expected_scope=SCOPE, expected_revision=snapshot.revision,
        expected_snapshot_digest=snapshot.sha256, expected_exposure_digest=exposure.sha256,
        expected_disposal_digest=disposal.evidence_digest, now=now,
    )
    return PortfolioInput(snapshot, exposure, disposal, snapshot.revision, snapshot.sha256,
                          exposure.sha256, disposal.evidence_digest, report.projection_digest)


def outcome_digest(plan, observations, now):
    return replay_outcomes(
        SHADOW, tuple(PinnedPlan(item,item.digest) for item in plan.outcome_plans),
        tuple(PinnedObservation(item,item.digest) for item in observations), now=now,
    ).digest


def review(data=None, *, now=NOW, observations=None, previous=None, **kwargs):
    plan, rights, earlier, _ = fixture() if data is None else data
    observations = earlier if observations is None else observations
    return review_shadow(
        plan, portfolio(now), tuple(PinnedObservation(item,item.digest) for item in observations),
        rights, **{
            "expected_plan_sha256":plan.sha256,
            "expected_outcome_digest":outcome_digest(plan, observations, now),
            "previous":previous,
            "expected_previous_sha256":None if previous is None else previous.sha256,
            "now":now, **kwargs,
        },
    )


class ShadowReviewTests(unittest.TestCase):
    def test_exact_hypothetical_rows_separate_from_actual_paper(self):
        result = review()
        self.assertEqual(result.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual([row.state for row in result.rows],
                         [ShadowRowState.HYPOTHETICAL, ShadowRowState.PENDING,
                          ShadowRowState.UNKNOWN])
        self.assertEqual([row.hypothetical_net_aud for row in result.rows], [D("4"), None, None])
        self.assertEqual(result.labelled_observation_net_aud, D("4"))
        self.assertEqual(result.newly_labelled_net_aud, D("4"))
        self.assertEqual(result.no_trade_reference_aud, D("0"))
        self.assertEqual(result.actual.cash_balance_aud, D("879.97"))
        self.assertEqual(result.actual.equity_aud, D("1000"))
        self.assertFalse(hasattr(result.actual, "realized_pnl_aud"))
        self.assertFalse(hasattr(result, "actual_win"))
        self.assertFalse(result.execution_authorized)
        self.assertFalse(result.risk_expanded)
        self.assertFalse(result.model_promoted)
        self.assertEqual(result, review())
        self.assertEqual(
            result.provenance_sha256,
            "0cd525cd323d43383779510cccb742eefb9c2834066225418c50d5b4bc0d6728",
        )
        plan, rights, earlier, _ = fixture()
        pinned = tuple(PinnedObservation(row,row.digest) for row in earlier)
        actual = portfolio()
        digest = outcome_digest(plan, earlier, NOW)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(result, review_shadow(
                plan, actual, pinned, rights, expected_plan_sha256=plan.sha256,
                expected_outcome_digest=digest, previous=None,
                expected_previous_sha256=None, now=NOW,
            ))

    def test_append_only_checkpoint_and_no_trade_distinct_from_unknown(self):
        data = fixture()
        first = review(data)
        second = review(data, now=LATER, observations=data[3], previous=first.checkpoint)
        self.assertEqual(second.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual([row.state for row in second.rows],
                         [ShadowRowState.HYPOTHETICAL, ShadowRowState.HYPOTHETICAL,
                          ShadowRowState.NO_TRADE])
        self.assertEqual(second.labelled_observation_net_aud, D("-1"))
        self.assertEqual(second.newly_labelled_net_aud, D("-5"))
        self.assertEqual(second.rows[-1].hypothetical_net_aud, None)
        self.assertEqual(second.rows[0].new_observation_count, 0)
        self.assertEqual(second.rows[1].new_observation_count, 1)
        self.assertEqual(second.actual.cash_balance_aud, first.actual.cash_balance_aud)
        self.assertEqual(second.actual.equity_aud, first.actual.equity_aud)
        self.assertNotEqual(second.provenance_sha256, first.provenance_sha256)

    def test_backdated_or_omitted_history_and_regressed_checkpoint_abstain(self):
        data = fixture()
        first = review(data)
        omitted = data[3][1:]
        self.assertEqual(
            review(data, now=LATER, observations=omitted, previous=first.checkpoint).status,
            ShadowStatus.ABSTAIN,
        )
        retro = replace(data[3][-2], observed_at=at(29))
        backdated = (*data[3][:-2], retro, data[3][-1])
        result = review(data, now=LATER, observations=backdated, previous=first.checkpoint)
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)
        result = review(data, now=NOW-timedelta(microseconds=1), previous=first.checkpoint)
        self.assertIn(ShadowReason.CUTOFF, result.reasons)
        self.assertIsNone(result.actual)
        self.assertIsNone(result.labelled_observation_net_aud)

    def test_rights_pins_current_and_observation_freshness(self):
        plan, rights, earlier, later = fixture()
        revoked = (replace(rights[0], status=VerificationStatus.REVOKED), rights[1])
        result = review((plan, revoked, earlier, later))
        self.assertEqual(result.status, ShadowStatus.ABSTAIN)
        self.assertIn(ShadowReason.RIGHTS, result.reasons)
        result = review(now=T+timedelta(seconds=36))
        self.assertIn(ShadowReason.STALE_OBSERVATION, result.reasons)
        self.assertIsNone(result.actual)

    def test_pinned_actual_recompute_and_unqualified_inputs(self):
        plan, rights, earlier, _ = fixture()
        base = portfolio()
        for evidence in (
            replace(base, expected_projection_sha256="0"*64),
            replace(base, expected_snapshot_sha256="0"*64),
        ):
            result = review_shadow(
                plan, evidence, tuple(PinnedObservation(row,row.digest) for row in earlier), rights,
                expected_plan_sha256=plan.sha256,
                expected_outcome_digest=outcome_digest(plan,earlier,NOW),
                previous=None, expected_previous_sha256=None, now=NOW,
            )
            self.assertEqual(result.status, ShadowStatus.ABSTAIN)
            self.assertIsNone(result.actual)
        with self.assertRaises(ValueError):
            replace(plan, paper_scope=Scope("other", Environment.PAPER))
        result = review(expected_outcome_digest="0"*64)
        self.assertIn(ShadowReason.PIN_MISMATCH, result.reasons)

    def test_no_observations_not_zero_hypothetical_return(self):
        result = review(observations=())
        self.assertEqual(result.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual([row.state for row in result.rows], [ShadowRowState.PENDING]*3)
        self.assertIsNone(result.labelled_observation_net_aud)
        self.assertIsNone(result.newly_labelled_net_aud)
        self.assertEqual(result.no_trade_reference_aud, D("0"))

    def test_cross_scenario_or_overlapping_plans_rejected(self):
        plan,*_=fixture()
        incompatible=replace(plan.outcome_plans[1],scenario_id="other")
        overlapping=replace(plan.outcome_plans[1],decision_at=at(4))
        for item in (incompatible,overlapping):
            with self.assertRaises(ValueError):
                replace(plan,outcome_plans=(plan.outcome_plans[0],item,plan.outcome_plans[2]))

    def test_stale_new_pending_event_cannot_be_hidden_by_fresh_terminal(self):
        data = fixture()
        first = data[0].outcome_plans[0]
        old = observation(first, state=OutcomeState.PENDING, observed=at(1))
        fresh = observation(first, 2, observed=at(36))
        result = review(data, now=at(36), observations=(old, fresh))
        self.assertIn(ShadowReason.STALE_OBSERVATION, result.reasons)
        self.assertIsNone(result.labelled_observation_net_aud)


    def test_invalid_declared_scope_roster_rights_and_cutoff_contracts(self):
        plan, rights, _, _ = fixture()
        for changes in (
            {"paper_scope": Scope("fifo", Environment.DEMO)},
            {"stream": replace(STREAM, instrument="TEST/USD")},
            {"scenario_id": ""}, {"max_observation_age": timedelta(0)},
            {"outcome_plans": []}, {"outcome_plans": tuple(reversed(plan.outcome_plans))},
            {"rights_requests": tuple(reversed(plan.rights_requests))},
            {"rights_requests": tuple(
                replace(req, scope=replace(req.scope, source_id="fixture-other"))
                for req in plan.rights_requests
            )},
            {"rights_record_sha256s": ("a"*64,)},
            {"rights_record_sha256s": ("bad", "b"*64)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(plan, **changes)
        actual = portfolio()
        with self.assertRaises(TypeError):
            replace(actual, snapshot=None)
        with self.assertRaises(ValueError):
            replace(actual, expected_revision=True)
        with self.assertRaises(ValueError):
            replace(review().checkpoint, actual_revision=0)
        with self.assertRaises(TypeError):
            review_shadow(None, actual, (), rights, expected_plan_sha256=plan.sha256,
                          expected_outcome_digest="a"*64, previous=None,
                          expected_previous_sha256=None, now=NOW)
        with self.assertRaises(TypeError):
            review_shadow(plan, actual, (), rights, expected_plan_sha256=plan.sha256,
                          expected_outcome_digest="a"*64, previous={"cutoff": NOW},
                          expected_previous_sha256="a"*64, now=NOW)
        self.assertIn(ShadowReason.PIN_MISMATCH, review(expected_plan_sha256="0"*64).reasons)
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH,
                      review(expected_previous_sha256="0"*64).reasons)

    def test_ambiguous_or_untyped_rights_and_recomputed_unavailable_portfolio(self):
        plan, rights, earlier, later = fixture()
        for records in (rights + (rights[0],), list(rights), rights[:1]):
            result = review((plan,records,earlier,later))
            self.assertIn(ShadowReason.RIGHTS, result.reasons)
        # Recompute a legitimately stale paper projection instead of supplying
        # an invented unavailable status or tampering with its digest.
        stale_now = T + timedelta(seconds=61)
        result = review_shadow(
            plan, portfolio(stale_now), tuple(PinnedObservation(row,row.digest) for row in earlier),
            rights, expected_plan_sha256=plan.sha256,
            expected_outcome_digest=outcome_digest(plan,earlier,stale_now),
            previous=None, expected_previous_sha256=None, now=stale_now,
        )
        self.assertIn(ShadowReason.PORTFOLIO_UNAVAILABLE, result.reasons)
        self.assertIsNone(result.actual)

    def test_invalid_observation_receipts_and_prior_cutoff_context(self):
        plan, rights, earlier, _ = fixture()
        for observations in (
            [PinnedObservation(earlier[0],earlier[0].digest)],
            (PinnedObservation(earlier[0],"0"*64),),
        ):
            result = review_shadow(
                plan, portfolio(), observations, rights, expected_plan_sha256=plan.sha256,
                expected_outcome_digest="0"*64, previous=None,
                expected_previous_sha256=None, now=NOW,
            )
            self.assertIn(ShadowReason.OUTCOME_INVALID, result.reasons)
        first = review()
        invalid_prior = ShadowCheckpoint(
            plan.sha256, at(0), first.checkpoint.outcome_digest, 1, T,
            first.checkpoint.actual_snapshot_sha256,
            first.checkpoint.actual_ledger_basis_sha256,
            first.checkpoint.actual_exposure_sha256, first.checkpoint.actual_disposal_sha256,
        )
        result = review(previous=invalid_prior)
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)
        higher_revision = replace(first.checkpoint, actual_revision=2)
        result = review(previous=higher_revision, now=LATER)
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)


    def test_exact_same_cutoff_retry_has_no_new_observation_delta(self):
        data = fixture()
        first = review(data)
        retry = review(data, previous=first.checkpoint)
        self.assertEqual(retry.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual(retry.checkpoint, first.checkpoint)
        self.assertTrue(all(row.new_observation_count == 0 for row in retry.rows))
        self.assertIsNone(retry.newly_labelled_net_aud)
        self.assertEqual(retry.labelled_observation_net_aud, first.labelled_observation_net_aud)
        self.assertEqual(retry.actual, first.actual)

    def test_same_revision_cash_alias_at_new_observation_abstains(self):
        data = fixture()
        first = review(data)
        changed = make_evidence(opening=D("2000"), observed_at=at(35))
        result = self._next_with_evidence(data, first, changed)
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)
        self.assertIsNone(result.actual)

    def _next_with_evidence(self, data, first, evidence):
        plan, rights, _, later = data
        return review_shadow(
            plan, portfolio(LATER, evidence),
            tuple(PinnedObservation(row, row.digest) for row in later), rights,
            expected_plan_sha256=plan.sha256,
            expected_outcome_digest=outcome_digest(plan, later, LATER),
            previous=first.checkpoint, expected_previous_sha256=first.checkpoint.sha256,
            now=LATER,
        )

    def test_same_revision_fresh_marks_can_change_equity(self):
        data = fixture()
        first = review(data)
        snapshot, exposure, disposal = make_evidence(upper_price=D("45"), observed_at=at(35))
        snapshot = replace(snapshot, positions=tuple(
            replace(row, conservative_value_aud=D("130"), valuation_evidence_sha256="f"*64)
            for row in snapshot.positions))
        exposure = replace(exposure, snapshot_sha256=snapshot.sha256, held=tuple(
            replace(row, mark_evidence_sha256="9"*64) for row in exposure.held))
        result = self._next_with_evidence(data, first, (snapshot, exposure, disposal))
        self.assertEqual(result.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual(result.actual.cash_balance_aud, first.actual.cash_balance_aud)
        self.assertEqual(result.actual.equity_aud, D("1004.97"))

    def test_legitimate_increased_revision_can_change_ledger_totals(self):
        data = fixture()
        first = review(data)
        snapshot, exposure, disposal = make_evidence(pending=False, observed_at=at(35))
        snapshot = replace(snapshot, revision=2, balance=replace(snapshot.balance, revision=2),
                           positions=tuple(replace(row, revision=2) for row in snapshot.positions))
        exposure = replace(exposure, revision=2, snapshot_sha256=snapshot.sha256,
                           held=tuple(replace(row, revision=2) for row in exposure.held),
                           correlations=tuple(replace(row, revision=2) for row in exposure.correlations))
        result = self._next_with_evidence(data, first, (snapshot, exposure, disposal))
        self.assertEqual(result.status, ShadowStatus.DESCRIPTIVE)
        self.assertEqual(result.actual.revision, 2)
        self.assertEqual(result.actual.available_cash_aud, D("874.97"))

    def test_same_revision_basis_includes_reserves_and_disposal(self):
        data = fixture()
        first = review(data)
        for evidence in (
            make_evidence(pending=False, observed_at=at(35)),
            make_evidence(sales=(), observed_at=at(35)),
            make_evidence(liabilities=D("6"), observed_at=at(35)),
        ):
            with self.subTest(evidence=evidence[0].balance):
                result = self._next_with_evidence(data, first, evidence)
                self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)
                self.assertIsNone(result.actual)

    def test_same_timestamp_rejects_changed_mark_or_exposure_pin(self):
        data = fixture()
        first = review(data)
        snapshot, exposure, disposal = make_evidence(upper_price=D("45"))
        result = self._next_with_evidence(data, first, (snapshot, exposure, disposal))
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)
        # Changed valuation with internally coherent exposure and same timestamp.
        snapshot = replace(snapshot, positions=tuple(
            replace(row, conservative_value_aud=D("130")) for row in snapshot.positions))
        exposure = replace(exposure, snapshot_sha256=snapshot.sha256)
        result = self._next_with_evidence(data, first, (snapshot, exposure, disposal))
        self.assertIn(ShadowReason.CHECKPOINT_MISMATCH, result.reasons)

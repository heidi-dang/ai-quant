"""WP87 research outcome labels, exact attribution and immutable replay."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.domain import Scope, Environment
from ai_quant.contracts import canonical_hash
from ai_quant.research_outcomes import (
    Attribution, OutcomeKind, OutcomeScope, OutcomePlan, OutcomeObservation,
    OutcomeState, OutcomeLabel, PinnedPlan, PinnedObservation, replay_outcomes,
)

D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
HORIZON = T + timedelta(minutes=10)
PAPER = OutcomeScope(Scope("synthetic-research", Environment.PAPER), OutcomeKind.PAPER)
DEMO = OutcomeScope(Scope("synthetic-research", Environment.DEMO), OutcomeKind.DEMO)
DECLINED = OutcomeScope(Scope("synthetic-research", Environment.HISTORICAL), OutcomeKind.DECLINED)
COUNTERFACTUAL = OutcomeScope(Scope("synthetic-research", Environment.HISTORICAL), OutcomeKind.COUNTERFACTUAL)


def plan(n=1, scope=PAPER):
    return OutcomePlan(scope, f"outcome-{n}", f"proposal-{n}", 1, "baseline",
        T, HORIZON, "a"*64, "b"*64, "c"*64,
        canonical_hash({"proposal":n}), canonical_hash({"decision":n}))


def attribution(gross="10", fees="2", shortfall="3", funding="1", net="4", *, receipt=None):
    pins = ("1"*64, "2"*64, "3"*64, "4"*64, "5"*64) if receipt is None else tuple(
        canonical_hash({"receipt":receipt,"component":part}) for part in ("gross","fee","shortfall","funding","net"))
    return Attribution(D(gross), D(fees), D(shortfall), D(funding), D(net),
        *pins)


def observation(p, seq=1, *, state=OutcomeState.LABELLED, observed=HORIZON,
                costs=None):
    if state is OutcomeState.LABELLED and costs is None:
        costs=attribution(receipt=p.digest)
    return OutcomeObservation(p.scope, p.outcome_id, p.digest, f"{p.outcome_id}-event-{seq}",
        f"{p.outcome_id}-source-{seq}", seq, observed, state, canonical_hash({"fixture":p.outcome_id,"sequence":seq}), costs,
        state in (OutcomeState.LABELLED, OutcomeState.DECLINED, OutcomeState.UNFILLED))


def replay(scope, plans, observations, now=HORIZON):
    return replay_outcomes(scope, tuple(PinnedPlan(p,p.digest) for p in plans),
        tuple(PinnedObservation(e,e.digest) for e in observations), now=now)


class ResearchOutcomeTests(unittest.TestCase):
    def test_f70_exact_nonoverlapping_attribution_and_mature_label(self):
        p=plan()
        pending=observation(p,state=OutcomeState.PENDING,observed=T)
        final=observation(p,2)
        report=replay(PAPER,[p],[pending,final])
        self.assertEqual(report.labelled_count,1)
        self.assertEqual(report.pending_count,0)
        self.assertEqual(report.total_gross_before_costs_aud,D(10))
        self.assertEqual(report.total_fee_cost_aud,D(2))
        self.assertEqual(report.total_shortfall_cost_aud,D(3))
        self.assertEqual(report.total_funding_cost_aud,D(1))
        self.assertEqual(report.total_net_aud,D(4))
        self.assertEqual(report.outcomes[0].label,OutcomeLabel.WIN)
        self.assertTrue(report.hypothetical)
        self.assertFalse(report.admission_ready)
        with self.assertRaises(FrozenInstanceError):
            report.total_net_aud=D(100)
        self.assertEqual(replay(PAPER,[p,p],[final,pending,pending,final]),report)

    def test_f67_disjoint_scope_and_no_real_fill(self):
        for env,kind in ((Environment.SUPERVISED_LIVE,OutcomeKind.PAPER),
                         (Environment.AUTONOMOUS_LIVE,OutcomeKind.DEMO),
                         (Environment.PAPER,OutcomeKind.DEMO),
                         (Environment.DEMO,OutcomeKind.COUNTERFACTUAL)):
            with self.subTest(env=env,kind=kind),self.assertRaises(ValueError):
                OutcomeScope(Scope("synthetic-research",env),kind)
        with self.assertRaises((TypeError,ValueError)):
            OutcomeScope(PAPER.scope,"real")
        p=plan()
        for wrong in (DEMO,DECLINED,COUNTERFACTUAL):
            with self.assertRaises(ValueError):
                replay(wrong,[p],[observation(p)])
        for scope in (PAPER,DEMO,COUNTERFACTUAL):
            p=plan(scope=scope)
            self.assertEqual(replay(scope,[p],[observation(p)]).scope,scope)
            self.assertNotEqual(p.digest,plan(scope=DECLINED).digest)

    def test_f69_pending_outcomes_do_not_pollute_mature_sample(self):
        plans=[plan(n) for n in range(1,51)]
        pending=[observation(p,state=OutcomeState.PENDING,observed=T) for p in plans]
        report=replay(PAPER,plans,pending,now=HORIZON-timedelta(seconds=1))
        self.assertEqual((report.pending_count,report.labelled_count),(50,0))
        self.assertIsNone(report.total_net_aud)
        self.assertTrue(all(o.label is None and o.attribution is None for o in report.outcomes))
        with self.assertRaises(ValueError):
            replay(PAPER,plans,[observation(plans[0],observed=HORIZON-timedelta(seconds=1))])
        with self.assertRaises(ValueError):
            replay(PAPER,plans,[observation(plans[0])],now=HORIZON-timedelta(seconds=1))

    def test_declined_unfilled_and_unknown_not_labelled_zero(self):
        d=plan(scope=DECLINED)
        declined=observation(d,state=OutcomeState.DECLINED)
        report=replay(DECLINED,[d],[declined])
        self.assertEqual((report.labelled_count,report.unlabelled_terminal_count),(0,1))
        self.assertIsNone(report.total_net_aud)
        with self.assertRaises(ValueError):
            replay(DECLINED,[d],[observation(d)])
        for state,count in ((OutcomeState.UNFILLED,1),(OutcomeState.UNKNOWN,0)):
            p=plan()
            report=replay(PAPER,[p],[observation(p,state=state)])
            self.assertEqual(report.unlabelled_terminal_count,count)
            self.assertEqual(report.labelled_count,0)
            self.assertIsNone(report.total_net_aud)
        with self.assertRaises(ValueError):
            replace(declined,attribution=attribution())

    def test_signed_fees_funding_and_price_improvement_exact(self):
        values=attribution(gross="-0.0000000000000001",fees="-0.0000000000000002",
                           shortfall="-0.0000000000000003",funding="0.0000000000000004",net="0")
        p=plan()
        normal=replay(PAPER,[p],[observation(p,costs=values)])
        with localcontext() as ctx:
            ctx.prec=2
            low=replay(PAPER,[p],[observation(p,costs=values)])
        self.assertEqual(normal,low)
        self.assertEqual(normal.outcomes[0].label,OutcomeLabel.BREAKEVEN)
        loss=attribution(gross="-1",fees="1",shortfall="2",funding="-1",net="-3")
        self.assertEqual(replay(PAPER,[p],[observation(p,costs=loss)]).outcomes[0].label,OutcomeLabel.LOSS)
        for changes in ({"net_aud":D("4.01")},{"fee_evidence_digest":"1"*64},
                        {"funding_cost_aud":D("NaN")},{"gross_before_costs_aud":D("-0")},
                        {"shortfall_cost_aud":D("0.00000000000000001")},
                        {"fee_cost_aud":1}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(attribution(),**changes)

    def test_plan_observation_pins_conflicts_and_immutable_terminal(self):
        p=plan()
        a=observation(p,state=OutcomeState.PENDING,observed=T)
        b=observation(p,2)
        for plans,events in (([p,replace(p,model_digest="9"*64)],[a]),
                             ([p],[a,replace(a,evidence_digest="9"*64)]),
                             ([p],[b]),
                             ([p],[a,replace(b,event_id=a.event_id)]),
                             ([p],[a,replace(b,source_id=a.source_id)]),
                             ([p],[a,b,observation(p,3)]),
                             ([p],[replace(a,plan_digest="0"*64)]),
                             ([p],[replace(a,scope=DEMO)]),
                             ([p],[replace(a,outcome_id="unknown")])):
            with self.subTest(plans=plans,events=events),self.assertRaises(ValueError):
                replay(PAPER,plans,events)
        with self.assertRaises(ValueError):
            replay_outcomes(PAPER,(PinnedPlan(p,"0"*64),),(),now=T)
        with self.assertRaises(ValueError):
            replay_outcomes(PAPER,(PinnedPlan(p,p.digest),),(PinnedObservation(a,"0"*64),),now=T)
        same_proposal=replace(p,outcome_id="duplicate")
        with self.assertRaises(ValueError):
            replay(PAPER,[p,same_proposal],[])

    def test_chronology_and_explicit_identity(self):
        p=plan()
        for changes in ({"horizon_end":T},{"proposal_version":True},{"model_digest":"bad"},
                        {"scenario_id":""},{"decision_at":datetime(2026,1,1)}):
            with self.subTest(changes=changes), self.assertRaises((TypeError,ValueError)):
                replace(p,**changes)
        a=observation(p,state=OutcomeState.PENDING,observed=T+timedelta(seconds=2))
        b=observation(p,2,state=OutcomeState.PENDING,observed=T+timedelta(seconds=1))
        with self.assertRaises(ValueError):
            replay(PAPER,[p],[a,b])
        with self.assertRaises(ValueError):
            replay(PAPER,[p],[],now=T-timedelta(seconds=1))
        with self.assertRaises(ValueError):
            replay(PAPER,[p],[replace(a,observed_at=T-timedelta(seconds=1))])

    def test_lineage_and_separate_synthetic_scenarios(self):
        p=plan(scope=COUNTERFACTUAL)
        alternate=replace(p,outcome_id="scenario-alternate",scenario_id="no-trade")
        report=replay(COUNTERFACTUAL,[p,alternate],[observation(p)])
        self.assertEqual(report.labelled_count,1)
        self.assertEqual(report.pending_count,1)
        self.assertNotEqual(report.digest,replay(COUNTERFACTUAL,[p], [observation(p)]).digest)
        changed=replace(p,feature_digest="0"*64)
        self.assertNotEqual(p.digest,changed.digest)

    def test_counterfactual_alternatives_same_context_no_pooled_return(self):
        p=plan(scope=COUNTERFACTUAL)
        alternative=replace(p,outcome_id="alternative",scenario_id="alternate-venue")
        first=observation(p)
        second=observation(alternative,costs=attribution(gross="5",fees="1",shortfall="1",funding="0",net="3",receipt=alternative.digest))
        report=replay(COUNTERFACTUAL,[p,alternative],[first,second])
        self.assertIsNone(report.total_net_aud)
        self.assertEqual({row.scenario_id:row.net_aud for row in report.scenario_totals},
                         {"baseline":D(4),"alternate-venue":D(3)})
        self.assertFalse(report.calibration_ready)
        self.assertEqual(report.outcomes[0].horizon_end,HORIZON)
        self.assertEqual(report.outcomes[0].last_observed_at,HORIZON)
        for mismatched in (replace(alternative,horizon_end=HORIZON+timedelta(seconds=1)),
                           replace(alternative,feature_digest="9"*64)):
            with self.assertRaises(ValueError):
                replay(COUNTERFACTUAL,[p,mismatched],[])
        with self.assertRaises(ValueError):
            replay(COUNTERFACTUAL,[p,alternative],[first,replace(second,evidence_digest=first.evidence_digest)])
        with self.assertRaises(ValueError):
            replay(PAPER,[plan(),replace(plan(),outcome_id="second",proposal_version=2)],[])

    def test_renamed_proposal_or_decision_evidence_cannot_duplicate_sample(self):
        p=plan()
        cloned=replace(p,outcome_id="copied-outcome",proposal_id="copied-proposal")
        for alias in (cloned,replace(cloned,decision_digest="9"*64),
                      replace(cloned,proposal_digest="8"*64)):
            with self.subTest(alias=alias),self.assertRaises(ValueError):
                replay(PAPER,[p,alias],[observation(p),observation(alias)])
        original=plan(scope=COUNTERFACTUAL)
        alternate=replace(original,outcome_id="alternate",scenario_id="alternate")
        self.assertEqual(replay(COUNTERFACTUAL,[original,alternate],
                               [observation(original),observation(alternate)]).labelled_count,2)
        renamed=replace(alternate,proposal_id="aliased")
        with self.assertRaises(ValueError):
            replay(COUNTERFACTUAL,[original,renamed],[observation(original),observation(renamed)])

    def test_component_receipts_unique_but_shared_model_feature_policy_allowed(self):
        p,q=plan(1),plan(2)
        a,b=observation(p),observation(q)
        self.assertEqual((p.model_digest,p.feature_digest,p.policy_digest),
                         (q.model_digest,q.feature_digest,q.policy_digest))
        self.assertEqual(replay(PAPER,[p,q],[a,b]).total_net_aud,D(8))
        for duplicate in (replace(b,attribution=a.attribution),
                          replace(b,attribution=replace(b.attribution,
                                  fee_evidence_digest=a.attribution.gross_evidence_digest)),
                          replace(b,evidence_digest=a.attribution.net_evidence_digest),
                          replace(b,attribution=replace(b.attribution,
                                  net_evidence_digest=a.evidence_digest))):
            for order in ([a,duplicate],[duplicate,a]):
                with self.subTest(duplicate=duplicate),self.assertRaises(ValueError):
                    replay(PAPER,[p,q],order)
        self.assertEqual(replay(PAPER,[p,q],[a,b,a,b]).labelled_count,2)

    def test_terminal_evidence_flags_unknown_recovery_and_exact_bounds(self):
        p=plan()
        final=observation(p)
        for changes in ({"terminal_evidence_verified":False},{"attribution":None},
                        {"evidence_digest":final.attribution.fee_evidence_digest},
                        {"sequence":True},{"source_id":""},{"state":"real-filled"}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(final,**changes)
        unresolved=observation(p,state=OutcomeState.UNKNOWN,observed=T)
        recovered=observation(p,2)
        self.assertEqual(replay(PAPER,[p],[unresolved]).unknown_count,1)
        self.assertEqual(replay(PAPER,[p],[unresolved,recovered]).unknown_count,0)
        self.assertEqual(replay(PAPER,[p],[unresolved,recovered]).labelled_count,1)
        with self.assertRaises(ValueError):
            attribution(gross="1000000000001",fees="0",shortfall="0",funding="0",net="1000000000001")
        with self.assertRaises(ValueError):
            replace(p,horizon_end=T+timedelta(days=366))

    def test_seeded_exact_partition_aggregation_and_reordered_replay(self):
        import random
        rng=random.Random(20261228)
        plans=[plan(n) for n in range(1,201)]
        events=[]
        expected=[0]*5
        labels={OutcomeLabel.WIN:0,OutcomeLabel.LOSS:0,OutcomeLabel.BREAKEVEN:0}
        for p in plans:
            gross,fees,shortfall,funding=(rng.randint(-1000,1000) for _ in range(4))
            net=gross-fees-shortfall-funding
            cents=(gross,fees,shortfall,funding,net)
            for i,value in enumerate(cents):
                expected[i]+=value
            e=observation(p,costs=attribution(*(str(D(n)/100) for n in cents),receipt=p.digest))
            events.append(e)
            labels[OutcomeLabel.WIN if net>0 else OutcomeLabel.LOSS if net<0 else OutcomeLabel.BREAKEVEN]+=1
        ordered=replay(PAPER,plans,events)
        events.extend(events[::5])
        rng.shuffle(events)
        rng.shuffle(plans)
        self.assertEqual(replay(PAPER,plans,events),ordered)
        self.assertEqual(ordered.labelled_count,200)
        self.assertEqual(tuple(D(n)/100 for n in expected),(
            ordered.total_gross_before_costs_aud,ordered.total_fee_cost_aud,ordered.total_shortfall_cost_aud,
            ordered.total_funding_cost_aud,ordered.total_net_aud))
        self.assertEqual({label:sum(row.label is label for row in ordered.outcomes) for label in labels},labels)

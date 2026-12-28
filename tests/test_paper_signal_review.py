"""Synthetic signal review: genuine upstream fixture evidence, never authorization."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_signal_review import (
    CalibrationPreimage, ChallengeEvidence, ChallengeStatus, DepthPreimage,
    RulePreimage, SignalEvidence, SignalPolicy, SignalReason, SignalStatus,
    review_signal,
)
from tests import test_paper_opportunity_report as opp
from tests import test_professional_rules as rules
from tests import test_research_metrics as metrics
from tests import test_research_uncertainty as uncertainty
from tests import test_strategy_contract as strategy
from tests import test_research_depth_cost as depth
from tests import test_paper_orderbook as book

D = Decimal


def policy(**changes):
    p = SignalPolicy(1, opp.SCOPE, 60, 3600, 2, 1, 32, D("1"), D("10"))
    return replace(p, **changes)


def proof(report):
    dataset, experiment, split, outcomes, bootstrap = uncertainty.fixture()
    _, _, _, _, metric_plan = metrics.fixture((1,1,0,0),(1,1,0,0),(1,1,0,0))
    calibration = metrics.evaluate((dataset, experiment, split, outcomes, metric_plan))
    cal = CalibrationPreimage(dataset, experiment, split, outcomes, metric_plan, calibration, bootstrap)
    rule_inputs = RulePreimage(rules.REQUEST, rules.SNAPSHOT, rules.EXPOSURE, rules.INSTRUMENT,
                               rules.T, rules.SCENARIOS, rules.GAP, rules.PROBABILITY,
                               (rules.SNAPSHOT.sha256, rules.EXPOSURE.sha256,
                                rules.canonical_hash(rules.INSTRUMENT.to_dict()), rules.SCENARIOS.sha256,
                                rules.GAP.sha256, rules.PROBABILITY.sha256))
    depth_inputs = DepthPreimage(depth.PLAN, book.POLICY, 1, book.T0, (book.snapshot(), book.delta()))
    challenges = tuple(ChallengeEvidence(risk.risk_id, risk.evidence_sha256,
                        ChallengeStatus.REVIEWED_SYNTHETIC, "f"*64, report.cutoff)
                       for risk in report.contrarian_risks)
    return SignalEvidence(report.sha256, report.scope, rule_inputs, strategy.SPEC,
                          strategy.frame(), cal, depth_inputs, challenges)


def review(report, evidence, p=None, **changes):
    p = p or policy()
    values = dict(expected_scope=opp.SCOPE, expected_policy_sha256=p.sha256,
                  expected_report_sha256=report.sha256 if report else "a"*64,
                  expected_evidence_sha256=evidence.sha256 if evidence else None,
                  now=opp.CUTOFF)
    return review_signal(report,p,evidence,**(values|changes))


class PaperSignalReviewTests(unittest.TestCase):
    def test_genuine_report_remains_unqualified_and_exact_receipt_is_reproducible(self):
        report=opp.make_report()
        evidence=proof(report)
        result=review(report,evidence)
        self.assertEqual(result.status,SignalStatus.UNQUALIFIED)
        self.assertIn(SignalReason.RULES_UNQUALIFIED,result.reasons)
        self.assertIn(SignalReason.STALE_COMPONENT,result.reasons)
        self.assertIn(SignalReason.CROSS_EVIDENCE_SCOPE_MISMATCH,result.reasons)
        self.assertIn(SignalReason.PROBABILITY_BINDING_MISMATCH,result.reasons)
        self.assertEqual(result.unqualified_rules,report.missing_rules)
        self.assertEqual(result.failed_rules,report.failed_rules)
        self.assertFalse(result.actionable)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.recommended)
        self.assertEqual(result,review(report,evidence))
        self.assertEqual(result.sha256,review(report,evidence).sha256)

    def test_independent_report_policy_scope_and_evidence_pins_fail_closed(self):
        report=opp.make_report()
        evidence=proof(report)
        for changes, reason in (
            (dict(expected_report_sha256="0"*64),SignalReason.REPORT_PIN_MISMATCH),
            (dict(expected_policy_sha256="0"*64),SignalReason.POLICY_PIN_MISMATCH),
            (dict(expected_scope=Scope("other",Environment.PAPER)),SignalReason.SCOPE_MISMATCH),
            (dict(expected_evidence_sha256="0"*64),SignalReason.EVIDENCE_PIN_MISMATCH),
        ):
            result=review(report,evidence,**changes)
            self.assertEqual(result.status,SignalStatus.INVALID)
            self.assertIn(reason,result.reasons)
        self.assertIn(SignalReason.REPORT_MISSING,review(None,None).reasons)
        self.assertIn(SignalReason.EVIDENCE_MISSING,review(report,None).reasons)

    def test_changed_preimages_cannot_be_rebound_by_a_new_outer_pin(self):
        report=opp.make_report()
        evidence=proof(report)
        for changed, reason in (
            (replace(evidence,rule_inputs=replace(evidence.rule_inputs,expected_pins=(None,)*6)),
             SignalReason.RULE_PREIMAGE_MISMATCH),
            (replace(evidence,strategy_frame=None),SignalReason.STRATEGY_PREIMAGE_MISMATCH),
            (replace(evidence,calibration=replace(evidence.calibration,
                     receipt=replace(evidence.calibration.receipt,training_probability=D("0.9")))),
             SignalReason.CALIBRATION_PREIMAGE_MISMATCH),
            (replace(evidence,depth=replace(evidence.depth,events=())),
             SignalReason.DEPTH_PREIMAGE_MISMATCH),
        ):
            result=review(report,changed)
            self.assertIn(reason,result.reasons)
            self.assertFalse(result.actionable)

    def test_contrary_evidence_is_complete_bound_and_adverse_remains_visible(self):
        report=opp.make_report()
        evidence=proof(report)
        for changed, reason in (
            (replace(evidence,challenges=evidence.challenges[:1]),SignalReason.CHALLENGE_MISSING),
            (replace(evidence,challenges=(replace(evidence.challenges[0],risk_evidence_sha256="0"*64),
                                           evidence.challenges[1])),SignalReason.CHALLENGE_MISMATCH),
            (replace(evidence,challenges=(replace(evidence.challenges[0],status=ChallengeStatus.ADVERSE),
                                           evidence.challenges[1])),SignalReason.CHALLENGE_UNRESOLVED),
            (replace(evidence,challenges=(replace(evidence.challenges[0],observed_at=report.cutoff+timedelta(seconds=1)),
                                           evidence.challenges[1])),SignalReason.CHALLENGE_STALE),
        ):
            result=review(report,changed)
            self.assertIn(reason,result.reasons)
            self.assertNotEqual(result.sha256,review(report,evidence).sha256)
            self.assertFalse(result.recommended)

    def test_real_aligned_calibration_support_and_probability_threshold(self):
        # Shift only the synthetic test-generation clock, not any evaluator.
        # Calibration fully precedes the paper fixture's decision at T.
        from unittest.mock import patch
        from ai_quant.professional_rules import EvidenceStatus

        with patch.object(metrics,"T0",rules.T-timedelta(minutes=70)):
            data=uncertainty.fixture(train=(1,1,1,1),validation=(1,1,1,1),holdout=(1,1,1,1))
            dataset,experiment,split,outcomes,bootstrap=data
            _,_,_,_,metric_plan=metrics.fixture((1,1,1,1),(1,1,1,1),(1,1,1,1))
            cal=metrics.evaluate((dataset,experiment,split,outcomes,metric_plan))
            interval=uncertainty.evaluate(data)
        request=replace(rules.REQUEST,proposal=replace(rules.REQUEST.proposal,win_probability=D("1")))
        probability=replace(rules.PROBABILITY,proposal_sha256=request.proposal_sha256,
                            point_estimate=D("1"),lower_bound=D("1"),
                            calibration_sha256=cal.provenance_sha256)
        scenarios=replace(rules.SCENARIOS,proposal_sha256=request.proposal_sha256)
        gap=replace(rules.GAP,proposal_sha256=request.proposal_sha256)
        original=proof(opp.make_report())
        rule_inputs=replace(original.rule_inputs,request=request,probability=probability,
                            scenarios=scenarios,gap=gap,
                            expected_pins=(*original.rule_inputs.expected_pins[:3],
                                           scenarios.sha256,gap.sha256,probability.sha256))
        spec=replace(strategy.SPEC,dataset_sha256=dataset.sha256)
        frame=replace(strategy.frame(),dataset_sha256=dataset.sha256)
        strategy_receipt=strategy.evaluate(spec,evidence=frame)
        rule_report=rule_inputs.reproduce()
        cutoff=rules.T+timedelta(seconds=2)
        report=opp.make_report(rule_report=rule_report,strategy=strategy_receipt,
                               uncertainty=interval,cutoff=cutoff,
                               pins=opp.pins_for(rule_report=rule_report,strategy=strategy_receipt,
                                                 uncertainty=interval))
        evidence=replace(original,report_sha256=report.sha256,rule_inputs=rule_inputs,
                         strategy_spec=spec,strategy_frame=frame,
                         calibration=CalibrationPreimage(dataset,experiment,split,outcomes,
                                                         metric_plan,cal,bootstrap),
                         challenges=tuple(replace(row,observed_at=cutoff) for row in original.challenges))
        result=review(report,evidence,now=cutoff)
        self.assertNotIn(SignalReason.CALIBRATION_SUPPORT,result.reasons)
        self.assertNotIn(SignalReason.PROBABILITY_BINDING_MISMATCH,result.reasons)
        self.assertNotIn(SignalReason.PROBABILITY_UNQUALIFIED,result.reasons)
        self.assertNotIn(SignalReason.STALE_COMPONENT,result.reasons)
        self.assertIn(SignalReason.CROSS_EVIDENCE_SCOPE_MISMATCH,result.reasons)
        self.assertIn(SignalReason.RULES_UNQUALIFIED,result.reasons)
        self.assertFalse(result.recommended)
        # Unknown model evidence and a bound below mandate remain blocked,
        # despite exact reproducible calibration and interval preimages.
        for altered in (replace(probability,status=EvidenceStatus.UNKNOWN),
                        replace(probability,lower_bound=D("0.1"))):
            inputs=replace(rule_inputs,probability=altered,
                           expected_pins=(*rule_inputs.expected_pins[:-1],altered.sha256))
            rr=inputs.reproduce()
            changed=opp.make_report(rule_report=rr,strategy=strategy_receipt,
                                    uncertainty=interval,cutoff=cutoff,
                                    pins=opp.pins_for(rule_report=rr,strategy=strategy_receipt,
                                                      uncertainty=interval))
            changed_evidence=replace(evidence,report_sha256=changed.sha256,rule_inputs=inputs)
            self.assertIn(SignalReason.PROBABILITY_UNQUALIFIED,
                          review(changed,changed_evidence,now=cutoff).reasons)

    def test_policy_limits_missing_probability_and_explicit_negative_rules(self):
        report=opp.make_report()
        evidence=proof(report)
        result=review(report,evidence,policy(min_filled=20,max_brier_score=D("0"),
                                             max_calibration_age_seconds=1))
        self.assertIn(SignalReason.CALIBRATION_SUPPORT,result.reasons)
        self.assertIn(SignalReason.CALIBRATION_ERROR_LIMIT,result.reasons)
        self.assertIn(SignalReason.STALE_COMPONENT,result.reasons)
        inputs=replace(evidence.rule_inputs,probability=None,
                       expected_pins=(*evidence.rule_inputs.expected_pins[:-1],None))
        rr=inputs.reproduce()
        changed=opp.make_report(rule_report=rr,pins=opp.pins_for(rule_report=rr))
        result=review(changed,replace(evidence,report_sha256=changed.sha256,rule_inputs=inputs))
        self.assertIn(SignalReason.PROBABILITY_UNQUALIFIED,result.reasons)
        scenarios=replace(rules.SCENARIOS,scenarios=(
            rules.OutcomeScenario(rules.OutcomeKind.WIN,D("0.9"),D("1"),D("0"),D("0.1")),
            rules.OutcomeScenario(rules.OutcomeKind.LOSS,D("0.1"),D("0"),D("20"),D("0.1")),
            rules.OutcomeScenario(rules.OutcomeKind.NO_FILL,D("0"),D("0"),D("0"),D("0")),
        ))
        inputs=replace(evidence.rule_inputs,scenarios=scenarios,
                       expected_pins=(*evidence.rule_inputs.expected_pins[:3],scenarios.sha256,
                                      *evidence.rule_inputs.expected_pins[4:]))
        rr=inputs.reproduce()
        changed=opp.make_report(rule_report=rr,pins=opp.pins_for(rule_report=rr))
        result=review(changed,replace(evidence,report_sha256=changed.sha256,rule_inputs=inputs))
        self.assertEqual(result.status,SignalStatus.REJECTED)
        self.assertIn(SignalReason.EXPECTANCY_UNQUALIFIED,result.reasons)
        self.assertIn(SignalReason.RULES_FAILED,result.reasons)

    def test_typed_and_bounded_preimage_contracts(self):
        report=opp.make_report()
        evidence=proof(report)
        for changes in (
            dict(version=True),dict(scope=Scope("fixture",Environment.HISTORICAL)),
            dict(max_report_age_seconds=61),dict(max_brier_score=D("1.01")),
        ):
            with self.assertRaises(ValueError):
                policy(**changes)
        for changes in (dict(request=None),dict(snapshot="snapshot"),dict(expected_pins=()),
                        dict(expected_pins=("invalid",)*6)):
            with self.assertRaises((ValueError,TypeError)):
                replace(evidence.rule_inputs,**changes)
        # Explicitly missing observation time is preserved, not supplied from a clock.
        self.assertIsNone(replace(evidence.rule_inputs,instrument_observed_at=None).instrument_observed_at)
        with self.assertRaises(TypeError):
            replace(evidence.calibration,metric_plan=None)
        rows=evidence.calibration.outcomes.records
        oversized=replace(evidence.calibration.outcomes,records=tuple(
            replace(rows[0],sample_id=f"sample-{i}") for i in range(2049)))
        with self.assertRaisesRegex(ValueError,"bounded fixture size"):
            replace(evidence.calibration,outcomes=oversized)
        for changes in (dict(policy=None),dict(events=[]),dict(events=(book.snapshot(),)*129)):
            with self.assertRaises((ValueError,TypeError)):
                replace(evidence.depth,**changes)
        for changes in (dict(risk_id="bad id"),dict(status="reviewed")):
            with self.assertRaises((ValueError,TypeError)):
                replace(evidence.challenges[0],**changes)
        for changes in (
            dict(scope=Scope("fixture",Environment.DEMO)),dict(calibration=None),
            dict(strategy_frame="frame"),dict(challenges=[]),
            dict(challenges=(evidence.challenges[0],)*2),
        ):
            with self.assertRaises((ValueError,TypeError)):
                replace(evidence,**changes)
        for bad_report,bad_policy,bad_evidence in ((report,None,evidence),(None,policy(),3),(3,policy(),evidence)):
            with self.assertRaises(TypeError):
                review_signal(bad_report,bad_policy,bad_evidence,expected_scope=opp.SCOPE,
                    expected_policy_sha256="a"*64,expected_report_sha256="a"*64,
                    expected_evidence_sha256=None,now=opp.CUTOFF)

    def test_actual_abstaining_strategy_and_depth_and_changed_bootstrap(self):
        from ai_quant.strategy_contract import evaluate_strategy

        report=opp.make_report()
        evidence=proof(report)
        absent=evaluate_strategy(strategy.SPEC,None,expected_spec_sha256=strategy.SPEC.sha256,
                                 expected_frame_sha256=None,decision_at=rules.T)
        empty=replace(evidence.depth,events=())
        depth_receipt=empty.reproduce(book.T0)
        changed=opp.make_report(strategy=absent,depth=depth_receipt,
                                pins=opp.pins_for(strategy=absent,depth=depth_receipt))
        changed_evidence=replace(evidence,report_sha256=changed.sha256,strategy_frame=None,depth=empty)
        result=review(changed,changed_evidence)
        self.assertIn(SignalReason.STRATEGY_UNQUALIFIED,result.reasons)
        self.assertIn(SignalReason.DEPTH_UNQUALIFIED,result.reasons)
        self.assertNotIn(SignalReason.STRATEGY_PREIMAGE_MISMATCH,result.reasons)
        self.assertNotIn(SignalReason.DEPTH_PREIMAGE_MISMATCH,result.reasons)
        changed=replace(evidence,calibration=replace(evidence.calibration,
                        bootstrap_plan=replace(evidence.calibration.bootstrap_plan,seed=74)))
        self.assertIn(SignalReason.UNCERTAINTY_PREIMAGE_MISMATCH,review(report,changed).reasons)
        wrong_plan=replace(evidence.calibration.metric_plan,outcomes_sha256="0"*64)
        changed=replace(evidence,calibration=replace(evidence.calibration,metric_plan=wrong_plan))
        self.assertIn(SignalReason.CALIBRATION_PREIMAGE_MISMATCH,review(report,changed).reasons)

    def test_replayed_calibration_rejects_equal_but_differently_typed_fields(self):
        report=opp.make_report()
        evidence=proof(report)
        cal=evidence.calibration.receipt
        bin0=cal.validation.reliability_bins[0]
        variants=(
            replace(cal,training=replace(cal.training,filled=D("4"))),
            replace(cal,training=replace(cal.training,no_fill=False)),
            replace(cal,training_probability=str(cal.training_probability)),
            replace(cal,training_probability=D("0.5")),
            replace(cal,validation=replace(cal.validation,reliability_bins=(
                replace(bin0,supported=int(bin0.supported)),*cal.validation.reliability_bins[1:]))),
            replace(cal,split_status=cal.split_status.value),
            replace(cal,evaluated_at=cal.evaluated_at.replace(fold=1)),
        )
        for malformed in variants:
            altered=replace(evidence,calibration=replace(evidence.calibration,receipt=malformed))
            with self.subTest(malformed=malformed):
                result=review(report,altered)
                self.assertEqual(result.status,SignalStatus.INVALID)
                self.assertIn(SignalReason.CALIBRATION_PREIMAGE_MISMATCH,result.reasons)
                self.assertFalse(result.actionable)
        # A Decimal/string alias has the same legacy wire representation;
        # an unchanged caller pin is no substitute for typed reconstruction.
        alias=replace(evidence,calibration=replace(evidence.calibration,receipt=variants[2]))
        self.assertEqual(alias.sha256,evidence.sha256)
        self.assertIn(SignalReason.CALIBRATION_PREIMAGE_MISMATCH,
                      review(report,alias,expected_evidence_sha256=evidence.sha256).reasons)

    def test_replayed_split_requires_exact_typed_seed(self):
        report=opp.make_report()
        evidence=proof(report)
        split=evidence.calibration.split
        altered=replace(evidence,calibration=replace(evidence.calibration,
                        split=replace(split,seed=D(split.seed))))
        self.assertEqual(split,altered.calibration.split)
        result=review(report,altered)
        self.assertEqual(result.status,SignalStatus.INVALID)
        self.assertIn(SignalReason.CALIBRATION_PREIMAGE_MISMATCH,result.reasons)

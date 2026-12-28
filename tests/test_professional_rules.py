"""Exact synthetic professional-rule fixture checks, not release qualification."""

from dataclasses import FrozenInstanceError, replace
from datetime import timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import unittest
import json
from hashlib import sha256

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.paper_valuation import InstrumentForm
from ai_quant.professional_rules import (
    EvidenceStatus, GapEvidence, OutcomeKind, OutcomeScenario, PaperRuleRequest,
    ProbabilityEvidence, RuleApplicability, RuleId, RuleMetric, RuleReport, RuleStatus, ScenarioEvidence,
    RULEBOOK, RULEBOOK_SHA256, evaluate_professional_rules, verify_rule_report,
)
from tests.test_paper_exposure import fixture, pending, proposal, MANDATE, SCOPE, T


D = Decimal
CANDIDATE = proposal(entry="20", stop="19", cost="1")
SNAPSHOT, EXPOSURE, _ = fixture(candidate=CANDIDATE)
INSTRUMENT = SpotInstrument("fixture-venue", "BTC", "AUD", 2, 8, D("0.01"),
                            D("0.00000001"), D("0.00000001"), D("100"), D("5"))
REQUEST = PaperRuleRequest(1, SCOPE, MANDATE, CANDIDATE, InstrumentForm.LINEAR_SPOT,
                           "fixture-venue", "candidate-1", T)
SCENARIOS = ScenarioEvidence(
    1, SCOPE, REQUEST.proposal_sha256, T, "a" * 64, EvidenceStatus.VERIFIED,
    (
        OutcomeScenario(OutcomeKind.WIN, D("0.7"), D("30"), D("0"), D("1")),
        OutcomeScenario(OutcomeKind.LOSS, D("0.2"), D("0"), D("9"), D("1")),
        OutcomeScenario(OutcomeKind.NO_FILL, D("0.1"), D("0"), D("0"), D("0.5")),
    ),
)
GAP = GapEvidence(1, SCOPE, REQUEST.proposal_sha256, T, "b" * 64,
                  EvidenceStatus.VERIFIED, D("10"), D("2"))
PROBABILITY = ProbabilityEvidence(
    1, SCOPE, REQUEST.proposal_sha256, T, "c" * 64, EvidenceStatus.VERIFIED,
    D("0.8"), D("0.75"), "d" * 64, "e" * 64,
)


def evaluate(request=REQUEST, **overrides):
    values = dict(
        snapshot_evidence=SNAPSHOT, expected_snapshot_digest=SNAPSHOT.sha256,
        exposure_evidence=EXPOSURE, expected_exposure_digest=EXPOSURE.sha256,
        instrument=INSTRUMENT, instrument_observed_at=T,
        expected_instrument_digest=canonical_hash(INSTRUMENT.to_dict()),
        scenarios=SCENARIOS, expected_scenarios_digest=SCENARIOS.sha256,
        gap=GAP, expected_gap_digest=GAP.sha256,
        probability=PROBABILITY, expected_probability_digest=PROBABILITY.sha256,
    )
    values.update(overrides)
    return evaluate_professional_rules(request, **values)


def metrics(receipt):
    return {metric.name: metric.value for metric in receipt.metrics}


class RuleTests(unittest.TestCase):
    def test_exact_ordered_catalog_and_fail_closed_report(self):
        report = evaluate()
        expected = tuple(f"PR{i:02d}" for i in range(1, 41))
        self.assertEqual(tuple(rule.rule_id.value for rule in RULEBOOK), expected)
        self.assertEqual(tuple(receipt.rule_id.value for receipt in report.receipts), expected)
        self.assertEqual(report.rulebook_sha256, RULEBOOK_SHA256)
        self.assertFalse(report.hard_rules_pass)
        self.assertFalse(report.actionable)
        self.assertEqual(report.receipt(RuleId.PR40).status, RuleStatus.PASS)
        for rule in (RuleId.PR17, RuleId.PR34, RuleId.PR36, RuleId.PR39):
            self.assertEqual(report.receipt(rule).status, RuleStatus.UNQUALIFIED)
        for rule in (RuleId.PR25, RuleId.PR26, RuleId.PR27, RuleId.PR30):
            receipt = report.receipt(rule)
            self.assertEqual(receipt.status, RuleStatus.NOT_APPLICABLE)
            self.assertEqual(receipt.applicability, RuleApplicability.NOT_APPLICABLE)
            self.assertTrue(receipt.explanation)
        with self.assertRaises(FrozenInstanceError):
            report.rulebook_sha256 = "f" * 64

    def test_exact_financial_oracles_and_partial_rules_remain_unqualified(self):
        report = evaluate()
        for rule in (RuleId.PR02, RuleId.PR03, RuleId.PR04, RuleId.PR12,
                     RuleId.PR13, RuleId.PR16):
            self.assertEqual(report.receipt(rule).status, RuleStatus.PASS)
        self.assertEqual(metrics(report.receipt(RuleId.PR02))["authorized_equity_aud"], Fraction(1000))
        self.assertEqual(metrics(report.receipt(RuleId.PR03))["planned_loss_aud"], Fraction(2))
        self.assertEqual(metrics(report.receipt(RuleId.PR03))["gap_loss_aud"], Fraction(12))
        self.assertEqual(metrics(report.receipt(RuleId.PR04))["linked_notional_aud"], Fraction(20))
        self.assertEqual(metrics(report.receipt(RuleId.PR12))["minimum_net_reward_aud"], Fraction(29))
        self.assertEqual(metrics(report.receipt(RuleId.PR12))["maximum_net_loss_aud"], Fraction(10))
        self.assertEqual(metrics(report.receipt(RuleId.PR13))["expected_net_aud"], Fraction(73, 4))
        self.assertEqual(metrics(report.receipt(RuleId.PR33))["lower_bound"], Fraction(3, 4))
        self.assertEqual(report.receipt(RuleId.PR33).status, RuleStatus.UNQUALIFIED)
        for rule in (RuleId.PR01, RuleId.PR05, RuleId.PR07, RuleId.PR24, RuleId.PR28):
            self.assertEqual(report.receipt(rule).status, RuleStatus.UNQUALIFIED)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(evaluate(), report)

    def test_high_win_rate_negative_expectancy_fails(self):
        scenarios = replace(SCENARIOS, scenarios=(
            OutcomeScenario(OutcomeKind.WIN, D("0.9"), D("1"), D("0"), D("0.1")),
            OutcomeScenario(OutcomeKind.LOSS, D("0.1"), D("0"), D("20"), D("0.1")),
            OutcomeScenario(OutcomeKind.NO_FILL, D("0"), D("0"), D("0"), D("0")),
        ))
        report = evaluate(scenarios=scenarios, expected_scenarios_digest=scenarios.sha256)
        self.assertEqual(report.receipt(RuleId.PR13).status, RuleStatus.FAIL)
        self.assertEqual(metrics(report.receipt(RuleId.PR13))["expected_net_aud"], Fraction(-6, 5))
        self.assertEqual(report.receipt(RuleId.PR12).status, RuleStatus.FAIL)

    def test_probability_lower_bound_fails_even_when_point_passes(self):
        probability = replace(PROBABILITY, lower_bound=D("0.69"))
        report = evaluate(probability=probability, expected_probability_digest=probability.sha256)
        self.assertEqual(report.receipt(RuleId.PR33).status, RuleStatus.FAIL)
        self.assertEqual(metrics(report.receipt(RuleId.PR33))["lower_bound"], Fraction(69, 100))

    def test_linked_split_exposure_fails_and_tighter_mandate_is_enforced(self):
        candidate = proposal(entry="60", stop="59")
        snap, exposure, _ = fixture((pending("a", "BTC/AUD", "other", venue="other-venue"),),
                                    candidate=candidate)
        request = replace(REQUEST, proposal=candidate)
        report = evaluate(request, snapshot_evidence=snap, exposure_evidence=exposure,
                          expected_snapshot_digest=snap.sha256, expected_exposure_digest=exposure.sha256,
                          scenarios=None, expected_scenarios_digest=None,
                          probability=None, expected_probability_digest=None, gap=None,
                          expected_gap_digest=None)
        self.assertEqual(report.receipt(RuleId.PR04).status, RuleStatus.FAIL)
        self.assertEqual(metrics(report.receipt(RuleId.PR04))["linked_notional_aud"], Fraction(120))
        report = evaluate(replace(REQUEST, mandate=replace(MANDATE, max_loss_pct=D("0.1"))))
        self.assertEqual(report.receipt(RuleId.PR03).status, RuleStatus.FAIL)

    def test_missing_unknown_and_tampered_independent_evidence_deny(self):
        for changes, rule, status in (
            (dict(snapshot_evidence=None, expected_snapshot_digest=None), RuleId.PR02,
             RuleStatus.UNQUALIFIED),
            (dict(expected_snapshot_digest="f" * 64), RuleId.PR02, RuleStatus.FAIL),
            (dict(exposure_evidence=None, expected_exposure_digest=None), RuleId.PR04,
             RuleStatus.UNQUALIFIED),
            (dict(expected_exposure_digest="f" * 64), RuleId.PR04, RuleStatus.FAIL),
            (dict(expected_instrument_digest="f" * 64), RuleId.PR05, RuleStatus.FAIL),
            (dict(expected_scenarios_digest="f" * 64), RuleId.PR13, RuleStatus.FAIL),
            (dict(expected_gap_digest="f" * 64), RuleId.PR03, RuleStatus.FAIL),
            (dict(expected_probability_digest="f" * 64), RuleId.PR33, RuleStatus.FAIL),
        ):
            with self.subTest(changes=changes):
                report = evaluate(**changes)
                self.assertEqual(len(report.receipts), 40)
                self.assertEqual(report.receipt(rule).status, status)
                self.assertFalse(report.hard_rules_pass)
        unknown = replace(SCENARIOS, status=EvidenceStatus.UNKNOWN)
        report = evaluate(scenarios=unknown, expected_scenarios_digest=unknown.sha256)
        self.assertEqual(report.receipt(RuleId.PR13).status, RuleStatus.UNQUALIFIED)

    def test_staleness_and_unsupported_derivatives_are_not_waived(self):
        stale = evaluate(replace(REQUEST, checked_at=T + timedelta(seconds=60)))
        self.assertEqual(stale.receipt(RuleId.PR16).status, RuleStatus.FAIL)
        for form in (InstrumentForm.INVERSE, InstrumentForm.QUANTO,
                     InstrumentForm.LINEAR_DERIVATIVE):
            report = evaluate(replace(REQUEST, form=form))
            for rule in (RuleId.PR24, RuleId.PR25, RuleId.PR26, RuleId.PR27, RuleId.PR30):
                self.assertEqual(report.receipt(rule).status, RuleStatus.FAIL)
            self.assertFalse(report.actionable)
            self.assertEqual(report.receipt(RuleId.PR13).status, RuleStatus.FAIL)

    def test_actual_lot_minimum_and_probability_threshold_vetoes(self):
        candidate = replace(CANDIDATE, quantity=D("1.5"), win_probability=D("0.69"))
        request = replace(REQUEST, proposal=candidate)
        instrument = replace(INSTRUMENT, quantity_precision=0, lot_size=D("1"),
                             min_quantity=D("1"))
        report = evaluate(request, instrument=instrument,
                          expected_instrument_digest=canonical_hash(instrument.to_dict()),
                          scenarios=None, expected_scenarios_digest=None,
                          gap=None, expected_gap_digest=None,
                          probability=None, expected_probability_digest=None)
        self.assertEqual(report.receipt(RuleId.PR05).status, RuleStatus.FAIL)
        self.assertEqual(report.receipt(RuleId.PR24).status, RuleStatus.FAIL)
        self.assertEqual(report.receipt(RuleId.PR33).status, RuleStatus.FAIL)

    def test_revoked_gap_and_invalid_adverse_scenario_cannot_pass(self):
        for gap in (replace(GAP, status=EvidenceStatus.REVOKED),
                    replace(GAP, adverse_fill_price_aud=D("19.5")),
                    replace(GAP, costs_aud=D("0.5"))):
            report = evaluate(gap=gap, expected_gap_digest=gap.sha256)
            self.assertEqual(report.receipt(RuleId.PR03).status, RuleStatus.FAIL)

    def test_independent_rulebook_hash_oracle(self):
        body = {
            "version": "paper-professional-v1",
            "rules": [{"id": row.rule_id.value, "title": row.title, "hard": True,
                       "fixture_pass_supported": row.rule_id in {
                           RuleId.PR02, RuleId.PR03, RuleId.PR04, RuleId.PR12, RuleId.PR13,
                           RuleId.PR16, RuleId.PR40},
                       "spot_not_applicable": row.rule_id in {
                           RuleId.PR25, RuleId.PR26, RuleId.PR27, RuleId.PR30}}
                      for row in RULEBOOK],
            "policy": {"notional_pct_max": "10", "loss_pct_max": "1",
                       "aggregate_loss_pct_max": "3", "correlation_loss_pct_max": "2",
                       "reward_risk_min": "2", "freshness_seconds": 60,
                       "disposition": "research_only"},
        }
        self.assertEqual(RULEBOOK_SHA256, sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest())

    def test_report_pins_and_structural_aggregation_reject_tampering(self):
        report = evaluate()
        self.assertTrue(verify_rule_report(report, expected_report_digest=report.sha256,
                                           expected_context_digest=report.context_sha256))
        rows = list(report.receipts)
        rows[1] = replace(rows[1], status=RuleStatus.FAIL)
        tampered = replace(report, receipts=tuple(rows))
        self.assertFalse(verify_rule_report(tampered, expected_report_digest=report.sha256,
                                            expected_context_digest=report.context_sha256))
        self.assertFalse(verify_rule_report(report, expected_report_digest=report.sha256,
                                            expected_context_digest="f" * 64))
        with self.assertRaises(ValueError):
            replace(report, receipts=report.receipts[:-1])
        with self.assertRaises(ValueError):
            replace(report, receipts=(report.receipts[0],) + report.receipts[:-1])
        rows = list(report.receipts)
        rows[33] = replace(rows[33], status=RuleStatus.PASS)
        with self.assertRaises(ValueError):
            replace(report, receipts=tuple(rows))

    def test_malformed_probability_and_outcome_evidence_reject(self):
        for obj, changes in (
            (SCENARIOS, dict(scenarios=SCENARIOS.scenarios[:-1])),
            (SCENARIOS, dict(scenarios=(replace(SCENARIOS.scenarios[0], probability=D("0.6")),
                                       *SCENARIOS.scenarios[1:]))),
            (SCENARIOS.scenarios[0], dict(probability=0.7)),
            (SCENARIOS.scenarios[0], dict(transaction_cost_aud=D("31"))),
            (SCENARIOS.scenarios[2], dict(gross_profit_aud=D("1"))),
            (PROBABILITY, dict(lower_bound=D("0.81"))),
            (PROBABILITY, dict(point_estimate=D("1.01"))),
            (GAP, dict(observed_at=T.replace(tzinfo=None))),
        ):
            with self.subTest(obj=obj, changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(obj, **changes)


class IndependentEvidenceRegressionTests(unittest.TestCase):
    def test_recomputed_digest_does_not_cure_unreconciled_balance_or_unknown_liability(self):
        for snapshot in (
            replace(SNAPSHOT, unknown_liabilities=True),
            replace(SNAPSHOT, balance=replace(SNAPSHOT.balance, opening_cash_aud=D("1001"))),
        ):
            exposure = replace(EXPOSURE, snapshot_sha256=snapshot.sha256)
            report = evaluate(snapshot_evidence=snapshot, expected_snapshot_digest=snapshot.sha256,
                              exposure_evidence=exposure, expected_exposure_digest=exposure.sha256)
            for rule in (RuleId.PR01, RuleId.PR02, RuleId.PR03, RuleId.PR04, RuleId.PR05):
                self.assertEqual(report.receipt(rule).status, RuleStatus.FAIL)
            self.assertFalse(report.actionable)

    def test_recomputed_exposure_digest_cannot_cure_unknown_correlations(self):
        for exposure in (
            replace(EXPOSURE, correlations=()),
            replace(EXPOSURE, correlations=(replace(EXPOSURE.correlations[0], verified=False),)),
        ):
            report = evaluate(exposure_evidence=exposure, expected_exposure_digest=exposure.sha256)
            self.assertEqual(report.receipt(RuleId.PR04).status, RuleStatus.FAIL)
            self.assertEqual(report.receipt(RuleId.PR07).status, RuleStatus.FAIL)
            self.assertEqual(report.receipt(RuleId.PR28).status, RuleStatus.FAIL)
            self.assertFalse(report.hard_rules_pass)

    def test_instrument_timestamp_omission_and_rehashed_wrong_market(self):
        absent = evaluate(instrument_observed_at=None)
        self.assertEqual(absent.receipt(RuleId.PR16).status, RuleStatus.UNQUALIFIED)
        self.assertEqual(absent.receipt(RuleId.PR05).status, RuleStatus.UNQUALIFIED)
        for instrument in (replace(INSTRUMENT, venue="other-venue"),
                           replace(INSTRUMENT, base="ETH")):
            report = evaluate(instrument=instrument,
                              expected_instrument_digest=canonical_hash(instrument.to_dict()))
            for rule in (RuleId.PR05, RuleId.PR16, RuleId.PR24):
                self.assertEqual(report.receipt(rule).status, RuleStatus.FAIL)

    def test_allocation_includes_cost_even_when_principal_fits(self):
        request = replace(REQUEST, mandate=replace(MANDATE, capital_aud=D("20")))
        report = evaluate(request)
        self.assertEqual(metrics(report.receipt(RuleId.PR02))["authorized_equity_aud"], Fraction(20))
        self.assertEqual(report.receipt(RuleId.PR02).status, RuleStatus.FAIL)
        self.assertEqual(report.receipt(RuleId.PR01).status, RuleStatus.FAIL)
        self.assertFalse(report.hard_rules_pass)

    def test_rehashed_independent_evidence_scope_and_time_mismatch_denied(self):
        for scenario in (
            replace(SCENARIOS, scope=Scope("other", Environment.PAPER)),
            replace(SCENARIOS, proposal_sha256="f" * 64),
            replace(SCENARIOS, observed_at=T + timedelta(seconds=1)),
            replace(SCENARIOS, observed_at=T - timedelta(seconds=61)),
        ):
            report = evaluate(scenarios=scenario, expected_scenarios_digest=scenario.sha256)
            self.assertEqual(report.receipt(RuleId.PR12).status, RuleStatus.FAIL)
            self.assertEqual(report.receipt(RuleId.PR13).status, RuleStatus.FAIL)
        unpinned = evaluate(expected_scenarios_digest=None)
        self.assertEqual(unpinned.receipt(RuleId.PR13).status, RuleStatus.UNQUALIFIED)

    def test_no_loss_scenario_cannot_certify_reward_risk(self):
        scenario = replace(SCENARIOS, scenarios=(
            SCENARIOS.scenarios[0],
            OutcomeScenario(OutcomeKind.LOSS, D("0.2"), D("0"), D("0"), D("0")),
            OutcomeScenario(OutcomeKind.NO_FILL, D("0.1"), D("0"), D("0"), D("0")),
        ))
        report = evaluate(scenarios=scenario, expected_scenarios_digest=scenario.sha256)
        self.assertEqual(report.receipt(RuleId.PR13).status, RuleStatus.PASS)
        self.assertEqual(report.receipt(RuleId.PR12).status, RuleStatus.UNQUALIFIED)
        self.assertFalse(report.hard_rules_pass)

    def test_report_cannot_relax_hardness_or_manufacture_applicability(self):
        report = evaluate()
        for overrides in (
            {"rulebook_version": "other"}, {"rulebook_sha256": "f" * 64},
            {"form": "linear_spot"}, {"context_sha256": "f" * 64},
        ):
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                replace(report, **overrides)
        for rule, overrides in (
            (RuleId.PR01, {"hard": False}),
            (RuleId.PR06, {"status": RuleStatus.NOT_APPLICABLE,
                          "applicability": RuleApplicability.NOT_APPLICABLE}),
            (RuleId.PR02, {"applicability": RuleApplicability.UNKNOWN}),
            (RuleId.PR02, {"applicability": RuleApplicability.NOT_APPLICABLE}),
            (RuleId.PR25, {"applicability": RuleApplicability.APPLICABLE}),
            (RuleId.PR34, {"status": RuleStatus.PASS}),
        ):
            rows = list(report.receipts)
            index = int(rule.value[2:]) - 1
            rows[index] = replace(rows[index], **overrides)
            with self.subTest(rule=rule, overrides=overrides), self.assertRaises(ValueError):
                replace(report, receipts=tuple(rows))
        with self.assertRaises(ValueError):
            replace(report, form=InstrumentForm.INVERSE)

    def test_untyped_or_malformed_independent_receipts_cannot_claim_pass(self):
        report = evaluate()
        receipt = report.receipt(RuleId.PR02)
        for overrides in (
            {"status": "PASS"}, {"hard": 1}, {"explanation": ""},
            {"evidence_sha256": ()}, {"evidence_sha256": ("a" * 64, "a" * 64)},
            {"evidence_sha256": ("invalid",)}, {"metrics": (object(),)},
            {"metrics": receipt.metrics * 2},
        ):
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                replace(receipt, **overrides)
        with self.assertRaises(TypeError):
            RuleMetric("capital", 1.0)
        with self.assertRaises(TypeError):
            verify_rule_report(object(), expected_report_digest=report.sha256,
                               expected_context_digest=report.context_sha256)

    def test_malformed_evidence_and_request_metadata_reject_before_evaluation(self):
        for record, changes in (
            (REQUEST, {"schema_version": True}), (REQUEST, {"scope": None}),
            (REQUEST, {"mandate": object()}), (REQUEST, {"venue": ""}),
            (SCENARIOS, {"status": "verified"}), (SCENARIOS, {"evidence_sha256": "bogus"}),
            (SCENARIOS.scenarios[0], {"kind": "win"}),
            (SCENARIOS.scenarios[0], {"probability": D("1.1")}),
            (SCENARIOS.scenarios[0], {"gross_loss_aud": D("1")}),
            (SCENARIOS.scenarios[1], {"gross_profit_aud": D("10"), "gross_loss_aud": D("0")}),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(record, **changes)
        for kwargs in ({"snapshot_evidence": object()}, {"probability": "verified"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(TypeError):
                evaluate(**kwargs)
        with self.assertRaises(TypeError):
            evaluate_professional_rules(object())


class ReportContextTests(unittest.TestCase):
    def test_report_explicit_scope_and_checked_time_match_validated_request(self):
        report = evaluate()
        self.assertEqual(report.schema_version, 1)
        self.assertEqual(report.scope, REQUEST.scope)
        self.assertEqual(report.checked_at, REQUEST.checked_at)
        self.assertIs(report.checked_at.tzinfo, timezone.utc)
        later = evaluate(replace(REQUEST, checked_at=T + timedelta(seconds=1)))
        self.assertEqual(later.checked_at, T + timedelta(seconds=1))
        self.assertNotEqual(later.sha256, report.sha256)
        denied_scope = Scope("other", Environment.DEMO)
        denied = evaluate(replace(REQUEST, scope=denied_scope))
        self.assertEqual(denied.scope, denied_scope)
        self.assertFalse(denied.hard_rules_pass)
        self.assertFalse(denied.actionable)
        self.assertEqual(denied.receipt(RuleId.PR24).status, RuleStatus.FAIL)

    def test_scope_time_and_report_schema_are_strictly_required(self):
        report = evaluate()
        for changes in (
            {"scope": None}, {"scope": "paper"}, {"checked_at": None},
            {"checked_at": T.replace(tzinfo=None)},
            {"checked_at": T.astimezone(timezone(timedelta(hours=1)))},
            {"schema_version": True}, {"schema_version": 2},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                replace(report, **changes)
        with self.assertRaises(TypeError):
            RuleReport(report.rulebook_version, report.rulebook_sha256, report.context_sha256,
                       report.form, report.receipts)

    def test_independent_report_digest_binds_scope_and_checked_time_without_changing_catalog(self):
        report = evaluate()
        legacy = {
            "version": report.rulebook_version, "rulebook_sha256": report.rulebook_sha256,
            "context_sha256": report.context_sha256, "form": report.form.value,
            "receipts": [row.to_dict() for row in report.receipts], "disposition": "research_only",
        }
        body = dict(legacy, schema_version=1, kind="professional_rule_report",
                    scope={"sleeve": SCOPE.sleeve, "environment": "paper"},
                    checked_at=T.isoformat(timespec="microseconds").replace("+00:00", "Z"))
        oracle = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(report.sha256, oracle)
        self.assertEqual(report.rulebook_sha256,
                         "3155ec678f5331bbec6165e0b4434dac4989d98cdcd0ca087bb6a27993f78978")
        self.assertFalse(verify_rule_report(report, expected_report_digest=canonical_hash(legacy),
                                            expected_context_digest=report.context_sha256))
        for changes in ({"scope": Scope("other", Environment.PAPER)},
                        {"checked_at": T + timedelta(seconds=1)}):
            altered = replace(report, **changes)
            self.assertNotEqual(altered.sha256, report.sha256)
            self.assertFalse(verify_rule_report(altered, expected_report_digest=report.sha256,
                                                expected_context_digest=report.context_sha256))

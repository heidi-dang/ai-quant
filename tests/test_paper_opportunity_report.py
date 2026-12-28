"""WP52/G34 immutable synthetic opportunity-report receipt regressions."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import localcontext
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.paper_opportunity_report import (
    ContrarianRisk, OpportunityPins, OpportunityReport, OpportunityReportError,
    build_opportunity_report, verify_opportunity_report,
)
from ai_quant.professional_rules import RuleId, RuleStatus
from ai_quant.strategy_contract import StrategyStatus, evaluate_strategy
from tests.test_paper_exposure import T
from tests.test_professional_rules import REQUEST, evaluate as evaluate_rules
from tests.test_research_depth_cost import estimate as estimate_depth
from tests.test_research_uncertainty import evaluate as evaluate_uncertainty
from tests.test_strategy_contract import SPEC, evaluate as evaluate_strategy_fixture


UTC = timezone.utc
SCOPE = Scope("fixture", Environment.PAPER)
CUTOFF = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
RULE_REPORT = evaluate_rules()
STRATEGY = evaluate_strategy_fixture()
UNCERTAINTY = evaluate_uncertainty()
DEPTH = estimate_depth()


def pins_for(rule_report=RULE_REPORT, strategy=STRATEGY,
             uncertainty=UNCERTAINTY, depth=DEPTH):
    return OpportunityPins(
        rule_report.sha256, rule_report.context_sha256,
        strategy.strategy_sha256, strategy.frame_sha256, strategy.sha256,
        uncertainty.provenance_sha256, depth.provenance_sha256,
    )


PINS = pins_for()
RISKS = (
    ContrarianRisk("liquidity", "Visible synthetic depth may not represent executable liquidity.",
                   "1" * 64),
    ContrarianRisk("model", "Synthetic calibration evidence does not establish independent skill.",
                   "2" * 64),
)


def make_report(**overrides):
    values = dict(
        report_id="opportunity-1",
        report_version=1,
        scope=SCOPE,
        cutoff=CUTOFF,
        rule_report=RULE_REPORT,
        strategy=STRATEGY,
        uncertainty=UNCERTAINTY,
        depth=DEPTH,
        pins=PINS,
        contrarian_risks=RISKS,
    )
    values.update(overrides)
    return build_opportunity_report(**values)


class OpportunityReportTests(unittest.TestCase):
    def test_immutable_non_actionable_receipt_exposes_evidence_and_risks(self):
        report = make_report()
        self.assertIsInstance(report, OpportunityReport)
        self.assertEqual(report.report_id, "opportunity-1")
        self.assertEqual(report.report_version, 1)
        self.assertEqual(report.scope, SCOPE)
        self.assertEqual(report.cutoff, CUTOFF)
        self.assertEqual(report.cutoff.tzinfo, UTC)
        self.assertIs(report.rule_report, RULE_REPORT)
        self.assertIs(report.strategy, STRATEGY)
        self.assertIs(report.uncertainty, UNCERTAINTY)
        self.assertIs(report.depth, DEPTH)
        self.assertEqual(report.pins, PINS)
        self.assertEqual(report.contrarian_risks, RISKS)
        self.assertFalse(report.actionable)
        self.assertFalse(report.model_promoted)
        self.assertTrue(report.research_only)
        self.assertEqual(report, make_report())
        self.assertEqual(report.sha256, make_report().sha256)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(report.sha256, make_report().sha256)
        with self.assertRaises(FrozenInstanceError):
            report.report_version = 2

    def test_missing_failed_and_resolved_rules_remain_visible(self):
        report = make_report()
        self.assertIn(RuleId.PR01, report.missing_rules)
        self.assertIn(RuleId.PR18, report.missing_rules)
        self.assertNotIn(RuleId.PR02, report.missing_rules)
        self.assertEqual(report.failed_rules, ())
        self.assertIn(RuleId.PR02, report.passed_rules)
        self.assertIn(RuleId.PR25, report.not_applicable_rules)
        self.assertEqual(
            tuple(receipt.rule_id for receipt in RULE_REPORT.receipts
                  if receipt.status is RuleStatus.UNQUALIFIED),
            report.missing_rules,
        )
        stale_request = replace(REQUEST, checked_at=T + timedelta(seconds=60))
        stale_report = evaluate_rules(stale_request)
        stale = make_report(
            rule_report=stale_report, pins=pins_for(rule_report=stale_report),
        )
        self.assertIn(RuleId.PR16, stale.failed_rules)
        self.assertIs(stale.rule_report.receipt(RuleId.PR16).status, RuleStatus.FAIL)
        self.assertFalse(stale.actionable)

    def test_exact_digest_pins_reject_every_mismatched_evidence_pin(self):
        for changes in (
            {"rule_report_sha256": "f" * 64},
            {"rule_context_sha256": "f" * 64},
            {"strategy_sha256": "f" * 64},
            {"strategy_evaluation_sha256": "f" * 64},
            {"strategy_frame_sha256": "f" * 64},
            {"strategy_frame_sha256": None},
            {"uncertainty_provenance_sha256": "f" * 64},
            {"depth_provenance_sha256": "f" * 64},
        ):
            with self.subTest(changes=changes):
                pins = replace(PINS, **changes)
                with self.assertRaises(OpportunityReportError):
                    make_report(pins=pins)
        for name in ("rule_report_sha256", "rule_context_sha256", "strategy_sha256",
                     "strategy_evaluation_sha256", "uncertainty_provenance_sha256",
                     "depth_provenance_sha256"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                replace(PINS, **{name: "not-a-digest"})

    def test_changed_evidence_cannot_reuse_original_pins(self):
        stale_request = replace(REQUEST, checked_at=T + timedelta(seconds=60))
        changed_cases = (
            {"rule_report": evaluate_rules(stale_request)},
            {"strategy": replace(STRATEGY,
                                 decision_at=STRATEGY.decision_at + timedelta(seconds=1))},
            {"uncertainty": replace(UNCERTAINTY, provenance_sha256="f" * 64)},
            {"depth": replace(DEPTH, provenance_sha256="f" * 64)},
        )
        for changes in changed_cases:
            with self.subTest(case=tuple(changes)), self.assertRaises(OpportunityReportError):
                make_report(**changes)

    def test_missing_strategy_frame_requires_explicit_none_pin(self):
        absent = evaluate_strategy(
            SPEC, None, expected_spec_sha256=SPEC.sha256,
            expected_frame_sha256=None, decision_at=T,
        )
        self.assertEqual(absent.status, StrategyStatus.ABSTAIN)
        self.assertIsNone(absent.frame_sha256)
        report = make_report(
            strategy=absent,
            pins=pins_for(strategy=absent),
        )
        self.assertEqual(report.strategy.status, StrategyStatus.ABSTAIN)
        self.assertFalse(report.actionable)
        with self.assertRaises(OpportunityReportError):
            make_report(
                strategy=absent,
                pins=replace(pins_for(strategy=absent), strategy_frame_sha256="f" * 64),
            )

    def test_cutoff_is_explicit_utc_and_blocks_future_evidence(self):
        with self.assertRaises(ValueError):
            make_report(cutoff=CUTOFF.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            make_report(cutoff=datetime(2026, 1, 1, 2, 0,
                                        tzinfo=timezone(timedelta(hours=2))))
        normalized = make_report(cutoff=datetime(2026, 1, 1, 2, 0,
                                                 tzinfo=timezone(timedelta(0))))
        self.assertEqual(normalized.cutoff, CUTOFF)
        self.assertIs(normalized.cutoff.tzinfo, UTC)
        for cutoff in (
            T - timedelta(seconds=1),
            datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
            datetime(2026, 1, 1, 1, 8, tzinfo=UTC),
        ):
            with self.subTest(cutoff=cutoff), self.assertRaises(OpportunityReportError):
                make_report(cutoff=cutoff)
        at_uncertainty = datetime(2026, 1, 1, 1, 9, tzinfo=UTC)
        self.assertEqual(make_report(cutoff=at_uncertainty).cutoff, at_uncertainty)

    def test_contrarian_risks_must_be_explicit_bounded_and_unique(self):
        for risks in (
            (),
            (RISKS[1], RISKS[0]),
            (RISKS[0], RISKS[0]),
            [RISKS[0]],
        ):
            with self.subTest(risks=risks), self.assertRaises((ValueError, TypeError)):
                make_report(contrarian_risks=risks)
        for changes in (
            {"risk_id": ""},
            {"risk_id": "bad risk"},
            {"statement": ""},
            {"statement": "   "},
            {"statement": "x" * 1025},
            {"evidence_sha256": "not-a-digest"},
            {"evidence_sha256": None},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(RISKS[0], **changes)
        with self.assertRaises(TypeError):
            ContrarianRisk("model", 3, "2" * 64)
        with self.assertRaises(FrozenInstanceError):
            RISKS[0].risk_id = "changed"

    def test_report_scope_and_typed_evidence_are_strict(self):
        for changes in (
            {"scope": "fixture"},
            {"scope": Scope("fixture", Environment.DEMO)},
            {"scope": Scope("fixture", Environment.SUPERVISED_LIVE)},
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                make_report(**changes)
        for name, value in (
            ("report_id", ""), ("report_version", 0), ("report_version", True),
            ("pins", object()), ("rule_report", object()), ("strategy", object()),
            ("uncertainty", object()), ("depth", object()),
        ):
            with self.subTest(name=name), self.assertRaises((ValueError, TypeError)):
                make_report(**{name: value})

    def test_malformed_nested_receipt_fields_are_rejected(self):
        for evidence, changes in (
            (STRATEGY, {"decision_at": STRATEGY.decision_at.replace(tzinfo=None)}),
            (STRATEGY, {"status": "entry_hypothesis"}),
            (STRATEGY, {"reasons": ("bad",)}),
            (STRATEGY, {"strategy_sha256": "not-a-digest"}),
            (STRATEGY, {"entry": "true"}),
            (UNCERTAINTY, {"evaluated_at": UNCERTAINTY.evaluated_at.replace(tzinfo=None)}),
            (UNCERTAINTY, {"provenance_sha256": "not-a-digest"}),
            (UNCERTAINTY, {"split_status": "complete"}),
            (DEPTH, {"cutoff": DEPTH.cutoff.replace(tzinfo=None)}),
            (DEPTH, {"provenance_sha256": "not-a-digest"}),
            (DEPTH, {"status": "full-hypothetical-depth"}),
            (DEPTH, {"reason": "target-quantity-covered"}),
        ):
            name = "strategy" if evidence is STRATEGY else (
                "uncertainty" if evidence is UNCERTAINTY else "depth"
            )
            with self.subTest(name=name, changes=changes), self.assertRaises(
                    (ValueError, TypeError)):
                make_report(**{name: replace(evidence, **changes)})

    def test_report_digest_and_pin_detect_any_changed_identity(self):
        report = make_report()
        self.assertTrue(verify_opportunity_report(
            report, expected_report_sha256=report.sha256,
        ))
        self.assertFalse(verify_opportunity_report(
            report, expected_report_sha256="f" * 64,
        ))
        with self.assertRaises(ValueError):
            verify_opportunity_report(report, expected_report_sha256="not-a-digest")
        with self.assertRaises(TypeError):
            verify_opportunity_report(object(), expected_report_sha256=report.sha256)
        changed_risks = (replace(RISKS[0], statement="A different explicit contrarian risk."),
                         RISKS[1])
        for changes in (
            {"report_id": "opportunity-2"},
            {"report_version": 2},
            {"scope": Scope("other", Environment.PAPER)},
            {"cutoff": CUTOFF + timedelta(seconds=1)},
            {"contrarian_risks": changed_risks},
        ):
            with self.subTest(changes=changes):
                changed = make_report(**changes)
                self.assertNotEqual(changed.sha256, report.sha256)
                self.assertFalse(verify_opportunity_report(
                    changed, expected_report_sha256=report.sha256,
                ))

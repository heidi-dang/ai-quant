"""Synthetic receipt content must agree with the original independent pins."""
from dataclasses import replace
from decimal import Decimal
from datetime import timedelta
import unittest

from ai_quant.paper_opportunity_report import OpportunityReportError
from tests.test_paper_opportunity_report import (
    UNCERTAINTY, DEPTH, make_report, pins_for,
)


class OpportunityIntegrityTests(unittest.TestCase):
    def test_changed_depth_content_cannot_reuse_original_digest(self):
        for changed in (
            replace(DEPTH, total_cost_aud=Decimal("0")),
            replace(DEPTH, cutoff=DEPTH.cutoff-timedelta(seconds=1)),
            replace(DEPTH, view_sha256="f"*64),
            replace(DEPTH, slices=(replace(DEPTH.slices[0], fee_aud=Decimal("0")), *DEPTH.slices[1:])),
        ):
            with self.subTest(changed=changed), self.assertRaises(OpportunityReportError):
                make_report(depth=changed)

    def test_changed_uncertainty_content_cannot_reuse_original_digest(self):
        for changed in (
            replace(UNCERTAINTY, holdout=replace(UNCERTAINTY.holdout, lower=Decimal("0"))),
            replace(UNCERTAINTY, dataset_sha256="f"*64),
            replace(UNCERTAINTY, evaluated_at=UNCERTAINTY.evaluated_at-timedelta(seconds=1)),
            replace(UNCERTAINTY, training=replace(UNCERTAINTY.training, wins=0)),
        ):
            with self.subTest(changed=changed), self.assertRaises(OpportunityReportError):
                make_report(uncertainty=changed)

    def test_repinning_inconsistent_provenance_does_not_make_it_content_bound(self):
        changed_depth=replace(DEPTH,provenance_sha256="f"*64)
        changed_uncertainty=replace(UNCERTAINTY,provenance_sha256="f"*64)
        with self.assertRaises(OpportunityReportError):
            make_report(depth=changed_depth,pins=pins_for(depth=changed_depth))
        with self.assertRaises(OpportunityReportError):
            make_report(uncertainty=changed_uncertainty,pins=pins_for(uncertainty=changed_uncertainty))

    def test_existing_valid_receipts_are_preserved_exactly(self):
        report=make_report()
        self.assertEqual(report.depth.provenance_sha256,DEPTH.provenance_sha256)
        self.assertEqual(report.uncertainty.provenance_sha256,UNCERTAINTY.provenance_sha256)
        self.assertFalse(report.actionable)
        self.assertFalse(report.model_promoted)

    def test_composed_rule_report_must_match_requested_scope_and_cutoff(self):
        from ai_quant.domain import Environment, Scope
        from tests.test_paper_opportunity_report import CUTOFF, REQUEST, evaluate_rules
        with self.assertRaises(OpportunityReportError):
            make_report(scope=Scope("other",Environment.PAPER))
        future=evaluate_rules(replace(REQUEST,checked_at=CUTOFF+timedelta(days=1)))
        with self.assertRaises(OpportunityReportError):
            make_report(rule_report=future,pins=pins_for(rule_report=future))
        boundary=evaluate_rules(replace(REQUEST,checked_at=CUTOFF))
        report=make_report(rule_report=boundary,pins=pins_for(rule_report=boundary))
        self.assertFalse(report.actionable)

    def test_nested_receipts_use_canonical_immutable_time_and_bounded_rates(self):
        from datetime import timezone, timedelta
        from tests.test_paper_opportunity_report import STRATEGY
        named_zero=timezone(timedelta(0),"fixture-UTC")
        for name, receipt, field in (
            ("strategy",STRATEGY,"decision_at"),
            ("uncertainty",UNCERTAINTY,"evaluated_at"),
            ("depth",DEPTH,"cutoff"),
        ):
            changed=replace(receipt,**{field:getattr(receipt,field).replace(tzinfo=named_zero)})
            with self.subTest(receipt=name),self.assertRaises(ValueError):
                make_report(**{name:changed})
        for value in (Decimal("0.0000000000001"),Decimal("-0")):
            changed=replace(UNCERTAINTY, holdout=replace(UNCERTAINTY.holdout,lower=value))
            with self.subTest(value=value),self.assertRaises(ValueError):
                make_report(uncertainty=changed)

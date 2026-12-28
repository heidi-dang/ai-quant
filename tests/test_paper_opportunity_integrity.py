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

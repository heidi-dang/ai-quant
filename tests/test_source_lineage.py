"""Purpose-specific quarantine propagation on synthetic lineage only."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceScope, VerificationStatus,
)

NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SCOPE = SourceScope("fixture-feed", "fixture-provider", "AU",
                    MarketProduct.SPOT, SourceOrigin.SYNTHETIC)


def request(purpose, scope=SCOPE):
    return RightsRequest(scope, purpose, "revision-1", "evidence-1", "a" * 64)


def record(purpose, status=VerificationStatus.VERIFIED):
    req = request(purpose)
    return RightsRecord(1, req.scope, req.purpose, status, req.terms_revision,
                        req.evidence_id, req.evidence_sha256,
                        NOW - timedelta(days=1), NOW + timedelta(days=1))


class SourceLineageTests(unittest.TestCase):
    def graph(self):
        from ai_quant.source_lineage import LineageArtifact
        return (
            LineageArtifact("source", (), (request(DataPurpose.COLLECTION),
                                           request(DataPurpose.RETENTION))),
            LineageArtifact("bars", ("source",), (request(DataPurpose.INTERNAL_RESEARCH),)),
            LineageArtifact("model", ("bars",), (request(DataPurpose.TRAINING),)),
            LineageArtifact("model-report", ("model",), ()),
            LineageArtifact("research-report", ("bars",), ()),
        )

    def test_training_revocation_blocks_model_and_its_descendant_only(self):
        from ai_quant.source_lineage import quarantine_artifacts

        records = tuple(record(p) for p in (DataPurpose.COLLECTION, DataPurpose.RETENTION,
                                            DataPurpose.INTERNAL_RESEARCH, DataPurpose.TRAINING))
        self.assertEqual(quarantine_artifacts(self.graph(), records, checked_at=NOW), ())
        revoked = (*records[:-1], record(DataPurpose.TRAINING, VerificationStatus.REVOKED))
        self.assertEqual(quarantine_artifacts(self.graph(), revoked, checked_at=NOW),
                         ("model", "model-report"))

    def test_retention_expiry_blocks_source_and_all_descendants(self):
        from ai_quant.source_lineage import quarantine_artifacts
        records = tuple(record(p) for p in (DataPurpose.COLLECTION, DataPurpose.RETENTION,
                                            DataPurpose.INTERNAL_RESEARCH, DataPurpose.TRAINING))
        expired = replace(records[1], expires_at=NOW)
        self.assertEqual(quarantine_artifacts(self.graph(), (records[0], expired, *records[2:]),
                                              checked_at=NOW),
                         ("bars", "model", "model-report", "research-report", "source"))

    def test_missing_record_and_duplicate_current_record(self):
        from ai_quant.source_lineage import quarantine_artifacts
        self.assertEqual(quarantine_artifacts(self.graph(), (), checked_at=NOW),
                         ("bars", "model", "model-report", "research-report", "source"))
        with self.assertRaises(ValueError):
            quarantine_artifacts(self.graph(), (record(DataPurpose.TRAINING),
                record(DataPurpose.TRAINING, VerificationStatus.REVOKED)), checked_at=NOW)

    def test_missing_parent_cycle_or_unbound_root_rejected(self):
        from ai_quant.source_lineage import LineageArtifact, quarantine_artifacts
        for graph in (
            (LineageArtifact("a", ("missing",), ()),),
            (LineageArtifact("a", ("b",), ()), LineageArtifact("b", ("a",), ())),
            (LineageArtifact("root", (), ()),),
        ):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                quarantine_artifacts(graph, (), checked_at=NOW)

    def test_external_assertion_does_not_activate_lineage(self):
        from ai_quant.source_lineage import LineageArtifact, quarantine_artifacts
        external = SourceScope("real-feed", "real-provider", "AU",
                               MarketProduct.SPOT, SourceOrigin.EXTERNAL)
        req = request(DataPurpose.RETENTION, external)
        current = replace(record(DataPurpose.RETENTION), scope=external)
        graph = (LineageArtifact("source", (), (req,)),
                 LineageArtifact("report", ("source",), ()))
        self.assertEqual(quarantine_artifacts(graph, (current,), checked_at=NOW),
                         ("report", "source"))

    def test_multi_parent_and_changed_evidence_fail_closed(self):
        from ai_quant.source_lineage import LineageArtifact, quarantine_artifacts
        records = tuple(record(p) for p in (DataPurpose.COLLECTION, DataPurpose.RETENTION,
                                            DataPurpose.INTERNAL_RESEARCH, DataPurpose.TRAINING))
        changed = replace(records[-1], evidence_sha256="b" * 64)
        graph = (*self.graph(), LineageArtifact("mixed", ("research-report", "model-report"), ()))
        self.assertEqual(quarantine_artifacts(tuple(reversed(graph)), (*records[:-1], changed),
                                              checked_at=NOW),
                         ("mixed", "model", "model-report"))

    def test_duplicate_artifact_rejected(self):
        from ai_quant.source_lineage import quarantine_artifacts
        graph = self.graph()
        with self.assertRaises(ValueError):
            quarantine_artifacts((*graph, graph[0]), (), checked_at=NOW)

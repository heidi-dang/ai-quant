"""Private temporary-directory synthetic partition store fixtures."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_quant.dataset_manifest import ResearchRights, RightsStatus
from ai_quant.research_dataset_store import (
    DatasetAccess, DatasetPublication, DatasetStoreError, ResearchDatasetStore, lineage_sha256,
)
from ai_quant.source_lineage import LineageArtifact
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceScope, VerificationStatus,
)
from tests.unit.test_dataset_manifest import T0, PAYLOAD, RIGHTS, manifest, partition


def access(evidence, *, checked=None, as_of=None):
    checked = T0 + timedelta(seconds=3) if checked is None else checked
    as_of = checked if as_of is None else as_of
    scope = SourceScope(evidence.dataset_id, "fixture-provider", "AU", MarketProduct.SPOT,
                        SourceOrigin.SYNTHETIC)
    requests = tuple(RightsRequest(scope, purpose, "fixture-v1", "evidence", "a" * 64)
                     for purpose in (DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH))
    records = tuple(RightsRecord(
        1, request.scope, request.purpose, VerificationStatus.VERIFIED,
        request.terms_revision, request.evidence_id, request.evidence_sha256,
        T0, T0 + timedelta(days=30),
    ) for request in requests)
    return DatasetAccess(RIGHTS, (LineageArtifact(evidence.sha256, (), requests),),
                         records, as_of, checked)


class DatasetStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ResearchDatasetStore(self.root)
        self.evidence = manifest()
        self.auth = access(self.evidence)
        self.pub = DatasetPublication(
            self.evidence.sha256, self.auth.checked_at, lineage_sha256(self.auth.lineage)
        )
        self.payloads = ((self.evidence.partitions[0].relative_path, PAYLOAD),)

    def publish(self, **kwargs):
        return self.store.publish(self.evidence, self.pub, self.payloads, **{
            "expected_publication_sha256": self.pub.sha256, "access": self.auth, **kwargs,
        })

    def read(self, **kwargs):
        return self.store.read(self.evidence, self.pub, **{
            "expected_publication_sha256": self.pub.sha256, "access": self.auth, **kwargs,
        })

    def test_actual_private_storage_exact_idempotent_reopen(self):
        self.assertEqual(self.publish(), self.pub)
        version = self.root / self.evidence.sha256
        original = (version / "manifest.json").read_bytes()
        self.assertEqual(original, self.evidence.canonical_bytes())
        self.assertEqual(sha256(original).hexdigest(), self.evidence.sha256)
        path = version / "data" / self.evidence.partitions[0].relative_path
        inode, mtime = path.stat().st_ino, path.stat().st_mtime_ns
        later = access(self.evidence, checked=self.auth.checked_at + timedelta(seconds=1))
        self.assertEqual(self.publish(access=later), self.pub)
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (inode, mtime))
        self.assertEqual(path.stat().st_mode & 0o777, 0o400)
        reopened = ResearchDatasetStore(self.root)
        self.assertEqual(reopened.read(
            self.evidence, self.pub, expected_publication_sha256=self.pub.sha256, access=later
        ), ((self.evidence.partitions[0], PAYLOAD),))

    def test_availability_and_manifest_pin(self):
        with self.assertRaises(DatasetStoreError):
            self.publish(expected_publication_sha256="0" * 64)
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.publish()
        early = replace(self.auth, as_of=self.pub.available_at - timedelta(microseconds=1))
        with self.assertRaises(DatasetStoreError):
            self.read(access=early)
        self.assertEqual(self.read()[0][1], PAYLOAD)
        conflicting = replace(self.pub, available_at=self.pub.available_at + timedelta(seconds=1))
        with self.assertRaises(DatasetStoreError):
            self.store.publish(self.evidence, conflicting, self.payloads,
                               expected_publication_sha256=conflicting.sha256,
                               access=access(self.evidence, checked=conflicting.available_at))
        self.assertEqual(self.read()[0][1], PAYLOAD)

    def test_invalid_payload_never_publishes_and_atomic_retry(self):
        with self.assertRaises(DatasetStoreError):
            self.store.publish(self.evidence, self.pub, ((self.payloads[0][0], b"bad"),),
                               expected_publication_sha256=self.pub.sha256, access=self.auth)
        with patch("ai_quant.research_dataset_store.os.rename", side_effect=OSError("fixture")):
            with self.assertRaises(DatasetStoreError):
                self.publish()
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertFalse(any(path.name.startswith(".stage-") for path in self.root.iterdir()))
        self.assertEqual(self.publish(), self.pub)
        self.assertEqual(self.read()[0][1], PAYLOAD)

    def test_concurrent_identical_writes_are_idempotent(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = tuple(pool.map(lambda _: self.publish(), range(2)))
        self.assertEqual(results, (self.pub, self.pub))
        self.assertEqual(self.read()[0][1], PAYLOAD)
        self.assertEqual(sum(path.is_dir() for path in self.root.iterdir()), 1)

    def test_retention_and_revoked_lineage_quarantine_survive_reopen(self):
        self.publish()
        revoked = replace(self.auth.source_rights[0], status=VerificationStatus.REVOKED)
        denied = replace(self.auth, source_rights=(revoked, self.auth.source_rights[1]))
        with self.assertRaises(DatasetStoreError):
            self.read(access=denied)
        marker = self.root / ("quarantine-" + self.evidence.sha256 + ".json")
        self.assertTrue(marker.is_file())
        payload = marker.read_bytes()
        self.assertIn(b"lineage", payload)
        reopened = ResearchDatasetStore(self.root)
        with self.assertRaises(DatasetStoreError):
            reopened.read(self.evidence, self.pub,
                          expected_publication_sha256=self.pub.sha256, access=self.auth)
        self.assertEqual(marker.read_bytes(), payload)
        self.assertTrue((self.root / self.evidence.sha256 / "data").is_dir())

    def test_retention_expiry_blocks_without_deleting(self):
        self.publish()
        expired = access(self.evidence, checked=self.evidence.retention_until)
        with self.assertRaises(DatasetStoreError):
            self.read(access=expired)
        self.assertTrue((self.root / ("quarantine-" + self.evidence.sha256 + ".json")).exists())
        self.assertTrue((self.root / self.evidence.sha256 / "manifest.json").exists())

    def test_unknown_rights_and_missing_lineage_denied(self):
        unknown = ResearchRights(RightsStatus.UNKNOWN, "missing", T0, None)
        with self.assertRaises(DatasetStoreError):
            self.publish(access=replace(self.auth, current_rights=unknown))
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertTrue((self.root / ("quarantine-" + self.evidence.sha256 + ".json")).exists())

    def test_wrong_or_incomplete_lineage_scope_rejected(self):
        with self.assertRaises(DatasetStoreError):
            self.publish(access=replace(self.auth, lineage=()))
        incomplete = replace(self.auth.lineage[0], rights=self.auth.lineage[0].rights[:1])
        wrong = replace(self.auth, lineage=(incomplete,))
        with self.assertRaises(DatasetStoreError):
            self.publish(access=wrong)
        changed_pub = replace(self.pub, lineage_sha256=lineage_sha256(wrong.lineage))
        with self.assertRaises(DatasetStoreError):
            self.store.publish(self.evidence, changed_pub, self.payloads,
                               expected_publication_sha256=changed_pub.sha256, access=wrong)
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertEqual(self.publish(), self.pub)

    def test_tamper_manifest_publication_payload_and_unsafe_links(self):
        self.publish()
        version = self.root / self.evidence.sha256
        for path in (version / "manifest.json", version / "publication.json",
                     version / "data" / self.payloads[0][0]):
            original = path.read_bytes()
            path.chmod(0o600)
            path.write_bytes(b"x" * len(original))
            with self.subTest(path=path), self.assertRaises(DatasetStoreError):
                self.read()
            path.write_bytes(original)
            path.chmod(0o400)
        target = version / "data" / self.payloads[0][0]
        target.unlink()
        outside = self.root / "outside"
        outside.write_bytes(PAYLOAD)
        target.symlink_to(outside)
        with self.assertRaises(DatasetStoreError):
            self.read()

    def test_root_must_be_private_and_not_symlink(self):
        self.root.chmod(0o755)
        with self.assertRaises(DatasetStoreError):
            ResearchDatasetStore(self.root)
        self.root.chmod(0o700)
        with TemporaryDirectory() as other:
            alias = Path(other) / "alias"
            alias.symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(DatasetStoreError):
                ResearchDatasetStore(alias)

    def test_nested_partition_paths_and_prefix_collision_rejected(self):
        evidence = manifest(partition("first/part.jsonl"), partition("second/part.jsonl"))
        auth = access(evidence)
        pub = DatasetPublication(evidence.sha256, auth.checked_at, lineage_sha256(auth.lineage))
        payloads = tuple((part.relative_path, PAYLOAD) for part in evidence.partitions)
        self.store.publish(evidence, pub, payloads, expected_publication_sha256=pub.sha256,
                           access=auth)
        self.assertEqual(len(self.store.read(evidence, pub,
                         expected_publication_sha256=pub.sha256, access=auth)), 2)
        conflict = manifest(partition("first"), partition("first/part.jsonl"))
        auth = access(conflict)
        pub = DatasetPublication(conflict.sha256, auth.checked_at, lineage_sha256(auth.lineage))
        payloads = tuple((part.relative_path, PAYLOAD) for part in conflict.partitions)
        with self.assertRaises(DatasetStoreError):
            self.store.publish(conflict, pub, payloads, expected_publication_sha256=pub.sha256,
                               access=auth)

    def test_pinned_parent_lineage_propagates_and_cannot_be_omitted(self):
        own = self.auth.lineage[0]
        request = replace(own.rights[0], purpose=DataPurpose.COLLECTION)
        record = replace(self.auth.source_rights[0], purpose=DataPurpose.COLLECTION)
        parent = LineageArtifact("source-parent", (), (request,))
        graph = (parent, replace(own, parents=(parent.artifact_id,)))
        auth = replace(self.auth, lineage=graph, source_rights=(*self.auth.source_rights, record))
        publication = replace(self.pub, lineage_sha256=lineage_sha256(graph))
        self.store.publish(self.evidence, publication, self.payloads,
                           expected_publication_sha256=publication.sha256, access=auth)
        self.assertEqual(lineage_sha256(tuple(reversed(graph))), lineage_sha256(graph))
        with self.assertRaises(DatasetStoreError):
            self.store.read(self.evidence, publication,
                            expected_publication_sha256=publication.sha256, access=self.auth)
        revoked = replace(record, status=VerificationStatus.REVOKED)
        denied = replace(auth, source_rights=(*self.auth.source_rights, revoked))
        with self.assertRaises(DatasetStoreError):
            self.store.read(self.evidence, publication,
                            expected_publication_sha256=publication.sha256, access=denied)
        self.assertTrue((self.root / ("quarantine-" + self.evidence.sha256 + ".json")).exists())

    def test_first_publication_cannot_claim_historical_availability(self):
        later = access(self.evidence, checked=self.auth.checked_at + timedelta(seconds=1))
        with self.assertRaises(DatasetStoreError):
            self.publish(access=later)
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertEqual(self.publish(), self.pub)

    def test_post_rename_sync_failure_recovers_exact_published_version(self):
        real_rename, real_fsync = os.rename, os.fsync
        moved = False

        def rename(*args, **kwargs):
            nonlocal moved
            real_rename(*args, **kwargs)
            moved = True

        def fsync(fd):
            if moved:
                raise OSError("fixture interruption after rename")
            return real_fsync(fd)

        with patch("ai_quant.research_dataset_store.os.rename", side_effect=rename), \
                patch("ai_quant.research_dataset_store.os.fsync", side_effect=fsync):
            with self.assertRaises(DatasetStoreError):
                self.publish()
        self.assertTrue((self.root / self.evidence.sha256).is_dir())
        self.assertEqual(self.publish(), self.pub)
        self.assertEqual(self.read()[0][1], PAYLOAD)

    def test_malformed_declared_identity_access_and_payload_rejected(self):
        with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
            DatasetPublication("not-a-digest", self.auth.checked_at, self.pub.lineage_sha256)
        for malformed in ([self.auth.lineage[0]], ("node",)):
            with self.assertRaisesRegex(DatasetStoreError, "immutable lineage graph"):
                lineage_sha256(malformed)
        for changes, diagnostic in (
            ({"current_rights": None}, "current synthetic manifest rights"),
            ({"lineage": list(self.auth.lineage)}, "Immutable current lineage"),
            ({"source_rights": list(self.auth.source_rights)}, "Immutable current lineage"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(TypeError, diagnostic):
                replace(self.auth, **changes)
        with self.assertRaisesRegex(TypeError, "private fixture directory"):
            ResearchDatasetStore(str(self.root))
        with self.assertRaisesRegex(DatasetStoreError, "immutable manifest"):
            self.store.publish(None, self.pub, self.payloads,
                               expected_publication_sha256=self.pub.sha256, access=self.auth)
        for supplied, diagnostic in (
            (list(self.payloads), "immutable partition payload tuple"),
            ((), "immutable partition payload tuple"),
            (((self.payloads[0][0],),), "Invalid partition payload"),
            (([self.payloads[0][0], PAYLOAD],), "Invalid partition payload"),
        ):
            with self.subTest(supplied=supplied), self.assertRaisesRegex(DatasetStoreError, diagnostic):
                self.store.publish(self.evidence, self.pub, supplied,
                                   expected_publication_sha256=self.pub.sha256, access=self.auth)
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertEqual(self.publish(), self.pub)

    def test_metadata_mode_size_hardlink_and_unsafe_store_lock_fail_closed(self):
        lock = self.root / ".dataset-store.lock"
        lock.write_bytes(b"")
        lock.chmod(0o644)
        with self.assertRaisesRegex(DatasetStoreError, "Invalid private store lock"):
            self.publish()
        self.assertFalse((self.root / self.evidence.sha256).exists())
        lock.chmod(0o600)
        self.publish()
        metadata = self.root / self.evidence.sha256 / "manifest.json"
        original = metadata.read_bytes()
        metadata.chmod(0o644)
        with self.assertRaisesRegex(DatasetStoreError, "exact private regular file"):
            self.read()
        metadata.chmod(0o600)
        metadata.write_bytes(original + b"x")
        with self.assertRaisesRegex(DatasetStoreError, "exact private regular file"):
            self.read()
        metadata.write_bytes(original)
        metadata.chmod(0o400)
        alias = self.root / "owned-metadata-hardlink"
        os.link(metadata, alias)
        with self.assertRaisesRegex(DatasetStoreError, "exact private regular file"):
            self.read()
        alias.unlink()
        self.assertEqual(self.read()[0][1], PAYLOAD)

    def test_two_partitions_share_private_parent_and_manifest_node_is_required(self):
        evidence = manifest(partition("shared/first.jsonl"), partition("shared/second.jsonl"))
        auth = access(evidence)
        pub = DatasetPublication(evidence.sha256, auth.checked_at, lineage_sha256(auth.lineage))
        payloads = tuple((part.relative_path, PAYLOAD) for part in evidence.partitions)
        self.store.publish(evidence, pub, payloads, expected_publication_sha256=pub.sha256,
                           access=auth)
        self.assertEqual(self.store.read(evidence, pub, expected_publication_sha256=pub.sha256,
                                         access=auth),
                         tuple((part, PAYLOAD) for part in evidence.partitions))
        valid_other_graph = (replace(self.auth.lineage[0], artifact_id="unrelated"),)
        missing = replace(self.auth, lineage=valid_other_graph)
        pin = replace(self.pub, lineage_sha256=lineage_sha256(missing.lineage))
        with self.assertRaisesRegex(DatasetStoreError, "manifest identity must be a lineage artifact"):
            self.store.publish(self.evidence, pin, self.payloads,
                               expected_publication_sha256=pin.sha256, access=missing)
        self.assertFalse((self.root / self.evidence.sha256).exists())
        self.assertEqual(self.publish(), self.pub)

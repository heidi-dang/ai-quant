"""Independent synthetic registry metadata and private-root integrity oracles."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from ai_quant.research_model_registry import RevocationReason
from ai_quant.research_registry_store import (
    ResearchRegistryStore, RegistryStoreError, _expected_schema, _schema_rows,
)
from tests.test_research_registry_store import material, timestamp_text


class RegistryIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.values = material()
        self.manifest = self.values["manifest"]
        self.now = self.values["now"]

    def register(self, store, manifest=None):
        manifest = self.manifest if manifest is None else manifest
        return store.register(manifest, expected_manifest_sha256=manifest.sha256, now=self.now)

    def restore_trigger_after(self, path, name, statements):
        with sqlite3.connect(path) as db:
            sql = db.execute("SELECT sql FROM sqlite_schema WHERE name = ?", (name,)).fetchone()[0]
            db.execute(f"DROP TRIGGER {name}")
            for statement, values in statements:
                db.execute(statement, values)
            db.execute(sql)
            self.assertEqual(_schema_rows(db), _expected_schema())

    def test_canonical_registration_timestamp_corruption_with_exact_schema_restored(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            path = store.database_path
        with sqlite3.connect(path) as db:
            raw, digest = db.execute("SELECT manifest_wire, wire_sha256 FROM entries").fetchone()
        later = timestamp_text(self.now + timedelta(seconds=1))
        self.restore_trigger_after(path, "entries_no_update", (
            ("UPDATE entries SET registered_at=?", (later,)),
        ))
        with sqlite3.connect(path) as db:
            # Only the canonical timestamp changed: wire, stored digest and schema
            # still exactly match what the fixture originally wrote.
            self.assertEqual(db.execute("SELECT manifest_wire, wire_sha256 FROM entries").fetchone(),
                             (raw, digest))
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(self.root)

    def test_opened_directory_permission_change_denies_snapshot(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            self.root.chmod(0o755)
            try:
                with self.assertRaises(RegistryStoreError):
                    store.snapshot()
                with self.assertRaises(RegistryStoreError):
                    self.register(store)
            finally:
                self.root.chmod(0o700)
            self.assertEqual(len(store.snapshot().entries), 1)

    def test_entry_position_reordering_with_exact_schema_restored(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            self.register(store, replace(self.manifest, model_id="another-model"))
            path = store.database_path
        self.restore_trigger_after(path, "entries_no_update", (
            ("UPDATE entries SET position=3 WHERE position=1", ()),
            ("UPDATE entries SET position=1 WHERE position=2", ()),
            ("UPDATE entries SET position=2 WHERE position=3", ()),
        ))
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(self.root)

    def test_revocation_position_reordering_with_exact_schema_restored(self):
        second = replace(self.manifest, model_id="another-model")
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            self.register(store, second)
            for manifest in (self.manifest, second):
                store.revoke(model_id=manifest.model_id, version=manifest.version,
                             expected_manifest_sha256=manifest.sha256,
                             reason=RevocationReason.RETRACTED, now=self.now)
            path = store.database_path
        self.restore_trigger_after(path, "revocations_no_update", (
            ("UPDATE revocations SET position=3 WHERE position=1", ()),
            ("UPDATE revocations SET position=1 WHERE position=2", ()),
            ("UPDATE revocations SET position=2 WHERE position=3", ()),
        ))
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(self.root)

    def test_independently_pinned_snapshot_detects_stale_valid_backup(self):
        stale_root = self.root / "stale-copy"
        stale_root.mkdir(mode=0o700)
        with ResearchRegistryStore.create(stale_root) as stale:
            prior = self.register(stale).state.sha256
        with ResearchRegistryStore.create(self.root) as current:
            self.assertEqual(self.register(current).state.sha256, prior)
            latest = current.revoke(
                model_id=self.manifest.model_id, version=self.manifest.version,
                expected_manifest_sha256=self.manifest.sha256,
                reason=RevocationReason.RETRACTED, now=self.now + timedelta(seconds=1),
            ).state.sha256
            with self.assertRaises(RegistryStoreError):
                current.snapshot(expected_registry_sha256=prior)
            self.assertEqual(current.snapshot(expected_registry_sha256=latest).sha256, latest)
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(stale_root, expected_registry_sha256=latest)
        with ResearchRegistryStore.open(stale_root, expected_registry_sha256=prior) as stale:
            self.assertEqual(stale.snapshot().sha256, prior)
        with ResearchRegistryStore.open(self.root, expected_registry_sha256=latest) as current:
            self.assertEqual(current.snapshot().sha256, latest)

    def test_legacy_fixture_version_fails_closed(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            path = store.database_path
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version=1")
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(self.root)

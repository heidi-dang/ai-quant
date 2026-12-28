"""Private SQLite registry metadata persistence and revocation journal oracles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from ai_quant.contracts import canonical_json
from ai_quant.research_model_registry import (
    ModelRegistry, ModelRegistryError, ModelRevocation, RevocationReason,
    register_model, revoke_model,
)
from ai_quant.research_registry_store import (
    RegistryEntry, RegistrySnapshot, RegistryStoreError, ResearchRegistryStore,
    _MAX_ENTRIES, _MAX_WIRE, _manifest_wire, _parse, _revocation_wire, _timestamp,
    _entry_hash, _revocation_hash,
)
from tests.test_research_model_registry import material


def timestamp_text(value):
    return json.loads(canonical_json(value))


class ResearchRegistryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="synthetic-registry-store-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.values = material()
        self.manifest = self.values["manifest"]
        self.now = self.values["now"]

    def register(self, store, manifest=None, *, now=None):
        manifest = self.manifest if manifest is None else manifest
        return store.register(manifest, expected_manifest_sha256=manifest.sha256,
                              now=self.now if now is None else now)

    def revoke(self, store, *, reason=RevocationReason.RETRACTED, now=None,
               model_id=None, version=1, pin=None):
        return store.revoke(
            model_id=self.manifest.model_id if model_id is None else model_id,
            version=version,
            expected_manifest_sha256=self.manifest.sha256 if pin is None else pin,
            reason=reason, now=self.now + timedelta(seconds=1) if now is None else now,
        )

    def test_close_reopen_exact_metadata_and_revocation_matches_full_registry(self):
        values = self.values
        manifest = values["manifest"]
        registry = register_model(ModelRegistry(), **values)
        revoked_at = values["now"] + timedelta(seconds=1)
        full = revoke_model(
            registry, model_id=manifest.model_id, version=manifest.version,
            expected_manifest_sha256=manifest.sha256, reason=RevocationReason.RETRACTED,
            now=revoked_at,
        )
        with ResearchRegistryStore.create(self.root) as store:
            created = self.register(store)
            self.assertTrue(created.created)
            self.assertEqual(created.state.entries, (RegistryEntry(manifest, values["now"]),))
            self.assertEqual(created.state.sha256, registry.sha256)
            self.assertEqual(created.state.last_changed_at, values["now"])
            self.assertFalse(hasattr(created.state.entries[0], "artifact"))
            self.assertFalse(hasattr(created.state.entries[0], "code"))
            revoked = self.revoke(store)
            self.assertTrue(revoked.created)
            self.assertEqual(revoked.state.revocations, full.revocations)
            self.assertEqual(revoked.state.sha256, full.sha256)
            path = store.database_path
        self.assertNotIn(values["artifact"], path.read_bytes())
        self.assertNotIn(values["code"], path.read_bytes())
        with ResearchRegistryStore.open(self.root) as store:
            snapshot = store.snapshot()
            self.assertEqual(snapshot.sha256, full.sha256)
            self.assertEqual(snapshot.entries[0].manifest, manifest)
            self.assertEqual(snapshot.revocations, full.revocations)
            self.assertEqual(snapshot.last_changed_at, revoked_at)
            self.assertEqual(snapshot.entries[0].manifest.artifact_sha256,
                             sha256(values["artifact"]).hexdigest())

    def test_completed_artifact_schema2_inner_manifest_round_trips_without_changing_wire_schema(self):
        manifest=replace(self.manifest,schema_version=2,created_at=self.values["split"].evaluated_at)
        document=json.loads(_manifest_wire(manifest))
        self.assertEqual(document["schema_version"],1)
        self.assertEqual(document["manifest"]["schema_version"],2)
        with ResearchRegistryStore.create(self.root) as store:
            self.assertTrue(self.register(store,manifest).created)
        with ResearchRegistryStore.open(self.root) as store:
            self.assertEqual(store.snapshot().entries[0].manifest,manifest)
            self.assertEqual(store.snapshot().entries[0].manifest.sha256,manifest.sha256)

    def test_exact_registration_retry_conflict_pin_and_clock(self):
        manifest = self.manifest
        with ResearchRegistryStore.create(self.root) as store:
            first = self.register(store)
            retry = self.register(store, now=self.now + timedelta(seconds=5))
            self.assertFalse(retry.created)
            self.assertEqual(retry.state, first.state)
            altered = replace(manifest, artifact_size=manifest.artifact_size + 1)
            with self.assertRaisesRegex(ModelRegistryError, "Conflicting immutable"):
                self.register(store, altered, now=self.now + timedelta(seconds=6))
            for pin in ("0" * 64, "A" * 64, "short", None):
                with self.subTest(pin=pin), self.assertRaises((TypeError, ValueError)):
                    store.register(manifest, expected_manifest_sha256=pin, now=self.now)
            with self.assertRaisesRegex(ModelRegistryError, "clock regressed"):
                self.register(store, now=self.now - timedelta(microseconds=1))
            self.revoke(store)
            with self.assertRaisesRegex(ModelRegistryError, "clock regressed"):
                self.register(store, now=self.now)
            self.assertFalse(self.register(store, now=self.now + timedelta(seconds=2)).created)
            with self.assertRaisesRegex(ModelRegistryError, "clock regressed"):
                self.revoke(store, now=self.now)

    def test_exact_revocation_retry_conflict_pin_and_unknown_model(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            first = self.revoke(store)
            retry = self.revoke(store, now=self.now + timedelta(seconds=5))
            self.assertFalse(retry.created)
            self.assertEqual(retry.state, first.state)
            with self.assertRaisesRegex(ModelRegistryError, "Conflicting immutable"):
                self.revoke(store, reason=RevocationReason.WITHDRAWN,
                            now=self.now + timedelta(seconds=6))
            with self.assertRaisesRegex(ModelRegistryError, "Conflicting immutable"):
                self.revoke(store, pin="0" * 64, now=self.now + timedelta(seconds=6))
            with self.assertRaisesRegex(ModelRegistryError, "Invalid registry revocation"):
                self.revoke(store, model_id="unknown-model", now=self.now + timedelta(seconds=2))
            with self.assertRaisesRegex(ModelRegistryError, "Invalid registry revocation"):
                self.revoke(store, version=2, now=self.now + timedelta(seconds=2))
            with self.assertRaises(TypeError):
                self.revoke(store, reason="retracted", now=self.now + timedelta(seconds=2))
            for model_id, version, pin, reason in (
                ("", 1, "a" * 64, RevocationReason.RETRACTED),
                ("model", 0, "a" * 64, RevocationReason.RETRACTED),
                ("model", True, "a" * 64, RevocationReason.RETRACTED),
                ("model", 1, "bad", RevocationReason.RETRACTED),
            ):
                with self.subTest(model_id=model_id, version=version, pin=pin):
                    with self.assertRaises(ValueError):
                        store.revoke(model_id=model_id, version=version,
                                     expected_manifest_sha256=pin, reason=reason, now=self.now)

    def test_version_lineage_scope_and_chronology_follow_registry_contract(self):
        first = self.manifest
        with ResearchRegistryStore.create(self.root) as store:
            wrong_first = material(version=2, predecessor=first.sha256)
            with self.assertRaisesRegex(ModelRegistryError, "version or chronology"):
                self.register(store, wrong_first["manifest"])
            self.register(store)
            wrong = material(version=2, predecessor="0" * 64)
            wrong["now"] = self.now + timedelta(seconds=1)
            with self.assertRaisesRegex(ModelRegistryError, "version or chronology"):
                store.register(wrong["manifest"],
                               expected_manifest_sha256=wrong["manifest"].sha256,
                               now=wrong["now"])
            second = material(version=2, predecessor=first.sha256)
            second["now"] = self.now + timedelta(seconds=1)
            created = store.register(second["manifest"],
                                     expected_manifest_sha256=second["manifest"].sha256,
                                     now=second["now"])
            self.assertTrue(created.created)
            self.assertEqual(len(created.state.entries), 2)
            third = material(version=3, predecessor=first.sha256)
            third["now"] = self.now + timedelta(seconds=2)
            with self.assertRaisesRegex(ModelRegistryError, "version or chronology"):
                store.register(third["manifest"],
                               expected_manifest_sha256=third["manifest"].sha256,
                               now=third["now"])
            earlier = replace(second["manifest"], version=3,
                              predecessor_sha256=second["manifest"].sha256,
                              created_at=first.created_at - timedelta(seconds=1))
            with self.assertRaisesRegex(ModelRegistryError, "version or chronology"):
                store.register(earlier, expected_manifest_sha256=earlier.sha256,
                               now=self.now + timedelta(seconds=2))
            before_creation = replace(second["manifest"], version=3,
                                      predecessor_sha256=second["manifest"].sha256,
                                      created_at=self.now + timedelta(seconds=3))
            with self.assertRaisesRegex(ModelRegistryError, "time do not match"):
                store.register(before_creation, expected_manifest_sha256=before_creation.sha256,
                               now=self.now + timedelta(seconds=2))

    def test_snapshot_rejects_registration_before_creation_and_revoked_successor(self):
        first = self.manifest
        with self.assertRaisesRegex(ModelRegistryError, "version or chronology"):
            RegistrySnapshot(entries=(RegistryEntry(
                first, first.created_at - timedelta(microseconds=1)),))

        successor = material(version=2, predecessor=first.sha256)["manifest"]
        first_entry = RegistryEntry(first, self.now)
        successor_entry = RegistryEntry(successor, self.now + timedelta(seconds=2))
        revocation = ModelRevocation(
            first.model_id, first.version, first.sha256, RevocationReason.RETRACTED,
            self.now + timedelta(seconds=1),
        )
        with self.assertRaisesRegex(ModelRegistryError, "follows revoked predecessor"):
            RegistrySnapshot(entries=(first_entry, successor_entry),
                             revocations=(revocation,))
        # A successor registered at the same instant as a revocation is not
        # later than the revocation under the registry's strict chronology rule.
        same_time_successor = RegistryEntry(successor, revocation.recorded_at)
        state = RegistrySnapshot(entries=(first_entry, same_time_successor),
                                 revocations=(revocation,))
        self.assertEqual(len(state.entries), 2)

    def test_revoked_lineage_blocks_successor_but_preserves_history(self):
        first = self.manifest
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            revoked = self.revoke(store)
            retry = self.register(store, now=self.now + timedelta(seconds=2))
            self.assertFalse(retry.created)
            self.assertEqual(retry.state, revoked.state)
            successor = material(version=2, predecessor=first.sha256)
            successor["now"] = self.now + timedelta(seconds=2)
            with self.assertRaisesRegex(ModelRegistryError, "revoked model lineage"):
                store.register(successor["manifest"],
                               expected_manifest_sha256=successor["manifest"].sha256,
                               now=successor["now"])
            self.assertEqual(store.snapshot().entries[0].manifest, first)
            self.assertEqual(len(store.snapshot().revocations), 1)

    def test_private_database_requirements_and_live_identity_guard(self):
        with self.assertRaises(ValueError):
            ResearchRegistryStore.create(Path("."))
        public = self.root / "public"
        public.mkdir(mode=0o700)
        os.chmod(public, 0o755)
        with self.assertRaises(ValueError):
            ResearchRegistryStore.create(public)
        private = self.root / "private"
        private.mkdir(mode=0o700)
        alias = self.root / "alias"
        alias.symlink_to(private, target_is_directory=True)
        with self.assertRaises(ValueError):
            ResearchRegistryStore.create(alias)
        connection = sqlite3.connect(":memory:")
        try:
            with self.assertRaises(TypeError):
                ResearchRegistryStore(private, connection)
        finally:
            connection.close()
        with ResearchRegistryStore.create(private) as store:
            path = store.database_path
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.register(store)
        with self.assertRaises(FileExistsError):
            ResearchRegistryStore.create(private)
        os.chmod(path, 0o644)
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(private)
        os.chmod(path, 0o600)
        with self.assertRaisesRegex(RegistryStoreError, "identity changed"):
            with ResearchRegistryStore.open(private) as store:
                retained = path.with_suffix(".retained")
                path.rename(retained)
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
                store.snapshot()

    def test_symlink_hardlink_and_schema_tamper_fail_open(self):
        with ResearchRegistryStore.create(self.root) as store:
            path = store.database_path
        with tempfile.TemporaryDirectory(prefix="registry-link-fixture-") as other_raw:
            other = Path(other_raw)
            alias = other / path.name
            alias.symlink_to(path)
            with self.assertRaises(RegistryStoreError):
                ResearchRegistryStore.open(other)
            alias.unlink()
            os.link(path, alias)
            with self.assertRaises(RegistryStoreError):
                ResearchRegistryStore.open(self.root)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE unexpected(payload TEXT)")
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(self.root)

    def test_corrupt_wires_indexes_and_revocation_pins_fail_open(self):
        for scenario in ("entry_pin", "entry_wire", "entry_time", "revoked_pin",
                         "revoked_reason", "revoked_time"):
            with self.subTest(scenario=scenario):
                directory = self.root / scenario
                directory.mkdir(mode=0o700)
                with ResearchRegistryStore.create(directory) as store:
                    self.register(store)
                    self.revoke(store)
                    path = store.database_path
                with sqlite3.connect(path) as db:
                    if scenario.startswith("entry"):
                        db.execute("DROP TRIGGER entries_no_update")
                        if scenario == "entry_pin":
                            db.execute("UPDATE entries SET manifest_sha256=?", ("0" * 64,))
                        elif scenario == "entry_wire":
                            x = b'{"schema_version":1}'
                            db.execute("UPDATE entries SET manifest_wire=?,wire_sha256=?",
                                       (x, sha256(x).hexdigest()))
                        else:
                            db.execute("UPDATE entries SET registered_at=?", ("not-a-time",))
                    else:
                        db.execute("DROP TRIGGER revocations_no_update")
                        if scenario == "revoked_pin":
                            db.execute("UPDATE revocations SET manifest_sha256=?", ("0" * 64,))
                        elif scenario == "revoked_reason":
                            db.execute("PRAGMA ignore_check_constraints=ON")
                            db.execute("UPDATE revocations SET reason=?", ("unknown",))
                        else:
                            db.execute("UPDATE revocations SET recorded_at=?", ("not-a-time",))
                with self.assertRaises(RegistryStoreError):
                    ResearchRegistryStore.open(directory)

    def test_rehashed_malformed_manifest_and_revocation_wires_rejected(self):
        valid_entry = _manifest_wire(self.manifest)
        document = json.loads(valid_entry)
        entry_cases = (
            b' ' + valid_entry,
            valid_entry.replace(b'"model_id":"model-fixture"',
                                b'"model_id":"model-fixture","model_id":"model-fixture"'),
            valid_entry.replace(b'"version":1', b'"version":1.0'),
            canonical_json(dict(document, kind="wrong")),
            canonical_json(dict(document, schema_version=2)),
            canonical_json(dict(document, manifest=dict(
                document["manifest"], unexpected=True))),
            canonical_json(dict(document, manifest=dict(
                document["manifest"], created_at="2026-01-01T00:00:00+00:00"))),
        )
        for index, raw in enumerate(entry_cases):
            with self.subTest(kind="entry", index=index):
                directory = self.root / f"entry-{index}"
                directory.mkdir(mode=0o700)
                with ResearchRegistryStore.create(directory) as store:
                    path = store.database_path
                    with sqlite3.connect(path) as db:
                        db.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?)",
                                   (self.manifest.model_id, self.manifest.version, 1,
                                    self.manifest.sha256, timestamp_text(self.now), raw,
                                    _entry_hash(raw,self.now,1)))
                with self.assertRaises(RegistryStoreError):
                    ResearchRegistryStore.open(directory)
        revocation_root = self.root / "revocation"
        revocation_root.mkdir(mode=0o700)
        with ResearchRegistryStore.create(revocation_root) as store:
            self.register(store)
            self.revoke(store)
            path = store.database_path
        with sqlite3.connect(path) as db:
            raw = db.execute("SELECT revocation_wire FROM revocations").fetchone()[0]
        revoked = json.loads(raw)
        revocation_cases = (
            canonical_json(dict(revoked, revocation=dict(
                revoked["revocation"], reason="unknown"))),
            canonical_json(dict(revoked, revocation=dict(
                revoked["revocation"], recorded_at="2026-01-01T00:00:01+00:00"))),
            canonical_json(dict(revoked, unexpected=True)),
        )
        for index, bad in enumerate(revocation_cases):
            with self.subTest(kind="revocation", index=index):
                directory = self.root / f"revocation-{index}"
                directory.mkdir(mode=0o700)
                with ResearchRegistryStore.create(directory) as store:
                    self.register(store)
                    self.revoke(store)
                    path = store.database_path
                db = sqlite3.connect(path)
                try:
                    trigger=db.execute("SELECT sql FROM sqlite_schema WHERE type='trigger' AND name='revocations_no_update'").fetchone()[0]
                    db.execute("DROP TRIGGER revocations_no_update")
                    db.execute("UPDATE revocations SET revocation_wire=?,wire_sha256=?",
                               (bad, _revocation_hash(bad,1)))
                    db.execute(trigger)
                    db.commit()
                finally:
                    db.close()
                with self.assertRaises(RegistryStoreError):
                    ResearchRegistryStore.open(directory)

    def test_wire_parser_bounds_escapes_and_timestamp_canonicality(self):
        escaped = canonical_json({"value": 'quote " slash \\ newline\n [ ] { }'})
        self.assertEqual(_parse(escaped), {"value": 'quote " slash \\ newline\n [ ] { }'})
        self.assertEqual(_parse(canonical_json({"a": {"b": {"c": 1}}})),
                         {"a": {"b": {"c": 1}}})

        malformed = (
            None,
            b"",
            b"\xff",
            b" " + canonical_json({"x": 1}),
            b"]",
            b"{",
            b'{"x":"unfinished}',
            b'{"a":{"b":{"c":{"d":1}}}}',
            b'{"x":' + b"1" * 21 + b"}",
            b'{"x":99999999999999999999}',
            b'{"x":-9999999999999999999}',
            b'{"x":1.0}',
            b'{"x":NaN}',
            b'{"x":1,"x":1}',
            b"x" * (_MAX_WIRE + 1),
        )
        for raw in malformed:
            with self.subTest(raw=raw if isinstance(raw, (bytes, type(None))) else type(raw)):
                with self.assertRaises((TypeError, ValueError, UnicodeDecodeError)):
                    _parse(raw)

        for value in (None, 1, True):
            with self.subTest(timestamp=value), self.assertRaises(ValueError):
                _timestamp(value)
        for value in ("2026-01-01T00:00:00+00:00",
                      "2026-01-01T00:00:00.000000+00:00",
                      "2026-01-01T01:00:00+01:00",
                      "not-a-time"):
            with self.subTest(timestamp=value), self.assertRaises(ValueError):
                _timestamp(value)
        self.assertEqual(_timestamp(timestamp_text(self.now)), self.now)

        with self.assertRaises(TypeError):
            _revocation_wire(object())

    def test_file_wal_schema_check_and_foreign_key_tamper_fail_open(self):
        for scenario in ("file", "wal", "row", "foreign_key", "app_id", "version",
                         "extra_trigger"):
            with self.subTest(scenario=scenario):
                directory = self.root / scenario
                directory.mkdir(mode=0o700)
                if scenario == "file":
                    path = directory / "research_registry.sqlite3"
                    path.write_bytes(b"not a SQLite database")
                    os.chmod(path, 0o600)
                else:
                    with ResearchRegistryStore.create(directory) as store:
                        path = store.database_path
                        if scenario != "foreign_key":
                            self.register(store)
                            self.revoke(store)
                    db = sqlite3.connect(path)
                    try:
                        if scenario == "wal":
                            self.assertEqual(
                                db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                        elif scenario == "row":
                            db.execute("PRAGMA ignore_check_constraints=ON")
                            raw = _manifest_wire(self.manifest)
                            db.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?)",
                                       ("invalid-row", 0, 2, "0" * 64,
                                        timestamp_text(self.now), raw,
                                        sha256(raw).hexdigest()))
                        elif scenario == "foreign_key":
                            db.execute("PRAGMA foreign_keys=OFF")
                            db.execute("INSERT INTO revocations VALUES(?,?,?,?,?,?,?,?)",
                                       ("orphan", 1, 1, "0" * 64, "rights-revoked",
                                        timestamp_text(self.now), b"{}",
                                        sha256(b"{}").hexdigest()))
                        elif scenario == "app_id":
                            db.execute("PRAGMA application_id=0")
                        elif scenario == "version":
                            db.execute("PRAGMA user_version=3")
                        else:
                            db.execute("CREATE TRIGGER extra AFTER INSERT ON entries "
                                       "BEGIN SELECT 1; END")
                        db.commit()
                    finally:
                        db.close()
                with self.assertRaises(RegistryStoreError):
                    ResearchRegistryStore.open(directory)

    def test_direct_rewrite_or_delete_of_registry_records_is_denied(self):
        with ResearchRegistryStore.create(self.root) as store:
            self.register(store)
            self.revoke(store)
            with sqlite3.connect(store.database_path) as db:
                for statement in (
                    "UPDATE entries SET version=2", "DELETE FROM entries",
                    "UPDATE revocations SET reason='candidate-withdrawn'",
                    "DELETE FROM revocations",
                ):
                    with self.subTest(statement=statement), self.assertRaises(
                            sqlite3.IntegrityError):
                        db.execute(statement)
            snapshot = store.snapshot()
            self.assertEqual(len(snapshot.entries), 1)
            self.assertEqual(len(snapshot.revocations), 1)

    def test_failed_insert_rolls_back_and_exact_retry_succeeds(self):
        with ResearchRegistryStore.create(self.root) as store:
            with patch.object(ResearchRegistryStore, "_insert_entry",
                              side_effect=sqlite3.OperationalError("fixture write failure")):
                with self.assertRaises(RegistryStoreError):
                    self.register(store)
            self.assertEqual(store.snapshot(), RegistrySnapshot())
        with ResearchRegistryStore.open(self.root) as store:
            self.assertEqual(store.snapshot(), RegistrySnapshot())
            self.assertTrue(self.register(store).created)
            with patch.object(ResearchRegistryStore, "_insert_revocation",
                              side_effect=sqlite3.OperationalError("fixture write failure")):
                with self.assertRaises(RegistryStoreError):
                    self.revoke(store)
            self.assertEqual(store.snapshot().revocations, ())
            self.assertEqual(len(store.snapshot().entries), 1)
        with ResearchRegistryStore.open(self.root) as store:
            self.assertTrue(self.revoke(store).created)
            self.assertEqual(len(store.snapshot().revocations), 1)

    def _race(self, directory, action):
        barrier = Barrier(2)

        def run(_):
            with ResearchRegistryStore.open(directory) as session:
                barrier.wait(timeout=5)
                try:
                    return action(session)
                except ModelRegistryError:
                    return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, (0, 1)))

    def test_concurrent_register_and_revoke_exact_once_or_conflict(self):
        private = self.root / "same"
        private.mkdir(mode=0o700)
        with ResearchRegistryStore.create(private):
            pass
        results = self._race(private, lambda session: self.register(session).created)
        self.assertCountEqual(results, (True, False))
        with ResearchRegistryStore.open(private) as store:
            self.assertEqual(len(store.snapshot().entries), 1)
        results = self._race(private, lambda session: self.revoke(session).created)
        self.assertCountEqual(results, (True, False))

        conflict = self.root / "conflict"
        conflict.mkdir(mode=0o700)
        with ResearchRegistryStore.create(conflict):
            pass
        altered = replace(self.manifest, artifact_size=self.manifest.artifact_size + 1)
        barrier = Barrier(2)

        def run_manifest(manifest):
            with ResearchRegistryStore.open(conflict) as session:
                barrier.wait(timeout=5)
                try:
                    return session.register(
                        manifest, expected_manifest_sha256=manifest.sha256,
                        now=self.now).created
                except ModelRegistryError:
                    return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run_manifest, (self.manifest, altered)))
        self.assertCountEqual(results, (True, "conflict"))

    def test_bounded_entries_and_stored_evidence_limit(self):
        base = self.manifest
        directory = self.root / "bounded"
        directory.mkdir(mode=0o700)
        with ResearchRegistryStore.create(directory) as store:
            path = store.database_path
        rows = []
        for index in range(_MAX_ENTRIES):
            manifest = replace(base, model_id=f"bound-{index:03d}")
            raw = _manifest_wire(manifest)
            rows.append((manifest.model_id, manifest.version, index + 1,
                         manifest.sha256, timestamp_text(self.now), raw,
                         _entry_hash(raw,self.now,index+1)))
        with sqlite3.connect(path) as db:
            db.executemany("INSERT INTO entries VALUES(?,?,?,?,?,?,?)", rows)
        with ResearchRegistryStore.open(directory) as store:
            self.assertEqual(len(store.snapshot().entries), _MAX_ENTRIES)
            extra = replace(base, model_id="bound-extra")
            with self.assertRaisesRegex(ModelRegistryError, "bound"):
                self.register(store, extra)
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA ignore_check_constraints=ON")
            manifest = replace(base, model_id="bound-overflow")
            raw = _manifest_wire(manifest)
            db.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?)",
                       (manifest.model_id, manifest.version, _MAX_ENTRIES + 1,
                        manifest.sha256, timestamp_text(self.now), raw,
                        _entry_hash(raw,self.now,_MAX_ENTRIES+1)))
        with self.assertRaises(RegistryStoreError):
            ResearchRegistryStore.open(directory)

    def test_revocation_journal_reaches_bound_and_refuses_another_record(self):
        directory = self.root / "revocation-bound"
        directory.mkdir(mode=0o700)
        manifests = tuple(
            replace(self.manifest, model_id=f"revoked-bound-{index:03d}")
            for index in range(_MAX_ENTRIES)
        )
        with ResearchRegistryStore.create(directory) as store:
            path = store.database_path
        registered_at = timestamp_text(self.now)
        revoked_at = timestamp_text(self.now + timedelta(seconds=1))
        entries = []
        revocations = []
        for position, manifest in enumerate(manifests, 1):
            manifest_wire = _manifest_wire(manifest)
            record = ModelRevocation(
                manifest.model_id, manifest.version, manifest.sha256,
                RevocationReason.RETRACTED, self.now + timedelta(seconds=1),
            )
            revocation_wire = _revocation_wire(record)
            entries.append((manifest.model_id, manifest.version, position,
                            manifest.sha256, registered_at, manifest_wire,
                            _entry_hash(manifest_wire,self.now,position)))
            revocations.append((record.model_id, record.version, position,
                                record.manifest_sha256, record.reason.value, revoked_at,
                                revocation_wire, _revocation_hash(revocation_wire,position)))
        with sqlite3.connect(path) as db:
            db.executemany("INSERT INTO entries VALUES(?,?,?,?,?,?,?)", entries)
            db.executemany("INSERT INTO revocations VALUES(?,?,?,?,?,?,?,?)", revocations)
        with ResearchRegistryStore.open(directory) as store:
            snapshot = store.snapshot()
            self.assertEqual(len(snapshot.entries), _MAX_ENTRIES)
            self.assertEqual(len(snapshot.revocations), _MAX_ENTRIES)
            with self.assertRaisesRegex(ModelRegistryError, "revocation bound"):
                store.revoke(
                    model_id="not-registered-at-full-cap", version=1,
                    expected_manifest_sha256="0" * 64,
                    reason=RevocationReason.RETRACTED,
                    now=self.now + timedelta(seconds=2),
                )
        with ResearchRegistryStore.open(directory) as store:
            self.assertEqual(len(store.snapshot().revocations), _MAX_ENTRIES)

    def test_invalid_typed_inputs_and_snapshot_validation(self):
        with self.assertRaises(TypeError):
            RegistryEntry({}, self.now)
        with self.assertRaises(ValueError):
            RegistryEntry(self.manifest, "not-a-time")
        for kwargs in ({"entries": []}, {"entries": (None,)}, {"revocations": []},
                       {"revocations": (object(),)}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ModelRegistryError):
                RegistrySnapshot(**kwargs)
        with ResearchRegistryStore.create(self.root) as store:
            with self.assertRaises(TypeError):
                store.register({}, expected_manifest_sha256="a" * 64, now=self.now)
            with self.assertRaises(ValueError):
                store.register(self.manifest, expected_manifest_sha256=self.manifest.sha256,
                               now="not-a-time")
            self.register(store)
            with self.assertRaises(ValueError):
                store.revoke(model_id=self.manifest.model_id, version=1,
                             expected_manifest_sha256="0" * 64,
                             reason=RevocationReason.RETRACTED,
                             now=self.now + timedelta(seconds=1))
            with self.assertRaises(ValueError):
                store.revoke(model_id=self.manifest.model_id, version=1,
                             expected_manifest_sha256=self.manifest.sha256,
                             reason=RevocationReason.RETRACTED,
                             now=self.now.replace(tzinfo=None))


if __name__ == "__main__":
    unittest.main()

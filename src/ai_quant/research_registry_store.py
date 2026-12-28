"""Private SQLite fixture for durable synthetic registry metadata and revocations.

Only typed model manifest metadata and the append-only revocation journal are
persisted. Opaque model artifacts, code and dataset observations are neither
stored nor deserialized or executed. The existing research_model_registry
version lineage, scope/stream continuity, chronology and revocation semantics
are enforced over the persisted metadata using exact SHA-256 evidence pins.

A caller must independently validate full model evidence before presenting its
manifest metadata here. This fixture detects inconsistent or tampered stored
metadata, not authenticated provenance or a local owner who coherently
rewrites metadata and hashes. A separately retained expected registry digest
can detect a stale valid snapshot on open or read; without that independent
pin, coherent rollback remains outside this fixture's guarantees. No training,
service or promotion is performed.
"""

from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from datetime import datetime
from enum import Enum
from functools import lru_cache
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.market_data import SyntheticStream
from ai_quant.research_model_registry import (
    ModelManifest, ModelRegistryError, ModelRevocation, RevocationReason,
)

_MAX_ENTRIES = 128
_MAX_WIRE = 4096
_MAX_DB_BYTES = 64 * 1024 * 1024
_FILENAME = "research_registry.sqlite3"
_APPLICATION_ID = 0x41515253
# Version 2 binds registration time and both journal positions into the stored
# evidence hashes. Earlier fixtures are not silently migrated or trusted.
_STORE_VERSION = 2
_FACTORY_TOKEN = object()
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SCHEMA = (
    """CREATE TABLE entries(
        model_id TEXT NOT NULL CHECK(length(model_id) BETWEEN 1 AND 64),
        version INTEGER NOT NULL CHECK(version BETWEEN 1 AND 9223372036854775807),
        position INTEGER NOT NULL UNIQUE CHECK(position BETWEEN 1 AND 128),
        manifest_sha256 TEXT NOT NULL UNIQUE CHECK(length(manifest_sha256)=64),
        registered_at TEXT NOT NULL,
        manifest_wire BLOB NOT NULL CHECK(length(manifest_wire) BETWEEN 1 AND 4096),
        wire_sha256 TEXT NOT NULL CHECK(length(wire_sha256)=64),
        PRIMARY KEY(model_id,version)
    ) STRICT""",
    """CREATE TABLE revocations(
        model_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version BETWEEN 1 AND 9223372036854775807),
        position INTEGER NOT NULL UNIQUE CHECK(position BETWEEN 1 AND 128),
        manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64),
        reason TEXT NOT NULL CHECK(reason IN
            ('evidence-retracted','rights-revoked','candidate-withdrawn')),
        recorded_at TEXT NOT NULL,
        revocation_wire BLOB NOT NULL CHECK(length(revocation_wire) BETWEEN 1 AND 4096),
        wire_sha256 TEXT NOT NULL CHECK(length(wire_sha256)=64),
        PRIMARY KEY(model_id,version),
        FOREIGN KEY(model_id,version) REFERENCES entries(model_id,version)
    ) STRICT""",
    """CREATE TRIGGER entries_no_update BEFORE UPDATE ON entries
        BEGIN SELECT RAISE(ABORT,'immutable research registry entry'); END""",
    """CREATE TRIGGER entries_no_delete BEFORE DELETE ON entries
        BEGIN SELECT RAISE(ABORT,'immutable research registry entry'); END""",
    """CREATE TRIGGER revocations_no_update BEFORE UPDATE ON revocations
        BEGIN SELECT RAISE(ABORT,'immutable research registry revocation'); END""",
    """CREATE TRIGGER revocations_no_delete BEFORE DELETE ON revocations
        BEGIN SELECT RAISE(ABORT,'immutable research registry revocation'); END""",
)


class RegistryStoreError(RuntimeError):
    """Corrupt, unavailable or inconsistent private fixture storage."""


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """Immutable stored manifest metadata and its durable registration clock."""

    manifest: ModelManifest
    registered_at: datetime

    def __post_init__(self) -> None:
        if type(self.manifest) is not ModelManifest:
            raise TypeError("Validated model manifest required")
        object.__setattr__(self, "registered_at", utc_time(self.registered_at))


@dataclass(frozen=True, slots=True)
class RegistrySnapshot:
    """Bounded metadata-only view matching ModelRegistry ordering and digest."""

    entries: tuple[RegistryEntry, ...] = ()
    revocations: tuple[ModelRevocation, ...] = ()

    def __post_init__(self) -> None:
        if (type(self.entries) is not tuple
                or len(self.entries) > _MAX_ENTRIES
                or any(type(entry) is not RegistryEntry for entry in self.entries)
                or type(self.revocations) is not tuple
                or len(self.revocations) > _MAX_ENTRIES
                or any(type(record) is not ModelRevocation
                       for record in self.revocations)):
            raise ModelRegistryError("Bounded immutable registry evidence required")
        _validate_metadata(self.entries, self.revocations)

    @property
    def last_changed_at(self) -> datetime | None:
        times = tuple(entry.registered_at for entry in self.entries) + tuple(
            record.recorded_at for record in self.revocations)
        return max(times, default=None)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-model-registry-v1",
            "entries": [[entry.manifest.sha256, entry.registered_at]
                        for entry in self.entries],
            "revocations": [[item.model_id, item.version, item.manifest_sha256,
                             item.reason.value, item.recorded_at]
                            for item in self.revocations],
        })


@dataclass(frozen=True, slots=True)
class RegistryMutation:
    created: bool
    state: RegistrySnapshot


def _validate_metadata(entries: tuple[RegistryEntry, ...],
                       revocations: tuple[ModelRevocation, ...]) -> None:
    """Apply ModelRegistry metadata ordering and lineage invariants exactly."""
    latest = {}
    by_key = {}
    previous_time = None
    for entry in entries:
        manifest = entry.manifest
        if entry.registered_at < manifest.created_at:
            raise ModelRegistryError("Invalid registry version or chronology")
        prior = latest.get(manifest.model_id)
        if (previous_time is not None and entry.registered_at < previous_time
                or prior is None and manifest.version != 1
                or prior is not None and (
                    manifest.version != prior.manifest.version + 1
                    or manifest.predecessor_sha256 != prior.manifest.sha256
                    or manifest.scope != prior.manifest.scope
                    or manifest.stream.venue != prior.manifest.stream.venue
                    or manifest.stream.instrument != prior.manifest.stream.instrument
                    or manifest.created_at < prior.manifest.created_at)):
            raise ModelRegistryError("Invalid registry version or chronology")
        latest[manifest.model_id] = entry
        by_key[(manifest.model_id, manifest.version)] = entry
        previous_time = entry.registered_at
    previous_time = None
    seen = set()
    for record in revocations:
        key = (record.model_id, record.version)
        existing = by_key.get(key)
        if (existing is None or key in seen
                or record.manifest_sha256 != existing.manifest.sha256
                or record.recorded_at < existing.registered_at
                or previous_time is not None and record.recorded_at < previous_time):
            raise ModelRegistryError("Invalid registry revocation evidence")
        if any(entry.manifest.model_id == record.model_id
               and entry.manifest.version > record.version
               and entry.registered_at > record.recorded_at for entry in entries):
            raise ModelRegistryError("New model version follows revoked predecessor")
        seen.add(key)
        previous_time = record.recorded_at


def _private_directory(directory: Path) -> Path:
    path = Path(directory)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Explicit canonical private fixture directory required")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Registry fixture directory must be owner-only mode 0700")
    return path


def _private_file(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > _MAX_DB_BYTES):
        raise RegistryStoreError("Registry fixture database is not a bounded private regular file")
    return info


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _wire_hash(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _entry_hash(raw: bytes, registered_at: datetime, position: int) -> str:
    """Bind canonical manifest wire and immutable entry metadata."""
    return canonical_hash({
        "kind": "synthetic-registry-entry-v2", "manifest_wire_sha256": _wire_hash(raw),
        "registered_at": registered_at, "position": position,
    })


def _revocation_hash(raw: bytes, position: int) -> str:
    """Bind canonical revocation wire and its immutable journal position."""
    return canonical_hash({
        "kind": "synthetic-registry-revocation-v2", "revocation_wire_sha256": _wire_hash(raw),
        "position": position,
    })


def _check_snapshot_pin(state: RegistrySnapshot, expected: str | None) -> None:
    if expected is not None:
        _digest(expected)
        if not hmac.compare_digest(state.sha256, expected):
            raise RegistryStoreError("Independent registry snapshot digest mismatch")


def _manifest_wire(manifest: ModelManifest) -> bytes:
    if type(manifest) is not ModelManifest:
        raise TypeError("Validated model manifest required")
    return canonical_json({
        "schema_version": 1,
        "kind": "synthetic_model_manifest",
        "manifest": {
            "schema_version": manifest.schema_version,
            "model_id": manifest.model_id,
            "version": manifest.version,
            "predecessor_sha256": manifest.predecessor_sha256,
            "scope": {"sleeve": manifest.scope.sleeve,
                      "environment": manifest.scope.environment.value},
            "stream": {"dataset_id": manifest.stream.dataset_id,
                       "venue": manifest.stream.venue,
                       "instrument": manifest.stream.instrument},
            "dataset_sha256": manifest.dataset_sha256,
            "feature_schema_sha256": manifest.feature_schema_sha256,
            "code_sha256": manifest.code_sha256,
            "artifact_sha256": manifest.artifact_sha256,
            "artifact_size": manifest.artifact_size,
            "rights_sha256": manifest.rights_sha256,
            "plan_sha256": manifest.plan_sha256,
            "split_sha256": manifest.split_sha256,
            "training_sha256": manifest.training_sha256,
            "holdout_sha256": manifest.holdout_sha256,
            "created_at": manifest.created_at,
        },
    })


def _revocation_wire(record: ModelRevocation) -> bytes:
    if type(record) is not ModelRevocation:
        raise TypeError("Validated model revocation required")
    return canonical_json({
        "schema_version": 1,
        "kind": "synthetic_model_revocation",
        "revocation": {
            "model_id": record.model_id,
            "version": record.version,
            "manifest_sha256": record.manifest_sha256,
            "reason": record.reason.value,
            "recorded_at": record.recorded_at,
        },
    })


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate registry wire key")
        result[key] = value
    return result


def _integer(value):
    if len(value) > 20:
        raise ValueError("Registry wire integer too large")
    parsed = int(value)
    if not -(2**63) <= parsed <= 2**63 - 1:
        raise ValueError("Registry wire integer outside signed 64-bit range")
    return parsed


def _reject_number(_):
    raise ValueError("Unsupported registry wire number")


def _parse(raw: bytes):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_WIRE:
        raise ValueError("Registry wire record outside supported size bounds")
    text = raw.decode("utf-8", errors="strict")
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > 3:
                raise ValueError("Registry wire nesting exceeds supported bound")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced registry wire record")
    if depth or quoted:
        raise ValueError("Incomplete registry wire record")
    value = json.loads(text, object_pairs_hook=_unique, parse_int=_integer,
                       parse_float=_reject_number, parse_constant=_reject_number)
    if canonical_json(value) != raw:
        raise ValueError("Registry wire record is not canonical")
    return value


def _fields(value, names):
    if type(value) is not dict or set(value) != set(names):
        raise ValueError("Unexpected registry wire fields")


def _timestamp(value):
    if type(value) is not str:
        raise ValueError("Explicit UTC registry timestamp required")
    parsed = utc_time(datetime.fromisoformat(value))
    if json.loads(canonical_json(parsed)) != value:
        raise ValueError("Noncanonical registry timestamp")
    return parsed


def _timestamp_text(value: datetime) -> str:
    return json.loads(canonical_json(value))


def _read_manifest(raw: bytes) -> ModelManifest:
    value = _parse(raw)
    _fields(value, ("schema_version", "kind", "manifest"))
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "synthetic_model_manifest"):
        raise ValueError("Unsupported model manifest wire schema")
    body = value["manifest"]
    _fields(body, (field.name for field in fields(ModelManifest)))
    scope = body["scope"]
    _fields(scope, ("sleeve", "environment"))
    stream = body["stream"]
    _fields(stream, ("dataset_id", "venue", "instrument"))
    manifest = ModelManifest(
        body["schema_version"], body["model_id"], body["version"],
        body["predecessor_sha256"],
        Scope(scope["sleeve"], Environment(scope["environment"])),
        SyntheticStream(stream["dataset_id"], stream["venue"], stream["instrument"]),
        body["dataset_sha256"], body["feature_schema_sha256"], body["code_sha256"],
        body["artifact_sha256"], body["artifact_size"], body["rights_sha256"],
        body["plan_sha256"], body["split_sha256"], body["training_sha256"],
        body["holdout_sha256"], _timestamp(body["created_at"]),
    )
    if _manifest_wire(manifest) != raw:
        raise ValueError("Model manifest did not round-trip exactly")
    return manifest


def _read_revocation(raw: bytes) -> ModelRevocation:
    value = _parse(raw)
    _fields(value, ("schema_version", "kind", "revocation"))
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "synthetic_model_revocation"):
        raise ValueError("Unsupported model revocation wire schema")
    body = value["revocation"]
    _fields(body, (field.name for field in fields(ModelRevocation)))
    record = ModelRevocation(
        body["model_id"], body["version"], body["manifest_sha256"],
        RevocationReason(body["reason"]), _timestamp(body["recorded_at"]),
    )
    if _revocation_wire(record) != raw:
        raise ValueError("Model revocation did not round-trip exactly")
    return record


def _schema_rows(conn):
    return tuple(tuple(row) for row in conn.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema "
        "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"
    ))


@lru_cache(maxsize=1)
def _expected_schema():
    with sqlite3.connect(":memory:") as conn:
        for statement in _SCHEMA:
            conn.execute(statement)
        result = _schema_rows(conn)
    conn.close()
    return result


class ResearchRegistryStore:
    """Explicit private fixture file; one context-managed session per caller."""

    def __init__(self, directory: Path, connection: sqlite3.Connection, *, _token=None):
        if _token is not _FACTORY_TOKEN:
            raise TypeError("Use create/open for an explicit private registry fixture")
        self.database_path = directory / _FILENAME
        info = _private_file(self.database_path)
        self._identity = (info.st_dev, info.st_ino)
        self._conn = connection

    @classmethod
    def create(cls, directory: Path) -> "ResearchRegistryStore":
        path = _private_directory(directory)
        file = path / _FILENAME
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return cls._connect(path, initialize=True)

    @classmethod
    def open(cls, directory: Path, *, expected_registry_sha256: str | None = None
             ) -> "ResearchRegistryStore":
        return cls._connect(_private_directory(directory), initialize=False,
                            expected_registry_sha256=expected_registry_sha256)

    @classmethod
    def _connect(cls, directory: Path, *, initialize: bool,
                 expected_registry_sha256: str | None = None) -> "ResearchRegistryStore":
        file = directory / _FILENAME
        _private_file(file)
        conn = None
        try:
            conn = sqlite3.connect(file.as_uri() + "?mode=rw", uri=True,
                                   isolation_level=None, timeout=3)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            if (conn.execute("PRAGMA synchronous").fetchone()[0] != 2
                    or conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1
                    or conn.execute("PRAGMA trusted_schema").fetchone()[0] != 0):
                raise RegistryStoreError("Registry fixture connection safeguards unavailable")
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise RegistryStoreError("Unexpected registry fixture journal mode")
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            pages = _MAX_DB_BYTES // page_size
            if conn.execute("PRAGMA max_page_count=%d" % pages).fetchone()[0] > pages:
                raise RegistryStoreError("Registry fixture exceeds database page bound")
            store = cls(directory, conn, _token=_FACTORY_TOKEN)
            if initialize:
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    conn.execute(statement)
                conn.execute("PRAGMA application_id=%d" % _APPLICATION_ID)
                conn.execute("PRAGMA user_version=%d" % _STORE_VERSION)
                conn.commit()
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            with store._transaction(writing=False):
                if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise RegistryStoreError("Registry fixture database integrity check failed")
                if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RegistryStoreError("Registry fixture foreign key evidence inconsistent")
                _check_snapshot_pin(store._load_snapshot(), expected_registry_sha256)
            return store
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            raise RegistryStoreError(
                "Unable to open or initialize private registry fixture") from exc
        except Exception:
            if conn is not None:
                conn.close()
            raise

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "ResearchRegistryStore":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    @contextmanager
    def _transaction(self, *, writing: bool):
        try:
            try:
                _private_directory(self.database_path.parent)
            except (OSError, ValueError) as exc:
                raise RegistryStoreError("Registry fixture directory is no longer private") from exc
            info = _private_file(self.database_path)
            if (info.st_dev, info.st_ino) != self._identity:
                raise RegistryStoreError("Registry fixture database identity changed")
            self._conn.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
            if (self._conn.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                    or self._conn.execute("PRAGMA user_version").fetchone()[0] != _STORE_VERSION
                    or _schema_rows(self._conn) != _expected_schema()):
                raise RegistryStoreError("Unexpected registry fixture schema")
            yield
            self._conn.commit()
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise RegistryStoreError("Private registry fixture transaction failed") from exc
        except Exception:
            self._conn.rollback()
            raise

    def _load_snapshot(self) -> RegistrySnapshot:
        try:
            rows = self._conn.execute(
                """SELECT model_id,version,position,manifest_sha256,registered_at,wire_sha256,
                   CASE WHEN length(manifest_wire)<=? THEN manifest_wire END AS manifest_wire
                   FROM entries ORDER BY position LIMIT ?""",
                (_MAX_WIRE, _MAX_ENTRIES + 1),
            ).fetchall()
            if len(rows) > _MAX_ENTRIES:
                raise ValueError("Registry metadata exceeds stored entry bounds")
            entries = []
            for index, row in enumerate(rows, 1):
                if row["position"] != index:
                    raise ValueError("Registry entry position mismatch")
                raw = row["manifest_wire"]
                manifest = _read_manifest(raw)
                registered_at = _timestamp(row["registered_at"])
                if (manifest.model_id != row["model_id"]
                        or manifest.version != row["version"]
                        or manifest.sha256 != row["manifest_sha256"]
                        or _entry_hash(raw, registered_at, index) != row["wire_sha256"]):
                    raise ValueError("Registry entry identity or digest mismatch")
                entries.append(RegistryEntry(manifest, registered_at))
            rows = self._conn.execute(
                """SELECT model_id,version,position,manifest_sha256,reason,recorded_at,
                   wire_sha256,
                   CASE WHEN length(revocation_wire)<=? THEN revocation_wire END
                       AS revocation_wire
                   FROM revocations ORDER BY position LIMIT ?""",
                (_MAX_WIRE, _MAX_ENTRIES + 1),
            ).fetchall()
            if len(rows) > _MAX_ENTRIES:
                raise ValueError("Registry journal exceeds stored revocation bounds")
            revocations = []
            for index, row in enumerate(rows, 1):
                if row["position"] != index:
                    raise ValueError("Registry revocation position mismatch")
                raw = row["revocation_wire"]
                record = _read_revocation(raw)
                recorded_at = _timestamp(row["recorded_at"])
                if (record.model_id != row["model_id"]
                        or record.version != row["version"]
                        or record.manifest_sha256 != row["manifest_sha256"]
                        or record.reason.value != row["reason"]
                        or record.recorded_at != recorded_at
                        or _revocation_hash(raw, index) != row["wire_sha256"]):
                    raise ValueError("Registry revocation identity or digest mismatch")
                revocations.append(record)
            return RegistrySnapshot(tuple(entries), tuple(revocations))
        except (TypeError, ValueError) as exc:
            raise RegistryStoreError(
                "Inconsistent registry metadata or revocation journal") from exc

    def snapshot(self, *, expected_registry_sha256: str | None = None) -> RegistrySnapshot:
        with self._transaction(writing=False):
            state = self._load_snapshot()
            _check_snapshot_pin(state, expected_registry_sha256)
            return state

    def _insert_entry(self, entry: RegistryEntry, raw: bytes, position: int) -> None:
        self._conn.execute(
            "INSERT INTO entries VALUES(?,?,?,?,?,?,?)",
            (entry.manifest.model_id, entry.manifest.version, position,
             entry.manifest.sha256, _timestamp_text(entry.registered_at), raw,
             _entry_hash(raw, entry.registered_at, position)),
        )

    def _insert_revocation(self, record: ModelRevocation, raw: bytes, position: int) -> None:
        self._conn.execute(
            "INSERT INTO revocations VALUES(?,?,?,?,?,?,?,?)",
            (record.model_id, record.version, position, record.manifest_sha256,
             record.reason.value, _timestamp_text(record.recorded_at), raw,
             _revocation_hash(raw, position)),
        )

    def register(self, manifest: ModelManifest, *, expected_manifest_sha256: str,
                 now: datetime) -> RegistryMutation:
        raw = _manifest_wire(manifest)
        checked = utc_time(now)
        _digest(expected_manifest_sha256)
        if not hmac.compare_digest(manifest.sha256, expected_manifest_sha256):
            raise ModelRegistryError("Expected model manifest differs from evidence")
        with self._transaction(writing=True):
            current = self._load_snapshot()
            if current.last_changed_at is not None and checked < current.last_changed_at:
                raise ModelRegistryError("Registry change clock regressed")
            if checked < manifest.created_at:
                raise ModelRegistryError("Registration bytes or time do not match manifest")
            for existing in current.entries:
                if ((existing.manifest.model_id, existing.manifest.version)
                        == (manifest.model_id, manifest.version)):
                    if existing.manifest != manifest:
                        raise ModelRegistryError("Conflicting immutable model version")
                    return RegistryMutation(False, current)
            if any(item.model_id == manifest.model_id and item.version <= manifest.version
                   for item in current.revocations):
                raise ModelRegistryError("A revoked model lineage cannot acquire a new version")
            if len(current.entries) >= _MAX_ENTRIES:
                raise ModelRegistryError("Research registry entry bound exceeded")
            entry = RegistryEntry(manifest, checked)
            candidate = RegistrySnapshot(current.entries + (entry,), current.revocations)
            self._insert_entry(entry, raw, len(candidate.entries))
            if self._load_snapshot() != candidate:
                raise RegistryStoreError("Registry registration reload mismatch")
            return RegistryMutation(True, candidate)

    def revoke(self, *, model_id: str, version: int, expected_manifest_sha256: str,
               reason: RevocationReason, now: datetime) -> RegistryMutation:
        checked = utc_time(now)
        record = ModelRevocation(model_id, version, expected_manifest_sha256, reason, checked)
        with self._transaction(writing=True):
            current = self._load_snapshot()
            if current.last_changed_at is not None and checked < current.last_changed_at:
                raise ModelRegistryError("Registry change clock regressed")
            for existing in current.revocations:
                if ((existing.model_id, existing.version)
                        == (record.model_id, record.version)):
                    if replace(record, recorded_at=existing.recorded_at) != existing:
                        raise ModelRegistryError("Conflicting immutable model revocation")
                    return RegistryMutation(False, current)
            if len(current.revocations) >= _MAX_ENTRIES:
                raise ModelRegistryError("Research registry revocation bound exceeded")
            candidate = RegistrySnapshot(current.entries, current.revocations + (record,))
            self._insert_revocation(record, _revocation_wire(record),
                                    len(candidate.revocations))
            if self._load_snapshot() != candidate:
                raise RegistryStoreError("Registry revocation reload mismatch")
            return RegistryMutation(True, candidate)

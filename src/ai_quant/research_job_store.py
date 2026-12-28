"""Private SQLite fixture for durable synthetic research job evidence.

Only explicit PAPER/HISTORICAL research requests and typed control events
are accepted. SQLite transactions serialize admission and append, including
the terminal logical artifact receipt; every read reconstructs typed replay.
No actual workers, artifact files, network, services or financial state
are accessed. A caller supplies the deterministic observation clock, actor
identities and synthetic dataset digests; authentication, trusted time,
external artifact publication and production durability remain unqualified.
A malicious local database owner can rewrite coherent evidence and its hashes;
the fixture detects inconsistency, not externally authenticated provenance.
"""

from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import datetime
from enum import Enum
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from uuid import UUID

from ai_quant.contracts import canonical_json
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.research_jobs import (
    ArtifactPublication, FailureCode, JobEvent, JobEventKind, JobKind,
    JobSnapshot, ResearchRequest, replay_job,
)

_MAX_WIRE = 4096
_MAX_JOBS = 1000
_MAX_EVENTS = 10000
_MAX_DB_BYTES = 64 * 1024 * 1024
_FILENAME = "research_jobs.sqlite3"
_APPLICATION_ID = 0x41514A42
_FACTORY_TOKEN = object()
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SCHEMA = (
    """CREATE TABLE jobs(
        job_id TEXT PRIMARY KEY NOT NULL,
        request_digest TEXT NOT NULL UNIQUE CHECK(length(request_digest)=64),
        idempotency_digest TEXT NOT NULL UNIQUE CHECK(length(idempotency_digest)=64),
        request_wire BLOB NOT NULL CHECK(length(request_wire) BETWEEN 1 AND 4096),
        admitted_at TEXT NOT NULL,
        journal_count INTEGER NOT NULL CHECK(journal_count BETWEEN 0 AND 10000),
        journal_digest TEXT NOT NULL CHECK(length(journal_digest)=64)
    ) STRICT""",
    """CREATE TABLE events(
        event_id TEXT PRIMARY KEY NOT NULL,
        job_id TEXT NOT NULL REFERENCES jobs(job_id),
        sequence INTEGER NOT NULL CHECK(sequence BETWEEN 1 AND 10000),
        event_wire BLOB NOT NULL CHECK(length(event_wire) BETWEEN 1 AND 4096),
        event_digest TEXT NOT NULL CHECK(length(event_digest)=64),
        UNIQUE(job_id,sequence), UNIQUE(job_id,event_id)
    ) STRICT""",
    """CREATE TABLE publications(
        job_id TEXT PRIMARY KEY NOT NULL REFERENCES jobs(job_id),
        event_id TEXT NOT NULL UNIQUE,
        publication_wire BLOB NOT NULL CHECK(length(publication_wire) BETWEEN 1 AND 4096),
        publication_digest TEXT NOT NULL CHECK(length(publication_digest)=64),
        FOREIGN KEY(job_id,event_id) REFERENCES events(job_id,event_id)
    ) STRICT""",
    """CREATE TRIGGER jobs_request_immutable BEFORE UPDATE OF
        job_id,request_digest,idempotency_digest,request_wire,admitted_at ON jobs
        BEGIN SELECT RAISE(ABORT,'immutable research request'); END""",
    """CREATE TRIGGER jobs_no_delete BEFORE DELETE ON jobs
        BEGIN SELECT RAISE(ABORT,'immutable research request'); END""",
    """CREATE TRIGGER events_no_update BEFORE UPDATE ON events
        BEGIN SELECT RAISE(ABORT,'immutable research event'); END""",
    """CREATE TRIGGER events_no_delete BEFORE DELETE ON events
        BEGIN SELECT RAISE(ABORT,'immutable research event'); END""",
    """CREATE TRIGGER publications_no_update BEFORE UPDATE ON publications
        BEGIN SELECT RAISE(ABORT,'immutable research publication'); END""",
    """CREATE TRIGGER publications_no_delete BEFORE DELETE ON publications
        BEGIN SELECT RAISE(ABORT,'immutable research publication'); END""",
)


class ResearchStoreError(RuntimeError):
    """Corrupt, unavailable or inconsistent private fixture storage."""


@dataclass(frozen=True, slots=True)
class ResearchMutation:
    created: bool
    state: JobSnapshot


def _private_directory(directory: Path) -> Path:
    path = Path(directory)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Explicit canonical private fixture directory required")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Research fixture directory must be owner-only mode 0700")
    return path


def _private_file(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > _MAX_DB_BYTES):
        raise ResearchStoreError("Research fixture database is not a bounded private regular file")
    return info


def _identifier(value: str) -> str:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Canonical non-nil research UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Canonical non-nil research UUID required")
    return value


def _digest(value: str) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical research SHA-256 digest required")
    return value


def _wire_hash(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _plain(value):
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if isinstance(value, Enum):
        return value.value
    if type(value) in (ResearchRequest, JobEvent, ArtifactPublication):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    return value


def _request_wire(request: ResearchRequest) -> bytes:
    if type(request) is not ResearchRequest:
        raise TypeError("Validated research request required")
    return canonical_json({
        "schema_version": 1, "kind": "synthetic_research_request", "dataset_origin": "synthetic",
        "request": _plain(request), "idempotency_digest": request.idempotency_digest,
    })


def _event_wire(event: JobEvent) -> bytes:
    if type(event) is not JobEvent:
        raise TypeError("Validated research event required")
    return canonical_json({"schema_version": 1, "event": _plain(event)})


def _publication_wire(publication: ArtifactPublication) -> bytes:
    return canonical_json({"schema_version": 1, "publication": _plain(publication)})


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate research wire key")
        result[key] = value
    return result


def _integer(value):
    if len(value) > 20:
        raise ValueError("Research wire integer too large")
    parsed = int(value)
    if not -(2**63) <= parsed <= 2**63 - 1:
        raise ValueError("Research wire integer outside signed 64-bit range")
    return parsed


def _reject_number(_):
    raise ValueError("Unsupported research wire number")


def _parse(raw: bytes):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_WIRE:
        raise ValueError("Research wire record outside supported size bounds")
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
                raise ValueError("Research wire nesting exceeds supported bound")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced research wire record")
    if depth or quoted:
        raise ValueError("Incomplete research wire record")
    value = json.loads(text, object_pairs_hook=_unique, parse_int=_integer,
                       parse_float=_reject_number, parse_constant=_reject_number)
    if canonical_json(value) != raw:
        raise ValueError("Research wire record is not canonical")
    return value


def _fields(value, names):
    if type(value) is not dict or set(value) != set(names):
        raise ValueError("Unexpected research wire fields")


def _timestamp(value):
    if type(value) is not str:
        raise ValueError("Explicit UTC research timestamp required")
    parsed = utc_time(datetime.fromisoformat(value))
    if json.loads(canonical_json(parsed)) != value:
        raise ValueError("Noncanonical research timestamp")
    return parsed


def _read_request(raw: bytes) -> ResearchRequest:
    value = _parse(raw)
    _fields(value, ("schema_version", "kind", "dataset_origin", "request", "idempotency_digest"))
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "synthetic_research_request" or value["dataset_origin"] != "synthetic"):
        raise ValueError("Unsupported research request schema")
    body = value["request"]
    _fields(body, (field.name for field in fields(ResearchRequest)))
    scope = body["scope"]
    _fields(scope, ("sleeve", "environment"))
    request = ResearchRequest(
        body["job_id"], body["owner_id"], Scope(scope["sleeve"], Environment(scope["environment"])),
        JobKind(body["kind"]), body["dataset_digest"], body["protocol_digest"],
        body["idempotency_key"], _timestamp(body["created_at"]), _timestamp(body["deadline_at"]),
        body["lease_seconds"], body["max_attempts"],
    )
    if _request_wire(request) != raw or request.idempotency_digest != value["idempotency_digest"]:
        raise ValueError("Research request did not round-trip exactly")
    return request


def _read_event(raw: bytes) -> JobEvent:
    value = _parse(raw)
    _fields(value, ("schema_version", "event"))
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("Unsupported research event schema")
    body = value["event"]
    _fields(body, (field.name for field in fields(JobEvent)))
    failure = None if body["failure_code"] is None else FailureCode(body["failure_code"])
    event = JobEvent(
        body["event_id"], body["job_id"], body["request_digest"], body["sequence"],
        _timestamp(body["observed_at"]), JobEventKind(body["kind"]), body["actor_id"],
        body["fence_epoch"], body["artifact_digest"], failure,
    )
    if _event_wire(event) != raw:
        raise ValueError("Research event did not round-trip exactly")
    return event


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


class ResearchJobStore:
    """Explicit private fixture file; one context-managed session per caller."""

    def __init__(self, directory: Path, connection: sqlite3.Connection, *, _token=None):
        if _token is not _FACTORY_TOKEN:
            raise TypeError("Use create/open for an explicit private research fixture")
        self.database_path = directory / _FILENAME
        info = _private_file(self.database_path)
        self._identity = (info.st_dev, info.st_ino)
        self._conn = connection

    @classmethod
    def create(cls, directory: Path) -> "ResearchJobStore":
        path = _private_directory(directory)
        file = path / _FILENAME
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return cls._connect(path, initialize=True)

    @classmethod
    def open(cls, directory: Path) -> "ResearchJobStore":
        return cls._connect(_private_directory(directory), initialize=False)

    @classmethod
    def _connect(cls, directory: Path, *, initialize: bool) -> "ResearchJobStore":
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
                raise ResearchStoreError("Research fixture connection safeguards unavailable")
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ResearchStoreError("Unexpected research fixture journal mode")
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            if conn.execute("PRAGMA max_page_count=%d" % (_MAX_DB_BYTES // page_size)).fetchone()[0] > _MAX_DB_BYTES // page_size:
                raise ResearchStoreError("Research fixture exceeds database page bound")
            store = cls(directory, conn, _token=_FACTORY_TOKEN)
            if initialize:
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    conn.execute(statement)
                conn.execute("PRAGMA application_id=%d" % _APPLICATION_ID)
                conn.execute("PRAGMA user_version=1")
                conn.commit()
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            with store._transaction(writing=False):
                if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise ResearchStoreError("Research fixture database integrity check failed")
                if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ResearchStoreError("Research fixture foreign key evidence inconsistent")
                jobs = conn.execute("SELECT job_id FROM jobs ORDER BY job_id LIMIT ?",
                                    (_MAX_JOBS + 1,)).fetchall()
                if len(jobs) > _MAX_JOBS or conn.execute(
                        "SELECT count(*) FROM events").fetchone()[0] > _MAX_EVENTS:
                    raise ResearchStoreError("Research fixture exceeds stored evidence bounds")
                for job in jobs:
                    store._load(job["job_id"], now=None)
            return store
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            raise ResearchStoreError("Unable to open or initialize private research fixture") from exc
        except Exception:
            if conn is not None:
                conn.close()
            raise

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _transaction(self, *, writing: bool):
        try:
            info = _private_file(self.database_path)
            if (info.st_dev, info.st_ino) != self._identity:
                raise ResearchStoreError("Research fixture database identity changed")
            self._conn.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
            if (self._conn.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                    or self._conn.execute("PRAGMA user_version").fetchone()[0] != 1
                    or _schema_rows(self._conn) != _expected_schema()):
                raise ResearchStoreError("Unexpected research fixture schema")
            yield
            self._conn.commit()
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise ResearchStoreError("Private research fixture transaction failed") from exc
        except Exception:
            self._conn.rollback()
            raise

    def _load(self, job_id: str, *, now: datetime | None) -> JobSnapshot:
        row = self._conn.execute(
            """SELECT job_id,request_digest,idempotency_digest,admitted_at,journal_count,journal_digest,
               CASE WHEN length(request_wire)<=? THEN request_wire END AS request_wire
               FROM jobs WHERE job_id=?""", (_MAX_WIRE, job_id),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown research job identity")
        try:
            request = _read_request(row["request_wire"])
            admitted_at = _timestamp(row["admitted_at"])
            if not request.created_at <= admitted_at < request.deadline_at:
                raise ValueError("Research admission timestamp outside request validity")
            if (request.job_id != row["job_id"]
                    or request.request_digest != row["request_digest"]
                    or request.idempotency_digest != row["idempotency_digest"]
                    or _wire_hash(row["request_wire"]) != request.request_digest):
                raise ValueError("Research request index or digest mismatch")
            stored = self._conn.execute(
                """SELECT event_id,sequence,event_digest,
                   CASE WHEN length(event_wire)<=? THEN event_wire END AS event_wire
                   FROM events WHERE job_id=? ORDER BY sequence LIMIT ?""",
                (_MAX_WIRE, job_id, _MAX_EVENTS + 1),
            ).fetchall()
            if len(stored) != row["journal_count"] or len(stored) > _MAX_EVENTS:
                raise ValueError("Research journal count mismatch")
            events = []
            for index, record in enumerate(stored,1):
                event = _read_event(record["event_wire"])
                if (event.job_id != job_id or event.event_id != record["event_id"]
                        or event.sequence != index or record["sequence"] != index
                        or event.observed_at < admitted_at
                        or _wire_hash(record["event_wire"]) != record["event_digest"]):
                    raise ValueError("Research event identity, sequence or digest mismatch")
                events.append(event)
            as_of = events[-1].observed_at if events else admitted_at
            replay = replay_job(request, events, now=as_of)
            if replay.journal_digest != row["journal_digest"]:
                raise ValueError("Research journal digest mismatch")
            publication = self._conn.execute(
                """SELECT event_id,publication_digest,
                   CASE WHEN length(publication_wire)<=? THEN publication_wire END AS publication_wire
                   FROM publications WHERE job_id=?""", (_MAX_WIRE, job_id),
            ).fetchone()
            if replay.publication is None:
                if publication is not None:
                    raise ValueError("Unexpected research publication evidence")
            else:
                expected = _publication_wire(replay.publication)
                if (publication is None or publication["event_id"] != replay.publication.publication_event_id
                        or publication["publication_wire"] != expected
                        or publication["publication_digest"] != _wire_hash(expected)):
                    raise ValueError("Research publication evidence mismatch")
        except (TypeError, ValueError) as exc:
            raise ResearchStoreError("Inconsistent research journal or preimage") from exc
        if now is not None and now < admitted_at:
            raise ValueError("Research observation predates durable admission")
        if now is None or now == as_of:
            return replay
        return replay_job(request, events, now=now)

    def read(self, job_id: str, *, now: datetime) -> JobSnapshot:
        _identifier(job_id)
        now = utc_time(now)
        with self._transaction(writing=False):
            return self._load(job_id, now=now)

    def submit(self, request: ResearchRequest, *, now: datetime) -> ResearchMutation:
        raw = _request_wire(request)
        now = utc_time(now)
        with self._transaction(writing=True):
            matches = self._conn.execute(
                "SELECT job_id FROM jobs WHERE job_id=? OR idempotency_digest=?",
                (request.job_id,request.idempotency_digest),
            ).fetchall()
            if matches:
                if len(matches) != 1 or matches[0]["job_id"] != request.job_id:
                    raise ValueError("Conflicting research idempotency identity")
                prior = self._load(request.job_id, now=now)
                if _request_wire(prior.request) != raw:
                    raise ValueError("Conflicting immutable research request")
                return ResearchMutation(False, prior)
            if not request.created_at <= now < request.deadline_at:
                raise ValueError("Research request not current at fixture admission")
            if self._conn.execute("SELECT count(*) FROM jobs").fetchone()[0] >= _MAX_JOBS:
                raise ValueError("Research job registry bound exceeded")
            state = replay_job(request, (), now=now)
            self._conn.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",
                (request.job_id,request.request_digest,request.idempotency_digest,raw,
                 json.loads(canonical_json(now)),0,state.journal_digest),
            )
            if self._load(request.job_id, now=now) != state:
                raise ResearchStoreError("Research admission replay mismatch")
            return ResearchMutation(True, state)

    def _insert_publication(self, publication: ArtifactPublication):
        raw = _publication_wire(publication)
        self._conn.execute("INSERT INTO publications VALUES(?,?,?,?)",
                           (publication.job_id,publication.publication_event_id,raw,_wire_hash(raw)))

    def append(self, event: JobEvent, *, now: datetime) -> ResearchMutation:
        raw = _event_wire(event)
        now = utc_time(now)
        with self._transaction(writing=True):
            prior = self._load(event.job_id, now=now)
            if event.request_digest != prior.request.request_digest:
                raise ValueError("Research event does not bind stored request")
            existing = self._conn.execute(
                """SELECT job_id,event_digest,
                   CASE WHEN length(event_wire)<=? THEN event_wire END AS event_wire
                   FROM events WHERE event_id=?""", (_MAX_WIRE,event.event_id),
            ).fetchone()
            if existing is not None:
                if (existing["job_id"] != event.job_id or existing["event_wire"] != raw
                        or existing["event_digest"] != _wire_hash(raw)):
                    raise ValueError("Conflicting immutable research event identity")
                return ResearchMutation(False,prior)
            if event.observed_at != now:
                raise ValueError("New research event must bind current fixture observation time")
            if self._conn.execute("SELECT count(*) FROM events").fetchone()[0] >= _MAX_EVENTS:
                raise ValueError("Research fixture event bound exceeded")
            candidate = replay_job(prior.request, (*prior.journal,event), now=now)
            self._conn.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                               (event.event_id,event.job_id,event.sequence,raw,_wire_hash(raw)))
            self._conn.execute("UPDATE jobs SET journal_count=?,journal_digest=? WHERE job_id=?",
                               (len(candidate.journal),candidate.journal_digest,event.job_id))
            if candidate.publication is not None and prior.publication is None:
                self._insert_publication(candidate.publication)
            if self._load(event.job_id, now=now) != candidate:
                raise ResearchStoreError("Research append replay mismatch")
            return ResearchMutation(True,candidate)

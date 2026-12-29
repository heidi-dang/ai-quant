"""Unsigned synthetic release evidence, never release or trading authority."""

from dataclasses import dataclass, fields
from datetime import datetime
from enum import Enum
from hashlib import sha1, sha256
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time


ROADMAP_SHA256 = "6383eaf5bdf437723e90742e87e01d8cbbfc817645bae457002035c88c6ee91d"
GATE_IDS = tuple(f"G{number:02}" for number in range(1, 49))
_MAX_ARTIFACTS = 64
_MAX_BYTES = 8 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_OID = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _identity(value):
    _require(type(value) is str and _ID.fullmatch(value), "Bounded artifact identity required")


def _digest(value):
    _require(type(value) is str and _DIGEST.fullmatch(value), "Exact SHA-256 required")


def _oid(value):
    _require(type(value) is str and _OID.fullmatch(value), "Exact Git object ID required")


def _scope(value):
    _require(type(value) is Scope and value.environment in (Environment.HISTORICAL, Environment.PAPER),
             "Synthetic historical or paper scope required")


def _stamp(obj, field):
    object.__setattr__(obj, field, utc_time(getattr(obj, field)))


def _wire(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (_DigestValue, Scope)):
        return {field.name: _wire(getattr(value, field.name)) for field in fields(value)}
    if type(value) is tuple:
        return [_wire(item) for item in value]
    return value


class _DigestValue:
    @property
    def sha256(self):
        return canonical_hash({"kind": type(self).__name__, "value": _wire(self)})


@dataclass(frozen=True, slots=True)
class SourceRevision(_DigestValue):
    commit_oid: str
    tree_oid: str
    commit_sha256: str
    tree_sha256: str

    def __post_init__(self):
        _oid(self.commit_oid)
        _oid(self.tree_oid)
        _digest(self.commit_sha256)
        _digest(self.tree_sha256)


class EvidenceKind(Enum):
    TEST = "test"
    COVERAGE = "coverage"
    FIXTURE = "fixture"
    SBOM = "sbom"
    MUTATION = "mutation"


class EvidenceStatus(Enum):
    VERIFIED = "verified"
    UNQUALIFIED = "unqualified"


@dataclass(frozen=True, slots=True)
class EvidenceArtifact(_DigestValue):
    artifact_id: str
    kind: EvidenceKind
    source: SourceRevision
    scope: Scope
    status: EvidenceStatus
    observed_at: datetime
    payload_sha256: str
    gates: tuple[str, ...]

    def __post_init__(self):
        _identity(self.artifact_id)
        _require(type(self.kind) is EvidenceKind and type(self.status) is EvidenceStatus,
                 "Typed evidence kind and status required")
        _require(type(self.source) is SourceRevision, "Exact source revision required")
        _scope(self.scope)
        _stamp(self, "observed_at")
        _digest(self.payload_sha256)
        _require(type(self.gates) is tuple and bool(self.gates)
                 and all(type(gate) is str and gate in GATE_IDS for gate in self.gates)
                 and self.gates == tuple(sorted(set(self.gates))),
                 "Unique ordered gate binding required")


@dataclass(frozen=True, slots=True)
class EvidencePayload:
    artifact_id: str
    content: bytes

    def __post_init__(self):
        _identity(self.artifact_id)
        _require(type(self.content) is bytes and 0 < len(self.content) <= _MAX_BYTES,
                 "Bounded exact evidence bytes required")


class GateStatus(Enum):
    PENDING = "pending"
    PARTIAL = "partial"
    CONDITIONAL = "conditional"
    ACCEPTED_SCOPED = "accepted-scoped"


@dataclass(frozen=True, slots=True)
class GateRow(_DigestValue):
    gate_id: str
    status: GateStatus
    evidence_sha256: tuple[str, ...]

    def __post_init__(self):
        _require(type(self.gate_id) is str and self.gate_id in GATE_IDS, "Exact gate ID required")
        _require(type(self.status) is GateStatus, "Typed gate status required")
        _require(type(self.evidence_sha256) is tuple and len(self.evidence_sha256) <= _MAX_ARTIFACTS,
                 "Bounded gate evidence roster required")
        for item in self.evidence_sha256:
            _digest(item)
        _require(self.evidence_sha256 == tuple(sorted(set(self.evidence_sha256))),
                 "Gate evidence must be unique and ordered")


@dataclass(frozen=True, slots=True)
class ReleaseBundle(_DigestValue):
    schema_version: int
    source: SourceRevision
    roadmap_sha256: str
    scope: Scope
    observed_at: datetime
    artifacts: tuple[EvidenceArtifact, ...]
    gates: tuple[GateRow, ...]

    def __post_init__(self):
        _require(type(self.schema_version) is int and self.schema_version == 1,
                 "Unknown release evidence schema")
        _require(type(self.source) is SourceRevision, "Exact source revision required")
        _digest(self.roadmap_sha256)
        _scope(self.scope)
        _stamp(self, "observed_at")
        _require(type(self.artifacts) is tuple and 0 < len(self.artifacts) <= _MAX_ARTIFACTS
                 and all(type(item) is EvidenceArtifact for item in self.artifacts),
                 "Bounded typed artifact roster required")
        ids = tuple(item.artifact_id for item in self.artifacts)
        _require(ids == tuple(sorted(set(ids))), "Unique ordered artifacts required")
        _require(type(self.gates) is tuple and len(self.gates) == len(GATE_IDS)
                 and all(type(row) is GateRow for row in self.gates)
                 and tuple(row.gate_id for row in self.gates) == GATE_IDS,
                 "All 48 gates must be present in exact order")

    @property
    def gate_matrix_sha256(self):
        return canonical_hash({"kind": "gate-matrix", "rows": _wire(self.gates)})


@dataclass(frozen=True, slots=True)
class ReleasePins(_DigestValue):
    source: SourceRevision
    scope: Scope
    roadmap_sha256: str
    gate_matrix_sha256: str
    artifacts: tuple[tuple[str, str, str], ...]
    bundle_sha256: str

    def __post_init__(self):
        _require(type(self.source) is SourceRevision, "Independent source revision required")
        _scope(self.scope)
        for digest in (self.roadmap_sha256, self.gate_matrix_sha256, self.bundle_sha256):
            _digest(digest)
        _require(type(self.artifacts) is tuple and 0 < len(self.artifacts) <= _MAX_ARTIFACTS,
                 "Independent artifact roster required")
        for item in self.artifacts:
            _require(type(item) is tuple and len(item) == 3, "Exact artifact pin required")
            _identity(item[0])
            _digest(item[1])
            _digest(item[2])
        ids = tuple(item[0] for item in self.artifacts)
        _require(ids == tuple(sorted(set(ids))), "Independent pins must be unique and ordered")


@dataclass(frozen=True, slots=True)
class ReleaseVerification(_DigestValue):
    verified: bool
    reason: str
    bundle_sha256: str
    gate_statuses: tuple[GateRow, ...]

    def __post_init__(self):
        _require(type(self.verified) is bool, "Exact verification flag required")
        _identity(self.reason)
        _digest(self.bundle_sha256)
        _require(type(self.gate_statuses) is tuple, "Typed gate receipt required")
        if self.verified:
            _require(self.reason == "verified-unsigned-fixture"
                     and all(type(row) is GateRow for row in self.gate_statuses)
                     and tuple(row.gate_id for row in self.gate_statuses) == GATE_IDS,
                     "Verified result requires exact 48-gate matrix")
        else:
            _require(self.reason != "verified-unsigned-fixture" and not self.gate_statuses,
                     "Unverified result cannot publish gate statuses")

    @property
    def accepted_scoped_count(self):
        return sum(row.status is GateStatus.ACCEPTED_SCOPED for row in self.gate_statuses)

    @property
    def pending_count(self):
        return sum(row.status is GateStatus.PENDING for row in self.gate_statuses)

    @property
    def signed(self):
        return False

    @property
    def live_trading_enabled(self):
        return False

    @property
    def release_qualified(self):
        return False


def _git_oid(kind, raw):
    return sha1(f"{kind} {len(raw)}\0".encode() + raw).hexdigest()


def _valid_tree(tree):
    """Verify bounded root tree record grammar, not recursive object closure."""
    position = 0
    previous = None
    names = set()
    while position < len(tree):
        end = tree.find(b"\0", position)
        if end < 0 or end + 21 > len(tree) or len(names) >= 4096:
            return False
        mode, separator, name = tree[position:end].partition(b" ")
        if (not separator or mode not in (b"100644", b"100755", b"40000")
                or not name or name in (b".", b"..") or b"/" in name
                or any(byte < 32 or byte == 127 for byte in name)
                or name in names or tree[end+1:end+21] == bytes(20)):
            return False
        key = name + (b"/" if mode == b"40000" else b"")
        if previous is not None and key <= previous:
            return False
        previous = key
        names.add(name)
        position = end + 21
    return position == len(tree) and bool(names)


def _source_matches(source, commit, tree):
    if (type(commit) is not bytes or type(tree) is not bytes
            or not 0 < len(commit) <= _MAX_BYTES or not 0 < len(tree) <= _MAX_BYTES):
        return False
    if (sha256(commit).hexdigest() != source.commit_sha256
            or sha256(tree).hexdigest() != source.tree_sha256
            or _git_oid("commit", commit) != source.commit_oid
            or _git_oid("tree", tree) != source.tree_oid):
        return False
    header, separator, _ = commit.partition(b"\n\n")
    tree_line = b"tree " + source.tree_oid.encode("ascii")
    lines = header.split(b"\n")
    if not separator or not lines or lines[0] != tree_line:
        return False
    return sum(line.startswith(b"tree ") for line in lines) == 1 and _valid_tree(tree)


def verify_release_bundle(*, bundle, pins, payloads, commit_object, tree_object, roadmap, now):
    """Check exact content and independently supplied pins, never signatures.

    This binds the supplied root Git tree object, not a recursive Git
    checkout or an externally authenticated source. No payload is executed.
    """
    _require(type(bundle) is ReleaseBundle and type(pins) is ReleasePins,
             "Typed bundle and independent pins required")
    now = utc_time(now)

    def reject(reason):
        return ReleaseVerification(False, reason, bundle.sha256, ())

    if (bundle.source != pins.source or bundle.scope != pins.scope
            or bundle.roadmap_sha256 != pins.roadmap_sha256
            or bundle.gate_matrix_sha256 != pins.gate_matrix_sha256
            or bundle.sha256 != pins.bundle_sha256
            or tuple((item.artifact_id, item.sha256, item.payload_sha256)
                     for item in bundle.artifacts) != pins.artifacts):
        return reject("independent-pin-mismatch")
    if (type(roadmap) is not bytes or not 0 < len(roadmap) <= _MAX_BYTES
            or bundle.roadmap_sha256 != ROADMAP_SHA256
            or sha256(roadmap).hexdigest() != ROADMAP_SHA256):
        return reject("roadmap-mismatch")
    if not _source_matches(bundle.source, commit_object, tree_object):
        return reject("source-object-mismatch")
    if bundle.observed_at > now:
        return reject("future-bundle")
    if (type(payloads) is not tuple or len(payloads) != len(bundle.artifacts)
            or any(type(item) is not EvidencePayload for item in payloads)
            or sum(len(item.content) for item in payloads) > _MAX_BYTES):
        return reject("payload-roster-mismatch")
    seen_payload = set()
    for artifact, payload in zip(bundle.artifacts, payloads, strict=True):
        if (artifact.source != bundle.source or artifact.scope != bundle.scope
                or artifact.status is not EvidenceStatus.VERIFIED
                or artifact.observed_at > bundle.observed_at
                or artifact.artifact_id != payload.artifact_id
                or artifact.payload_sha256 != sha256(payload.content).hexdigest()
                or artifact.payload_sha256 in seen_payload):
            return reject("artifact-evidence-mismatch")
        seen_payload.add(artifact.payload_sha256)
    if {item.kind for item in bundle.artifacts} != set(EvidenceKind):
        return reject("missing-evidence-kind")
    for row in bundle.gates:
        supporting = tuple(item for item in bundle.artifacts if row.gate_id in item.gates)
        if row.evidence_sha256 != tuple(sorted(item.sha256 for item in supporting)):
            return reject("gate-evidence-mismatch")
        if row.gate_id in ("G23", "G24"):
            if row.status is not GateStatus.CONDITIONAL or supporting:
                return reject("conditional-scope-unqualified")
        elif row.status is GateStatus.CONDITIONAL:
            return reject("unexpected-conditional-gate")
        elif row.status is GateStatus.PENDING:
            if supporting:
                return reject("pending-gate-has-evidence")
        elif not supporting:
            return reject("missing-gate-evidence")
        elif row.status is GateStatus.ACCEPTED_SCOPED:
            allowed = {"G11": EvidenceKind.TEST, "G17": EvidenceKind.FIXTURE}
            if row.gate_id not in allowed or not any(item.kind is allowed[row.gate_id]
                                                      for item in supporting):
                return reject("unsigned-gate-unqualified")
    return ReleaseVerification(True, "verified-unsigned-fixture", bundle.sha256, bundle.gates)

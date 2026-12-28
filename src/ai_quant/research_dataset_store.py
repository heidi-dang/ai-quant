"""Private synthetic immutable partition publication and quarantine fixture.

Requires a caller-owned private Linux directory and cooperative local clients.
No external data, source registry, retention deletion, or production storage
qualification is implied by these fixture operations.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import fcntl
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from ai_quant.dataset_manifest import (
    DatasetManifest, DatasetVerificationError, Partition, ResearchRights, RightsStatus,
    verify_dataset,
)
from ai_quant.domain import utc_time
from ai_quant.source_lineage import LineageArtifact, quarantine_artifacts
from ai_quant.source_policy import DataPurpose, MarketProduct, RightsRecord, SourceOrigin


_DIGEST = re.compile(r"[0-9a-f]{64}")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class DatasetStoreError(ValueError):
    """Synthetic storage integrity or access evidence failed."""


def _json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("An explicit lowercase SHA-256 digest is required")


def lineage_sha256(lineage: tuple[LineageArtifact, ...]) -> str:
    """Canonical identity of the declared artifact graph, not current rights."""
    if type(lineage) is not tuple or any(type(node) is not LineageArtifact for node in lineage):
        raise DatasetStoreError("Explicit immutable lineage graph required")
    nodes = []
    for node in sorted(lineage, key=lambda item: item.artifact_id):
        rights = [
            {
                "scope": request.scope.to_dict(), "purpose": request.purpose.value,
                "terms_revision": request.terms_revision, "evidence_id": request.evidence_id,
                "evidence_sha256": request.evidence_sha256, "schema": request.schema_version,
            }
            for request in node.rights
        ]
        nodes.append({
            "artifact_id": node.artifact_id, "parents": sorted(node.parents),
            "rights": sorted(rights, key=_json),
        })
    return sha256(_json({"schema": "synthetic-storage-lineage-v1", "nodes": nodes})).hexdigest()


@dataclass(frozen=True, slots=True)
class DatasetPublication:
    """Pinned manifest, lineage and first local availability identity."""

    manifest_sha256: str
    available_at: datetime
    lineage_sha256: str

    def __post_init__(self) -> None:
        _digest(self.manifest_sha256)
        _digest(self.lineage_sha256)
        object.__setattr__(self, "available_at", utc_time(self.available_at))

    def canonical_bytes(self) -> bytes:
        return _json({
            "schema": "synthetic-dataset-publication-v1",
            "manifest_sha256": self.manifest_sha256,
            "lineage_sha256": self.lineage_sha256,
            "available_at": self.available_at.isoformat(timespec="microseconds"),
        })

    @property
    def sha256(self) -> str:
        return sha256(self.canonical_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class DatasetAccess:
    """Explicit current local fixture rights, lineage and observation cutoffs."""

    current_rights: ResearchRights
    lineage: tuple[LineageArtifact, ...]
    source_rights: tuple[RightsRecord, ...]
    as_of: datetime
    checked_at: datetime

    def __post_init__(self) -> None:
        if type(self.current_rights) is not ResearchRights:
            raise TypeError("Explicit current synthetic manifest rights required")
        if type(self.lineage) is not tuple or type(self.source_rights) is not tuple:
            raise TypeError("Immutable current lineage and rights snapshots required")
        object.__setattr__(self, "as_of", utc_time(self.as_of))
        object.__setattr__(self, "checked_at", utc_time(self.checked_at))


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _open_dir(name: str | Path, *, parent: int | None = None) -> int:
    fd = os.open(name, _DIRECTORY, dir_fd=parent)
    try:
        if not _private(os.fstat(fd)):
            raise DatasetStoreError("Fixture directory must be private and caller-owned")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _exists(parent: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _write_file(parent: int, name: str, payload: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:
            handle.write(payload)
            handle.flush()
        os.fchmod(fd, 0o400)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(parent)


def _read_fixed(parent: int, name: str, expected: bytes) -> None:
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not _private(before) or before.st_size != len(expected)):
        raise DatasetStoreError("Stored metadata is not an exact private regular file")
    fd = os.open(name, _FILE, dir_fd=parent)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise DatasetStoreError("Stored metadata changed before opening")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            value = handle.read(len(expected) + 1)
        after = os.fstat(fd)
        if ((opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or value != expected):
            raise DatasetStoreError("Stored canonical metadata mismatch")
    finally:
        os.close(fd)


def _write_partition(parent: int, relative_path: str, payload: bytes) -> None:
    # Partition already validated by DatasetManifest; traverse only our own
    # new private staging tree through descriptors, never following symlinks.
    components = relative_path.split("/")
    current = os.dup(parent)
    try:
        for name in components[:-1]:
            if not _exists(current, name):
                os.mkdir(name, 0o700, dir_fd=current)
                os.fsync(current)
            following = _open_dir(name, parent=current)
            os.close(current)
            current = following
        _write_file(current, components[-1], payload)
    finally:
        os.close(current)


def _payloads(manifest: DatasetManifest, payloads: tuple[tuple[str, bytes], ...]) -> None:
    if type(payloads) is not tuple or len(payloads) != len(manifest.partitions):
        raise DatasetStoreError("Exact immutable partition payload tuple required")
    paths = {part.relative_path for part in manifest.partitions}
    for part, supplied in zip(manifest.partitions, payloads):
        if type(supplied) is not tuple or len(supplied) != 2:
            raise DatasetStoreError("Invalid partition payload")
        path, value = supplied
        if (type(path) is not str or path != part.relative_path or type(value) is not bytes
                or len(value) != part.size_bytes
                or not hmac.compare_digest(sha256(value).hexdigest(), part.content_sha256)):
            raise DatasetStoreError("Partition identity, size or checksum mismatch")
        components = path.split("/")
        if any("/".join(components[:index]) in paths for index in range(1, len(components))):
            raise DatasetStoreError("Partition path collides with a parent file")


class ResearchDatasetStore:
    """Manifest-addressed immutable versions with durable quarantine markers.

    Cooperative readers/writers lock the private fixture root. Publication
    writes a uniquely owned staging directory, fsyncs content and directories,
    verifies exact bytes, and renames it into the manifest identity. Repeated
    writes compare stored content and the pinned first publication, not replace
    it. An interrupted pre-rename stage is never readable. Only the owned
    failed stage is removed; unknown stages or published evidence are retained.

    A marker's existence permanently blocks that manifest identity in this
    fixture, even if a later caller supplies historical approval. No automatic
    deletion, unquarantine, external rights lookup, authority attestation, or
    cross-process noncooperative writer protection is provided. The caller
    supplies the independently current rights snapshot and checked clock; the
    fixture cannot authenticate either or recover an externally deleted marker.
    """

    def __init__(self, root: Path):
        if not isinstance(root, Path):
            raise TypeError("Explicit private fixture directory required")
        self._root = root
        try:
            fd = _open_dir(root)
            os.close(fd)
        except OSError as error:
            raise DatasetStoreError("Unable to open private fixture directory safely") from error

    @contextmanager
    def _locked(self):
        try:
            root = _open_dir(self._root)
            try:
                lock = os.open(".dataset-store.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                               | os.O_NONBLOCK, 0o600, dir_fd=root)
                try:
                    info = os.fstat(lock)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not _private(info):
                        raise DatasetStoreError("Invalid private store lock")
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    yield root
                finally:
                    os.close(lock)
            finally:
                os.close(root)
        except OSError as error:
            raise DatasetStoreError("Private dataset storage operation failed") from error

    @staticmethod
    def _identity(manifest: DatasetManifest, publication: DatasetPublication,
                  expected: str, access: DatasetAccess) -> None:
        if (type(manifest) is not DatasetManifest or type(publication) is not DatasetPublication
                or type(access) is not DatasetAccess):
            raise DatasetStoreError("Explicit immutable manifest, publication and access required")
        _digest(expected)
        if (not manifest.dataset_id.startswith("fixture-")
                or manifest.dataset_id == "fixture-"
                or not hmac.compare_digest(publication.manifest_sha256, manifest.sha256)
                or not hmac.compare_digest(
                    publication.lineage_sha256, lineage_sha256(access.lineage)
                )
                or not hmac.compare_digest(publication.sha256, expected)):
            raise DatasetStoreError("Synthetic dataset or publication identity mismatch")
        if (not publication.available_at <= access.as_of <= access.checked_at
                or any(part.observed_through > access.as_of for part in manifest.partitions)):
            raise DatasetStoreError("Dataset was not available at the requested cutoff")

    @staticmethod
    def _marker(manifest: DatasetManifest) -> str:
        return "quarantine-" + manifest.sha256 + ".json"

    def _quarantine(self, root: int, manifest: DatasetManifest,
                    checked_at: datetime, reason: str) -> None:
        marker = self._marker(manifest)
        if not _exists(root, marker):
            # Presence is fail-closed even if writing or syncing the reason
            # is interrupted. Never overwrite an existing marker.
            _write_file(root, marker, _json({
                "schema": "synthetic-dataset-quarantine-v1",
                "manifest_sha256": manifest.sha256,
                "dataset_id": manifest.dataset_id,
                "checked_at": checked_at.isoformat(timespec="microseconds"),
                "reason": reason,
            }))
        raise DatasetStoreError("Dataset version is quarantined")

    def _admit(self, root: int, manifest: DatasetManifest, access: DatasetAccess) -> None:
        if _exists(root, self._marker(manifest)):
            raise DatasetStoreError("Dataset version is quarantined")
        checked, current = access.checked_at, access.current_rights
        if checked >= manifest.retention_until:
            self._quarantine(root, manifest, checked, "retention-expired")
        if (current != manifest.rights or current.status is not RightsStatus.SYNTHETIC_RESEARCH
                or current.expires_at is None
                or not current.verified_at <= checked < current.expires_at):
            self._quarantine(root, manifest, checked, "manifest-rights-denied")
        try:
            blocked = quarantine_artifacts(access.lineage, access.source_rights, checked_at=checked)
        except (TypeError, ValueError) as error:
            raise DatasetStoreError("Invalid declared dataset lineage") from error
        nodes = [node for node in access.lineage if node.artifact_id == manifest.sha256]
        if len(nodes) != 1:
            raise DatasetStoreError("Dataset manifest identity must be a lineage artifact")
        rights = nodes[0].rights
        if (len(rights) != 2
                or {right.purpose for right in rights}
                != {DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH}
                or rights[0].scope != rights[1].scope
                or rights[0].scope.origin is not SourceOrigin.SYNTHETIC
                or rights[0].scope.product is not MarketProduct.SPOT
                or rights[0].scope.source_id != manifest.dataset_id):
            raise DatasetStoreError(
                "Dataset requires exact synthetic retention and research lineage"
            )
        if manifest.sha256 in blocked:
            self._quarantine(root, manifest, checked, "source-lineage-denied")

    @staticmethod
    def _verify_version(
        version: int, manifest: DatasetManifest, publication: DatasetPublication,
        access: DatasetAccess,
    ) -> tuple[tuple[Partition, bytes], ...]:
        _read_fixed(version, "manifest.json", manifest.canonical_bytes())
        _read_fixed(version, "publication.json", publication.canonical_bytes())
        data = _open_dir("data", parent=version)
        os.close(data)
        # Reuse the project's descriptor-safe verifier. The intermediate
        # /proc descriptor anchors the trusted open version directory (Linux).
        path = Path(f"/proc/self/fd/{version}/data")
        try:
            return verify_dataset(
                path, manifest, expected_sha256=manifest.sha256,
                current_rights=access.current_rights, as_of=access.as_of,
                checked_at=access.checked_at,
            )
        except DatasetVerificationError as error:
            raise DatasetStoreError("Stored partition integrity verification failed") from error

    def _read(self, root: int, manifest: DatasetManifest, publication: DatasetPublication,
              access: DatasetAccess) -> tuple[tuple[Partition, bytes], ...]:
        version = _open_dir(manifest.sha256, parent=root)
        try:
            return self._verify_version(version, manifest, publication, access)
        finally:
            os.close(version)

    def publish(
        self, manifest: DatasetManifest, publication: DatasetPublication,
        payloads: tuple[tuple[str, bytes], ...], *,
        expected_publication_sha256: str, access: DatasetAccess,
    ) -> DatasetPublication:
        """Publish exactly once; first availability must equal the checked clock."""
        self._identity(manifest, publication, expected_publication_sha256, access)
        _payloads(manifest, payloads)
        with self._locked() as root:
            self._admit(root, manifest, access)
            if _exists(root, manifest.sha256):
                existing = self._read(root, manifest, publication, access)
                if tuple((part.relative_path, data) for part, data in existing) != payloads:
                    raise DatasetStoreError("Repeated publication differs from immutable content")
                # Recover a previous post-rename sync failure before claiming
                # idempotent publication success.
                os.fsync(root)
                return publication
            if publication.available_at != access.checked_at:
                raise DatasetStoreError("First publication cannot be backdated")
            stage = ".stage-" + uuid4().hex
            os.mkdir(stage, 0o700, dir_fd=root)
            try:
                version = _open_dir(stage, parent=root)
                try:
                    _write_file(version, "manifest.json", manifest.canonical_bytes())
                    _write_file(version, "publication.json", publication.canonical_bytes())
                    os.mkdir("data", 0o700, dir_fd=version)
                    data = _open_dir("data", parent=version)
                    try:
                        for path, value in payloads:
                            _write_partition(data, path, value)
                        os.fsync(data)
                    finally:
                        os.close(data)
                    os.fsync(version)
                    self._verify_version(version, manifest, publication, access)
                finally:
                    os.close(version)
                os.rename(stage, manifest.sha256, src_dir_fd=root, dst_dir_fd=root)
                os.fsync(root)
            finally:
                if _exists(root, stage):
                    shutil.rmtree(stage, dir_fd=root)
            return publication

    def read(
        self, manifest: DatasetManifest, publication: DatasetPublication, *,
        expected_publication_sha256: str, access: DatasetAccess,
    ) -> tuple[tuple[Partition, bytes], ...]:
        """Only return complete verified bytes from an available, admitted version."""
        self._identity(manifest, publication, expected_publication_sha256, access)
        with self._locked() as root:
            self._admit(root, manifest, access)
            return self._read(root, manifest, publication, access)

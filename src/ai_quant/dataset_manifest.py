"""Immutable manifests and bounded reads for offline synthetic research partitions."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import stat

from ai_quant.domain import utc_time


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_PARTITION_BYTES = 8 * 1024 * 1024
_MAX_DATASET_BYTES = 32 * 1024 * 1024
_MAX_PARTITIONS = 128


class DatasetVerificationError(ValueError):
    """The manifest or its source bytes cannot be used for research."""


class RightsStatus(Enum):
    SYNTHETIC_RESEARCH = "synthetic-research"
    UNKNOWN = "unknown"
    REVOKED = "revoked"


def _utc(value: datetime) -> datetime:
    return utc_time(value).astimezone(timezone.utc)


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("A lowercase SHA-256 digest is required")


def _identifier(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid fixture identifier")


def _parts(value: str) -> tuple[str, ...]:
    if type(value) is not str:
        raise ValueError("A relative partition path is required")
    parts = tuple(value.split("/"))
    if len(parts) > 8 or any(_ID.fullmatch(part) is None for part in parts):
        raise ValueError("Invalid relative partition path")
    return parts


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="microseconds")


@dataclass(frozen=True, slots=True)
class ResearchRights:
    """Local synthetic research permission only; not external-source licensing."""

    status: RightsStatus
    evidence_id: str
    verified_at: datetime
    expires_at: datetime | None

    def __post_init__(self) -> None:
        if type(self.status) is not RightsStatus:
            raise ValueError("Explicit dataset rights status required")
        _identifier(self.evidence_id)
        object.__setattr__(self, "verified_at", _utc(self.verified_at))
        if self.expires_at is not None:
            expiry = _utc(self.expires_at)
            if expiry <= self.verified_at:
                raise ValueError("Rights expiry must follow verification")
            object.__setattr__(self, "expires_at", expiry)
        if self.status is RightsStatus.SYNTHETIC_RESEARCH and self.expires_at is None:
            raise ValueError("Research permission requires an expiration")


@dataclass(frozen=True, slots=True)
class Partition:
    relative_path: str
    size_bytes: int
    content_sha256: str
    observed_from: datetime
    observed_through: datetime

    def __post_init__(self) -> None:
        _parts(self.relative_path)
        if type(self.size_bytes) is not int or not 0 < self.size_bytes <= _MAX_PARTITION_BYTES:
            raise ValueError("Invalid bounded partition size")
        _digest(self.content_sha256)
        start = _utc(self.observed_from)
        end = _utc(self.observed_through)
        if start > end:
            raise ValueError("Partition observation times are reversed")
        object.__setattr__(self, "observed_from", start)
        object.__setattr__(self, "observed_through", end)


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Versioned content identity for a bounded synthetic dataset.

    Observation bounds are manifest assertions; the replay consumer still needs
    to parse the verified bytes and validate the actual event timestamps.
    """

    dataset_id: str
    partitions: tuple[Partition, ...]
    rights: ResearchRights
    retention_until: datetime

    def __post_init__(self) -> None:
        _identifier(self.dataset_id)
        if type(self.partitions) is not tuple:
            raise TypeError("Partitions must be an immutable tuple")
        if not 0 < len(self.partitions) <= _MAX_PARTITIONS:
            raise ValueError("Invalid bounded partition count")
        if any(type(part) is not Partition for part in self.partitions):
            raise TypeError("Invalid partition metadata")
        paths = tuple(part.relative_path for part in self.partitions)
        if paths != tuple(sorted(set(paths))):
            raise ValueError("Partition paths must be unique and sorted")
        if sum(part.size_bytes for part in self.partitions) > _MAX_DATASET_BYTES:
            raise ValueError("Dataset exceeds the bounded read limit")
        if type(self.rights) is not ResearchRights:
            raise TypeError("Explicit rights metadata required")
        retention = _utc(self.retention_until)
        if any(part.observed_through >= retention for part in self.partitions):
            raise ValueError("Retention must extend beyond partition observation")
        object.__setattr__(self, "retention_until", retention)

    def canonical_bytes(self) -> bytes:
        values = {
            "schema": "synthetic-dataset-v1",
            "dataset_id": self.dataset_id,
            "rights": {
                "status": self.rights.status.value,
                "evidence_id": self.rights.evidence_id,
                "verified_at": _time(self.rights.verified_at),
                "expires_at": _time(self.rights.expires_at),
            },
            "retention_until": _time(self.retention_until),
            "partitions": [
                {
                    "path": part.relative_path,
                    "size_bytes": part.size_bytes,
                    "content_sha256": part.content_sha256,
                    "observed_from": _time(part.observed_from),
                    "observed_through": _time(part.observed_through),
                }
                for part in self.partitions
            ],
        }
        return json.dumps(values, sort_keys=True, separators=(",", ":")).encode("ascii")

    @property
    def sha256(self) -> str:
        return sha256(self.canonical_bytes()).hexdigest()


def _read_partition(root_fd: int, part: Partition) -> bytes:
    # Descriptor-relative traversal prevents replacing a validated path with a
    # symlink between checking and opening. Never reopen the path after hashing.
    components = _parts(part.relative_path)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_fd = os.dup(root_fd)
    try:
        for name in components[:-1]:
            next_fd = os.open(name, directory_flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        info = os.stat(components[-1], dir_fd=directory_fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DatasetVerificationError("Partition is not an unaliased regular file")
        file_fd = os.open(components[-1], file_flags, dir_fd=directory_fd)
        try:
            before = os.fstat(file_fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or before.st_size != part.size_bytes
                    or (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino)):
                raise DatasetVerificationError("Partition identity or size mismatch")
            with os.fdopen(file_fd, "rb", closefd=False) as handle:
                payload = handle.read(part.size_bytes + 1)
            after = os.fstat(file_fd)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns
            ):
                raise DatasetVerificationError("Partition changed during verification")
            if len(payload) != part.size_bytes or not hmac.compare_digest(
                sha256(payload).hexdigest(), part.content_sha256
            ):
                raise DatasetVerificationError("Partition checksum mismatch")
            return payload
        finally:
            os.close(file_fd)
    finally:
        os.close(directory_fd)


def verify_dataset(
    root: Path,
    manifest: DatasetManifest,
    *,
    expected_sha256: str,
    current_rights: ResearchRights,
    as_of: datetime,
    checked_at: datetime,
) -> tuple[tuple[Partition, bytes], ...]:
    """Return only fully verified immutable bytes for a synthetic replay.

    The root directory and manifest digest must come from a trusted local
    configuration, and current rights from the caller's current permission
    record. This function cannot consult an external rights registry. It checks
    the historical observation cutoff separately from current rights/retention.
    Unknown, revoked, replaced, future or expired permission always denies.
    No partial results, path-based reads after validation, or automatic deletion.
    """
    if not isinstance(root, Path) or type(manifest) is not DatasetManifest:
        raise TypeError("A local fixture root and immutable dataset manifest are required")
    if type(current_rights) is not ResearchRights:
        raise TypeError("A current rights record is required")
    _digest(expected_sha256)
    cutoff, checked = _utc(as_of), _utc(checked_at)
    if not hmac.compare_digest(manifest.sha256, expected_sha256):
        raise DatasetVerificationError("Manifest identity mismatch")
    if (manifest.rights != current_rights
            or current_rights.status is not RightsStatus.SYNTHETIC_RESEARCH
            or current_rights.expires_at is None
            or not current_rights.verified_at <= checked < current_rights.expires_at):
        raise DatasetVerificationError("Synthetic research rights are unavailable")
    if cutoff > checked or any(part.observed_through > cutoff for part in manifest.partitions):
        raise DatasetVerificationError("Dataset contains future observation evidence")
    if checked >= manifest.retention_until:
        raise DatasetVerificationError("Dataset retention expired")
    if not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")):
        raise DatasetVerificationError("Safe descriptor-relative reads are unsupported")
    try:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return tuple((part, _read_partition(root_fd, part)) for part in manifest.partitions)
        finally:
            os.close(root_fd)
    except OSError as error:
        raise DatasetVerificationError("Partition storage could not be safely read") from error

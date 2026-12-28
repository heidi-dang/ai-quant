"""Offline dataset integrity and rights fixtures."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ai_quant.dataset_manifest import (
    DatasetManifest,
    DatasetVerificationError,
    Partition,
    ResearchRights,
    RightsStatus,
    verify_dataset,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
PAYLOAD = b'{"sequence":100,"price":"12.25"}\n'
RIGHTS = ResearchRights(RightsStatus.SYNTHETIC_RESEARCH, "fixture-rights-v1",
                        T0, T0 + timedelta(days=30))


def partition(path="trades/part.jsonl", payload=PAYLOAD):
    return Partition(path, len(payload), sha256(payload).hexdigest(),
                     T0 + timedelta(seconds=1), T0 + timedelta(seconds=2))


def manifest(*parts, rights=RIGHTS):
    return DatasetManifest("fixture-a", tuple(parts) or (partition(),), rights,
                           T0 + timedelta(days=30))


def verify(root, evidence, **kwargs):
    return verify_dataset(
        root, evidence, **{
            "expected_sha256": evidence.sha256,
            "current_rights": RIGHTS,
            "as_of": T0 + timedelta(seconds=2),
            "checked_at": T0 + timedelta(seconds=3),
            **kwargs,
        },
    )


class DatasetManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "trades").mkdir()
        (self.root / "trades/part.jsonl").write_bytes(PAYLOAD)

    def test_verified_bytes_and_immutable_manifest(self):
        evidence = manifest()
        data = verify(self.root, evidence)
        self.assertEqual(data, ((evidence.partitions[0], PAYLOAD),))
        self.assertEqual(evidence.sha256, manifest().sha256)
        self.assertEqual(
            evidence.sha256,
            "164071c69bad6582afe76b02ec102716655c4b041c4c1b2ac8660585ff775902",
        )
        self.assertNotEqual(evidence.sha256, manifest(partition(payload=b"other")).sha256)
        (self.root / "trades/part.jsonl").write_bytes(b"replaced")
        self.assertEqual(data[0][1], PAYLOAD)

    def test_verified_trade_replay_checksum(self):
        from ai_quant.market_data import (
            ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
        )

        records = (
            {"sequence": 100, "source_at": "2026-01-01T00:00:00Z",
             "observed_at": "2026-01-01T00:00:01Z", "price": "12.25", "quantity": "0.125"},
            {"sequence": 101, "source_at": "2026-01-01T00:00:01Z",
             "observed_at": "2026-01-01T00:00:02Z", "price": "12.25", "quantity": "0.125"},
        )
        payload = b"".join(json.dumps(record).encode("ascii") + b"\n" for record in records)
        (self.root / "trades/part.jsonl").write_bytes(payload)
        evidence = manifest(partition(payload=payload))
        verified = verify(self.root, evidence)
        stream = SyntheticStream(evidence.dataset_id, "synthetic-x", "COIN/AUD")
        result = replay_trades(
            stream,
            tuple(SyntheticTrade.from_record(stream, json.loads(line))
                  for line in verified[0][1].splitlines()),
            first_sequence=100, last_sequence=101,
            as_of=T0 + timedelta(seconds=3),
            policy=ReplayPolicy(timedelta(seconds=2), timedelta(seconds=5)),
        )
        self.assertEqual(
            result.provenance_sha256,
            "9d2a8d2ebbbe925f94c157a06bba200e4b782cd05fd59efac1fa86287a6a627a",
        )

    def test_digest_pin_and_file_tampering(self):
        evidence = manifest()
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, evidence, expected_sha256="0" * 64)
        (self.root / "trades/part.jsonl").write_bytes(b"x" * len(PAYLOAD))
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, evidence)
        (self.root / "trades/part.jsonl").write_bytes(PAYLOAD + b"x")
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, evidence)

    def test_safe_relative_paths(self):
        for path in ("", "/", "/etc/passwd", "../escape", "trades/../part",
                     "trades/./part", "trades//part", "trades\\part", "trades/part/"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                partition(path)

    def test_symlink_and_nonregular_rejected(self):
        path = self.root / "trades/part.jsonl"
        path.unlink()
        (self.root / "target").write_bytes(PAYLOAD)
        path.symlink_to(self.root / "target")
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest())
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest())
        path.unlink()
        (self.root / "trades").rmdir()
        (self.root / "elsewhere").mkdir()
        (self.root / "elsewhere/part.jsonl").write_bytes(PAYLOAD)
        (self.root / "trades").symlink_to(self.root / "elsewhere", target_is_directory=True)
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest())

    def test_hardlink_and_symlink_root_rejected(self):
        path = self.root / "trades/part.jsonl"
        os.link(path, self.root / "alias")
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest())
        (self.root / "alias").unlink()
        alias = self.root / "root-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(DatasetVerificationError):
            verify(alias, manifest())

    def test_canonical_sorted_unique_partitions(self):
        a = partition("a.jsonl")
        b = partition("b.jsonl", b"b")
        self.assertEqual(manifest(a, b).sha256, manifest(a, b).sha256)
        for parts in ((b, a), (a, a)):
            with self.assertRaises(ValueError):
                manifest(*parts)
        with self.assertRaises(TypeError):
            replace(manifest(), partitions=[a])

    def test_unknown_revoked_expired_or_changed_rights_denied(self):
        for state in (RightsStatus.UNKNOWN, RightsStatus.REVOKED):
            denied = ResearchRights(state, "notice", T0, None)
            # An immutable historical permission cannot override current revocation.
            with self.assertRaises(DatasetVerificationError):
                verify(self.root, manifest(), current_rights=denied)
            with self.assertRaises(DatasetVerificationError):
                verify(self.root, manifest(rights=denied))
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest(), current_rights=replace(RIGHTS, evidence_id="different"))
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest(), checked_at=T0 + timedelta(days=30))

    def test_point_in_time_and_retention(self):
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest(), as_of=T0 + timedelta(seconds=1))
        expired = replace(manifest(), retention_until=T0 + timedelta(seconds=3))
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, expired)
        with self.assertRaises(DatasetVerificationError):
            verify(self.root, manifest(), checked_at=T0)
        with self.assertRaises(ValueError):
            replace(partition(), observed_through=T0)

    def test_manifest_validation(self):
        for change in ({"size_bytes": -1}, {"size_bytes": True},
                       {"size_bytes": 9 * 1024 * 1024}, {"content_sha256": "bad"},
                       {"observed_from": T0.replace(tzinfo=None)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(partition(), **change)
        with self.assertRaises(ValueError):
            replace(manifest(), partitions=())
        with self.assertRaises(ValueError):
            ResearchRights(RightsStatus.SYNTHETIC_RESEARCH, "fixture-rights", T0, None)

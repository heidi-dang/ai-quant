"""Private SQLite journal durability, replay, fencing and corruption oracles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import UUID

from ai_quant.research_jobs import JobEventKind, JobStatus, replay_job
from ai_quant.research_job_store import ResearchJobStore, ResearchStoreError, _event_wire
from tests.unit.test_research_jobs import REQUEST, T, OWNER, event


def at(second):
    return T+timedelta(seconds=second)


class ResearchJobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="synthetic-research-store-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_close_reopen_lifecycle_and_exact_receipt_idempotence(self):
        with ResearchJobStore.create(self.root) as store:
            first = store.submit(REQUEST, now=at(0))
            self.assertTrue(first.created)
            self.assertEqual(first.state.status,JobStatus.QUEUED)
            self.assertFalse(store.submit(REQUEST,now=at(1)).created)
            state = store.append(event(1,JobEventKind.CLAIM,1),now=at(1)).state
            self.assertEqual(state.fence_epoch,1)
        with ResearchJobStore.open(self.root) as store:
            self.assertEqual(store.read(REQUEST.job_id,now=at(1)),state)
            done = event(2,JobEventKind.COMPLETE,2,artifact="c"*64)
            complete = store.append(done,now=at(2))
            self.assertTrue(complete.created)
            self.assertEqual(complete.state.publication.artifact_digest,"c"*64)
        with ResearchJobStore.open(self.root) as store:
            replayed = store.read(REQUEST.job_id,now=at(3))
            self.assertEqual(replayed.journal_digest,complete.state.journal_digest)
            self.assertEqual(replayed.publication,complete.state.publication)
            duplicate=store.append(done,now=at(3))
            self.assertFalse(duplicate.created)
            self.assertEqual(duplicate.state,replayed)
            self.assertEqual(len(replayed.journal),2)
            with self.assertRaises(ValueError):
                store.append(replace(done,artifact_digest="d"*64),now=at(3))

    def test_request_idempotency_scope_and_conflict(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            with self.assertRaises(ValueError):
                store.submit(replace(REQUEST,job_id=str(UUID(int=101))),now=at(0))
            with self.assertRaises(ValueError):
                store.submit(replace(REQUEST,dataset_digest="d"*64),now=at(0))
            other=replace(REQUEST,job_id=str(UUID(int=101)),owner_id="other-owner")
            self.assertTrue(store.submit(other,now=at(0)).created)
            self.assertEqual(store.read(other.job_id,now=at(0)).request,other)
            with self.assertRaises(ValueError):
                store.submit(replace(other,job_id=str(UUID(int=102)),idempotency_key="stale"),
                             now=at(100))

    def test_durable_admission_cannot_be_backdated_after_restart(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(5))
        with ResearchJobStore.open(self.root) as store:
            with self.assertRaises(ValueError):
                store.read(REQUEST.job_id,now=at(4))
            with self.assertRaises(ValueError):
                store.append(event(1,JobEventKind.CLAIM,4),now=at(4))
            self.assertTrue(store.append(event(1,JobEventKind.CLAIM,5),now=at(5)).created)

    def test_expired_lease_cannot_backdate_publication_and_new_fence_recovers(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            claim=event(1,JobEventKind.CLAIM,1)
            store.append(claim,now=at(1))
            self.assertEqual(store.read(REQUEST.job_id,now=at(11)).status,JobStatus.LEASE_EXPIRED)
            with self.assertRaises(ValueError):
                store.append(event(2,JobEventKind.COMPLETE,9,artifact="c"*64),now=at(11))
            with self.assertRaises(ValueError):
                store.append(event(2,JobEventKind.COMPLETE,11,artifact="c"*64),now=at(11))
            self.assertFalse(store.append(claim,now=at(11)).created)
        with ResearchJobStore.open(self.root) as store:
            store.append(event(2,JobEventKind.RECOVER_EXPIRED,11,actor=OWNER),now=at(11))
            store.append(event(3,JobEventKind.CLAIM,12,actor="worker-2",fence=2),now=at(12))
            with self.assertRaises(ValueError):
                store.append(event(4,JobEventKind.COMPLETE,13,artifact="d"*64),now=at(13))
            result=store.append(event(4,JobEventKind.COMPLETE,13,actor="worker-2",fence=2,
                                      artifact="c"*64),now=at(13))
            self.assertEqual(result.state.publication.fence_epoch,2)

    def test_competing_sessions_one_claim_and_exact_duplicate_once(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
        first=event(1,JobEventKind.CLAIM,1)
        second=replace(first,event_id=str(UUID(int=9000)),actor_id="worker-2")
        barrier=Barrier(2)

        def submit(item):
            with ResearchJobStore.open(self.root) as session:
                barrier.wait(timeout=5)
                try:
                    return session.append(item,now=at(1)).created
                except ValueError:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,(first,second)))
        self.assertCountEqual(results,(True,"conflict"))
        with ResearchJobStore.open(self.root) as store:
            state=store.read(REQUEST.job_id,now=at(1))
            winner=state.journal[0]
        barrier=Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,(winner,winner)))
        self.assertEqual(results,[False,False])

    def test_competing_identical_publication_creates_one_receipt(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            store.append(event(1,JobEventKind.CLAIM,1),now=at(1))
        data=event(2,JobEventKind.COMPLETE,2,artifact="c"*64)
        barrier=Barrier(2)

        def complete(_):
            with ResearchJobStore.open(self.root) as session:
                barrier.wait(timeout=5)
                return session.append(data,now=at(2)).created
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(complete,(0,1)))
        self.assertCountEqual(results,(True,False))
        with ResearchJobStore.open(self.root) as store:
            state=store.read(REQUEST.job_id,now=at(2))
            self.assertEqual(len(state.journal),2)
            self.assertEqual(state.publication.artifact_digest,"c"*64)

    def test_failed_publication_write_rolls_back_event_and_checkpoint(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            state=store.append(event(1,JobEventKind.CLAIM,1),now=at(1)).state
            complete=event(2,JobEventKind.COMPLETE,2,artifact="c"*64)
            with patch.object(ResearchJobStore,"_insert_publication",side_effect=sqlite3.OperationalError("fixture write failure")):
                with self.assertRaises(ResearchStoreError):
                    store.append(complete,now=at(2))
            self.assertEqual(store.read(REQUEST.job_id,now=at(1)),state)
        with ResearchJobStore.open(self.root) as store:
            self.assertEqual(store.read(REQUEST.job_id,now=at(1)),state)
            self.assertTrue(store.append(complete,now=at(2)).created)

    def test_sequence_identity_conflicts_and_cross_job_event_id_rejected(self):
        with ResearchJobStore.create(self.root) as store:
            other=replace(REQUEST,job_id=str(UUID(int=101)),idempotency_key="other")
            store.submit(REQUEST,now=at(0))
            store.submit(other,now=at(0))
            first=event(1,JobEventKind.CLAIM,1)
            store.append(first,now=at(1))
            collision=replace(first,job_id=other.job_id,request_digest=other.request_digest)
            with self.assertRaises(ValueError):
                store.append(collision,now=at(1))
            with self.assertRaises(ValueError):
                store.append(event(3,JobEventKind.HEARTBEAT,2),now=at(2))
            self.assertEqual(len(store.read(REQUEST.job_id,now=at(2)).journal),1)
            self.assertEqual(len(store.read(other.job_id,now=at(2)).journal),0)

    def test_corrupt_checkpoint_fails_open_and_existing_session(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            with sqlite3.connect(store.database_path) as db:
                db.execute("UPDATE jobs SET journal_digest=?",("0"*64,))
            with self.assertRaises(ResearchStoreError):
                store.read(REQUEST.job_id,now=at(0))
        with self.assertRaises(ResearchStoreError):
            ResearchJobStore.open(self.root)

    def test_malformed_canonical_event_preimage_fails_closed_even_with_rehashed_bytes(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            path=store.database_path
        raw=b'{"schema_version":1,"event":{},"event":{}}'
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO events(event_id,job_id,sequence,event_wire,event_digest) VALUES(?,?,?,?,?)",
                       (str(UUID(int=1001)),REQUEST.job_id,1,raw,sha256(raw).hexdigest()))
            db.execute("UPDATE jobs SET journal_count=1")
        with self.assertRaises(ResearchStoreError):
            ResearchJobStore.open(self.root)

    def test_missing_publication_cannot_be_reconstructed_as_success(self):
        claim=event(1,JobEventKind.CLAIM,1)
        complete=event(2,JobEventKind.COMPLETE,2,artifact="c"*64)
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            store.append(claim,now=at(1))
            path=store.database_path
        # Fault-inject a coherent terminal event and checkpoint but omit the
        # required atomically recorded publication receipt.
        state=replay_job(REQUEST,(claim,complete),now=at(2))
        raw=_event_wire(complete)
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                       (complete.event_id,complete.job_id,2,raw,sha256(raw).hexdigest()))
            db.execute("UPDATE jobs SET journal_count=2,journal_digest=?",(state.journal_digest,))
        with self.assertRaises(ResearchStoreError):
            ResearchJobStore.open(self.root)

    def test_symlink_hardlink_and_nonprivate_database_refused(self):
        with ResearchJobStore.create(self.root) as store:
            path=store.database_path
        with tempfile.TemporaryDirectory(prefix="research-link-fixture-") as other:
            other_path=Path(other)/path.name
            other_path.symlink_to(path)
            with self.assertRaises(ResearchStoreError):
                ResearchJobStore.open(Path(other))
            other_path.unlink()
            os.link(path,other_path)
            with self.assertRaises(ResearchStoreError):
                ResearchJobStore.open(self.root)
        os.chmod(path,0o644)
        with self.assertRaises(ResearchStoreError):
            ResearchJobStore.open(self.root)

    def test_schema_tamper_and_private_directory_requirements(self):
        with ResearchJobStore.create(self.root) as store:
            path=store.database_path
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
        with self.assertRaises(FileExistsError):
            ResearchJobStore.create(self.root)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE unexpected(payload TEXT)")
        with self.assertRaises(ResearchStoreError):
            ResearchJobStore.open(self.root)
        with tempfile.TemporaryDirectory(prefix="research-store-public-") as other:
            os.chmod(other,0o755)
            with self.assertRaises(ValueError):
                ResearchJobStore.create(Path(other))

    def test_live_session_rejects_replaced_private_database_file(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            path=store.database_path
            path.rename(path.with_suffix(".retained"))
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            os.close(fd)
            with self.assertRaisesRegex(ResearchStoreError,"identity changed"):
                store.read(REQUEST.job_id,now=at(0))

    def test_direct_rewrite_of_events_and_receipts_is_denied(self):
        with ResearchJobStore.create(self.root) as store:
            store.submit(REQUEST,now=at(0))
            store.append(event(1,JobEventKind.CLAIM,1),now=at(1))
            store.append(event(2,JobEventKind.COMPLETE,2,artifact="c"*64),now=at(2))
            with sqlite3.connect(store.database_path) as db:
                for statement in ("DELETE FROM events","UPDATE events SET sequence=2",
                                  "DELETE FROM publications","UPDATE publications SET publication_digest='x'",
                                  "DELETE FROM jobs","UPDATE jobs SET request_digest='x'"):
                    with self.subTest(statement=statement),self.assertRaises(sqlite3.IntegrityError):
                        db.execute(statement)
            self.assertEqual(store.read(REQUEST.job_id,now=at(2)).status,JobStatus.SUCCEEDED)


if __name__ == "__main__":
    unittest.main()

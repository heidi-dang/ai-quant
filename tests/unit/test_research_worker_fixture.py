"""Bounded deterministic synthetic worker/artifact integration oracles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from uuid import UUID

from ai_quant.domain import Environment, Scope
from ai_quant.research_job_store import ResearchJobStore
from ai_quant.research_jobs import JobStatus, ResearchRequest
from ai_quant.research_worker_fixture import (
    BaselineFixture, FixtureArtifact, MetricsFixture, ValidationFixture,
    build_artifact, claim_fixture, complete_fixture, recover_fixture, verify_artifact,
)
from tests import test_research_baseline as baseline
from tests import test_research_metrics as metrics
from tests import test_research_validation as validation


OWNER = "fixture-owner"
WORKER = "fixture-worker"
SCOPE = Scope("worker-fixture",Environment.HISTORICAL)


def baseline_fixture():
    _,replay=baseline.evidence()
    return BaselineFixture(replay,baseline.PLAN)


def validation_fixture():
    dataset=validation.fixture()
    return ValidationFixture(dataset,validation.plan(dataset),validation.at(42))


def metrics_fixture():
    dataset,experiment,split,outcomes,plan=metrics.fixture()
    return MetricsFixture(dataset,experiment,split,outcomes,plan,metrics.at(69))


def request(fixture,number=100):
    created=fixture.evidence_at+timedelta(seconds=1)
    return ResearchRequest(str(UUID(int=number)),OWNER,SCOPE,fixture.kind,
                           fixture.dataset_digest,fixture.protocol_digest,
                           f"job-{number}",created,created+timedelta(seconds=60),5,2)


def at(req,seconds):
    return req.created_at+timedelta(seconds=seconds)


def uid(number):
    return str(UUID(int=number))


class ResearchWorkerFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="synthetic-worker-")
        self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_actual_baseline_artifact_bytes_and_independent_numeric_oracle(self):
        fixture=baseline_fixture()
        req=request(fixture)
        artifact=build_artifact(req,fixture)
        self.assertEqual(artifact.artifact_digest,sha256(artifact.data).hexdigest())
        result=json.loads(artifact.data)["result"]
        self.assertEqual(Decimal(result["long_net_pnl_aud"]),Decimal("33.402"))
        self.assertEqual(Decimal(result["long_total_fees_aud"]),Decimal("2.198"))
        self.assertEqual(result["provenance_sha256"],baseline.evaluate().provenance_sha256)
        self.assertEqual(verify_artifact(req,fixture,artifact),artifact)
        with localcontext() as context:
            context.prec=2
            self.assertEqual(build_artifact(req,fixture),artifact)
        with self.assertRaises(FrozenInstanceError):
            artifact.data=b"changed"

    def test_actual_validation_and_metrics_operations_are_deterministic(self):
        split=validation_fixture()
        split_artifact=build_artifact(request(split),split)
        result=json.loads(split_artifact.data)["result"]
        self.assertEqual(result["train_ids"],["train-a","train-b"])
        self.assertEqual(result["provenance_sha256"],validation.qualify().provenance_sha256)
        self.assertEqual(result["holdout_ids"],["hold-a","hold-b"])
        metric=metrics_fixture()
        req=request(metric,101)
        artifact=build_artifact(req,metric)
        result=json.loads(artifact.data)["result"]
        self.assertEqual(Decimal(result["training_probability"]),Decimal("0.666666666667"))
        self.assertEqual(Decimal(result["holdout"]["brier_score"]),Decimal("0.277777777778"))
        self.assertEqual(result["provenance_sha256"],metrics.evaluate().provenance_sha256)
        self.assertEqual(verify_artifact(req,metric,artifact),artifact)

    def test_claim_close_reopen_complete_and_one_logical_receipt(self):
        fixture=baseline_fixture()
        req=request(fixture)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            claim=claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                                event_id=uid(201),now=at(req,1))
            self.assertTrue(claim.created)
            self.assertEqual(claim.state.fence_epoch,1)
        with ResearchJobStore.open(self.root) as store:
            artifact=build_artifact(req,fixture)
            done=complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                  event_id=uid(202),now=at(req,2),candidate=artifact)
            self.assertTrue(done.created)
            self.assertEqual(done.artifact,artifact)
            self.assertEqual(done.state.publication.artifact_digest,artifact.artifact_digest)
        with ResearchJobStore.open(self.root) as store:
            retry=complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                   event_id=uid(202),now=at(req,20))
            self.assertFalse(retry.created)
            self.assertEqual(retry.artifact,artifact)
            self.assertEqual(len(retry.state.journal),2)
            self.assertEqual(retry.state.publication,done.state.publication)
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                 event_id=uid(203),now=at(req,20))

    def test_lost_claim_expiry_recovery_and_stale_fence_after_reopen(self):
        fixture=baseline_fixture()
        req=request(fixture)
        candidate=build_artifact(req,fixture)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
        with ResearchJobStore.open(self.root) as store:
            lost=claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                               event_id=uid(201),now=at(req,6))
            self.assertFalse(lost.created)
            self.assertEqual(lost.state.status,JobStatus.LEASE_EXPIRED)
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                 event_id=uid(202),now=at(req,6),candidate=candidate)
            recovered=recover_fixture(store,req.job_id,owner_id=OWNER,event_id=uid(203),
                                      now=at(req,6))
            self.assertEqual(recovered.state.status,JobStatus.QUEUED)
            self.assertFalse(recover_fixture(store,req.job_id,owner_id=OWNER,event_id=uid(203),
                                             now=at(req,7)).created)
            second=claim_fixture(store,req.job_id,fixture,worker_id="worker-2",
                                 event_id=uid(204),now=at(req,7))
            self.assertEqual(second.state.fence_epoch,2)
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                 event_id=uid(205),now=at(req,8),candidate=candidate)
            done=complete_fixture(store,req.job_id,fixture,worker_id="worker-2",fence_epoch=2,
                                 event_id=uid(206),now=at(req,8),candidate=candidate)
            self.assertEqual(done.artifact,candidate)
            self.assertEqual(done.state.publication.fence_epoch,2)

    def test_wrong_fixture_or_artifact_bytes_cannot_publish(self):
        fixture=baseline_fixture()
        req=request(fixture)
        changed=BaselineFixture(fixture.replay,replace(fixture.plan,fee_bps=0))
        with self.assertRaises(ValueError):
            build_artifact(req,changed)
        with self.assertRaises(ValueError):
            build_artifact(req,validation_fixture())
        wrong_raw=b'{"result":"fabricated"}'
        candidate=FixtureArtifact(req.request_digest,wrong_raw,sha256(wrong_raw).hexdigest())
        with self.assertRaises(ValueError):
            verify_artifact(req,fixture,candidate)
        with self.assertRaises(ValueError):
            FixtureArtifact(req.request_digest,wrong_raw,"0"*64)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            with self.assertRaises(ValueError):
                claim_fixture(store,req.job_id,changed,worker_id=WORKER,
                              event_id=uid(201),now=at(req,1))
            claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                 event_id=uid(202),now=at(req,2),candidate=candidate)
            state=store.read(req.job_id,now=at(req,2))
            self.assertEqual(len(state.journal),1)
            self.assertIsNone(state.publication)

    def test_deadline_due_owner_timeout_and_no_worker_result(self):
        fixture=baseline_fixture()
        req=request(fixture)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            with self.assertRaises(ValueError):
                recover_fixture(store,req.job_id,owner_id=OWNER,event_id=uid(201),now=at(req,1))
            with self.assertRaises(ValueError):
                claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                              event_id=uid(201),now=at(req,60))
            with self.assertRaises(ValueError):
                recover_fixture(store,req.job_id,owner_id=WORKER,event_id=uid(202),now=at(req,60))
            result=recover_fixture(store,req.job_id,owner_id=OWNER,event_id=uid(202),now=at(req,60))
            self.assertEqual(result.state.status,JobStatus.TIMED_OUT)
            self.assertIsNone(result.state.publication)

    def test_bound_fixture_and_future_cutoff_fail_before_result(self):
        fixture=baseline_fixture()
        req=request(fixture)
        with self.assertRaises(ValueError):
            build_artifact(replace(req,created_at=fixture.evidence_at-timedelta(seconds=1)),fixture)
        with self.assertRaises(ValueError):
            BaselineFixture(replace(fixture.replay,trades=fixture.replay.trades*1024),fixture.plan)
        forged=BaselineFixture(replace(fixture.replay,provenance_sha256="0"*64),fixture.plan)
        with self.assertRaises(ValueError):
            build_artifact(request(forged),forged)
        metric=metrics_fixture()
        wrong_split=replace(metric.split,train_ids=metric.split.holdout_ids)
        forged=replace(metric,split=wrong_split)
        with self.assertRaises(ValueError):
            build_artifact(request(forged),forged)

    def test_validation_and_metrics_jobs_publish_and_rederive_after_reopen(self):
        fixtures=(validation_fixture(),metrics_fixture())
        for number,fixture in enumerate(fixtures,300):
            directory=self.root/f"job-{number}"
            directory.mkdir(mode=0o700)
            req=request(fixture,number)
            with ResearchJobStore.create(directory) as store:
                store.submit(req,now=at(req,0))
                claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                              event_id=uid(number*10+1),now=at(req,1))
                done=complete_fixture(store,req.job_id,fixture,worker_id=WORKER,
                                      fence_epoch=1,event_id=uid(number*10+2),now=at(req,2))
                self.assertTrue(done.created)
            with ResearchJobStore.open(directory) as store:
                replay=complete_fixture(store,req.job_id,fixture,worker_id=WORKER,
                                        fence_epoch=1,event_id=uid(number*10+2),now=at(req,20))
                self.assertFalse(replay.created)
                self.assertEqual(replay.artifact,done.artifact)
                self.assertEqual(replay.state.publication,done.state.publication)

    def test_artifact_and_control_identity_rejections_do_not_modify_log(self):
        fixture=baseline_fixture()
        req=request(fixture)
        artifact=build_artifact(req,fixture)
        for raw in (bytearray(artifact.data),b"",b"x"*131073):
            with self.assertRaises(ValueError):
                FixtureArtifact(req.request_digest,raw,"0"*64)
        with self.assertRaises(ValueError):
            FixtureArtifact("bad",artifact.data,artifact.artifact_digest)
        with self.assertRaises(TypeError):
            build_artifact(req,{"command":"not an operation"})
        with self.assertRaises(TypeError):
            verify_artifact(req,fixture,artifact.data)
        with self.assertRaises(ValueError):
            BaselineFixture(fixture.replay,replace(fixture.plan,
                                                   end=fixture.plan.start+fixture.plan.interval*257))
        with self.assertRaises((TypeError,ValueError)):
            replace(validation_fixture(),plan=None)
        with self.assertRaises(ValueError):
            replace(metrics_fixture(),outcomes=None)
        with self.assertRaises(ValueError):
            replace(validation_fixture(),dataset=None)
        with self.assertRaises(TypeError):
            claim_fixture(object(),req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
            with self.assertRaises(ValueError):
                claim_fixture(store,req.job_id,fixture,worker_id="different",
                              event_id=uid(201),now=at(req,2))
            with self.assertRaises(ValueError):
                recover_fixture(store,req.job_id,owner_id=OWNER,
                                event_id=uid(201),now=at(req,2))
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=True,
                                 event_id=uid(202),now=at(req,2))
            with self.assertRaises(ValueError):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,fence_epoch=1,
                                 event_id=uid(201),now=at(req,2))
            state=store.read(req.job_id,now=at(req,2))
            self.assertEqual(len(state.journal),1)
            self.assertIsNone(state.publication)

    def test_durable_digest_from_unverified_publisher_cannot_be_returned_as_artifact(self):
        from ai_quant.research_jobs import JobEvent, JobEventKind
        fixture=baseline_fixture()
        req=request(fixture)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
            # The generic research store accepts a logical hash from a
            # typed worker completion, but this worker adapter independently
            # reproduces the artifact bytes before returning publication.
            store.append(JobEvent(uid(202),req.job_id,req.request_digest,2,at(req,2),
                                  JobEventKind.COMPLETE,WORKER,1,"0"*64),now=at(req,2))
            with self.assertRaisesRegex(ValueError,"durable publication"):
                complete_fixture(store,req.job_id,fixture,worker_id=WORKER,
                                 fence_epoch=1,event_id=uid(202),now=at(req,3))

    def test_competing_sessions_publish_exactly_once(self):
        fixture=baseline_fixture()
        req=request(fixture)
        with ResearchJobStore.create(self.root) as store:
            store.submit(req,now=at(req,0))
            claim_fixture(store,req.job_id,fixture,worker_id=WORKER,
                          event_id=uid(201),now=at(req,1))
        barrier=Barrier(2)
        def complete(_):
            with ResearchJobStore.open(self.root) as session:
                barrier.wait(timeout=5)
                return complete_fixture(session,req.job_id,fixture,worker_id=WORKER,
                                        fence_epoch=1,event_id=uid(202),now=at(req,2))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(complete,(0,1)))
        self.assertCountEqual([item.created for item in results],[True,False])
        self.assertEqual(results[0].artifact,results[1].artifact)
        self.assertEqual(results[0].state.publication,results[1].state.publication)


if __name__ == "__main__":
    unittest.main()

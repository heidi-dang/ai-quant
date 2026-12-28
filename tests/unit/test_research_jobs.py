"""Deterministic synthetic research job lifecycle and fencing oracles."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from itertools import repeat
import unittest
from uuid import UUID

from ai_quant.domain import Environment, Scope
from ai_quant.research_jobs import (
    AttemptStatus, FailureCode, JobEvent, JobEventKind, JobKind, JobStatus,
    ResearchRequest, register_requests, replay_job, restore_job,
)

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
OWNER = "fixture-owner"
SCOPE = Scope("research", Environment.HISTORICAL)
JOB = str(UUID(int=100))
REQUEST = ResearchRequest(JOB, OWNER, SCOPE, JobKind.BASELINE, "a"*64, "b"*64,
                          "fixture-run", T, T+timedelta(seconds=100), 10, 2)


def event(seq, kind, time, actor="worker-1", fence=1, artifact=None, failure=None):
    return JobEvent(str(UUID(int=1000+seq)), JOB, REQUEST.request_digest, seq,
                    T+timedelta(seconds=time), kind, actor, fence, artifact, failure)


def replay(events=(), now=0):
    return replay_job(REQUEST, events, now=T+timedelta(seconds=now))


class ResearchJobTests(unittest.TestCase):
    def test_request_scope_digest_registry_and_idempotency(self):
        self.assertEqual(register_requests((REQUEST,REQUEST)), (REQUEST,))
        other = replace(REQUEST, job_id=str(UUID(int=101)))
        with self.assertRaises(ValueError):
            register_requests((REQUEST,other))
        conflict = replace(REQUEST, dataset_digest="c"*64)
        with self.assertRaises(ValueError):
            register_requests((REQUEST, conflict))
        other = replace(other, owner_id="other-owner")
        self.assertEqual(len(register_requests((REQUEST,other))),2)
        self.assertNotEqual(REQUEST.request_digest, conflict.request_digest)
        self.assertEqual(REQUEST.idempotency_digest, conflict.idempotency_digest)
        self.assertNotEqual(REQUEST.idempotency_digest, other.idempotency_digest)
        for environment in (Environment.DEMO, Environment.SUPERVISED_LIVE,
                            Environment.AUTONOMOUS_LIVE):
            with self.assertRaises(ValueError):
                replace(REQUEST,scope=Scope("research",environment))
        with self.assertRaises(FrozenInstanceError):
            REQUEST.owner_id = "other"

    def test_claim_heartbeat_completion_and_exact_duplicate_no_publication_twice(self):
        claim = event(1,JobEventKind.CLAIM,1)
        beat = event(2,JobEventKind.HEARTBEAT,9)
        done = event(3,JobEventKind.COMPLETE,18,artifact="c"*64)
        running = replay((claim,beat),now=18)
        self.assertEqual(running.status,JobStatus.RUNNING)
        self.assertEqual(running.attempts[-1].lease_expires_at,T+timedelta(seconds=19))
        done_state = replay((claim,beat,done),now=19)
        self.assertEqual(done_state.status,JobStatus.SUCCEEDED)
        self.assertEqual(done_state.publication.artifact_digest,"c"*64)
        self.assertEqual(done_state.publication.publication_event_id,done.event_id)
        self.assertEqual(done_state.publication.fence_epoch,1)
        self.assertEqual(done_state.attempts[-1].status,AttemptStatus.SUCCEEDED)
        self.assertEqual(done_state,replay((claim,claim,beat,done,done),now=19))
        with self.assertRaises(ValueError):
            replay((claim,beat,done,event(4,JobEventKind.COMPLETE,19,artifact="d"*64)),now=19)

    def test_expiry_is_visible_and_old_worker_fenced_after_recovery(self):
        claim = event(1,JobEventKind.CLAIM,1)
        expired = replay((claim,),now=11)
        self.assertEqual(expired.status,JobStatus.LEASE_EXPIRED)
        self.assertIsNone(expired.publication)
        for kind, kwargs in ((JobEventKind.HEARTBEAT,{}),
                             (JobEventKind.COMPLETE,{"artifact":"c"*64}),
                             (JobEventKind.CLAIM,{"fence":2,"actor":"worker-2"})):
            with self.assertRaises(ValueError):
                replay((claim,event(2,kind,11,**kwargs)),now=11)
        recover = event(2,JobEventKind.RECOVER_EXPIRED,11,actor=OWNER)
        second = event(3,JobEventKind.CLAIM,12,actor="worker-2",fence=2)
        state = replay((claim,recover,second),now=12)
        self.assertEqual(state.fence_epoch,2)
        self.assertEqual(state.attempts[0].status,AttemptStatus.EXPIRED)
        self.assertEqual(state.attempts[1].worker_id,"worker-2")
        with self.assertRaises(ValueError):
            replay((claim,recover,second,event(4,JobEventKind.COMPLETE,13,artifact="d"*64)),now=13)
        complete = event(4,JobEventKind.COMPLETE,13,actor="worker-2",fence=2,artifact="c"*64)
        self.assertEqual(replay((claim,recover,second,complete),now=13).status,JobStatus.SUCCEEDED)

    def test_recovery_attempt_limit_and_explicit_failure(self):
        events = (event(1,JobEventKind.CLAIM,1),
                  event(2,JobEventKind.RECOVER_EXPIRED,11,actor=OWNER),
                  event(3,JobEventKind.CLAIM,12,actor="worker-2",fence=2),
                  event(4,JobEventKind.RECOVER_EXPIRED,22,actor=OWNER,fence=2))
        state = replay(events,now=22)
        self.assertEqual(state.status,JobStatus.FAILED)
        self.assertEqual(state.failure_code,FailureCode.ATTEMPTS_EXHAUSTED)
        with self.assertRaises(ValueError):
            replay((*events,event(5,JobEventKind.CLAIM,23,fence=3)),now=23)
        fail = event(2,JobEventKind.FAIL,2,failure=FailureCode.INVALID_OUTPUT)
        state = replay((event(1,JobEventKind.CLAIM,1),fail),now=2)
        self.assertEqual(state.status,JobStatus.FAILED)
        self.assertEqual(state.attempts[0].status,AttemptStatus.FAILED)
        self.assertEqual(state.failure_code,FailureCode.INVALID_OUTPUT)
        self.assertIsNone(state.publication)

    def test_retryable_worker_failure_consumes_attempt_and_new_fence(self):
        fail = event(2,JobEventKind.FAIL,2,failure=FailureCode.WORKER_ERROR)
        events = (event(1,JobEventKind.CLAIM,1), fail)
        queued = replay(events,now=2)
        self.assertEqual(queued.status,JobStatus.QUEUED)
        self.assertEqual(queued.attempts[0].status,AttemptStatus.FAILED)
        second = event(3,JobEventKind.CLAIM,3,fence=2,actor="worker-2")
        state = replay((*events,second),now=3)
        self.assertEqual(state.fence_epoch,2)
        self.assertEqual(state.status,JobStatus.RUNNING)

    def test_explicit_timeout_deadline_clamps_lease(self):
        claim = event(1,JobEventKind.CLAIM,95)
        state = replay((claim,),now=99)
        self.assertEqual(state.attempts[0].lease_expires_at,REQUEST.deadline_at)
        self.assertEqual(replay((claim,),now=100).status,JobStatus.TIMEOUT_DUE)
        with self.assertRaises(ValueError):
            replay((claim,event(2,JobEventKind.COMPLETE,100,artifact="c"*64)),now=100)
        timeout = event(2,JobEventKind.TIMEOUT,100,actor=OWNER)
        state = replay((claim,timeout),now=100)
        self.assertEqual(state.status,JobStatus.TIMED_OUT)
        self.assertEqual(state.attempts[0].status,AttemptStatus.TIMED_OUT)
        self.assertEqual(replay((),now=100).status,JobStatus.TIMEOUT_DUE)
        self.assertEqual(replay((event(1,JobEventKind.TIMEOUT,100,actor=OWNER,fence=0),),now=100).status,
                         JobStatus.TIMED_OUT)

    def test_cancellation_and_owner_controls(self):
        cancel = event(1,JobEventKind.CANCEL,1,actor=OWNER,fence=0)
        self.assertEqual(replay((cancel,),now=1).status,JobStatus.CANCELLED)
        claim = event(1,JobEventKind.CLAIM,1)
        active_cancel = event(2,JobEventKind.CANCEL,2,actor=OWNER)
        state = replay((claim,active_cancel),now=2)
        self.assertEqual(state.attempts[0].status,AttemptStatus.CANCELLED)
        self.assertIsNone(state.publication)
        with self.assertRaises(ValueError):
            replay((claim,event(2,JobEventKind.CANCEL,2)),now=2)
        with self.assertRaises(ValueError):
            replay((claim,event(2,JobEventKind.RECOVER_EXPIRED,2,actor=OWNER)),now=2)
        with self.assertRaises(ValueError):
            replay((claim,event(2,JobEventKind.TIMEOUT,2,actor=OWNER)),now=2)

    def test_event_scope_digest_identity_sequence_and_future_rejected(self):
        claim = event(1,JobEventKind.CLAIM,1)
        for item in (replace(claim,job_id=str(UUID(int=101))),
                     replace(claim,request_digest="d"*64),
                     replace(claim,sequence=2),replace(claim,fence_epoch=2),
                     replace(claim,observed_at=T-timedelta(seconds=1))):
            with self.assertRaises(ValueError):
                replay((item,),now=1)
        with self.assertRaises(ValueError):
            replay((claim,),now=0)
        with self.assertRaises(ValueError):
            replay((claim,replace(claim,actor_id="worker-2")),now=1)
        with self.assertRaises(ValueError):
            replay((claim,event(2,JobEventKind.HEARTBEAT,2,actor="worker-2")),now=2)

    def test_no_arbitrary_commands_or_malformed_payloads(self):
        with self.assertRaises((TypeError,ValueError)):
            replace(REQUEST,kind="shell command")
        with self.assertRaises((TypeError,ValueError)):
            replace(REQUEST,lease_seconds=True)
        with self.assertRaises((TypeError,ValueError)):
            replace(REQUEST,max_attempts=0)
        with self.assertRaises((TypeError,ValueError)):
            replace(REQUEST,deadline_at=T+timedelta(days=2))
        base = event(1,JobEventKind.CLAIM,1)
        for changes in ({"artifact_digest":"c"*64},{"sequence":True},{"fence_epoch":True},
                        {"kind":"run command"},{"actor_id":"worker; shell"}):
            with self.assertRaises((TypeError,ValueError)):
                replace(base,**changes)

    def test_restore_after_process_loss_rechecks_lease_and_pin(self):
        claim = event(1,JobEventKind.CLAIM,1)
        state = replay((claim,),now=2)
        recovered = restore_job(REQUEST, state.journal, state.journal_digest,
                                now=T+timedelta(seconds=12))
        self.assertEqual(recovered.status,JobStatus.LEASE_EXPIRED)
        self.assertEqual(recovered.journal_digest,state.journal_digest)
        with self.assertRaises(ValueError):
            restore_job(REQUEST, (), state.journal_digest, now=T+timedelta(seconds=12))
        with self.assertRaises(ValueError):
            restore_job(REQUEST, (replace(claim,actor_id="other"),), state.journal_digest,
                        now=T+timedelta(seconds=12))

    def test_lease_clamp_handles_maximum_utc_datetime(self):
        deadline = datetime.max.replace(tzinfo=timezone.utc)
        request = replace(REQUEST, created_at=deadline-timedelta(seconds=20),
                          deadline_at=deadline)
        event_at = deadline-timedelta(seconds=1)
        claim = replace(event(1,JobEventKind.CLAIM,1), request_digest=request.request_digest,
                        observed_at=event_at)
        state = replay_job(request, (claim,), now=event_at)
        self.assertEqual(state.attempts[0].lease_expires_at,deadline)

    def test_request_and_event_identity_reject_noncanonical_ids_and_digests(self):
        for invalid in ("bad-id", str(UUID(int=0)), "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                replace(REQUEST, job_id=invalid)
        for invalid in ("a"*63, "A"*64, "z"*64, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                replace(REQUEST, protocol_digest=invalid)
        claim = event(1,JobEventKind.CLAIM,1)
        with self.assertRaises(ValueError):
            replace(claim, event_id=str(UUID(int=0)))
        with self.assertRaises(ValueError):
            replace(claim, request_digest="invalid")

    def test_submission_and_journal_flood_bounds_reject_without_partial_state(self):
        # Identical retries are accepted as one logical record, but the
        # input bound must still prevent an unending duplicate flood.
        self.assertEqual(register_requests(repeat(REQUEST,1000)),(REQUEST,))
        with self.assertRaisesRegex(ValueError,"excessive"):
            register_requests(repeat(REQUEST,1001))
        with self.assertRaises(ValueError):
            register_requests((REQUEST,{"job_id": JOB}))
        claim = event(1,JobEventKind.CLAIM,1)
        valid = replay(repeat(claim,100),now=1)
        self.assertEqual(len(valid.journal),1)
        self.assertIsNone(valid.publication)
        with self.assertRaisesRegex(ValueError,"excessive"):
            replay(repeat(claim,20001),now=1)
        with self.assertRaises(ValueError):
            replay((claim,{"event_id": claim.event_id}),now=1)

    def test_conflicting_completion_and_failure_payloads_are_not_worker_effects(self):
        done = event(2,JobEventKind.COMPLETE,2,artifact="c"*64)
        with self.assertRaises(ValueError):
            replace(done,failure_code=FailureCode.WORKER_ERROR)
        fail = event(2,JobEventKind.FAIL,2,failure=FailureCode.WORKER_ERROR)
        for changes in ({"failure_code":None},{"failure_code":"worker_error"},
                        {"failure_code":FailureCode.ATTEMPTS_EXHAUSTED},
                        {"artifact_digest":"c"*64}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(fail,**changes)

    def test_precreation_observation_and_untyped_restore_are_denied(self):
        with self.assertRaises(ValueError):
            replay((),now=-1)
        with self.assertRaises(TypeError):
            replay_job({"job_id":JOB},(),now=T)
        claim = event(1,JobEventKind.CLAIM,1)
        state = replay((claim,),now=1)
        with self.assertRaises(TypeError):
            restore_job(REQUEST,list(state.journal),state.journal_digest,
                        now=T+timedelta(seconds=1))
        self.assertEqual(restore_job(REQUEST,state.journal,state.journal_digest,
                                     now=T+timedelta(seconds=1)),state)

    def test_retryable_failures_exhaust_budget_and_preserve_attempt_causes(self):
        events = (
            event(1,JobEventKind.CLAIM,1),
            event(2,JobEventKind.FAIL,2,failure=FailureCode.WORKER_ERROR),
            event(3,JobEventKind.CLAIM,3,actor="worker-2",fence=2),
            event(4,JobEventKind.FAIL,4,actor="worker-2",fence=2,
                  failure=FailureCode.RESOURCE_LIMIT),
        )
        failed = replay(events,now=5)
        self.assertEqual(failed.status,JobStatus.FAILED)
        self.assertEqual(failed.failure_code,FailureCode.ATTEMPTS_EXHAUSTED)
        self.assertEqual(tuple(attempt.failure_code for attempt in failed.attempts),
                         (FailureCode.WORKER_ERROR,FailureCode.RESOURCE_LIMIT))
        self.assertEqual(tuple(attempt.status for attempt in failed.attempts),
                         (AttemptStatus.FAILED,AttemptStatus.FAILED))
        self.assertIsNone(failed.publication)
        with self.assertRaises(ValueError):
            replay((*events,event(5,JobEventKind.CLAIM,5,fence=3)),now=5)

    def test_checkpoint_digest_is_deterministic_and_observation_time_explicit(self):
        claim = event(1,JobEventKind.CLAIM,1)
        first = replay((claim,),now=2)
        later = replay((claim,),now=12)
        self.assertEqual(first.journal_digest,later.journal_digest)
        self.assertNotEqual(first.state_digest,later.state_digest)
        self.assertEqual(first.journal_digest,replay((claim,claim),now=2).journal_digest)


if __name__ == "__main__":
    unittest.main()

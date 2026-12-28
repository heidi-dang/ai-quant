"""Synthetic research resource admission, priority and exact replay fixtures."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import unittest

from ai_quant.research_resource_budget import (
    AdmissionCall,
    AdmissionDecision,
    Allocation,
    QueuedWork,
    ReleaseDecision,
    AdmissionOutcome,
    AdmissionReason,
    ReleaseCall,
    ReleaseOutcome,
    ResearchResourceBudget,
    ResourcePolicy,
    ResourceQuota,
    ResourceRequest,
    WorkPriority,
    replay_resource_budget,
)

A = "fixture-sleeve-a"
B = "fixture-sleeve-b"
C = "fixture-sleeve-c"
MONITORING = WorkPriority.MONITORING
INTERACTIVE = WorkPriority.INTERACTIVE_RESEARCH
BATCH = WorkPriority.BATCH_RESEARCH


def request(job_id, sleeve=A, priority=BATCH, work=1, memory=1, lease=100):
    return ResourceRequest(job_id, sleeve, priority, work, memory, lease)


def policy(**overrides):
    values = {
        "sleeves": (A, B, C),
        "total_work_units": 10,
        "total_memory_units": 16,
        "monitoring_reserve_work_units": 2,
        "monitoring_reserve_memory_units": 4,
        "job_quota": ResourceQuota(4, 8),
        "sleeve_quota": ResourceQuota(6, 12),
        "queue_limit": 2,
        "max_lease_ms": 1000,
    }
    values.update(overrides)
    return ResourcePolicy(**values)


class ResearchResourceBudgetTests(unittest.TestCase):
    def test_job_and_sleeve_quotas_reserve_monitoring_capacity(self):
        budget = ResearchResourceBudget(policy(queue_limit=0))
        self.assertEqual(
            budget.admit(request("fixture-job-1", work=5, memory=8), 0).reason,
            AdmissionReason.JOB_QUOTA,
        )
        self.assertEqual(
            budget.admit(request("fixture-job-2", work=4, memory=9), 0).reason,
            AdmissionReason.JOB_QUOTA,
        )
        first = budget.admit(request("fixture-job-3", work=4, memory=8), 0)
        self.assertEqual(first.outcome, AdmissionOutcome.ADMITTED)
        second = budget.admit(request("fixture-job-4", work=2, memory=4), 0)
        self.assertEqual(second.outcome, AdmissionOutcome.ADMITTED)
        self.assertEqual(
            budget.admit(request("fixture-job-5", work=1, memory=1), 0).reason,
            AdmissionReason.SLEEVE_QUOTA,
        )
        reserved = budget.admit(request("fixture-job-6", sleeve=B, work=1, memory=1), 0)
        self.assertEqual(reserved.outcome, AdmissionOutcome.SHED)
        self.assertEqual(reserved.reason, AdmissionReason.MONITORING_RESERVE)
        monitor = budget.admit(
            request("fixture-job-7", sleeve=B, priority=MONITORING, work=2, memory=4), 0
        )
        self.assertEqual(monitor.outcome, AdmissionOutcome.ADMITTED)
        capacity = budget.admit(
            request("fixture-job-8", sleeve=C, priority=INTERACTIVE, work=1, memory=1), 0
        )
        self.assertEqual(capacity.outcome, AdmissionOutcome.SHED)
        self.assertEqual(capacity.reason, AdmissionReason.CAPACITY)
        self.assertEqual(
            budget.admit(
                request("fixture-job-9", sleeve=C, priority=MONITORING, work=1, memory=1), 0
            ).reason,
            AdmissionReason.CAPACITY,
        )
        released = budget.release("fixture-job-3", 10)
        self.assertEqual(released.outcome, ReleaseOutcome.RELEASED)
        self.assertEqual(budget.snapshot().used_work_units, 4)
        self.assertEqual(budget.snapshot().used_memory_units, 8)
        after = budget.admit(request("fixture-job-10", sleeve=B, work=3, memory=3), 10)
        self.assertEqual(after.outcome, AdmissionOutcome.ADMITTED)
        snapshot = budget.snapshot()
        self.assertEqual(snapshot.used_work_units, 7)
        self.assertEqual(snapshot.used_memory_units, 11)

    def test_priority_queue_drains_in_priority_order(self):
        budget = ResearchResourceBudget(
            policy(
                sleeves=(A, B),
                total_work_units=4,
                total_memory_units=4,
                monitoring_reserve_work_units=1,
                monitoring_reserve_memory_units=1,
                job_quota=ResourceQuota(2, 2),
                sleeve_quota=ResourceQuota(4, 4),
            )
        )
        self.assertTrue(budget.admit(
            request("fixture-job-active", priority=INTERACTIVE, work=2, memory=2), 0
        ).admitted)
        self.assertTrue(budget.admit(
            request("fixture-job-active-2", priority=INTERACTIVE), 0
        ).admitted)
        self.assertTrue(
            budget.admit(
                request("fixture-job-monitor", priority=MONITORING), 0
            ).admitted
        )
        self.assertEqual(
            budget.admit(
                request("fixture-job-batch", sleeve=B, priority=BATCH), 0
            ).outcome,
            AdmissionOutcome.QUEUED,
        )
        self.assertEqual(
            budget.admit(
                request("fixture-job-interactive", sleeve=B, priority=INTERACTIVE), 0
            ).outcome,
            AdmissionOutcome.QUEUED,
        )
        self.assertEqual(
            tuple(item.request.job_id for item in budget.snapshot().queued),
            ("fixture-job-interactive", "fixture-job-batch"),
        )
        released = budget.release("fixture-job-active", 10)
        self.assertEqual(released.outcome, ReleaseOutcome.RELEASED)
        self.assertEqual(released.activated, ("fixture-job-interactive",))
        self.assertEqual(
            tuple(item.request.job_id for item in budget.snapshot().queued),
            ("fixture-job-batch",),
        )
        second = budget.release("fixture-job-monitor", 20)
        self.assertEqual(second.activated, ("fixture-job-batch",))
        self.assertEqual(budget.snapshot().queued, ())

    def test_bounded_queue_evicts_worst_priority_and_sheds_deterministically(self):
        budget = ResearchResourceBudget(
            policy(
                sleeves=(A, B),
                total_work_units=3,
                total_memory_units=3,
                monitoring_reserve_work_units=1,
                monitoring_reserve_memory_units=1,
                job_quota=ResourceQuota(2, 2),
                sleeve_quota=ResourceQuota(3, 3),
                queue_limit=1,
            )
        )
        self.assertTrue(budget.admit(request("fixture-job-active", work=2, memory=2), 0).admitted)
        self.assertTrue(
            budget.admit(request("fixture-job-monitor", priority=MONITORING), 0).admitted
        )
        queued = budget.admit(request("fixture-job-batch", sleeve=B, priority=BATCH), 0)
        self.assertEqual(queued.outcome, AdmissionOutcome.QUEUED)
        replaced = budget.admit(
            request("fixture-job-interactive", sleeve=B, priority=INTERACTIVE), 0
        )
        self.assertEqual(replaced.outcome, AdmissionOutcome.QUEUED)
        self.assertEqual(replaced.evicted_job_id, "fixture-job-batch")
        self.assertEqual(
            tuple(item.request.job_id for item in budget.snapshot().queued),
            ("fixture-job-interactive",),
        )
        shed = budget.admit(request("fixture-job-batch-2", sleeve=B, priority=BATCH), 0)
        self.assertEqual(shed.outcome, AdmissionOutcome.SHED)
        self.assertEqual(shed.reason, AdmissionReason.QUEUE_FULL)
        self.assertEqual(
            budget.admit(
                request("fixture-job-interactive-2", sleeve=B, priority=INTERACTIVE), 0
            ).reason,
            AdmissionReason.QUEUE_FULL,
        )
        blocked = budget.release("fixture-job-monitor", 5)
        self.assertEqual(blocked.activated, ())
        activated = budget.release("fixture-job-active", 5)
        self.assertEqual(activated.activated, ("fixture-job-interactive",))

    def test_zero_queue_limit_sheds_with_overload_reason(self):
        budget = ResearchResourceBudget(
            policy(
                sleeves=(A,),
                total_work_units=3,
                total_memory_units=3,
                monitoring_reserve_work_units=1,
                monitoring_reserve_memory_units=1,
                job_quota=ResourceQuota(2, 2),
                sleeve_quota=ResourceQuota(3, 3),
                queue_limit=0,
            )
        )
        self.assertTrue(budget.admit(request("fixture-job-active", work=2, memory=2), 0).admitted)
        shed = budget.admit(request("fixture-job-next"), 0)
        self.assertEqual(shed.outcome, AdmissionOutcome.SHED)
        self.assertEqual(shed.reason, AdmissionReason.MONITORING_RESERVE)

    def test_lease_expiry_clock_guard_and_queue_drain_are_exact(self):
        small = policy(
            total_work_units=4,
            total_memory_units=4,
            monitoring_reserve_work_units=1,
            monitoring_reserve_memory_units=1,
            job_quota=ResourceQuota(3, 3),
            sleeve_quota=ResourceQuota(4, 4),
        )
        budget = ResearchResourceBudget(small)
        first = budget.admit(request("fixture-job-1", priority=INTERACTIVE, work=3, memory=3), 100)
        self.assertTrue(first.admitted)
        queued = budget.admit(
            request("fixture-job-2", priority=INTERACTIVE, work=1, memory=1, lease=50), 199
        )
        self.assertEqual(queued.outcome, AdmissionOutcome.QUEUED)
        admitted = budget.admit(
            request("fixture-job-3", sleeve=B, priority=MONITORING, lease=10), 200
        )
        self.assertTrue(admitted.admitted)
        self.assertEqual(admitted.activated, ("fixture-job-2",))
        active = {item.request.job_id: item for item in budget.snapshot().active}
        self.assertEqual(active["fixture-job-2"].admitted_at_ms, 200)
        self.assertEqual(active["fixture-job-2"].expires_at_ms, 250)
        self.assertEqual(active["fixture-job-3"].expires_at_ms, 210)
        regressed = budget.release("fixture-job-2", 199)
        self.assertEqual(regressed.outcome, ReleaseOutcome.CLOCK_REGRESSION)
        self.assertEqual(regressed.activated, ())
        regressed_request = budget.admit(request("fixture-job-late"), 199)
        self.assertEqual(regressed_request.outcome, AdmissionOutcome.REJECTED)
        self.assertEqual(regressed_request.reason, AdmissionReason.CLOCK_REGRESSION)
        self.assertIn("fixture-job-2", {
            item.request.job_id for item in budget.snapshot().active
        })
        self.assertNotIn("fixture-job-late", budget.snapshot().seen_job_ids)
        released = budget.release("fixture-job-2", 200)
        self.assertEqual(released.outcome, ReleaseOutcome.RELEASED)
        unknown = budget.release("fixture-job-none", 210)
        self.assertEqual(unknown.outcome, ReleaseOutcome.UNKNOWN_JOB)
        self.assertEqual(budget.snapshot().active, ())
        self.assertEqual(budget.snapshot().used_work_units, 0)
        self.assertEqual(budget.snapshot().used_memory_units, 0)

    def test_duplicates_unknown_sleeves_and_queued_cancellation_fail_closed(self):
        budget = ResearchResourceBudget(
            policy(
                sleeves=(A,),
                total_work_units=3,
                total_memory_units=3,
                monitoring_reserve_work_units=1,
                monitoring_reserve_memory_units=1,
                job_quota=ResourceQuota(2, 2),
                sleeve_quota=ResourceQuota(3, 3),
            )
        )
        unknown = budget.admit(request("fixture-job-1", sleeve=B), 100)
        self.assertEqual(unknown.outcome, AdmissionOutcome.REJECTED)
        self.assertEqual(unknown.reason, AdmissionReason.UNKNOWN_SLEEVE)
        accepted = budget.admit(request("fixture-job-1", work=2, memory=2), 50)
        self.assertTrue(accepted.admitted)
        duplicate = budget.admit(request("fixture-job-1", work=1, memory=1), 50)
        self.assertEqual(duplicate.outcome, AdmissionOutcome.REJECTED)
        self.assertEqual(duplicate.reason, AdmissionReason.DUPLICATE)
        self.assertEqual(budget.snapshot().used_work_units, 2)
        queued = budget.admit(request("fixture-job-2"), 50)
        self.assertEqual(queued.outcome, AdmissionOutcome.QUEUED)
        cancelled = budget.release("fixture-job-2", 50)
        self.assertEqual(cancelled.outcome, ReleaseOutcome.CANCELLED)
        self.assertEqual(budget.snapshot().queued, ())
        lease = budget.admit(request("fixture-job-3", sleeve=A, lease=1001), 50)
        self.assertEqual(lease.outcome, AdmissionOutcome.REJECTED)
        self.assertEqual(lease.reason, AdmissionReason.LEASE_LIMIT)
        self.assertEqual(budget.release("fixture-job-1", 50).outcome, ReleaseOutcome.RELEASED)
        reused = budget.admit(request("fixture-job-1"), 50)
        self.assertEqual(reused.reason, AdmissionReason.DUPLICATE)

    def test_invalid_types_bounds_and_policy_invariants(self):
        for quota in (
            lambda: ResourceQuota(True, 1),
            lambda: ResourceQuota(0, 1),
            lambda: ResourceQuota(1, 1_000_000),
        ):
            with self.subTest(quota=quota), self.assertRaises(ValueError):
                quota()
        cases = (
            {"sleeves": ()},
            {"sleeves": (A, A)},
            {"sleeves": ("not-fixture",)},
            {"total_work_units": 1},
            {"monitoring_reserve_work_units": 0},
            {"monitoring_reserve_work_units": 10},
            {"monitoring_reserve_memory_units": 16},
            {"job_quota": ResourceQuota(7, 1), "sleeve_quota": ResourceQuota(6, 12)},
            {"sleeve_quota": ResourceQuota(11, 12)},
            {"queue_limit": -1},
            {"queue_limit": 1000},
            {"max_lease_ms": 0},
            {"max_lease_ms": 10**9},
            {"sleeves": [A]},
            {"total_work_units": True},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                policy(**changes)
        for args in (
            ("job", A, BATCH, 1, 1, 1),
            ("fixture-job", "sleeve", BATCH, 1, 1, 1),
            ("fixture-job", A, "batch", 1, 1, 1),
            ("fixture-job", A, BATCH, True, 1, 1),
            ("fixture-job", A, BATCH, 0, 1, 1),
            ("fixture-job", A, BATCH, 1, 1_000_000, 1),
            ("fixture-job", A, BATCH, 1, 1, 0),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                ResourceRequest(*args)
        with self.assertRaises(ValueError):
            ResearchResourceBudget(None)
        budget = ResearchResourceBudget(policy())
        for bad_now in (-1, True, 2**63 - 1):
            with self.subTest(bad_now=bad_now), self.assertRaises(ValueError):
                budget.admit(request("fixture-job-1"), bad_now)
        with self.assertRaises(ValueError):
            budget.admit("fixture-job-1", 0)
        with self.assertRaises(ValueError):
            budget.release("bad-id", 0)
        with self.assertRaises(ValueError):
            budget.release("fixture-job-1", True)
        with self.assertRaises(ValueError):
            AdmissionCall(0, None)
        with self.assertRaises(ValueError):
            ReleaseCall(-1, "fixture-job-1")

    def test_concurrent_requests_are_serialized_and_exactly_replayed(self):
        concurrent_policy = policy(
            sleeves=(A, B),
            total_work_units=6,
            total_memory_units=6,
            monitoring_reserve_work_units=2,
            monitoring_reserve_memory_units=2,
            job_quota=ResourceQuota(2, 2),
            sleeve_quota=ResourceQuota(6, 6),
            queue_limit=0,
        )
        budget = ResearchResourceBudget(concurrent_policy)
        barrier = Barrier(10)

        def compete(index):
            barrier.wait(timeout=2)
            sleeve = A if index % 2 else B
            return budget.admit(
                request(
                    f"fixture-job-{index}",
                    sleeve=sleeve,
                    priority=INTERACTIVE,
                    work=1,
                    memory=1,
                    lease=100,
                ),
                500,
            )

        with ThreadPoolExecutor(max_workers=10) as pool:
            decisions = tuple(pool.map(compete, range(10)))
        self.assertEqual(sum(decision.admitted for decision in decisions), 4)
        self.assertEqual(
            sum(
                decision.reason is AdmissionReason.MONITORING_RESERVE
                for decision in decisions
            ),
            6,
        )
        snapshot = budget.snapshot()
        self.assertEqual(snapshot.used_work_units, 4)
        self.assertEqual(snapshot.used_memory_units, 4)
        self.assertEqual(len(snapshot.active), 4)
        self.assertEqual(snapshot.queued, ())
        receipt = budget.replay()
        self.assertEqual(receipt.snapshot.digest, snapshot.digest)
        self.assertEqual(len(receipt.decisions), 10)
        self.assertEqual(receipt.digest, replay_resource_budget(
            concurrent_policy, budget.journal
        ).digest)
        self.assertEqual(receipt.digest, replay_resource_budget(
            concurrent_policy, budget.journal
        ).digest)
        replayed = {item.job_id: item for item in receipt.decisions}
        self.assertEqual(
            {item.job_id: item for item in decisions},
            replayed,
        )
        self.assertEqual(budget.snapshot().digest, snapshot.digest)

    def test_fixed_trace_replays_exactly_and_verifies_pinned_digest(self):
        fixed = policy(
            sleeves=(A, B),
            total_work_units=4,
            total_memory_units=4,
            monitoring_reserve_work_units=1,
            monitoring_reserve_memory_units=1,
            job_quota=ResourceQuota(3, 3),
            sleeve_quota=ResourceQuota(4, 4),
        )

        def run():
            budget = ResearchResourceBudget(fixed)
            decisions = (
                budget.admit(
                    request("fixture-job-1", priority=INTERACTIVE, work=2, memory=2), 0
                ),
                budget.admit(
                    request("fixture-job-2", priority=INTERACTIVE), 0
                ),
                budget.admit(
                    request("fixture-job-3", priority=INTERACTIVE), 0
                ),
                budget.admit(request("fixture-job-4", sleeve=B, work=2, memory=2), 0),
                budget.admit(
                    request("fixture-job-5", sleeve=B, priority=MONITORING), 0
                ),
                budget.release("fixture-job-1", 50),
                budget.admit(
                    request("fixture-job-6", priority=INTERACTIVE), 100
                ),
                budget.release("fixture-job-unknown", 200),
                budget.admit(request("fixture-job-6"), 200),
                budget.release("fixture-job-4", 199),
            )
            return budget, decisions

        first_budget, first_decisions = run()
        second_budget, second_decisions = run()
        self.assertEqual(first_decisions, second_decisions)
        self.assertEqual(
            first_budget.snapshot().digest, second_budget.snapshot().digest
        )
        receipt = first_budget.replay()
        self.assertEqual(receipt.decisions, first_decisions)
        self.assertEqual(receipt.snapshot.digest, first_budget.snapshot().digest)
        self.assertEqual(receipt.digest, second_budget.replay().digest)
        pinned = replay_resource_budget(
            fixed, first_budget.journal, expected_digest=receipt.digest
        )
        self.assertEqual(pinned.digest, receipt.digest)
        with self.assertRaises(ValueError):
            replay_resource_budget(fixed, first_budget.journal, expected_digest="0" * 64)
        with self.assertRaises(ValueError):
            replay_resource_budget(fixed, first_budget.journal, expected_digest="bad")
        calls = list(first_budget.journal)
        calls[0] = replace(calls[0], now_ms=calls[0].now_ms + 1)
        changed = replay_resource_budget(fixed, tuple(calls))
        self.assertNotEqual(changed.digest, receipt.digest)
        with self.assertRaises(ValueError):
            replay_resource_budget(fixed, (AdmissionCall(0, request("fixture-job-1")), "bad"))


class ResourceBudgetAdditionalEdges(unittest.TestCase):
    def test_typed_allocation_and_queue_records(self):
        job = request("fixture-job")
        for invalid in ({"job_quota": None}, {"sleeve_quota": None}):
            with self.assertRaisesRegex(ValueError, "Explicit job and sleeve quotas"):
                policy(**invalid)
        with self.assertRaisesRegex(ValueError, "immutable resource request"):
            Allocation("job", 0, 1)
        with self.assertRaisesRegex(ValueError, "expiry must follow admission"):
            Allocation(job, 5, 5)
        self.assertEqual(Allocation(job, 5, 6).expires_at_ms, 6)
        with self.assertRaisesRegex(ValueError, "immutable queued request"):
            QueuedWork("job", 0, 1)
        self.assertEqual(QueuedWork(job, 0, 1).request, job)

    def test_typed_decisions_cannot_report_malformed_activated_jobs(self):
        for outcome, reason in (("admitted", AdmissionReason.ADMITTED),
                                (AdmissionOutcome.ADMITTED, "admitted")):
            with self.assertRaisesRegex(ValueError, "Explicit admission outcome and reason"):
                AdmissionDecision(outcome, reason, "fixture-job")
        for activated in (["fixture-job"], (1,)):
            with self.assertRaisesRegex(ValueError, "immutable activated job tuple"):
                AdmissionDecision(AdmissionOutcome.ADMITTED, AdmissionReason.ADMITTED,
                                  "fixture-job", activated)
            with self.assertRaisesRegex(ValueError, "immutable activated job tuple"):
                ReleaseDecision("fixture-job", ReleaseOutcome.RELEASED, activated)
        with self.assertRaisesRegex(ValueError, "Explicit release outcome"):
            ReleaseDecision("fixture-job", "released")

    def test_journal_limit_exactly_10000_calls_and_replay_rejects_extra(self):
        budget = ResearchResourceBudget(policy())
        initial = budget.snapshot()
        self.assertIsNone(initial.as_of_ms)
        self.assertEqual(initial.active, ())
        # Unknown release is a legitimate bounded journal call with no resource
        # effects; filling the exact limit does not allocate or launch any job.
        call = ReleaseCall(0, "fixture-unknown")
        for _ in range(10000):
            self.assertEqual(budget.release(call.job_id, call.now_ms).outcome,
                             ReleaseOutcome.UNKNOWN_JOB)
        before = budget.snapshot()
        with self.assertRaisesRegex(ValueError, "journal bound exceeded"):
            budget.release(call.job_id, 0)
        with self.assertRaisesRegex(ValueError, "journal bound exceeded"):
            budget.admit(request("fixture-new"), 0)
        self.assertEqual(budget.snapshot(), before)
        with self.assertRaisesRegex(ValueError, "journal bound exceeded"):
            replay_resource_budget(policy(), (call,) * 10001)
        with self.assertRaisesRegex(ValueError, "Explicit immutable resource policy"):
            replay_resource_budget(None, ())

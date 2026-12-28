"""Deterministic tests for pure synthetic research schedule planning."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.contracts import canonical_hash
from ai_quant.research_jobs import JobKind
from ai_quant.research_schedule import (
    ActiveJob,
    PlannedOccurrence,
    ResearchSchedule,
    ScheduleReason,
    ScheduleState,
    finish_occurrence,
    initial_state,
    plan_schedule,
    start_occurrence,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DATASET = "a" * 64
PROTOCOL = "b" * 64
SCOPE = Scope("fixture", Environment.HISTORICAL)


def altered_occurrence(occurrence, **changes):
    """Build a structurally valid occurrence with selected forged evidence."""
    values = {
        field: getattr(occurrence, field)
        for field in (
            "schedule_id", "schedule_digest", "cadence_key", "dedup_key",
            "slot_index", "first_slot_index", "covered_slots", "cutoff_at",
            "deadline_at",
        )
    }
    values.update(changes)
    values["dedup_key"] = canonical_hash({
        "schema_version": 1,
        "kind": "synthetic_research_occurrence_idempotency",
        "schedule_id": values["schedule_id"],
        "schedule_digest": values["schedule_digest"],
        "cadence_key": values["cadence_key"],
        "slot_index": values["slot_index"],
        "cutoff_at": values["cutoff_at"],
    })
    return PlannedOccurrence(**values)


def schedule(*, cadence=10, deadline=100, max_catchup=3, scope=SCOPE):
    return ResearchSchedule(
        schedule_id="synthetic-daily",
        owner_id="research-owner",
        scope=scope,
        kind=JobKind.BASELINE,
        dataset_digest=DATASET,
        protocol_digest=PROTOCOL,
        cadence_seconds=cadence,
        anchor_at=T0,
        deadline_seconds=deadline,
        max_catchup=max_catchup,
    )


class ResearchScheduleTests(unittest.TestCase):
    def test_cutoff_is_inclusive_and_pre_anchor_is_not_due(self):
        spec = schedule()
        state = initial_state(spec)

        before = plan_schedule(spec, state, T0 - timedelta(microseconds=1))
        self.assertEqual(before.reason, ScheduleReason.NO_DUE)
        self.assertEqual(before.occurrences, ())
        self.assertEqual(before.next_cutoff_at, T0)

        at_cutoff = plan_schedule(spec, before.state_after, T0)
        self.assertEqual(at_cutoff.reason, ScheduleReason.PLANNED)
        self.assertEqual(len(at_cutoff.occurrences), 1)
        self.assertEqual(at_cutoff.occurrences[0].slot_index, 0)
        self.assertEqual(at_cutoff.occurrences[0].cutoff_at, T0)
        self.assertEqual(at_cutoff.occurrences[0].deadline_at, T0 + timedelta(seconds=100))

    def test_deadline_is_strict_and_expired_slots_are_counted(self):
        spec = schedule(cadence=10, deadline=10)

        just_before_deadline = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=10) - timedelta(microseconds=1),
        )
        self.assertEqual(just_before_deadline.reason, ScheduleReason.PLANNED)
        self.assertEqual([item.slot_index for item in just_before_deadline.occurrences], [0])

        at_deadline = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=10),
        )
        self.assertEqual(at_deadline.reason, ScheduleReason.PLANNED)
        self.assertEqual(at_deadline.skipped_expired, 1)
        self.assertEqual([item.slot_index for item in at_deadline.occurrences], [1])
        self.assertEqual(at_deadline.occurrences[0].cutoff_at, T0 + timedelta(seconds=10))

        all_expired = plan_schedule(
            schedule(cadence=10, deadline=1),
            initial_state(schedule(cadence=10, deadline=1)),
            T0 + timedelta(seconds=9),
        )
        self.assertEqual(all_expired.reason, ScheduleReason.DEADLINE_EXPIRED)
        self.assertEqual(all_expired.skipped_expired, 1)
        self.assertEqual(all_expired.occurrences, ())

    def test_replay_and_restart_preserve_immutable_occurrence_identity(self):
        spec = schedule()
        state = initial_state(spec)
        checked_at = T0 + timedelta(seconds=20)

        first = plan_schedule(spec, state, checked_at, capacity=2)
        replay = plan_schedule(spec, state, checked_at, capacity=2)
        self.assertEqual(first, replay)
        self.assertEqual(first.plan_digest, replay.plan_digest)
        self.assertEqual(
            [item.dedup_key for item in first.occurrences],
            [item.dedup_key for item in replay.occurrences],
        )
        self.assertEqual([item.slot_index for item in first.occurrences], [1, 2])

        restarted_state = first.state_after
        after_restart = plan_schedule(spec, restarted_state, checked_at)
        self.assertEqual(after_restart.reason, ScheduleReason.NO_DUE)
        self.assertEqual(after_restart.occurrences, ())
        self.assertEqual(after_restart.state_after.last_decided_index, 2)

        later = plan_schedule(spec, restarted_state, checked_at + timedelta(seconds=10))
        self.assertEqual([item.slot_index for item in later.occurrences], [3])
        self.assertNotEqual(first.occurrences[-1].dedup_key, later.occurrences[0].dedup_key)

    def test_missed_intervals_are_coalesced_with_bounded_catchup(self):
        spec = schedule(cadence=10, deadline=1000, max_catchup=3)
        result = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=100), capacity=3,
        )

        self.assertEqual(result.reason, ScheduleReason.PLANNED)
        self.assertEqual(len(result.occurrences), 3)
        first, second, third = result.occurrences
        self.assertEqual(
            (first.first_slot_index, first.slot_index, first.covered_slots),
            (0, 8, 9),
        )
        self.assertTrue(first.is_coalesced)
        self.assertEqual((second.slot_index, second.covered_slots), (9, 1))
        self.assertEqual((third.slot_index, third.covered_slots), (10, 1))
        self.assertEqual(result.coalesced_slots, 8)
        self.assertEqual(result.state_after.last_decided_index, 10)

        constrained = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=100), capacity=1,
        )
        self.assertEqual(len(constrained.occurrences), 1)
        self.assertEqual(
            (constrained.occurrences[0].first_slot_index,
             constrained.occurrences[0].slot_index,
             constrained.occurrences[0].covered_slots),
            (0, 10, 11),
        )
        self.assertEqual(constrained.coalesced_slots, 10)

    def test_backpressure_does_not_consume_due_slots_then_coalesces(self):
        spec = schedule(cadence=10, deadline=1000, max_catchup=2)
        initial = initial_state(spec)
        blocked = plan_schedule(spec, initial, T0 + timedelta(seconds=20), capacity=0)

        self.assertEqual(blocked.reason, ScheduleReason.BACKPRESSURE)
        self.assertEqual(blocked.occurrences, ())
        self.assertIsNone(blocked.state_after.last_decided_index)

        resumed = plan_schedule(
            spec, blocked.state_after, T0 + timedelta(seconds=50), capacity=1,
        )
        self.assertEqual(resumed.reason, ScheduleReason.PLANNED)
        self.assertEqual(len(resumed.occurrences), 1)
        self.assertEqual(
            (resumed.occurrences[0].first_slot_index,
             resumed.occurrences[0].slot_index,
             resumed.occurrences[0].covered_slots),
            (0, 5, 6),
        )

    def test_expired_history_is_counted_before_bounded_valid_catchup(self):
        spec = schedule(cadence=10, deadline=25, max_catchup=2)
        result = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=100), capacity=2,
        )

        self.assertEqual(result.skipped_expired, 8)
        self.assertEqual([item.slot_index for item in result.occurrences], [9, 10])
        self.assertEqual(result.occurrences[0].first_slot_index, 8)
        self.assertEqual(result.occurrences[0].covered_slots, 2)
        self.assertEqual(result.coalesced_slots, 1)

    def test_active_occurrence_prevents_overlap_until_explicit_completion(self):
        spec = schedule(cadence=10, deadline=100)
        planned = plan_schedule(spec, initial_state(spec), T0, capacity=2)
        occurrence = planned.occurrences[0]
        active = start_occurrence(spec, planned.state_after, occurrence, now=T0)

        self.assertEqual(start_occurrence(spec, active, occurrence, now=T0), active)
        blocked = plan_schedule(spec, active, T0 + timedelta(seconds=20), capacity=2)
        self.assertEqual(blocked.reason, ScheduleReason.ACTIVE_JOB)
        self.assertEqual(blocked.occurrences, ())
        self.assertEqual(blocked.state_after.active.occurrence, occurrence)

        with self.assertRaisesRegex(ValueError, "already has an active"):
            start_occurrence(spec, active, occurrence, now=T0 + timedelta(seconds=1))
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            finish_occurrence(
                spec, active, dedup_key="c" * 64, now=T0 + timedelta(seconds=1),
            )

        finished = finish_occurrence(
            spec, blocked.state_after, dedup_key=occurrence.dedup_key,
            now=T0 + timedelta(seconds=20),
        )
        self.assertIsNone(finished.active)
        unblocked = plan_schedule(spec, finished, T0 + timedelta(seconds=20), capacity=2)
        self.assertEqual(unblocked.reason, ScheduleReason.PLANNED)
        self.assertEqual([item.slot_index for item in unblocked.occurrences], [1, 2])

    def test_clock_regression_does_not_rewind_watermark(self):
        spec = schedule()
        first = plan_schedule(spec, initial_state(spec), T0 + timedelta(seconds=20))
        regressed = plan_schedule(
            spec, first.state_after, T0 + timedelta(seconds=19),
        )

        self.assertEqual(regressed.reason, ScheduleReason.CLOCK_REGRESSION)
        self.assertEqual(regressed.state_after, first.state_after)
        self.assertEqual(regressed.occurrences, ())
        self.assertEqual(regressed.state_after.last_decided_index, 2)

    def test_capacity_and_configuration_are_explicitly_bounded(self):
        spec = schedule()
        for invalid in (-1, True, 65):
            with self.subTest(capacity=invalid), self.assertRaises(ValueError):
                plan_schedule(spec, initial_state(spec), T0, capacity=invalid)

        for kwargs in (
            {"schedule_id": ""},
            {"owner_id": ""},
            {"dataset_digest": "not-a-digest"},
            {"protocol_digest": "F" * 64},
            {"cadence_seconds": 0},
            {"cadence_seconds": True},
            {"deadline_seconds": 0},
            {"max_catchup": 0},
            {"scope": Scope("fixture", Environment.DEMO)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                replace(spec, **kwargs)

    def test_utc_timestamp_and_immutable_occurrence_contract(self):
        spec = schedule()
        with self.assertRaises(ValueError):
            plan_schedule(spec, initial_state(spec), T0.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            plan_schedule(
                spec, initial_state(spec),
                datetime(2026, 1, 1, 1, tzinfo=timezone(timedelta(hours=1))),
            )

        occurrence = plan_schedule(spec, initial_state(spec), T0).occurrences[0]
        with self.assertRaises(FrozenInstanceError):
            occurrence.slot_index = 1
        with self.assertRaises(ValueError):
            replace(occurrence, dedup_key="c" * 64)
        with self.assertRaises(ValueError):
            replace(occurrence, covered_slots=2)
        self.assertIs(type(occurrence), PlannedOccurrence)

    def test_state_cannot_be_replayed_under_changed_schedule(self):
        original = schedule()
        changed = schedule(deadline=101)
        state = initial_state(original)
        with self.assertRaisesRegex(ValueError, "different immutable schedule"):
            plan_schedule(changed, state, T0)

    def test_typed_schedule_state_and_plan_contracts_reject_malformed_values(self):
        spec = schedule()
        state = initial_state(spec)
        planned = plan_schedule(spec, state, T0)
        occurrence = planned.occurrences[0]
        active = ActiveJob(occurrence, T0)

        with self.assertRaises(TypeError):
            replace(spec, kind="baseline")
        with self.assertRaisesRegex(ValueError, "watermark requires"):
            ScheduleState(spec.schedule_digest, last_decided_index=0)
        with self.assertRaises(TypeError):
            ScheduleState(
                spec.schedule_digest, T0, 0, active="not an active job",
            )
        with self.assertRaisesRegex(ValueError, "requires a decided"):
            ScheduleState(spec.schedule_digest, active=active)
        with self.assertRaisesRegex(ValueError, "lies beyond"):
            plan_schedule(
                spec, ScheduleState(spec.schedule_digest, T0, 1), T0,
            )
        with self.assertRaises(TypeError):
            plan_schedule(object(), state, T0)
        with self.assertRaises(TypeError):
            plan_schedule(spec, object(), T0)
        with self.assertRaises(TypeError):
            initial_state(object())

        other_spec = replace(schedule(), schedule_id="other-schedule")
        other_occurrence = plan_schedule(
            other_spec, initial_state(other_spec), T0,
        ).occurrences[0]
        with self.assertRaisesRegex(ValueError, "does not belong to decided state"):
            ScheduleState(
                spec.schedule_digest, T0, 0, ActiveJob(other_occurrence, T0),
            )
        with self.assertRaisesRegex(ValueError, "beyond stored observation"):
            ScheduleState(
                spec.schedule_digest, T0, 0,
                ActiveJob(occurrence, T0 + timedelta(seconds=1)),
            )

        with self.assertRaises(TypeError):
            replace(planned, reason="planned")
        with self.assertRaisesRegex(ValueError, "occurrence tuple"):
            replace(planned, occurrences=list(planned.occurrences))
        with self.assertRaises(ValueError):
            replace(planned, next_cutoff_at=T0.replace(tzinfo=None))
        with self.assertRaises(TypeError):
            replace(planned, state_after=object())
        with self.assertRaisesRegex(ValueError, "different schedule"):
            replace(planned, state_after=initial_state(schedule(deadline=101)))
        with self.assertRaisesRegex(ValueError, "digest does not match"):
            replace(planned, plan_digest="c" * 64)

    def test_plan_rejects_misordered_and_internally_inconsistent_decisions(self):
        spec = schedule()
        planned = plan_schedule(spec, initial_state(spec), T0)
        other_spec = replace(schedule(), schedule_id="other-schedule")
        other = plan_schedule(
            other_spec,
            initial_state(other_spec),
            T0,
        ).occurrences[0]

        with self.assertRaisesRegex(ValueError, "inconsistent or unordered"):
            replace(planned, occurrences=(other,))
        with self.assertRaisesRegex(ValueError, "at least one occurrence"):
            replace(planned, occurrences=())
        with self.assertRaisesRegex(ValueError, "coverage"):
            replace(planned, coalesced_slots=1)
        with self.assertRaisesRegex(ValueError, "cannot contain occurrences"):
            replace(planned, reason=ScheduleReason.NO_DUE)

    def test_active_evidence_and_schedule_binding_reject_bad_chronology(self):
        spec = schedule(deadline=10)
        occurrence = plan_schedule(spec, initial_state(spec), T0).occurrences[0]

        with self.assertRaises(TypeError):
            ActiveJob("not an occurrence", T0)
        with self.assertRaisesRegex(ValueError, "before its cutoff"):
            ActiveJob(occurrence, T0 - timedelta(microseconds=1))
        with self.assertRaisesRegex(ValueError, "Expired occurrence"):
            ActiveJob(occurrence, occurrence.deadline_at)

        wrong_id = altered_occurrence(occurrence, schedule_id="other-schedule")
        state = ScheduleState(
            spec.schedule_digest, T0, 0, ActiveJob(wrong_id, T0),
        )
        with self.assertRaisesRegex(ValueError, "does not match the schedule cadence"):
            plan_schedule(spec, state, T0)

        wrong_cadence = altered_occurrence(occurrence, cadence_key="c" * 64)
        state = ScheduleState(
            spec.schedule_digest, T0, 0, ActiveJob(wrong_cadence, T0),
        )
        with self.assertRaisesRegex(ValueError, "does not match the schedule cadence"):
            plan_schedule(spec, state, T0)

        wrong_timing = altered_occurrence(
            occurrence,
            cutoff_at=T0 + timedelta(seconds=1),
            deadline_at=T0 + timedelta(seconds=10),
        )
        state = ScheduleState(
            spec.schedule_digest, T0 + timedelta(seconds=2), 0,
            ActiveJob(wrong_timing, T0 + timedelta(seconds=1)),
        )
        with self.assertRaisesRegex(ValueError, "does not match schedule timing"):
            plan_schedule(spec, state, T0 + timedelta(seconds=2))

    def test_start_and_finish_enforce_decision_and_observation_order(self):
        spec = schedule(deadline=10)
        occurrence = plan_schedule(spec, initial_state(spec), T0).occurrences[0]

        with self.assertRaises(TypeError):
            start_occurrence(spec, initial_state(spec), object(), now=T0)
        with self.assertRaisesRegex(ValueError, "has not been decided"):
            start_occurrence(spec, initial_state(spec), occurrence, now=T0)
        decided = plan_schedule(spec, initial_state(spec), T0)
        with self.assertRaisesRegex(ValueError, "observation regresses"):
            start_occurrence(
                spec, decided.state_after, occurrence,
                now=T0 - timedelta(microseconds=1),
            )
        later_occurrence = plan_schedule(
            spec, initial_state(spec),
            T0 + timedelta(seconds=10),
        ).occurrences[-1]
        with self.assertRaisesRegex(ValueError, "slot has not been decided"):
            start_occurrence(spec, decided.state_after, later_occurrence, now=T0)
        with self.assertRaisesRegex(ValueError, "deadline has expired"):
            start_occurrence(
                spec, decided.state_after, occurrence, now=occurrence.deadline_at,
            )
        other_spec = replace(spec, schedule_id="other-schedule")
        other_occurrence = plan_schedule(
            other_spec, initial_state(other_spec), T0,
        ).occurrences[0]
        with self.assertRaisesRegex(ValueError, "does not bind this immutable schedule"):
            start_occurrence(spec, decided.state_after, other_occurrence, now=T0)

        mistimed = altered_occurrence(
            occurrence,
            cutoff_at=T0 + timedelta(seconds=1),
            deadline_at=T0 + timedelta(seconds=10),
        )
        with self.assertRaisesRegex(ValueError, "does not match immutable schedule timing"):
            start_occurrence(spec, decided.state_after, mistimed, now=T0 + timedelta(seconds=1))

        active = start_occurrence(spec, decided.state_after, occurrence, now=T0)
        with self.assertRaisesRegex(ValueError, "has no active occurrence"):
            finish_occurrence(
                spec, initial_state(spec), dedup_key=occurrence.dedup_key, now=T0,
            )
        with self.assertRaisesRegex(ValueError, "precedes its start"):
            finish_occurrence(
                spec, active, dedup_key=occurrence.dedup_key,
                now=T0 - timedelta(microseconds=1),
            )
        advanced = ScheduleState(
            spec.schedule_digest, T0 + timedelta(seconds=1), 0, active.active,
        )
        with self.assertRaisesRegex(ValueError, "observation regresses"):
            finish_occurrence(
                spec, advanced, dedup_key=occurrence.dedup_key, now=T0,
            )
        with self.assertRaisesRegex(ValueError, "observation regresses"):
            finish_occurrence(
                spec, advanced, dedup_key=occurrence.dedup_key,
                now=T0 + timedelta(milliseconds=500),
            )

    def test_expiry_backpressure_and_utc_range_edges_are_deterministic(self):
        spec = schedule(cadence=10, deadline=1)
        expired_under_pressure = plan_schedule(
            spec, initial_state(spec), T0 + timedelta(seconds=9), capacity=0,
        )
        self.assertEqual(expired_under_pressure.reason, ScheduleReason.DEADLINE_EXPIRED)
        self.assertEqual(expired_under_pressure.skipped_expired, 1)

        max_time = datetime.max.replace(tzinfo=timezone.utc)
        at_utc_limit = plan_schedule(
            schedule(cadence=10, deadline=1),
            initial_state(schedule(cadence=10, deadline=1)),
            max_time,
        )
        self.assertEqual(at_utc_limit.reason, ScheduleReason.DEADLINE_EXPIRED)
        self.assertGreater(at_utc_limit.skipped_expired, 1)
        self.assertIsNone(at_utc_limit.next_cutoff_at)

        near_limit = schedule(
            cadence=1, deadline=10,
        )
        near_limit = replace(
            near_limit, anchor_at=max_time - timedelta(microseconds=500_000),
        )
        bounded = plan_schedule(near_limit, initial_state(near_limit), near_limit.anchor_at)
        self.assertEqual(bounded.occurrences[0].deadline_at, max_time)
        self.assertIsNone(bounded.next_cutoff_at)


if __name__ == "__main__":
    unittest.main()

"""Pure synthetic surveillance scheduler regression fixtures."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from ai_quant.research_surveillance import (
    AdmissionDecision,
    BookFlag,
    BookObservation,
    SurveillanceCandidate,
    SurveillancePolicy,
    SurveillanceScheduler,
    SurveillanceTarget,
    WorkloadTier,
    assess_book,
)


NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
AGE = timedelta(seconds=30)


def target(venue="synthetic-alpha", instrument="BTC/AUD"):
    return SurveillanceTarget(venue, instrument)


def observation(when=target(), *, source_at=NOW - timedelta(seconds=5),
                observed_at=None, sequence=10, expected_sequence=10):
    observed = source_at + timedelta(seconds=1) if observed_at is None else observed_at
    return BookObservation(when, source_at, observed, sequence, expected_sequence)


def candidate(when=target(), tier=WorkloadTier.FOCUSED, obs=None):
    return SurveillanceCandidate(when, tier, obs)


def policy(capacity=8, burst_capacity=4, per_venue_capacity=4, max_source_age=AGE):
    return SurveillancePolicy(max_source_age, capacity, burst_capacity,
                              per_venue_capacity)


class ResearchSurveillanceTests(unittest.TestCase):
    def test_fresh_contiguous_book_is_healthy_and_research_only(self):
        item = candidate(obs=observation())
        assessment = assess_book(item, now=NOW, max_source_age=AGE)
        self.assertEqual(assessment.flags, ())
        self.assertTrue(assessment.known)
        self.assertTrue(assessment.healthy)
        self.assertFalse(assessment.stale)
        self.assertFalse(assessment.gapped)
        self.assertEqual(assessment.age, timedelta(seconds=5))

        plan = SurveillanceScheduler(policy()).schedule((item,), now=NOW)
        self.assertTrue(plan.research_only)
        self.assertFalse(plan.executable)
        self.assertEqual(len(plan.admitted), 1)
        self.assertEqual(plan.shed, ())
        self.assertTrue(plan.admitted[0].admitted)

    def test_stale_and_gapped_flags_at_exact_boundaries(self):
        exact = observation(source_at=NOW - AGE)
        fresh = assess_book(candidate(obs=exact), now=NOW, max_source_age=AGE)
        self.assertEqual(fresh.flags, ())

        stale = assess_book(candidate(obs=observation(source_at=NOW - AGE
                                                       - timedelta(microseconds=1))),
                            now=NOW, max_source_age=AGE)
        self.assertEqual(stale.flags, (BookFlag.STALE,))
        self.assertTrue(stale.stale)

        gapped_obs = observation(expected_sequence=11)
        gapped = assess_book(candidate(obs=gapped_obs), now=NOW, max_source_age=AGE)
        self.assertEqual(gapped.flags, (BookFlag.GAPPED,))
        self.assertTrue(gapped.gapped)

        both = assess_book(
            candidate(obs=observation(source_at=NOW - timedelta(seconds=60),
                                      expected_sequence=12)),
            now=NOW, max_source_age=AGE,
        )
        self.assertEqual(both.flags, (BookFlag.STALE, BookFlag.GAPPED))
        self.assertFalse(both.healthy)

        unknown = assess_book(candidate(obs=None), now=NOW, max_source_age=AGE)
        self.assertEqual(unknown.flags, (BookFlag.UNKNOWN,))
        self.assertFalse(unknown.known)
        self.assertFalse(unknown.healthy)
        self.assertIsNone(unknown.age)

    def test_priority_known_invalid_healthy_then_unknown(self):
        focused_stale = candidate(target("synthetic-alpha", "AAA/AUD"),
                                  WorkloadTier.FOCUSED,
                                  observation(target("synthetic-alpha", "AAA/AUD"),
                                              source_at=NOW - timedelta(seconds=60)))
        focused_gapped = candidate(target("synthetic-alpha", "BBB/AUD"),
                                   WorkloadTier.FOCUSED,
                                   observation(target("synthetic-alpha", "BBB/AUD"),
                                               expected_sequence=9))
        focused_healthy = candidate(target("synthetic-alpha", "CCC/AUD"),
                                    WorkloadTier.FOCUSED,
                                    observation(target("synthetic-alpha", "CCC/AUD")))
        coarse_stale = candidate(target("synthetic-alpha", "DDD/AUD"),
                                 WorkloadTier.COARSE,
                                 observation(target("synthetic-alpha", "DDD/AUD"),
                                             source_at=NOW - timedelta(seconds=60)))
        coarse_healthy = candidate(target("synthetic-alpha", "EEE/AUD"),
                                   WorkloadTier.COARSE,
                                   observation(target("synthetic-alpha", "EEE/AUD")))
        unknown_focused = candidate(target("synthetic-alpha", "FFF/AUD"),
                                    WorkloadTier.FOCUSED, None)
        unknown_coarse = candidate(target("synthetic-alpha", "GGG/AUD"),
                                   WorkloadTier.COARSE, None)

        scheduler = SurveillanceScheduler(policy(capacity=128, per_venue_capacity=64))
        plan = scheduler.schedule((unknown_coarse, coarse_healthy, focused_healthy,
                                   focused_gapped, focused_stale, unknown_focused,
                                   coarse_stale), now=NOW)
        priorities = {work.target.instrument: work.priority for work in plan.admitted}
        self.assertEqual(priorities, {
            "AAA/AUD": 0, "BBB/AUD": 0, "CCC/AUD": 1, "DDD/AUD": 2,
            "EEE/AUD": 3, "FFF/AUD": 4, "GGG/AUD": 4,
        })
        self.assertEqual([work.target.instrument for work in plan.admitted],
                         ["AAA/AUD", "BBB/AUD", "CCC/AUD", "DDD/AUD",
                          "EEE/AUD", "FFF/AUD", "GGG/AUD"])

    def test_stale_known_evidence_is_admitted_before_healthy_under_capacity(self):
        stale = candidate(target("synthetic-alpha", "AAA/AUD"), WorkloadTier.COARSE,
                          observation(target("synthetic-alpha", "AAA/AUD"),
                                      source_at=NOW - timedelta(seconds=60)))
        healthy = candidate(target("synthetic-alpha", "BBB/AUD"), WorkloadTier.COARSE,
                            observation(target("synthetic-alpha", "BBB/AUD")))
        scheduler = SurveillanceScheduler(policy(capacity=1, burst_capacity=1,
                                                 per_venue_capacity=1))
        plan = scheduler.schedule((healthy, stale), now=NOW)
        self.assertEqual([w.target.instrument for w in plan.admitted], ["AAA/AUD"])
        self.assertEqual([w.target.instrument for w in plan.shed], ["BBB/AUD"])
        self.assertEqual(plan.shed[0].decision, AdmissionDecision.CAPACITY_SHED)

    def test_unknown_evidence_never_displaces_known_evidence(self):
        unknown = candidate(target("synthetic-alpha", "AAA/AUD"),
                            WorkloadTier.FOCUSED, None)
        healthy = candidate(target("synthetic-alpha", "BBB/AUD"),
                            WorkloadTier.COARSE,
                            observation(target("synthetic-alpha", "BBB/AUD")))
        scheduler = SurveillanceScheduler(policy(capacity=1, burst_capacity=1,
                                                 per_venue_capacity=1))
        plan = scheduler.schedule((unknown, healthy), now=NOW)
        self.assertEqual([w.target.instrument for w in plan.admitted], ["BBB/AUD"])
        self.assertEqual(plan.shed[0].flags, (BookFlag.UNKNOWN,))

    def test_focused_tier_consumes_more_weight_and_weight_is_bounded(self):
        focused = candidate(target("synthetic-alpha", "AAA/AUD"),
                            WorkloadTier.FOCUSED,
                            observation(target("synthetic-alpha", "AAA/AUD")))
        coarse = candidate(target("synthetic-alpha", "BBB/AUD"),
                           WorkloadTier.COARSE,
                           observation(target("synthetic-alpha", "BBB/AUD")))
        scheduler = SurveillanceScheduler(policy(capacity=3, burst_capacity=2,
                                                 per_venue_capacity=3))
        plan = scheduler.schedule((focused, coarse), now=NOW)
        self.assertEqual(plan.used_capacity, 3)
        self.assertEqual([(w.target.instrument, w.weight) for w in plan.admitted],
                         [("AAA/AUD", 2), ("BBB/AUD", 1)])
        self.assertEqual(plan.admitted_by_venue,
                         (("synthetic-alpha", 3),))

    def test_deterministic_capacity_shedding_is_permutation_invariant(self):
        items = tuple(candidate(target("synthetic-alpha", f"S{i}/AUD"),
                                WorkloadTier.COARSE,
                                observation(target("synthetic-alpha", f"S{i}/AUD")))
                      for i in range(4))
        scheduler = SurveillanceScheduler(policy(capacity=2, burst_capacity=1,
                                                 per_venue_capacity=2))
        first = scheduler.schedule(items, now=NOW)
        second = scheduler.schedule(tuple(reversed(items)), now=NOW)
        self.assertEqual(first, second)
        self.assertEqual(first.plan_digest, second.plan_digest)
        self.assertEqual([w.target.instrument for w in first.admitted],
                         ["S0/AUD", "S1/AUD"])
        self.assertEqual({w.target.instrument for w in first.shed},
                         {"S2/AUD", "S3/AUD"})
        self.assertTrue(all(w.decision is AdmissionDecision.CAPACITY_SHED
                            for w in first.shed))

    def test_burst_sheds_all_coarse_and_reduces_admission_capacity(self):
        focused_stale = candidate(target("synthetic-alpha", "AAA/AUD"),
                                  WorkloadTier.FOCUSED,
                                  observation(target("synthetic-alpha", "AAA/AUD"),
                                              source_at=NOW - timedelta(seconds=60)))
        focused_healthy = candidate(target("synthetic-alpha", "BBB/AUD"),
                                    WorkloadTier.FOCUSED,
                                    observation(target("synthetic-alpha", "BBB/AUD")))
        coarse_stale = candidate(target("synthetic-alpha", "CCC/AUD"),
                                 WorkloadTier.COARSE,
                                 observation(target("synthetic-alpha", "CCC/AUD"),
                                             source_at=NOW - timedelta(seconds=60)))
        coarse_healthy = candidate(target("synthetic-alpha", "DDD/AUD"),
                                   WorkloadTier.COARSE,
                                   observation(target("synthetic-alpha", "DDD/AUD")))
        scheduler = SurveillanceScheduler(policy(capacity=6, burst_capacity=2,
                                                 per_venue_capacity=6))
        normal = scheduler.schedule((coarse_healthy, focused_healthy,
                                     coarse_stale, focused_stale), now=NOW)
        self.assertEqual(normal.used_capacity, 6)
        self.assertEqual(normal.shed, ())

        burst = scheduler.schedule((coarse_healthy, focused_healthy,
                                    coarse_stale, focused_stale), now=NOW, burst=True)
        self.assertTrue(burst.burst)
        self.assertEqual(burst.effective_capacity, 2)
        self.assertEqual([w.target.instrument for w in burst.admitted], ["AAA/AUD"])
        self.assertEqual(burst.used_capacity, 2)
        by_instrument = {w.target.instrument: w for w in burst.shed}
        self.assertEqual(set(by_instrument), {"BBB/AUD", "CCC/AUD", "DDD/AUD"})
        self.assertTrue(all(w.decision is AdmissionDecision.CAPACITY_SHED
                            for w in (by_instrument["BBB/AUD"],)))
        self.assertTrue(all(w.decision is AdmissionDecision.BURST_TIER_SHED
                            for w in (by_instrument["CCC/AUD"],
                                      by_instrument["DDD/AUD"])))
        self.assertNotEqual(normal.plan_digest, burst.plan_digest)

    def test_fair_per_venue_quota_prevents_one_venue_dominating(self):
        a1 = candidate(target("synthetic-alpha", "AAA/AUD"), WorkloadTier.FOCUSED,
                       observation(target("synthetic-alpha", "AAA/AUD"),
                                   source_at=NOW - timedelta(seconds=60)))
        a2 = candidate(target("synthetic-alpha", "BBB/AUD"), WorkloadTier.FOCUSED,
                       observation(target("synthetic-alpha", "BBB/AUD"),
                                   source_at=NOW - timedelta(seconds=60)))
        b1 = candidate(target("synthetic-beta", "CCC/AUD"), WorkloadTier.FOCUSED,
                       observation(target("synthetic-beta", "CCC/AUD"),
                                   source_at=NOW - timedelta(seconds=60)))
        b2 = candidate(target("synthetic-beta", "DDD/AUD"), WorkloadTier.FOCUSED,
                       observation(target("synthetic-beta", "DDD/AUD"),
                                   source_at=NOW - timedelta(seconds=60)))
        scheduler = SurveillanceScheduler(policy(capacity=8, burst_capacity=4,
                                                 per_venue_capacity=2))
        plan = scheduler.schedule((a2, b2, a1, b1), now=NOW)
        self.assertEqual(plan.used_capacity, 4)
        self.assertEqual(plan.admitted_by_venue,
                         (("synthetic-alpha", 2), ("synthetic-beta", 2)))
        self.assertEqual({w.decision for w in plan.shed},
                         {AdmissionDecision.VENUE_QUOTA_SHED})
        self.assertEqual(len(plan.shed), 2)

    def test_round_robin_prevents_starvation_with_shared_capacity(self):
        a1 = candidate(target("synthetic-alpha", "AAA/AUD"), WorkloadTier.COARSE,
                       observation(target("synthetic-alpha", "AAA/AUD")))
        a2 = candidate(target("synthetic-alpha", "BBB/AUD"), WorkloadTier.COARSE,
                       observation(target("synthetic-alpha", "BBB/AUD")))
        b1 = candidate(target("synthetic-beta", "CCC/AUD"), WorkloadTier.COARSE,
                       observation(target("synthetic-beta", "CCC/AUD")))
        scheduler = SurveillanceScheduler(policy(capacity=2, burst_capacity=1,
                                                 per_venue_capacity=2))
        plan = scheduler.schedule((a1, a2, b1), now=NOW)
        self.assertEqual([w.target.venue for w in plan.admitted],
                         ["synthetic-alpha", "synthetic-beta"])
        self.assertEqual(plan.used_capacity, 2)
        self.assertEqual(plan.shed[0].target.instrument, "BBB/AUD")

    def test_empty_universe_is_valid_and_deterministic(self):
        scheduler = SurveillanceScheduler(policy())
        plan = scheduler.schedule((), now=NOW)
        self.assertEqual(plan.assessments, ())
        self.assertEqual(plan.admitted, ())
        self.assertEqual(plan.shed, ())
        self.assertEqual(plan.used_capacity, 0)
        self.assertEqual(plan, scheduler.schedule((), now=NOW))

    def test_future_and_malformed_observations_are_rejected(self):
        future = observation(observed_at=NOW + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            assess_book(candidate(obs=future), now=NOW, max_source_age=AGE)
        with self.assertRaises(ValueError):
            BookObservation(target(), NOW, NOW - timedelta(seconds=1), 1, 1)
        for kwargs in ({"sequence": True}, {"sequence": -1},
                       {"expected_sequence": 2**63},
                       {"source_at": NOW.replace(tzinfo=None)}):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                observation(**kwargs)
        with self.assertRaises(ValueError):
            SurveillanceTarget("kraken", "BTC/AUD")
        with self.assertRaises(ValueError):
            SurveillanceTarget("synthetic-alpha", "BTC/BTC")
        with self.assertRaises(ValueError):
            SurveillanceCandidate(target(), "focused", None)
        with self.assertRaises(ValueError):
            SurveillanceCandidate(target(), WorkloadTier.FOCUSED,
                                  observation(target("synthetic-beta", "BTC/AUD")))
        with self.assertRaises(ValueError):
            assess_book(candidate(), now=NOW, max_source_age=timedelta(0))
        with self.assertRaises(ValueError):
            assess_book(candidate(), now=NOW.replace(tzinfo=None), max_source_age=AGE)

    def test_policy_and_scheduler_inputs_are_bounded(self):
        for args in ((timedelta(0), 4, 2, 2),
                     (timedelta(days=2), 4, 2, 2),
                     (AGE, 0, 0, 0),
                     (AGE, 4, 5, 2),
                     (AGE, 4, 2, 5),
                     (AGE, True, 1, 1),
                     (AGE, 129, 1, 1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                SurveillancePolicy(*args)
        with self.assertRaises(ValueError):
            SurveillanceScheduler(None)
        scheduler = SurveillanceScheduler(policy())
        with self.assertRaises(ValueError):
            scheduler.schedule([candidate()], now=NOW)
        with self.assertRaises(ValueError):
            scheduler.schedule((candidate(), candidate()), now=NOW)
        with self.assertRaises(ValueError):
            scheduler.schedule(tuple(candidate(target("synthetic-alpha", f"S{i}/AUD"))
                                     for i in range(129)), now=NOW)
        with self.assertRaises(ValueError):
            scheduler.schedule((candidate(),), now=NOW, burst=1)

    def test_policy_and_burst_are_bound_into_plan_digest(self):
        item = candidate(obs=observation())
        base = SurveillanceScheduler(policy()).schedule((item,), now=NOW)
        changed = SurveillanceScheduler(policy(max_source_age=timedelta(seconds=31))).schedule(
            (item,), now=NOW)
        self.assertNotEqual(base.plan_digest, changed.plan_digest)
        self.assertEqual(len(base.plan_digest), 64)
        self.assertNotEqual(
            base.plan_digest,
            SurveillanceScheduler(policy(capacity=9)).schedule((item,), now=NOW).plan_digest,
        )
        with self.assertRaises(ValueError):
            replace(item, tier=WorkloadTier.COARSE,
                    observation=observation(target("synthetic-beta", "BTC/AUD")))


class SurveillanceAdditionalEdges(unittest.TestCase):
    def test_typed_instrument_observation_and_candidate_required(self):
        for symbol in (None, "BTC-AUD", "btc/aud", "BTC/AUD/EXTRA"):
            with self.subTest(symbol=symbol), self.assertRaisesRegex(
                    ValueError, "BASE/QUOTE surveillance instrument"):
                target(instrument=symbol)
        with self.assertRaisesRegex(ValueError, "synthetic surveillance target"):
            BookObservation("target", NOW, NOW, 0, 0)
        with self.assertRaisesRegex(ValueError, "typed synthetic book observation"):
            candidate(obs="not-observation")
        with self.assertRaisesRegex(ValueError, "synthetic surveillance candidate"):
            assess_book("not-candidate", now=NOW, max_source_age=AGE)
        with self.assertRaisesRegex(ValueError, "synthetic surveillance candidate"):
            SurveillanceScheduler(policy()).schedule((candidate(), None), now=NOW)


if __name__ == "__main__":
    unittest.main()

"""Accelerated 72-hour synthetic fault schedule, never a real soak."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import localcontext, Decimal
from unittest import TestCase
from unittest.mock import patch

from ai_quant.research_soak_fixture import SoakPlan, SoakFault, run_soak_fixture

T=datetime(2026,1,1,tzinfo=timezone.utc)


def run(seed=73):
    plan=SoakPlan(seed,T)
    return run_soak_fixture(plan,expected_plan_sha256=plan.sha256)


class SoakFixtureTests(TestCase):
    def test_balanced_accelerated_timeline_and_all_invariants(self):
        result=run()
        self.assertTrue(result.passed)
        self.assertEqual(result.simulated_until,T+timedelta(hours=72))
        self.assertEqual(len(result.scenarios),72)
        self.assertEqual(Counter(row.fault for row in result.scenarios),
                         {kind:9 for kind in SoakFault})
        self.assertEqual(result.invariant_failures,0)
        self.assertGreater(result.invariant_checks,72)
        self.assertEqual(result.rejected_faults,18)
        self.assertEqual(result.unknown_scenarios,45)
        self.assertFalse(result.actual_soak_qualified)
        self.assertFalse(result.actionable)
        for index,row in enumerate(result.scenarios):
            self.assertEqual(row.started_at,T+timedelta(hours=index))
            final=row.checkpoints[-1]
            if final.observed.status=="unknown":
                self.assertEqual(final.observed.retained_cents,row.commitment_cents)
                self.assertEqual(final.observed.released_cents,0)
        self.assertTrue(result.verify_digest())

    def test_seed_and_pin_reproducibility_and_no_wallclock_dependence(self):
        result=run()
        with localcontext() as context:
            context.prec=2
            self.assertEqual(result,run())
        self.assertNotEqual(result.digest,run(74).digest)
        plan=SoakPlan(73,T)
        with self.assertRaises(ValueError):
            run_soak_fixture(plan,expected_plan_sha256="0"*64)
        for seed in (-1,True,2**63):
            with self.assertRaises(ValueError):
                SoakPlan(seed,T)
        self.assertFalse(replace(result,scenarios=()).passed)
        self.assertFalse(replace(result,digest="0"*64).passed)

    def test_fault_injection_unknown_commitment_release_detected(self):
        from ai_quant import research_soak_fixture as fixture
        original=fixture.replay_recovery
        def faulty(*args,**kwargs):
            state=original(*args,**kwargs)
            if state.status.value=="unknown":
                return replace(state,retained_commitment_aud=Decimal("0"),
                               releasable_aud=state.retained_commitment_aud)
            return state
        with patch.object(fixture,"replay_recovery",side_effect=faulty):
            receipt=run()
        self.assertFalse(receipt.passed)
        self.assertGreater(receipt.invariant_failures,0)
        self.assertTrue(any(not row.passed for row in receipt.scenarios))

    def test_rejected_incidents_preserve_prior_receipt_and_duplicate_is_exact(self):
        result=run()
        for scenario in result.scenarios:
            if scenario.fault in (SoakFault.BAD_PROOF,SoakFault.GAP):
                prior,after=scenario.checkpoints[-2:]
                self.assertTrue(after.expected_rejected and after.actual_rejected)
                self.assertEqual(after.journal_digest,prior.journal_digest)
                self.assertEqual(after.observed,prior.observed)
                self.assertFalse(after.observed.settlement)
                self.assertIsNone(after.settlement_digest)
            elif scenario.fault is SoakFault.DUPLICATE:
                before,after=scenario.checkpoints[2:4]
                self.assertEqual(before.journal_digest,after.journal_digest)
                self.assertEqual(before.observed,after.observed)
                self.assertEqual(before.input_digest,after.input_digest)
            elif scenario.fault is SoakFault.RESTART:
                self.assertIsNone(scenario.checkpoints[-1].settlement_digest)
                self.assertEqual(scenario.checkpoints[-1].observed.wire_count,2)
        self.assertEqual(sum(len(s.checkpoints) for s in result.scenarios),360)
        self.assertEqual(result.invariant_checks,4680)

    def test_injected_bad_proof_acceptance_and_terminal_fee_mismatch_detected(self):
        from ai_quant import research_soak_fixture as fixture
        from ai_quant.paper_recovery import RecoveryKind
        original=fixture.replay_recovery
        def faulty(intent,events):
            if events[-1].kind is RecoveryKind.RECONCILIATION_CONFIRMED:
                try:
                    state=original(intent,events)
                except ValueError:
                    # An adapter incorrectly accepts a mismatched proof as a
                    # no-op; rejection status itself must still fail parity.
                    return original(intent,events[:-1])
                return replace(state,settlement=replace(state.settlement,fee_aud=Decimal("0")))
            return original(intent,events)
        with patch.object(fixture,"replay_recovery",side_effect=faulty):
            result=run()
        self.assertFalse(result.passed)
        self.assertLess(result.rejected_faults,18)
        terminal=next(row for row in result.scenarios if row.fault is SoakFault.NORMAL)
        self.assertFalse(terminal.checkpoints[-1].settlement_exact)

    def test_detached_receipt_rehash_cannot_rewrite_oracle_or_timeline(self):
        from ai_quant import research_soak_fixture as fixture
        result=run()
        first=result.scenarios[0]
        cp=first.checkpoints[0]
        for row in (
            replace(first,commitment_cents=1),
            replace(first,checkpoints=first.checkpoints[:-1]),
            replace(first,checkpoints=(replace(cp,at=cp.at+timedelta(seconds=1)),*first.checkpoints[1:])),
            replace(first,checkpoints=(replace(cp,expected=replace(cp.expected,spent_cents=1),
                      observed=replace(cp.observed,spent_cents=1)),*first.checkpoints[1:])),
        ):
            rows=(row,*result.scenarios[1:])
            rehashed=replace(result,scenarios=rows,
                             digest=fixture._receipt_hash(result.plan_sha256,result.simulated_until,rows))
            self.assertFalse(rehashed.passed)
        with self.assertRaises(ValueError):
            SoakPlan(0,datetime.max.replace(tzinfo=timezone.utc))

    def test_invalid_precision_and_unexpected_rejection_are_detected(self):
        from ai_quant import research_soak_fixture as fixture
        original=fixture.replay_recovery
        def bad_cash(*args,**kwargs):
            return replace(original(*args,**kwargs),observed_spent_aud=Decimal("0.001"))
        with patch.object(fixture,"replay_recovery",side_effect=bad_cash):
            with self.assertRaisesRegex(ValueError,"outside oracle lattice"):
                run()
        def rejected(*args,**kwargs):
            if len(args[1])==1:
                raise ValueError("injected adapter rejection")
            return original(*args,**kwargs)
        with patch.object(fixture,"replay_recovery",side_effect=rejected):
            result=run()
        self.assertFalse(result.passed)
        self.assertIsNone(result.scenarios[0].checkpoints[0].observed)

    def test_rehashed_missing_or_substituted_evidence_cannot_pass(self):
        from ai_quant import research_soak_fixture as fixture
        result = run(42)
        first = result.scenarios[0]
        terminal = next(row for row in result.scenarios
                        if row.checkpoints[-1].observed.settlement)
        for row, index, changes in (
            (first, 0, {'input_digest': 'not-a-digest', 'journal_digest': None}),
            (first, 0, {'input_digest': 'a' * 64}),
            (first, 0, {'journal_digest': 'b' * 64}),
            (first, 0, {'settlement_digest': 'c' * 64}),
            (terminal, -1, {'settlement_digest': None}),
            (terminal, -1, {'settlement_digest': 'd' * 64}),
        ):
            with self.subTest(changes=changes):
                checkpoints = list(row.checkpoints)
                checkpoints[index] = replace(checkpoints[index], **changes)
                rows = list(result.scenarios)
                rows[row.index] = replace(row, checkpoints=tuple(checkpoints))
                rows = tuple(rows)
                forged = replace(result, scenarios=rows, digest=fixture._receipt_hash(
                    result.plan_sha256, result.simulated_until, rows))
                self.assertFalse(forged.verify_digest())
                self.assertFalse(forged.passed)
        self.assertTrue(result.verify_digest())

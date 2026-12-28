"""Independent fixed-integer oracle versus canonical paper fixture lifecycle."""
from decimal import localcontext
from unittest import TestCase
from unittest.mock import patch

from ai_quant.research_simulator_parity import fixture_suite_digest, qualify_simulator_parity


class SimulatorParityTests(TestCase):
    def test_fixed_suite_contains_terminal_partial_cancel_unknown_and_rejects(self):
        receipt=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        self.assertTrue(receipt.parity_matched)
        self.assertFalse(receipt.actionable)
        self.assertFalse(receipt.external_adapter_qualified)
        rows={case.case_id:case for case in receipt.cases}
        self.assertEqual(rows["full"].steps[-1].observed.status,"reconciled")
        self.assertEqual(rows["full"].steps[-1].observed.quantity_units,312500000)
        self.assertEqual(rows["cancel-late-fill"].steps[-1].observed.status,"cancelled")
        self.assertEqual(rows["cancel-late-fill"].steps[-1].observed.spent_units,228350000000000000)
        self.assertEqual(rows["cancel-late-fill"].steps[-1].observed.released_units,412900000000000000)
        self.assertEqual(rows["unknown-recovery"].steps[-2].observed.status,"unknown")
        self.assertEqual(rows["unknown-recovery"].steps[-2].observed.retained_units,641250000000000000)
        self.assertEqual(rows["unknown-recovery"].steps[-1].observed.status,"reconciled")
        for name in ("overfill","fee-overrun","price-overrun","stale-sequence","duplicate-fill",
                     "premature-final","wrong-final","post-terminal","conflicting-event"):
            self.assertTrue(rows[name].steps[-1].expected.rejected,name)
            self.assertTrue(rows[name].steps[-1].observed.rejected,name)

    def test_determinism_pin_and_decimal_context(self):
        pin=fixture_suite_digest()
        self.assertEqual(pin,"389797aab0a921f11be7df02d52eb8938b720331f06d6a406492d15a114bc1f1")
        first=qualify_simulator_parity(expected_suite_sha256=pin)
        with localcontext() as context:
            context.prec=2
            self.assertEqual(first,qualify_simulator_parity(expected_suite_sha256=pin))
        with self.assertRaises(ValueError):
            qualify_simulator_parity(expected_suite_sha256="0"*64)
        self.assertEqual(first.digest,"056ccf8d1cc570927ee396c63aacbc2e4a63d2706b3e0da8f44c401cc27a12d5")
        self.assertEqual(first.suite_sha256,pin)

    def test_independent_oracle_detects_adapter_cash_or_rejection_regression(self):
        from dataclasses import replace
        from ai_quant import research_simulator_parity as parity
        original=parity.replay_order
        def wrong(*args,**kwargs):
            replay=original(*args,**kwargs)
            if replay.state.status.value=="partially_filled":
                return replace(replay,state=replace(replay.state,cash_spent_aud=replay.state.fees_aud))
            return replay
        with patch.object(parity,"replay_order",side_effect=wrong):
            result=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        self.assertFalse(result.parity_matched)
        self.assertFalse(result.actionable)
        self.assertTrue(any(not step.matched for case in result.cases for step in case.steps))

    def test_duplicate_must_preserve_canonical_adapter_hash(self):
        from dataclasses import replace
        from ai_quant import research_simulator_parity as parity
        original=parity.replay_order
        def wrong(intent,pairs,**kwargs):
            result=original(intent,pairs,**kwargs)
            if len(pairs)==2 and pairs[0]==pairs[1]:
                return replace(result,replay_hash="0"*64)
            return result
        with patch.object(parity,"replay_order",side_effect=wrong):
            result=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        self.assertFalse(result.parity_matched)
        case=next(case for case in result.cases if case.case_id=="duplicate")
        self.assertFalse(case.steps[1].matched)

    def test_independent_settlement_receipt_and_outside_lattice_denied(self):
        from dataclasses import replace
        from decimal import Decimal
        from ai_quant import research_simulator_parity as parity
        original=parity.replay_order
        def wrong_settlement(*args,**kwargs):
            result=original(*args,**kwargs)
            if result.settlement is not None and result.settlement.terminal_status=="filled":
                return replace(result,settlement=replace(result.settlement,fee_aud=Decimal("0")))
            return result
        with patch.object(parity,"replay_order",side_effect=wrong_settlement):
            receipt=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        self.assertFalse(receipt.parity_matched)
        full=next(case for case in receipt.cases if case.case_id=="full")
        self.assertEqual(full.steps[-1].observed.status,"settlement-mismatch")
        for malformed in (1,Decimal("0.00000000000000001")):
            def wrong_precision(*args,**kwargs):
                result=original(*args,**kwargs)
                return replace(result,state=replace(result.state,cash_spent_aud=malformed))
            with patch.object(parity,"replay_order",side_effect=wrong_precision):
                with self.assertRaisesRegex(ValueError,"Adapter output"):
                    qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())

    def test_receipt_cannot_vacuously_pass_if_case_roster_or_digest_tampered(self):
        from dataclasses import replace
        baseline=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        for cases in ((),baseline.cases[:-1],tuple(reversed(baseline.cases)),
                      (replace(baseline.cases[0],steps=baseline.cases[0].steps[:-1]),*baseline.cases[1:])):
            with self.subTest(count=len(cases)):
                self.assertFalse(replace(baseline,cases=cases).parity_matched)
        self.assertFalse(replace(baseline,digest="0"*64).parity_matched)
        self.assertFalse(replace(baseline,suite_sha256="0"*64).parity_matched)
        self.assertTrue(baseline.verify_digest())
        # Rehashing a complete but false pair cannot change the oracle.
        first=baseline.cases[0].steps[0]
        false=replace(first.expected,quantity_units=0)
        case=replace(baseline.cases[0],steps=(replace(first,expected=false,observed=false),
                                             *baseline.cases[0].steps[1:]))
        cases=(case,*baseline.cases[1:])
        from ai_quant import research_simulator_parity as parity
        forged=replace(baseline,cases=cases,digest=parity._receipt_digest(baseline.suite_sha256,cases))
        self.assertTrue(forged.verify_digest())
        self.assertFalse(forged.parity_matched)
        truncated=baseline.cases[:-1]
        self.assertFalse(replace(baseline,cases=truncated,
            digest=parity._receipt_digest(baseline.suite_sha256,truncated)).verify_digest())

    def test_recovery_terminal_receipt_is_independently_checked_and_bound(self):
        from dataclasses import replace
        from decimal import Decimal
        from ai_quant import research_simulator_parity as parity
        baseline=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        original=parity.replay_recovery
        for changes in ({"fee_aud":Decimal("0")},{"spent_aud":Decimal("0")},
                        {"settlement_event_id":"wrong"},{"replay_hash":"0"*64}):
            def wrong(*args,**kwargs):
                result=original(*args,**kwargs)
                if result.settlement is not None:
                    return replace(result,settlement=replace(result.settlement,**changes))
                return result
            with patch.object(parity,"replay_recovery",side_effect=wrong):
                altered=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
            with self.subTest(changes=changes):
                self.assertFalse(altered.parity_matched)
                self.assertNotEqual(altered.digest,baseline.digest)
                self.assertFalse(altered.cases[-1].steps[-1].matched)

    def test_recovery_cannot_substitute_wire_records(self):
        from dataclasses import replace
        from ai_quant import research_simulator_parity as parity
        original=parity.replay_recovery
        def wrong(*args,**kwargs):
            result=original(*args,**kwargs)
            if result.settlement is not None:
                return replace(result,wire_records=result.wire_records[:-1])
            return result
        with patch.object(parity,"replay_recovery",side_effect=wrong):
            receipt=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        self.assertFalse(receipt.parity_matched)
        self.assertEqual(receipt.cases[-1].steps[-1].observed.status,"recovery-wire-mismatch")

    def test_actual_recovery_full_control_preimage_and_immutable_wire_types(self):
        from dataclasses import replace
        from datetime import timedelta
        from decimal import Decimal
        from ai_quant import research_simulator_parity as parity
        baseline=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        original=parity.replay_recovery
        for mutation in (
            lambda state:replace(state,journal=(*state.journal[:-1],
                replace(state.journal[-1],observed_at=state.journal[-1].observed_at+timedelta(seconds=1)))),
            lambda state:replace(state,journal=(*state.journal[:-1],
                replace(state.journal[-1],terminal_proof=replace(state.journal[-1].terminal_proof,
                    fee_aud=Decimal("0.2"))))),
            lambda state:replace(state,wire_records=tuple(bytearray(wire) for wire in state.wire_records)),
            lambda state:replace(state,checkpoint_digest="0"*64),
        ):
            def wrong(*args,**kwargs):
                state=original(*args,**kwargs)
                return mutation(state) if state.settlement is not None else state
            with patch.object(parity,"replay_recovery",side_effect=wrong):
                altered=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
            self.assertFalse(altered.parity_matched)
            self.assertFalse(altered.cases[-1].steps[-1].matched)
            self.assertNotEqual(altered.digest,baseline.digest)

    def test_rehashed_receipt_requires_digest_presence_and_duplicate_continuity(self):
        from dataclasses import replace
        from ai_quant import research_simulator_parity as parity
        baseline=qualify_simulator_parity(expected_suite_sha256=fixture_suite_digest())
        def mutate(case_index,step_index,changes):
            case=baseline.cases[case_index]
            steps=tuple(replace(step,**changes) if index==step_index else step
                        for index,step in enumerate(case.steps))
            cases=tuple(replace(row,steps=steps) if index==case_index else row
                        for index,row in enumerate(baseline.cases))
            return replace(baseline,cases=cases,digest=parity._receipt_digest(baseline.suite_sha256,cases))
        for case_index,step_index,changes in (
            (0,2,{"adapter_digest":None,"settlement_digest":None,"evidence_digest":"bad"}),
            (0,2,{"adapter_digest":None}),
            (0,2,{"settlement_digest":None}),
            (0,2,{"evidence_digest":"bad"}),
            (0,0,{"settlement_digest":"1"*64}),
            (2,1,{"adapter_digest":"9"*64}),
            (3,1,{"adapter_digest":"9"*64}),
            (3,1,{"settlement_digest":"9"*64}),
        ):
            with self.subTest(changes=changes):
                altered=mutate(case_index,step_index,changes)
                self.assertFalse(altered.verify_digest())
                self.assertFalse(altered.parity_matched)

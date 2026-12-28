"""Synthetic comparable competition and complete immutable trial ledger F63/F64."""

from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_competition import (
    CandidateRole, CompetitionBaseline, CompetitionCosts, CompetitionError, CompetitionLedger,
    CompetitionPlan, CompetitionProtocol, CompetitionTrial, TrialOutcomeReason, TrialSlot,
    append_competition_trial, complete_competition, roster_sha256, verify_competition_receipt,
    slot_score_source_sha256,
)
from ai_quant.research_trial_control import (
    CandidateSpec, EvidencePartition, HypothesisStatus, SampleScore, ScoreEvidence,
    TrialPlan, TrialResult, TrialStatus,
)
from ai_quant.research_validation import SplitWindow
from tests import test_research_validation as fixture


D = Decimal
SCOPE = Scope("competition-fixture", Environment.HISTORICAL)


def material(count=3, alpha="1"):
    dataset = fixture.fixture()
    experiment = fixture.plan(dataset)
    split = fixture.qualify(dataset, experiment)
    registered = split.evaluated_at + timedelta(seconds=1)
    timestamp = registered + timedelta(seconds=1)
    slots = tuple(TrialSlot(index + 1, f"candidate-{index:04d}", f"{index+1:064x}", index,
                            CandidateRole.INCUMBENT if count > 1 and index == count - 1
                            else CandidateRole.CHALLENGER) for index in range(count))
    protocol = CompetitionProtocol(
        schema_version=1, scope=SCOPE, dataset_sha256=dataset.sha256,
        experiment_sha256=experiment.sha256, split_sha256=split.provenance_sha256,
        evaluation_window=experiment.validation, partition=EvidencePartition.DEVELOPMENT,
        capital_aud=D("1000"), costs=CompetitionCosts(10, 5, D("0.01"), 0, D("1")),
        universe_sha256="a" * 64, rights_sha256="b" * 64, execution_model_sha256="c" * 64,
        trial_budget=count, roster_sha256=roster_sha256(slots), registered_at=registered,
    )
    protocol_hash = protocol.sha256
    development = ScoreEvidence(
        dataset.sha256, protocol_hash, EvidencePartition.DEVELOPMENT,
        tuple(SampleScore(identity, D("0")) for identity in split.validation_ids),
        timestamp, "d" * 64,
    )
    # Only a precommitment is supplied to the underlying plan, never a holdout
    # outcome to the competition comparison.
    holdout = ScoreEvidence(
        dataset.sha256, protocol_hash, EvidencePartition.HOLDOUT,
        tuple(SampleScore(identity, D("0")) for identity in split.holdout_ids),
        timestamp, "e" * 64,
    )
    trial_plan = TrialPlan(SCOPE, dataset, experiment, split,
                           tuple(CandidateSpec(slot.candidate_id, slot.strategy_sha256) for slot in slots),
                           protocol_hash, development.sha256, holdout.sha256, D(alpha),
                           D("0.01"), 1, registered)
    plan = CompetitionPlan(1, "competition-1", protocol, trial_plan, slots)
    baseline = CompetitionBaseline(1, protocol, development, timestamp, "f" * 64)
    return CompetitionLedger(1, plan, baseline), timestamp + timedelta(microseconds=1)


def entry(ledger, stamp, index, status=TrialStatus.COMPLETE, values=("2.00000001", "2.00000002"),
          sequence=None, trial_plan_digest=None, **overrides):
    slot = ledger.plan.roster[index]
    protocol = ledger.plan.protocol
    scores = None
    result_evidence = f"{10000 + index:064x}"
    reason = None
    if status is TrialStatus.COMPLETE:
        scores = ScoreEvidence(protocol.dataset_sha256, protocol.sha256, EvidencePartition.DEVELOPMENT,
                               tuple(SampleScore(identity, D(value)) for identity, value in zip(
                                   ledger.plan.trial_plan.split.validation_ids, values, strict=True)),
                               stamp, slot_score_source_sha256(slot, protocol, result_evidence))
    elif status is TrialStatus.FAILED:
        reason = TrialOutcomeReason.FIXTURE_FAILED
    else:
        reason = TrialOutcomeReason.NO_SIGNAL
    result = TrialResult(slot.candidate_id, slot.strategy_sha256,
                         trial_plan_digest or ledger.plan.trial_plan.sha256,
                         status, EvidencePartition.DEVELOPMENT, scores, stamp, result_evidence)
    fields = dict(schema_version=1, sequence=sequence or len(ledger.entries) + 1, slot=slot,
                  protocol=protocol, result=result, outcome_reason=reason, recorded_at=stamp,
                  evidence_sha256=f"{20000 + index:064x}")
    fields.update(overrides)
    return CompetitionTrial(**fields)


def append(ledger, record, **overrides):
    values = dict(expected_plan_sha256=ledger.plan.sha256, expected_ledger_sha256=ledger.sha256,
                  expected_entry_sha256=record.sha256)
    values.update(overrides)
    return append_competition_trial(ledger, record, **values)


def finish(ledger, now, **overrides):
    values = dict(expected_plan_sha256=ledger.plan.sha256, expected_ledger_sha256=ledger.sha256,
                  expected_protocol_sha256=ledger.plan.protocol.sha256,
                  expected_roster_sha256=ledger.plan.protocol.roster_sha256, now=now)
    values.update(overrides)
    return complete_competition(ledger, **values)


class CompetitionTests(unittest.TestCase):
    def test_complete_comparable_receipt_retains_exact_failed_no_trade_and_selection(self):
        ledger, stamp = material()
        first = entry(ledger, stamp, 0)
        updated = append(ledger, first)
        self.assertEqual(ledger.entries, ())
        self.assertIs(append(updated, first), updated)
        updated = append(updated, entry(updated, stamp, 1, TrialStatus.FAILED))
        updated = append(updated, entry(updated, stamp, 2, TrialStatus.NO_TRADE))
        report = finish(updated, stamp)
        self.assertEqual(report.scope, SCOPE)
        self.assertEqual(report.trial_count, 3)
        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.no_trade_count, 1)
        self.assertEqual(tuple(row.status for row in report.retained_trials),
                         (TrialStatus.COMPLETE, TrialStatus.FAILED, TrialStatus.NO_TRADE))
        self.assertEqual(tuple(score.net_aud for score in report.retained_trials[0].scores),
                         (D("2.00000001"), D("2.00000002")))
        self.assertIsNone(report.retained_trials[1].scores)
        self.assertIsNone(report.retained_trials[2].scores)
        self.assertEqual(report.retained_trials[1].outcome_reason, TrialOutcomeReason.FIXTURE_FAILED)
        self.assertEqual(report.retained_trials[2].outcome_reason, TrialOutcomeReason.NO_SIGNAL)
        self.assertEqual(report.selection.status, HypothesisStatus.RESEARCH_HYPOTHESIS)
        self.assertEqual(report.selection.assessments[0].adjusted_p, Fraction(3, 4))
        self.assertEqual(report.selection.assessments[0].mean_net_aud, Fraction(400000003, 200000000))
        self.assertFalse(report.actionable)
        self.assertFalse(report.model_promoted)
        self.assertFalse(report.holdout_consumed)
        self.assertEqual(report, finish(updated, stamp))
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(finish(updated, stamp), report)
        with self.assertRaises(FrozenInstanceError):
            report.checked_at = stamp

    def test_f63_rehashed_mismatched_protocols_cannot_rank(self):
        ledger, stamp = material()
        first = entry(ledger, stamp, 0)
        protocol = ledger.plan.protocol
        for changed in (
            replace(protocol, capital_aud=D("1001")),
            replace(protocol, costs=replace(protocol.costs, fee_bps=11)),
            replace(protocol, costs=replace(protocol.costs, slippage_bps=6)),
            replace(protocol, evaluation_window=SplitWindow(
                protocol.evaluation_window.start + timedelta(seconds=1),
                protocol.evaluation_window.end)),
            replace(protocol, dataset_sha256="1" * 64),
            replace(protocol, scope=Scope("other", Environment.HISTORICAL)),
            replace(protocol, universe_sha256="1" * 64),
            replace(protocol, rights_sha256="1" * 64),
            replace(protocol, execution_model_sha256="1" * 64),
        ):
            scores = replace(first.result.scores, dataset_sha256=changed.dataset_sha256,
                             protocol_sha256=changed.sha256, source_sha256=slot_score_source_sha256(
                                 first.slot, changed, first.result.evidence_sha256))
            forged = replace(first, protocol=changed, result=replace(first.result, scores=scores))
            with self.subTest(changed=changed), self.assertRaises(CompetitionError):
                append(ledger, forged)
        with self.assertRaises(ValueError):
            replace(protocol, partition=EvidencePartition.HOLDOUT)

    def test_f64_thousand_declared_slots_cannot_delete_losers_or_shrink_roster(self):
        ledger, stamp = material(count=1000, alpha="0.05")
        plan_digest = ledger.plan.trial_plan.sha256
        winner = entry(ledger, stamp, 0, trial_plan_digest=plan_digest)
        incomplete = replace(ledger, entries=(winner,))
        with self.assertRaises(CompetitionError):
            finish(incomplete, stamp)
        with self.assertRaises(CompetitionError):
            replace(ledger.plan, roster=ledger.plan.roster[:-1])
        outcomes = (winner,) + tuple(
            entry(ledger, stamp, index, TrialStatus.FAILED if index % 2 else TrialStatus.NO_TRADE,
                  sequence=index + 1, trial_plan_digest=plan_digest)
            for index in range(1, 1000)
        )
        complete = replace(ledger, entries=outcomes)
        report = finish(complete, stamp)
        self.assertEqual(report.trial_count, 1000)
        self.assertEqual(len(report.retained_trials), 1000)
        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.failed_count + report.no_trade_count, 999)
        self.assertEqual(report.selection.assessments[0].adjusted_p, Fraction(1))
        self.assertIsNone(report.selection.winner_id)
        self.assertFalse(report.model_promoted)

    def test_duplicate_conflict_undeclared_slot_and_sequence_gap_denied(self):
        ledger, stamp = material()
        first = entry(ledger, stamp, 0)
        updated = append(ledger, first)
        with self.assertRaises(CompetitionError):
            append(updated, replace(first, evidence_sha256="f" * 64))
        with self.assertRaises(CompetitionError):
            replace(updated, entries=(first, first))
        with self.assertRaises(CompetitionError):
            append(updated, entry(updated, stamp, 1, sequence=3))
        with self.assertRaises(CompetitionError):
            append(ledger, replace(first, slot=replace(first.slot, seed=999)))
        with self.assertRaises(CompetitionError):
            replace(ledger.plan, roster=(ledger.plan.roster[0],) * 3)

    def test_append_and_complete_independent_pins_prevent_rehashed_outcome_tampering(self):
        ledger, stamp = material(count=1)
        first = entry(ledger, stamp, 0)
        for changes in (
            dict(expected_plan_sha256="f" * 64),
            dict(expected_ledger_sha256="f" * 64),
            dict(expected_entry_sha256="f" * 64),
        ):
            with self.subTest(changes=changes), self.assertRaises(CompetitionError):
                append(ledger, first, **changes)
        ledger = append(ledger, first)
        report = finish(ledger, stamp)
        altered_score = replace(first.result.scores, scores=tuple(
            replace(row, net_aud=D("99")) for row in first.result.scores.scores))
        changed = replace(ledger, entries=(replace(first, result=replace(first.result, scores=altered_score)),))
        self.assertNotEqual(changed.sha256, ledger.sha256)
        with self.assertRaises(CompetitionError):
            finish(changed, stamp, expected_ledger_sha256=ledger.sha256)
        for changes in (
            dict(expected_plan_sha256="f" * 64), dict(expected_protocol_sha256="f" * 64),
            dict(expected_roster_sha256="f" * 64),
        ):
            with self.subTest(changes=changes), self.assertRaises(CompetitionError):
                finish(ledger, stamp, **changes)
        self.assertTrue(verify_competition_receipt(report, expected_receipt_sha256=report.sha256,
                                                  expected_ledger_sha256=ledger.sha256))
        self.assertFalse(verify_competition_receipt(report, expected_receipt_sha256="f" * 64,
                                                   expected_ledger_sha256=ledger.sha256))

    def test_receipt_reconstructs_exact_ledger_and_does_not_accept_rehashed_trial(self):
        ledger, stamp = material(count=1)
        first = entry(ledger, stamp, 0)
        ledger = append(ledger, first)
        report = finish(ledger, stamp)
        retained = report.retained_trials[0]
        self.assertEqual(retained.result, first.result)
        self.assertEqual(report.baseline, ledger.baseline)
        scores = replace(first.result.scores, scores=tuple(
            replace(score, net_aud=D("9")) for score in first.result.scores.scores))
        altered_result = replace(first.result, scores=scores)
        with self.assertRaises(CompetitionError):
            replace(retained, result=altered_result)
        altered_entry = replace(first, result=altered_result)
        alternate = finish(replace(ledger, entries=(altered_entry,)), stamp)
        with self.assertRaises(CompetitionError):
            replace(report, retained_trials=alternate.retained_trials)
        for changes in ({"ledger_sha256": "f" * 64}, {"protocol_sha256": "f" * 64},
                        {"baseline_sha256": "f" * 64}):
            with self.subTest(changes=changes), self.assertRaises(CompetitionError):
                replace(report, **changes)

    def test_baseline_mismatch_and_locked_holdout_evidence_cannot_enter_competition(self):
        ledger, stamp = material()
        changed = replace(ledger.plan.protocol, capital_aud=D("999"))
        baseline = replace(ledger.baseline, protocol=changed, scores=replace(
            ledger.baseline.scores, protocol_sha256=changed.sha256))
        with self.assertRaises(CompetitionError):
            replace(ledger, baseline=baseline)
        first = entry(ledger, stamp, 0)
        holdout = ScoreEvidence(ledger.plan.protocol.dataset_sha256, ledger.plan.protocol.sha256,
                                EvidencePartition.HOLDOUT,
                                tuple(SampleScore(identity, D("9"))
                                      for identity in ledger.plan.trial_plan.split.holdout_ids),
                                stamp, "1" * 64)
        with self.assertRaises(CompetitionError):
            append(ledger, replace(first, result=replace(first.result, partition=EvidencePartition.HOLDOUT,
                                                          scores=holdout)))
        ledger = append(ledger, first)
        ledger = append(ledger, entry(ledger, stamp, 1, TrialStatus.FAILED))
        ledger = append(ledger, entry(ledger, stamp, 2, TrialStatus.NO_TRADE))
        self.assertFalse(hasattr(finish(ledger, stamp), "dataset"))

    def test_availability_and_append_chronology_are_fail_closed(self):
        ledger, stamp = material(count=2)
        first = entry(ledger, stamp + timedelta(seconds=1), 0)
        updated = append(ledger, first)
        with self.assertRaises(CompetitionError):
            append(updated, entry(updated, stamp, 1))
        later = append(updated, entry(updated, stamp + timedelta(seconds=2), 1))
        with self.assertRaises(CompetitionError):
            finish(later, stamp + timedelta(seconds=1))
        self.assertEqual(finish(later, stamp + timedelta(seconds=2)).trial_count, 2)

    def test_malformed_exact_cost_scope_and_disposition_constraints(self):
        ledger, stamp = material()
        protocol = ledger.plan.protocol
        for obj, changes in (
            (protocol, dict(schema_version=True)), (protocol, dict(capital_aud=1.0)),
            (protocol, dict(scope=Scope("fixture", Environment.PAPER))),
            (protocol, dict(trial_budget=1001)), (protocol, dict(registered_at=stamp.replace(tzinfo=None))),
            (protocol.costs, dict(funding_bps=1)), (protocol.costs, dict(fx_rate_aud_per_quote=D("1.01"))),
            (protocol.costs, dict(fee_bps=True)), (protocol.costs, dict(fixed_fee_aud=D("-1"))),
            (ledger.plan.roster[0], dict(seed=True)), (ledger.plan.roster[0], dict(role="challenger")),
            (entry(ledger, stamp, 0), dict(outcome_reason=TrialOutcomeReason.NO_SIGNAL)),
            (entry(ledger, stamp, 0, TrialStatus.FAILED), dict(outcome_reason=None)),
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError, CompetitionError)):
                replace(obj, **changes)

    def test_predeclared_roster_roles_and_protocol_schema_are_explicit(self):
        ledger, stamp = material()
        roster = ledger.plan.roster
        for malformed in ([], (), (object(),)):
            with self.assertRaises(CompetitionError):
                roster_sha256(malformed)
        with self.assertRaises(CompetitionError):
            roster_sha256(tuple(replace(slot, role=CandidateRole.INCUMBENT) for slot in roster))
        with self.assertRaises(CompetitionError):
            roster_sha256((replace(roster[0], role=CandidateRole.INCUMBENT),))
        for obj, changes in (
            (roster[0], {"candidate_id": ""}),
            (roster[0], {"strategy_sha256": "invalid"}),
            (ledger.plan.protocol, {"evaluation_window": object()}),
            (ledger.plan.protocol, {"costs": object()}),
            (ledger.plan, {"trial_plan": object()}),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(obj, **changes)
        changed = replace(ledger.plan.protocol, capital_aud=D("999"))
        with self.assertRaises(CompetitionError):
            replace(ledger.plan, protocol=changed)

    def test_score_membership_and_observation_evidence_validate_before_ledger_append(self):
        ledger, stamp = material()
        first = entry(ledger, stamp, 0)
        for scores in (replace(first.result.scores, protocol_sha256="f" * 64),
                       replace(first.result.scores, observed_at=ledger.plan.protocol.registered_at-timedelta(seconds=1))):
            with self.assertRaises(CompetitionError):
                replace(first, result=replace(first.result, scores=scores))
        wrong_order = replace(first.result.scores, scores=tuple(reversed(first.result.scores.scores)))
        altered = replace(first, result=replace(first.result, scores=wrong_order))
        with self.assertRaisesRegex(CompetitionError, "Underlying trial registry"):
            append(ledger, altered)
        with self.assertRaises(CompetitionError):
            replace(first, recorded_at=stamp - timedelta(microseconds=1))
        with self.assertRaises(CompetitionError):
            replace(ledger.baseline, recorded_at=ledger.baseline.scores.observed_at - timedelta(microseconds=1))
        for obj, changes in ((ledger.baseline, {"scores": object()}), (first, {"slot": object()}),
                             (ledger, {"plan": object()}), (ledger, {"entries": []})):
            with self.assertRaises((TypeError, CompetitionError)):
                replace(obj, **changes)

    def test_recoverable_receipt_rejects_missing_reordered_or_conflicting_nested_content(self):
        ledger, stamp = material(count=2)
        first = entry(ledger, stamp, 0)
        second = entry(ledger, stamp, 1, TrialStatus.NO_TRADE, sequence=2)
        ledger = replace(ledger, entries=(first, second))
        report = finish(ledger, stamp)
        self.assertEqual(report.retained_trials[0].scores_sha256, first.result.scores.sha256)
        self.assertIsNone(report.retained_trials[1].scores_sha256)
        for changes in (
            {"retained_trials": []}, {"retained_trials": report.retained_trials[:-1]},
            {"retained_trials": tuple(reversed(report.retained_trials))},
            {"baseline": object()}, {"selection": replace(report.selection, checked_at=stamp+timedelta(seconds=1))},
            {"selection": replace(report.selection, winner_id="not-declared")},
        ):
            with self.subTest(changes=changes), self.assertRaises((TypeError, CompetitionError)):
                replace(report, **changes)
        retained = report.retained_trials[0]
        for changes in ({"slot": object()}, {"recorded_at": stamp-timedelta(seconds=1)}):
            with self.assertRaises((TypeError, CompetitionError)):
                replace(retained, **changes)
        changed_protocol = replace(first.protocol, capital_aud=D("99"))
        changed_score = replace(first.result.scores, protocol_sha256=changed_protocol.sha256,
                                source_sha256=slot_score_source_sha256(first.slot, changed_protocol,
                                                                      first.result.evidence_sha256))
        changed = replace(first, protocol=changed_protocol, result=replace(first.result, scores=changed_score))
        reconstructed = replace(retained, protocol_sha256=changed.protocol.sha256,
                                result=changed.result, entry_sha256=changed.sha256)
        with self.assertRaisesRegex(CompetitionError, "comparison context"):
            replace(report, retained_trials=(reconstructed, report.retained_trials[1]))
        wrong_scores = replace(first.result.scores, scores=tuple(reversed(first.result.scores.scores)))
        changed = replace(first, result=replace(first.result, scores=wrong_scores))
        reconstructed = replace(retained, result=changed.result, entry_sha256=changed.sha256)
        with self.assertRaisesRegex(CompetitionError, "sample membership"):
            replace(report, retained_trials=(reconstructed, report.retained_trials[1]))

    def test_selection_digest_cannot_hide_tampered_metric_or_hypothesis(self):
        ledger, stamp = material(count=1)
        ledger = append(ledger, entry(ledger, stamp, 0))
        report = finish(ledger, stamp)
        selection = report.selection
        altered = replace(selection.assessments[0], mean_net_aud=Fraction(1000))
        with self.assertRaises(CompetitionError):
            replace(report, selection=replace(selection, assessments=(altered,)))
        with self.assertRaises(CompetitionError):
            replace(report, selection=replace(selection, status="research"))

    def test_untyped_append_completion_and_verification_are_denied(self):
        ledger, stamp = material()
        first = entry(ledger, stamp, 0)
        with self.assertRaises(TypeError):
            append_competition_trial(ledger, object(), expected_plan_sha256=ledger.plan.sha256,
                                     expected_ledger_sha256=ledger.sha256, expected_entry_sha256=first.sha256)
        with self.assertRaises(TypeError):
            complete_competition(object(), expected_plan_sha256=ledger.plan.sha256,
                                 expected_ledger_sha256=ledger.sha256,
                                 expected_protocol_sha256=ledger.plan.protocol.sha256,
                                 expected_roster_sha256=ledger.plan.protocol.roster_sha256, now=stamp)
        with self.assertRaises(TypeError):
            verify_competition_receipt(object(), expected_receipt_sha256="f" * 64,
                                       expected_ledger_sha256=ledger.sha256)

    def test_rehashed_positive_hypothesis_over_negative_scores_denied(self):
        from ai_quant.contracts import canonical_hash
        ledger, stamp = material(count=1)
        ledger = append(ledger, entry(ledger, stamp, 0, values=("-1", "-2")))
        report = finish(ledger, stamp)
        self.assertEqual(report.selection.status, HypothesisStatus.ABSTAIN)
        assessment = replace(report.selection.assessments[0], mean_net_aud=Fraction(999),
                             mean_advantage_aud=Fraction(999), wins=2, nonzero_pairs=2,
                             raw_p=Fraction(1,4), adjusted_p=Fraction(1,4), eligible=True)
        winner = assessment.candidate_id
        digest = canonical_hash({
            "kind": "synthetic-development-selection-v1",
            "plan_sha256": ledger.plan.trial_plan.sha256,
            "baseline_sha256": ledger.baseline.scores.sha256,
            "trial_hashes": [ledger.entries[0].result.sha256],
            "assessments": [[winner, "complete", ["999", "1"], ["999", "1"],
                             2, 2, ["1", "4"], ["1", "4"], True]],
            "winner_id": winner, "checked_at": stamp,
            "status": HypothesisStatus.RESEARCH_HYPOTHESIS.value,
        })
        with self.assertRaises(CompetitionError):
            replace(report, selection=replace(report.selection, assessments=(assessment,),
                    winner_id=winner, status=HypothesisStatus.RESEARCH_HYPOTHESIS,
                    evidence_sha256=digest))

    def test_aliased_score_source_and_strategy_seed_denied(self):
        ledger, stamp = material(count=2)
        first = entry(ledger, stamp, 0)
        ledger = append(ledger, first)
        second = entry(ledger, stamp, 1)
        with self.assertRaises(CompetitionError):
            append(ledger, replace(second, result=replace(second.result, scores=first.result.scores)))
        # Numeric values may be identical when independently bound to each slot.
        self.assertEqual(first.result.scores.scores, second.result.scores.scores)
        self.assertEqual(finish(append(ledger, second), stamp).trial_count, 2)
        reused = replace(second.result, evidence_sha256=first.result.evidence_sha256,
                         scores=replace(second.result.scores, source_sha256=slot_score_source_sha256(
                             second.slot, second.protocol, first.result.evidence_sha256)))
        with self.assertRaisesRegex(CompetitionError, "identity already retained"):
            append(ledger, replace(second, result=reused))
        a, b = ledger.plan.roster
        with self.assertRaises(CompetitionError):
            roster_sha256((a, replace(b, strategy_sha256=a.strategy_sha256, seed=a.seed)))

    def test_baseline_recording_precedes_trial_observation_not_only_recording(self):
        ledger, stamp = material(count=1)
        first = entry(ledger, stamp - timedelta(microseconds=1), 0, recorded_at=stamp)
        with self.assertRaises(CompetitionError):
            append(ledger, first)

    def test_replay_plan_and_independent_evidence_identity(self):
        ledger, stamp = material(count=2)
        first = entry(ledger, stamp, 0)
        ledger = append(ledger, first)
        second = entry(ledger, stamp, 1)
        for identity in (first.evidence_sha256, ledger.baseline.evidence_sha256,
                         ledger.baseline.scores.source_sha256):
            with self.assertRaisesRegex(CompetitionError, "identity already retained"):
                append(ledger, replace(second, evidence_sha256=identity))
        early = replace(second.result.scores, observed_at=ledger.baseline.recorded_at)
        with self.assertRaisesRegex(CompetitionError, "observation must follow baseline"):
            append(ledger, replace(second, result=replace(second.result, scores=early)))
        report = finish(append(ledger, second), stamp)
        self.assertEqual(report.trial_plan, ledger.plan.trial_plan)
        with self.assertRaises(TypeError):
            replace(report, trial_plan=object())
        with self.assertRaises(CompetitionError):
            replace(report, trial_plan=replace(report.trial_plan, alpha=D("0.01")))
        with self.assertRaises(TypeError):
            slot_score_source_sha256(object(), second.protocol, second.result.evidence_sha256)
        with self.assertRaises(ValueError):
            slot_score_source_sha256(second.slot, second.protocol, "invalid")

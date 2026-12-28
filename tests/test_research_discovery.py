"""WP84 pure, bounded synthetic strategy declaration regression fixtures."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.contracts import canonical_hash
from tests import test_research_validation as validation
from ai_quant.research_discovery import (
    MAX_CANDIDATES,
    CandidateTemplate,
    TemplateFamily,
    build_candidate_roster,
    check_trial_completeness,
    create_declaration,
    parse_declaration,
)
from ai_quant.research_trial_control import (EvidencePartition, SampleScore, ScoreEvidence,
                                              TrialPlan, TrialResult, TrialStatus)


T = validation.at(42)+timedelta(seconds=1)
SCOPE = Scope("fixture-history", Environment.HISTORICAL)
DATASET = validation.fixture().sha256
PROTOCOL = "b" * 64



def declaration(**changes):
    values = dict(
        scope=SCOPE,
        dataset_sha256=DATASET,
        protocol_sha256=PROTOCOL,
        registered_at=T,
        evidence_as_of=validation.fixture().as_of,
        families=(TemplateFamily.MOMENTUM, TemplateFamily.MEAN_REVERSION),
    )
    values.update(changes)
    return create_declaration(**values)



def trial_plan(item=None):
    item=declaration() if item is None else item
    dataset=validation.fixture()
    experiment=validation.plan(dataset)
    split=validation.qualify(dataset,experiment)
    baselines = tuple(ScoreEvidence(dataset.sha256, item.protocol_sha256, partition,
        tuple(SampleScore(identity, Decimal("0")) for identity in identities),
        item.registered_at, canonical_hash({"fixture_baseline": partition.value}))
        for partition, identities in ((EvidencePartition.DEVELOPMENT, split.validation_ids),
                                      (EvidencePartition.HOLDOUT, split.holdout_ids)))
    return TrialPlan(item.scope, dataset, experiment, split, item.candidate_specs, item.protocol_sha256,
                     baselines[0].sha256, baselines[1].sha256, Decimal("0.1"), Decimal("1"), 1,
                     item.registered_at)


PLAN=trial_plan().sha256


def result(item, *, observed_at=T + timedelta(minutes=1), plan_sha256=PLAN):
    return TrialResult(
        item.candidate_id,
        item.strategy_sha256,
        plan_sha256,
        TrialStatus.NO_TRADE,
        EvidencePartition.DEVELOPMENT,
        None,
        observed_at,
        canonical_hash({"fixture_trial":item.candidate_id}),
    )


class ResearchDiscoveryTests(unittest.TestCase):
    def test_roster_is_finite_sorted_and_reproducible(self):
        families = (TemplateFamily.MEAN_REVERSION, TemplateFamily.MOMENTUM)
        roster = build_candidate_roster(families)
        self.assertEqual(roster, build_candidate_roster(families))
        self.assertEqual(len(roster), MAX_CANDIDATES)
        self.assertEqual(
            tuple(item.candidate_id for item in roster),
            tuple(sorted(item.candidate_id for item in roster)),
        )
        self.assertTrue(all(type(item) is CandidateTemplate for item in roster))
        self.assertEqual(len({item.candidate_id for item in roster}), len(roster))

    def test_only_allowlisted_data_templates_are_constructible(self):
        for operation in (
            lambda: CandidateTemplate("momentum", 5, 25),
            lambda: CandidateTemplate(TemplateFamily.MOMENTUM, 7, 25),
            lambda: CandidateTemplate(TemplateFamily.MOMENTUM, 5, 999),
            lambda: build_candidate_roster((TemplateFamily.MOMENTUM, TemplateFamily.MOMENTUM)),
            lambda: build_candidate_roster(("momentum",)),
            lambda: build_candidate_roster(()),
        ):
            with self.subTest(operation=operation), self.assertRaises((TypeError, ValueError)):
                operation()

    def test_declaration_digest_recomputes_and_wire_roundtrips_canonically(self):
        item = declaration()
        self.assertEqual(parse_declaration(
            item.canonical_bytes(), expected_sha256=item.sha256, expected_scope=SCOPE
        ), item)
        self.assertFalse(item.actionable)
        self.assertEqual(item.candidate_specs[0].candidate_id, item.candidates[0].candidate_id)
        self.assertRegex(item.candidate_specs[0].strategy_sha256, r"^[0-9a-f]{64}$")
        changed = replace(item, protocol_sha256="e" * 64)
        self.assertNotEqual(item.sha256, changed.sha256)
        self.assertNotEqual(
            item.candidate_specs[0].strategy_sha256,
            changed.candidate_specs[0].strategy_sha256,
        )
        with self.assertRaises(ValueError):
            replace(item, candidates=item.candidates[:-1])

    def test_wire_rejects_unexpected_fields_duplicates_and_noncanonical_bytes(self):
        item = declaration()
        body = json.loads(item.canonical_bytes())
        malformed = (
            json.dumps(body | {"command": "ignored"}, sort_keys=True, separators=(",", ":")).encode(),
            json.dumps(body, sort_keys=True, separators=(",", ":")).replace(
                '"schema_version":1', '"schema_version":1,"schema_version":1'
            ).encode(),
            b" " + item.canonical_bytes(),
            b" " * 65537,
        )
        for raw in malformed:
            with self.subTest(raw=raw[:80]), self.assertRaises((TypeError, ValueError)):
                parse_declaration(raw, expected_sha256=item.sha256, expected_scope=SCOPE)

    def test_cross_scope_malformed_future_and_stale_evidence_are_rejected(self):
        cases = (
            dict(scope=Scope("fixture-history", Environment.PAPER)),
            dict(dataset_sha256="not-a-digest"),
            dict(evidence_as_of=T + timedelta(microseconds=1)),
            dict(evidence_as_of=T - timedelta(days=31)),
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises((TypeError, ValueError)):
                declaration(**changes)
        other_scope_declaration = declaration(scope=Scope("other-sleeve", Environment.HISTORICAL))
        with self.assertRaises(ValueError):
            parse_declaration(
                other_scope_declaration.canonical_bytes(),
                expected_sha256=other_scope_declaration.sha256,
                expected_scope=SCOPE,
            )

    def test_expected_declaration_digest_is_required_and_checked_over_preimage(self):
        item = declaration()
        with self.assertRaises((TypeError, ValueError)):
            parse_declaration(
                item.canonical_bytes(), expected_sha256=None, expected_scope=SCOPE
            )
        with self.assertRaises((TypeError, ValueError)):
            parse_declaration(
                item.canonical_bytes(), expected_sha256="f" * 64, expected_scope=SCOPE
            )
        altered = json.loads(item.canonical_bytes())
        altered["protocol_sha256"] = "e" * 64
        changed_preimage = json.dumps(
            altered, sort_keys=True, separators=(",", ":")
        ).encode()
        with self.assertRaises(ValueError):
            parse_declaration(
                changed_preimage, expected_sha256=item.sha256, expected_scope=SCOPE
            )

    def test_completeness_requires_every_pinned_candidate_and_valid_plan(self):
        item = declaration()
        trials = tuple(result(spec) for spec in item.candidate_specs)
        receipt = check_trial_completeness(
            item,
            trials,
            trial_plan=trial_plan(item),
            expected_declaration_sha256=item.sha256,
            expected_plan_sha256=PLAN,
            expected_scope=SCOPE,
            checked_at=T + timedelta(hours=1),
        )
        self.assertTrue(receipt.complete)
        self.assertFalse(receipt.actionable)
        self.assertEqual(receipt.candidate_ids, tuple(
            spec.candidate_id for spec in item.candidate_specs
        ))
        self.assertEqual(receipt.sha256, check_trial_completeness(
            item,
            trials,
            trial_plan=trial_plan(item),
            expected_declaration_sha256=item.sha256,
            expected_plan_sha256=PLAN,
            expected_scope=SCOPE,
            checked_at=T + timedelta(hours=1),
        ).sha256)

        invalid_sets = (
            trials[:-1],
            trials + (trials[0],),
            (replace(trials[0], candidate_id="undeclared"), *trials[1:]),
            (replace(trials[0], strategy_sha256="f" * 64), *trials[1:]),
            (replace(trials[0], plan_sha256="f" * 64), *trials[1:]),
        )
        for invalid in invalid_sets:
            with self.subTest(count=len(invalid)), self.assertRaises((TypeError, ValueError)):
                check_trial_completeness(
                    item,
                    invalid,
                    trial_plan=trial_plan(item),
                    expected_declaration_sha256=item.sha256,
                    expected_plan_sha256=PLAN,
                    expected_scope=SCOPE,
                    checked_at=T + timedelta(hours=1),
                )
        with self.assertRaises(ValueError):
            check_trial_completeness(
                item,
                trials,
                trial_plan=trial_plan(item),
                expected_declaration_sha256=item.sha256,
                expected_plan_sha256=PLAN,
                expected_scope=Scope("other-sleeve", Environment.HISTORICAL),
                checked_at=T + timedelta(hours=1),
            )
        with self.assertRaises(ValueError):
            check_trial_completeness(
                item,
                trials,
                trial_plan=trial_plan(item),
                expected_declaration_sha256="f" * 64,
                expected_plan_sha256=PLAN,
                expected_scope=SCOPE,
                checked_at=T + timedelta(hours=1),
            )

    def test_completeness_rejects_future_stale_and_pre_registration_trials(self):
        item = declaration()
        complete = tuple(result(spec) for spec in item.candidate_specs)
        for first, checked in (
            (replace(complete[0], observed_at=T + timedelta(hours=2)), T + timedelta(hours=1)),
            (replace(complete[0], observed_at=T - timedelta(microseconds=1)), T + timedelta(hours=1)),
            (replace(complete[0], observed_at=T + timedelta(hours=1)), T + timedelta(days=2)),
        ):
            with self.subTest(observed_at=first.observed_at, checked=checked), self.assertRaises(
                (TypeError, ValueError)
            ):
                check_trial_completeness(
                    item,
                    (first, *complete[1:]),
                    trial_plan=trial_plan(item),
                    expected_declaration_sha256=item.sha256,
                    expected_plan_sha256=PLAN,
                    expected_scope=SCOPE,
                    checked_at=checked,
                )


if __name__ == "__main__":
    unittest.main()

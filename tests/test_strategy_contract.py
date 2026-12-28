"""WP25 synthetic DSL, availability and exact deterministic decision fixtures."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.strategy_contract import (
    BooleanExpression, BooleanOperator, Comparison, ComparisonOperator, CostAssumption,
    EvidenceFrame, EvidenceStatus, FailureMode, Feature, FeatureObservation, FeatureRef,
    FeatureRequirement, Literal, NumericUnit, StrategyProduct, StrategyReason, StrategySpec, StrategyStatus,
    evaluate_strategy, parse_strategy_spec,
)


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
PRICE = NumericUnit.QUOTE_PER_BASE
BPS = NumericUnit.BPS
ENTRY = BooleanExpression(BooleanOperator.ALL, (
    Comparison(ComparisonOperator.GT, FeatureRef(Feature.LAST_PRICE), FeatureRef(Feature.FAST_MEAN)),
    Comparison(ComparisonOperator.LTE, FeatureRef(Feature.SPREAD_BPS), Literal(BPS, D("10"))),
))
INVALIDATION = Comparison(ComparisonOperator.LT, FeatureRef(Feature.LAST_PRICE),
                          Literal(PRICE, D("90")))
EXIT = Comparison(ComparisonOperator.GTE, FeatureRef(Feature.LAST_PRICE), Literal(PRICE, D("120")))
REQUIREMENTS = tuple(FeatureRequirement(feature, 60) for feature in sorted(
    (Feature.LAST_PRICE, Feature.FAST_MEAN, Feature.SPREAD_BPS), key=lambda feature: feature.value))
SPEC = StrategySpec(
    1, "fixture-strategy", 1, SCOPE, "fixture-venue", "BTC", "AUD", StrategyProduct.SPOT_LONG_ONLY,
    T - timedelta(hours=1), T + timedelta(hours=1), "a" * 64, "b" * 64,
    D("0.1"), D("10"), CostAssumption(10, 5), 60,
    tuple(sorted((FailureMode.MISSING_EVIDENCE, FailureMode.LIQUIDITY_GAP), key=lambda item: item.value)),
    REQUIREMENTS, ENTRY, INVALIDATION, EXIT,
)


def obs(feature, value, **overrides):
    values = dict(feature=feature, unit=BPS if feature is Feature.SPREAD_BPS else PRICE,
                  value=D(value) if value is not None else None, occurred_at=T,
                  observed_at=T, available_at=T, status=EvidenceStatus.VERIFIED_SYNTHETIC,
                  evidence_sha256="c" * 64)
    values.update(overrides)
    return FeatureObservation(**values)


def frame(price="110", mean="100", spread="5"):
    rows = (obs(Feature.LAST_PRICE, price), obs(Feature.FAST_MEAN, mean),
            obs(Feature.SPREAD_BPS, spread))
    return EvidenceFrame(1, SCOPE, "fixture-venue", "BTC", "AUD", StrategyProduct.SPOT_LONG_ONLY,
                         SPEC.dataset_sha256,
                         tuple(sorted(rows, key=lambda row: row.feature.value)))


def evaluate(spec=SPEC, evidence=None, **overrides):
    if evidence is None:
        evidence = frame()
    values = dict(expected_spec_sha256=spec.sha256, expected_frame_sha256=evidence.sha256,
                  decision_at=T, holding_since=None)
    values.update(overrides)
    return evaluate_strategy(spec, evidence, **values)


class StrategyContractTests(unittest.TestCase):
    def test_canonical_wire_roundtrip_and_digest_bind_every_condition(self):
        self.assertEqual(parse_strategy_spec(SPEC.canonical_bytes()), SPEC)
        self.assertEqual(parse_strategy_spec(SPEC.canonical_bytes()).sha256, SPEC.sha256)
        for spec in (replace(SPEC, version=2), replace(SPEC, research_quantity_base=D("0.2")),
                     replace(SPEC, max_holding_seconds=61),
                     replace(SPEC, exit=replace(EXIT, operator=ComparisonOperator.GT)),
                     replace(SPEC, invalidation=replace(INVALIDATION, right=Literal(PRICE, D("89")))),
                     replace(SPEC, dataset_sha256="f" * 64),
                     replace(SPEC, evaluation_protocol_sha256="f" * 64)):
            self.assertNotEqual(spec.sha256, SPEC.sha256)
        with self.assertRaises(FrozenInstanceError):
            SPEC.version = 3

    def test_product_is_explicit_and_canonical_hash_is_independently_reproducible(self):
        body = json.loads(SPEC.canonical_bytes())
        self.assertEqual(body["product"], "spot_long_only")
        self.assertEqual(frame().product.value, "spot_long_only")
        self.assertEqual(SPEC.sha256, sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest())
        wrong = json.dumps(body | {"product": "inverse_future"}, sort_keys=True,
                           separators=(",", ":")).encode()
        with self.assertRaises(ValueError):
            parse_strategy_spec(wrong)

    def test_strict_malformed_wire_and_noncanonical_inputs_rejected(self):
        body = json.loads(SPEC.canonical_bytes())
        for changes in (
            {"schema_version": 2}, {"version": True}, {"scope": {"sleeve": "fixture",
                                                                 "environment": "live"}},
            {"research_quantity_base": 0.1}, {"research_quantity_base": "1e-1"},
            {"entry": {"op": "exec", "code": "anything"}},
            {"entry": {"op": "gt", "left": {"feature": "unknown"},
                       "right": {"literal": "1", "unit": "quote_per_base"}}},
            {"entry": {"op": "all", "children": []}},
            {"entry": {"op": "gt", "left": {"literal": "1", "unit": "bps"},
                       "right": {"literal": "2", "unit": "bps"}}},
            {"unexpected": "field"},
        ):
            raw = json.dumps(body | changes, sort_keys=True, separators=(",", ":")).encode()
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                parse_strategy_spec(raw)
        for raw in (b" " + SPEC.canonical_bytes(), b'{"schema_version":1,"schema_version":1}',
                    b"[" * 1000, b" " * 65537, b'{"schema_version":NaN}'):
            with self.assertRaises((ValueError, TypeError)):
                parse_strategy_spec(raw)

    def test_typed_units_domains_and_explicit_conditions(self):
        for operation in (
            lambda: Comparison("gt", FeatureRef(Feature.LAST_PRICE), Literal(PRICE, D("1"))),
            lambda: Comparison(ComparisonOperator.GT, FeatureRef(Feature.LAST_PRICE),
                               Literal(BPS, D("1"))),
            lambda: Literal(PRICE, D("NaN")), lambda: Literal(PRICE, 1.0),
            lambda: Literal(BPS, D("1000000000000")),
            lambda: BooleanExpression(BooleanOperator.ALL, [INVALIDATION]),
            lambda: replace(SPEC, exit=None), lambda: replace(SPEC, failure_modes=()),
            lambda: replace(SPEC, max_holding_seconds=0),
            lambda: replace(SPEC, scope=Scope("fixture", Environment.DEMO)),
            lambda: replace(SPEC, feature_requirements=REQUIREMENTS[:-1]),
            lambda: replace(SPEC, venue="external-venue"),
            lambda: CostAssumption(True, 1),
        ):
            with self.assertRaises((ValueError, TypeError)):
                operation()

    def test_bounded_complexity_counts_repeated_subtrees(self):
        node = ENTRY
        for _ in range(7):
            node = BooleanExpression(BooleanOperator.ANY, (node, INVALIDATION))
        with self.assertRaises(ValueError):
            replace(SPEC, entry=node)
        wide = BooleanExpression(BooleanOperator.ALL, (INVALIDATION,) * 8)
        huge = BooleanExpression(BooleanOperator.ALL, (wide,) * 8)
        with self.assertRaises(ValueError):
            replace(SPEC, entry=huge)
        with self.assertRaises(ValueError):
            BooleanExpression(BooleanOperator.ALL, (INVALIDATION,) * 9)

    def test_wire_complexity_is_bounded_before_interpreting(self):
        body = json.loads(SPEC.canonical_bytes())
        node = body["entry"]
        for _ in range(7):
            node = {"op": "any", "children": [node, body["exit"]]}
        malformed = json.dumps(body | {"entry": node}, sort_keys=True,
                               separators=(",", ":")).encode()
        with self.assertRaises(ValueError):
            parse_strategy_spec(malformed)

    def test_all_comparison_operators_and_any_use_exact_values(self):
        cases = (
            (ComparisonOperator.LT, "111", True),
            (ComparisonOperator.LTE, "110", True),
            (ComparisonOperator.GT, "109", True),
            (ComparisonOperator.GTE, "110", True),
            (ComparisonOperator.EQ, "110", True),
            (ComparisonOperator.NE, "110", False),
        )
        for operator, literal, truth in cases:
            expression = Comparison(operator, FeatureRef(Feature.LAST_PRICE),
                                    Literal(PRICE, D(literal)))
            entry = BooleanExpression(BooleanOperator.ALL, (ENTRY, expression))
            self.assertEqual(evaluate(replace(SPEC, entry=entry)).entry, truth)
        false = Comparison(ComparisonOperator.EQ, FeatureRef(Feature.LAST_PRICE),
                           Literal(PRICE, D("111")))
        entry = BooleanExpression(BooleanOperator.ANY, (false, ENTRY))
        self.assertTrue(evaluate(replace(SPEC, entry=entry)).entry)

    def test_non_aud_synthetic_hypothesis_is_still_research_only(self):
        spec = replace(SPEC, quote="USDT")
        evidence = replace(frame(), quote="USDT")
        result = evaluate(spec, evidence)
        self.assertEqual(result.status, StrategyStatus.ENTRY_HYPOTHESIS)
        self.assertFalse(result.actionable)

    def test_entry_exit_invalidation_and_horizon_are_research_only(self):
        result = evaluate()
        self.assertEqual(result.status, StrategyStatus.ENTRY_HYPOTHESIS)
        self.assertTrue(result.entry)
        self.assertFalse(result.invalidation)
        self.assertFalse(result.exit)
        self.assertFalse(result.actionable)
        self.assertEqual(evaluate(), result)
        self.assertEqual(evaluate(holding_since=T - timedelta(seconds=1)).status,
                         StrategyStatus.HOLD_HYPOTHESIS)
        self.assertEqual(evaluate(evidence=frame(price="130"),
                                  holding_since=T - timedelta(seconds=1)).status,
                         StrategyStatus.EXIT_HYPOTHESIS)
        self.assertEqual(evaluate(evidence=frame(price="80"),
                                  holding_since=T - timedelta(seconds=1)).status,
                         StrategyStatus.EXIT_INVALIDATION)
        self.assertEqual(evaluate(holding_since=T - timedelta(seconds=60)).status,
                         StrategyStatus.EXIT_TIME_LIMIT)
        self.assertEqual(evaluate(evidence=frame(price="99")).status, StrategyStatus.NO_ENTRY)
        self.assertEqual(evaluate(evidence=frame(price="80")).status, StrategyStatus.ABSTAIN)
        self.assertIn(StrategyReason.INVALIDATED, evaluate(evidence=frame(price="80")).reasons)
        self.assertIn(StrategyReason.CONFLICTING_CONDITIONS,
                      evaluate(evidence=frame(price="130")).reasons)

    def test_missing_unknown_and_revoked_evidence_abstain_even_in_unused_branch(self):
        evidence = frame()
        cases = (
            (replace(evidence, observations=evidence.observations[:-1]),
             StrategyReason.FEATURE_COVERAGE),
            (replace(evidence, observations=(replace(evidence.observations[0], value=None,
                                                       status=EvidenceStatus.UNKNOWN),
                                             *evidence.observations[1:])),
             StrategyReason.UNKNOWN_EVIDENCE),
            (replace(evidence, observations=(replace(evidence.observations[0],
                                                       status=EvidenceStatus.REVOKED),
                                             *evidence.observations[1:])),
             StrategyReason.UNKNOWN_EVIDENCE),
        )
        for evidence, reason in cases:
            result = evaluate(evidence=evidence)
            self.assertEqual(result.status, StrategyStatus.ABSTAIN)
            self.assertIn(reason, result.reasons)
            self.assertIsNone(result.entry)
            self.assertFalse(result.actionable)

    def test_availability_not_source_timestamp_controls_no_lookahead(self):
        evidence = frame()
        for row, reason in (
            (replace(evidence.observations[0], available_at=T + timedelta(seconds=1)),
             StrategyReason.FUTURE_EVIDENCE),
            (replace(evidence.observations[0], occurred_at=T - timedelta(seconds=61)),
             StrategyReason.STALE_EVIDENCE),
        ):
            altered = replace(evidence, observations=(row, *evidence.observations[1:]))
            result = evaluate(evidence=altered)
            self.assertEqual(result.status, StrategyStatus.ABSTAIN)
            self.assertIn(reason, result.reasons)
        self.assertEqual(evaluate(decision_at=T + timedelta(seconds=60)).status,
                         StrategyStatus.ENTRY_HYPOTHESIS)
        self.assertIn(StrategyReason.STALE_EVIDENCE,
                      evaluate(decision_at=T + timedelta(seconds=61)).reasons)
        self.assertIn(StrategyReason.SPEC_NOT_CURRENT,
                      evaluate(decision_at=SPEC.expires_at).reasons)

    def test_scope_dataset_and_pins_cannot_be_reused_for_another_fixture(self):
        for evidence in (replace(frame(), scope=Scope("other", Environment.PAPER)),
                         replace(frame(), quote="USDT"), replace(frame(), dataset_sha256="f" * 64)):
            self.assertIn(StrategyReason.SCOPE_OR_DATASET_MISMATCH,
                          evaluate(evidence=evidence).reasons)
        for changes in (dict(expected_spec_sha256="f" * 64), dict(expected_frame_sha256="f" * 64)):
            self.assertIn(StrategyReason.PIN_MISMATCH, evaluate(**changes).reasons)
        absent = evaluate_strategy(SPEC, None, expected_spec_sha256=SPEC.sha256,
                                   expected_frame_sha256=None, decision_at=T)
        self.assertIn(StrategyReason.MISSING_FRAME, absent.reasons)
        self.assertEqual(absent.status, StrategyStatus.ABSTAIN)

    def test_exact_comparisons_ignore_decimal_context_and_bind_receipt(self):
        evidence = frame(price="100.00000001", mean="100")
        normal = evaluate(evidence=evidence)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(evaluate(evidence=evidence), normal)
        self.assertEqual(normal.status, StrategyStatus.ENTRY_HYPOTHESIS)
        self.assertNotEqual(normal.sha256, evaluate(evidence=frame(price="100")).sha256)
        self.assertNotEqual(normal.sha256, evaluate(evidence=evidence,
                                                  decision_at=T + timedelta(seconds=1)).sha256)

    def test_observation_types_and_temporal_order_are_strict(self):
        row = frame().observations[0]
        for changes in (
            dict(unit=NumericUnit.BASE), dict(value=1.0), dict(value=None),
            dict(available_at=T - timedelta(seconds=1)),
            dict(observed_at=T.replace(tzinfo=None)), dict(status="verified"),
            dict(evidence_sha256="bogus"),
        ):
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                replace(row, **changes)
        with self.assertRaises(ValueError):
            evaluate(holding_since=T + timedelta(seconds=1))


class StrategyBoundaryRegressionTests(unittest.TestCase):
    def test_typed_strategy_identity_product_units_and_costs_cannot_be_implicit(self):
        cases = (
            (lambda: replace(SPEC, strategy_id=""), ValueError, "identity"),
            (lambda: replace(SPEC, base=SPEC.quote), ValueError, "distinct"),
            (lambda: replace(SPEC, quote="usd"), ValueError, "distinct"),
            (lambda: replace(SPEC, product="spot_long_only"), ValueError, "spot product"),
            (lambda: replace(SPEC, expires_at=SPEC.registered_at), ValueError, "validity"),
            (lambda: replace(SPEC, costs={"fee_bps": 0, "slippage_bps": 0}), TypeError, "cost assumption"),
            (lambda: replace(SPEC, feature_requirements=list(REQUIREMENTS)), TypeError, "feature requirements"),
            (lambda: replace(SPEC, feature_requirements=(object(),)), TypeError, "feature requirements"),
            (lambda: FeatureRef("last_price"), TypeError, "feature reference"),
            (lambda: FeatureRequirement("last_price", 60), TypeError, "required feature"),
            (lambda: Literal("quote_per_base", D("1")), TypeError, "numeric unit"),
            (lambda: Comparison(ComparisonOperator.EQ, object(), Literal(PRICE, D("1"))),
             TypeError, "typed feature references"),
            (lambda: BooleanExpression("any", (ENTRY, EXIT)), TypeError, "Boolean operator"),
        )
        for operation, error, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(error, message):
                operation()

    def test_wire_enum_timestamp_number_and_declaration_bounds_are_strict(self):
        body = json.loads(SPEC.canonical_bytes())
        cases = (
            ({"product": 1}, TypeError, "enum wire"),
            ({"registered_at": 123}, TypeError, "timestamp"),
            ({"registered_at": SPEC.registered_at.isoformat(timespec="microseconds")},
             ValueError, "canonical UTC"),
            ({"entry": {"left": {"feature": "last_price"}}},
             ValueError, "Typed strategy expression"),
            ({"entry": ["gt", "last_price", "100"]}, ValueError, "Typed strategy expression"),
            ({"version": 10**21}, ValueError, "integer exceeds bound"),
            ({"version": 2**63}, ValueError, "integer exceeds bound"),
            ({"feature_requirements": body["feature_requirements"] * 3},
             ValueError, "feature or failure-mode declarations"),
            ({"failure_modes": "missing_evidence"}, ValueError, "feature or failure-mode declarations"),
        )
        for changes, error, message in cases:
            raw = json.dumps(body | changes, sort_keys=True, separators=(",", ":")).encode()
            with self.subTest(changes=changes), self.assertRaisesRegex(error, message):
                parse_strategy_spec(raw)

    def test_frame_rejects_mutable_duplicate_reordered_or_untyped_observations(self):
        evidence = frame()
        observations = evidence.observations
        cases = (
            (list(observations), "Immutable bounded"),
            ((object(),), "Immutable bounded"),
            ((observations[0],) + observations, "unique and sorted"),
            (tuple(reversed(observations)), "unique and sorted"),
        )
        for rows, message in cases:
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, message):
                replace(evidence, observations=rows)
        for spec, malformed_frame in ((object(), evidence), (SPEC, {"observations": observations})):
            with self.assertRaisesRegex(TypeError, "Validated strategy and typed synthetic evidence"):
                evaluate_strategy(spec, malformed_frame, expected_spec_sha256=SPEC.sha256,
                                  expected_frame_sha256=evidence.sha256, decision_at=T)

    def test_exit_only_feature_cannot_be_skipped_when_entry_is_true_or_horizon_elapsed(self):
        exit_ = Comparison(ComparisonOperator.LT, FeatureRef(Feature.SLOW_MEAN),
                           Literal(PRICE, D("100")))
        requirements = tuple(sorted(
            (*REQUIREMENTS, FeatureRequirement(Feature.SLOW_MEAN, 30)),
            key=lambda row: row.feature.value,
        ))
        spec = replace(SPEC, exit=exit_, feature_requirements=requirements)
        base = frame()
        for holding in (None, T - timedelta(seconds=60)):
            result = evaluate(spec, base, holding_since=holding)
            self.assertIn(StrategyReason.FEATURE_COVERAGE, result.reasons)
            self.assertEqual(result.status, StrategyStatus.ABSTAIN)
            self.assertIsNone(result.exit)
        for observation, reason in (
            (obs(Feature.SLOW_MEAN, None, status=EvidenceStatus.UNKNOWN),
             StrategyReason.UNKNOWN_EVIDENCE),
            (obs(Feature.SLOW_MEAN, "90", available_at=T + timedelta(seconds=1)),
             StrategyReason.FUTURE_EVIDENCE),
            (obs(Feature.SLOW_MEAN, "90", occurred_at=T - timedelta(seconds=31)),
             StrategyReason.STALE_EVIDENCE),
        ):
            evidence = replace(base, observations=tuple(sorted(
                (*base.observations, observation), key=lambda row: row.feature.value)))
            result = evaluate(spec, evidence, holding_since=T - timedelta(seconds=1))
            self.assertIn(reason, result.reasons)
            self.assertEqual(result.status, StrategyStatus.ABSTAIN)
            self.assertIsNone(result.exit)
        current = replace(base, observations=tuple(sorted(
            (*base.observations, obs(Feature.SLOW_MEAN, "90")), key=lambda row: row.feature.value)))
        result = evaluate(spec, current, holding_since=T - timedelta(seconds=1))
        self.assertTrue(result.exit)
        self.assertEqual(result.status, StrategyStatus.EXIT_HYPOTHESIS)
        self.assertFalse(result.actionable)

    def test_independent_pins_and_pre_registration_are_required_for_any_hypothesis(self):
        for overrides in (
            {"expected_spec_sha256": None}, {"expected_frame_sha256": None},
        ):
            result = evaluate(**overrides)
            self.assertIn(StrategyReason.PIN_MISMATCH, result.reasons)
            self.assertEqual(result.status, StrategyStatus.ABSTAIN)
        before = evaluate(decision_at=SPEC.registered_at - timedelta(microseconds=1))
        self.assertIn(StrategyReason.SPEC_NOT_CURRENT, before.reasons)
        self.assertEqual(before.status, StrategyStatus.ABSTAIN)
        with self.assertRaisesRegex(ValueError, "holding timestamp"):
            evaluate(holding_since=SPEC.registered_at - timedelta(microseconds=1))

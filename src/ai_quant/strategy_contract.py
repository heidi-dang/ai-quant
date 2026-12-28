"""Bounded immutable declarative strategies for synthetic research (WP25).

Only exact comparisons and finite ALL/ANY trees are interpreted. There are
no dynamic expressions, external functions, order routes, model promotion or
live capabilities. The fixture declaration and evidence hashes establish
content identity, not actual data provenance, strategy quality or authority.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hmac
import json
import re

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, exact_decimal, utc_time, validate_decimal


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_ASSET = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}")
_QUOTE = re.compile(r"[A-Z][A-Z0-9]{1,15}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_MAX_BYTES = 65536
_MAX_NODES = 64
_MAX_DEPTH = 6
_MAX_WIDTH = 8
_MAX_AGE_SECONDS = 86400
_MAX_HOLD_SECONDS = 31 * 86400


class StrategyProduct(Enum):
    SPOT_LONG_ONLY = "spot_long_only"


class NumericUnit(Enum):
    QUOTE_PER_BASE = "quote_per_base"
    BASE = "base"
    BPS = "bps"


class Feature(Enum):
    LAST_PRICE = "last_price"
    FAST_MEAN = "fast_mean"
    SLOW_MEAN = "slow_mean"
    VOLUME = "volume"
    SPREAD_BPS = "spread_bps"
    VOLATILITY_BPS = "volatility_bps"


_FEATURE_UNITS = {
    Feature.LAST_PRICE: NumericUnit.QUOTE_PER_BASE,
    Feature.FAST_MEAN: NumericUnit.QUOTE_PER_BASE,
    Feature.SLOW_MEAN: NumericUnit.QUOTE_PER_BASE,
    Feature.VOLUME: NumericUnit.BASE,
    Feature.SPREAD_BPS: NumericUnit.BPS,
    Feature.VOLATILITY_BPS: NumericUnit.BPS,
}


class ComparisonOperator(Enum):
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"
    EQ = "eq"
    NE = "ne"


class BooleanOperator(Enum):
    ALL = "all"
    ANY = "any"


class FailureMode(Enum):
    MISSING_EVIDENCE = "missing_evidence"
    LIQUIDITY_GAP = "liquidity_gap"
    STALE_EVIDENCE = "stale_evidence"
    COST_OVERRUN = "cost_overrun"
    REGIME_CHANGE = "regime_change"


class EvidenceStatus(Enum):
    VERIFIED_SYNTHETIC = "verified_synthetic"
    UNKNOWN = "unknown"
    REVOKED = "revoked"


class StrategyStatus(Enum):
    ABSTAIN = "abstain"
    NO_ENTRY = "no_entry"
    ENTRY_HYPOTHESIS = "entry_hypothesis"
    HOLD_HYPOTHESIS = "hold_hypothesis"
    EXIT_HYPOTHESIS = "exit_hypothesis"
    EXIT_INVALIDATION = "exit_invalidation"
    EXIT_TIME_LIMIT = "exit_time_limit"


class StrategyReason(Enum):
    PIN_MISMATCH = "pin_mismatch"
    SPEC_NOT_CURRENT = "spec_not_current"
    MISSING_FRAME = "missing_frame"
    SCOPE_OR_DATASET_MISMATCH = "scope_or_dataset_mismatch"
    FEATURE_COVERAGE = "feature_coverage"
    UNKNOWN_EVIDENCE = "unknown_evidence"
    FUTURE_EVIDENCE = "future_evidence"
    STALE_EVIDENCE = "stale_evidence"
    INVALIDATED = "invalidated"
    CONFLICTING_CONDITIONS = "conflicting_conditions"


def _schema(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported strategy schema version")


def _identity(value: str) -> None:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("Invalid synthetic strategy identity")


def _digest(value: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("A lowercase SHA-256 digest is required")


def _scope(scope: Scope) -> None:
    if type(scope) is not Scope or scope.environment not in (Environment.PAPER, Environment.HISTORICAL):
        raise ValueError("Only explicit paper or historical synthetic scope is supported")


def _market(venue: str, base: str, quote: str, product: StrategyProduct) -> None:
    _identity(venue)
    if not venue.startswith("fixture-") or venue == "fixture-":
        raise ValueError("Synthetic venue must be in the fixture namespace")
    if (type(base) is not str or _ASSET.fullmatch(base) is None
            or type(quote) is not str or _QUOTE.fullmatch(quote) is None or base == quote):
        raise ValueError("Explicit distinct synthetic base and quote units required")
    if type(product) is not StrategyProduct or product is not StrategyProduct.SPOT_LONG_ONLY:
        raise ValueError("Only explicit synthetic long spot product is supported")


def _number(value: Decimal, unit: NumericUnit, *, positive: bool = False) -> None:
    if type(unit) is not NumericUnit:
        raise TypeError("Explicit numeric unit required")
    validate_decimal(value, positive=positive)
    if unit is NumericUnit.BPS and value > 100000:
        raise ValueError("Basis point input outside bounded synthetic domain")


def _integer(value: int, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Integer outside the strategy fixture bounds")


def _scope_wire(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


@dataclass(frozen=True, slots=True)
class FeatureRef:
    feature: Feature

    def __post_init__(self) -> None:
        if type(self.feature) is not Feature:
            raise TypeError("Unknown feature reference")

    @property
    def unit(self) -> NumericUnit:
        return _FEATURE_UNITS[self.feature]


@dataclass(frozen=True, slots=True)
class Literal:
    unit: NumericUnit
    value: Decimal

    def __post_init__(self) -> None:
        _number(self.value, self.unit)


Operand = FeatureRef | Literal


@dataclass(frozen=True, slots=True)
class Comparison:
    operator: ComparisonOperator
    left: Operand
    right: Operand

    def __post_init__(self) -> None:
        if type(self.operator) is not ComparisonOperator:
            raise TypeError("Unsupported comparison operator")
        if type(self.left) not in (FeatureRef, Literal) or type(self.right) not in (FeatureRef, Literal):
            raise TypeError("Only typed feature references and literals are allowed")
        if self.left.unit is not self.right.unit:
            raise ValueError("Comparison operands have different units")
        if type(self.left) is Literal and type(self.right) is Literal:
            raise ValueError("Comparison must depend on an evidenced feature")


@dataclass(frozen=True, slots=True)
class BooleanExpression:
    operator: BooleanOperator
    children: tuple["Comparison | BooleanExpression", ...]

    def __post_init__(self) -> None:
        if type(self.operator) is not BooleanOperator:
            raise TypeError("Unsupported Boolean operator")
        if (type(self.children) is not tuple or not 2 <= len(self.children) <= _MAX_WIDTH
                or any(type(child) not in (Comparison, BooleanExpression) for child in self.children)):
            raise ValueError("Boolean expression must contain two to eight typed children")


Expression = Comparison | BooleanExpression


def _tree_features(expressions: tuple[Expression, ...]) -> set[Feature]:
    """Bound total expanded tree complexity, including repeated subtrees."""
    referenced: set[Feature] = set()
    seen_path: set[int] = set()
    nodes = 0

    def visit(node: Expression, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH or id(node) in seen_path:
            raise ValueError("Strategy expression complexity exceeds bounds")
        if type(node) is Comparison:
            for operand in (node.left, node.right):
                if type(operand) is FeatureRef:
                    referenced.add(operand.feature)
        elif type(node) is BooleanExpression:
            seen_path.add(id(node))
            try:
                for child in node.children:
                    visit(child, depth + 1)
            finally:
                seen_path.remove(id(node))
        else:
            raise TypeError("A typed entry, invalidation and exit expression are required")

    for expression in expressions:
        visit(expression, 1)
    return referenced


def _operand_wire(operand: Operand) -> dict[str, str]:
    if type(operand) is FeatureRef:
        return {"feature": operand.feature.value}
    return {"unit": operand.unit.value, "literal": format(operand.value, "f")}


def _expression_wire(expression: Expression) -> dict:
    if type(expression) is Comparison:
        return {"op": expression.operator.value, "left": _operand_wire(expression.left),
                "right": _operand_wire(expression.right)}
    return {"op": expression.operator.value,
            "children": [_expression_wire(child) for child in expression.children]}


@dataclass(frozen=True, slots=True)
class FeatureRequirement:
    feature: Feature
    max_age_seconds: int

    def __post_init__(self) -> None:
        if type(self.feature) is not Feature:
            raise TypeError("Unknown required feature")
        _integer(self.max_age_seconds, 1, _MAX_AGE_SECONDS)


@dataclass(frozen=True, slots=True)
class CostAssumption:
    """Explicit research-only fee/slippage assumptions, not venue cost evidence."""

    fee_bps: int
    slippage_bps: int

    def __post_init__(self) -> None:
        _integer(self.fee_bps, 0, 10000)
        _integer(self.slippage_bps, 0, 9999)


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """Versioned hypothesis, not an eligible model or executable instruction.

    All values refer to the specified synthetic base/quote pair. Quantity,
    cost and loss bounds are research assumptions, not risk authorization.
    The protocol hash and registration date are caller-supplied precommitment
    evidence and must be independently attested before research qualification.
    """

    schema_version: int
    strategy_id: str
    version: int
    scope: Scope
    venue: str
    base: str
    quote: str
    product: StrategyProduct
    registered_at: datetime
    expires_at: datetime
    dataset_sha256: str
    evaluation_protocol_sha256: str
    research_quantity_base: Decimal
    planned_loss_cap_quote: Decimal
    costs: CostAssumption
    max_holding_seconds: int
    failure_modes: tuple[FailureMode, ...]
    feature_requirements: tuple[FeatureRequirement, ...]
    entry: Expression
    invalidation: Expression
    exit: Expression

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _identity(self.strategy_id)
        _integer(self.version, 1, 2**63 - 1)
        _scope(self.scope)
        _market(self.venue, self.base, self.quote, self.product)
        registered, expiry = utc_time(self.registered_at), utc_time(self.expires_at)
        if expiry <= registered:
            raise ValueError("Strategy validity must follow registration")
        object.__setattr__(self, "registered_at", registered)
        object.__setattr__(self, "expires_at", expiry)
        _digest(self.dataset_sha256)
        _digest(self.evaluation_protocol_sha256)
        validate_decimal(self.research_quantity_base, positive=True)
        validate_decimal(self.planned_loss_cap_quote, positive=True)
        if type(self.costs) is not CostAssumption:
            raise TypeError("Explicit synthetic cost assumption required")
        _integer(self.max_holding_seconds, 1, _MAX_HOLD_SECONDS)
        if (type(self.failure_modes) is not tuple or not self.failure_modes
                or any(type(mode) is not FailureMode for mode in self.failure_modes)
                or self.failure_modes != tuple(sorted(set(self.failure_modes), key=lambda mode: mode.value))):
            raise ValueError("Explicit sorted, unique failure mode assumptions required")
        if (type(self.feature_requirements) is not tuple
                or any(type(row) is not FeatureRequirement for row in self.feature_requirements)):
            raise TypeError("Immutable typed feature requirements required")
        referenced = _tree_features((self.entry, self.invalidation, self.exit))
        declared = tuple(row.feature for row in self.feature_requirements)
        if declared != tuple(sorted(referenced, key=lambda feature: feature.value)):
            raise ValueError("Feature requirements must cover exactly all referenced features")

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version, "strategy_id": self.strategy_id,
            "version": self.version, "scope": _scope_wire(self.scope), "venue": self.venue,
            "base": self.base, "quote": self.quote, "product": self.product.value,
            "registered_at": self.registered_at,
            "expires_at": self.expires_at, "dataset_sha256": self.dataset_sha256,
            "evaluation_protocol_sha256": self.evaluation_protocol_sha256,
            "research_quantity_base": self.research_quantity_base,
            "planned_loss_cap_quote": self.planned_loss_cap_quote,
            "costs": {"fee_bps": self.costs.fee_bps, "slippage_bps": self.costs.slippage_bps},
            "max_holding_seconds": self.max_holding_seconds,
            "failure_modes": [mode.value for mode in self.failure_modes],
            "feature_requirements": [{"feature": row.feature.value, "max_age_seconds": row.max_age_seconds}
                                     for row in self.feature_requirements],
            "entry": _expression_wire(self.entry), "invalidation": _expression_wire(self.invalidation),
            "exit": _expression_wire(self.exit),
        }

    def canonical_bytes(self) -> bytes:
        return canonical_json(self.to_dict())

    @property
    def sha256(self) -> str:
        return canonical_hash(self.to_dict())


def _require_fields(value: dict, expected: set[str]) -> None:
    if type(value) is not dict or set(value) != expected:
        raise ValueError("Missing or unexpected strategy wire fields")


def _enum(kind: type[Enum], value: str) -> Enum:
    if type(value) is not str:
        raise TypeError("Typed strategy enum wire value must be a string")
    return kind(value)


def _timestamp(value: str) -> datetime:
    if type(value) is not str:
        raise TypeError("UTC strategy wire timestamp must be a string")
    result = utc_time(datetime.fromisoformat(value))
    if result.isoformat(timespec="microseconds").replace("+00:00", "Z") != value:
        raise ValueError("Strategy timestamps must use canonical UTC microseconds")
    return result


def _parse_operand(value: dict) -> Operand:
    if type(value) is dict and set(value) == {"feature"}:
        return FeatureRef(_enum(Feature, value["feature"]))
    _require_fields(value, {"unit", "literal"})
    return Literal(_enum(NumericUnit, value["unit"]), exact_decimal(value["literal"]))


def _parse_expression(value: dict, depth: int, counter: list[int]) -> Expression:
    counter[0] += 1
    if counter[0] > _MAX_NODES or depth > _MAX_DEPTH:
        raise ValueError("Strategy expression complexity exceeds bounds")
    if type(value) is not dict or type(value.get("op")) is not str:
        raise ValueError("Typed strategy expression required")
    if value["op"] in {operator.value for operator in BooleanOperator}:
        _require_fields(value, {"op", "children"})
        children = value["children"]
        if type(children) is not list or not 2 <= len(children) <= _MAX_WIDTH:
            raise ValueError("Invalid Boolean expression width")
        return BooleanExpression(_enum(BooleanOperator, value["op"]), tuple(
            _parse_expression(child, depth + 1, counter) for child in children))
    _require_fields(value, {"op", "left", "right"})
    return Comparison(_enum(ComparisonOperator, value["op"]),
                      _parse_operand(value["left"]), _parse_operand(value["right"]))


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate strategy wire field")
        result[key] = value
    return result


def _reject_number(value: str) -> None:
    raise ValueError("Strategy financial values must be exact fixed-point strings")


def _parse_integer(value: str) -> int:
    if len(value) > 20:
        raise ValueError("Strategy wire integer exceeds bound")
    result = int(value)
    if not -2**63 <= result <= 2**63 - 1:
        raise ValueError("Strategy wire integer exceeds bound")
    return result


def parse_strategy_spec(raw: bytes) -> StrategySpec:
    """Read only bounded, exact canonical JSON; never evaluate source code."""
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_BYTES:
        raise ValueError("Bounded immutable strategy wire bytes required")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_float=_reject_number, parse_constant=_reject_number,
                           parse_int=_parse_integer)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError("Malformed strategy wire JSON") from error
    _require_fields(value, {
        "schema_version", "strategy_id", "version", "scope", "venue", "base", "quote", "product",
        "registered_at", "expires_at", "dataset_sha256", "evaluation_protocol_sha256",
        "research_quantity_base", "planned_loss_cap_quote", "costs", "max_holding_seconds",
        "failure_modes", "feature_requirements", "entry", "invalidation", "exit",
    })
    scope = value["scope"]
    _require_fields(scope, {"sleeve", "environment"})
    costs = value["costs"]
    _require_fields(costs, {"fee_bps", "slippage_bps"})
    requirements = value["feature_requirements"]
    modes = value["failure_modes"]
    if (type(requirements) is not list or len(requirements) > len(Feature)
            or type(modes) is not list or len(modes) > len(FailureMode)):
        raise ValueError("Invalid strategy feature or failure-mode declarations")
    for row in requirements:
        _require_fields(row, {"feature", "max_age_seconds"})
    counter = [0]
    spec = StrategySpec(
        value["schema_version"], value["strategy_id"], value["version"],
        Scope(scope["sleeve"], _enum(Environment, scope["environment"])),
        value["venue"], value["base"], value["quote"], _enum(StrategyProduct, value["product"]),
        _timestamp(value["registered_at"]),
        _timestamp(value["expires_at"]), value["dataset_sha256"], value["evaluation_protocol_sha256"],
        exact_decimal(value["research_quantity_base"]), exact_decimal(value["planned_loss_cap_quote"]),
        CostAssumption(costs["fee_bps"], costs["slippage_bps"]), value["max_holding_seconds"],
        tuple(_enum(FailureMode, mode) for mode in modes),
        tuple(FeatureRequirement(_enum(Feature, row["feature"]), row["max_age_seconds"])
              for row in requirements),
        *(_parse_expression(value[name], 1, counter) for name in ("entry", "invalidation", "exit")),
    )
    if spec.canonical_bytes() != raw:
        raise ValueError("Strategy wire JSON is not canonical")
    return spec


@dataclass(frozen=True, slots=True)
class FeatureObservation:
    """Synthetic feature value with explicit source, arrival and availability times."""

    feature: Feature
    unit: NumericUnit
    value: Decimal | None
    occurred_at: datetime
    observed_at: datetime
    available_at: datetime
    status: EvidenceStatus
    evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.feature) is not Feature or self.unit is not _FEATURE_UNITS[self.feature]:
            raise ValueError("Feature observation unit mismatch")
        if type(self.status) is not EvidenceStatus:
            raise TypeError("Explicit feature evidence status required")
        if self.value is None:
            if self.status is EvidenceStatus.VERIFIED_SYNTHETIC:
                raise ValueError("Verified feature observation needs an exact value")
        else:
            _number(self.value, self.unit, positive=self.unit is NumericUnit.QUOTE_PER_BASE)
        occurred, observed, available = (utc_time(value) for value in
                                        (self.occurred_at, self.observed_at, self.available_at))
        if not occurred <= observed <= available:
            raise ValueError("Feature occurrence, observation and availability are out of order")
        object.__setattr__(self, "occurred_at", occurred)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "available_at", available)
        _digest(self.evidence_sha256)

    def to_dict(self) -> dict:
        return {"feature": self.feature.value, "unit": self.unit.value, "value": self.value,
                "occurred_at": self.occurred_at, "observed_at": self.observed_at,
                "available_at": self.available_at, "status": self.status.value,
                "evidence_sha256": self.evidence_sha256}


@dataclass(frozen=True, slots=True)
class EvidenceFrame:
    schema_version: int
    scope: Scope
    venue: str
    base: str
    quote: str
    product: StrategyProduct
    dataset_sha256: str
    observations: tuple[FeatureObservation, ...]

    def __post_init__(self) -> None:
        _schema(self.schema_version)
        _scope(self.scope)
        _market(self.venue, self.base, self.quote, self.product)
        _digest(self.dataset_sha256)
        if (type(self.observations) is not tuple or len(self.observations) > len(Feature)
                or any(type(row) is not FeatureObservation for row in self.observations)):
            raise ValueError("Immutable bounded synthetic feature observations required")
        keys = tuple(row.feature.value for row in self.observations)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("Feature observations must be unique and sorted")

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": self.schema_version, "kind": "strategy_evidence_frame",
            "scope": _scope_wire(self.scope), "venue": self.venue, "base": self.base,
            "quote": self.quote, "product": self.product.value, "dataset_sha256": self.dataset_sha256,
            "observations": [row.to_dict() for row in self.observations],
        })


@dataclass(frozen=True, slots=True)
class StrategyEvaluation:
    strategy_sha256: str
    expected_strategy_sha256: str | None
    frame_sha256: str | None
    expected_frame_sha256: str | None
    decision_at: datetime
    holding_since: datetime | None
    status: StrategyStatus
    reasons: tuple[StrategyReason, ...]
    entry: bool | None
    invalidation: bool | None
    exit: bool | None

    @property
    def actionable(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "schema_version": 1, "kind": "synthetic_strategy_evaluation",
            "strategy_sha256": self.strategy_sha256,
            "expected_strategy_sha256": self.expected_strategy_sha256,
            "frame_sha256": self.frame_sha256,
            "expected_frame_sha256": self.expected_frame_sha256,
            "decision_at": self.decision_at, "holding_since": self.holding_since,
            "status": self.status.value, "reasons": [reason.value for reason in self.reasons],
            "entry": self.entry, "invalidation": self.invalidation, "exit": self.exit,
            "disposition": "research_only",
        })


def _evaluate(expression: Expression, values: dict[Feature, Decimal]) -> bool:
    if type(expression) is BooleanExpression:
        results = tuple(_evaluate(child, values) for child in expression.children)
        if expression.operator is BooleanOperator.ALL:
            return all(results)
        if expression.operator is BooleanOperator.ANY:
            return any(results)
        raise ValueError("Unsupported Boolean operator")
    left = (values[expression.left.feature] if type(expression.left) is FeatureRef
            else expression.left.value)
    right = (values[expression.right.feature] if type(expression.right) is FeatureRef
             else expression.right.value)
    if expression.operator is ComparisonOperator.LT:
        return left < right
    if expression.operator is ComparisonOperator.LTE:
        return left <= right
    if expression.operator is ComparisonOperator.GT:
        return left > right
    if expression.operator is ComparisonOperator.GTE:
        return left >= right
    if expression.operator is ComparisonOperator.EQ:
        return left == right
    if expression.operator is ComparisonOperator.NE:
        return left != right
    raise ValueError("Unsupported comparison operator")


def evaluate_strategy(spec: StrategySpec, frame: EvidenceFrame | None, *,
                      expected_spec_sha256: str | None, expected_frame_sha256: str | None,
                      decision_at: datetime, holding_since: datetime | None = None) -> StrategyEvaluation:
    """Return a synthetic research observation, not a signal with order authority.

    All declared features, including unused Boolean branches, must be present,
    known and available at the decision time. The caller must independently
    attest the current version, evidence and precommitment. No missing data is
    fabricated, and a computed hypothetical exit never effects an order.
    """
    if type(spec) is not StrategySpec or (frame is not None and type(frame) is not EvidenceFrame):
        raise TypeError("Validated strategy and typed synthetic evidence frame required")
    now = utc_time(decision_at)
    holding = utc_time(holding_since) if holding_since is not None else None
    if holding is not None and not spec.registered_at <= holding <= now:
        raise ValueError("Synthetic holding timestamp is outside the strategy decision history")
    for expected in (expected_spec_sha256, expected_frame_sha256):
        if expected is not None:
            _digest(expected)
    actual_spec = spec.sha256
    actual_frame = frame.sha256 if frame is not None else None
    reasons: list[StrategyReason] = []
    if (expected_spec_sha256 is None or not hmac.compare_digest(actual_spec, expected_spec_sha256)
            or (frame is not None and (expected_frame_sha256 is None
                or not hmac.compare_digest(actual_frame, expected_frame_sha256)))):
        reasons.append(StrategyReason.PIN_MISMATCH)
    if not spec.registered_at <= now < spec.expires_at:
        reasons.append(StrategyReason.SPEC_NOT_CURRENT)
    if frame is None:
        reasons.append(StrategyReason.MISSING_FRAME)
    else:
        if (frame.scope, frame.venue, frame.base, frame.quote, frame.product, frame.dataset_sha256) != (
                spec.scope, spec.venue, spec.base, spec.quote, spec.product, spec.dataset_sha256):
            reasons.append(StrategyReason.SCOPE_OR_DATASET_MISMATCH)
        requirements = {row.feature: row.max_age_seconds for row in spec.feature_requirements}
        observed = {row.feature: row for row in frame.observations}
        if set(requirements) != set(observed):
            reasons.append(StrategyReason.FEATURE_COVERAGE)
        for row in frame.observations:
            if row.status is not EvidenceStatus.VERIFIED_SYNTHETIC or row.value is None:
                reasons.append(StrategyReason.UNKNOWN_EVIDENCE)
            if row.available_at > now:
                reasons.append(StrategyReason.FUTURE_EVIDENCE)
            if (row.feature in requirements
                    and now - row.occurred_at > timedelta(seconds=requirements[row.feature])):
                reasons.append(StrategyReason.STALE_EVIDENCE)

    def receipt(status: StrategyStatus, entry: bool | None = None,
                invalidation: bool | None = None, exit_: bool | None = None) -> StrategyEvaluation:
        return StrategyEvaluation(actual_spec, expected_spec_sha256, actual_frame, expected_frame_sha256,
                                  now, holding, status, tuple(dict.fromkeys(reasons)),
                                  entry, invalidation, exit_)

    if reasons:
        return receipt(StrategyStatus.ABSTAIN)
    values = {row.feature: row.value for row in frame.observations}
    entry = _evaluate(spec.entry, values)
    invalidation = _evaluate(spec.invalidation, values)
    exit_ = _evaluate(spec.exit, values)
    if holding is not None:
        if invalidation:
            status = StrategyStatus.EXIT_INVALIDATION
        elif now - holding >= timedelta(seconds=spec.max_holding_seconds):
            status = StrategyStatus.EXIT_TIME_LIMIT
        elif exit_:
            status = StrategyStatus.EXIT_HYPOTHESIS
        else:
            status = StrategyStatus.HOLD_HYPOTHESIS
    elif invalidation:
        reasons.append(StrategyReason.INVALIDATED)
        status = StrategyStatus.ABSTAIN
    elif entry and exit_:
        reasons.append(StrategyReason.CONFLICTING_CONDITIONS)
        status = StrategyStatus.ABSTAIN
    elif entry:
        status = StrategyStatus.ENTRY_HYPOTHESIS
    else:
        status = StrategyStatus.NO_ENTRY
    return receipt(status, entry, invalidation, exit_)

"""Invented, nontrade maintenance and collateral stress examples.

This is an educational fixture with injected cash amounts, not a derivative
pricing, margin or liquidation engine. Tier cash requirements are stipulated
toy values; even known fixture metadata confers no market/account eligibility.
No price level, contract count, recommended leverage or execution is produced.
"""

from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time, validate_decimal


class InstrumentStressError(ValueError):
    """Exact matched fixture context or content pins are unavailable."""


class ContractKind(Enum):
    INVENTED_LINEAR = "invented-linear-unit"
    UNSUPPORTED_INVERSE = "unsupported-inverse"
    UNKNOWN = "unknown"


class Eligibility(Enum):
    FIXTURE_ONLY = "fixture-only"
    UNKNOWN = "unknown"
    DENIED = "denied"


class MarginMode(Enum):
    ISOLATED = "isolated-fixture"
    CROSS = "cross"
    UNKNOWN = "unknown"


class StressCategory(Enum):
    PREREQUISITE_DENIED = "prerequisite-denied"
    MAINTENANCE_BREACH = "toy-maintenance-breach"
    COLLATERAL_BREACH = "toy-collateral-breach"
    FULL_NOTIONAL_BREACH = "toy-full-notional-breach"
    BUFFER_BREACH = "toy-buffer-breach"
    BUFFER_RETAINED = "toy-buffer-retained"


class StressReason(Enum):
    CONTRACT_UNKNOWN = "unsupported-or-unknown-contract"
    TIER_UNKNOWN = "unsupported-or-unknown-tier"
    LEVERAGE_UNKNOWN = "unknown-or-inconsistent-leverage"
    ISOLATION_UNKNOWN = "isolated-fixture-not-established"
    ELIGIBILITY_UNKNOWN = "fixture-eligibility-not-established"
    COLLATERAL_UNKNOWN = "collateral-or-liability-unknown"
    COLLATERAL_SHORTFALL = "posted-margin-exceeds-haircutted-available-collateral"
    FULL_NOTIONAL_LIMIT = "full-notional-ceiling-exceeded"
    MAINTENANCE_BREACH = "stressed-equity-below-injected-maintenance"
    BUFFER_BREACH = "stressed-headroom-below-injected-buffer"


def _scope(value: Scope) -> None:
    if (type(value) is not Scope or value.environment is not Environment.HISTORICAL
            or not value.sleeve.startswith("fixture-")):
        raise ValueError("Explicit invented historical fixture scope required")


def _digest(value: str) -> None:
    if type(value) is not str or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ValueError("Explicit lowercase SHA-256 required")


def _amount(value: Decimal | None, *, positive: bool = False, optional: bool = False) -> None:
    if value is None and optional:
        return
    validate_decimal(value, positive=positive)


def _wire(value: object) -> object:
    if type(value) is Scope:
        return {"sleeve": value.sleeve, "environment": value.environment.value}
    if isinstance(value, Enum):
        return value.value
    if type(value) is Fraction:
        return [str(value.numerator), str(value.denominator)]
    if type(value) is tuple:
        return [_wire(item) for item in value]
    if type(value) is MarginTier:
        return {item.name: _wire(getattr(value, item.name)) for item in fields(value)}
    return value


def _content(kind: str, value: object) -> str:
    return canonical_hash({"kind": kind, "fields": {
        item.name: _wire(getattr(value, item.name)) for item in fields(value)}})


@dataclass(frozen=True, slots=True)
class MarginTier:
    """Invented inclusive full-notional upper bound and stipulated cash amount."""

    upper_notional_aud: Decimal
    maintenance_aud: Decimal

    def __post_init__(self) -> None:
        _amount(self.upper_notional_aud, positive=True)
        _amount(self.maintenance_aud, positive=True)
        if self.maintenance_aud > self.upper_notional_aud:
            raise ValueError("Invented maintenance exceeds tier ceiling")


@dataclass(frozen=True, slots=True)
class StressMetadata:
    scope: Scope
    contract_id: str
    kind: ContractKind
    eligibility: Eligibility
    margin_mode: MarginMode
    multiplier: Decimal | None
    max_fixture_leverage: Decimal | None
    tiers: tuple[MarginTier, ...]
    observed_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _scope(self.scope)
        if (type(self.contract_id) is not str or
                re.fullmatch(r"fixture-contract-[a-z0-9]{1,32}", self.contract_id) is None):
            raise ValueError("Only invented unrouteable contract IDs supported")
        for value, kind in ((self.kind, ContractKind), (self.eligibility, Eligibility),
                            (self.margin_mode, MarginMode)):
            if type(value) is not kind:
                raise TypeError("Explicit invented metadata enum required")
        _amount(self.multiplier, positive=True, optional=True)
        _amount(self.max_fixture_leverage, positive=True, optional=True)
        if (type(self.tiers) is not tuple or len(self.tiers) > 32
                or any(type(tier) is not MarginTier for tier in self.tiers)):
            raise ValueError("Bounded immutable invented tiers required")
        for prior, current in zip(self.tiers, self.tiers[1:]):
            if (current.upper_notional_aud <= prior.upper_notional_aud
                    or current.maintenance_aud < prior.maintenance_aud):
                raise ValueError("Invented tiers must be ordered with nondecreasing maintenance")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))
        _digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return _content("invented-instrument-stress-metadata-v1", self)


@dataclass(frozen=True, slots=True)
class StressScenario:
    """Pre-injected aggregate AUD amounts, never calculated from a position.

    Collateral includes the posted margin; these amounts are not additive.
    Liabilities are subtracted once before testing how much of the stipulated
    margin remains supported. Unknown cash evidence is explicitly represented.
    """

    scope: Scope
    metadata_sha256: str
    full_notional_aud: Decimal
    collateral_aud: Decimal | None
    haircut_pct: Decimal | None
    liabilities_aud: Decimal | None
    posted_margin_aud: Decimal
    mark_loss_aud: Decimal
    stress_cost_aud: Decimal
    required_headroom_aud: Decimal
    notional_ceiling_aud: Decimal
    declared_leverage: Decimal | None
    observed_at: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        _scope(self.scope)
        for pin in (self.metadata_sha256, self.evidence_sha256):
            _digest(pin)
        for value in (self.full_notional_aud, self.posted_margin_aud,
                      self.required_headroom_aud, self.notional_ceiling_aud):
            _amount(value, positive=True)
        for value in (self.mark_loss_aud, self.stress_cost_aud):
            _amount(value)
        for value in (self.collateral_aud, self.haircut_pct, self.liabilities_aud):
            _amount(value, optional=True)
        if self.haircut_pct is not None and self.haircut_pct > 100:
            raise ValueError("Invented haircut percentage cannot exceed 100")
        _amount(self.declared_leverage, positive=True, optional=True)
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))

    @property
    def sha256(self) -> str:
        return _content("invented-instrument-stress-scenario-v1", self)


@dataclass(frozen=True, slots=True)
class InstrumentStressReceipt:
    """Computed only from retained typed fixture input; never usable as admission."""

    metadata: StressMetadata
    scenario: StressScenario
    checked_at: datetime
    category: StressCategory = field(init=False)
    reasons: tuple[StressReason, ...] = field(init=False)
    available_collateral_aud: Fraction | None = field(init=False, default=None)
    stressed_equity_aud: Fraction | None = field(init=False, default=None)
    maintenance_aud: Fraction | None = field(init=False, default=None)
    maintenance_headroom_aud: Fraction | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        meta, s = self.metadata, self.scenario
        if type(meta) is not StressMetadata or type(s) is not StressScenario:
            raise TypeError("Exact typed invented metadata and scenario required")
        checked = utc_time(self.checked_at)
        object.__setattr__(self, "checked_at", checked)
        if (meta.scope != s.scope or meta.sha256 != s.metadata_sha256
                # The scenario metadata link intentionally repeats meta.sha256;
                # the independent source and content identities must not alias.
                or len({meta.sha256,s.sha256,meta.evidence_sha256,s.evidence_sha256}) != 4
                or not meta.observed_at <= s.observed_at <= checked
                or checked-meta.observed_at > timedelta(seconds=60)):
            raise InstrumentStressError("Fixture context, chronology or distinct evidence unavailable")

        reasons = []
        if meta.kind is not ContractKind.INVENTED_LINEAR or meta.multiplier != 1:
            reasons.append(StressReason.CONTRACT_UNKNOWN)
        if meta.eligibility is not Eligibility.FIXTURE_ONLY:
            reasons.append(StressReason.ELIGIBILITY_UNKNOWN)
        if meta.margin_mode is not MarginMode.ISOLATED:
            reasons.append(StressReason.ISOLATION_UNKNOWN)
        tier = next((tier for tier in meta.tiers if s.full_notional_aud <= tier.upper_notional_aud), None)
        if tier is None:
            reasons.append(StressReason.TIER_UNKNOWN)
        if (s.declared_leverage is None or meta.max_fixture_leverage is None
                or s.declared_leverage > meta.max_fixture_leverage
                or Fraction(s.declared_leverage)*Fraction(s.posted_margin_aud)
                   != Fraction(s.full_notional_aud)):
            reasons.append(StressReason.LEVERAGE_UNKNOWN)
        if s.collateral_aud is None or s.haircut_pct is None or s.liabilities_aud is None:
            reasons.append(StressReason.COLLATERAL_UNKNOWN)
        if reasons:
            category = StressCategory.PREREQUISITE_DENIED
        else:
            available = Fraction(s.collateral_aud)*(1-Fraction(s.haircut_pct)/100)-Fraction(s.liabilities_aud)
            supported_margin = min(Fraction(s.posted_margin_aud), max(Fraction(0), available))
            equity = supported_margin-Fraction(s.mark_loss_aud)-Fraction(s.stress_cost_aud)
            maintenance = Fraction(tier.maintenance_aud)
            headroom = equity-maintenance
            for name, value in (("available_collateral_aud", available), ("stressed_equity_aud", equity),
                                ("maintenance_aud", maintenance), ("maintenance_headroom_aud", headroom)):
                object.__setattr__(self, name, value)
            if available < Fraction(s.posted_margin_aud):
                reasons.append(StressReason.COLLATERAL_SHORTFALL)
            if s.full_notional_aud > s.notional_ceiling_aud:
                reasons.append(StressReason.FULL_NOTIONAL_LIMIT)
            if headroom < 0:
                reasons.append(StressReason.MAINTENANCE_BREACH)
            if headroom < Fraction(s.required_headroom_aud):
                reasons.append(StressReason.BUFFER_BREACH)
            if StressReason.MAINTENANCE_BREACH in reasons:
                category = StressCategory.MAINTENANCE_BREACH
            elif StressReason.COLLATERAL_SHORTFALL in reasons:
                category = StressCategory.COLLATERAL_BREACH
            elif StressReason.FULL_NOTIONAL_LIMIT in reasons:
                category = StressCategory.FULL_NOTIONAL_BREACH
            elif StressReason.BUFFER_BREACH in reasons:
                category = StressCategory.BUFFER_BREACH
            else:
                category = StressCategory.BUFFER_RETAINED
        object.__setattr__(self, "category", category)
        object.__setattr__(self, "reasons", tuple(reasons))

    @property
    def actionable(self) -> bool:
        return False

    @property
    def eligible_for_exposure(self) -> bool:
        return False

    @property
    def sha256(self) -> str:
        return canonical_hash({"kind": "invented-instrument-stress-receipt-v1",
                               "metadata_sha256": self.metadata.sha256,
                               "scenario_sha256": self.scenario.sha256,
                               "outputs": {item.name: _wire(getattr(self, item.name))
                                           for item in fields(self)
                                           if item.name not in ("metadata", "scenario")},
                               "actionable": False, "eligible_for_exposure": False})


def review_instrument_stress(metadata: StressMetadata, scenario: StressScenario, *,
                             expected_metadata_sha256: str, expected_scenario_sha256: str,
                             checked_at: datetime) -> InstrumentStressReceipt:
    if type(metadata) is not StressMetadata or type(scenario) is not StressScenario:
        raise TypeError("Exact typed invented metadata and scenario required")
    for actual, expected in ((metadata.sha256, expected_metadata_sha256),
                             (scenario.sha256, expected_scenario_sha256)):
        _digest(expected)
        if not hmac.compare_digest(actual, expected):
            raise InstrumentStressError("Independent fixture content pin mismatch")
    return InstrumentStressReceipt(metadata, scenario, checked_at)


def verify_instrument_stress(receipt: InstrumentStressReceipt, *, expected_receipt_sha256: str,
                             expected_metadata_sha256: str, expected_scenario_sha256: str) -> bool:
    if type(receipt) is not InstrumentStressReceipt:
        raise TypeError("Exact computed fixture receipt required")
    for expected in (expected_receipt_sha256, expected_metadata_sha256, expected_scenario_sha256):
        _digest(expected)
    if not all(hmac.compare_digest(actual, expected) for actual, expected in (
            (receipt.sha256, expected_receipt_sha256),
            (receipt.metadata.sha256, expected_metadata_sha256),
            (receipt.scenario.sha256, expected_scenario_sha256))):
        return False
    # Re-run the constructor's evidence role, chronology and arithmetic checks.
    # A detached receipt cannot substitute a rehashed output for computation.
    try:
        recomputed = InstrumentStressReceipt(receipt.metadata,receipt.scenario,receipt.checked_at)
    except (TypeError,ValueError):
        return False
    return receipt == recomputed and hmac.compare_digest(recomputed.sha256,expected_receipt_sha256)

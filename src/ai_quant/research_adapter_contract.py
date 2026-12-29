"""Synthetic normalized venue capability and spot instrument contracts (WP09).

This module defines offline, typed fixture contracts only. It does not import
CCXT, create an exchange client, perform a request or authorize an order.
Supported and unsupported venue operations must be declared explicitly; missing
or unknown metadata is denied rather than defaulted. In particular an absent
contract multiplier is a schema mismatch (F19), never an implicit value of one.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import re

from ai_quant.contracts import SpotInstrument, canonical_hash
from ai_quant.domain import exact_decimal, utc_time, validate_decimal


_FIXTURE_VENUE = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_SCHEMA_VERSION = 1
_SCALE = 8
_UNIT = 10**_SCALE
_MAX_BPS = 10_000
_UNSUPPORTED_PRODUCTS = frozenset(("future", "perpetual", "option", "swap"))
_CAPABILITY_FIELDS = frozenset(("schema_version", "venue", "operations"))
_INSTRUMENT_FIELDS = frozenset((
    "schema_version", "venue", "base", "quote", "product", "settlement",
    "multiplier", "inverse", "price_precision", "quantity_precision",
    "tick_size", "lot_size", "min_quantity", "max_quantity",
    "min_notional_aud", "maker_fee_bps", "taker_fee_bps",
))


class VenueOperation(Enum):
    LOAD_MARKETS = "load_markets"
    FETCH_TICKER = "fetch_ticker"
    FETCH_ORDER_BOOK = "fetch_order_book"
    FETCH_TRADES = "fetch_trades"
    FETCH_CANDLES = "fetch_candles"


class CapabilityFlag(Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"


class ProductKind(Enum):
    SPOT = "spot"


class Liquidity(Enum):
    MAKER = "maker"
    TAKER = "taker"


class AdapterReason(Enum):
    SUPPORTED = "supported"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    UNKNOWN_OPERATION = "unknown_operation"
    UNSUPPORTED_PRODUCT = "unsupported_product"
    UNKNOWN_PRODUCT = "unknown_product"
    SCHEMA_MISMATCH = "schema_mismatch"
    UNKNOWN_INSTRUMENT = "unknown_instrument"
    INSTRUMENT_REQUIRED = "instrument_required"
    INVALID_REQUEST = "invalid_request"
    VENUE_MISMATCH = "venue_mismatch"


class FixtureInstrumentStatus(Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


def _schema_version(value: object) -> None:
    if type(value) is not int or value != _SCHEMA_VERSION:
        raise ValueError("Unsupported synthetic fixture schema version")


def _fixture_venue(value: object) -> None:
    if type(value) is not str or _FIXTURE_VENUE.fullmatch(value) is None:
        raise ValueError("Only explicit synthetic fixture venue identifiers are accepted")


def _units(value: Decimal) -> int:
    """Convert a validated nonnegative fixed-point value to exact 10^-8 units."""
    validate_decimal(value)
    parts = value.as_tuple()
    coefficient = 0
    for digit in parts.digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10 ** (parts.exponent + _SCALE)


def _decimal_from_units(units: int) -> Decimal:
    return Decimal((0, tuple(int(digit) for digit in str(units)), -_SCALE))


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


@dataclass(frozen=True, slots=True)
class OperationFlag:
    operation: VenueOperation
    flag: CapabilityFlag

    def __post_init__(self) -> None:
        if type(self.operation) is not VenueOperation:
            raise TypeError("An explicit venue operation is required")
        if type(self.flag) is not CapabilityFlag:
            raise TypeError("An explicit capability flag is required")


@dataclass(frozen=True, slots=True)
class NormalizedVenueCapability:
    """Explicit complete map of supported and unsupported fixture operations."""

    venue: str
    flags: tuple[OperationFlag, ...]

    def __post_init__(self) -> None:
        _fixture_venue(self.venue)
        if type(self.flags) is not tuple:
            raise TypeError("Capability flags must be an explicit tuple")
        if any(type(item) is not OperationFlag for item in self.flags):
            raise TypeError("Capability flags must be typed OperationFlag values")
        operations = [item.operation for item in self.flags]
        if len(operations) != len(set(operations)) or set(operations) != set(VenueOperation):
            raise ValueError("Every venue operation requires exactly one explicit flag")

    def flag_for(self, operation: object) -> CapabilityFlag | None:
        if type(operation) is not VenueOperation:
            return None
        for item in self.flags:
            if item.operation is operation:
                return item.flag
        return None

    def supports(self, operation: object) -> bool:
        return self.flag_for(operation) is CapabilityFlag.SUPPORTED

    @classmethod
    def from_wire(cls, value: object) -> "NormalizedVenueCapability":
        if type(value) is not dict or set(value) != _CAPABILITY_FIELDS:
            raise ValueError("Capability fixture has missing or unexpected wire fields")
        _schema_version(value["schema_version"])
        venue = value["venue"]
        _fixture_venue(venue)
        operations = value["operations"]
        if type(operations) is not dict:
            raise TypeError("Capability operations must be an explicit object")
        expected = {operation.value: operation for operation in VenueOperation}
        if set(operations) != set(expected):
            raise ValueError("Capability must declare every operation with no unknown names")
        flags = []
        for operation in VenueOperation:
            flag_text = operations[operation.value]
            if type(flag_text) is not str:
                raise TypeError("Capability flags must be literal strings")
            try:
                flag = CapabilityFlag(flag_text)
            except ValueError as error:
                raise ValueError("Unknown capability flag") from error
            flags.append(OperationFlag(operation, flag))
        return cls(venue, tuple(flags))

    def to_wire(self) -> dict[str, object]:
        return {
            "schema_version": _SCHEMA_VERSION,
            "venue": self.venue,
            "operations": {item.operation.value: item.flag.value for item in self.flags},
        }


@dataclass(frozen=True, slots=True)
class ProductMetadata:
    """Explicit linear spot product metadata; no derivative defaults apply."""

    product: ProductKind
    settlement: str
    multiplier: Decimal
    inverse: bool

    def __post_init__(self) -> None:
        if type(self.product) is not ProductKind or self.product is not ProductKind.SPOT:
            raise ValueError("Only explicit spot product metadata is supported")
        if type(self.settlement) is not str or self.settlement != "AUD":
            raise ValueError("Only explicit AUD settlement is supported")
        validate_decimal(self.multiplier, positive=True)
        if self.multiplier != Decimal(1):
            raise ValueError("Spot product metadata requires an explicit multiplier of one")
        object.__setattr__(self, "multiplier", Decimal(1))
        if type(self.inverse) is not bool:
            raise TypeError("An explicit boolean inverse flag is required")
        if self.inverse:
            raise ValueError("Inverse products are unsupported by the spot contract")


@dataclass(frozen=True, slots=True)
class SpotFeeSchedule:
    """Exact whole-basis-point maker and taker fee assumptions."""

    maker_bps: int
    taker_bps: int

    def __post_init__(self) -> None:
        for value in (self.maker_bps, self.taker_bps):
            if type(value) is not int or not 0 <= value <= _MAX_BPS:
                raise ValueError("Fee must be a bounded whole basis-point integer")

    def bps(self, liquidity: Liquidity) -> int:
        if type(liquidity) is not Liquidity:
            raise TypeError("An explicit maker or taker liquidity flag is required")
        if liquidity is Liquidity.MAKER:
            return self.maker_bps
        return self.taker_bps

    def fee_aud(self, notional_aud: Decimal, liquidity: Liquidity) -> Decimal:
        """Exact fee rounded upward to eight decimal places, never binary float."""
        if type(liquidity) is not Liquidity:
            raise TypeError("An explicit maker or taker liquidity flag is required")
        validate_decimal(notional_aud, positive=True)
        units = _units(notional_aud)
        fee_units = (units * self.bps(liquidity) + _MAX_BPS - 1) // _MAX_BPS
        return _decimal_from_units(fee_units)


@dataclass(frozen=True, slots=True)
class NormalizedSpotInstrument:
    """Exact AUD spot lattice, fee and product metadata for a fixture venue."""

    venue: str
    base: str
    quote: str
    product: ProductMetadata
    price_precision: int
    quantity_precision: int
    tick_size: Decimal
    lot_size: Decimal
    min_quantity: Decimal
    max_quantity: Decimal
    min_notional_aud: Decimal
    fees: SpotFeeSchedule

    def __post_init__(self) -> None:
        _fixture_venue(self.venue)
        if type(self.product) is not ProductMetadata:
            raise TypeError("Explicit product metadata is required")
        if type(self.fees) is not SpotFeeSchedule:
            raise TypeError("Explicit spot fee metadata is required")
        self._lattice()

    def _lattice(self) -> SpotInstrument:
        return SpotInstrument(
            self.venue, self.base, self.quote, self.price_precision,
            self.quantity_precision, self.tick_size, self.lot_size,
            self.min_quantity, self.max_quantity, self.min_notional_aud,
        )

    @property
    def symbol(self) -> str:
        return f"{self.base}/{self.quote}"

    def validate_price_quantity(self, price_aud: Decimal, quantity: Decimal) -> None:
        self._lattice().validate_price_quantity(price_aud, quantity)

    def to_wire(self) -> dict[str, object]:
        return {
            "schema_version": _SCHEMA_VERSION,
            "venue": self.venue,
            "base": self.base,
            "quote": self.quote,
            "product": self.product.product.value,
            "settlement": self.product.settlement,
            "multiplier": _decimal_text(self.product.multiplier),
            "inverse": self.product.inverse,
            "price_precision": self.price_precision,
            "quantity_precision": self.quantity_precision,
            "tick_size": _decimal_text(self.tick_size),
            "lot_size": _decimal_text(self.lot_size),
            "min_quantity": _decimal_text(self.min_quantity),
            "max_quantity": _decimal_text(self.max_quantity),
            "min_notional_aud": _decimal_text(self.min_notional_aud),
            "maker_fee_bps": self.fees.maker_bps,
            "taker_fee_bps": self.fees.taker_bps,
        }


@dataclass(frozen=True, slots=True)
class DisabledInstrument:
    """An explicitly rejected instrument fixture that requires recertification."""

    venue: str
    base: str | None
    quote: str | None
    reason: AdapterReason

    def __post_init__(self) -> None:
        _fixture_venue(self.venue)
        if type(self.reason) is not AdapterReason:
            raise TypeError("A typed adapter rejection reason is required")
        if self.reason is AdapterReason.SUPPORTED:
            raise ValueError("A disabled instrument cannot carry a supported reason")
        if (self.base is None) != (self.quote is None):
            raise ValueError("Disabled instrument identity requires both base and quote or neither")
        for value in (self.base, self.quote):
            if value is not None and (type(value) is not str or not value):
                raise TypeError("Disabled instrument base and quote must be nonempty strings")

    @property
    def symbol(self) -> str | None:
        if self.base is None or self.quote is None:
            return None
        return f"{self.base}/{self.quote}"


@dataclass(frozen=True, slots=True)
class InstrumentParseResult:
    """Typed fixture parse outcome; malformed data disables rather than defaults."""

    status: FixtureInstrumentStatus
    reason: AdapterReason
    instrument: NormalizedSpotInstrument | None

    def __post_init__(self) -> None:
        if type(self.status) is not FixtureInstrumentStatus:
            raise TypeError("A typed instrument fixture status is required")
        if type(self.reason) is not AdapterReason:
            raise TypeError("A typed adapter reason is required")
        if self.instrument is not None and type(self.instrument) is not NormalizedSpotInstrument:
            raise TypeError("A normalized spot instrument is required")
        if self.status is FixtureInstrumentStatus.ENABLED:
            if self.instrument is None or self.reason is not AdapterReason.SUPPORTED:
                raise ValueError("Enabled fixtures require an instrument and supported reason")
        elif self.instrument is not None or self.reason is AdapterReason.SUPPORTED:
            raise ValueError("Disabled fixtures cannot contain an instrument or supported reason")

    @property
    def accepted(self) -> bool:
        return self.status is FixtureInstrumentStatus.ENABLED


def _disabled(reason: AdapterReason) -> InstrumentParseResult:
    return InstrumentParseResult(FixtureInstrumentStatus.DISABLED, reason, None)


def _wire_decimal(value: object) -> Decimal:
    if type(value) is not str:
        raise TypeError("Exact decimal fixture metadata must be a string")
    return validate_decimal(exact_decimal(value), positive=True)


def parse_instrument_fixture(value: object) -> InstrumentParseResult:
    """Parse one strict synthetic instrument fixture without implicit defaults.

    A missing or mistyped field (including multiplier) is a schema mismatch and
    disables the instrument. Unknown product names and extra fields are denied.
    """
    if type(value) is not dict or set(value) != _INSTRUMENT_FIELDS:
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    try:
        _schema_version(value["schema_version"])
        for field in ("venue", "base", "quote"):
            if type(value[field]) is not str:
                raise TypeError("Fixture identity fields must be strings")
        _fixture_venue(value["venue"])
    except (ValueError, TypeError):
        return _disabled(AdapterReason.SCHEMA_MISMATCH)

    product = value["product"]
    if type(product) is not str:
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    if product in _UNSUPPORTED_PRODUCTS:
        return _disabled(AdapterReason.UNSUPPORTED_PRODUCT)
    if product != ProductKind.SPOT.value:
        return _disabled(AdapterReason.UNKNOWN_PRODUCT)

    settlement = value["settlement"]
    if type(settlement) is not str:
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    if settlement != "AUD":
        return _disabled(AdapterReason.UNSUPPORTED_PRODUCT)

    inverse = value["inverse"]
    if type(inverse) is not bool:
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    if inverse:
        return _disabled(AdapterReason.UNSUPPORTED_PRODUCT)

    multiplier_text = value["multiplier"]
    if type(multiplier_text) is not str:
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    try:
        multiplier = validate_decimal(exact_decimal(multiplier_text), positive=True)
    except (ValueError, TypeError):
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    if multiplier != Decimal(1):
        return _disabled(AdapterReason.UNSUPPORTED_PRODUCT)

    for field in ("price_precision", "quantity_precision", "maker_fee_bps", "taker_fee_bps"):
        if type(value[field]) is not int:
            return _disabled(AdapterReason.SCHEMA_MISMATCH)
    try:
        instrument = NormalizedSpotInstrument(
            value["venue"], value["base"], value["quote"],
            ProductMetadata(ProductKind.SPOT, settlement, multiplier, inverse),
            value["price_precision"], value["quantity_precision"],
            _wire_decimal(value["tick_size"]), _wire_decimal(value["lot_size"]),
            _wire_decimal(value["min_quantity"]), _wire_decimal(value["max_quantity"]),
            _wire_decimal(value["min_notional_aud"]),
            SpotFeeSchedule(value["maker_fee_bps"], value["taker_fee_bps"]),
        )
    except (ValueError, TypeError):
        return _disabled(AdapterReason.SCHEMA_MISMATCH)
    return InstrumentParseResult(FixtureInstrumentStatus.ENABLED, AdapterReason.SUPPORTED,
                                 instrument)


@dataclass(frozen=True, slots=True)
class OperationDecision:
    """Explicit allow/deny result for one normalized fixture operation."""

    allowed: bool
    reason: AdapterReason
    venue: str
    operation: VenueOperation | None
    symbol: str | None

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool:
            raise TypeError("Operation allowance must be boolean")
        if type(self.reason) is not AdapterReason:
            raise TypeError("A typed adapter reason is required")
        _fixture_venue(self.venue)
        if self.operation is not None and type(self.operation) is not VenueOperation:
            raise TypeError("A typed venue operation is required")
        if self.symbol is not None and type(self.symbol) is not str:
            raise TypeError("Instrument symbol must be a string when present")
        if self.allowed != (self.reason is AdapterReason.SUPPORTED):
            raise ValueError("Operation decision and reason disagree")
        if self.allowed and self.operation is None:
            raise ValueError("An allowed decision requires a declared operation")


@dataclass(frozen=True, slots=True)
class NormalizedVenueAdapterContract:
    """One synthetic venue's explicit capability and instrument operation map."""

    capability: NormalizedVenueCapability
    instruments: tuple[NormalizedSpotInstrument, ...]
    disabled: tuple[DisabledInstrument, ...]

    def __post_init__(self) -> None:
        if type(self.capability) is not NormalizedVenueCapability:
            raise TypeError("An explicit venue capability contract is required")
        if type(self.instruments) is not tuple:
            raise TypeError("Enabled instruments must be an explicit tuple")
        if any(type(item) is not NormalizedSpotInstrument for item in self.instruments):
            raise TypeError("Enabled instruments must be normalized spot instruments")
        if type(self.disabled) is not tuple:
            raise TypeError("Disabled instruments must be an explicit tuple")
        if any(type(item) is not DisabledInstrument for item in self.disabled):
            raise TypeError("Disabled instruments must be typed rejection records")
        symbols = set()
        for instrument in self.instruments:
            if instrument.venue != self.capability.venue:
                raise ValueError("Enabled instrument venue differs from capability fixture")
            if instrument.symbol in symbols:
                raise ValueError("Duplicate enabled instrument fixture")
            symbols.add(instrument.symbol)
        disabled_symbols = set()
        for item in self.disabled:
            if item.venue != self.capability.venue:
                raise ValueError("Disabled instrument venue differs from capability fixture")
            if item.symbol is None:
                continue
            if item.symbol in disabled_symbols or item.symbol in symbols:
                raise ValueError("Duplicate or conflicting disabled instrument fixture")
            disabled_symbols.add(item.symbol)

    @classmethod
    def from_wire(cls, capability_wire: object,
                  instrument_wires: object) -> "NormalizedVenueAdapterContract":
        """Build a contract from strict golden fixtures, disabling bad metadata."""
        capability = NormalizedVenueCapability.from_wire(capability_wire)
        if type(instrument_wires) not in (list, tuple):
            raise TypeError("Instrument fixtures must be supplied as a list or tuple")
        enabled = []
        disabled = []
        for raw in instrument_wires:
            parsed = parse_instrument_fixture(raw)
            if parsed.accepted:
                instrument = parsed.instrument
                if instrument.venue != capability.venue:
                    disabled.append(DisabledInstrument(
                        capability.venue, instrument.base, instrument.quote,
                        AdapterReason.VENUE_MISMATCH))
                else:
                    enabled.append(instrument)
                continue
            base = quote = None
            if type(raw) is dict:
                candidate_base = raw.get("base")
                candidate_quote = raw.get("quote")
                if (type(candidate_base) is str and candidate_base
                        and type(candidate_quote) is str and candidate_quote):
                    base, quote = candidate_base, candidate_quote
            disabled.append(DisabledInstrument(capability.venue, base, quote, parsed.reason))
        return cls(capability, tuple(enabled), tuple(disabled))

    def instrument(self, symbol: object) -> NormalizedSpotInstrument | None:
        if type(symbol) is not str:
            return None
        for instrument in self.instruments:
            if instrument.symbol == symbol:
                return instrument
        return None

    def admit(self, operation: object, symbol: object = None) -> OperationDecision:
        """Deny unknown, unsupported, missing and disabled fixture operations."""
        venue = self.capability.venue
        decision_symbol = symbol if type(symbol) is str else None
        if type(operation) is not VenueOperation:
            return OperationDecision(False, AdapterReason.UNKNOWN_OPERATION, venue, None, None)
        if self.capability.flag_for(operation) is not CapabilityFlag.SUPPORTED:
            return OperationDecision(False, AdapterReason.UNSUPPORTED_OPERATION, venue,
                                     operation, decision_symbol)
        if operation is VenueOperation.LOAD_MARKETS:
            if symbol is not None:
                return OperationDecision(False, AdapterReason.INVALID_REQUEST, venue,
                                         operation, decision_symbol)
            return OperationDecision(True, AdapterReason.SUPPORTED, venue, operation, None)
        if symbol is None:
            return OperationDecision(False, AdapterReason.INSTRUMENT_REQUIRED, venue,
                                     operation, None)
        if type(symbol) is not str or not symbol:
            return OperationDecision(False, AdapterReason.INVALID_REQUEST, venue,
                                     operation, decision_symbol)
        for item in self.disabled:
            if item.symbol == symbol:
                return OperationDecision(False, item.reason, venue, operation, symbol)
        if self.instrument(symbol) is None:
            return OperationDecision(False, AdapterReason.UNKNOWN_INSTRUMENT, venue,
                                     operation, symbol)
        return OperationDecision(True, AdapterReason.SUPPORTED, venue, operation, symbol)


class RevisionReason(Enum):
    CURRENT = "current-fixture"
    PIN_MISMATCH = "pin-mismatch"
    SCOPE_MISMATCH = "scope-mismatch"
    FUTURE = "future"
    STALE = "stale"
    CHANGED = "revision-changed"
    INVALID_LATTICE = "invalid-lattice"


def _revision_digest(value: object) -> None:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Exact metadata evidence digest required")


@dataclass(frozen=True, slots=True)
class FixtureInstrumentRevision:
    """Short-lived immutable observation of synthetic spot metadata."""

    version: int
    instrument: NormalizedSpotInstrument
    observed_at: datetime
    valid_until: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.version) is not int or not 1 <= self.version <= 2**63 - 1:
            raise ValueError("Bounded instrument revision required")
        if type(self.instrument) is not NormalizedSpotInstrument:
            raise TypeError("Normalized fixture instrument required")
        observed = utc_time(self.observed_at)
        expiry = utc_time(self.valid_until)
        if not timedelta(0) < expiry - observed <= timedelta(seconds=60):
            raise ValueError("Fixture metadata requires a bounded freshness window")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "valid_until", expiry)
        _revision_digest(self.evidence_sha256)

    @property
    def sha256(self) -> str:
        return canonical_hash({
            "kind": "synthetic-instrument-revision",
            "schema_version": 1,
            "version": self.version,
            "instrument": self.instrument.to_wire(),
            "observed_at": self.observed_at,
            "valid_until": self.valid_until,
            "evidence_sha256": self.evidence_sha256,
        })


@dataclass(frozen=True, slots=True)
class FixtureRevisionDecision:
    reason: RevisionReason
    revision_sha256: str
    proposal_revision_sha256: str
    expected_current_sha256: str
    request_sha256: str | None

    def __post_init__(self) -> None:
        if type(self.reason) is not RevisionReason:
            raise TypeError("Typed revision reason required")
        _revision_digest(self.revision_sha256)
        _revision_digest(self.proposal_revision_sha256)
        _revision_digest(self.expected_current_sha256)
        if self.request_sha256 is not None:
            _revision_digest(self.request_sha256)
        if (self.reason is RevisionReason.CURRENT
                and (self.request_sha256 is None
                     or self.revision_sha256 != self.expected_current_sha256
                     or self.revision_sha256 != self.proposal_revision_sha256)):
            raise ValueError("Compatible revision decision requires exact request and pins")

    @property
    def research_compatible(self) -> bool:
        return self.reason is RevisionReason.CURRENT

    @property
    def actionable(self) -> bool:
        return False


def check_instrument_revision(
    revision: FixtureInstrumentRevision, *,
    expected_current_digest: str, proposal_revision_digest: str,
    venue: str, symbol: str, price_aud: Decimal, quantity: Decimal,
    now: datetime,
) -> FixtureRevisionDecision:
    """Recheck an unchanged, independently pinned synthetic metadata proposal.

    The caller supplies the independent current observation pin. This fixture
    cannot authenticate venue metadata, provide approval or authorize an order.
    A material revision always requires fresh research evidence, even if a
    previously proposed quantity remains on the new lattice.
    """
    if type(revision) is not FixtureInstrumentRevision:
        raise TypeError("Typed instrument revision required")
    _revision_digest(expected_current_digest)
    _revision_digest(proposal_revision_digest)
    now = utc_time(now)
    current = revision.sha256
    instrument = revision.instrument
    request_digest = None
    scope_matches = (type(venue) is str and type(symbol) is str
                     and venue == instrument.venue and symbol == instrument.symbol)
    if scope_matches:
        try:
            validate_decimal(price_aud, positive=True)
            validate_decimal(quantity, positive=True)
        except (TypeError, ValueError):
            pass
        else:
            request_digest = canonical_hash({
                "kind": "synthetic-instrument-revision-request",
                "schema_version": 1,
                "venue": venue, "symbol": symbol, "price_aud": price_aud,
                "quantity": quantity, "checked_at": now,
                "expected_current_sha256": expected_current_digest,
                "proposal_revision_sha256": proposal_revision_digest,
            })
    if current != expected_current_digest:
        reason = RevisionReason.PIN_MISMATCH
    elif not scope_matches:
        reason = RevisionReason.SCOPE_MISMATCH
    elif now < revision.observed_at:
        reason = RevisionReason.FUTURE
    elif now >= revision.valid_until:
        reason = RevisionReason.STALE
    elif current != proposal_revision_digest:
        reason = RevisionReason.CHANGED
    else:
        try:
            instrument.validate_price_quantity(price_aud, quantity)
        except (TypeError, ValueError):
            reason = RevisionReason.INVALID_LATTICE
        else:
            reason = RevisionReason.CURRENT
    return FixtureRevisionDecision(reason, current, proposal_revision_digest,
                                   expected_current_digest, request_digest)

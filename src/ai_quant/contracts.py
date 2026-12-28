"""Version-one offline contracts and canonical wire representation.

Financial decimals are encoded as nonnegative, bounded fixed-point strings
with fractional scale preserved. Payload strings are opaque: a typed
consumer must validate the fields it interprets as financial values.
Hashes attest to content equality, not origin, uniqueness or authorization.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import re
from uuid import UUID

from ai_quant.domain import Environment, Scope, exact_decimal, utc_time, validate_decimal


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_ASSET = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_SEQUENCE = 2**63 - 1
_SCALE = 8
_UNIT_FACTOR = 10**_SCALE


def _timestamp(value: datetime) -> str:
    return utc_time(value).replace(tzinfo=timezone.utc, fold=0).isoformat(
        timespec="microseconds").replace("+00:00", "Z")


def _read_timestamp(value: str) -> datetime:
    if type(value) is not str:
        raise TypeError("Timestamp must be a canonical UTC string")
    parsed = datetime.fromisoformat(value)
    if _timestamp(parsed) != value:
        raise ValueError("Timestamp must have canonical UTC microsecond format")
    return parsed


def _decimal_string(value: Decimal) -> str:
    validate_decimal(value)
    return format(value, "f")


def _wire_value(value: object, ancestors: set[int], depth: int = 0) -> object:
    if depth > 64:
        raise ValueError("Canonical payload nesting exceeds the supported depth")
    kind = type(value)
    if value is None or kind in (str, bool):
        return value
    if kind is int:
        if not -2**63 <= value <= _MAX_SEQUENCE:
            raise ValueError("Integer outside the signed 64-bit range")
        return value
    if kind is Decimal:
        return _decimal_string(value)
    if kind is datetime:
        return _timestamp(value)
    if kind not in (dict, list, tuple):
        raise TypeError("Unsupported canonical payload value")
    if id(value) in ancestors:
        raise ValueError("Cyclic canonical payload")
    ancestors.add(id(value))
    try:
        if kind is dict:
            if any(type(key) is not str for key in value):
                raise TypeError("Canonical object keys must be strings")
            return {key: _wire_value(item, ancestors, depth + 1)
                    for key, item in value.items()}
        return [_wire_value(item, ancestors, depth + 1) for item in value]
    finally:
        ancestors.remove(id(value))


def canonical_json(value: object) -> bytes:
    """Return compact, sorted, UTF-8 JSON with exact decimal and UTC encodings.

    This is the project's v1 wire format, not a general JSON canonicalization
    standard. Floats, custom serializers and implicit object coercion are rejected.
    """
    return json.dumps(_wire_value(value, set()), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_hash(value: object) -> str:
    """Return lowercase SHA-256 of the canonical JSON bytes."""
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _require_fields(value: dict, fields: set[str]) -> None:
    if (type(value) is not dict or any(type(key) is not str for key in value)
            or set(value) != fields):
        raise ValueError("Missing or unexpected wire fields")


def _version(value: int) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported schema version")


def _identity(value: str) -> None:
    if type(value) is not str:
        raise TypeError("Identity must be a canonical UUID string")
    if len(value) != 36:
        raise ValueError("Identity must be a canonical UUID string")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Identity must be a non-nil canonical UUID string")


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """Immutable scoped event metadata; the payload is stored separately.

    A source sequence is scoped to its originating stream; its monotonicity
    and identity uniqueness require persistent consumer-side checks.
    """

    schema_version: int
    event_id: str
    scope: Scope
    occurred_at: datetime
    observed_at: datetime
    source_seq: int
    correlation_id: str
    payload_hash: str

    def __post_init__(self) -> None:
        _version(self.schema_version)
        _identity(self.event_id)
        _identity(self.correlation_id)
        if type(self.scope) is not Scope:
            raise TypeError("An explicit event scope is required")
        for field in ("occurred_at", "observed_at"):
            # Retain immutable UTC tzinfo rather than caller-supplied tzinfo.
            value = utc_time(getattr(self, field))
            object.__setattr__(self, field, value.replace(tzinfo=timezone.utc, fold=0))
        if self.observed_at < self.occurred_at:
            raise ValueError("Observation cannot precede event occurrence")
        if type(self.source_seq) is not int or not 0 <= self.source_seq <= _MAX_SEQUENCE:
            raise ValueError("Source sequence must be a nonnegative signed 64-bit integer")
        if type(self.payload_hash) is not str or _SHA256.fullmatch(self.payload_hash) is None:
            raise ValueError("Payload hash must be lowercase SHA-256 hexadecimal")

    @classmethod
    def from_payload(cls, payload: object, *, schema_version: int, event_id: str,
                     scope: Scope, occurred_at: datetime, observed_at: datetime,
                     source_seq: int, correlation_id: str) -> "EventEnvelope":
        return cls(schema_version, event_id, scope, occurred_at, observed_at,
                   source_seq, correlation_id, canonical_hash(payload))

    def verify_payload(self, payload: object) -> bool:
        return hmac.compare_digest(self.payload_hash, canonical_hash(payload))

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "scope": {"sleeve": self.scope.sleeve, "environment": self.scope.environment.value},
            "occurred_at": _timestamp(self.occurred_at),
            "observed_at": _timestamp(self.observed_at),
            "source_seq": self.source_seq,
            "correlation_id": self.correlation_id,
            "payload_hash": self.payload_hash,
        }

    @classmethod
    def from_dict(cls, value: dict) -> "EventEnvelope":
        _require_fields(value, {"schema_version", "event_id", "scope", "occurred_at",
                                "observed_at", "source_seq", "correlation_id", "payload_hash"})
        scope = value["scope"]
        _require_fields(scope, {"sleeve", "environment"})
        if type(scope["environment"]) is not str:
            raise TypeError("Environment wire value must be a string")
        return cls(value["schema_version"], value["event_id"],
                   Scope(scope["sleeve"], Environment(scope["environment"])),
                   _read_timestamp(value["occurred_at"]), _read_timestamp(value["observed_at"]),
                   value["source_seq"], value["correlation_id"], value["payload_hash"])


def _units(value: Decimal) -> int:
    """Represent a bounded decimal as exact 10^-8 units without context rounding."""
    validate_decimal(value)
    parts = value.as_tuple()
    coefficient = 0
    for digit in parts.digits:
        coefficient = coefficient * 10 + digit
    return coefficient * 10**(parts.exponent + _SCALE)


def _precision(value: int) -> None:
    if type(value) is not int or not 0 <= value <= _SCALE:
        raise ValueError("Precision must be an integer between zero and eight")


@dataclass(frozen=True, slots=True)
class SpotInstrument:
    """Linear AUD-quoted spot metadata, not a venue eligibility certificate.

    Quantity is expressed in base asset units, price in AUD per base unit,
    and minimum notional in AUD. No leverage or contract multiplier applies.
    """

    venue: str
    base: str
    quote: str
    price_precision: int
    quantity_precision: int
    tick_size: Decimal
    lot_size: Decimal
    min_quantity: Decimal
    max_quantity: Decimal
    min_notional_aud: Decimal

    def __post_init__(self) -> None:
        if type(self.venue) is not str or _IDENTIFIER.fullmatch(self.venue) is None:
            raise ValueError("Invalid venue identifier")
        if type(self.base) is not str or _ASSET.fullmatch(self.base) is None:
            raise ValueError("Invalid base asset")
        if type(self.quote) is not str or self.quote != "AUD" or self.base == self.quote:
            raise ValueError("Only distinct base assets quoted in AUD are supported")
        _precision(self.price_precision)
        _precision(self.quantity_precision)
        for value in (self.tick_size, self.lot_size, self.min_quantity,
                      self.max_quantity, self.min_notional_aud):
            validate_decimal(value, positive=True)
        if _units(self.tick_size) % 10**(_SCALE - self.price_precision):
            raise ValueError("Tick is incompatible with price precision")
        lot = _units(self.lot_size)
        if lot % 10**(_SCALE - self.quantity_precision):
            raise ValueError("Lot is incompatible with quantity precision")
        if _units(self.min_quantity) % lot or _units(self.max_quantity) % lot:
            raise ValueError("Quantity limits must align to the lot")
        if self.max_quantity < self.min_quantity:
            raise ValueError("Maximum quantity cannot be below minimum")

    @property
    def symbol(self) -> str:
        return f"{self.base}/{self.quote}"

    def validate_fill_price_quantity(self, price_aud: Decimal, quantity: Decimal) -> None:
        """Synthetic fill lattice; individual partial fills may be below order minimums."""
        validate_decimal(price_aud, positive=True)
        validate_decimal(quantity, positive=True)
        if _units(price_aud) % _units(self.tick_size):
            raise ValueError("Price is not aligned to the tick")
        if _units(quantity) % _units(self.lot_size):
            raise ValueError("Quantity is not aligned to the lot")
        if quantity > self.max_quantity:
            raise ValueError("Fill quantity exceeds instrument bounds")

    def validate_price_quantity(self, price_aud: Decimal, quantity: Decimal) -> None:
        """Reject values outside the exact spot lattice and minimum notional."""
        self.validate_fill_price_quantity(price_aud, quantity)
        price_units, quantity_units = _units(price_aud), _units(quantity)
        if not self.min_quantity <= quantity <= self.max_quantity:
            raise ValueError("Quantity is outside the instrument bounds")
        if price_units * quantity_units < _units(self.min_notional_aud) * _UNIT_FACTOR:
            raise ValueError("Notional is below the instrument minimum")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "venue": self.venue, "base": self.base, "quote": self.quote,
            "product": "spot", "settlement": "AUD", "multiplier": "1", "inverse": False,
            "price_precision": self.price_precision, "quantity_precision": self.quantity_precision,
            "tick_size": _decimal_string(self.tick_size),
            "lot_size": _decimal_string(self.lot_size),
            "min_quantity": _decimal_string(self.min_quantity),
            "max_quantity": _decimal_string(self.max_quantity),
            "min_notional_aud": _decimal_string(self.min_notional_aud),
        }

    @classmethod
    def from_dict(cls, value: dict) -> "SpotInstrument":
        _require_fields(value, {"schema_version", "venue", "base", "quote", "product",
                                "settlement", "multiplier", "inverse", "price_precision",
                                "quantity_precision", "tick_size", "lot_size",
                                "min_quantity", "max_quantity", "min_notional_aud"})
        _version(value["schema_version"])
        constants = {"product": "spot", "settlement": "AUD", "multiplier": "1"}
        if (any(type(value[key]) is not str or value[key] != expected
                for key, expected in constants.items()) or value["inverse"] is not False):
            raise ValueError("Only linear AUD spot metadata is supported")
        return cls(value["venue"], value["base"], value["quote"],
                   value["price_precision"], value["quantity_precision"],
                   *(exact_decimal(value[field]) for field in (
                       "tick_size", "lot_size", "min_quantity", "max_quantity",
                       "min_notional_aud")))

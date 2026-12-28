"""Canonical bounded persistence codec for synthetic recovery control events.

A flat versioned JSON object binds all fields with an embedded SHA-256
content digest. Inner paper wire bytes are represented as their exact
canonical UTF-8 string and separately hashed. The codec verifies syntax,
identity binding and terminal receipt arithmetic, not authenticity,
journal ordering or whether a terminal receipt actually matches replay.
Those latter semantics remain the responsibility of paper_recovery.
"""

from datetime import datetime
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json
import re
from uuid import UUID

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, exact_decimal, utc_time, validate_decimal
from ai_quant.event_wire import MAX_WIRE_BYTES, parse_event_wire
from ai_quant.paper_event_replay import SettlementReceipt
from ai_quant.paper_lifecycle import OrderStatus
from ai_quant.paper_recovery import RecoveryEvent, RecoveryKind

MAX_RECOVERY_WIRE_BYTES = 12288
MAX_RECOVERY_WIRE_DEPTH = 3
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CASH = re.compile(r"(?:0|[1-9][0-9]{0,24})(?:\.[0-9]{1,16})?")
_MAX_CASH = Decimal("1000000000001000000000000")
_CONTEXT = Context(prec=80, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                   capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
_FIELDS = {
    "schema_version", "event_id", "scope", "order_id", "intent_digest", "sequence",
    "observed_at", "kind", "wire_record", "wire_digest", "terminal_proof", "event_hash",
}
_PROOF_FIELDS = {
    "order_id", "scope", "status", "terminal_status", "settlement_event_id", "replay_hash",
    "reservation_aud", "spend_aud", "fee_aud", "spent_aud", "releasable_aud",
}


def _bounded_text(raw: bytes) -> str:
    if type(raw) is not bytes:
        raise TypeError("Recovery wire records require immutable bytes")
    if not 0 < len(raw) <= MAX_RECOVERY_WIRE_BYTES:
        raise ValueError("Recovery wire record size exceeds supported bounds")
    text = raw.decode("utf-8", errors="strict")
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_RECOVERY_WIRE_DEPTH:
                raise ValueError("Recovery wire record depth exceeds supported bounds")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced recovery wire record")
    if depth or quoted:
        raise ValueError("Incomplete recovery wire record")
    return text


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate recovery JSON key")
        result[key] = value
    return result


def _integer(value: str) -> int:
    if len(value) > 20:
        raise ValueError("Recovery integer exceeds signed 64-bit bounds")
    parsed = int(value)
    if not -(2**63) <= parsed <= 2**63 - 1:
        raise ValueError("Recovery integer exceeds signed 64-bit bounds")
    return parsed


def _reject_number(value: str) -> None:
    raise ValueError("Floating point and nonfinite JSON numbers are prohibited")


def _fields(value: object, expected: set[str]) -> None:
    if type(value) is not dict or set(value) != expected:
        raise ValueError("Missing or unexpected recovery wire fields")


def _string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("Explicit recovery wire string required")
    return value


def _hash(value: object) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Canonical SHA-256 digest required")
    return value


def _uuid(value: object) -> str:
    value = _string(value)
    if len(value) != 36:
        raise ValueError("Canonical non-nil recovery UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Canonical non-nil recovery UUID required")
    return value


def _scope_body(scope: Scope) -> dict[str, str]:
    if type(scope) is not Scope or scope.environment is not Environment.PAPER:
        raise ValueError("Only explicit paper recovery scope is supported")
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _read_scope(value: object) -> Scope:
    _fields(value, {"sleeve", "environment"})
    scope = Scope(_string(value["sleeve"]), Environment(_string(value["environment"])))
    _scope_body(scope)
    return scope


def _timestamp(value: object) -> datetime:
    value = _string(value)
    parsed = utc_time(datetime.fromisoformat(value))
    if json.loads(canonical_json(parsed)) != value:
        raise ValueError("Canonical UTC microsecond timestamp required")
    return parsed


def _cash(value: Decimal) -> Decimal:
    if type(value) is not Decimal:
        raise TypeError("Recovery cash values require Decimal")
    if (not value.is_finite() or value.is_signed() or value > _MAX_CASH
            or not -16 <= value.as_tuple().exponent <= 24):
        raise ValueError("Recovery cash outside supported exact bounds")
    return value


def _read_cash(value: object) -> Decimal:
    value = _string(value)
    if _CASH.fullmatch(value) is None:
        raise ValueError("Recovery cash requires bounded fixed-point strings")
    return _cash(Decimal(value))


def _proof_body(proof: SettlementReceipt) -> dict[str, object]:
    if type(proof) is not SettlementReceipt:
        raise TypeError("A typed settlement receipt is required")
    if (type(proof.status) is not OrderStatus or proof.status not in (
            OrderStatus.RECONCILED, OrderStatus.CANCELLED)
            or type(proof.terminal_status) is not str
            or proof.terminal_status != ("filled" if proof.status is OrderStatus.RECONCILED
                                          else "cancelled")):
        raise ValueError("Settlement proof requires matching terminal status")
    reservation, spend, spent, releasable = (
        _cash(value) for value in (proof.reservation_aud, proof.spend_aud,
                                  proof.spent_aud, proof.releasable_aud))
    fee = validate_decimal(proof.fee_aud)
    with localcontext(_CONTEXT):
        if reservation <= 0 or spend + fee != spent or spent + releasable != reservation:
            raise ValueError("Terminal settlement proof cash conservation mismatch")
    return {
        "order_id": _uuid(proof.order_id), "scope": _scope_body(proof.scope),
        "status": proof.status.value, "terminal_status": proof.terminal_status,
        "settlement_event_id": _uuid(proof.settlement_event_id),
        "replay_hash": _hash(proof.replay_hash), "reservation_aud": format(reservation, "f"),
        "spend_aud": format(spend, "f"), "fee_aud": format(fee, "f"),
        "spent_aud": format(spent, "f"), "releasable_aud": format(releasable, "f"),
    }


def _read_proof(value: object) -> SettlementReceipt:
    _fields(value, _PROOF_FIELDS)
    proof = SettlementReceipt(
        _uuid(value["order_id"]), _read_scope(value["scope"]),
        OrderStatus(_string(value["status"])), _string(value["terminal_status"]),
        _uuid(value["settlement_event_id"]), _hash(value["replay_hash"]),
        _read_cash(value["reservation_aud"]), _read_cash(value["spend_aud"]),
        exact_decimal(value["fee_aud"]), _read_cash(value["spent_aud"]),
        _read_cash(value["releasable_aud"]),
    )
    _proof_body(proof)
    return proof


def _body(event: RecoveryEvent) -> dict[str, object]:
    if type(event) is not RecoveryEvent:
        raise TypeError("Validated recovery control event required")
    wire, wire_digest, proof = None, None, None
    if event.wire_record is not None:
        record = parse_event_wire(event.wire_record)
        envelope = record.envelope
        if (envelope.scope != event.scope or envelope.correlation_id != event.order_id
                or envelope.observed_at > event.observed_at or envelope.event_id == event.event_id):
            raise ValueError("Observed wire evidence does not match control event")
        wire = record.wire_bytes.decode("utf-8")
        wire_digest = record.wire_digest
    if event.terminal_proof is not None:
        proof = _proof_body(event.terminal_proof)
        if (event.terminal_proof.scope != event.scope
                or event.terminal_proof.order_id != event.order_id
                or event.terminal_proof.settlement_event_id == event.event_id):
            raise ValueError("Terminal proof does not match control event")
    return {
        "schema_version": 1,
        "event_id": event.event_id, "scope": _scope_body(event.scope),
        "order_id": event.order_id, "intent_digest": event.intent_digest,
        "sequence": event.sequence, "observed_at": event.observed_at,
        "kind": event.kind.value, "wire_record": wire, "wire_digest": wire_digest,
        "terminal_proof": proof,
    }


def serialize_recovery_event(event: RecoveryEvent) -> bytes:
    """Serialize one validated immutable control event as canonical UTF-8 bytes."""
    body = _body(event)
    raw = canonical_json(dict(body, event_hash=canonical_hash(body)))
    _bounded_text(raw)
    return raw


def parse_recovery_event(raw: bytes) -> RecoveryEvent:
    """Strictly parse and revalidate a canonical recovery control record."""
    value = json.loads(_bounded_text(raw), object_pairs_hook=_unique_object,
                       parse_int=_integer, parse_float=_reject_number, parse_constant=_reject_number)
    _fields(value, _FIELDS)
    if canonical_json(value) != raw:
        raise ValueError("Recovery wire record is not canonical UTF-8 JSON")
    checksum = _hash(value["event_hash"])
    body = {key: item for key, item in value.items() if key != "event_hash"}
    if checksum != canonical_hash(body):
        raise ValueError("Recovery event content digest mismatch")
    if type(body["schema_version"]) is not int or body["schema_version"] != 1:
        raise ValueError("Unsupported recovery wire schema version")

    wire = None
    if body["wire_record"] is not None:
        wire = _string(body["wire_record"]).encode("utf-8")
        if (len(wire) > MAX_WIRE_BYTES
                or _hash(body["wire_digest"]) != sha256(wire).hexdigest()):
            raise ValueError("Inner paper wire digest or size mismatch")
    elif body["wire_digest"] is not None:
        raise ValueError("Unexpected digest without wire evidence")
    proof = None if body["terminal_proof"] is None else _read_proof(body["terminal_proof"])
    if type(body["sequence"]) is not int:
        raise ValueError("Explicit recovery sequence integer required")
    event = RecoveryEvent(
        _uuid(body["event_id"]), _read_scope(body["scope"]), _uuid(body["order_id"]),
        _hash(body["intent_digest"]), body["sequence"], _timestamp(body["observed_at"]),
        RecoveryKind(_string(body["kind"])), wire, proof,
    )
    if serialize_recovery_event(event) != raw:
        raise ValueError("Recovery wire record does not re-encode exactly")
    return event

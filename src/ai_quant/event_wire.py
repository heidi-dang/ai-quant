"""Strict, bounded canonical JSON persistence format for synthetic paper events.

A wire record contains exactly an event envelope and its typed payload. The
only accepted representation is the project's canonical UTF-8 JSON; alternate
whitespace, escapes or key ordering are rejected rather than silently
normalized. A wire digest binds the complete record, not its authenticity or
authority. No storage, database operation or exchange interaction occurs here.
"""

from dataclasses import dataclass
from hashlib import sha256
import json

from ai_quant.contracts import EventEnvelope, canonical_json
from ai_quant.paper_event_replay import decode_event
from ai_quant.paper_lifecycle import PaperEvent

MAX_WIRE_BYTES = 4096
# Root object, envelope object, envelope scope object. The payload is flat.
MAX_WIRE_DEPTH = 3
_MIN_INT = -(2**63)
_MAX_INT = 2**63 - 1


def _bounded_text(raw: bytes) -> str:
    if type(raw) is not bytes:
        raise TypeError("Paper wire records must be immutable bytes")
    if not 0 < len(raw) <= MAX_WIRE_BYTES:
        raise ValueError("Paper wire record size exceeds supported bounds")
    text = raw.decode("utf-8", errors="strict")

    # Bound parser recursion before decoding JSON. Structural delimiters in
    # strings must not count, including after escaped backslashes or quotes.
    depth = 0
    quoted = False
    escaped = False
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
            if depth > MAX_WIRE_DEPTH:
                raise ValueError("Paper wire record depth exceeds supported bounds")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced paper wire record")
    # The strict JSON decoder also checks delimiter matching and string syntax.
    if depth or quoted:
        raise ValueError("Incomplete paper wire record")
    return text


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            # The decoder has already interpreted escapes in the key.
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _integer(value: str) -> int:
    if len(value) > 20:
        raise ValueError("Paper wire integer exceeds signed 64-bit bounds")
    parsed = int(value)
    if not _MIN_INT <= parsed <= _MAX_INT:
        raise ValueError("Paper wire integer exceeds signed 64-bit bounds")
    return parsed


def _reject_number(value: str) -> None:
    raise ValueError("Floating point and nonfinite JSON numbers are not supported")


@dataclass(frozen=True, slots=True)
class WireEvidence:
    """Immutable validated record; replay pairs are detached copies."""

    envelope: EventEnvelope
    event: PaperEvent
    wire_bytes: bytes
    _payload_items: tuple[tuple[str, str | int], ...]

    @property
    def wire_digest(self) -> str:
        return sha256(self.wire_bytes).hexdigest()

    def to_pair(self) -> tuple[EventEnvelope, dict[str, object]]:
        return self.envelope, dict(self._payload_items)


def serialize_event_wire(envelope: EventEnvelope, payload: dict[str, object]) -> bytes:
    """Validate and serialize exactly one paper event in canonical wire format."""
    if type(payload) is not dict:
        raise TypeError("A paper event payload must be a wire object")
    # Snapshot the caller's mutable object before validation and serialization.
    # Validated leaves are immutable, and overlong scalar input is rejected
    # before canonicalization can allocate an oversized string.
    if len(payload) > 16 or any(
            type(key) is not str or len(key) > MAX_WIRE_BYTES
            or (type(value) is str and len(value) > MAX_WIRE_BYTES)
            for key, value in payload.items()):
        raise ValueError("Paper event payload exceeds supported bounds")
    payload = payload.copy()
    # decode_event also checks every payload leaf is a supported exact scalar,
    # the complete metadata binding, and the envelope payload hash.
    decode_event(envelope, payload)
    raw = canonical_json({"envelope": envelope.to_dict(), "payload": payload})
    _bounded_text(raw)
    return raw


def parse_event_wire(raw: bytes) -> WireEvidence:
    """Parse and validate an immutable canonical UTF-8 record.

    Bounds, strict JSON syntax and duplicate-key checks apply before typed
    validation. No implicit financial numeric conversion is permitted.
    """
    text = _bounded_text(raw)
    value = json.loads(text, object_pairs_hook=_unique_object, parse_int=_integer,
                       parse_float=_reject_number, parse_constant=_reject_number)
    if type(value) is not dict or set(value) != {"envelope", "payload"}:
        raise ValueError("Paper wire record must contain exactly envelope and payload")
    if canonical_json(value) != raw:
        raise ValueError("Paper wire record is not canonical UTF-8 JSON")
    envelope = EventEnvelope.from_dict(value["envelope"])
    payload = value["payload"]
    event = decode_event(envelope, payload)
    # After typed validation all items are primitive immutable str/int values.
    return WireEvidence(envelope, event, raw, tuple(sorted(payload.items())))

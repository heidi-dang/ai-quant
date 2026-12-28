"""Bounded in-process synthetic MCP-shaped read-only protocol fixture.

This implements a fixed local JSON-RPC subset with a pinned protocol label,
not a deployed MCP server, authenticated transport, current client
compatibility qualification or external account entitlement. The independent
fixture constructor supplies a role, owner, scope and rights claim; request
arguments cannot change them. No network, subprocess, live data, database
mutation, arbitrary code execution or financial actions are available.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re
from uuid import UUID

from ai_quant import LIVE_TRADING_ENABLED, RELEASE_QUALIFIED
from ai_quant.contracts import SpotInstrument, canonical_json
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.paper_orderbook import BookFault, BookLevel, BookStatus, BookView
from ai_quant.research_jobs import JobSnapshot, ResearchRequest, replay_job
from ai_quant.tool_policy import Operation, PolicyStatus, ResearchRole, assess_tool

PROTOCOL_VERSION = "2025-03-26"
MAX_MESSAGE_BYTES = 8192
MAX_RESPONSE_BYTES = 16384
MAX_MESSAGES = 128
_MAX_DEPTH = 8
_MAX_JOBS = 32
_MAX_MARKETS = 16
_MAX_JOB_EVENTS = 4096
_JOB_FRESHNESS = timedelta(seconds=60)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_VENUE = re.compile(r"synthetic-[A-Za-z0-9_.-]{1,54}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_AVAILABLE = frozenset({"system_health", "job_status", "market_health"})


def _identifier(value) -> str:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid fixture identifier")
    return value


def _uuid(value) -> str:
    if type(value) is not str or len(value) != 36:
        raise ValueError("Explicit canonical UUID required")
    parsed = UUID(value)
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("Explicit canonical non-nil UUID required")
    return value


def _scope(scope: Scope) -> dict[str, str]:
    return {"sleeve": scope.sleeve, "environment": scope.environment.value}


def _fields(value, required, optional=()):
    if (type(value) is not dict or not set(required) <= set(value)
            or not set(value) <= set(required) | set(optional)):
        raise ValueError("Unexpected or missing protocol fields")


def _venue(value) -> str:
    if type(value) is not str or _VENUE.fullmatch(value) is None:
        raise ValueError("Explicit synthetic fixture venue required")
    return value


def _integer(value):
    if len(value) > 20:
        raise ValueError("Protocol integer too large")
    parsed = int(value)
    if not -(2**63) <= parsed <= 2**63 - 1:
        raise ValueError("Protocol integer outside signed 64-bit range")
    return parsed


def _reject_number(_):
    raise ValueError("Floating point and nonfinite protocol numbers unsupported")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate protocol JSON key")
        result[key] = value
    return result


def _parse(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_MESSAGE_BYTES:
        raise ValueError("Protocol message outside size bounds")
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
            if depth > _MAX_DEPTH:
                raise ValueError("Protocol nesting exceeds fixture bound")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced protocol message")
    if depth or quoted:
        raise ValueError("Incomplete protocol message")
    parsed = json.loads(text, object_pairs_hook=_unique, parse_int=_integer,
                        parse_float=_reject_number, parse_constant=_reject_number)
    # JSON escape sequences can produce lone surrogates despite valid input
    # bytes. Reject them before request validation or response construction.
    canonical_json(parsed)
    return parsed


def _request_id(value) -> bool:
    # Null and booleans are deliberately unsupported correlation identifiers.
    return type(value) is int or (
        type(value) is str and 0 < len(value) <= 64 and _IDENTIFIER.fullmatch(value) is not None)


def _age_ms(now: datetime, observed: datetime | None) -> int | None:
    if observed is None:
        return None
    return (now - observed) // timedelta(milliseconds=1)


@dataclass(frozen=True, slots=True)
class FixtureContext:
    """Caller-provided isolated input context, not authentication evidence."""

    scope: Scope
    role: ResearchRole
    owner_id: str
    assessed_at: datetime
    data_rights_verified: bool = False
    jobs: tuple[JobSnapshot, ...] = ()
    markets: tuple[BookView, ...] = ()

    def __post_init__(self):
        if (type(self.scope) is not Scope or self.scope.environment not in
                (Environment.HISTORICAL, Environment.PAPER)
                or type(self.role) is not ResearchRole or type(self.data_rights_verified) is not bool):
            raise ValueError("Explicit offline fixture scope, role and rights required")
        _identifier(self.owner_id)
        object.__setattr__(self, "assessed_at", utc_time(self.assessed_at))
        if (type(self.jobs) is not tuple or len(self.jobs) > _MAX_JOBS
                or type(self.markets) is not tuple or len(self.markets) > _MAX_MARKETS):
            raise ValueError("Bounded immutable fixture records required")
        job_ids = set()
        count = 0
        for job in self.jobs:
            if (type(job) is not JobSnapshot or type(job.request) is not ResearchRequest
                    or type(job.journal) is not tuple):
                raise ValueError("Typed research job snapshot required")
            checked = utc_time(job.checked_at)
            count += len(job.journal)
            if (count > _MAX_JOB_EVENTS or job.request.scope != self.scope
                    or job.request.owner_id != self.owner_id
                    or job.request.job_id in job_ids or checked > self.assessed_at
                    or replay_job(job.request, job.journal, now=job.checked_at) != job):
                raise ValueError("Unknown, forged, excessive or mis-scoped job evidence")
            job_ids.add(job.request.job_id)
        venues = set()
        for market in self.markets:
            if (type(market) is not BookView or type(market.instrument) is not SpotInstrument
                    or type(market.status) is not BookStatus
                    or (market.fault is not None and type(market.fault) is not BookFault)
                    or type(market.epoch) is not int or not 0 <= market.epoch <= 2**63 - 1
                    or (market.sequence is not None and (type(market.sequence) is not int
                         or not 0 <= market.sequence <= 2**63 - 1))
                    or type(market.provenance_sha256) is not str
                    or _DIGEST.fullmatch(market.provenance_sha256) is None):
                raise ValueError("Typed synthetic market health evidence required")
            venue = _venue(market.instrument.venue)
            assessed = utc_time(market.assessed_at)
            if venue in venues or assessed > self.assessed_at:
                raise ValueError("Duplicate or future fixture market evidence")
            if (market.source_at is None) != (market.observed_at is None):
                raise ValueError("Incomplete fixture market timestamps")
            if market.source_at is not None and not (
                    utc_time(market.source_at) <= utc_time(market.observed_at) <= assessed):
                raise ValueError("Inconsistent fixture market timestamps")
            if ((market.status is BookStatus.INVALID) != (market.fault is not None)
                    or type(market.bids) is not tuple or type(market.asks) is not tuple
                    or max(len(market.bids), len(market.asks)) > 1000):
                raise ValueError("Inconsistent fixture market state")
            if market.status is BookStatus.READY:
                if (market.source_at is None or market.sequence is None
                        or not market.bids or not market.asks):
                    raise ValueError("Ready fixture market lacks sequence or book evidence")
                for rows, descending in ((market.bids, True), (market.asks, False)):
                    previous = None
                    for level in rows:
                        if type(level) is not BookLevel:
                            raise ValueError("Invalid fixture book level")
                        market.instrument.validate_fill_price_quantity(level.price_aud,
                                                                        level.quantity_base)
                        if previous is not None and (
                                level.price_aud >= previous if descending else level.price_aud <= previous):
                            raise ValueError("Unordered fixture market levels")
                        previous = level.price_aud
                if market.bids[0].price_aud >= market.asks[0].price_aud:
                    raise ValueError("Crossed fixture market view")
            elif market.bids or market.asks:
                raise ValueError("Non-ready fixture view may not expose book levels")
            venues.add(venue)


def _schema(name):
    properties = {
        "schema_version": {"type": "integer", "const": 1},
        "request_id": {"type": "string", "pattern": _UUID_PATTERN},
        "scope": {"type": "object", "properties": {
            "sleeve": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"},
            "environment": {"type": "string", "enum": ["historical", "paper"]},
        }, "required": ["sleeve", "environment"], "additionalProperties": False},
    }
    if name == "job_status":
        properties["job_id"] = {"type": "string", "pattern": _UUID_PATTERN}
    elif name == "market_health":
        properties["venue"] = {"type": "string", "pattern": "^synthetic-[A-Za-z0-9_.-]{1,54}$"}
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _error(identifier, code, message):
    return {"jsonrpc": "2.0", "id": identifier,
            "error": {"code": code, "message": message}}


def _result(identifier, value):
    return {"jsonrpc": "2.0", "id": identifier, "result": value}


class ResearchMCPFixture:
    """One bounded serialized in-process session, no I/O transport."""

    def __init__(self, context: FixtureContext):
        if type(context) is not FixtureContext:
            raise TypeError("Explicit validated MCP fixture context required")
        self._context = context
        self._phase = "new"
        self._count = 0

    def _decision(self, name, scope):
        context = self._context
        return assess_tool(name, role=context.role, session_scope=context.scope,
                           requested_scope=scope, available=_AVAILABLE,
                           data_rights_verified=context.data_rights_verified)

    def _tools(self):
        descriptions = {
            "system_health": "Read local synthetic protocol fixture flags; not host health.",
            "job_status": "Read a supplied scoped synthetic research job snapshot.",
            "market_health": "Read supplied synthetic snapshot/delta health metadata.",
        }
        return [
            {"name": name, "description": descriptions[name], "inputSchema": _schema(name),
             "annotations": {"readOnlyHint": True, "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}}
            for name in sorted(_AVAILABLE)
            if self._decision(name, self._context.scope).status is PolicyStatus.ALLOWED
        ]

    def _report(self, request_id, status, result=None, *, fresh=False, complete=False,
                age=None, provenance=None, error=None):
        return {
            "schema_version": 1, "request_id": request_id, "status": status,
            "observed_at": self._context.assessed_at,
            "data_quality": {"fresh": fresh, "complete": complete,
                             "age_ms": age, "provenance": provenance},
            "result": result, "warnings": ["synthetic_offline_fixture", "not_authenticated"],
            "error_code": error,
        }

    def _call(self, params):
        _fields(params, ("name", "arguments"))
        name = _identifier(params["name"])
        args = params["arguments"]
        required = ["schema_version", "request_id", "scope"]
        if name == "job_status":
            required.append("job_id")
        elif name == "market_health":
            required.append("venue")
        _fields(args, required)
        if type(args["schema_version"]) is not int or args["schema_version"] != 1:
            raise ValueError("Unsupported tool schema")
        request_id = _uuid(args["request_id"])
        _fields(args["scope"], ("sleeve", "environment"))
        scope = Scope(args["scope"]["sleeve"], Environment(args["scope"]["environment"]))
        if name == "job_status":
            _uuid(args["job_id"])
        elif name == "market_health":
            _venue(args["venue"])
        context = self._context
        decision = self._decision(name, scope)
        if decision.status is PolicyStatus.DENIED:
            return self._report(request_id, "DENIED", error="policy_denied")
        if (decision.status is not PolicyStatus.ALLOWED or decision.operation is not Operation.READ
                or name not in _AVAILABLE):
            return self._report(request_id, "UNAVAILABLE", error="fixture_tool_unavailable")

        if name == "system_health":
            return self._report(request_id, "OK", {
                "status": "synthetic_fixture_ready", "scope": _scope(context.scope),
                "live_trading_enabled": LIVE_TRADING_ENABLED,
                "release_qualified": RELEASE_QUALIFIED, "authenticated": False,
                "network_listener": False, "deployed": False,
            }, fresh=True, complete=True, age=0)

        if name == "job_status":
            job = next((row for row in context.jobs if row.request.job_id == args["job_id"]), None)
            if job is None:
                return self._report(request_id, "UNAVAILABLE", error="fixture_job_unavailable")
            age = _age_ms(context.assessed_at, job.checked_at)
            if context.assessed_at - job.checked_at > _JOB_FRESHNESS:
                return self._report(request_id, "STALE", age=age, provenance=job.journal_digest,
                                    error="fixture_job_stale")
            current = replay_job(job.request, job.journal, now=context.assessed_at)
            return self._report(request_id, "OK", {
                "job_id": job.request.job_id, "status": current.status.value,
                "fence_epoch": current.fence_epoch, "source_checked_at": job.checked_at,
                "journal_digest": current.journal_digest, "synthetic": True,
                "artifact_digest": None if current.publication is None else current.publication.artifact_digest,
            }, fresh=True, complete=True, age=age, provenance=current.state_digest)

        market = next((row for row in context.markets if row.instrument.venue == args["venue"]), None)
        if market is None:
            return self._report(request_id, "UNAVAILABLE", error="fixture_market_unavailable")
        age = _age_ms(context.assessed_at, market.source_at)
        if market.assessed_at != context.assessed_at or market.fault is BookFault.STALE:
            return self._report(request_id, "STALE", age=age, provenance=market.provenance_sha256,
                                error="fixture_market_stale")
        if market.status is not BookStatus.READY:
            return self._report(request_id, "UNAVAILABLE", {
                "venue": market.instrument.venue, "status": market.status.value,
                "fault": None if market.fault is None else market.fault.value,
                "feed_qualified": False,
            }, age=age, provenance=market.provenance_sha256, error="fixture_market_not_ready")
        return self._report(request_id, "OK", {
            "venue": market.instrument.venue, "symbol": market.instrument.symbol,
            "status": market.status.value, "epoch": market.epoch, "sequence": market.sequence,
            "source_at": market.source_at, "source_observed_at": market.observed_at,
            "feed_qualified": False,
        }, fresh=True, complete=True, age=age, provenance=market.provenance_sha256)

    def _dispatch(self, method, params, identifier):
        if method == "initialize":
            if self._phase != "new":
                return _error(identifier, -32002, "Fixture initialization already started")
            _fields(params, ("protocolVersion", "capabilities", "clientInfo"))
            if params["protocolVersion"] != PROTOCOL_VERSION or params["capabilities"] != {}:
                raise ValueError("Unsupported fixture protocol or client capabilities")
            _fields(params["clientInfo"], ("name", "version"))
            _identifier(params["clientInfo"]["name"])
            _identifier(params["clientInfo"]["version"])
            self._phase = "initializing"
            return _result(identifier, {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "ai-quant-synthetic-fixture", "version": "1.0"},
            })
        if method not in ("tools/list", "tools/call"):
            return _error(identifier, -32601, "Fixture method unavailable")
        if self._phase != "ready":
            return _error(identifier, -32002, "Fixture not initialized")
        if method == "tools/list":
            _fields(params, ())
            return _result(identifier, {"tools": self._tools()})
        report = self._call(params)
        return _result(identifier, {
            "content": [{"type": "text", "text": canonical_json(report).decode("utf-8")}],
            "isError": report["status"] != "OK",
        })

    def handle(self, raw: bytes) -> bytes | None:
        """Handle one JSON-RPC message; notifications never invoke tools."""
        self._count += 1
        if self._count > MAX_MESSAGES:
            return canonical_json(_error(None, -32000, "Fixture message bound exceeded"))
        try:
            message = _parse(raw)
        except (TypeError, ValueError):
            return canonical_json(_error(None, -32700, "Invalid JSON fixture message"))
        identifier = None
        try:
            _fields(message, ("jsonrpc", "method"), ("id", "params"))
            if (message["jsonrpc"] != "2.0" or type(message["method"]) is not str
                    or not 0 < len(message["method"]) <= 64):
                raise ValueError("Invalid request metadata")
            if "id" in message:
                if not _request_id(message["id"]):
                    raise ValueError("Invalid correlation identity")
                identifier = message["id"]
            params = message.get("params", {})
            if type(params) is not dict:
                raise ValueError("Explicit parameter object required")
        except (TypeError, ValueError):
            return canonical_json(_error(identifier, -32600, "Invalid fixture request"))
        method = message["method"]
        if "id" not in message:
            if method == "notifications/initialized" and params == {} and self._phase == "initializing":
                self._phase = "ready"
            return None
        try:
            response = self._dispatch(method, params, identifier)
        except (TypeError, ValueError):
            response = _error(identifier, -32602, "Invalid fixture parameters")
        encoded = canonical_json(response)
        if len(encoded) > MAX_RESPONSE_BYTES:
            return canonical_json(_error(identifier, -32000, "Fixture response bound exceeded"))
        return encoded

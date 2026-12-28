"""Fixed in-process Dot-shaped client fixture; never an external Dot connection.

Only the three read operations of ResearchMCPFixture are implemented. The
caller pins a synthetic scope and observation time. Correlation and exact
content checks do not authenticate a real server, user, workspace or market.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import hmac
import json
import re
from uuid import UUID

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import Environment, Scope, utc_time
from ai_quant.paper_orderbook import BookFault, BookStatus
from ai_quant.research_jobs import JobStatus
from ai_quant.research_mcp_fixture import (
    MAX_MESSAGES, MAX_RESPONSE_BYTES, PROTOCOL_VERSION, ResearchMCPFixture,
)


_DIGEST = re.compile(r"[0-9a-f]{64}")
_VENUE = re.compile(r"synthetic-[A-Za-z0-9_.-]{1,54}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}/AUD")
_MAX_JOB_FENCE_EPOCH = 10
_UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_MAX_AGE = timedelta(seconds=60)
_MS = timedelta(milliseconds=1)


class ReadOperation(Enum):
    SYSTEM_HEALTH = "system_health"
    JOB_STATUS = "job_status"
    MARKET_HEALTH = "market_health"


class ReadStatus(Enum):
    CONNECTED = "connected-synthetic-fixture"
    OK = "OK"
    DENIED = "DENIED"
    UNAVAILABLE = "UNAVAILABLE"
    STALE = "STALE"
    OUTAGE = "outage"
    MALFORMED = "malformed"
    MISMATCH = "mismatch"
    PROTOCOL_ERROR = "protocol-error"
    NOT_READY = "not-ready"
    DUPLICATE = "duplicate-request"
    BOUNDED = "session-read-bound"


class _Malformed(ValueError):
    pass


class _Mismatch(ValueError):
    pass


def _scope(scope):
    if type(scope) is not Scope or scope.environment not in (Environment.HISTORICAL,Environment.PAPER):
        raise ValueError("Explicit synthetic research scope required")
    return {"sleeve":scope.sleeve,"environment":scope.environment.value}


def _uuid(value):
    if type(value) is not str or len(value)!=36:
        raise ValueError("Canonical non-nil UUID required")
    parsed=UUID(value)
    if parsed.int==0 or str(parsed)!=value:
        raise ValueError("Canonical non-nil UUID required")


def _age_bound(value):
    if type(value) is not timedelta or not timedelta(0)<value<=_MAX_AGE:
        raise ValueError("Explicit freshness of at most 60 seconds required")


def _fields(value,*keys):
    if type(value) is not dict or set(value)!=set(keys):
        raise _Malformed("Unexpected or missing response fields")


def _digest(value):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise _Malformed("Expected lowercase SHA-256")


def _stamp(value):
    if type(value) is not str:
        raise _Malformed("Canonical UTC timestamp required")
    try:
        instant=utc_time(datetime.fromisoformat(value))
    except (TypeError,ValueError) as error:
        raise _Malformed("Invalid timestamp") from error
    if instant.isoformat(timespec="microseconds").replace("+00:00","Z")!=value:
        raise _Malformed("Canonical UTC timestamp required")
    return instant


def _decode(raw):
    # Canonical bytes exclude duplicate keys, alternative numeric encodings,
    # extraneous whitespace, lone surrogates and unordered representations.
    if type(raw) is not bytes or not 0<len(raw)<=MAX_RESPONSE_BYTES:
        raise _Malformed("Response outside bounded bytes")
    try:
        value=json.loads(raw)
        if canonical_json(value)!=raw:
            raise _Malformed("Noncanonical response")
    except (TypeError,ValueError,RecursionError,OverflowError) as error:
        raise _Malformed("Invalid canonical response") from error
    return value


def _envelope(raw, correlation_id):
    outer=_decode(raw)
    if type(outer) is not dict or outer.get("jsonrpc")!="2.0":
        raise _Malformed("Invalid JSON-RPC response")
    if type(outer.get("id")) is not int or outer["id"]!=correlation_id:
        raise _Mismatch("Response correlation does not match")
    if "error" in outer:
        _fields(outer,"jsonrpc","id","error")
        _fields(outer["error"],"code","message")
        error=outer["error"]
        if (type(error["code"]) is not int or error["code"] not in
                (-32000,-32002,-32601,-32602,-32600,-32700)
                or type(error["message"]) is not str or not 0<len(error["message"])<=128):
            raise _Malformed("Unexpected protocol error")
        return ReadStatus.PROTOCOL_ERROR,None
    _fields(outer,"jsonrpc","id","result")
    return ReadStatus.OK,outer["result"]


@dataclass(frozen=True, slots=True)
class ReadRequest:
    operation: ReadOperation
    scope: Scope
    request_id: str
    target: str | None = None

    def __post_init__(self):
        if type(self.operation) is not ReadOperation:
            raise TypeError("Only fixed read operations supported")
        _scope(self.scope)
        _uuid(self.request_id)
        if self.operation is ReadOperation.JOB_STATUS:
            _uuid(self.target)
        elif self.operation is ReadOperation.MARKET_HEALTH:
            if type(self.target) is not str or _VENUE.fullmatch(self.target) is None:
                raise ValueError("Explicit synthetic venue required")
        elif self.target is not None:
            raise ValueError("System health has no target")

    def arguments(self):
        value={"schema_version":1,"request_id":self.request_id,"scope":_scope(self.scope)}
        if self.operation is ReadOperation.JOB_STATUS:
            value["job_id"]=self.target
        elif self.operation is ReadOperation.MARKET_HEALTH:
            value["venue"]=self.target
        return value


@dataclass(frozen=True, slots=True)
class ReadReceipt:
    request: ReadRequest
    status: ReadStatus
    correlation_id: int | None
    expected_observed_at: datetime
    checked_at: datetime
    max_age: timedelta
    observed_at: datetime | None = None
    age_ms: int | None = None
    provenance_sha256: str | None = None
    response_sha256: str | None = None
    payload_bytes: bytes | None = None
    error_code: str | None = None

    def __post_init__(self):
        if (type(self.request) is not ReadRequest or type(self.status) is not ReadStatus
                or self.status is ReadStatus.CONNECTED):
            raise ValueError("Explicit typed read receipt required")
        expected,checked=(utc_time(value) for value in (self.expected_observed_at,self.checked_at))
        object.__setattr__(self,"expected_observed_at",expected)
        object.__setattr__(self,"checked_at",checked)
        _age_bound(self.max_age)
        if self.correlation_id is not None and (
                type(self.correlation_id) is not int or not 1<=self.correlation_id<=MAX_MESSAGES):
            raise ValueError("Bounded receipt correlation required")
        if self.age_ms is not None and (type(self.age_ms) is not int or not 0<=self.age_ms<=2**63-1):
            raise ValueError("Bounded receipt age required")
        for pin in (self.provenance_sha256,self.response_sha256):
            if pin is not None:
                _digest(pin)
        if self.error_code is not None and (type(self.error_code) is not str
                or re.fullmatch(r"[a-z][a-z0-9_]{0,63}",self.error_code) is None):
            raise ValueError("Explicit bounded receipt error required")
        if self.observed_at is not None:
            observed=utc_time(self.observed_at)
            if observed!=expected or observed>checked or self.correlation_id is None or self.response_sha256 is None:
                raise ValueError("Receipt observation must match pinned response and cutoff")
            object.__setattr__(self,"observed_at",observed)
        elif self.age_ms is not None or self.provenance_sha256 is not None:
            raise ValueError("Source quality requires an observed response")
        if self.status is ReadStatus.OK:
            if (self.correlation_id is None or self.observed_at is None
                    or self.response_sha256 is None or type(self.age_ms) is not int
                    or self.error_code is not None):
                raise ValueError("Successful receipt requires correlated complete evidence")
            payload=_decode(self.payload_bytes)
            source=_validate_payload(self.request,payload,self.observed_at,self.age_ms,self.provenance_sha256)
            if checked-source>self.max_age:
                raise ValueError("Successful receipt source exceeds freshness limit")
        elif self.payload_bytes is not None:
            raise ValueError("Non-successful receipt cannot expose result payload")
        if self.correlation_id is None and self.response_sha256 is not None:
            raise ValueError("Local receipt cannot claim a correlated response")

    @property
    def scope(self):
        return self.request.scope

    @property
    def payload(self):
        # Each access returns a separate decoded copy, never mutable receipt state.
        return None if self.payload_bytes is None else json.loads(self.payload_bytes)

    @property
    def authenticated(self):
        return False

    @property
    def actionable(self):
        return False

    @property
    def execution_authorized(self):
        return False

    @property
    def sha256(self):
        return canonical_hash({
            "schema":"synthetic-dot-read-receipt-v1","request":self.request.arguments(),
            "operation":self.request.operation.value,"status":self.status.value,
            "correlation_id":self.correlation_id,"expected_observed_at":self.expected_observed_at,
            "checked_at":self.checked_at,"max_age_us":self.max_age//timedelta(microseconds=1),
            "observed_at":self.observed_at,"age_ms":self.age_ms,
            "provenance_sha256":self.provenance_sha256,"response_sha256":self.response_sha256,
            "payload":self.payload,"error_code":self.error_code,
            "authenticated":False,"actionable":False,"execution_authorized":False,
        })


def _validate_payload(request, payload, observed, age, provenance):
    if request.operation is ReadOperation.SYSTEM_HEALTH:
        _fields(payload,"status","scope","live_trading_enabled","release_qualified","authenticated",
                "network_listener","deployed")
        if payload["scope"]!=_scope(request.scope):
            raise _Mismatch("Reply scope differs from request")
        if (payload["status"]!="synthetic_fixture_ready" or age!=0 or provenance is not None
                or any(payload[key] is not False for key in ("live_trading_enabled","release_qualified",
                    "authenticated","network_listener","deployed"))):
            raise _Malformed("Non-fixture system health")
        return observed
    _digest(provenance)
    if request.operation is ReadOperation.JOB_STATUS:
        _fields(payload,"job_id","status","fence_epoch","source_checked_at","journal_digest",
                "synthetic","artifact_digest")
        if payload["job_id"]!=request.target:
            raise _Mismatch("Reply job differs from request")
        if (payload["status"] not in tuple(status.value for status in JobStatus)
                or type(payload["fence_epoch"]) is not int
                or not 0<=payload["fence_epoch"]<=_MAX_JOB_FENCE_EPOCH
                or (payload["fence_epoch"]==0 and payload["status"] in (
                    JobStatus.RUNNING.value,JobStatus.LEASE_EXPIRED.value,
                    JobStatus.SUCCEEDED.value,JobStatus.FAILED.value))
                or payload["synthetic"] is not True):
            raise _Malformed("Unexpected job metadata")
        _digest(payload["journal_digest"])
        if (payload["artifact_digest"] is None) == (payload["status"]==JobStatus.SUCCEEDED.value):
            raise _Malformed("Artifact publication and job status disagree")
        if payload["artifact_digest"] is not None:
            _digest(payload["artifact_digest"])
        source=_stamp(payload["source_checked_at"])
    else:
        _fields(payload,"venue","symbol","status","epoch","sequence","source_at",
                "source_observed_at","feed_qualified")
        if payload["venue"]!=request.target:
            raise _Mismatch("Reply venue differs from request")
        symbol=payload["symbol"]
        if (type(symbol) is not str or _SYMBOL.fullmatch(symbol) is None
                or symbol.split("/")[0]==symbol.split("/")[1]
                or payload["status"]!=BookStatus.READY.value or payload["feed_qualified"] is not False
                or type(payload["epoch"]) is not int or payload["epoch"]<=0
                or type(payload["sequence"]) is not int or payload["sequence"]<0):
            raise _Malformed("Unexpected market metadata")
        source=_stamp(payload["source_at"])
        if not source<=_stamp(payload["source_observed_at"])<=observed:
            raise _Malformed("Noncausal market timestamp")
    if source>observed or age!=(observed-source)//_MS:
        raise _Malformed("Reported age contradicts source observation")
    return source


def validate_read_response(raw: bytes | None, *, request: ReadRequest, correlation_id: int,
                           expected_observed_at: datetime, checked_at: datetime,
                           max_age: timedelta) -> ReadReceipt:
    """Pure bounded verifier for local synthetic response bytes, no I/O."""
    if type(request) is not ReadRequest or type(correlation_id) is not int or not 1<=correlation_id<=MAX_MESSAGES:
        raise ValueError("Explicit typed read and bounded correlation identity required")
    expected,checked=utc_time(expected_observed_at),utc_time(checked_at)
    _age_bound(max_age)
    response_pin=sha256(raw).hexdigest() if type(raw) is bytes and len(raw)<=MAX_RESPONSE_BYTES else None

    def receipt(status,**extra):
        return ReadReceipt(request,status,correlation_id,expected,checked,max_age,
                           response_sha256=response_pin,**extra)

    if raw is None:
        return receipt(ReadStatus.OUTAGE)
    try:
        status, result=_envelope(raw,correlation_id)
        if status is not ReadStatus.OK:
            return receipt(status)
        _fields(result,"content","isError")
        if type(result["content"]) is not list or len(result["content"])!=1 or type(result["isError"]) is not bool:
            raise _Malformed("Unexpected tool result envelope")
        content=result["content"][0]
        _fields(content,"type","text")
        if content["type"]!="text" or type(content["text"]) is not str:
            raise _Malformed("Expected one text report")
        body=_decode(content["text"].encode("utf-8"))
        _fields(body,"schema_version","request_id","status","observed_at","data_quality",
                "result","warnings","error_code")
        if type(body["schema_version"]) is not int or body["schema_version"]!=1:
            raise _Malformed("Unsupported report schema")
        if body["request_id"]!=request.request_id:
            raise _Mismatch("Request identity differs")
        observed=_stamp(body["observed_at"])
        if observed!=expected or observed>checked:
            raise _Mismatch("Observation differs from pinned cutoff")
        if body["warnings"]!=["synthetic_offline_fixture","not_authenticated"]:
            raise _Malformed("Required synthetic warning missing")
        try:
            status=ReadStatus(body["status"])
        except (TypeError,ValueError) as error:
            raise _Malformed("Unknown report status") from error
        if status not in (ReadStatus.OK,ReadStatus.DENIED,ReadStatus.UNAVAILABLE,ReadStatus.STALE):
            raise _Malformed("Unknown server report status")
        if result["isError"] is (status is ReadStatus.OK):
            raise _Malformed("Report status disagrees with envelope")
        quality=body["data_quality"]
        _fields(quality,"fresh","complete","age_ms","provenance")
        if quality["fresh"] is not (status is ReadStatus.OK) or quality["complete"] is not (status is ReadStatus.OK):
            raise _Malformed("Quality flags disagree with status")
        age,provenance=quality["age_ms"],quality["provenance"]
        if age is not None and (type(age) is not int or age<0):
            raise _Malformed("Invalid age")
        if provenance is not None:
            _digest(provenance)
        payload,error=body["result"],body["error_code"]
        meta={"observed_at":observed,"age_ms":age,"provenance_sha256":provenance}
        if status is ReadStatus.OK:
            if error is not None or type(age) is not int:
                raise _Malformed("Successful report has error or unknown age")
            source=_validate_payload(request,payload,observed,age,provenance)
            if checked-source>max_age:
                return receipt(ReadStatus.STALE,error_code="client_age_exceeded",**meta)
            return receipt(status,payload_bytes=canonical_json(payload),**meta)
        if status is ReadStatus.DENIED:
            if error!="policy_denied" or payload is not None or age is not None or provenance is not None:
                raise _Malformed("Unexpected denial report")
        elif status is ReadStatus.STALE:
            if (request.operation is ReadOperation.SYSTEM_HEALTH or payload is not None
                    or error!=("fixture_job_stale" if request.operation is ReadOperation.JOB_STATUS else "fixture_market_stale")
                    or provenance is None):
                raise _Malformed("Unexpected stale report")
        else:
            expected_error=("fixture_job_unavailable" if request.operation is ReadOperation.JOB_STATUS
                            else "fixture_market_unavailable" if request.operation is ReadOperation.MARKET_HEALTH
                            else "fixture_tool_unavailable")
            if error=="fixture_market_not_ready" and request.operation is ReadOperation.MARKET_HEALTH:
                _fields(payload,"venue","status","fault","feed_qualified")
                if payload["venue"]!=request.target:
                    raise _Mismatch("Reply venue differs from request")
                if (payload["status"] not in tuple(item.value for item in BookStatus if item is not BookStatus.READY)
                        or payload["feed_qualified"] is not False or provenance is None
                        or (payload["status"]==BookStatus.INVALID.value)!=(payload["fault"] is not None)
                        or (payload["fault"] is not None and payload["fault"] not in tuple(f.value for f in BookFault))):
                    raise _Malformed("Unexpected unavailable market")
            elif (error not in (expected_error,"fixture_tool_unavailable") or payload is not None
                  or age is not None or provenance is not None):
                raise _Malformed("Unexpected unavailable report")
        return receipt(status,error_code=error,**meta)
    except _Mismatch:
        return receipt(ReadStatus.MISMATCH)
    except (TypeError,ValueError,UnicodeError):
        return receipt(ReadStatus.MALFORMED)



def verify_read_receipt(receipt: ReadReceipt, raw: bytes | None, *, request: ReadRequest,
                        correlation_id: int, expected_observed_at: datetime, checked_at: datetime,
                        max_age: timedelta, expected_receipt_sha256: str) -> bool:
    """Verify detached response-based evidence by independent exact re-parsing.

    This does not verify local session-only receipts, which have no correlation
    or response bytes. A matching digest authenticates no external server.
    """
    _digest(expected_receipt_sha256)
    if type(receipt) is not ReadReceipt:
        return False
    recomputed=validate_read_response(raw,request=request,correlation_id=correlation_id,
        expected_observed_at=expected_observed_at,checked_at=checked_at,max_age=max_age)
    return (receipt==recomputed and
            hmac.compare_digest(recomputed.sha256,expected_receipt_sha256) and
            hmac.compare_digest(receipt.sha256,expected_receipt_sha256))

def _catalog_schema(name):
    properties={"schema_version":{"type":"integer","const":1},
                "request_id":{"type":"string","pattern":_UUID_PATTERN},
                "scope":{"type":"object","properties":{
                    "sleeve":{"type":"string","pattern":"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"},
                    "environment":{"type":"string","enum":["historical","paper"]}},
                    "required":["sleeve","environment"],"additionalProperties":False}}
    if name==ReadOperation.JOB_STATUS.value:
        properties["job_id"]={"type":"string","pattern":_UUID_PATTERN}
    elif name==ReadOperation.MARKET_HEALTH.value:
        properties["venue"]={"type":"string","pattern":"^synthetic-[A-Za-z0-9_.-]{1,54}$"}
    return {"type":"object","properties":properties,"required":list(properties),"additionalProperties":False}


def _catalog(result):
    _fields(result,"tools")
    tools=result["tools"]
    if type(tools) is not list or len(tools) not in (0,3):
        raise _Malformed("Unexpected read catalog")
    names=[]
    descriptions={"system_health":"Read local synthetic protocol fixture flags; not host health.",
                  "job_status":"Read a supplied scoped synthetic research job snapshot.",
                  "market_health":"Read supplied synthetic snapshot/delta health metadata."}
    for row in tools:
        _fields(row,"name","description","inputSchema","annotations")
        name=row["name"]
        if (type(name) is not str or name not in descriptions or name in names
                or row["description"]!=descriptions[name]
                or canonical_json(row["inputSchema"])!=canonical_json(_catalog_schema(name))
                or canonical_json(row["annotations"])!=canonical_json({"readOnlyHint":True,
                    "destructiveHint":False,"idempotentHint":True,"openWorldHint":False})):
            raise _Malformed("Unexpected read contract")
        names.append(name)
    return tuple(sorted(names))


class SessionPhase(Enum):
    INITIALIZE = "initialize"
    CATALOG = "catalog"


@dataclass(frozen=True, slots=True)
class PhaseValidation:
    status: ReadStatus
    response_sha256: str | None
    tools: tuple[str, ...] = ()


def validate_session_response(raw: bytes | None, *, phase: SessionPhase) -> PhaseValidation:
    """Independently verify a bounded initialize or catalog response fixture."""
    if type(phase) is not SessionPhase:
        raise TypeError("Typed fixed session phase required")
    if raw is None:
        return PhaseValidation(ReadStatus.OUTAGE,None)
    pin=sha256(raw).hexdigest() if type(raw) is bytes and len(raw)<=MAX_RESPONSE_BYTES else None
    try:
        status,result=_envelope(raw,1 if phase is SessionPhase.INITIALIZE else 2)
        if status is not ReadStatus.OK:
            return PhaseValidation(status,pin)
        if phase is SessionPhase.INITIALIZE:
            expected={"protocolVersion":PROTOCOL_VERSION,"capabilities":{"tools":{"listChanged":False}},
                      "serverInfo":{"name":"ai-quant-synthetic-fixture","version":"1.0"}}
            if canonical_json(result)!=canonical_json(expected):
                raise _Malformed("Unexpected fixture handshake")
            return PhaseValidation(ReadStatus.CONNECTED,pin)
        tools=_catalog(result)
        return PhaseValidation(ReadStatus.CONNECTED if tools else ReadStatus.DENIED,pin,tools)
    except _Mismatch:
        return PhaseValidation(ReadStatus.MISMATCH,pin)
    except (TypeError,ValueError):
        return PhaseValidation(ReadStatus.MALFORMED,pin)


@dataclass(frozen=True, slots=True)
class SessionReceipt:
    status: ReadStatus
    scope: Scope
    expected_observed_at: datetime
    max_age: timedelta
    tools: tuple[str, ...] = ()
    initialize_sha256: str | None = None
    catalog_sha256: str | None = None

    @property
    def sha256(self):
        return canonical_hash({"schema":"synthetic-dot-session-v1","status":self.status.value,
            "scope":_scope(self.scope),"expected_observed_at":self.expected_observed_at,
            "max_age_us":self.max_age//timedelta(microseconds=1),"tools":self.tools,
            "initialize_sha256":self.initialize_sha256,"catalog_sha256":self.catalog_sha256,
            "authenticated":False})


class DotReadClient:
    """One serialized, bounded, local fixture connection with no fallback."""

    def __init__(self, fixture: ResearchMCPFixture | None, scope: Scope, *,
                 expected_observed_at: datetime, max_age: timedelta):
        if fixture is not None and type(fixture) is not ResearchMCPFixture:
            raise TypeError("Only in-process ResearchMCPFixture or absent fixture supported")
        _scope(scope)
        _age_bound(max_age)
        self._fixture=fixture
        self._scope=scope
        self._observed=utc_time(expected_observed_at)
        self._max_age=max_age
        self._session=None
        self._count=0
        self._used=set()
        self._last_checked=None

    def connect(self):
        if self._session is not None:
            return self._session
        first_pin=last_pin=None
        def finish(status,tools=()):
            self._session=SessionReceipt(status,self._scope,self._observed,self._max_age,
                                         tools,first_pin,last_pin)
            return self._session
        if self._fixture is None:
            return finish(ReadStatus.OUTAGE)
        first=self._fixture.handle(canonical_json({"jsonrpc":"2.0","id":1,"method":"initialize",
            "params":{"protocolVersion":PROTOCOL_VERSION,"capabilities":{},
                      "clientInfo":{"name":"dot-fixture-reader","version":"1.0"}}}))
        initialized=validate_session_response(first,phase=SessionPhase.INITIALIZE)
        first_pin=initialized.response_sha256
        if initialized.status is not ReadStatus.CONNECTED:
            return finish(initialized.status)
        note=self._fixture.handle(canonical_json({"jsonrpc":"2.0","method":"notifications/initialized"}))
        if note is not None:
            return finish(ReadStatus.MALFORMED)
        last=self._fixture.handle(canonical_json({"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}))
        catalog=validate_session_response(last,phase=SessionPhase.CATALOG)
        last_pin=catalog.response_sha256
        self._count=3
        return finish(catalog.status,catalog.tools)

    def _read(self,operation,request_id,target,now):
        request=ReadRequest(operation,self._scope,request_id,target)
        checked=utc_time(now)
        def local(status):
            return ReadReceipt(request,status,None,self._observed,checked,self._max_age)
        if self._session is None:
            return local(ReadStatus.NOT_READY)
        if self._session.status is not ReadStatus.CONNECTED:
            return local(self._session.status)
        if request_id in self._used:
            return local(ReadStatus.DUPLICATE)
        if self._count>=MAX_MESSAGES:
            return local(ReadStatus.BOUNDED)
        if self._last_checked is not None and checked<self._last_checked:
            return local(ReadStatus.MISMATCH)
        self._last_checked=checked
        self._used.add(request_id)
        self._count+=1
        raw=self._fixture.handle(canonical_json({"jsonrpc":"2.0","id":self._count,
            "method":"tools/call","params":{"name":operation.value,"arguments":request.arguments()}}))
        return validate_read_response(raw,request=request,correlation_id=self._count,
            expected_observed_at=self._observed,checked_at=checked,max_age=self._max_age)

    def system_health(self,request_id,*,now):
        return self._read(ReadOperation.SYSTEM_HEALTH,request_id,None,now)

    def job_status(self,request_id,job_id,*,now):
        return self._read(ReadOperation.JOB_STATUS,request_id,job_id,now)

    def market_health(self,request_id,venue,*,now):
        return self._read(ReadOperation.MARKET_HEALTH,request_id,venue,now)

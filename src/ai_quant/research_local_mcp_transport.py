"""Short-lived loopback-only HTTP transport for an invented read-only fixture.

No external interface, endpoint selection, credentials, tunnel, subprocess,
file access or production registration exists. This is a fixed test transport
for three reads, not a deployed MCP implementation or authentication claim.
"""

from datetime import timedelta
import json
import re
import socket
from threading import Event, Thread
from time import monotonic

from ai_quant.contracts import canonical_json
from ai_quant.research_dot_client import ReadOperation
from ai_quant.research_mcp_fixture import (
    FixtureContext, MAX_MESSAGE_BYTES, MAX_MESSAGES, MAX_RESPONSE_BYTES, ResearchMCPFixture,
)


LOOPBACK_HOST = "127.0.0.1"
FIXTURE_PATH = "/fixture-mcp"
_MAX_HEADER_BYTES = 4096
_MAX_HEADERS = 16
_MAX_REQUESTS = MAX_MESSAGES + 32
_SESSION_SECONDS = 30.0
_POLL_SECONDS = 0.05
_ALLOWED_HEADERS = frozenset({"host","content-type","content-length","connection","accept-encoding"})
_METHODS = frozenset({"initialize","notifications/initialized","tools/list","tools/call"})
_READS = frozenset(operation.value for operation in ReadOperation)
_STATUS = {
    200:"OK",204:"No Content",400:"Bad Request",403:"Forbidden",404:"Not Found",
    405:"Method Not Allowed",408:"Request Timeout",413:"Payload Too Large",
    415:"Unsupported Media Type",431:"Request Header Fields Too Large",
    502:"Bad Gateway",503:"Service Unavailable",
}


class _Rejected(ValueError):
    def __init__(self, status: int):
        self.status=status
        super().__init__(_STATUS[status])


def _receive(peer: socket.socket, deadline: float, stop: Event, size: int) -> bytes:
    while not stop.is_set():
        remaining=deadline-monotonic()
        if remaining<=0:
            raise _Rejected(408)
        peer.settimeout(min(_POLL_SECONDS,remaining))
        try:
            chunk=peer.recv(size)
        except socket.timeout:
            continue
        if not chunk:
            raise _Rejected(400)
        return chunk
    raise _Rejected(503)


def _headers(peer: socket.socket, port: int, deadline: float, stop: Event) -> tuple[int,bytes]:
    buffer=bytearray()
    while b"\r\n\r\n" not in buffer:
        buffer.extend(_receive(peer,deadline,stop,2048))
        if len(buffer)>_MAX_HEADER_BYTES and b"\r\n\r\n" not in buffer:
            raise _Rejected(431)
    head,body=bytes(buffer).split(b"\r\n\r\n",1)
    if len(head)+4>_MAX_HEADER_BYTES:
        raise _Rejected(431)
    try:
        lines=head.decode("ascii").split("\r\n")
    except UnicodeError as error:
        raise _Rejected(400) from error
    request=lines[0].split(" ")
    if len(request)!=3 or request[2]!="HTTP/1.1":
        raise _Rejected(400)
    method,path,_=request
    if method!="POST":
        raise _Rejected(405)
    if path!=FIXTURE_PATH:
        raise _Rejected(404)
    if len(lines)-1>_MAX_HEADERS:
        raise _Rejected(431)
    headers={}
    for line in lines[1:]:
        name,colon,value=line.partition(":")
        name_lower=name.lower()
        if (not colon or re.fullmatch(r"[A-Za-z0-9-]{1,64}",name) is None
                or name_lower not in _ALLOWED_HEADERS or name_lower in headers
                or any(not 32<=ord(character)<127 for character in value)):
            raise _Rejected(400)
        headers[name_lower]=value.strip()
    if headers.get("host")!=f"{LOOPBACK_HOST}:{port}":
        raise _Rejected(400)
    if headers.get("connection","close")!="close" or headers.get("accept-encoding","identity")!="identity":
        raise _Rejected(400)
    if headers.get("content-type")!="application/json":
        raise _Rejected(415)
    length=headers.get("content-length","")
    if re.fullmatch(r"[1-9][0-9]*",length) is None:
        raise _Rejected(400)
    if len(length)>5 or int(length)>MAX_MESSAGE_BYTES:
        raise _Rejected(413)
    count=int(length)
    if len(body)>count:
        raise _Rejected(400)
    return count,body


def _read_body(peer: socket.socket, port: int, deadline: float, stop: Event) -> bytes:
    count,first=_headers(peer,port,deadline,stop)
    buffer=bytearray(first)
    while len(buffer)<count:
        buffer.extend(_receive(peer,deadline,stop,2048))
        if len(buffer)>count:
            raise _Rejected(400)
    return bytes(buffer)


def _allow_request(raw: bytes) -> bool:
    """Validate the fixed fixture framing before dispatch, not arbitrary methods."""
    try:
        message=json.loads(raw)
        if canonical_json(message)!=raw:
            raise ValueError("Expected exact canonical fixture JSON")
    except (TypeError,ValueError,RecursionError,OverflowError) as error:
        raise _Rejected(400) from error
    if (type(message) is not dict or not {"jsonrpc","method"}<=set(message)
            or not set(message)<={"jsonrpc","method","id","params"}
            or message["jsonrpc"]!="2.0" or type(message["method"]) is not str
            or type(message.get("params",{})) is not dict):
        raise _Rejected(400)
    method=message["method"]
    if method not in _METHODS:
        raise _Rejected(403)
    notification=method=="notifications/initialized"
    if notification:
        if "id" in message or message.get("params",{})!={}:
            raise _Rejected(400)
    elif type(message.get("id")) is not int or not 1<=message["id"]<=MAX_MESSAGES:
        raise _Rejected(400)
    if method=="tools/call":
        params=message.get("params",{})
        if (set(params)!={"name","arguments"} or type(params["name"]) is not str
                or type(params["arguments"]) is not dict):
            raise _Rejected(400)
        if params["name"] not in _READS:
            raise _Rejected(403)
    return notification


def _send(peer: socket.socket,status: int,body: bytes=b"") -> None:
    header=(f"HTTP/1.1 {status} {_STATUS[status]}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Content-Type: application/json\r\nConnection: close\r\n"
            "Cache-Control: no-store\r\n\r\n").encode("ascii")
    try:
        peer.settimeout(0.2)
        peer.sendall(header+body)
    except OSError:
        # Disconnected local client; do not retry or issue another response.
        pass


class LocalMCPTransport:
    """One context-managed socket, fixed IPv4 loopback and ephemeral port only.

    Each connection carries one bounded HTTP/1.1 request. The worker processes
    serially; no way exists to change the constructor's fixture scope or to
    dispatch any operation beyond the fixed read-only subset.
    """

    def __init__(self, context: FixtureContext, *,
                 request_timeout: timedelta = timedelta(milliseconds=500)):
        if type(context) is not FixtureContext:
            raise TypeError("Explicit synthetic fixture context required")
        if (type(request_timeout) is not timedelta or
                not timedelta(milliseconds=50)<=request_timeout<=timedelta(seconds=2)):
            raise ValueError("Explicit bounded fixture request timeout required")
        self._fixture=ResearchMCPFixture(context)
        self._timeout=request_timeout.total_seconds()
        self._stop=Event()
        self._listener=None
        self._thread=None
        self._port=None
        self._used=False

    @property
    def host(self) -> str:
        return LOOPBACK_HOST

    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("Fixture listener not started")
        return self._port

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def __enter__(self):
        if self._used:
            raise RuntimeError("Local fixture transport is one-use")
        self._used=True
        listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        try:
            listener.bind((LOOPBACK_HOST,0))
            listener.listen(4)
            listener.settimeout(_POLL_SECONDS)
            self._port=listener.getsockname()[1]
            self._listener=listener
            self._thread=Thread(target=self._serve,name="synthetic-mcp-loopback",daemon=True)
            self._thread.start()
        except BaseException:
            listener.close()
            raise
        return self

    def _serve(self):
        listener=self._listener
        expires=monotonic()+_SESSION_SECONDS
        requests=0
        try:
            while not self._stop.is_set() and monotonic()<expires and requests<_MAX_REQUESTS:
                try:
                    peer,addr=listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with peer:
                    requests+=1
                    if addr[0]!=LOOPBACK_HOST:
                        _send(peer,403)
                        continue
                    deadline=min(monotonic()+self._timeout,expires)
                    try:
                        raw=_read_body(peer,self.port,deadline,self._stop)
                        notification=_allow_request(raw)
                        if self._stop.is_set() or monotonic()>=deadline:
                            raise _Rejected(408)
                        response=self._fixture.handle(raw)
                        if notification:
                            if response is not None:
                                raise _Rejected(502)
                            _send(peer,204)
                        else:
                            if type(response) is not bytes or not 0<len(response)<=MAX_RESPONSE_BYTES:
                                raise _Rejected(502)
                            _send(peer,200,response)
                    except _Rejected as error:
                        _send(peer,error.status)
                    except OSError:
                        # Local peer closed before its complete request.
                        continue
        finally:
            self._stop.set()
            listener.close()

    def close(self) -> None:
        self._stop.set()
        if self._listener is not None:
            self._listener.close()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            if self._thread.is_alive():
                raise RuntimeError("Local fixture worker did not stop within its bound")

    def __exit__(self,exc_type,exc_value,traceback):
        self.close()
        return False

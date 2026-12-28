"""Short-lived loopback HTTP transport for the fixed synthetic workspace.

This is a restricted local fixture, not a general HTTP server, authentication
boundary, production web service or deployment. Only two immutable responses
are available. No path is translated to files or commands; no incoming data is
stored, interpreted as instructions, or sent elsewhere.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import socket
from threading import Event, Thread
from time import monotonic
from typing import Iterator

from ai_quant.research_demo_workspace import build_demo_workspace

_HOST = "127.0.0.1"
_MAX_REQUEST = 8192
_MAX_RESPONSE = 1024 * 1024
_REQUEST_SECONDS = 1.0
_POLL_SECONDS = 0.1
_MAX_LIFETIME = 120
_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_STATUSES = {
    200: b"OK", 400: b"Bad Request", 404: b"Not Found",
    405: b"Method Not Allowed", 408: b"Request Timeout", 431: b"Request Header Fields Too Large",
}
_SECURITY_HEADERS = (
    b"Cache-Control: no-store\r\n"
    b"Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; "
    b"base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\n"
    b"X-Content-Type-Options: nosniff\r\n"
    b"X-Frame-Options: DENY\r\n"
    b"Referrer-Policy: no-referrer\r\n"
    b"Cross-Origin-Resource-Policy: same-origin\r\n"
    b"Connection: close\r\n"
)


@dataclass(frozen=True, slots=True)
class LocalView:
    host: str
    port: int
    html_sha256: str


def _response(status: int, media: bytes, body: bytes, *, head=False) -> bytes:
    return (
        b"HTTP/1.1 " + str(status).encode("ascii") + b" " + _STATUSES[status] + b"\r\n"
        + _SECURITY_HEADERS + (b"Allow: GET\r\n" if status == 405 else b"")
        + b"Content-Type: " + media + b"\r\n"
        + b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n"
        + (b"" if head else body)
    )


def _error(status: int, *, head=False) -> bytes:
    return _response(status, b"text/plain; charset=utf-8", _STATUSES[status] + b"\n", head=head)


def _select_response(raw: bytes, host: bytes, html_response: bytes, health_response: bytes) -> bytes:
    lines = raw.split(b"\r\n")
    parts = lines[0].split(b" ")
    if (len(parts) != 3 or not _TOKEN.fullmatch(parts[0])
            or not parts[1] or any(byte < 33 or byte > 126 for byte in parts[1])
            or parts[2] != b"HTTP/1.1"):
        return _error(400)
    method, path, _ = parts
    head = method == b"HEAD"
    headers: dict[bytes, bytes] = {}
    for line in lines[1:]:
        name, separator, value = line.partition(b":")
        if (not separator or not _TOKEN.fullmatch(name)
                or any(byte != 9 and not 32 <= byte <= 126 for byte in value)):
            return _error(400, head=head)
        key = name.lower()
        if key in headers:
            return _error(400, head=head)
        headers[key] = value.strip(b" \t")
    if (headers.get(b"host") != host or b"transfer-encoding" in headers
            or b"expect" in headers or headers.get(b"content-length", b"0") != b"0"):
        return _error(400, head=head)
    if method != b"GET":
        return _error(405, head=head)
    if path == b"/":
        return html_response
    if path == b"/healthz":
        return health_response
    return _error(404)


def _serve_connection(connection: socket.socket, host: bytes, html: bytes, health: bytes,
                      lifetime_deadline: float) -> None:
    deadline = min(monotonic() + _REQUEST_SECONDS, lifetime_deadline)
    raw = bytearray()
    try:
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                reply = _error(408)
                break
            connection.settimeout(remaining)
            try:
                chunk = connection.recv(min(4096, _MAX_REQUEST + 1 - len(raw)))
            except TimeoutError:
                reply = _error(408)
                break
            if not chunk:
                return
            if monotonic() >= deadline:
                reply = _error(408)
                break
            raw.extend(chunk)
            if len(raw) > _MAX_REQUEST:
                reply = _error(431)
                break
            end = raw.find(b"\r\n\r\n")
            if end != -1:
                # Reject surplus buffered bytes; never process a second request.
                reply = (_error(400) if end + 4 != len(raw) else
                         _select_response(bytes(raw[:end]), host, html, health))
                break
        # Bound writing independently of request reading, and never extend lifetime.
        remaining = min(_REQUEST_SECONDS, lifetime_deadline - monotonic())
        if remaining > 0:
            connection.settimeout(remaining)
            connection.sendall(reply)
    except OSError:
        # A peer disconnect or expired socket cannot mutate fixture state.
        return


def _run(listener: socket.socket, stop: Event, deadline: float, host: bytes,
         html: bytes, health: bytes) -> None:
    with listener:
        while not stop.is_set() and monotonic() < deadline:
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection:
                _serve_connection(connection, host, html, health, deadline)


@contextmanager
def local_view_server(*, duration_seconds: int = 30) -> Iterator[LocalView]:
    """Serve fixed synthetic HTML at an ephemeral IPv4 loopback port.

    The listener expires automatically, even if the context remains open.
    Context exit also stops accepting and joins the single request worker.
    No independent subprocess, credentials, external listener or tunnel exists.
    """
    if type(duration_seconds) is not int or not 1 <= duration_seconds <= _MAX_LIFETIME:
        raise ValueError("Explicit fixture lifetime of 1–120 seconds required")
    html = build_demo_workspace().html.encode("utf-8")
    if not 0 < len(html) <= _MAX_RESPONSE:
        raise ValueError("Synthetic fixture response exceeds its bound")
    digest = sha256(html).hexdigest()
    health = json.dumps({
        "status": "synthetic-only", "html_sha256": digest,
        "release_qualified": False, "live_trading_enabled": False,
    }, sort_keys=True, separators=(",", ":")).encode("ascii")
    html_response = _response(200, b"text/html; charset=utf-8", html)
    health_response = _response(200, b"application/json", health)
    stop = Event()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((_HOST, 0))
        listener.listen(4)
        listener.settimeout(_POLL_SECONDS)
        port = listener.getsockname()[1]
        deadline = monotonic() + duration_seconds
        worker = Thread(target=_run, args=(
            listener, stop, deadline, f"{_HOST}:{port}".encode("ascii"),
            html_response, health_response,
        ), name="synthetic-local-view")
        worker.start()
        try:
            yield LocalView(_HOST, port, digest)
        finally:
            stop.set()
            worker.join()

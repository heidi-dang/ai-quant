"""Actual loopback-only read-only HTTP fixture integration."""
from hashlib import sha256
from http.client import HTTPConnection
import json
import socket
import unittest

from ai_quant.research_demo_workspace import build_demo_workspace
from ai_quant.research_local_view_server import local_view_server


class LocalViewTests(unittest.TestCase):
    def test_real_loopback_exact_html_and_health(self):
        expected = build_demo_workspace().html.encode("utf-8")
        with local_view_server() as view:
            self.assertEqual(view.host, "127.0.0.1")
            self.assertGreater(view.port, 0)
            client = HTTPConnection(view.host, view.port, timeout=3)
            try:
                client.request("GET", "/")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), expected)
                self.assertEqual(response.getheader("Content-Type"), "text/html; charset=utf-8")
                self.assertEqual(response.getheader("Content-Length"), str(len(expected)))
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
                self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(response.getheader("Connection"), "close")
                client.request("GET", "/healthz")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                health = json.loads(response.read())
                self.assertEqual(health["html_sha256"], sha256(expected).hexdigest())
                self.assertEqual(health["status"], "synthetic-only")
                self.assertFalse(health["release_qualified"])
                self.assertFalse(health["live_trading_enabled"])
            finally:
                client.close()
        with self.assertRaises(OSError):
            socket.create_connection((view.host, view.port), timeout=0.5)

    def test_unsupported_methods_paths_and_hosts_denied(self):
        with local_view_server() as view:
            for method, path, host, wanted in (
                ("POST", "/", None, 405), ("PUT", "/", None, 405),
                ("HEAD", "/", None, 405), ("GET", "/healthz?x=1", None, 404),
                ("GET", "/unknown", None, 404), ("GET", "//", None, 404),
                ("GET", "/", "example.invalid", 400),
                ("GET", "http://127.0.0.1/", None, 400),
            ):
                with self.subTest(method=method, path=path, host=host):
                    connection = HTTPConnection(view.host, view.port, timeout=3)
                    try:
                        connection.request(method, path, headers={} if host is None else {"Host": host})
                        response = connection.getresponse()
                        self.assertEqual(response.status, wanted)
                        self.assertNotIn(b"Synthetic research snapshot", response.read())
                    finally:
                        connection.close()

    def test_http_framing_and_request_limits(self):
        with local_view_server() as view:
            host = f"Host: {view.host}:{view.port}\r\n".encode()
            requests = (
                (b"GET / HTTP/1.0\r\n" + host + b"\r\n", 400),
                (b"GET / HTTP/1.1\r\n\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + host + b"\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + b"No-colon\r\n\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + b"Content-Length: 1\r\n\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + b"Transfer-Encoding: chunked\r\n\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + b"Expect: 100-continue\r\n\r\n", 400),
                (b"GET / HTTP/1.1\r\n" + host + b"X-Large: " + b"x" * 8192 + b"\r\n\r\n", 431),
                (b"GET http://127.0.0.1/ HTTP/1.1\r\n" + host + b"\r\n", 404),
                (b"GET / HTTP/1.1\r\n" + host + b"\r\nextra", 400),
            )
            for raw, status in requests:
                with self.subTest(status=status, prefix=raw[:45]):
                    with socket.create_connection((view.host, view.port), timeout=3) as connection:
                        connection.sendall(raw)
                        response = connection.recv(4096)
                        self.assertTrue(response.startswith(f"HTTP/1.1 {status} ".encode()), response[:100])
            # A disconnected peer does not stop subsequent valid requests.
            with socket.create_connection((view.host, view.port), timeout=3):
                pass
            client = HTTPConnection(view.host, view.port, timeout=3)
            try:
                client.request("GET", "/healthz")
                self.assertEqual(client.getresponse().status, 200)
            finally:
                client.close()

    def test_stalled_request_expires_and_exit_closes_listener(self):
        from time import monotonic
        with local_view_server() as view:
            with socket.create_connection((view.host, view.port), timeout=3) as connection:
                connection.sendall(b"GET / HTTP/1.1\r\n")
                started = monotonic()
                reply = connection.recv(4096)
                self.assertTrue(reply.startswith(b"HTTP/1.1 408 "))
                self.assertLess(monotonic() - started, 2.5)
            with socket.create_connection((view.host, view.port), timeout=3) as connection:
                connection.sendall(b"GET / HTTP/1.1\r\n")
                started = monotonic()
        self.assertLess(monotonic() - started, 2.5)
        with self.assertRaises(OSError):
            socket.create_connection((view.host, view.port), timeout=0.5)

    def test_lifetime_auto_expiry_and_invalid_parameters(self):
        from time import monotonic, sleep
        from unittest.mock import patch
        from types import SimpleNamespace
        for invalid in (False, 0, 121, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                with local_view_server(duration_seconds=invalid):
                    self.fail("Invalid fixture lifetime accepted")
        for invalid_html in ("", "x" * (1024 * 1024 + 1)):
            with patch("ai_quant.research_local_view_server.build_demo_workspace",
                       return_value=SimpleNamespace(html=invalid_html)):
                with self.assertRaises(ValueError), local_view_server():
                    self.fail("Invalid fixture HTML accepted")
        with local_view_server(duration_seconds=1) as view:
            deadline = monotonic() + 3
            while monotonic() < deadline:
                try:
                    with socket.create_connection((view.host, view.port), timeout=0.2):
                        pass
                except OSError:
                    break
                sleep(0.1)
            else:
                self.fail("Fixture failed to expire independently of context exit")

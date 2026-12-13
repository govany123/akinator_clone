"""Local loopback (127.0.0.1) tests for the Hrana v3 HTTP transport prototype.

All tests run against in-process ``ThreadingHTTPServer`` instances bound to
``127.0.0.1:0`` using real OS sockets. No cloud credentials or remote network
connections are used.
"""
from __future__ import annotations

import base64
import http.server
import json
import math
import socket
import threading
import time
import unittest
from typing import Any, Callable

from hrana_client import (
    HranaConcurrencyError,
    HranaConfigurationError,
    HranaHttpClient,
    HranaHttpError,
    HranaProtocolError,
    HranaStreamClosedError,
    HranaTimeoutError,
    HranaTransportError,
    decode_value,
    encode_value,
)


class _LocalHttpServer:
    """Disposable loopback HTTP server recording every request and handler outcome."""

    def __init__(self, handler_fn: Callable[[http.server.BaseHTTPRequestHandler, bytes], None]):
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self._handler_fn = handler_fn

        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                with outer.lock:
                    outer.requests.append(
                        {
                            "path": self.path,
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "body": body,
                        }
                    )
                outer._handler_fn(self, body)

        class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                return

        self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.host, self.port = self._server.server_address
        self.url = f"http://{self.host}:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "_LocalHttpServer":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


def _send_json(
    handler: http.server.BaseHTTPRequestHandler,
    status: int,
    payload: Any,
    *,
    close_conn: bool = False,
) -> None:
    raw = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    if close_conn:
        handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(raw)
    handler.wfile.flush()


class HranaTransportPrototypeTests(unittest.TestCase):
    def test_configuration_and_value_codec(self):
        for bad_url in (
            "",
            "   ",
            "ftp://example.com",
            "http://remote.example.com",
            "https://user:pass@example.turso.io",
            "https://example.turso.io?foo=bar",
            "https://example.turso.io:badport",
        ):
            with self.assertRaises(HranaConfigurationError, msg=bad_url):
                HranaHttpClient(bad_url, "tok")

        for bad_tok in ("", "   ", None):
            with self.assertRaises(HranaConfigurationError):
                HranaHttpClient("https://example.turso.io", bad_tok)  # type: ignore[arg-type]

        with self.assertRaises(HranaConfigurationError):
            HranaHttpClient("http://127.0.0.1:8080", "tok", op_timeout=0)
        with self.assertRaises(HranaConfigurationError):
            HranaHttpClient("http://127.0.0.1:8080", "tok", total_timeout=-1)

        # Value encoding / decoding round trips
        self.assertEqual(encode_value(None), {"type": "null"})
        self.assertEqual(encode_value(True), {"type": "integer", "value": "1"})
        self.assertEqual(encode_value(False), {"type": "integer", "value": "0"})
        self.assertEqual(encode_value(-42), {"type": "integer", "value": "-42"})
        self.assertEqual(encode_value(2**62), {"type": "integer", "value": str(2**62)})
        self.assertEqual(encode_value(3.5), {"type": "float", "value": 3.5})
        self.assertEqual(encode_value("مرحبا"), {"type": "text", "value": "مرحبا"})
        blob_enc = encode_value(memoryview(b"\x00\x01\xff"))
        self.assertEqual(blob_enc, {"type": "blob", "base64": base64.b64encode(b"\x00\x01\xff").decode("ascii")})

        with self.assertRaises(ValueError):
            encode_value(1 << 63)
        with self.assertRaises(ValueError):
            encode_value(float("nan"))
        with self.assertRaises(ValueError):
            encode_value(float("inf"))
        with self.assertRaises(TypeError):
            encode_value(object())

        self.assertIsNone(decode_value({"type": "null"}))
        self.assertEqual(decode_value({"type": "integer", "value": "9007199254740993"}), 9007199254740993)
        self.assertEqual(decode_value({"type": "float", "value": 1.25}), 1.25)
        self.assertTrue(math.isnan(decode_value({"type": "float", "value": None})))
        self.assertEqual(decode_value({"type": "text", "value": "ok"}), "ok")
        # Tolerate unpadded base64 from server
        unpadded = base64.b64encode(b"hi").decode("ascii").rstrip("=")
        self.assertEqual(decode_value({"type": "blob", "base64": unpadded}), b"hi")
        with self.assertRaises(HranaProtocolError):
            decode_value({"type": "mystery", "value": "x"})

    def test_success_auth_header_and_baton_lifecycle(self):
        counter = {"n": 0}

        def handler(req_handler, raw_body):
            payload = json.loads(raw_body.decode("utf-8"))
            reqs = payload["requests"]
            counter["n"] += 1
            results = []
            is_close = False
            for r in reqs:
                if r["type"] == "execute":
                    results.append(
                        {
                            "type": "ok",
                            "response": {
                                "type": "execute",
                                "result": {
                                    "cols": [{"name": "v", "decltype": "INTEGER"}],
                                    "rows": [[{"type": "integer", "value": str(counter["n"])}]],
                                    "affected_row_count": 0,
                                    "last_insert_rowid": None,
                                },
                            },
                        }
                    )
                elif r["type"] == "get_autocommit":
                    results.append(
                        {
                            "type": "ok",
                            "response": {"type": "get_autocommit", "is_autocommit": True},
                        }
                    )
                elif r["type"] == "close":
                    is_close = True
                    results.append({"type": "ok", "response": {"type": "close"}})
            next_baton = None if is_close else f"baton-{counter['n']}"
            _send_json(req_handler, 200, {"baton": next_baton, "base_url": None, "results": results})

        secret = "secret-bearer-token-xyz"
        default_timeout_before = socket.getdefaulttimeout()
        threads_before = {t.ident for t in threading.enumerate()}
        with _LocalHttpServer(handler) as srv:
            with HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0) as client:
                self.assertNotIn(secret, repr(client))
                r1 = client.execute("SELECT ?", (1,))
                self.assertEqual(r1.baton, "baton-1")
                self.assertTrue(r1.is_autocommit)
                self.assertEqual(client.baton, "baton-1")

                r2 = client.execute("SELECT ?", (2,))
                self.assertEqual(r2.baton, "baton-2")
                self.assertEqual(client.baton, "baton-2")

            self.assertTrue(client.is_closed)
            self.assertIsNone(client.baton)
            self.assertEqual(len(srv.requests), 3)

            # Verify auth header and baton progression across all 3 requests
            for req in srv.requests:
                self.assertEqual(req["path"], "/v3/pipeline")
                self.assertEqual(req["headers"]["authorization"], f"Bearer {secret}")

            p1 = json.loads(srv.requests[0]["body"])
            p2 = json.loads(srv.requests[1]["body"])
            p3 = json.loads(srv.requests[2]["body"])
            self.assertIsNone(p1["baton"])
            self.assertEqual(p2["baton"], "baton-1")
            self.assertEqual(p3["baton"], "baton-2")
            self.assertEqual(p3["requests"], [{"type": "close"}])

        # Verify client left no background threads and did not mutate global socket timeout
        self.assertEqual({t.ident for t in threading.enumerate()} - threads_before, set())
        self.assertEqual(socket.getdefaulttimeout(), default_timeout_before)

    def test_base_url_update_and_untrusted_host_rejection(self):
        # Server 2 receives requests after Server 1 redirects via Hrana base_url on same loopback host
        def handler_s2(req_handler, raw_body):
            payload = json.loads(raw_body.decode("utf-8"))
            results = []
            for r in payload["requests"]:
                if r["type"] == "execute":
                    results.append({"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}})
                elif r["type"] == "get_autocommit":
                    results.append({"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}})
                elif r["type"] == "close":
                    results.append({"type": "ok", "response": {"type": "close"}})
            baton = None if any(r["type"] == "close" for r in payload["requests"]) else "b-s2"
            _send_json(req_handler, 200, {"baton": baton, "base_url": None, "results": results})

        with _LocalHttpServer(handler_s2) as srv2:
            def handler_s1(req_handler, raw_body):
                payload = json.loads(raw_body.decode("utf-8"))
                results = [
                    {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                    {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                ]
                _send_json(req_handler, 200, {"baton": "b-s1", "base_url": f"{srv2.url}/tenant", "results": results})

            with _LocalHttpServer(handler_s1) as srv1:
                with HranaHttpClient(srv1.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                    client.execute("SELECT 1")
                    self.assertEqual(client.base_url, f"{srv2.url}/tenant")
                    client.execute("SELECT 2")

                self.assertEqual(len(srv1.requests), 1)
                self.assertEqual(len(srv2.requests), 2)  # SELECT 2 + close
                self.assertEqual(srv2.requests[0]["path"], "/tenant/v3/pipeline")
                self.assertEqual(json.loads(srv2.requests[0]["body"])["baton"], "b-s1")

        # Untrusted foreign host base_url must poison immediately and never send token there
        def evil_base_handler(req_handler, _raw_body):
            results = [
                {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
            ]
            _send_json(req_handler, 200, {"baton": "b-evil", "base_url": "https://attacker.example.com", "results": results})

        with _LocalHttpServer(evil_base_handler) as srv_evil:
            client = HranaHttpClient(srv_evil.url, "tok", op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaProtocolError):
                client.execute("SELECT 1")
            self.assertTrue(client.is_poisoned)
            with self.assertRaises(HranaStreamClosedError):
                client.execute("SELECT 2")
            self.assertEqual(len(srv_evil.requests), 1)

    def test_op_timeout_interrupts_request_and_closes_socket(self):
        client_disconnected = threading.Event()
        release_handler = threading.Event()

        def stalling_handler(req_handler, _raw_body):
            # Hold response without replying; detect when client closes the OS socket
            req_handler.connection.settimeout(0.05)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not release_handler.is_set():
                try:
                    data = req_handler.connection.recv(1)
                    if data == b"":
                        client_disconnected.set()
                        return
                except TimeoutError:
                    continue
                except OSError:
                    client_disconnected.set()
                    return

        with _LocalHttpServer(stalling_handler) as srv:
            client = HranaHttpClient(srv.url, "tok", op_timeout=0.15, total_timeout=1.0)
            t0 = time.monotonic()
            with self.assertRaises(HranaTimeoutError):
                client.execute("SELECT 1")
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.75)
            self.assertTrue(client.is_poisoned)
            self.assertIsNone(client._conn)
            self.assertTrue(
                client_disconnected.wait(timeout=1.5),
                "Server socket did not observe EOF/disconnect after client timeout",
            )
            # Zero automatic retries & subsequent calls rejected
            self.assertEqual(len(srv.requests), 1)
            with self.assertRaises(HranaStreamClosedError):
                client.execute("SELECT 2")
            self.assertEqual(len(srv.requests), 1)
            release_handler.set()

    def test_total_deadline_interrupts_slow_drip_and_closes_socket(self):
        server_saw_write_error = threading.Event()

        def slow_drip_handler(req_handler, _raw_body):
            req_handler.send_response(200)
            req_handler.send_header("Content-Type", "application/json")
            req_handler.send_header("Content-Length", "10000")
            req_handler.end_headers()
            try:
                for _ in range(10000):
                    req_handler.wfile.write(b" ")
                    req_handler.wfile.flush()
                    time.sleep(0.025)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                server_saw_write_error.set()

        with _LocalHttpServer(slow_drip_handler) as srv:
            # op_timeout (1.0s) > drip interval (0.025s), so only total_timeout (0.18s) can stop this
            client = HranaHttpClient(srv.url, "tok", op_timeout=1.0, total_timeout=0.18)
            t0 = time.monotonic()
            with self.assertRaises(HranaTimeoutError):
                client.execute("SELECT 1")
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.75)
            self.assertTrue(client.is_poisoned)
            self.assertIsNone(client._conn)
            self.assertTrue(
                server_saw_write_error.wait(timeout=1.5),
                "Slow-drip server did not observe closed socket after client deadline expired",
            )
            self.assertEqual(len(srv.requests), 1)

    def test_malformed_http_error_and_transport_interruption_poison_without_retry(self):
        secret = "very-secret-token-42"

        # 1. Malformed JSON
        def bad_json_handler(req_handler, _raw_body):
            raw = b"{not valid json"
            req_handler.send_response(200)
            req_handler.send_header("Content-Type", "application/json")
            req_handler.send_header("Content-Length", str(len(raw)))
            req_handler.end_headers()
            req_handler.wfile.write(raw)

        with _LocalHttpServer(bad_json_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaProtocolError):
                client.execute("SELECT 1")
            self.assertTrue(client.is_poisoned)
            self.assertEqual(len(srv.requests), 1)
            with self.assertRaises(HranaStreamClosedError):
                client.execute("SELECT 2")
            self.assertEqual(len(srv.requests), 1)

        # 2. HTTP 503 error response with token in body -> scrubbed & poisoned
        def http_503_handler(req_handler, _raw_body):
            _send_json(
                req_handler,
                503,
                {"message": f"upstream unavailable for {secret}", "code": "OVERLOADED"},
                close_conn=True,
            )

        with _LocalHttpServer(http_503_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaHttpError) as ctx:
                client.execute("SELECT 1")
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(ctx.exception.code, "OVERLOADED")
            self.assertNotIn(secret, str(ctx.exception))
            self.assertTrue(client.is_poisoned)
            self.assertEqual(len(srv.requests), 1)

        # 3. HTTP 302 redirect is never followed (prevents token leakage)
        def redirect_handler(req_handler, _raw_body):
            req_handler.send_response(302)
            req_handler.send_header("Location", "https://other.example.com/v3/pipeline")
            req_handler.send_header("Content-Length", "0")
            req_handler.end_headers()

        with _LocalHttpServer(redirect_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaHttpError) as ctx:
                client.execute("SELECT 1")
            self.assertEqual(ctx.exception.status, 302)
            self.assertTrue(client.is_poisoned)
            self.assertEqual(len(srv.requests), 1)

        # 4. Abrupt TCP drop before response headers -> HranaTransportError, no retry
        def drop_handler(req_handler, _raw_body):
            req_handler.close_connection = True
            req_handler.connection.close()

        with _LocalHttpServer(drop_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaTransportError):
                client.execute("SELECT 1")
            self.assertTrue(client.is_poisoned)
            self.assertEqual(len(srv.requests), 1)

        # 5. Unexpected baton=null poisons stream & prevents reopening a second stream
        def expire_handler(req_handler, _raw_body):
            _send_json(
                req_handler,
                200,
                {
                    "baton": None,
                    "base_url": None,
                    "results": [
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                    ],
                },
            )

        with _LocalHttpServer(expire_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(HranaStreamClosedError):
                client.execute("SELECT 1")
            self.assertTrue(client.is_poisoned)
            with self.assertRaises(HranaStreamClosedError):
                client.execute("SELECT 2")
            self.assertEqual(len(srv.requests), 1)

        # 6. Oversized response rejected & poisoned
        def huge_handler(req_handler, _raw_body):
            raw = b'{"baton":"b1","base_url":null,"results":[' + (b" " * 4096) + b"]}"
            req_handler.send_response(200)
            req_handler.send_header("Content-Type", "application/json")
            req_handler.send_header("Content-Length", str(len(raw)))
            req_handler.end_headers()
            try:
                req_handler.wfile.write(raw)
                req_handler.wfile.flush()
            except OSError:
                pass

        with _LocalHttpServer(huge_handler) as srv:
            client = HranaHttpClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0, max_response_bytes=128)
            with self.assertRaises(HranaProtocolError):
                client.execute("SELECT 1")
            self.assertTrue(client.is_poisoned)
            self.assertEqual(len(srv.requests), 1)

    def test_concurrent_request_on_same_stream_rejected_immediately(self):
        entered = threading.Event()
        release = threading.Event()

        def blocking_handler(req_handler, raw_body):
            payload = json.loads(raw_body.decode("utf-8"))
            if any(r["type"] == "close" for r in payload["requests"]):
                _send_json(req_handler, 200, {"baton": None, "base_url": None, "results": [{"type": "ok", "response": {"type": "close"}}]})
                return
            entered.set()
            release.wait(timeout=3.0)
            _send_json(
                req_handler,
                200,
                {
                    "baton": "b-1",
                    "base_url": None,
                    "results": [
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                    ],
                },
            )

        with _LocalHttpServer(blocking_handler) as srv:
            with HranaHttpClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                first_result: list[Any] = []
                first_err: list[BaseException] = []

                def worker():
                    try:
                        first_result.append(client.execute("SELECT 1"))
                    except BaseException as exc:
                        first_err.append(exc)

                t = threading.Thread(target=worker)
                t.start()
                self.assertTrue(entered.wait(timeout=2.0))

                with self.assertRaises(HranaConcurrencyError):
                    client.execute("SELECT 2")

                release.set()
                t.join(timeout=2.0)
                self.assertEqual(first_err, [])
                self.assertEqual(len(first_result), 1)
                self.assertFalse(client.is_poisoned)

            # Only SELECT 1 + close reached the server; concurrent SELECT 2 was never sent
            self.assertEqual(len(srv.requests), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

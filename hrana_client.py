"""Isolated Hrana v3 HTTP transport prototype (Python standard library only).

Implements JSON ``POST /v3/pipeline`` with:
- explicit per-socket-operation timeout and overall request deadline,
- guaranteed socket closure on timeout or transport error,
- explicit baton and ``base_url`` tracking (one stream per client instance),
- non-blocking serialization lock (no concurrent requests on one stream),
- fail-closed stream poisoning with zero automatic retries or stream reopens.

This module is a transport prototype (Milestone 5.2B.1) and intentionally does
not implement ``db.SqlClient`` yet.
"""
from __future__ import annotations

import base64
import http.client
import json
import math
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_READ_CHUNK_BYTES = 65536
_MAX_ERROR_BODY_BYTES = 65536
_MAX_ERROR_MESSAGE_CHARS = 500
_DEFAULT_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class HranaError(RuntimeError):
    """Base error raised by the Hrana v3 HTTP transport."""


class HranaConfigurationError(HranaError):
    """Raised on invalid URL, token, timeout, or transport configuration."""


class HranaStreamClosedError(HranaError):
    """Raised when attempting to use a closed or poisoned Hrana stream."""


class HranaConcurrencyError(HranaError):
    """Raised when concurrent requests are attempted on a single Hrana stream."""


class HranaTransportError(HranaError):
    """Raised on socket, TLS, or HTTP framing failures."""


class HranaTimeoutError(HranaTransportError):
    """Raised when a per-operation socket timeout or overall deadline expires."""


class HranaProtocolError(HranaError):
    """Raised when a server response violates the Hrana v3 HTTP specification."""


class HranaHttpError(HranaError):
    """Raised when the server responds with a non-200 HTTP status."""

    def __init__(self, status: int, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class HranaEndpoint:
    """Validated HTTP/HTTPS endpoint components for Hrana requests."""

    scheme: str
    host: str
    port: int
    base_path: str

    @property
    def origin(self) -> str:
        host_part = f"[{self.host}]" if ":" in self.host else self.host
        default_port = 443 if self.scheme == "https" else 80
        netloc = host_part if self.port == default_port else f"{host_part}:{self.port}"
        return f"{self.scheme}://{netloc}{self.base_path}"

    def pipeline_path(self) -> str:
        if not self.base_path:
            return "/v3/pipeline"
        return f"{self.base_path}/v3/pipeline"


@dataclass(frozen=True)
class HranaPipelineResponse:
    """Validated response from ``POST /v3/pipeline``."""

    baton: str | None
    base_url: str | None
    results: list[dict[str, Any]]
    is_autocommit: bool | None


def _scrub_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        text = text.replace(secret, "[REDACTED]")
    if len(text) > _MAX_ERROR_MESSAGE_CHARS:
        return text[:_MAX_ERROR_MESSAGE_CHARS] + "..."
    return text


def _parse_endpoint(url: str, *, allow_libsql_schemes: bool) -> HranaEndpoint:
    if not isinstance(url, str) or not url.strip():
        raise HranaConfigurationError("Hrana URL must be a non-empty string")
    raw = url.strip()
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()

    if allow_libsql_schemes and scheme in ("libsql", "turso"):
        scheme = "https"
    if scheme not in ("https", "http"):
        raise HranaConfigurationError(f"Unsupported Hrana URL scheme: {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise HranaConfigurationError(
            "Hrana URL must not contain embedded credentials; pass auth_token explicitly"
        )
    if parsed.query or parsed.fragment:
        raise HranaConfigurationError("Hrana URL must not include query or fragment parameters")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise HranaConfigurationError("Hrana URL must include a hostname")
    if scheme == "http" and hostname not in _LOOPBACK_HOSTS:
        raise HranaConfigurationError(
            f"Plaintext http:// is only permitted for loopback hosts, got {hostname!r}"
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise HranaConfigurationError(f"Invalid port in Hrana URL: {exc}") from exc
    if port is None:
        port = 443 if scheme == "https" else 80

    base_path = parsed.path.rstrip("/")
    return HranaEndpoint(scheme=scheme, host=hostname, port=port, base_path=base_path)


def encode_value(value: Any) -> dict[str, Any]:
    """Encode a Python value into a Hrana v3 JSON Value object."""
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": "1" if value else "0"}
    if isinstance(value, int):
        if value < _INT64_MIN or value > _INT64_MAX:
            raise ValueError(f"Integer value out of 64-bit signed range: {value}")
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float cannot be encoded in Hrana JSON: {value!r}")
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(value)
        return {"type": "blob", "base64": base64.b64encode(raw_bytes).decode("ascii")}
    raise TypeError(f"Unsupported Hrana parameter type: {type(value).__name__}")


def decode_value(payload: Any) -> Any:
    """Decode a Hrana v3 JSON Value object into a Python value."""
    if not isinstance(payload, Mapping):
        raise HranaProtocolError(f"Expected Hrana value object, got {type(payload).__name__}")
    val_type = payload.get("type")
    if val_type == "null":
        return None
    if val_type == "integer":
        raw = payload.get("value")
        if not isinstance(raw, str):
            raise HranaProtocolError("Hrana integer value must be a string")
        try:
            return int(raw, 10)
        except ValueError as exc:
            raise HranaProtocolError(f"Invalid Hrana integer value: {raw!r}") from exc
    if val_type == "float":
        raw = payload.get("value")
        if raw is None:
            return math.nan
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise HranaProtocolError("Hrana float value must be a number or null")
        return float(raw)
    if val_type == "text":
        raw = payload.get("value")
        if not isinstance(raw, str):
            raise HranaProtocolError("Hrana text value must be a string")
        return raw
    if val_type == "blob":
        raw = payload.get("base64")
        if not isinstance(raw, str):
            raise HranaProtocolError("Hrana blob value must contain a base64 string")
        padded = raw + ("=" * (-len(raw) % 4))
        try:
            return base64.b64decode(padded, validate=True)
        except Exception as exc:
            raise HranaProtocolError(f"Invalid Hrana base64 blob: {exc}") from exc
    raise HranaProtocolError(f"Unknown Hrana value type: {val_type!r}")


def build_execute_request(
    sql: str,
    args: Sequence[Any] = (),
    *,
    want_rows: bool = True,
) -> dict[str, Any]:
    """Build a Hrana v3 ``execute`` stream request object."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL statement must be a non-empty string")
    stmt: dict[str, Any] = {
        "sql": sql,
        "args": [encode_value(item) for item in args],
        "want_rows": bool(want_rows),
    }
    return {"type": "execute", "stmt": stmt}


def _extract_error_detail(raw_body: bytes, *, auth_token: str) -> tuple[str, str | None]:
    code: str | None = None
    message = ""
    if raw_body:
        text = raw_body[:_MAX_ERROR_BODY_BYTES].decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            message = text
        else:
            if isinstance(parsed, dict):
                if isinstance(parsed.get("message"), str):
                    message = parsed["message"]
                elif isinstance(parsed.get("error"), str):
                    message = parsed["error"]
                elif isinstance(parsed.get("error"), dict) and isinstance(
                    parsed["error"].get("message"), str
                ):
                    message = parsed["error"]["message"]
                    if isinstance(parsed["error"].get("code"), str):
                        code = parsed["error"]["code"]
                if code is None and isinstance(parsed.get("code"), str):
                    code = parsed["code"]
            else:
                message = text
    return _scrub_secret(message, auth_token), code


class HranaHttpClient:
    """Minimal, fail-closed Hrana v3 HTTP client over ``http.client``.

    One instance owns at most one server-side stream (baton) and never
    automatically replays requests or opens a replacement stream after failure.
    """

    def __init__(
        self,
        url: str,
        auth_token: str,
        *,
        op_timeout: float = 5.0,
        total_timeout: float = 10.0,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        allowed_base_hosts: Sequence[str] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._endpoint = _parse_endpoint(url, allow_libsql_schemes=True)
        if not isinstance(auth_token, str) or not auth_token.strip():
            raise HranaConfigurationError("Hrana auth_token must be a non-empty string")
        if not isinstance(op_timeout, (int, float)) or isinstance(op_timeout, bool) or not math.isfinite(op_timeout) or op_timeout <= 0:
            raise HranaConfigurationError("op_timeout must be a finite positive number")
        if not isinstance(total_timeout, (int, float)) or isinstance(total_timeout, bool) or not math.isfinite(total_timeout) or total_timeout <= 0:
            raise HranaConfigurationError("total_timeout must be a finite positive number")
        if not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool) or max_response_bytes <= 0:
            raise HranaConfigurationError("max_response_bytes must be a positive integer")

        self._auth_token = auth_token.strip()
        self._op_timeout = float(op_timeout)
        self._total_timeout = float(total_timeout)
        self._max_response_bytes = max_response_bytes
        self._ssl_context = ssl_context or ssl.create_default_context()

        hosts = {self._endpoint.host}
        if allowed_base_hosts is not None:
            for host in allowed_base_hosts:
                cleaned = host.strip().lower()
                if cleaned:
                    hosts.add(cleaned)
        self._allowed_base_hosts = frozenset(hosts)

        self._lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None
        self._baton: str | None = None
        self._stream_opened = False
        self._is_autocommit: bool | None = True
        self._poisoned = False
        self._poison_reason: str | None = None
        self._closed = False

    @property
    def base_url(self) -> str:
        return self._endpoint.origin

    @property
    def baton(self) -> str | None:
        return self._baton

    @property
    def is_autocommit(self) -> bool | None:
        return self._is_autocommit

    @property
    def is_poisoned(self) -> bool:
        return self._poisoned

    @property
    def poison_reason(self) -> str | None:
        return self._poison_reason

    @property
    def is_closed(self) -> bool:
        return self._closed

    def __repr__(self) -> str:
        return (
            f"HranaHttpClient(base_url={self._endpoint.origin!r}, "
            f"closed={self._closed!r}, poisoned={self._poisoned!r})"
        )

    def _close_http_connection(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is None:
            return
        sock = getattr(conn, "sock", None)
        try:
            conn.close()
        except Exception:
            pass
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def _poison(self, reason: str) -> None:
        self._poisoned = True
        self._poison_reason = reason
        self._baton = None
        self._is_autocommit = None
        self._close_http_connection()

    def poison(self, reason: str) -> None:
        """Mark the stream permanently unusable and close its socket without sending close."""
        self._poison(reason)

    def _require_usable(self) -> None:
        if self._poisoned:
            raise HranaStreamClosedError(
                f"Hrana client is poisoned and unusable: {self._poison_reason}"
            )
        if self._closed:
            raise HranaStreamClosedError("Hrana client is closed")

    def _get_or_create_connection(self, step_timeout: float) -> http.client.HTTPConnection:
        if self._conn is not None:
            self._conn.timeout = step_timeout
            if self._conn.sock is not None:
                self._conn.sock.settimeout(step_timeout)
            return self._conn

        if self._endpoint.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self._endpoint.host,
                self._endpoint.port,
                timeout=step_timeout,
                context=self._ssl_context,
            )
        else:
            conn = http.client.HTTPConnection(
                self._endpoint.host,
                self._endpoint.port,
                timeout=step_timeout,
            )
        self._conn = conn
        return conn

    def _apply_base_url(self, new_base_url: str) -> None:
        try:
            new_endpoint = _parse_endpoint(new_base_url, allow_libsql_schemes=False)
        except HranaConfigurationError as exc:
            self._poison(f"Server returned invalid base_url: {exc}")
            raise HranaProtocolError(f"Server returned invalid base_url: {exc}") from exc

        if new_endpoint.host not in self._allowed_base_hosts:
            self._poison(f"Server returned untrusted base_url host: {new_endpoint.host!r}")
            raise HranaProtocolError(
                f"Refusing untrusted base_url host {new_endpoint.host!r}"
            )

        if new_endpoint != self._endpoint:
            self._endpoint = new_endpoint
            self._close_http_connection()

    def _read_response_bounded(
        self,
        conn: http.client.HTTPConnection,
        resp: http.client.HTTPResponse,
        *,
        deadline: float,
        max_bytes: int,
        op_timeout: float,
    ) -> bytes:
        chunks: list[bytes] = []
        total_read = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Hrana request exceeded total deadline")
            step_timeout = min(op_timeout, remaining)
            sock = getattr(conn, "sock", None)
            if sock is not None:
                sock.settimeout(step_timeout)
            chunk = resp.read1(_READ_CHUNK_BYTES)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_bytes:
                raise HranaProtocolError(
                    f"Hrana response exceeded maximum allowed size ({max_bytes} bytes)"
                )
            chunks.append(chunk)
        return b"".join(chunks)

    def _post_pipeline(
        self,
        payload: dict[str, Any],
        *,
        op_timeout: float,
        total_timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        body_bytes = json.dumps(payload, allow_nan=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._auth_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        deadline = time.monotonic() + total_timeout
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Hrana request exceeded total deadline")
        step_timeout = min(op_timeout, remaining)

        conn = self._get_or_create_connection(step_timeout)
        conn.request("POST", self._endpoint.pipeline_path(), body=body_bytes, headers=headers)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Hrana request exceeded total deadline")
        if conn.sock is not None:
            conn.sock.settimeout(min(op_timeout, remaining))

        resp = conn.getresponse()
        status = int(resp.status)
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        max_bytes = self._max_response_bytes if status == 200 else _MAX_ERROR_BODY_BYTES
        raw_body = self._read_response_bounded(
            conn,
            resp,
            deadline=deadline,
            max_bytes=max_bytes,
            op_timeout=op_timeout,
        )
        if resp.will_close:
            self._close_http_connection()
        return status, resp_headers, raw_body

    def pipeline(
        self,
        requests: Sequence[dict[str, Any]],
        *,
        track_autocommit: bool = True,
    ) -> HranaPipelineResponse:
        """Send a single ``POST /v3/pipeline`` request on this stream."""
        if not self._lock.acquire(blocking=False):
            raise HranaConcurrencyError(
                "Concurrent requests on a single Hrana stream are not permitted"
            )
        try:
            self._require_usable()
            reqs = [dict(r) for r in requests]
            has_close = any(r.get("type") == "close" for r in reqs)
            if track_autocommit and not has_close:
                reqs.append({"type": "get_autocommit"})

            payload = {"baton": self._baton, "requests": reqs}
            try:
                status, _headers, raw_body = self._post_pipeline(
                    payload,
                    op_timeout=self._op_timeout,
                    total_timeout=self._total_timeout,
                )
            except TimeoutError as exc:
                self._poison("HTTP request timed out")
                raise HranaTimeoutError(
                    _scrub_secret(str(exc) or "Hrana HTTP request timed out", self._auth_token)
                ) from exc
            except HranaProtocolError as exc:
                self._poison(str(exc))
                raise
            except (http.client.HTTPException, OSError) as exc:
                self._poison(f"HTTP transport failure: {type(exc).__name__}")
                raise HranaTransportError(
                    _scrub_secret(f"Hrana transport error: {exc}", self._auth_token)
                ) from exc

            if status != 200:
                detail, code = _extract_error_detail(raw_body, auth_token=self._auth_token)
                msg = f"Hrana HTTP status {status}" + (f": {detail}" if detail else "")
                self._poison(f"HTTP status {status}")
                raise HranaHttpError(status, msg, code=code)

            try:
                parsed = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                self._poison("Malformed JSON response")
                raise HranaProtocolError(f"Malformed JSON in Hrana pipeline response: {exc}") from exc

            if not isinstance(parsed, dict):
                self._poison("Pipeline response is not a JSON object")
                raise HranaProtocolError("Hrana pipeline response must be a JSON object")

            resp_baton = parsed.get("baton")
            if resp_baton is not None and not isinstance(resp_baton, str):
                self._poison("Invalid baton type in response")
                raise HranaProtocolError("Hrana response 'baton' must be a string or null")

            resp_base_url = parsed.get("base_url")
            if resp_base_url is not None and not isinstance(resp_base_url, str):
                self._poison("Invalid base_url type in response")
                raise HranaProtocolError("Hrana response 'base_url' must be a string or null")

            raw_results = parsed.get("results")
            if not isinstance(raw_results, list) or len(raw_results) != len(reqs):
                self._poison("Pipeline results length mismatch")
                raise HranaProtocolError(
                    f"Expected {len(reqs)} pipeline results, got "
                    f"{len(raw_results) if isinstance(raw_results, list) else type(raw_results).__name__}"
                )

            validated_results: list[dict[str, Any]] = []
            for req_obj, res_obj in zip(reqs, raw_results):
                if not isinstance(res_obj, dict):
                    self._poison("Non-object pipeline result item")
                    raise HranaProtocolError("Each Hrana pipeline result must be a JSON object")
                res_type = res_obj.get("type")
                if res_type == "ok":
                    inner = res_obj.get("response")
                    if not isinstance(inner, dict) or inner.get("type") != req_obj.get("type"):
                        self._poison("Mismatched pipeline ok response type")
                        raise HranaProtocolError(
                            f"Expected ok response of type {req_obj.get('type')!r}, got {inner!r}"
                        )
                elif res_type == "error":
                    err_obj = res_obj.get("error")
                    if not isinstance(err_obj, dict) or not isinstance(err_obj.get("message"), str):
                        self._poison("Malformed pipeline error object")
                        raise HranaProtocolError("Hrana error result must contain a message string")
                else:
                    self._poison(f"Unknown pipeline result type: {res_type!r}")
                    raise HranaProtocolError(f"Unknown Hrana result type: {res_type!r}")
                validated_results.append(res_obj)

            if resp_base_url is not None:
                self._apply_base_url(resp_base_url)

            autocommit: bool | None = self._is_autocommit
            if track_autocommit and not has_close:
                ac_res = validated_results.pop()
                if ac_res["type"] == "error":
                    self._poison("get_autocommit returned error")
                    raise HranaProtocolError(
                        _scrub_secret(ac_res["error"]["message"], self._auth_token)
                    )
                ac_val = ac_res["response"].get("is_autocommit")
                if not isinstance(ac_val, bool):
                    self._poison("Invalid is_autocommit value")
                    raise HranaProtocolError("Hrana get_autocommit response missing boolean is_autocommit")
                autocommit = ac_val
                self._is_autocommit = autocommit

            self._stream_opened = True
            self._baton = resp_baton

            if has_close:
                self._closed = True
                self._baton = None
                self._close_http_connection()
            elif resp_baton is None:
                self._poison("Server closed Hrana stream (returned baton=null)")
                raise HranaStreamClosedError(
                    "Server closed Hrana stream unexpectedly (baton=null)"
                )

            return HranaPipelineResponse(
                baton=resp_baton,
                base_url=resp_base_url,
                results=validated_results,
                is_autocommit=autocommit,
            )
        finally:
            self._lock.release()

    def execute(
        self,
        sql: str,
        args: Sequence[Any] = (),
        *,
        want_rows: bool = True,
        track_autocommit: bool = True,
    ) -> HranaPipelineResponse:
        """Convenience wrapper executing a single SQL statement via ``pipeline()``."""
        req = build_execute_request(sql, args, want_rows=want_rows)
        return self.pipeline([req], track_autocommit=track_autocommit)

    def close(self) -> None:
        """Idempotently close the stream (if healthy) and underlying socket."""
        if self._closed:
            return
        if not self._lock.acquire(blocking=False):
            # Best-effort socket teardown even if another call is stuck; mark closed.
            self._closed = True
            self._close_http_connection()
            return
        try:
            if self._closed:
                return
            should_send_close = (not self._poisoned) and (self._baton is not None)
            if should_send_close:
                try:
                    close_timeout = min(self._op_timeout, 1.0)
                    self._post_pipeline(
                        {"baton": self._baton, "requests": [{"type": "close"}]},
                        op_timeout=close_timeout,
                        total_timeout=close_timeout,
                    )
                except Exception:
                    pass
            self._closed = True
            self._baton = None
            self._is_autocommit = None
            self._close_http_connection()
        finally:
            self._lock.release()

    def __enter__(self) -> "HranaHttpClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

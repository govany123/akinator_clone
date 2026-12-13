"""SqlClient adapter backed by the stdlib-only Hrana v3 HTTP transport."""
from __future__ import annotations

import ssl
from contextlib import contextmanager
from typing import Any, Iterator, Mapping, Sequence

from db import (
    DatabaseConfigurationError,
    DatabaseError,
    IntegrityConstraintError,
    OperationalLockError,
    StatementResult,
)
from hrana_client import (
    HranaConcurrencyError,
    HranaConfigurationError,
    HranaError,
    HranaHttpClient,
    HranaHttpError,
    HranaPipelineResponse,
    HranaProtocolError,
    HranaStreamClosedError,
    HranaTimeoutError,
    HranaTransportError,
    build_execute_request,
    decode_value,
)

_VALID_TX_MODES = frozenset({"DEFERRED", "IMMEDIATE", "EXCLUSIVE"})
_MAX_MSG_CHARS = 500


def _first_sql_keyword(sql: str) -> str:
    """Return the first SQL keyword uppercased, skipping whitespace and SQL comments."""
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] not in ("\r", "\n"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        break
    j = i
    while j < n and (sql[j].isalpha() or sql[j] == "_"):
        j += 1
    return sql[i:j].upper()


def _is_insert_or_replace(sql: str) -> bool:
    return _first_sql_keyword(sql) in ("INSERT", "REPLACE")


def _scrub(text: str, secret: str) -> str:
    if secret and secret in text:
        text = text.replace(secret, "[REDACTED]")
    if len(text) > _MAX_MSG_CHARS:
        return text[:_MAX_MSG_CHARS] + "..."
    return text


def _translate_statement_error(err_obj: Mapping[str, Any], *, auth_token: str) -> DatabaseError:
    raw_msg = str(err_obj.get("message") or "Hrana statement error")
    msg = _scrub(raw_msg, auth_token)
    raw_code = err_obj.get("code")
    code = raw_code.upper() if isinstance(raw_code, str) else ""
    lower = raw_msg.lower()

    if code.startswith("SQLITE_CONSTRAINT") or any(
        needle in lower
        for needle in (
            "constraint",
            "unique",
            "foreign key",
            "not null",
            "primary key",
        )
    ):
        return IntegrityConstraintError(msg)

    if (
        code.startswith("SQLITE_BUSY")
        or code.startswith("SQLITE_LOCKED")
        or any(
            needle in lower
            for needle in (
                "database is locked",
                "database table is locked",
                "sqlite_busy",
                "sqlite_locked",
                "locked",
                "busy",
            )
        )
    ):
        return OperationalLockError(msg)

    return DatabaseError(msg)


def _translate_hrana_error(exc: HranaError, *, auth_token: str) -> DatabaseError:
    msg = _scrub(str(exc) or type(exc).__name__, auth_token)
    if isinstance(exc, HranaConfigurationError):
        return DatabaseConfigurationError(msg)
    if isinstance(exc, HranaTimeoutError):
        return DatabaseError(f"Hrana request timed out: {msg}")
    if isinstance(exc, HranaConcurrencyError):
        return DatabaseError(msg)
    if isinstance(exc, HranaStreamClosedError):
        return DatabaseError(msg)
    if isinstance(exc, HranaHttpError):
        return DatabaseError(msg)
    if isinstance(exc, HranaProtocolError):
        return DatabaseError(msg)
    if isinstance(exc, HranaTransportError):
        return DatabaseError(msg)
    return DatabaseError(msg)


def _parse_stmt_result(sql: str, result_obj: Any) -> StatementResult:
    if not isinstance(result_obj, Mapping):
        raise HranaProtocolError("Hrana execute result must be a JSON object")
    cols = result_obj.get("cols")
    raw_rows = result_obj.get("rows")
    if not isinstance(cols, list) or not isinstance(raw_rows, list):
        raise HranaProtocolError("Hrana execute result missing 'cols' or 'rows' list")

    if len(cols) > 0:
        decoded_rows: list[tuple[Any, ...]] = []
        for row in raw_rows:
            if not isinstance(row, list):
                raise HranaProtocolError("Each Hrana result row must be a JSON array")
            decoded_rows.append(tuple(decode_value(val) for val in row))
        # Per HRANA_3_SPEC, affected_row_count and last_insert_rowid are undefined
        # for statements returning columns; match DB-API / SQLiteSqlClient semantics.
        return StatementResult(rows=decoded_rows, rowcount=-1, lastrowid=None)

    raw_affected = result_obj.get("affected_row_count", 0)
    if isinstance(raw_affected, bool) or not isinstance(raw_affected, int) or raw_affected < 0:
        raise HranaProtocolError(f"Invalid affected_row_count in Hrana result: {raw_affected!r}")

    lastrowid: int | None = None
    if _is_insert_or_replace(sql):
        raw_rowid = result_obj.get("last_insert_rowid")
        if raw_rowid is not None:
            if isinstance(raw_rowid, str):
                try:
                    parsed_id = int(raw_rowid, 10)
                except ValueError as exc:
                    raise HranaProtocolError(
                        f"Invalid last_insert_rowid string in Hrana result: {raw_rowid!r}"
                    ) from exc
            elif isinstance(raw_rowid, int) and not isinstance(raw_rowid, bool):
                parsed_id = raw_rowid
            else:
                raise HranaProtocolError(
                    f"Invalid last_insert_rowid type in Hrana result: {type(raw_rowid).__name__}"
                )
            if parsed_id != 0:
                lastrowid = parsed_id

    return StatementResult(rows=[], rowcount=raw_affected, lastrowid=lastrowid)


class HranaSqlClient:
    """db.SqlClient implementation backed by HranaHttpClient (Hrana v3 JSON pipeline).

    Guarantees:
    - Enforces and verifies ``PRAGMA foreign_keys = ON`` outside any transaction
      during connection bootstrap before any application SQL can run.
    - One server stream per client instance; poisoned or closed clients never
      reconnect or replay statements.
    - Explicit non-nested transaction lifecycle verified via server ``get_autocommit``.
    """

    def __init__(
        self,
        url: str,
        auth_token: str,
        *,
        op_timeout: float = 5.0,
        total_timeout: float = 10.0,
        max_response_bytes: int = 8 * 1024 * 1024,
        allowed_base_hosts: Sequence[str] | None = None,
        ssl_context: ssl.SSLContext | None = None,
        transport: HranaHttpClient | None = None,
        owns_transport: bool = True,
    ) -> None:
        if not isinstance(auth_token, str) or not auth_token.strip():
            raise DatabaseConfigurationError("Hrana auth_token must be a non-empty string")
        self._auth_token = auth_token.strip()
        self._owns_transport = bool(owns_transport)
        self._in_explicit_tx = False
        self._fk_verified = False
        self._closed = False

        if transport is not None:
            self._transport = transport
        else:
            try:
                self._transport = HranaHttpClient(
                    url,
                    self._auth_token,
                    op_timeout=op_timeout,
                    total_timeout=total_timeout,
                    max_response_bytes=max_response_bytes,
                    allowed_base_hosts=allowed_base_hosts,
                    ssl_context=ssl_context,
                )
            except HranaError as exc:
                raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

        self._cache_key = f"hrana:{self._transport.base_url}"

        try:
            self._bootstrap_foreign_keys()
        except Exception:
            self.close()
            raise

    def _bootstrap_foreign_keys(self) -> None:
        """Enable and verify PRAGMA foreign_keys = ON strictly outside a transaction."""
        reqs = [
            build_execute_request("PRAGMA foreign_keys = ON", want_rows=False),
            build_execute_request("PRAGMA foreign_keys", want_rows=True),
        ]
        try:
            resp = self._transport.pipeline(reqs, track_autocommit=True)
        except HranaError as exc:
            raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

        if resp.is_autocommit is not True:
            self._transport.poison("Foreign-key bootstrap executed inside an active transaction")
            raise DatabaseConfigurationError(
                "PRAGMA foreign_keys bootstrap must execute outside an active transaction"
            )

        enable_res, check_res = resp.results[0], resp.results[1]
        if enable_res["type"] == "error":
            self._transport.poison("PRAGMA foreign_keys = ON failed")
            raise DatabaseConfigurationError(
                f"Failed to enable PRAGMA foreign_keys: "
                f"{_scrub(enable_res['error']['message'], self._auth_token)}"
            )
        if check_res["type"] == "error":
            self._transport.poison("PRAGMA foreign_keys verification failed")
            raise DatabaseConfigurationError(
                f"Failed to verify PRAGMA foreign_keys: "
                f"{_scrub(check_res['error']['message'], self._auth_token)}"
            )

        try:
            parsed = _parse_stmt_result("PRAGMA foreign_keys", check_res["response"].get("result"))
        except HranaProtocolError as exc:
            self._transport.poison(str(exc))
            raise DatabaseConfigurationError(
                f"Malformed PRAGMA foreign_keys verification result: {exc}"
            ) from exc

        if not parsed.rows or not parsed.rows[0] or parsed.rows[0][0] != 1:
            self._transport.poison("PRAGMA foreign_keys verification did not return 1")
            raise DatabaseConfigurationError(
                f"PRAGMA foreign_keys verification failed; expected 1, got {parsed.rows!r}"
            )

        self._fk_verified = True

    @property
    def cache_key(self) -> str:
        return self._cache_key

    @property
    def in_transaction(self) -> bool:
        if self._closed or self._transport.is_closed or self._transport.is_poisoned:
            return False
        return self._transport.is_autocommit is False

    @property
    def is_poisoned(self) -> bool:
        return self._transport.is_poisoned

    @property
    def poison_reason(self) -> str | None:
        return self._transport.poison_reason

    @property
    def is_closed(self) -> bool:
        return self._closed or self._transport.is_closed

    @property
    def foreign_keys_verified(self) -> bool:
        return self._fk_verified

    def __repr__(self) -> str:
        return (
            f"HranaSqlClient(cache_key={self._cache_key!r}, "
            f"closed={self.is_closed!r}, poisoned={self.is_poisoned!r})"
        )

    def _require_usable(self) -> None:
        if self._transport.is_poisoned:
            raise DatabaseError(
                f"Hrana connection is poisoned and unusable: {self._transport.poison_reason}"
            )
        if self._closed or self._transport.is_closed:
            raise DatabaseError("Hrana connection is closed")
        if not self._fk_verified:
            raise DatabaseConfigurationError("Hrana connection has not verified PRAGMA foreign_keys")

    def _send_single(
        self,
        sql: str,
        params: Sequence[Any] = (),
        *,
        want_rows: bool = True,
    ) -> tuple[StatementResult, HranaPipelineResponse]:
        self._require_usable()
        try:
            req = build_execute_request(sql, params, want_rows=want_rows)
        except (ValueError, TypeError) as exc:
            raise DatabaseError(_scrub(str(exc), self._auth_token)) from exc

        try:
            resp = self._transport.pipeline([req], track_autocommit=True)
        except HranaError as exc:
            raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

        item = resp.results[0]
        if item["type"] == "error":
            if self._in_explicit_tx and resp.is_autocommit is not False:
                self._transport.poison("Server dropped transaction state after statement error")
            raise _translate_statement_error(item["error"], auth_token=self._auth_token)

        if self._in_explicit_tx and resp.is_autocommit is not False:
            self._transport.poison("Transaction ended unexpectedly on server during statement")
            raise DatabaseError("Hrana transaction state was lost on server")

        try:
            stmt_result = _parse_stmt_result(sql, item["response"].get("result"))
        except HranaProtocolError as exc:
            self._transport.poison(str(exc))
            raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

        return stmt_result, resp

    def run(self, sql: str, params: Sequence[Any] = ()) -> StatementResult:
        result, _resp = self._send_single(sql, params, want_rows=True)
        return result

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None:
        result, _resp = self._send_single(sql, params, want_rows=True)
        return result.rows[0] if result.rows else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        result, _resp = self._send_single(sql, params, want_rows=True)
        return result.rows

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["HranaSqlClient"]:
        self._require_usable()
        tx_mode = mode.upper()
        if tx_mode not in _VALID_TX_MODES:
            raise ValueError(f"Unsupported transaction mode: {mode}")
        if self._in_explicit_tx or self.in_transaction:
            raise RuntimeError("Nested transactions are not supported")

        begin_req = build_execute_request(f"BEGIN {tx_mode}", want_rows=False)
        try:
            begin_resp = self._transport.pipeline([begin_req], track_autocommit=True)
        except HranaError as exc:
            raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

        begin_item = begin_resp.results[0]
        if begin_item["type"] == "error":
            raise _translate_statement_error(begin_item["error"], auth_token=self._auth_token)
        if begin_resp.is_autocommit is not False:
            self._transport.poison("Server did not enter transaction after BEGIN")
            raise DatabaseError("Hrana connection did not enter transaction after BEGIN")

        self._in_explicit_tx = True
        try:
            yield self
        except BaseException:
            if not self.is_poisoned and not self.is_closed:
                if not self.in_transaction:
                    self._transport.poison("Transaction state lost before ROLLBACK")
                else:
                    try:
                        rb_resp = self._transport.pipeline(
                            [build_execute_request("ROLLBACK", want_rows=False)],
                            track_autocommit=True,
                        )
                    except Exception:
                        self._transport.poison("Failed to roll back transaction cleanly")
                    else:
                        if rb_resp.results[0]["type"] == "error" or rb_resp.is_autocommit is not True:
                            self._transport.poison("ROLLBACK failed or left transaction open")
            self._in_explicit_tx = False
            raise
        else:
            if self.is_poisoned:
                self._in_explicit_tx = False
                raise DatabaseError(
                    f"Hrana connection is poisoned and cannot commit: {self.poison_reason}"
                )
            if self.is_closed:
                self._in_explicit_tx = False
                raise DatabaseError("Hrana connection was closed before COMMIT")
            if not self.in_transaction:
                self._transport.poison("Transaction state lost before COMMIT")
                self._in_explicit_tx = False
                raise DatabaseError("Hrana transaction state was lost before COMMIT")

            commit_req = build_execute_request("COMMIT", want_rows=False)
            try:
                commit_resp = self._transport.pipeline([commit_req], track_autocommit=True)
            except HranaError as exc:
                self._transport.poison("Fatal error during COMMIT; transaction outcome indeterminate")
                self._in_explicit_tx = False
                raise _translate_hrana_error(exc, auth_token=self._auth_token) from exc

            commit_item = commit_resp.results[0]
            if commit_item["type"] == "error":
                self._transport.poison("COMMIT returned statement error")
                self._in_explicit_tx = False
                raise _translate_statement_error(commit_item["error"], auth_token=self._auth_token)
            if commit_resp.is_autocommit is not True:
                self._transport.poison("Connection remained in transaction after COMMIT")
                self._in_explicit_tx = False
                raise DatabaseError("Hrana connection remained in transaction after COMMIT")

            self._in_explicit_tx = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._in_explicit_tx = False
        if self._owns_transport:
            self._transport.close()

    def __enter__(self) -> "HranaSqlClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

"""Local loopback tests for HranaSqlClient (Milestone 5.2B.2).

Uses an in-process SQLite-backed Hrana v3 JSON ``/v3/pipeline`` server bound to
``127.0.0.1:0`` (real OS sockets, zero cloud traffic, zero credentials).
"""
from __future__ import annotations

import http.server
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from typing import Any, Callable

from db import (
    DatabaseConfigurationError,
    DatabaseError,
    IntegrityConstraintError,
    OperationalLockError,
    SQLiteSqlClient,
    SqlClient,
    StatementResult,
)
from hrana_client import decode_value, encode_value
from hrana_sql_client import HranaSqlClient
from migrations import apply_migrations
from sqlite_repositories import (
    SQLiteGameSessionRepository,
    SQLiteKnowledgeBaseRepository,
    SQLiteProposalRepository,
    SQLiteReviewAuditRepository,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


class SqliteHranaServer:
    """In-process Hrana v3 ``POST /v3/pipeline`` test server backed by SQLite."""

    def __init__(
        self,
        db_path: str = ":memory:",
        *,
        fault_hook: Callable[[dict[str, Any], http.server.BaseHTTPRequestHandler], bool] | None = None,
        shared_connection: bool | None = None,
    ) -> None:
        self.db_path = db_path
        self._fault_hook = fault_hook
        # For :memory:, share one sqlite3 connection per baton (or one shared across batons if requested)
        self._shared_connection = (db_path == ":memory:") if shared_connection is None else shared_connection
        self._shared_conn: sqlite3.Connection | None = (
            sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
            if self._shared_connection
            else None
        )
        self._streams: dict[str, sqlite3.Connection] = {}
        self._baton_seq = 0
        self._lock = threading.Lock()
        self.request_log: list[dict[str, Any]] = []
        self.sql_log: list[str] = []

        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                with outer._lock:
                    outer.request_log.append(
                        {
                            "path": self.path,
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "payload": payload,
                        }
                    )
                    for req in payload.get("requests", []):
                        if req.get("type") == "execute" and isinstance(req.get("stmt"), dict):
                            outer.sql_log.append(str(req["stmt"].get("sql", "")))

                if outer._fault_hook is not None and outer._fault_hook(payload, self):
                    return

                outer._handle_pipeline(payload, self)

        class _QuietServer(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                return

        self._server = _QuietServer(("127.0.0.1", 0), _Handler)
        self.host, self.port = self._server.server_address
        self.url = f"http://{self.host}:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def _get_stream_conn(self, baton: str | None) -> tuple[str, sqlite3.Connection]:
        if baton is None:
            self._baton_seq += 1
            new_baton = f"baton-{self._baton_seq}"
            if self._shared_connection:
                assert self._shared_conn is not None
                conn = self._shared_conn
            else:
                conn = sqlite3.connect(self.db_path, isolation_level=None, check_same_thread=False)
            self._streams[new_baton] = conn
            return new_baton, conn

        conn = self._streams.pop(baton, None)
        if conn is None:
            raise KeyError(f"Unknown or expired baton: {baton}")
        self._baton_seq += 1
        next_baton = f"baton-{self._baton_seq}"
        self._streams[next_baton] = conn
        return next_baton, conn

    def expire_all_streams(self) -> None:
        """Simulate server-side idle expiry (rolling back any open transaction)."""
        with self._lock:
            for conn in list(self._streams.values()):
                if conn.in_transaction:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                if not self._shared_connection:
                    try:
                        conn.close()
                    except Exception:
                        pass
            self._streams.clear()

    def _send_json(self, handler: http.server.BaseHTTPRequestHandler, status: int, body: Any) -> None:
        raw = json.dumps(body).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        try:
            handler.wfile.write(raw)
            handler.wfile.flush()
        except OSError:
            pass

    def _handle_pipeline(self, payload: dict[str, Any], handler: http.server.BaseHTTPRequestHandler) -> None:
        in_baton = payload.get("baton")
        reqs = payload.get("requests") or []
        with self._lock:
            try:
                next_baton, conn = self._get_stream_conn(in_baton)
            except KeyError as exc:
                self._send_json(handler, 400, {"message": str(exc), "code": "STREAM_EXPIRED"})
                return

            results: list[dict[str, Any]] = []
            closed = False
            for req in reqs:
                rtype = req.get("type")
                if rtype == "close":
                    closed = True
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    self._streams.pop(next_baton, None)
                    if not self._shared_connection:
                        conn.close()
                    results.append({"type": "ok", "response": {"type": "close"}})
                elif rtype == "get_autocommit":
                    results.append(
                        {
                            "type": "ok",
                            "response": {
                                "type": "get_autocommit",
                                "is_autocommit": not bool(conn.in_transaction),
                            },
                        }
                    )
                elif rtype == "execute":
                    stmt = req["stmt"]
                    sql = stmt["sql"]
                    raw_args = stmt.get("args") or []
                    py_args = tuple(decode_value(v) for v in raw_args)
                    want_rows = stmt.get("want_rows", True)
                    try:
                        cur = conn.execute(sql, py_args)
                        if cur.description is not None:
                            cols = [{"name": col[0], "decltype": None} for col in cur.description]
                            rows = (
                                [[encode_value(cell) for cell in row] for row in cur.fetchall()]
                                if want_rows
                                else []
                            )
                            affected = 0
                            last_id = None
                        else:
                            cols = []
                            rows = []
                            affected = max(0, int(cur.rowcount))
                            last_id = str(cur.lastrowid) if cur.lastrowid else None
                        results.append(
                            {
                                "type": "ok",
                                "response": {
                                    "type": "execute",
                                    "result": {
                                        "cols": cols,
                                        "rows": rows,
                                        "affected_row_count": affected,
                                        "last_insert_rowid": last_id,
                                    },
                                },
                            }
                        )
                    except sqlite3.IntegrityError as exc:
                        results.append(
                            {
                                "type": "error",
                                "error": {"message": str(exc), "code": "SQLITE_CONSTRAINT"},
                            }
                        )
                    except sqlite3.OperationalError as exc:
                        msg = str(exc)
                        code = "SQLITE_BUSY" if ("locked" in msg.lower() or "busy" in msg.lower()) else "SQLITE_ERROR"
                        results.append({"type": "error", "error": {"message": msg, "code": code}})
                    except sqlite3.Error as exc:
                        results.append({"type": "error", "error": {"message": str(exc), "code": "SQLITE_ERROR"}})
                else:
                    results.append(
                        {"type": "error", "error": {"message": f"Unsupported request type {rtype!r}"}}
                    )

            out_baton = None if closed else next_baton
            self._send_json(handler, 200, {"baton": out_baton, "base_url": None, "results": results})

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
        with self._lock:
            for conn in list(self._streams.values()):
                if not self._shared_connection:
                    try:
                        conn.close()
                    except Exception:
                        pass
            self._streams.clear()
            if self._shared_conn is not None:
                self._shared_conn.close()
                self._shared_conn = None

    def __enter__(self) -> "SqliteHranaServer":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class HranaSqlClientTests(unittest.TestCase):
    def test_protocol_compatibility_cache_key_and_secret_redaction(self):
        secret = "hrana-secret-jwt-999"
        with SqliteHranaServer(":memory:") as srv:
            with HranaSqlClient(srv.url, secret, op_timeout=2.0, total_timeout=4.0) as client:
                self.assertIsInstance(client, SqlClient)
                self.assertEqual(client.cache_key, f"hrana:{srv.url}")
                self.assertNotIn(secret, client.cache_key)
                self.assertNotIn(secret, repr(client))
                self.assertFalse(client.in_transaction)
                self.assertTrue(client.foreign_keys_verified)
                # First request MUST be the FK bootstrap outside any transaction
                self.assertEqual(srv.sql_log[:2], ["PRAGMA foreign_keys = ON", "PRAGMA foreign_keys"])

    def test_crud_all_value_types_rowcount_and_lastrowid(self):
        with SqliteHranaServer(":memory:") as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                client.run(
                    "CREATE TABLE items ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "title TEXT NOT NULL, "
                    "big_num INTEGER, "
                    "score REAL, "
                    "payload BLOB, "
                    "note TEXT)"
                )
                big = 9007199254740993  # > 2^53 (must survive string encoding)
                ins = client.run(
                    "INSERT INTO items (title, big_num, score, payload, note) VALUES (?, ?, ?, ?, ?)",
                    ("أحمد", big, 0.75, b"\x00\x01\xff", None),
                )
                self.assertIsInstance(ins, StatementResult)
                self.assertEqual(ins.rows, [])
                self.assertEqual(ins.rowcount, 1)
                self.assertEqual(ins.lastrowid, 1)

                ins2 = client.run(
                    "/* leading comment */ INSERT INTO items (title, big_num, score, payload, note) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("Beta", -5, 1.5, bytearray(b"abc"), "note"),
                )
                self.assertEqual(ins2.lastrowid, 2)
                self.assertEqual(ins2.rowcount, 1)

                sel = client.run("SELECT id, title, big_num, score, payload, note FROM items WHERE id = ?", (1,))
                self.assertEqual(sel.rowcount, -1)
                self.assertIsNone(sel.lastrowid)
                self.assertEqual(sel.rows, [(1, "أحمد", big, 0.75, b"\x00\x01\xff", None)])

                self.assertEqual(
                    client.fetchone("SELECT title, payload FROM items WHERE id = ?", (2,)),
                    ("Beta", b"abc"),
                )
                self.assertIsNone(client.fetchone("SELECT id FROM items WHERE id = ?", (999,)))
                self.assertEqual(
                    client.fetchall("SELECT id, title FROM items ORDER BY id"),
                    [(1, "أحمد"), (2, "Beta")],
                )

                upd = client.run("UPDATE items SET note = ?", ("updated",))
                self.assertEqual(upd.rows, [])
                self.assertEqual(upd.rowcount, 2)
                self.assertIsNone(upd.lastrowid)

                dele = client.run("DELETE FROM items WHERE id = ?", (1,))
                self.assertEqual(dele.rowcount, 1)
                self.assertIsNone(dele.lastrowid)

    def test_foreign_key_enforcement_and_failed_bootstrap_cases(self):
        # 1. Real FK enforcement verified through HranaSqlClient
        with SqliteHranaServer(":memory:") as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                client.run("CREATE TABLE parents (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)")
                client.run(
                    "CREATE TABLE children ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "parent_id INTEGER REFERENCES parents(id) ON DELETE SET NULL)"
                )
                with self.assertRaises(IntegrityConstraintError):
                    client.run("INSERT INTO children (parent_id) VALUES (?)", (999,))

                pid = client.run("INSERT INTO parents (name) VALUES (?)", ("P1",)).lastrowid
                cid = client.run("INSERT INTO children (parent_id) VALUES (?)", (pid,)).lastrowid
                client.run("DELETE FROM parents WHERE id = ?", (pid,))
                self.assertEqual(client.fetchone("SELECT parent_id FROM children WHERE id = ?", (cid,)), (None,))

        # 2. Failed FK bootstrap: server returns foreign_keys = 0 -> DatabaseConfigurationError
        def fk_zero_hook(payload, handler):
            raw = json.dumps(
                {
                    "baton": "b1",
                    "base_url": None,
                    "results": [
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [{"name": "foreign_keys", "decltype": None}], "rows": [[{"type": "integer", "value": "0"}]], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                    ],
                }
            ).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)
            return True

        with SqliteHranaServer(":memory:", fault_hook=fk_zero_hook) as srv:
            with self.assertRaises(DatabaseConfigurationError):
                HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            self.assertEqual(len(srv.request_log), 1)

        # 3. Failed FK bootstrap: server reports is_autocommit=False (inside tx) -> DatabaseConfigurationError
        def fk_in_tx_hook(payload, handler):
            raw = json.dumps(
                {
                    "baton": "b1",
                    "base_url": None,
                    "results": [
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [{"name": "foreign_keys", "decltype": None}], "rows": [[{"type": "integer", "value": "1"}]], "affected_row_count": 0, "last_insert_rowid": None}}},
                        {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": False}},
                    ],
                }
            ).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)
            return True

        with SqliteHranaServer(":memory:", fault_hook=fk_in_tx_hook) as srv:
            with self.assertRaises(DatabaseConfigurationError):
                HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            self.assertEqual(len(srv.request_log), 1)

    def test_timeout_propagation_lock_translation_and_concurrent_rejection(self):
        # 1. Timeout propagation & poisoning with zero retries
        block_second = {"count": 0}
        release_stall = threading.Event()

        def stall_second_hook(payload, handler):
            block_second["count"] += 1
            if block_second["count"] == 2:
                release_stall.wait(timeout=2.0)
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=stall_second_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=0.12, total_timeout=0.5)
            with self.assertRaises(DatabaseError) as ctx:
                client.run("SELECT 1")
            self.assertIn("timed out", str(ctx.exception).lower())
            self.assertTrue(client.is_poisoned)
            # Poisoned client refuses further operations without reconnecting
            req_count = len(srv.request_log)
            with self.assertRaises(DatabaseError):
                client.fetchone("SELECT 1")
            self.assertEqual(len(srv.request_log), req_count)
            release_stall.set()

        # 2. SQLITE_BUSY translates to OperationalLockError without poisoning
        def busy_hook(payload, handler):
            if any(
                r.get("type") == "execute" and "BUSY_OP" in r["stmt"]["sql"]
                for r in payload.get("requests", [])
            ):
                raw = json.dumps(
                    {
                        "baton": payload.get("baton") or "b1",
                        "base_url": None,
                        "results": [
                            {"type": "error", "error": {"message": "database is locked", "code": "SQLITE_BUSY"}},
                            {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                        ],
                    }
                ).encode("utf-8")
                handler.send_response(200)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(raw)))
                handler.end_headers()
                handler.wfile.write(raw)
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=busy_hook) as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                with self.assertRaises(OperationalLockError):
                    client.run("SELECT 'BUSY_OP'")
                self.assertFalse(client.is_poisoned)
                self.assertEqual(client.fetchone("SELECT 42"), (42,))

        # 3. Concurrent request rejection on same HranaSqlClient
        entered = threading.Event()
        release = threading.Event()

        def hold_third_hook(payload, handler):
            if any(
                r.get("type") == "execute" and "HOLD_ME" in r["stmt"]["sql"]
                for r in payload.get("requests", [])
            ):
                entered.set()
                release.wait(timeout=2.0)
            return False

        with SqliteHranaServer(":memory:", fault_hook=hold_third_hook) as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                errs: list[BaseException] = []

                def worker():
                    try:
                        client.fetchone("SELECT 'HOLD_ME'")
                    except BaseException as exc:
                        errs.append(exc)

                t = threading.Thread(target=worker)
                t.start()
                self.assertTrue(entered.wait(timeout=2.0))
                with self.assertRaises(DatabaseError):
                    client.fetchone("SELECT 'CONCURRENT'")
                release.set()
                t.join(timeout=2.0)
                self.assertEqual(errs, [])
                self.assertNotIn("SELECT 'CONCURRENT'", srv.sql_log)

    def test_existing_repositories_run_cleanly_over_hrana_sql_client(self):
        tmpdir = tempfile.mkdtemp(prefix="akinator_hrana_repos_")
        try:
            db_path = os.path.join(tmpdir, "work.db")
            shutil.copy2(SOURCE_DB, db_path)
            apply_migrations(db_path)

            with SQLiteSqlClient(db_path) as sqlite_client:
                expected_snapshot = SQLiteKnowledgeBaseRepository(sqlite_client).fetch_snapshot_data(
                    load_known_only=True
                )

            with SqliteHranaServer(db_path, shared_connection=False) as srv:
                with HranaSqlClient(srv.url, "tok", op_timeout=3.0, total_timeout=10.0) as client:
                    kb_repo = SQLiteKnowledgeBaseRepository(client)
                    sess_repo = SQLiteGameSessionRepository(client)
                    prop_repo = SQLiteProposalRepository(client)
                    rev_repo = SQLiteReviewAuditRepository(client)

                    # Exact KnowledgeBaseSnapshotData parity against SQLiteSqlClient
                    hrana_snapshot = kb_repo.fetch_snapshot_data(load_known_only=True)
                    self.assertEqual(hrana_snapshot, expected_snapshot)
                    self.assertEqual(kb_repo.get_kb_version(), 1)

                    # Session lifecycle + proposal staging + review approval atomically over Hrana
                    with client.transaction("IMMEDIATE"):
                        sess_repo.create_session(
                            "hrana-g-1",
                            started_at="2026-12-13T00:00:00.000000Z",
                            kb_version=1,
                            source_channel="web",
                        )
                        q_id, q_text = hrana_snapshot.questions[0]
                        ans_id = sess_repo.record_answer(
                            "hrana-g-1",
                            question_id=q_id,
                            question_text_snapshot=q_text,
                            answer_value=1.0,
                            entropy_before=5.0,
                            entropy_after=4.1,
                            top_prob_after=0.15,
                            answered_at="2026-12-13T00:00:01.000000Z",
                        )
                        self.assertGreater(ans_id, 0)
                        ep_id = prop_repo.create_entity_proposal(
                            name="Hrana Hero",
                            normalized_name="hrana hero",
                            description="Test entity via Hrana",
                            first_game_id="hrana-g-1",
                            submission_id=None,
                            created_at="2026-12-13T00:00:02.000000Z",
                        )
                        self.assertGreater(ep_id, 0)

                    bundle = sess_repo.get_session_bundle("hrana-g-1")
                    self.assertIsNotNone(bundle)
                    self.assertEqual(len(bundle["active_answers"]), 1)
                    self.assertIsNotNone(prop_repo.get_entity_proposal(ep_id))

                    # Approve entity proposal and bump KB version inside transaction
                    with client.transaction("IMMEDIATE"):
                        new_eid = rev_repo.insert_verified_entity("Hrana Hero", "Test entity via Hrana")
                        rev_repo.resolve_entity_proposal(
                            ep_id,
                            status="approved",
                            approved_entity_id=new_eid,
                            entity_name_snapshot="Hrana Hero",
                            reviewer_note="ok",
                            reviewed_at="2026-12-13T00:00:03.000000Z",
                        )
                        rev_repo.record_audit_and_bump_kb(
                            action="approve_entity_proposal",
                            target_type="entity_proposal",
                            target_id=str(ep_id),
                            target_label="Hrana Hero",
                            old_value={"status": "pending"},
                            new_value={"status": "approved", "entity_id": new_eid},
                            proposal_id=ep_id,
                            note="ok",
                            bump_version=True,
                            created_at="2026-12-13T00:00:03.000000Z",
                        )

                    self.assertEqual(kb_repo.get_kb_version(), 2)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

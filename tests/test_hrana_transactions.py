"""Transaction safety tests for HranaSqlClient over local loopback Hrana servers."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from typing import Any

from db import (
    DatabaseError,
    IntegrityConstraintError,
    OperationalLockError,
)
from hrana_sql_client import HranaSqlClient
from tests.test_hrana_sql_client import SqliteHranaServer


def _send_raw_json(handler: Any, status: int, body: dict[str, Any]) -> None:
    raw = json.dumps(body).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)
    handler.wfile.flush()


class HranaTransactionTests(unittest.TestCase):
    def test_commit_rollback_and_non_fatal_integrity_error(self):
        with SqliteHranaServer(":memory:") as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                client.run("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)")

                for idx, mode in enumerate(("DEFERRED", "IMMEDIATE", "EXCLUSIVE"), start=1):
                    self.assertFalse(client.in_transaction)
                    with client.transaction(mode):
                        self.assertTrue(client.in_transaction)
                        client.run("INSERT INTO items (name) VALUES (?)", (f"ok-{idx}",))
                    self.assertFalse(client.in_transaction)

                # Invalid mode rejected without issuing BEGIN
                before_len = len(srv.sql_log)
                with self.assertRaises(ValueError):
                    with client.transaction("SERIALIZABLE"):
                        pass
                self.assertEqual(len(srv.sql_log), before_len)

                # Application exception rolls back cleanly and keeps client usable
                with self.assertRaises(KeyError):
                    with client.transaction("IMMEDIATE"):
                        client.run("INSERT INTO items (name) VALUES (?)", ("rolled-back",))
                        raise KeyError("abort")
                self.assertFalse(client.in_transaction)
                self.assertFalse(client.is_poisoned)

                # Non-fatal IntegrityConstraintError rolls back cleanly and keeps client usable
                with self.assertRaises(IntegrityConstraintError):
                    with client.transaction("IMMEDIATE"):
                        client.run("INSERT INTO items (name) VALUES (?)", ("temp-before-dup",))
                        client.run("INSERT INTO items (name) VALUES (?)", ("ok-1",))
                self.assertFalse(client.in_transaction)
                self.assertFalse(client.is_poisoned)

                names = [r[0] for r in client.fetchall("SELECT name FROM items ORDER BY id")]
                self.assertEqual(names, ["ok-1", "ok-2", "ok-3"])

    def test_nested_transaction_rejection_preserves_outer_transaction(self):
        with SqliteHranaServer(":memory:") as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                client.run("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)")
                with client.transaction("IMMEDIATE"):
                    self.assertTrue(client.in_transaction)
                    client.run("INSERT INTO items (name) VALUES (?)", ("outer",))
                    with self.assertRaises(RuntimeError):
                        with client.transaction("IMMEDIATE"):
                            pass
                    self.assertTrue(client.in_transaction)
                self.assertFalse(client.in_transaction)
                self.assertEqual(client.fetchall("SELECT name FROM items"), [("outer",)])

    def test_failed_begin_lock_transport_and_silent_noop(self):
        # 1. SQLITE_BUSY on BEGIN -> OperationalLockError, body never runs, not poisoned
        def busy_begin_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"].startswith("BEGIN")
                for r in payload.get("requests", [])
            ):
                _send_raw_json(
                    handler,
                    200,
                    {
                        "baton": payload.get("baton") or "b1",
                        "base_url": None,
                        "results": [
                            {"type": "error", "error": {"message": "database is locked", "code": "SQLITE_BUSY"}},
                            {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                        ],
                    },
                )
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=busy_begin_hook) as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as client:
                entered = False
                with self.assertRaises(OperationalLockError):
                    with client.transaction("IMMEDIATE"):
                        entered = True
                self.assertFalse(entered)
                self.assertFalse(client.is_poisoned)
                self.assertEqual(srv.sql_log.count("BEGIN IMMEDIATE"), 1)
                self.assertEqual(client.fetchone("SELECT 7"), (7,))

        # 2. Transport drop on BEGIN -> poisoned, body never runs, zero retries, fail closed
        def drop_begin_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"].startswith("BEGIN")
                for r in payload.get("requests", [])
            ):
                handler.close_connection = True
                handler.connection.close()
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=drop_begin_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            entered = False
            with self.assertRaises(DatabaseError):
                with client.transaction("IMMEDIATE"):
                    entered = True
            self.assertFalse(entered)
            self.assertTrue(client.is_poisoned)
            self.assertEqual(srv.sql_log.count("BEGIN IMMEDIATE"), 1)
            req_count = len(srv.request_log)
            with self.assertRaises(DatabaseError):
                client.run("SELECT 1")
            self.assertEqual(len(srv.request_log), req_count)

        # 3. Silent BEGIN no-op (is_autocommit stays True) -> poisoned, body never runs
        def silent_begin_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"].startswith("BEGIN")
                for r in payload.get("requests", [])
            ):
                _send_raw_json(
                    handler,
                    200,
                    {
                        "baton": "b-after-begin",
                        "base_url": None,
                        "results": [
                            {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                            {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": True}},
                        ],
                    },
                )
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=silent_begin_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            entered = False
            with self.assertRaises(DatabaseError):
                with client.transaction("IMMEDIATE"):
                    entered = True
            self.assertFalse(entered)
            self.assertTrue(client.is_poisoned)

    def test_failed_commit_and_silent_commit_poison_without_retry(self):
        # 1. Abrupt transport drop during COMMIT -> ambiguous outcome -> poisoned, no retry
        def drop_commit_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"] == "COMMIT"
                for r in payload.get("requests", [])
            ):
                handler.close_connection = True
                handler.connection.close()
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=drop_commit_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            client.run("CREATE TABLE t (x INTEGER)")
            with self.assertRaises(DatabaseError):
                with client.transaction("IMMEDIATE"):
                    client.run("INSERT INTO t VALUES (1)")
            self.assertTrue(client.is_poisoned)
            self.assertEqual(srv.sql_log.count("COMMIT"), 1)
            req_count = len(srv.request_log)
            with self.assertRaises(DatabaseError):
                client.fetchall("SELECT x FROM t")
            self.assertEqual(len(srv.request_log), req_count)

        # 2. Silent COMMIT leaving is_autocommit=False -> never appears successful, poisons
        def silent_commit_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"] == "COMMIT"
                for r in payload.get("requests", [])
            ):
                _send_raw_json(
                    handler,
                    200,
                    {
                        "baton": "b-still-in-tx",
                        "base_url": None,
                        "results": [
                            {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": [], "affected_row_count": 0, "last_insert_rowid": None}}},
                            {"type": "ok", "response": {"type": "get_autocommit", "is_autocommit": False}},
                        ],
                    },
                )
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=silent_commit_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            client.run("CREATE TABLE t (x INTEGER)")
            with self.assertRaises(DatabaseError):
                with client.transaction("IMMEDIATE"):
                    client.run("INSERT INTO t VALUES (1)")
            self.assertTrue(client.is_poisoned)

    def test_failed_rollback_poisons_without_masking_original_error(self):
        def drop_rollback_hook(payload, handler):
            if any(
                r.get("type") == "execute" and r["stmt"]["sql"] == "ROLLBACK"
                for r in payload.get("requests", [])
            ):
                handler.close_connection = True
                handler.connection.close()
                return True
            return False

        with SqliteHranaServer(":memory:", fault_hook=drop_rollback_hook) as srv:
            client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
            with self.assertRaises(ValueError) as ctx:
                with client.transaction("IMMEDIATE"):
                    raise ValueError("original caller error")
            self.assertEqual(str(ctx.exception), "original caller error")
            self.assertTrue(client.is_poisoned)
            self.assertEqual(srv.sql_log.count("ROLLBACK"), 1)
            req_count = len(srv.request_log)
            with self.assertRaises(DatabaseError):
                client.run("SELECT 1")
            self.assertEqual(len(srv.request_log), req_count)

    def test_transport_failure_mid_tx_poisons_rolls_back_on_expiry_and_never_commits(self):
        tmpdir = tempfile.mkdtemp(prefix="akinator_hrana_tx_")
        try:
            db_path = os.path.join(tmpdir, "tx.db")

            def drop_on_second_insert(payload, handler):
                if any(
                    r.get("type") == "execute" and "DROP_HERE" in r["stmt"]["sql"]
                    for r in payload.get("requests", [])
                ):
                    handler.close_connection = True
                    handler.connection.close()
                    return True
                return False

            with SqliteHranaServer(db_path, fault_hook=drop_on_second_insert, shared_connection=False) as srv:
                with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as setup_client:
                    setup_client.run("CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, note TEXT)")

                # Even if caller catches & swallows the mid-tx DatabaseError, transaction exit MUST fail
                # and COMMIT must NEVER be sent.
                tx_client = HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0)
                swallowed = False
                with self.assertRaises(DatabaseError):
                    with tx_client.transaction("IMMEDIATE"):
                        tx_client.run("INSERT INTO ledger (note) VALUES (?)", ("uncommitted",))
                        try:
                            tx_client.run("INSERT INTO ledger (note) VALUES ('DROP_HERE')")
                        except DatabaseError:
                            swallowed = True
                self.assertTrue(swallowed)
                self.assertTrue(tx_client.is_poisoned)
                self.assertNotIn("COMMIT", srv.sql_log)
                # Statement executed strictly once (zero replay)
                self.assertEqual(
                    sum(1 for sql in srv.sql_log if "DROP_HERE" in sql),
                    1,
                )

                # Simulate server expiring the orphaned stream (server-side ROLLBACK)
                srv.expire_all_streams()

                # Fresh client sees zero committed rows and has FK verified on its new stream
                with HranaSqlClient(srv.url, "tok", op_timeout=2.0, total_timeout=4.0) as verifier:
                    self.assertTrue(verifier.foreign_keys_verified)
                    self.assertEqual(verifier.fetchall("SELECT note FROM ledger"), [])
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

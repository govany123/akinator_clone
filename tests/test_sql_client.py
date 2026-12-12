import os
import shutil
import sqlite3
import tempfile
import unittest

from db import (
    DatabaseError,
    IntegrityConstraintError,
    OperationalLockError,
    SQLiteDatabase,
    SQLiteSqlClient,
    SqlClient,
    StatementResult,
)


class SqlClientTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_sql_client_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        with SQLiteDatabase(self.db_path) as db:
            with db.transaction():
                db.execute("CREATE TABLE parents (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)")
                db.execute(
                    "CREATE TABLE children ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "parent_id INTEGER NOT NULL REFERENCES parents(id), "
                    "label TEXT NOT NULL)"
                )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_sqlite_sql_client_protocol_and_cache_key(self):
        with SQLiteSqlClient(self.db_path) as client:
            self.assertIsInstance(client, SqlClient)
            self.assertEqual(client.cache_key, f"sqlite:{os.path.abspath(self.db_path)}")
            self.assertFalse(client.in_transaction)

    def test_statement_result_insert_update_delete_select(self):
        with SQLiteSqlClient(self.db_path) as client:
            ins = client.run("INSERT INTO parents (name) VALUES (?)", ("Alpha",))
            self.assertIsInstance(ins, StatementResult)
            self.assertEqual(ins.rows, [])
            self.assertEqual(ins.rowcount, 1)
            self.assertEqual(ins.lastrowid, 1)

            sel = client.run("SELECT id, name FROM parents WHERE id = ?", (1,))
            self.assertEqual(sel.rows, [(1, "Alpha")])

            upd = client.run("UPDATE parents SET name = ? WHERE id = ?", ("Alpha2", 1))
            self.assertEqual(upd.rows, [])
            self.assertEqual(upd.rowcount, 1)

            self.assertEqual(client.fetchone("SELECT name FROM parents WHERE id = ?", (1,)), ("Alpha2",))
            self.assertEqual(client.fetchall("SELECT id, name FROM parents ORDER BY id"), [(1, "Alpha2")])

            dele = client.run("DELETE FROM parents WHERE id = ?", (1,))
            self.assertEqual(dele.rowcount, 1)
            self.assertIsNone(client.fetchone("SELECT id FROM parents WHERE id = ?", (1,)))

    def test_integrity_constraint_error_on_fk_and_unique_violation(self):
        with SQLiteSqlClient(self.db_path) as client:
            client.run("INSERT INTO parents (name) VALUES (?)", ("Alpha",))

            with self.assertRaises(IntegrityConstraintError) as uniq_ctx:
                client.run("INSERT INTO parents (name) VALUES (?)", ("Alpha",))
            self.assertIsInstance(uniq_ctx.exception, DatabaseError)

            with self.assertRaises(IntegrityConstraintError):
                client.run("INSERT INTO children (parent_id, label) VALUES (?, ?)", (999, "Orphan"))

    def test_operational_lock_error_on_write_contention(self):
        with SQLiteSqlClient(self.db_path, timeout=0.05) as holder:
            with SQLiteSqlClient(self.db_path, timeout=0.05) as contender:
                with holder.transaction("IMMEDIATE"):
                    holder.run("INSERT INTO parents (name) VALUES (?)", ("Holder",))
                    with self.assertRaises(OperationalLockError):
                        with contender.transaction("IMMEDIATE"):
                            contender.run("INSERT INTO parents (name) VALUES (?)", ("Contender",))

    def test_transaction_commit_rollback_and_in_transaction_flag(self):
        with SQLiteSqlClient(self.db_path) as client:
            self.assertFalse(client.in_transaction)
            with client.transaction("IMMEDIATE"):
                self.assertTrue(client.in_transaction)
                client.run("INSERT INTO parents (name) VALUES (?)", ("Committed",))
            self.assertFalse(client.in_transaction)

            with self.assertRaises(RuntimeError):
                with client.transaction("IMMEDIATE"):
                    self.assertTrue(client.in_transaction)
                    client.run("INSERT INTO parents (name) VALUES (?)", ("RolledBack",))
                    raise RuntimeError("abort")

            self.assertFalse(client.in_transaction)
            names = [r[0] for r in client.fetchall("SELECT name FROM parents ORDER BY id")]
            self.assertEqual(names, ["Committed"])

    def test_ownership_semantics_and_legacy_execute_compatibility(self):
        legacy_db = SQLiteDatabase(self.db_path)
        try:
            cur = legacy_db.execute("INSERT INTO parents (name) VALUES (?)", ("Legacy",))
            self.assertIsInstance(cur, sqlite3.Cursor)

            client = SQLiteSqlClient(legacy_db)
            self.assertEqual(client.fetchone("SELECT name FROM parents"), ("Legacy",))
            client.close()
            # Underlying legacy_db must still be open because client did not own it
            self.assertEqual(legacy_db.fetchone("SELECT COUNT(*) FROM parents"), (1,))
        finally:
            legacy_db.close()

        owned_client = SQLiteSqlClient(self.db_path)
        owned_client.close()
        with self.assertRaises(RuntimeError):
            owned_client.fetchone("SELECT 1")


if __name__ == "__main__":
    unittest.main(verbosity=2)

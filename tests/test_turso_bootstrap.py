"""Tests for Turso schema bootstrap, read-only KB seeding, and verification (Phase C)."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from db import compute_file_sha256
from hrana_sql_client import HranaSqlClient
from tests.test_hrana_sql_client import SqliteHranaServer
from turso_bootstrap import (
    REQUIRED_TABLES,
    apply_remote_schema,
    main as bootstrap_main,
    seed_verified_kb_from_sqlite,
    verify_remote_database,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


class TursoBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_turso_boot_")
        self.source_copy = os.path.join(self.tmpdir, "source_readonly.db")
        self.remote_db = os.path.join(self.tmpdir, "remote_mock.db")
        shutil.copy2(SOURCE_DB, self.source_copy)
        self.source_hash_before = compute_file_sha256(self.source_copy)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_apply_schema_seed_idempotency_and_verify(self):
        with SqliteHranaServer(self.remote_db, shared_connection=False) as srv:
            with HranaSqlClient(srv.url, "tok", op_timeout=3.0, total_timeout=15.0) as client:
                versions = apply_remote_schema(client)
                self.assertEqual(versions, [1, 2, 3, 4])

                # Safe idempotent re-run
                self.assertEqual(apply_remote_schema(client), [1, 2, 3, 4])

                counts = seed_verified_kb_from_sqlite(client, self.source_copy, rows_per_stmt=150)
                self.assertEqual(counts["entities"], 304)
                self.assertGreater(counts["questions"], 0)
                self.assertGreater(counts["weights"], 0)

                # Idempotent re-seed leaves counts identical
                counts2 = seed_verified_kb_from_sqlite(client, self.source_copy, rows_per_stmt=150)
                self.assertEqual(counts2, counts)

                summary = verify_remote_database(client)
                self.assertTrue(summary["foreign_keys_enabled"])
                self.assertEqual(summary["foreign_key_violations"], 0)
                self.assertTrue(summary["rollback_verified"])
                self.assertEqual(summary["entities_count"], 304)
                self.assertEqual(summary["kb_version"], 1)

                # All required tables exist and no probe rows leaked
                tables = {
                    r[0]
                    for r in client.fetchall(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                self.assertTrue(set(REQUIRED_TABLES).issubset(tables))
                self.assertEqual(client.fetchone("SELECT COUNT(*) FROM game_sessions")[0], 0)

        # Source DB opened read-only must be completely untouched
        self.assertEqual(compute_file_sha256(self.source_copy), self.source_hash_before)

    def test_cli_requires_env_vars_and_succeeds_end_to_end(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bootstrap_main(["--verify-only"]), 2)

        with SqliteHranaServer(self.remote_db, shared_connection=False) as srv:
            with patch.dict(
                os.environ,
                {"TURSO_DATABASE_URL": srv.url, "TURSO_AUTH_TOKEN": "tok-cli"},
                clear=True,
            ):
                rc = bootstrap_main(["--apply-schema", "--seed-from", self.source_copy, "--verify-only"])
                self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

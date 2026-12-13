"""Integration tests for HranaUnitOfWork and Turso backend composition (Phase B)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend import (
    BackendContainer,
    build_backend_from_env,
    build_turso_backend,
)
from db import DatabaseConfigurationError, DEFAULT_DB_PATH
from migrations import apply_migrations
from repositories import (
    GameSessionRepository,
    KnowledgeBaseRepository,
    ProposalRepository,
    ReviewAuditRepository,
    UnitOfWork,
)
from tests.test_hrana_sql_client import SqliteHranaServer
from turso_repositories import HranaUnitOfWork, TursoUnitOfWork

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class TursoBackendIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_turso_uow_")
        self.db_path = os.path.join(self.tmpdir, "staging_mock.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_hrana_uow_protocol_and_full_backend_lifecycle(self):
        self.assertIs(TursoUnitOfWork, HranaUnitOfWork)
        with SqliteHranaServer(self.db_path, shared_connection=False) as srv:
            with HranaUnitOfWork(srv.url, "tok", op_timeout=2.0, total_timeout=6.0) as uow:
                self.assertIsInstance(uow, UnitOfWork)
                self.assertIsInstance(uow.kb, KnowledgeBaseRepository)
                self.assertIsInstance(uow.sessions, GameSessionRepository)
                self.assertIsInstance(uow.proposals, ProposalRepository)
                self.assertIsInstance(uow.review, ReviewAuditRepository)
                self.assertEqual(uow.cache_key, f"hrana:{srv.url}")
                self.assertFalse(uow.in_transaction)
                with self.assertRaises(RuntimeError):
                    with uow.transaction("IMMEDIATE"):
                        with uow.transaction("IMMEDIATE"):
                            pass

            container = build_turso_backend(srv.url, "tok", op_timeout=3.0, total_timeout=10.0)
            self.assertIsInstance(container, BackendContainer)
            kb0 = container.load_knowledge_base()
            self.assertEqual(kb0.kb_version, 1)
            initial_entity_count = len(kb0.entities)

            t0 = datetime(2026, 12, 13, 2, 0, 0, tzinfo=timezone.utc)
            st = container.game_service.start_session(source_channel="web", now_iso=_iso(t0))
            gid = st["game_id"]
            q1 = st["current_question"]["id"]

            st = container.game_service.submit_answer(
                gid, q1, 1.0, now_iso=_iso(t0 + timedelta(seconds=5))
            )
            st = container.game_service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=10)))
            self.assertEqual(st["questions_count"], 0)

            tick = 15
            while st["mode"] == "question":
                st = container.game_service.submit_answer(
                    gid,
                    st["current_question"]["id"],
                    0.0,
                    now_iso=_iso(t0 + timedelta(seconds=tick)),
                )
                tick += 5
            st = container.game_service.respond_to_guess(
                gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick))
            )
            self.assertEqual(st["status"], "lost")

            container.game_service.submit_failed_guess(
                gid,
                submission_type="new_entity",
                proposed_name="Turso Staging Hero",
                proposed_description="Submitted through Hrana backend",
                distinguishing_question="Is Turso Staging Hero remote?",
                target_answer=1.0,
                wrong_answer=0.0,
                now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
            )

            # Layer 3 must still be unchanged before admin review
            self.assertEqual(len(container.load_knowledge_base().entities), initial_entity_count)

            pending_eps = container.proposal_service.list_entity_proposals(status="pending")
            self.assertEqual(len(pending_eps), 1)
            ep_id = pending_eps[0]["id"]
            qp_id = container.proposal_service.list_question_proposals(status="pending")[0]["id"]

            ep_res = container.review_service.review_entity_proposal(ep_id, "approve", note="ok")
            qp_res = container.review_service.review_question_proposal(qp_id, "approve", note="ok")
            self.assertEqual(ep_res["status"], "approved")
            self.assertEqual(qp_res["status"], "approved")

            kb_after = container.load_knowledge_base()
            self.assertEqual(kb_after.kb_version, 3)
            self.assertEqual(len(kb_after.entities), initial_entity_count + 1)

    def test_build_backend_from_env_guards_and_fail_closed_production_config(self):
        # 1. Production environment refuses SQLite fallback and requires Turso creds
        with patch.dict(
            os.environ,
            {"AKINATOR_ENV": "production"},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        with patch.dict(
            os.environ,
            {
                "AKINATOR_ENV": "production",
                "AKINATOR_STORAGE_BACKEND": "sqlite",
                "AKINATOR_DB_PATH": self.db_path,
            },
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        with patch.dict(
            os.environ,
            {"RENDER": "1", "AKINATOR_STORAGE_BACKEND": "sqlite", "AKINATOR_DB_PATH": self.db_path},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        # 2. Missing Turso token or URL raises DatabaseConfigurationError
        with patch.dict(
            os.environ,
            {"AKINATOR_STORAGE_BACKEND": "turso", "TURSO_DATABASE_URL": "libsql://example.turso.io"},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        with patch.dict(
            os.environ,
            {"AKINATOR_STORAGE_BACKEND": "turso", "TURSO_AUTH_TOKEN": "tok-only"},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        # 3. Valid Turso env config constructs working BackendContainer
        with SqliteHranaServer(self.db_path, shared_connection=False) as srv:
            with patch.dict(
                os.environ,
                {
                    "AKINATOR_ENV": "production",
                    "AKINATOR_STORAGE_BACKEND": "turso",
                    "TURSO_DATABASE_URL": srv.url,
                    "TURSO_AUTH_TOKEN": "tok-prod-test",
                    "TURSO_OP_TIMEOUT": "3.0",
                    "TURSO_TOTAL_TIMEOUT": "8.0",
                },
                clear=True,
            ):
                container = build_backend_from_env()
                self.assertEqual(container.load_knowledge_base().kb_version, 1)

        # 4. Protected DEFAULT_DB_PATH refused in SQLite mode unless explicitly allowed
        with patch.dict(
            os.environ,
            {"AKINATOR_STORAGE_BACKEND": "sqlite", "AKINATOR_DB_PATH": DEFAULT_DB_PATH},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                build_backend_from_env()

        # 5. Dev SQLite mode works with isolated db_path
        with patch.dict(
            os.environ,
            {"AKINATOR_ENV": "development", "AKINATOR_STORAGE_BACKEND": "sqlite", "AKINATOR_DB_PATH": self.db_path},
            clear=True,
        ):
            container = build_backend_from_env()
            self.assertEqual(container.load_knowledge_base().kb_version, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

from contextlib import contextmanager
import importlib
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.importer import import_from_string

import api
from api import DB_PATH_ENV_VAR, DEFAULT_DEV_DB_PATH, create_app, get_backend, resolve_db_path
from backend import BackendContainer
from db import DEFAULT_DB_PATH, SQLiteDatabase, compute_file_sha256
from migrations import apply_migrations
from repositories import KnowledgeBaseSnapshotData

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


class _StubUoW:
    """Minimal in-memory UnitOfWork proving FastAPI works with any injected factory."""

    def __init__(self):
        self.kb = self
        self.sessions = self
        self.proposals = self
        self.review = self

    @property
    def cache_key(self) -> str:
        return "stub:api"

    @property
    def in_transaction(self) -> bool:
        return False

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE"):
        yield self

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def get_kb_version(self) -> int:
        return 42

    def fetch_snapshot_data(self, *, load_known_only: bool = True) -> KnowledgeBaseSnapshotData:
        return KnowledgeBaseSnapshotData(
            entities=((1, "Stub Character", "From stub"),),
            questions=((1, "Is this a stub?"),),
            known_weights=((1, 1, 1.0),),
            kb_version=42,
        )


class ApiSkeletonTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m41_")
        self.db_path = os.path.join(self.tmpdir, "test_api.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_create_app_and_health_endpoint(self):
        app = create_app(db_path=self.db_path)
        self.assertIsInstance(app, FastAPI)

        route_paths = {getattr(route, "path", None) for route in app.routes}
        self.assertIn("/health", route_paths)
        self.assertNotIn("/games", route_paths)

        with TestClient(app) as client:
            resp = client.get("/health")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"status": "ok"})

    def test_backend_initialization_and_container_wiring(self):
        app = create_app(db_path=self.db_path)
        container = app.state.backend
        self.assertIsInstance(container, BackendContainer)
        self.assertIs(container.game_service.kb_cache, container.kb_cache)

        before_hash = compute_file_sha256(self.db_path)
        kb = container.load_knowledge_base()
        self.assertEqual(len(kb.entities), 304)
        self.assertEqual(len(kb.questions), 420)
        self.assertEqual(kb.kb_version, 1)
        self.assertEqual(compute_file_sha256(self.db_path), before_hash)

    def test_configurable_db_path_via_env_var_and_explicit_arg(self):
        second_db = os.path.join(self.tmpdir, "second_api.db")
        shutil.copy2(self.db_path, second_db)
        with SQLiteDatabase(second_db) as db:
            with db.transaction("IMMEDIATE"):
                db.execute("UPDATE entities SET name = 'Custom Env Hero' WHERE id = 1")

        with mock.patch.dict(os.environ, {DB_PATH_ENV_VAR: second_db}, clear=False):
            app_env = create_app()
            self.assertEqual(app_env.state.db_path, os.path.abspath(second_db))
            kb_env = app_env.state.backend.load_knowledge_base()
            self.assertEqual(kb_env.entities[0][1], "Custom Env Hero")

            # Explicit db_path argument must override the environment variable
            app_explicit = create_app(db_path=self.db_path)
            self.assertEqual(app_explicit.state.db_path, os.path.abspath(self.db_path))
            kb_explicit = app_explicit.state.backend.load_knowledge_base()
            self.assertNotEqual(kb_explicit.entities[0][1], "Custom Env Hero")

        # Default when unset uses safe dev DB path, never protected database.db
        env_without_key = dict(os.environ)
        env_without_key.pop(DB_PATH_ENV_VAR, None)
        with mock.patch.dict(os.environ, env_without_key, clear=True):
            default_path = resolve_db_path()
            self.assertEqual(default_path, os.path.abspath(DEFAULT_DEV_DB_PATH))
            self.assertNotEqual(
                os.path.normcase(default_path),
                os.path.normcase(os.path.abspath(DEFAULT_DB_PATH)),
            )

    def test_refuses_original_database_db_and_never_auto_migrates(self):
        with self.assertRaises(ValueError):
            create_app(db_path=DEFAULT_DB_PATH)

        with mock.patch.dict(os.environ, {DB_PATH_ENV_VAR: DEFAULT_DB_PATH}, clear=False):
            with self.assertRaises(ValueError):
                create_app()

        unmigrated_copy = os.path.join(self.tmpdir, "unmigrated_v2.db")
        shutil.copy2(SOURCE_DB, unmigrated_copy)
        before_hash = compute_file_sha256(unmigrated_copy)

        app = create_app(db_path=unmigrated_copy)
        with TestClient(app) as client:
            resp = client.get("/health")
            self.assertEqual(resp.status_code, 200)
        self.assertEqual(compute_file_sha256(unmigrated_copy), before_hash)

    def test_create_app_supports_injected_uow_factory_and_get_backend(self):
        app = create_app(uow_factory=_StubUoW)
        self.assertIsNone(app.state.db_path)
        kb = app.state.backend.load_knowledge_base()
        self.assertEqual(kb.kb_version, 42)
        self.assertEqual(kb.entities[0][1], "Stub Character")

        class _FakeRequest:
            def __init__(self, app_obj):
                self.app = app_obj

        self.assertIs(get_backend(_FakeRequest(app)), app.state.backend)  # type: ignore[arg-type]
        with TestClient(app) as client:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})

    def test_import_and_uvicorn_app_resolution_open_no_sqlite_connections(self):
        # Even if AKINATOR_DB_PATH points at protected database.db, importing api has no side effects
        with mock.patch.dict(os.environ, {DB_PATH_ENV_VAR: DEFAULT_DB_PATH}, clear=False):
            reloaded = importlib.reload(api)
            self.assertIsNone(reloaded._cached_default_app)

        # Resolving `api:app` as uvicorn does must open zero SQLite connections and touch zero files
        with mock.patch.dict(os.environ, {DB_PATH_ENV_VAR: self.db_path}, clear=False):
            api._cached_default_app = None
            with mock.patch.object(
                sqlite3,
                "connect",
                side_effect=AssertionError("sqlite3.connect must not run at startup"),
            ):
                resolved_app = import_from_string("api:app")
            self.assertIsInstance(resolved_app, FastAPI)
            self.assertEqual(resolved_app.state.db_path, os.path.abspath(self.db_path))
            with TestClient(resolved_app) as client:
                self.assertEqual(client.get("/health").json(), {"status": "ok"})
            api._cached_default_app = None


if __name__ == "__main__":
    unittest.main(verbosity=2)

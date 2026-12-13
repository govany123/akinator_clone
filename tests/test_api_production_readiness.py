"""Production-readiness tests for FastAPI backend (Phase D)."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import create_app
from db import DatabaseConfigurationError
from migrations import apply_migrations
from tests.test_hrana_sql_client import SqliteHranaServer

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


class ApiProductionReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_api_prod_")
        self.db_path = os.path.join(self.tmpdir, "prod_api.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_cors_allows_configured_origin_and_blocks_unknown_origin(self):
        with patch.dict(
            os.environ,
            {
                "AKINATOR_ENV": "development",
                "AKINATOR_CORS_ORIGINS": "https://akinator-web.vercel.app",
            },
            clear=False,
        ):
            app = create_app(db_path=self.db_path)

        with TestClient(app) as client:
            ok_pre = client.options(
                "/api/game/start",
                headers={
                    "Origin": "https://akinator-web.vercel.app",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Content-Type",
                },
            )
            self.assertEqual(ok_pre.status_code, 200)
            self.assertEqual(
                ok_pre.headers.get("access-control-allow-origin"),
                "https://akinator-web.vercel.app",
            )

            bad_pre = client.options(
                "/api/game/start",
                headers={
                    "Origin": "https://evil.example.com",
                    "Access-Control-Request-Method": "POST",
                },
            )
            self.assertNotEqual(
                bad_pre.headers.get("access-control-allow-origin"),
                "https://evil.example.com",
            )

    def test_request_size_limit_and_rate_limiter_protect_api_without_blocking_health(self):
        app = create_app(db_path=self.db_path, rate_limit_rpm=3, max_body_bytes=512)
        with TestClient(app) as client:
            # Oversized payload rejected cleanly with 413
            huge = client.post(
                "/api/game/nonexistent/failed-guess",
                json={"proposed_name": "x" * 1024},
            )
            self.assertEqual(huge.status_code, 413)

            # First 3 API calls succeed (200/404); 4th triggers 429; /health unaffected
            for _ in range(3):
                r = client.get("/api/entities/search?q=test&limit=1")
                self.assertEqual(r.status_code, 200)

            blocked = client.get("/api/entities/search?q=test&limit=1")
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.headers.get("retry-after"), "60")

            health = client.get("/health")
            self.assertEqual(health.status_code, 200)

    def test_cors_headers_present_on_guard_400_413_429_responses(self):
        allowed_origin = "https://akinator-web.vercel.app"
        evil_origin = "https://evil.example.com"
        app = create_app(
            db_path=self.db_path,
            cors_origins=[allowed_origin],
            rate_limit_rpm=2,
            max_body_bytes=256,
        )
        with TestClient(app) as client:
            # 400 (invalid Content-Length) must include CORS header for allowed origin only
            r400_ok = client.get(
                "/api/entities/search",
                headers={"Origin": allowed_origin, "Content-Length": "not-an-int"},
            )
            self.assertEqual(r400_ok.status_code, 400)
            self.assertEqual(r400_ok.headers.get("access-control-allow-origin"), allowed_origin)

            r400_bad = client.get(
                "/api/entities/search",
                headers={"Origin": evil_origin, "Content-Length": "not-an-int"},
            )
            self.assertEqual(r400_bad.status_code, 400)
            self.assertIsNone(r400_bad.headers.get("access-control-allow-origin"))

            # 413 (payload too large) must include CORS header for allowed origin only
            r413_ok = client.post(
                "/api/game/start",
                headers={"Origin": allowed_origin},
                json={"extra": "x" * 512},
            )
            self.assertEqual(r413_ok.status_code, 413)
            self.assertEqual(r413_ok.headers.get("access-control-allow-origin"), allowed_origin)

            r413_bad = client.post(
                "/api/game/start",
                headers={"Origin": evil_origin},
                json={"extra": "x" * 512},
            )
            self.assertEqual(r413_bad.status_code, 413)
            self.assertIsNone(r413_bad.headers.get("access-control-allow-origin"))

            # Exhaust the 2-request rate limit allowance first
            for _ in range(2):
                ok_req = client.get("/api/entities/search?q=a")
                self.assertEqual(ok_req.status_code, 200)

            # 429 (rate limit exceeded) must include CORS header for allowed origin only
            r429_ok = client.get(
                "/api/entities/search?q=a",
                headers={"Origin": allowed_origin},
            )
            self.assertEqual(r429_ok.status_code, 429)
            self.assertEqual(r429_ok.headers.get("access-control-allow-origin"), allowed_origin)

            r429_bad = client.get(
                "/api/entities/search?q=a",
                headers={"Origin": evil_origin},
            )
            self.assertEqual(r429_bad.status_code, 429)
            self.assertIsNone(r429_bad.headers.get("access-control-allow-origin"))

    def test_turso_mode_full_http_game_flow_and_missing_config_failure(self):
        with patch.dict(
            os.environ,
            {"AKINATOR_ENV": "production"},
            clear=True,
        ):
            with self.assertRaises(DatabaseConfigurationError):
                create_app()

        with SqliteHranaServer(self.db_path, shared_connection=False) as srv:
            with patch.dict(
                os.environ,
                {
                    "AKINATOR_ENV": "production",
                    "AKINATOR_STORAGE_BACKEND": "turso",
                    "TURSO_DATABASE_URL": srv.url,
                    "TURSO_AUTH_TOKEN": "tok-api-turso",
                    "AKINATOR_CORS_ORIGINS": "https://akinator-web.vercel.app",
                },
                clear=True,
            ):
                app = create_app()
                with TestClient(app) as client:
                    self.assertEqual(client.get("/health").json(), {"status": "ok"})
                    started = client.post("/api/game/start")
                    self.assertEqual(started.status_code, 201)
                    st = started.json()
                    sid = st["session_id"]
                    q1 = st["current_question"]["id"]

                    answered = client.post(
                        f"/api/game/{sid}/answer",
                        json={"question_id": q1, "answer_value": 1.0},
                    )
                    self.assertEqual(answered.status_code, 200)
                    self.assertEqual(answered.json()["questions_count"], 1)

                    undone = client.post(f"/api/game/{sid}/undo")
                    self.assertEqual(undone.status_code, 200)
                    self.assertEqual(undone.json()["questions_count"], 0)

                    abandoned = client.post(f"/api/game/{sid}/abandon")
                    self.assertEqual(abandoned.status_code, 200)
                    self.assertEqual(abandoned.json()["status"], "abandoned")


if __name__ == "__main__":
    unittest.main(verbosity=2)

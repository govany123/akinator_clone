"""Security, session, CSRF, CORS, and proposal-review tests for Akinator Admin API."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_auth import (
    ADMIN_SESSION_COOKIE,
    AdminAuthConfig,
    create_session_token,
    hash_password,
    verify_password,
    verify_session_token,
)
from api import create_app
from migrations import apply_migrations

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")

DUMMY_TEST_PASSWORD = "unit-test-only-owner-password"
DUMMY_TEST_SECRET = "unit-test-only-signing-secret-with-more-than-32-chars"


class AdminAuthAndEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_admin_test_")
        self.db_path = os.path.join(self.tmpdir, "admin_test.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)
        self.pw_hash = hash_password(DUMMY_TEST_PASSWORD, iterations=100_000)
        self.admin_cfg = AdminAuthConfig(
            password_hash=self.pw_hash,
            session_secret=DUMMY_TEST_SECRET,
            session_ttl_seconds=3600,
            cors_origins=("https://admin-only.example.vercel.app",),
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_password_hash_and_session_token_helpers(self):
        self.assertTrue(verify_password(DUMMY_TEST_PASSWORD, self.pw_hash))
        self.assertFalse(verify_password("wrong-password", self.pw_hash))
        self.assertFalse(verify_password(DUMMY_TEST_PASSWORD, "malformed-hash"))

        token, claims = create_session_token(DUMMY_TEST_SECRET, ttl_seconds=600, now=1_000)
        verified = verify_session_token(token, DUMMY_TEST_SECRET, now=1_200)
        self.assertIsNotNone(verified)
        self.assertEqual(verified["csrf"], claims["csrf"])

        # Expired or tampered tokens must fail closed
        self.assertIsNone(verify_session_token(token, DUMMY_TEST_SECRET, now=1_601))
        self.assertIsNone(verify_session_token(token + "x", DUMMY_TEST_SECRET, now=1_200))
        self.assertIsNone(verify_session_token(token, "wrong-" + DUMMY_TEST_SECRET, now=1_200))

    def test_fail_closed_when_admin_env_unconfigured(self):
        # Default app without admin env/config does not mount /api/admin/* routes
        unmounted = create_app(db_path=self.db_path)
        with TestClient(unmounted) as client:
            self.assertEqual(client.get("/api/admin/auth/session").status_code, 404)

        # Explicitly enabled admin without credentials fails closed
        app = create_app(
            db_path=self.db_path,
            enable_admin=True,
            admin_auth_config=AdminAuthConfig(password_hash="", session_secret=""),
        )
        with TestClient(app) as client:
            login = client.post("/api/admin/auth/login", json={"password": DUMMY_TEST_PASSWORD})
            self.assertEqual(login.status_code, 503)
            self.assertEqual(client.get("/api/admin/auth/session").status_code, 401)
            self.assertEqual(client.get("/api/admin/overview").status_code, 401)

    def test_every_admin_endpoint_requires_authentication(self):
        app = create_app(db_path=self.db_path, admin_auth_config=self.admin_cfg)
        with TestClient(app) as client:
            for path in (
                "/api/admin/auth/session",
                "/api/admin/overview",
                "/api/admin/proposals/entities",
                "/api/admin/proposals/questions",
                "/api/admin/proposals/weights",
            ):
                self.assertEqual(client.get(path).status_code, 401, path)

            for path, payload in (
                ("/api/admin/auth/logout", None),
                ("/api/admin/proposals/entities/1/review", {"decision": "reject"}),
                ("/api/admin/proposals/questions/1/review", {"decision": "reject"}),
                ("/api/admin/proposals/weights/1/review", {"decision": "reject"}),
            ):
                resp = client.post(path, json=payload) if payload is not None else client.post(path)
                self.assertEqual(resp.status_code, 401, path)

    def test_login_rate_limit_cookie_attributes_csrf_expiry_and_logout(self):
        with patch.dict(os.environ, {"AKINATOR_ENV": "production"}, clear=False):
            app = create_app(
                db_path=self.db_path,
                cors_origins=["https://akinator-web-nine.vercel.app"],
                admin_auth_config=self.admin_cfg,
            )
            with TestClient(app, base_url="https://testserver") as client:
                # 5 wrong passwords -> 401, 6th -> 429
                for _ in range(5):
                    bad = client.post("/api/admin/auth/login", json={"password": "bad"})
                    self.assertEqual(bad.status_code, 401)
                locked = client.post("/api/admin/auth/login", json={"password": DUMMY_TEST_PASSWORD})
                self.assertEqual(locked.status_code, 429)
                self.assertEqual(locked.headers.get("retry-after"), "900")

        # Fresh app in production mode for valid login + cookie attributes + CSRF + logout
        with patch.dict(os.environ, {"AKINATOR_ENV": "production"}, clear=False):
            app = create_app(
                db_path=self.db_path,
                cors_origins=["https://akinator-web-nine.vercel.app"],
                admin_auth_config=self.admin_cfg,
            )
            with TestClient(app, base_url="https://testserver") as client:
                ok = client.post("/api/admin/auth/login", json={"password": DUMMY_TEST_PASSWORD})
                self.assertEqual(ok.status_code, 200)
                data = ok.json()
                self.assertTrue(data["authenticated"])
                csrf = data["csrf_token"]
                set_cookie = ok.headers.get("set-cookie", "")
                self.assertIn(f"{ADMIN_SESSION_COOKIE}=", set_cookie)
                self.assertIn("HttpOnly", set_cookie)
                self.assertIn("Secure", set_cookie)
                self.assertIn("samesite=none", set_cookie.lower())
                self.assertIn("Path=/api/admin", set_cookie)

                # Session endpoint works with cookie
                sess = client.get("/api/admin/auth/session")
                self.assertEqual(sess.status_code, 200)
                self.assertEqual(sess.json()["csrf_token"], csrf)

                # Mutating POST without CSRF header fails 403
                no_csrf = client.post("/api/admin/auth/logout")
                self.assertEqual(no_csrf.status_code, 403)
                bad_csrf = client.post("/api/admin/auth/logout", headers={"X-CSRF-Token": "wrong"})
                self.assertEqual(bad_csrf.status_code, 403)

                # Mutating POST with matching CSRF succeeds
                logged_out = client.post("/api/admin/auth/logout", headers={"X-CSRF-Token": csrf})
                self.assertEqual(logged_out.status_code, 200)
                self.assertEqual(client.get("/api/admin/auth/session").status_code, 401)

                # Expired session cookie fails 401
                expired_tok, _ = create_session_token(
                    DUMMY_TEST_SECRET, ttl_seconds=300, now=int(time.time()) - 600
                )
                client.cookies.set(ADMIN_SESSION_COOKIE, expired_tok, path="/api/admin")
                self.assertEqual(client.get("/api/admin/overview").status_code, 401)

    def test_admin_cors_isolated_from_public_game_cors(self):
        app = create_app(
            db_path=self.db_path,
            cors_origins=["https://akinator-web-nine.vercel.app"],
            admin_auth_config=self.admin_cfg,
        )
        with TestClient(app) as client:
            # Admin origin allowed with credentials on /api/admin/*
            pre_ok = client.options(
                "/api/admin/overview",
                headers={
                    "Origin": "https://admin-only.example.vercel.app",
                    "Access-Control-Request-Method": "GET",
                },
            )
            self.assertEqual(pre_ok.status_code, 200)
            self.assertEqual(
                pre_ok.headers.get("access-control-allow-origin"),
                "https://admin-only.example.vercel.app",
            )
            self.assertEqual(pre_ok.headers.get("access-control-allow-credentials"), "true")

            # Public game origin must NOT be granted admin CORS access
            pre_pub = client.options(
                "/api/admin/overview",
                headers={
                    "Origin": "https://akinator-web-nine.vercel.app",
                    "Access-Control-Request-Method": "GET",
                },
            )
            self.assertEqual(pre_pub.status_code, 403)
            self.assertIsNone(pre_pub.headers.get("access-control-allow-origin"))

            # Public game route still works without admin credentials
            pub_pre = client.options(
                "/api/game/start",
                headers={
                    "Origin": "https://akinator-web-nine.vercel.app",
                    "Access-Control-Request-Method": "POST",
                },
            )
            self.assertEqual(pub_pre.status_code, 200)
            self.assertNotEqual(pub_pre.headers.get("access-control-allow-credentials"), "true")

    def test_end_to_end_admin_proposal_review_and_kb_invalidation(self):
        app = create_app(db_path=self.db_path, admin_auth_config=self.admin_cfg)
        with TestClient(app) as client:
            # 1. Play a public game to lost and stage a failed-guess proposal
            start = client.post("/api/game/start").json()
            sid = start["session_id"]
            curr = start
            for step in range(36):
                if curr["mode"] == "question":
                    curr = client.post(
                        f"/api/game/{sid}/answer",
                        json={"question_id": curr["current_question"]["id"], "answer_value": 1.0 if step % 2 == 0 else 0.0},
                    ).json()
                elif curr["mode"] == "guess":
                    curr = client.post(
                        f"/api/game/{sid}/guess",
                        json={"is_correct": False, "end_now_on_wrong": True},
                    ).json()
                    break

            self.assertEqual(curr["status"], "lost")
            fg = client.post(
                f"/api/game/{sid}/failed-guess",
                json={
                    "submission_type": "new_entity",
                    "proposed_name": "شخصية تجريبية جديدة",
                    "proposed_description": "وصف تجريبي",
                    "distinguishing_question": "هل هذه شخصية تجريبية مميزة جداً؟",
                    "target_answer": 1.0,
                    "wrong_answer": 0.0,
                },
            )
            self.assertEqual(fg.status_code, 200)

            # 2. Authenticate as admin
            login = client.post("/api/admin/auth/login", json={"password": DUMMY_TEST_PASSWORD})
            self.assertEqual(login.status_code, 200)
            csrf = login.json()["csrf_token"]
            hdrs = {"X-CSRF-Token": csrf}

            ov0 = client.get("/api/admin/overview").json()
            self.assertEqual(ov0["entities_count"], 304)
            self.assertEqual(ov0["pending_entity_proposals"], 1)
            self.assertEqual(ov0["pending_question_proposals"], 1)

            ent_id = client.get("/api/admin/proposals/entities").json()["items"][0]["id"]
            q_id = client.get("/api/admin/proposals/questions").json()["items"][0]["id"]

            # Approve entity & question proposals
            rev_e = client.post(
                f"/api/admin/proposals/entities/{ent_id}/review",
                json={"decision": "approve", "note": "Verified in test"},
                headers=hdrs,
            )
            self.assertEqual(rev_e.status_code, 200)
            self.assertEqual(rev_e.json()["status"], "approved")

            rev_q = client.post(
                f"/api/admin/proposals/questions/{q_id}/review",
                json={"decision": "approve", "note": "Verified Q"},
                headers=hdrs,
            )
            self.assertEqual(rev_q.status_code, 200)
            self.assertEqual(rev_q.json()["status"], "approved")

            # Verify weight proposal can also be reviewed (reject one, approve one)
            weights_list = client.get("/api/admin/proposals/weights").json()["items"]
            self.assertGreaterEqual(len(weights_list), 2)
            w_rev = client.post(
                f"/api/admin/proposals/weights/{weights_list[0]['proposal_id']}/review",
                json={"decision": "approve", "note": "Verified weight"},
                headers=hdrs,
            )
            self.assertEqual(w_rev.status_code, 200)
            self.assertEqual(w_rev.json()["status"], "approved")

            ov1 = client.get("/api/admin/overview").json()
            self.assertEqual(ov1["entities_count"], 305)
            self.assertEqual(ov1["questions_count"], 421)
            self.assertGreater(ov1["kb_version"], ov0["kb_version"])


if __name__ == "__main__":
    unittest.main()

"""Comprehensive tests for Knowledge Lab service, optimizer parity, Gemini prompt/parse, and rollback API."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

from admin_auth import AdminAuthConfig, hash_password
from api import create_app
from backend import build_sqlite_backend
import kb_optimizer
from migrations import apply_migrations
from sqlite_repositories import SQLiteKnowledgeBaseRepository, SQLiteUnitOfWork

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")

DUMMY_TEST_PASSWORD = "unit-test-only-lab-password"
DUMMY_TEST_SECRET = "unit-test-only-lab-signing-secret-with-more-than-32-chars"


class KnowledgeLabTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_lab_test_")
        self.db_path = os.path.join(self.tmpdir, "lab_test.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)
        self.pw_hash = hash_password(DUMMY_TEST_PASSWORD, iterations=100_000)
        self.admin_cfg = AdminAuthConfig(
            password_hash=self.pw_hash,
            session_secret=DUMMY_TEST_SECRET,
            session_ttl_seconds=3600,
            cors_origins=("https://akinator-clone-admin.vercel.app",),
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_snapshot_analysis_matches_sqlite_analyze_knowledge_base(self):
        file_report = kb_optimizer.analyze_knowledge_base(self.db_path)
        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data(load_known_only=True)
            state_counts = uow.kb.get_weight_state_counts()
        entities = [{"id": eid, "name": name, "description": desc} for eid, name, desc in snap.entities]
        questions = [{"id": qid, "text": text} for qid, text in snap.questions]
        snap_report = kb_optimizer.analyze_snapshot(
            entities,
            questions,
            snap.known_weights,
            state_counts=state_counts,
            total_weight_rows=sum(state_counts.values()),
        )
        self.assertEqual(snap_report["overview"]["entities"], file_report["overview"]["entities"])
        self.assertEqual(snap_report["overview"]["questions"], file_report["overview"]["questions"])
        self.assertEqual(snap_report["overview"]["missing_pairs"], file_report["overview"]["missing_pairs"])
        self.assertEqual(snap_report["overview"]["weight_states"], file_report["overview"]["weight_states"])
        self.assertEqual(len(snap_report["duplicate_entities"]), len(file_report["duplicate_entities"]))
        self.assertEqual(len(snap_report["duplicate_questions"]), len(file_report["duplicate_questions"]))
        self.assertEqual(len(snap_report["inconsistent_patterns"]), len(file_report["inconsistent_patterns"]))

    def test_prompt_generation_modes_and_validation(self):
        container = build_sqlite_backend(self.db_path)
        lab = container.lab_service
        entities = lab.search_entities(limit=5)
        self.assertGreaterEqual(len(entities), 2)
        e1 = entities[0]
        e2 = entities[1]
        answers_view = lab.get_entity_answers(e1["id"])
        q1_id = answers_view["items"][0]["question_id"]
        q2_id = answers_view["items"][1]["question_id"]

        res_single = lab.build_gemini_prompt(
            mode="entity",
            entity_id=e1["id"],
            include_existing=True,
            max_questions=5,
        )
        self.assertEqual(res_single["mode"], "entity")
        self.assertEqual(res_single["entity_count"], 1)
        self.assertEqual(res_single["question_count"], 5)
        self.assertIn(e1["name"], res_single["prompt"])
        self.assertIn("source_urls", res_single["prompt"])
        self.assertIn('"version": "1.0"', res_single["prompt"])

        res_sel = lab.build_gemini_prompt(
            mode="selected_questions",
            entity_id=e1["id"],
            question_ids=[q1_id, q2_id],
            include_existing=False,
        )
        self.assertEqual(res_sel["question_count"], 2)
        self.assertIn(f"question_id={q1_id}", res_sel["prompt"])
        self.assertIn(f"question_id={q2_id}", res_sel["prompt"])

        res_batch = lab.build_gemini_prompt(
            mode="batch_entities",
            entity_ids=[e1["id"], e2["id"]],
            max_questions=4,
        )
        self.assertEqual(res_batch["entity_count"], 2)
        self.assertIn(f"entity_id={e1['id']}", res_batch["prompt"])
        self.assertIn(f"entity_id={e2['id']}", res_batch["prompt"])

        with self.assertRaises(ValueError):
            lab.build_gemini_prompt(mode="selected_questions", entity_id=e1["id"], question_ids=[])
        with self.assertRaises(ValueError):
            lab.build_gemini_prompt(mode="entity", entity_id=9999999)

    def test_gemini_response_parsing_validation_matching_and_conflicts_are_readonly(self):
        container = build_sqlite_backend(self.db_path)
        lab = container.lab_service

        # Pick an entity that has a strong known answer (Q1 or any known) and a missing/unknown answer
        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data(load_known_only=True)
            kb_ver_before = uow.kb.get_kb_version()
        ent_id, ent_name, _ = snap.entities[0]
        known_pair = next((eid, qid, w) for eid, qid, w in snap.known_weights if eid == ent_id and w in (0.0, 1.0))
        known_qid, known_w = known_pair[1], known_pair[2]
        opposite_ans = "no" if known_w >= 0.75 else "yes"

        # Find a question not in known weights for ent_id
        known_qids = {qid for eid, qid, _ in snap.known_weights if eid == ent_id}
        missing_q = next((qid, qtxt) for qid, qtxt in snap.questions if qid not in known_qids)
        missing_qid, missing_qtext = missing_q

        # Invalid JSON syntax returns parse_errors cleanly without mutating DB
        bad_json_res = lab.parse_and_validate_gemini_response("{not valid json")
        self.assertEqual(bad_json_res["summary"]["total"], 0)
        self.assertEqual(len(bad_json_res["parse_errors"]), 1)

        # Fenced JSON containing:
        # 1) valid new_fill matched by name/text fallback
        # 2) conflicting polarity flip against existing strong weight + missing evidence/url warnings
        # 3) invalid unknown entity + bad URL
        # 4) conflicting duplicate pair inside the same response
        sample_payload = {
            "version": "1.0",
            "items": [
                {
                    "entity_name": ent_name,
                    "question_text": missing_qtext,
                    "answer": "yes",
                    "confidence": 0.94,
                    "evidence": "Verified factual source.",
                    "source_urls": ["https://en.wikipedia.org/wiki/Example"],
                },
                {
                    "entity_id": ent_id,
                    "entity_name": "Wrong Display Name",
                    "question_id": known_qid,
                    "answer": opposite_ans,
                    "confidence": 0.88,
                },
                {
                    "entity_id": 9999999,
                    "question_id": known_qid,
                    "answer": "maybe_invalid",
                    "source_urls": ["ftp://not-http.example/file"],
                },
                {
                    "entity_id": ent_id,
                    "question_id": missing_qid,
                    "answer": "no",
                    "evidence": "Conflicting batch item",
                    "source_urls": ["https://example.org/other"],
                },
            ],
        }
        fenced = f"Here is the JSON:\n```json\n{json.dumps(sample_payload, ensure_ascii=False)}\n```"
        parsed = lab.parse_and_validate_gemini_response(fenced)

        self.assertEqual(parsed["parse_errors"], [])
        self.assertEqual(parsed["summary"]["total"], 4)
        self.assertEqual(parsed["summary"]["invalid"], 1)
        # Item 0 and 3 target the same (ent_id, missing_qid) with yes vs no -> both marked conflict
        self.assertEqual(parsed["items"][0]["status"], "conflict")
        self.assertEqual(parsed["items"][1]["status"], "conflict")
        self.assertTrue(any("تعارض" in w for w in parsed["items"][1]["warnings"]))
        self.assertTrue(any("لا يوجد دليل" in w for w in parsed["items"][1]["warnings"]))
        self.assertTrue(any("لا تطابق" in w or "لا يطابق" in w for w in parsed["items"][1]["warnings"]))
        self.assertEqual(parsed["items"][2]["status"], "invalid")
        self.assertGreaterEqual(len(parsed["items"][2]["errors"]), 2)

        # Verify parse NEVER modified DB
        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertEqual(uow.kb.get_kb_version(), kb_ver_before)
            self.assertEqual(uow.kb.get_weight(ent_id, known_qid)["weight"], known_w)

    def test_explicit_approval_cache_invalidation_history_and_rollback(self):
        container = build_sqlite_backend(self.db_path)
        lab = container.lab_service

        # Load KB first to prime KnowledgeBaseCache
        kb_before = container.load_knowledge_base()
        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data(load_known_only=True)
            ent_id = snap.entities[0][0]
            known_qid, old_known_w = next(
                (qid, w) for eid, qid, w in snap.known_weights if eid == ent_id and w in (0.0, 1.0)
            )
            # Pick a truly missing row (not in weights table at all)
            all_qids = [qid for qid, _ in snap.questions]
            existing_qids = {r["question_id"] for r in uow.kb.list_entity_weights(ent_id)}
            absent_qid = next((q for q in all_qids if q not in existing_qids), None)
            if absent_qid is None:
                # Delete one weight on a disposable DB if all pairs exist, to test absent -> inserted -> deleted rollback
                absent_qid = all_qids[-1]
                uow.review.delete_verified_weight(ent_id, absent_qid)

        new_for_existing = "probably_no" if old_known_w >= 0.75 else "probably_yes"
        expected_new_w = 0.25 if old_known_w >= 0.75 else 0.75

        applied = lab.apply_corrections(
            [
                {
                    "entity_id": ent_id,
                    "question_id": known_qid,
                    "answer": new_for_existing,
                    "source": "gemini_import",
                    "evidence": "Verified encyclopedia biography",
                    "source_urls": ["https://ar.wikipedia.org/wiki/Test"],
                    "confidence": 0.91,
                },
                {
                    "entity_id": ent_id,
                    "question_id": absent_qid,
                    "answer": "yes",
                    "source": "manual_edit",
                    "note": "Manual fill",
                },
            ],
            reviewer_note="Owner batch check",
        )
        self.assertEqual(applied["applied_count"], 2)
        self.assertGreater(applied["kb_version"], kb_before.kb_version)

        # Cache invalidated and reloaded with updated KB
        kb_after = container.load_knowledge_base()
        self.assertEqual(kb_after.kb_version, applied["kb_version"])

        # History contains both corrections with metadata
        hist = lab.list_history(limit=20, entity_id=ent_id)
        self.assertGreaterEqual(hist["count"], 2)
        corr_existing = next(h for h in hist["items"] if h["question_id"] == known_qid and h["action"] == "lab_weight_correction")
        corr_absent = next(h for h in hist["items"] if h["question_id"] == absent_qid and h["action"] == "lab_weight_correction")
        self.assertEqual(corr_existing["source"], "gemini_import")
        self.assertEqual(corr_existing["evidence"], "Verified encyclopedia biography")
        self.assertEqual(corr_existing["source_urls"], ["https://ar.wikipedia.org/wiki/Test"])
        self.assertEqual(corr_existing["reviewer_action"], "approved")
        self.assertTrue(corr_existing["can_rollback"])

        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertEqual(uow.kb.get_weight(ent_id, known_qid)["weight"], expected_new_w)
            self.assertEqual(uow.kb.get_weight(ent_id, absent_qid)["weight"], 1.0)

        # Roll back updated weight -> restores original exact value
        rb1 = lab.rollback_change(corr_existing["id"], note="Undo first")
        self.assertEqual(rb1["status"], "rolled_back")
        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertEqual(uow.kb.get_weight(ent_id, known_qid)["weight"], old_known_w)

        # Roll back newly inserted pair -> row deleted completely back to absent
        rb2 = lab.rollback_change(corr_absent["id"], note="Undo insert")
        self.assertEqual(rb2["status"], "rolled_back")
        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertIsNone(uow.kb.get_weight(ent_id, absent_qid))

        # Double rollback is rejected & history shows is_rolled_back
        with self.assertRaises(ValueError):
            lab.rollback_change(corr_existing["id"])
        hist_after = lab.list_history(limit=20, entity_id=ent_id)
        rechecked = next(h for h in hist_after["items"] if h["id"] == corr_existing["id"])
        self.assertTrue(rechecked["is_rolled_back"])
        self.assertFalse(rechecked["can_rollback"])

    def test_http_auth_csrf_large_body_and_full_lab_endpoints(self):
        app = create_app(
            db_path=self.db_path,
            cors_origins=["https://akinator-web-nine.vercel.app"],
            admin_auth_config=self.admin_cfg,
        )
        with TestClient(app) as client:
            # 1. Public openapi excludes /api/admin/lab/* (include_in_schema=False)
            openapi_paths = set(client.get("/openapi.json").json()["paths"].keys())
            self.assertFalse(any(p.startswith("/api/admin/") for p in openapi_paths))

            # 2. All Lab endpoints reject unauthenticated callers with 401
            for path in (
                "/api/admin/lab/entities",
                "/api/admin/lab/entities/1/answers",
                "/api/admin/lab/quality",
                "/api/admin/lab/history",
            ):
                self.assertEqual(client.get(path).status_code, 401, path)
            for path, payload in (
                ("/api/admin/lab/gemini/prompt", {"mode": "entity", "entity_id": 1}),
                ("/api/admin/lab/gemini/parse", {"raw_text": "[]"}),
                (
                    "/api/admin/lab/corrections/apply",
                    {"corrections": [{"entity_id": 1, "question_id": 1, "answer": "yes"}]},
                ),
                ("/api/admin/lab/history/1/rollback", {}),
            ):
                self.assertEqual(client.post(path, json=payload).status_code, 401, path)

            # 3. Login & obtain CSRF token
            login = client.post("/api/admin/auth/login", json={"password": DUMMY_TEST_PASSWORD})
            self.assertEqual(login.status_code, 200)
            csrf = login.json()["csrf_token"]

            # 4. Missing or wrong CSRF rejected with 403 on all mutating lab routes
            for path, payload in (
                ("/api/admin/lab/gemini/prompt", {"mode": "entity", "entity_id": 1}),
                ("/api/admin/lab/gemini/parse", {"raw_text": "[]"}),
                (
                    "/api/admin/lab/corrections/apply",
                    {"corrections": [{"entity_id": 1, "question_id": 1, "answer": "yes"}]},
                ),
                ("/api/admin/lab/history/1/rollback", {}),
            ):
                self.assertEqual(client.post(path, json=payload).status_code, 403, path)
                self.assertEqual(
                    client.post(path, json=payload, headers={"X-CSRF-Token": "wrong"}).status_code,
                    403,
                    path,
                )

            # 5. Entity search & answers & quality report
            ents = client.get("/api/admin/lab/entities?limit=5").json()
            self.assertGreaterEqual(ents["count"], 1)
            eid = ents["items"][0]["id"]
            ans_view = client.get(f"/api/admin/lab/entities/{eid}/answers?filter=all").json()
            qid = ans_view["items"][0]["question_id"]

            qual = client.get("/api/admin/lab/quality")
            self.assertEqual(qual.status_code, 200)
            self.assertIn("inconsistent_patterns", qual.json())

            # 6. Large Gemini parse (>16KB) allowed on /api/admin/lab/*
            padding = "x" * 20_000
            big_raw = json.dumps(
                {
                    "version": "1.0",
                    "items": [
                        {
                            "entity_id": eid,
                            "question_id": qid,
                            "answer": "yes",
                            "evidence": padding,
                            "source_urls": ["https://example.org/article"],
                        }
                    ],
                }
            )
            parsed_resp = client.post(
                "/api/admin/lab/gemini/parse",
                json={"raw_text": big_raw},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(parsed_resp.status_code, 200)
            self.assertEqual(parsed_resp.json()["summary"]["total"], 1)

            # 7. Apply & rollback via HTTP
            apply_resp = client.post(
                "/api/admin/lab/corrections/apply",
                json={
                    "corrections": [
                        {
                            "entity_id": eid,
                            "question_id": qid,
                            "answer": "probably_yes",
                            "source": "gemini_import",
                            "evidence": "Verified",
                            "source_urls": ["https://example.org/source"],
                            "confidence": 0.9,
                        }
                    ],
                    "reviewer_note": "HTTP test",
                },
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(apply_resp.status_code, 200)
            self.assertEqual(apply_resp.json()["applied_count"], 1)

            hist_resp = client.get(f"/api/admin/lab/history?entity_id={eid}")
            self.assertEqual(hist_resp.status_code, 200)
            audit_id = hist_resp.json()["items"][0]["id"]

            rb_resp = client.post(
                f"/api/admin/lab/history/{audit_id}/rollback",
                json={"note": "Revert HTTP test"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(rb_resp.status_code, 200)
            self.assertEqual(rb_resp.json()["status"], "rolled_back")


if __name__ == "__main__":
    unittest.main()

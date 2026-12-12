import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from api import create_app
from db import SQLiteDatabase
from engine import KnowledgeBase
from migrations import apply_migrations

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _layer3_digest(db_path: str) -> str:
    conn = sqlite3.connect(db_path)
    try:
        payload = {
            "entities": conn.execute("SELECT id, name, description FROM entities ORDER BY id").fetchall(),
            "questions": conn.execute("SELECT id, text FROM questions ORDER BY id").fetchall(),
            "weights": conn.execute(
                "SELECT entity_id, question_id, weight, count, state FROM weights "
                "ORDER BY entity_id, question_id"
            ).fetchall(),
        }
    finally:
        conn.close()
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


class ApiSessionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m43_")
        self.db_path = os.path.join(self.tmpdir, "lifecycle_test.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)
        self.app = create_app(db_path=self.db_path)
        self.kb = KnowledgeBase.from_sqlite_path(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _drive_yes_until_guess(self, client: TestClient, session_id: str, state: dict) -> dict:
        while state["mode"] == "question":
            q_id = state["current_question"]["id"]
            resp = client.post(
                f"/api/game/{session_id}/answer",
                json={"question_id": q_id, "answer_value": 1.0},
            )
            self.assertEqual(resp.status_code, 200)
            state = resp.json()
        return state

    def test_read_active_and_nonexistent_sessions(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/api/game/does-not-exist").status_code, 404)

            started = client.post("/api/game/start").json()
            sid = started["session_id"]

            r1 = client.get(f"/api/game/{sid}")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json()["session_id"], sid)
            self.assertEqual(r1.json()["status"], "in_progress")
            self.assertEqual(r1.json()["current_question"], started["current_question"])

            ans = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": started["current_question"]["id"], "answer_value": 1.0},
            ).json()

            r2 = client.get(f"/api/game/{sid}")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["questions_count"], 1)
            self.assertTrue(r2.json()["can_undo"])
            self.assertEqual(r2.json()["current_question"], ans["current_question"])

    def test_read_completed_and_abandoned_sessions_and_mutation_rejection(self):
        with TestClient(self.app) as client:
            # 1. Completed session (won)
            s_won = client.post("/api/game/start").json()
            sid_won = s_won["session_id"]
            s_won = self._drive_yes_until_guess(client, sid_won, s_won)
            won_resp = client.post(f"/api/game/{sid_won}/guess", json={"is_correct": True})
            self.assertEqual(won_resp.status_code, 200)
            self.assertEqual(won_resp.json()["status"], "won")

            read_won = client.get(f"/api/game/{sid_won}")
            self.assertEqual(read_won.status_code, 200)
            self.assertEqual(read_won.json()["status"], "won")
            self.assertEqual(read_won.json()["submission_mode"], "confirmed_guess")

            self.assertEqual(client.post(f"/api/game/{sid_won}/undo").status_code, 409)
            self.assertEqual(
                client.post(
                    f"/api/game/{sid_won}/failed-guess",
                    json={"submission_type": "new_entity", "proposed_name": "Late Entry"},
                ).status_code,
                409,
            )

            # 2. Stale session becomes lazily abandoned on GET and rejects mutations with 410
            s_stale = client.post("/api/game/start").json()
            sid_stale = s_stale["session_id"]
            old_ts = _iso(datetime.now(timezone.utc) - timedelta(minutes=45))
            with SQLiteDatabase(self.db_path) as db:
                with db.transaction("IMMEDIATE"):
                    db.execute(
                        "UPDATE game_sessions SET started_at = ?, last_activity_at = ? WHERE id = ?",
                        (old_ts, old_ts, sid_stale),
                    )

            read_stale = client.get(f"/api/game/{sid_stale}")
            self.assertEqual(read_stale.status_code, 200)
            self.assertEqual(read_stale.json()["status"], "abandoned")
            self.assertEqual(read_stale.json()["ended_at"], old_ts)

            self.assertEqual(client.post(f"/api/game/{sid_stale}/undo").status_code, 410)
            self.assertEqual(
                client.post(
                    f"/api/game/{sid_stale}/failed-guess",
                    json={"submission_type": "new_entity", "proposed_name": "Abandoned Hero"},
                ).status_code,
                410,
            )

    def test_undo_restores_previous_state_and_rejects_empty_history(self):
        with TestClient(self.app) as client:
            s0 = client.post("/api/game/start").json()
            sid = s0["session_id"]
            q1 = s0["current_question"]["id"]

            # Undo with no history -> 409
            self.assertEqual(client.post(f"/api/game/{sid}/undo").status_code, 409)

            s1 = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": q1, "answer_value": 1.0},
            ).json()
            q2 = s1["current_question"]["id"]

            s2 = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": q2, "answer_value": 0.75},
            ).json()
            self.assertEqual(s2["questions_count"], 2)

            # Undo Q2 -> restores exact question Q2 and counts == 1
            after_undo = client.post(f"/api/game/{sid}/undo")
            self.assertEqual(after_undo.status_code, 200)
            u1 = after_undo.json()
            self.assertEqual(u1["questions_count"], 1)
            self.assertEqual(u1["current_question"]["id"], q2)
            self.assertTrue(u1["can_undo"])

            # Re-answer Q2 cleanly, then undo back down to 0
            s2_reanswered = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": q2, "answer_value": 0.0},
            )
            self.assertEqual(s2_reanswered.status_code, 200)
            self.assertEqual(s2_reanswered.json()["questions_count"], 2)

            self.assertEqual(client.post(f"/api/game/{sid}/undo").status_code, 200)
            u0 = client.post(f"/api/game/{sid}/undo").json()
            self.assertEqual(u0["questions_count"], 0)
            self.assertEqual(u0["current_question"]["id"], q1)
            self.assertFalse(u0["can_undo"])
            self.assertEqual(client.post(f"/api/game/{sid}/undo").status_code, 409)

    def test_failed_guess_existing_and_new_entity_stage_proposals_without_touching_layer3(self):
        before_digest = _layer3_digest(self.db_path)

        with TestClient(self.app) as client:
            # Case A: Lost round -> existing_entity submission + distinguishing question
            s1 = client.post("/api/game/start").json()
            sid1 = s1["session_id"]
            s1 = self._drive_yes_until_guess(client, sid1, s1)
            guessed_id = s1["pending_guess"]["entity_id"]
            client.post(f"/api/game/{sid1}/guess", json={"is_correct": False, "end_now_on_wrong": True})

            other_entity_id = next(e[0] for e in self.kb.entities if e[0] != guessed_id)
            sub_existing = client.post(
                f"/api/game/{sid1}/failed-guess",
                json={
                    "submission_type": "existing_entity",
                    "existing_entity_id": other_entity_id,
                    "distinguishing_question": "Does this existing hero carry an artifact?",
                    "target_answer": 1.0,
                    "wrong_answer": 0.0,
                },
            )
            self.assertEqual(sub_existing.status_code, 200)
            d1 = sub_existing.json()
            self.assertEqual(d1["status"], "lost")
            self.assertEqual(d1["submission_mode"], "selected_existing")
            self.assertEqual(d1["correct_entity_id"], other_entity_id)

            # Duplicate failed-guess submission for the same lost round -> 409
            self.assertEqual(
                client.post(
                    f"/api/game/{sid1}/failed-guess",
                    json={"submission_type": "existing_entity", "existing_entity_id": other_entity_id},
                ).status_code,
                409,
            )

            # Case B: Lost round -> new_entity submission + distinguishing question
            s2 = client.post("/api/game/start").json()
            sid2 = s2["session_id"]
            self._drive_yes_until_guess(client, sid2, s2)
            client.post(f"/api/game/{sid2}/guess", json={"is_correct": False, "end_now_on_wrong": True})

            sub_new = client.post(
                f"/api/game/{sid2}/failed-guess",
                json={
                    "submission_type": "new_entity",
                    "proposed_name": "Staged Web Character",
                    "proposed_description": "Submitted via API failed-guess",
                    "distinguishing_question": "Was Staged Web Character created in 2026?",
                    "target_answer": 1.0,
                    "wrong_answer": 0.0,
                },
            )
            self.assertEqual(sub_new.status_code, 200)
            d2 = sub_new.json()
            self.assertEqual(d2["submission_mode"], "suggested_new")
            self.assertIsNone(d2["correct_entity_id"])
            self.assertEqual(d2["correct_entity_name"], "Staged Web Character")

        # Verify Layer 3 is untouched while Layer 2 holds pending proposals for human review
        self.assertEqual(_layer3_digest(self.db_path), before_digest)
        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM entity_proposals WHERE status='pending'")[0], 1)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM question_proposals WHERE status='pending'")[0], 2)
            self.assertGreaterEqual(
                db.fetchone("SELECT COUNT(*) FROM knowledge_proposals WHERE status='pending'")[0],
                4,
            )

    def test_invalid_failed_guess_payloads_and_state_errors(self):
        with TestClient(self.app) as client:
            # Nonexistent session IDs -> 404
            self.assertEqual(client.post("/api/game/missing-id/undo").status_code, 404)
            self.assertEqual(
                client.post(
                    "/api/game/missing-id/failed-guess",
                    json={"submission_type": "new_entity", "proposed_name": "Ghost"},
                ).status_code,
                404,
            )

            # In-progress session cannot accept failed-guess -> 409
            s = client.post("/api/game/start").json()
            sid = s["session_id"]
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/failed-guess",
                    json={"submission_type": "new_entity", "proposed_name": "Too Early"},
                ).status_code,
                409,
            )

            # Drive session to lost state
            self._drive_yes_until_guess(client, sid, s)
            client.post(f"/api/game/{sid}/guess", json={"is_correct": False, "end_now_on_wrong": True})

            # Malformed payloads -> 422
            for bad_payload in (
                {"submission_type": "invalid_type"},
                {"submission_type": "existing_entity"},
                {"submission_type": "existing_entity", "existing_entity_id": True},
                {"submission_type": "new_entity", "proposed_name": "   "},
                {
                    "submission_type": "new_entity",
                    "proposed_name": "Valid Name",
                    "distinguishing_question": "Missing answer values?",
                },
                {
                    "submission_type": "new_entity",
                    "proposed_name": "Valid Name",
                    "distinguishing_question": "Unknown answer 0.5 rejected?",
                    "target_answer": 0.5,
                    "wrong_answer": 0.0,
                },
                {"submission_type": "new_entity", "proposed_name": "Valid Name", "extra": 1},
            ):
                resp = client.post(f"/api/game/{sid}/failed-guess", json=bad_payload)
                self.assertEqual(resp.status_code, 422, f"Expected 422 for {bad_payload}")

            # Nonexistent existing_entity_id -> 400
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/failed-guess",
                    json={"submission_type": "existing_entity", "existing_entity_id": 9999999},
                ).status_code,
                400,
            )

            # Duplicate of already-verified entity name -> 400 + atomic rollback of failed_guess_submissions
            existing_name = self.kb.entities[0][1]
            dup_resp = client.post(
                f"/api/game/{sid}/failed-guess",
                json={"submission_type": "new_entity", "proposed_name": f"  {existing_name}  "},
            )
            self.assertEqual(dup_resp.status_code, 400)
            with SQLiteDatabase(self.db_path) as db:
                self.assertEqual(
                    db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions WHERE game_id = ?", (sid,))[0],
                    0,
                )

    def test_session_isolation_across_read_undo_and_failed_guess(self):
        with TestClient(self.app) as client:
            s1 = client.post("/api/game/start").json()
            s2 = client.post("/api/game/start").json()
            sid1, sid2 = s1["session_id"], s2["session_id"]

            # Advance s1 two steps
            q1 = s1["current_question"]["id"]
            s1_step1 = client.post(
                f"/api/game/{sid1}/answer", json={"question_id": q1, "answer_value": 1.0}
            ).json()
            q2 = s1_step1["current_question"]["id"]
            client.post(f"/api/game/{sid1}/answer", json={"question_id": q2, "answer_value": 0.0})

            # Drive s2 to lost and submit failed guess
            s2_guess = self._drive_yes_until_guess(client, sid2, s2)
            client.post(f"/api/game/{sid2}/guess", json={"is_correct": False, "end_now_on_wrong": True})
            fg_resp = client.post(
                f"/api/game/{sid2}/failed-guess",
                json={"submission_type": "new_entity", "proposed_name": "Isolated Hero"},
            )
            self.assertEqual(fg_resp.status_code, 200)

            # Undo in s1 affects only s1 while s2 remains lost with submission preserved
            u1 = client.post(f"/api/game/{sid1}/undo")
            self.assertEqual(u1.status_code, 200)
            self.assertEqual(u1.json()["questions_count"], 1)
            self.assertEqual(u1.json()["current_question"]["id"], q2)

            r2 = client.get(f"/api/game/{sid2}").json()
            self.assertEqual(r2["status"], "lost")
            self.assertEqual(r2["submission_mode"], "suggested_new")
            self.assertEqual(r2["correct_entity_name"], "Isolated Hero")


if __name__ == "__main__":
    unittest.main(verbosity=2)

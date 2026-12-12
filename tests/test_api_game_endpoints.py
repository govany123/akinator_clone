import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import uuid

from fastapi.testclient import TestClient

from api import create_app
from db import compute_file_sha256
from engine import KnowledgeBase
from migrations import apply_migrations

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")

EXPECTED_PUBLIC_KEYS = frozenset(
    {
        "session_id",
        "status",
        "mode",
        "questions_count",
        "max_questions",
        "guesses_count",
        "max_guesses",
        "wrong_guesses_count",
        "can_undo",
        "current_question",
        "pending_guess",
        "final_guessed_entity_id",
        "final_guessed_entity_name",
        "correct_entity_id",
        "correct_entity_name",
        "submission_mode",
        "top_candidates",
        "started_at",
        "last_activity_at",
        "ended_at",
    }
)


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


class CoreGameApiEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m42_")
        self.db_path = os.path.join(self.tmpdir, "game_api_test.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)
        self.app = create_app(db_path=self.db_path)
        self.kb = KnowledgeBase.from_sqlite_path(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    @staticmethod
    def _snap_answer(raw: float) -> float:
        return min((0.0, 0.25, 0.5, 0.75, 1.0), key=lambda v: abs(v - raw))

    def _drive_until_guess(self, client: TestClient, session_id: str, state: dict, target_idx: int = 0) -> dict:
        while state["mode"] == "question":
            q_id = state["current_question"]["id"]
            q_idx = self.kb.q_index[q_id]
            ans = float(self.kb.weight_matrix[target_idx, q_idx]) if self.kb.known_mask[target_idx, q_idx] else 0.5
            resp = client.post(
                f"/api/game/{session_id}/answer",
                json={"question_id": q_id, "answer_value": self._snap_answer(ans)},
            )
            self.assertEqual(resp.status_code, 200)
            state = resp.json()
        return state

    def test_start_game_returns_valid_session_and_first_question(self):
        with TestClient(self.app) as client:
            resp = client.post("/api/game/start")
            self.assertEqual(resp.status_code, 201)
            data = resp.json()

            parsed = uuid.UUID(data["session_id"])
            self.assertEqual(parsed.version, 4)
            self.assertEqual(data["status"], "in_progress")
            self.assertEqual(data["mode"], "question")
            self.assertEqual(data["questions_count"], 0)
            self.assertEqual(data["guesses_count"], 0)
            self.assertEqual(data["wrong_guesses_count"], 0)
            self.assertFalse(data["can_undo"])
            self.assertIsNotNone(data["current_question"])
            self.assertIsInstance(data["current_question"]["id"], int)
            self.assertTrue(data["current_question"]["text"])
            self.assertIsNone(data["pending_guess"])
            self.assertEqual(data["top_candidates"], [])

    def test_submit_answers_and_confirm_correct_guess_preserves_layer3(self):
        before_digest = _layer3_digest(self.db_path)
        target_idx = 0
        target_id = self.kb.entities[target_idx][0]

        with TestClient(self.app) as client:
            start_resp = client.post("/api/game/start")
            self.assertEqual(start_resp.status_code, 201)
            state = start_resp.json()
            sid = state["session_id"]

            while state["status"] == "in_progress":
                state = self._drive_until_guess(client, sid, state, target_idx=target_idx)
                self.assertEqual(state["mode"], "guess")
                self.assertIsNotNone(state["pending_guess"])
                guessed_id = state["pending_guess"]["entity_id"]

                guess_resp = client.post(
                    f"/api/game/{sid}/guess",
                    json={"is_correct": guessed_id == target_id},
                )
                self.assertEqual(guess_resp.status_code, 200)
                state = guess_resp.json()
                if state["status"] == "won":
                    break

            self.assertEqual(state["status"], "won")
            self.assertEqual(state["mode"], "won")
            self.assertEqual(state["correct_entity_id"], target_id)
            self.assertEqual(state["final_guessed_entity_id"], target_id)
            self.assertIsNotNone(state["ended_at"])
            self.assertGreater(state["questions_count"], 0)

        self.assertEqual(_layer3_digest(self.db_path), before_digest)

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

    def test_wrong_guess_continue_and_end_now_on_wrong_to_lost(self):
        with TestClient(self.app) as client:
            # Round 1: wrong guess with end_now_on_wrong=False continues questioning
            s1 = client.post("/api/game/start").json()
            sid1 = s1["session_id"]
            s1_guess = self._drive_yes_until_guess(client, sid1, s1)
            self.assertEqual(s1_guess["mode"], "guess")

            cont_resp = client.post(
                f"/api/game/{sid1}/guess",
                json={"is_correct": False, "end_now_on_wrong": False},
            )
            self.assertEqual(cont_resp.status_code, 200)
            cont_data = cont_resp.json()
            self.assertEqual(cont_data["status"], "in_progress")
            self.assertEqual(cont_data["mode"], "question")
            self.assertEqual(cont_data["wrong_guesses_count"], 1)
            self.assertIsNotNone(cont_data["current_question"])
            self.assertIsNone(cont_data["pending_guess"])

            # Round 2: wrong guess with end_now_on_wrong=True ends round as lost with candidates
            s2 = client.post("/api/game/start").json()
            sid2 = s2["session_id"]
            self._drive_yes_until_guess(client, sid2, s2)
            lost_resp = client.post(
                f"/api/game/{sid2}/guess",
                json={"is_correct": False, "end_now_on_wrong": True},
            )
            self.assertEqual(lost_resp.status_code, 200)
            lost_data = lost_resp.json()
            self.assertEqual(lost_data["status"], "lost")
            self.assertEqual(lost_data["mode"], "lost")
            self.assertEqual(lost_data["wrong_guesses_count"], 1)
            self.assertIsNotNone(lost_data["ended_at"])
            self.assertTrue(len(lost_data["top_candidates"]) > 0)

    def test_invalid_session_ids_and_invalid_inputs_and_state_conflicts(self):
        with TestClient(self.app) as client:
            # Unknown session ID -> 404
            self.assertEqual(
                client.post(
                    "/api/game/does-not-exist/answer",
                    json={"question_id": 1, "answer_value": 1.0},
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/api/game/does-not-exist/guess",
                    json={"is_correct": True},
                ).status_code,
                404,
            )

            started = client.post("/api/game/start").json()
            sid = started["session_id"]
            q_id = started["current_question"]["id"]

            # Invalid answer values / booleans / extra fields -> 422
            for bad_payload in (
                {"question_id": q_id, "answer_value": 0.6},
                {"question_id": q_id, "answer_value": -1.0},
                {"question_id": q_id, "answer_value": "yes"},
                {"question_id": q_id, "answer_value": True},
                {"question_id": True, "answer_value": 1.0},
                {"question_id": q_id, "answer_value": 1.0, "extra": "unexpected"},
            ):
                resp = client.post(f"/api/game/{sid}/answer", json=bad_payload)
                self.assertEqual(resp.status_code, 422, f"Expected 422 for {bad_payload}")

            # Unknown question_id -> 400
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": 9999999, "answer_value": 1.0},
                ).status_code,
                400,
            )

            # Guessing while in question mode -> 409
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/guess",
                    json={"is_correct": True},
                ).status_code,
                409,
            )

            # Answering same question twice -> 409
            first_ans = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": q_id, "answer_value": 1.0},
            )
            self.assertEqual(first_ans.status_code, 200)
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": q_id, "answer_value": 0.0},
                ).status_code,
                409,
            )

            # Drive to guess mode -> answering while guess is pending -> 409
            guess_state = self._drive_until_guess(client, sid, first_ans.json(), target_idx=0)
            self.assertEqual(guess_state["mode"], "guess")
            next_unasked_q = next(
                q[0] for q in self.kb.questions if q[0] != q_id
            )
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": next_unasked_q, "answer_value": 1.0},
                ).status_code,
                409,
            )

    def test_independent_simultaneous_sessions(self):
        with TestClient(self.app) as client:
            s1 = client.post("/api/game/start").json()
            s2 = client.post("/api/game/start").json()
            self.assertNotEqual(s1["session_id"], s2["session_id"])
            self.assertEqual(s1["current_question"]["id"], s2["current_question"]["id"])

            q1_id = s1["current_question"]["id"]
            # Interleave divergent answers across s1 (Yes) and s2 (No)
            s1_step1 = client.post(
                f"/api/game/{s1['session_id']}/answer",
                json={"question_id": q1_id, "answer_value": 1.0},
            ).json()
            s2_step1 = client.post(
                f"/api/game/{s2['session_id']}/answer",
                json={"question_id": q1_id, "answer_value": 0.0},
            ).json()

            self.assertEqual(s1_step1["questions_count"], 1)
            self.assertEqual(s2_step1["questions_count"], 1)
            self.assertNotEqual(
                s1_step1["current_question"]["id"],
                s2_step1["current_question"]["id"],
            )

            # Advance s1 a second step and verify s2 remains unaffected on question count 1
            s1_step2 = client.post(
                f"/api/game/{s1['session_id']}/answer",
                json={"question_id": s1_step1["current_question"]["id"], "answer_value": 1.0},
            ).json()
            self.assertEqual(s1_step2["questions_count"], 2)

            s2_step2 = client.post(
                f"/api/game/{s2['session_id']}/answer",
                json={"question_id": s2_step1["current_question"]["id"], "answer_value": 0.0},
            ).json()
            self.assertEqual(s2_step2["questions_count"], 2)

    def test_responses_contain_only_public_json_safe_fields_and_no_db_paths(self):
        route_paths = {getattr(route, "path", None) for route in self.app.routes}
        self.assertIn("/health", route_paths)
        self.assertIn("/api/game/start", route_paths)
        self.assertIn("/api/game/{session_id}/answer", route_paths)
        self.assertIn("/api/game/{session_id}/guess", route_paths)
        self.assertIn("/api/game/{session_id}", route_paths)
        self.assertIn("/api/game/{session_id}/undo", route_paths)
        self.assertIn("/api/game/{session_id}/failed-guess", route_paths)
        self.assertFalse(any(p and p.startswith("/api/admin") for p in route_paths))

        with TestClient(self.app) as client:
            start_json = client.post("/api/game/start").json()
            self.assertEqual(set(start_json.keys()), EXPECTED_PUBLIC_KEYS)

            ans_json = client.post(
                f"/api/game/{start_json['session_id']}/answer",
                json={"question_id": start_json["current_question"]["id"], "answer_value": 1.0},
            ).json()
            self.assertEqual(set(ans_json.keys()), EXPECTED_PUBLIC_KEYS)

            guess_state = self._drive_until_guess(client, ans_json["session_id"], ans_json)
            self.assertEqual(set(guess_state.keys()), EXPECTED_PUBLIC_KEYS)
            self.assertEqual(
                set(guess_state["pending_guess"].keys()),
                {
                    "attempt_no",
                    "entity_id",
                    "entity_name",
                    "entity_description",
                    "confidence_score",
                    "questions_asked_so_far",
                    "outcome",
                },
            )

            end_resp = client.post(
                f"/api/game/{ans_json['session_id']}/guess",
                json={"is_correct": True},
            ).json()
            self.assertEqual(set(end_resp.keys()), EXPECTED_PUBLIC_KEYS)

            err_resp = client.post(
                "/api/game/nonexistent/guess",
                json={"is_correct": True},
            ).json()

            combined_text = json.dumps([start_json, ans_json, guess_state, end_resp, err_resp])
            self.assertNotIn(self.db_path, combined_text)
            self.assertNotIn(".db", combined_text)
            self.assertNotIn("entropy_before", combined_text)
            self.assertNotIn("source_channel", combined_text)
            self.assertNotIn("failed_submission", combined_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)

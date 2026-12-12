import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

from api import MAX_ENTITY_SEARCH_LIMIT, create_app
from engine import KnowledgeBase
from migrations import apply_migrations

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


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


class ApiEntitiesAndAbandonTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m44_")
        self.db_path = os.path.join(self.tmpdir, "entities_abandon_test.db")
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

    def test_entity_search_matching_empty_whitespace_and_limits(self):
        target_name = self.kb.entities[0][1]
        query_token = target_name.split()[0]

        with TestClient(self.app) as client:
            matched = client.get("/api/entities/search", params={"q": query_token, "limit": 10})
            self.assertEqual(matched.status_code, 200)
            m_data = matched.json()
            self.assertEqual(set(m_data.keys()), {"query", "limit", "count", "items"})
            self.assertEqual(m_data["query"], query_token)
            self.assertEqual(m_data["limit"], 10)
            self.assertEqual(m_data["count"], len(m_data["items"]))
            self.assertGreaterEqual(m_data["count"], 1)
            self.assertTrue(any(item["id"] == self.kb.entities[0][0] for item in m_data["items"]))
            self.assertEqual(set(m_data["items"][0].keys()), {"id", "name", "description"})

            empty_resp = client.get("/api/entities/search", params={"q": "", "limit": 5})
            self.assertEqual(empty_resp.status_code, 200)
            e_data = empty_resp.json()
            self.assertEqual(e_data["query"], "")
            self.assertEqual(e_data["limit"], 5)
            self.assertEqual(e_data["count"], 5)
            self.assertEqual(len(e_data["items"]), 5)

            ws_resp = client.get("/api/entities/search", params={"q": "   ", "limit": 5})
            self.assertEqual(ws_resp.status_code, 200)
            self.assertEqual(ws_resp.json(), e_data)

            # Invalid bounds -> 422
            for bad_params in (
                {"limit": 0},
                {"limit": -3},
                {"limit": MAX_ENTITY_SEARCH_LIMIT + 1},
                {"q": "x" * 121},
            ):
                resp = client.get("/api/entities/search", params=bad_params)
                self.assertEqual(resp.status_code, 422, f"Expected 422 for {bad_params}")

    def test_entity_search_returns_verified_only_and_excludes_pending_proposals(self):
        before_digest = _layer3_digest(self.db_path)
        self.app.state.backend.proposal_service.create_entity_proposal(
            name="Unique Pending Proposal Hero XYZ",
            description="Pending proposal only",
        )
        self.assertEqual(_layer3_digest(self.db_path), before_digest)

        with TestClient(self.app) as client:
            resp = client.get("/api/entities/search", params={"q": "Unique Pending Proposal"})
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["count"], 0)
            self.assertEqual(data["items"], [])

    def test_abandon_active_session_repeated_abandon_and_read_after(self):
        with TestClient(self.app) as client:
            # Active session in guess mode -> abandoning finalizes session and pending guess
            started = client.post("/api/game/start").json()
            sid = started["session_id"]
            guess_state = self._drive_yes_until_guess(client, sid, started)
            self.assertEqual(guess_state["mode"], "guess")
            self.assertIsNotNone(guess_state["pending_guess"])

            first_abandon = client.post(f"/api/game/{sid}/abandon")
            self.assertEqual(first_abandon.status_code, 200)
            a1 = first_abandon.json()
            self.assertEqual(a1["session_id"], sid)
            self.assertEqual(a1["status"], "abandoned")
            self.assertEqual(a1["mode"], "abandoned")
            self.assertIsNotNone(a1["ended_at"])
            self.assertIsNone(a1["current_question"])
            self.assertIsNone(a1["pending_guess"])

            # Repeated abandon is idempotent and preserves original ended_at
            repeat_abandon = client.post(f"/api/game/{sid}/abandon")
            self.assertEqual(repeat_abandon.status_code, 200)
            a2 = repeat_abandon.json()
            self.assertEqual(a2["status"], "abandoned")
            self.assertEqual(a2["ended_at"], a1["ended_at"])

            # GET afterward preserves abandoned state and timestamps
            read_after = client.get(f"/api/game/{sid}")
            self.assertEqual(read_after.status_code, 200)
            self.assertEqual(read_after.json()["status"], "abandoned")
            self.assertEqual(read_after.json()["ended_at"], a1["ended_at"])

            # Mutations on explicitly abandoned session return 410
            self.assertEqual(client.post(f"/api/game/{sid}/undo").status_code, 410)
            self.assertEqual(
                client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": started["current_question"]["id"], "answer_value": 1.0},
                ).status_code,
                410,
            )

    def test_abandon_unknown_and_completed_sessions(self):
        with TestClient(self.app) as client:
            # Unknown session -> 404
            self.assertEqual(client.post("/api/game/unknown-session/abandon").status_code, 404)

            # Completed won session -> preserves won status and ended_at
            s_won = client.post("/api/game/start").json()
            sid_won = s_won["session_id"]
            self._drive_yes_until_guess(client, sid_won, s_won)
            won = client.post(f"/api/game/{sid_won}/guess", json={"is_correct": True}).json()
            self.assertEqual(won["status"], "won")

            abandon_won = client.post(f"/api/game/{sid_won}/abandon")
            self.assertEqual(abandon_won.status_code, 200)
            self.assertEqual(abandon_won.json()["status"], "won")
            self.assertEqual(abandon_won.json()["ended_at"], won["ended_at"])

            # Completed lost session -> preserves lost status and ended_at
            s_lost = client.post("/api/game/start").json()
            sid_lost = s_lost["session_id"]
            self._drive_yes_until_guess(client, sid_lost, s_lost)
            lost = client.post(
                f"/api/game/{sid_lost}/guess",
                json={"is_correct": False, "end_now_on_wrong": True},
            ).json()
            self.assertEqual(lost["status"], "lost")

            abandon_lost = client.post(f"/api/game/{sid_lost}/abandon")
            self.assertEqual(abandon_lost.status_code, 200)
            self.assertEqual(abandon_lost.json()["status"], "lost")
            self.assertEqual(abandon_lost.json()["ended_at"], lost["ended_at"])

    def test_api_contract_consistency_and_no_internal_leakage(self):
        with TestClient(self.app) as client:
            schema = client.get("/openapi.json").json()
            paths = set(schema["paths"].keys())
            expected_paths = {
                "/health",
                "/api/entities/search",
                "/api/game/start",
                "/api/game/{session_id}",
                "/api/game/{session_id}/answer",
                "/api/game/{session_id}/guess",
                "/api/game/{session_id}/undo",
                "/api/game/{session_id}/failed-guess",
                "/api/game/{session_id}/abandon",
            }
            self.assertEqual(paths, expected_paths)

            search_payload = client.get("/api/entities/search", params={"limit": 3}).json()
            s = client.post("/api/game/start").json()
            abandoned_payload = client.post(f"/api/game/{s['session_id']}/abandon").json()

            dumped = json.dumps([search_payload, abandoned_payload])
            self.assertNotIn(self.db_path, dumped)
            self.assertNotIn(".db", dumped)
            self.assertNotIn("source_channel", dumped)


if __name__ == "__main__":
    unittest.main(verbosity=2)

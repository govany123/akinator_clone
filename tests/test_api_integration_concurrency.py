from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from fastapi.testclient import TestClient

from api import create_app
from backend import build_sqlite_backend
from db import SQLiteDatabase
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


class ApiIntegrationConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m45_")
        self.db_path = os.path.join(self.tmpdir, "integration_concurrency.db")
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

    def test_all_complete_http_lifecycle_flows_and_layer3_invariance(self):
        before_digest = _layer3_digest(self.db_path)

        with TestClient(self.app) as client:
            # Flow A: Start -> Answer -> Next Question -> Get
            a_start = client.post("/api/game/start")
            self.assertEqual(a_start.status_code, 201)
            a0 = a_start.json()
            a1 = client.post(
                f"/api/game/{a0['session_id']}/answer",
                json={"question_id": a0["current_question"]["id"], "answer_value": 0.75},
            ).json()
            self.assertEqual(a1["questions_count"], 1)
            self.assertIsNotNone(a1["current_question"])
            a_get = client.get(f"/api/game/{a0['session_id']}").json()
            self.assertEqual(a_get["current_question"], a1["current_question"])

            # Flow B & C: Start -> Answer -> Guess -> Wrong (resume) -> Next Guess -> Correct -> Won
            b0 = client.post("/api/game/start").json()
            sid_b = b0["session_id"]
            b_guess = self._drive_yes_until_guess(client, sid_b, b0)
            self.assertEqual(b_guess["mode"], "guess")

            # Reject first guess (Flow C) -> resume questioning
            b_resume = client.post(
                f"/api/game/{sid_b}/guess",
                json={"is_correct": False, "end_now_on_wrong": False},
            ).json()
            self.assertEqual(b_resume["status"], "in_progress")
            self.assertEqual(b_resume["mode"], "question")
            self.assertEqual(b_resume["wrong_guesses_count"], 1)

            # Answer additional questions until next guess and confirm (Flow B)
            b_guess2 = self._drive_yes_until_guess(client, sid_b, b_resume)
            self.assertEqual(b_guess2["mode"], "guess")
            b_won = client.post(f"/api/game/{sid_b}/guess", json={"is_correct": True}).json()
            self.assertEqual(b_won["status"], "won")
            self.assertEqual(b_won["mode"], "won")
            self.assertIsNotNone(b_won["correct_entity_id"])

            # Flow D: Start -> Answer -> Undo -> Restored State -> Re-answer
            d0 = client.post("/api/game/start").json()
            q1 = d0["current_question"]
            d1 = client.post(
                f"/api/game/{d0['session_id']}/answer",
                json={"question_id": q1["id"], "answer_value": 1.0},
            ).json()
            self.assertEqual(d1["questions_count"], 1)
            d_undo = client.post(f"/api/game/{d0['session_id']}/undo").json()
            self.assertEqual(d_undo["questions_count"], 0)
            self.assertEqual(d_undo["current_question"], q1)
            self.assertFalse(d_undo["can_undo"])
            d_reans = client.post(
                f"/api/game/{d0['session_id']}/answer",
                json={"question_id": q1["id"], "answer_value": 0.0},
            ).json()
            self.assertEqual(d_reans["questions_count"], 1)

            # Flow E: Start -> Lose -> Search Verified Entities -> Submit Failed Guess (existing & new)
            e0 = client.post("/api/game/start").json()
            sid_e1 = e0["session_id"]
            self._drive_yes_until_guess(client, sid_e1, e0)
            e_lost = client.post(
                f"/api/game/{sid_e1}/guess",
                json={"is_correct": False, "end_now_on_wrong": True},
            ).json()
            self.assertEqual(e_lost["status"], "lost")

            search_res = client.get("/api/entities/search", params={"limit": 5}).json()
            self.assertEqual(len(search_res["items"]), 5)
            chosen_id = search_res["items"][0]["id"]
            e_sub_existing = client.post(
                f"/api/game/{sid_e1}/failed-guess",
                json={
                    "submission_type": "existing_entity",
                    "existing_entity_id": chosen_id,
                    "distinguishing_question": "Does this entity wear dark robes?",
                    "target_answer": 1.0,
                    "wrong_answer": 0.0,
                },
            ).json()
            self.assertEqual(e_sub_existing["submission_mode"], "selected_existing")
            self.assertEqual(e_sub_existing["correct_entity_id"], chosen_id)

            e2 = client.post("/api/game/start").json()
            sid_e2 = e2["session_id"]
            self._drive_yes_until_guess(client, sid_e2, e2)
            client.post(f"/api/game/{sid_e2}/guess", json={"is_correct": False, "end_now_on_wrong": True})
            e_sub_new = client.post(
                f"/api/game/{sid_e2}/failed-guess",
                json={
                    "submission_type": "new_entity",
                    "proposed_name": "Integration Flow Hero",
                    "proposed_description": "From Milestone 4.5 integration test",
                },
            ).json()
            self.assertEqual(e_sub_new["submission_mode"], "suggested_new")
            self.assertIsNone(e_sub_new["correct_entity_id"])

            # Flow F: Start -> Answer -> Abandon -> GET + 410 on mutations
            f0 = client.post("/api/game/start").json()
            sid_f = f0["session_id"]
            client.post(
                f"/api/game/{sid_f}/answer",
                json={"question_id": f0["current_question"]["id"], "answer_value": 1.0},
            )
            f_ab = client.post(f"/api/game/{sid_f}/abandon").json()
            self.assertEqual(f_ab["status"], "abandoned")
            self.assertEqual(f_ab["mode"], "abandoned")
            self.assertEqual(client.get(f"/api/game/{sid_f}").json()["status"], "abandoned")
            self.assertEqual(client.post(f"/api/game/{sid_f}/undo").status_code, 410)

        self.assertEqual(_layer3_digest(self.db_path), before_digest)

    def test_interleaved_multi_session_isolation_undo_and_abandon(self):
        with TestClient(self.app) as client:
            s1 = client.post("/api/game/start").json()
            s2 = client.post("/api/game/start").json()
            s3 = client.post("/api/game/start").json()
            id1, id2, id3 = s1["session_id"], s2["session_id"], s3["session_id"]
            q0 = s1["current_question"]["id"]

            # Interleave step 1 with divergent answers
            s1 = client.post(f"/api/game/{id1}/answer", json={"question_id": q0, "answer_value": 1.0}).json()
            s2 = client.post(f"/api/game/{id2}/answer", json={"question_id": q0, "answer_value": 0.0}).json()
            s3 = client.post(f"/api/game/{id3}/answer", json={"question_id": q0, "answer_value": 0.75}).json()
            q_s2_step2 = s2["current_question"]
            q_s3_step2 = s3["current_question"]

            # Advance s1 a second answer then undo it; s2 & s3 must stay completely unaffected
            s1 = client.post(
                f"/api/game/{id1}/answer",
                json={"question_id": s1["current_question"]["id"], "answer_value": 1.0},
            ).json()
            self.assertEqual(s1["questions_count"], 2)

            s1_undo = client.post(f"/api/game/{id1}/undo").json()
            self.assertEqual(s1_undo["questions_count"], 1)

            r2 = client.get(f"/api/game/{id2}").json()
            r3 = client.get(f"/api/game/{id3}").json()
            self.assertEqual(r2["questions_count"], 1)
            self.assertEqual(r2["current_question"], q_s2_step2)
            self.assertEqual(r3["questions_count"], 1)
            self.assertEqual(r3["current_question"], q_s3_step2)

            # Abandon s2; s1 and s3 remain active and can progress independently to completion
            ab2 = client.post(f"/api/game/{id2}/abandon").json()
            self.assertEqual(ab2["status"], "abandoned")

            r1 = client.get(f"/api/game/{id1}").json()
            r3 = client.get(f"/api/game/{id3}").json()
            self.assertEqual(r1["status"], "in_progress")
            self.assertEqual(r3["status"], "in_progress")

            g1 = self._drive_yes_until_guess(client, id1, r1)
            w1 = client.post(f"/api/game/{id1}/guess", json={"is_correct": True}).json()
            self.assertEqual(w1["status"], "won")
            self.assertEqual(client.get(f"/api/game/{id3}").json()["status"], "in_progress")

    def test_concurrent_requests_across_independent_sessions(self):
        worker_count = 6
        barrier = threading.Barrier(worker_count)

        def run_worker(worker_idx: int) -> dict:
            with TestClient(self.app) as client:
                barrier.wait(timeout=15)
                st = client.post("/api/game/start")
                self.assertEqual(st.status_code, 201)
                data = st.json()
                sid = data["session_id"]

                ans_cycle = (1.0, 0.0, 0.75, 0.25)
                for step in range(3):
                    resp = client.post(
                        f"/api/game/{sid}/answer",
                        json={
                            "question_id": data["current_question"]["id"],
                            "answer_value": ans_cycle[(worker_idx + step) % len(ans_cycle)],
                        },
                    )
                    self.assertEqual(resp.status_code, 200)
                    data = resp.json()

                snap = client.get(f"/api/game/{sid}")
                self.assertEqual(snap.status_code, 200)
                self.assertEqual(snap.json()["questions_count"], 3)

                undone = client.post(f"/api/game/{sid}/undo")
                self.assertEqual(undone.status_code, 200)
                data = undone.json()
                self.assertEqual(data["questions_count"], 2)

                reans = client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": data["current_question"]["id"], "answer_value": 1.0},
                )
                self.assertEqual(reans.status_code, 200)
                self.assertEqual(reans.json()["questions_count"], 3)

                ab = client.post(f"/api/game/{sid}/abandon")
                self.assertEqual(ab.status_code, 200)
                self.assertEqual(ab.json()["status"], "abandoned")
                return {"session_id": sid, "questions_count": ab.json()["questions_count"]}

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            results = list(pool.map(run_worker, range(worker_count)))

        session_ids = [r["session_id"] for r in results]
        self.assertEqual(len(set(session_ids)), worker_count)

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM game_sessions WHERE status = 'abandoned'")[0],
                worker_count,
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM game_answers WHERE is_undone = 0")[0],
                worker_count * 3,
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM game_answers WHERE is_undone = 1")[0],
                worker_count,
            )

    def test_concurrent_same_session_races_prevent_duplicate_transitions(self):
        # 1. Same-question answer race: 1 succeeds (200), 5 rejected cleanly (409)
        with TestClient(self.app) as client:
            started = client.post("/api/game/start").json()
        sid_ans = started["session_id"]
        q1_id = started["current_question"]["id"]

        b_ans = threading.Barrier(6)

        def race_answer(_idx: int) -> int:
            with TestClient(self.app) as client:
                b_ans.wait(timeout=15)
                resp = client.post(
                    f"/api/game/{sid_ans}/answer",
                    json={"question_id": q1_id, "answer_value": 1.0},
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            ans_codes = sorted(pool.map(race_answer, range(6)))
        self.assertEqual(ans_codes, [200, 409, 409, 409, 409, 409])

        # 2. Same-session undo race when 1 answer exists: 1 succeeds (200), 4 fail (409)
        b_undo = threading.Barrier(5)

        def race_undo(_idx: int) -> int:
            with TestClient(self.app) as client:
                b_undo.wait(timeout=15)
                return client.post(f"/api/game/{sid_ans}/undo").status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            undo_codes = sorted(pool.map(race_undo, range(5)))
        self.assertEqual(undo_codes, [200, 409, 409, 409, 409])

        # 3. Same-session guess confirmation race: 1 wins (200), 4 fail (409)
        with TestClient(self.app) as client:
            s_guess = client.post("/api/game/start").json()
            sid_guess = s_guess["session_id"]
            self._drive_yes_until_guess(client, sid_guess, s_guess)

        b_guess = threading.Barrier(5)

        def race_guess(_idx: int) -> int:
            with TestClient(self.app) as client:
                b_guess.wait(timeout=15)
                return client.post(
                    f"/api/game/{sid_guess}/guess",
                    json={"is_correct": True},
                ).status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            guess_codes = sorted(pool.map(race_guess, range(5)))
        self.assertEqual(guess_codes, [200, 409, 409, 409, 409])

        # 4. Same-session failed-guess submission race: 1 stages (200), 4 fail (409)
        with TestClient(self.app) as client:
            s_lost = client.post("/api/game/start").json()
            sid_lost = s_lost["session_id"]
            self._drive_yes_until_guess(client, sid_lost, s_lost)
            client.post(f"/api/game/{sid_lost}/guess", json={"is_correct": False, "end_now_on_wrong": True})

        b_fg = threading.Barrier(5)

        def race_failed_guess(idx: int) -> int:
            with TestClient(self.app) as client:
                b_fg.wait(timeout=15)
                return client.post(
                    f"/api/game/{sid_lost}/failed-guess",
                    json={"submission_type": "new_entity", "proposed_name": f"Race Hero {idx}"},
                ).status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            fg_codes = sorted(pool.map(race_failed_guess, range(5)))
        self.assertEqual(fg_codes, [200, 409, 409, 409, 409])

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM game_answers WHERE game_id = ? AND is_undone = 0", (sid_ans,))[0],
                0,
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM game_guesses WHERE game_id = ? AND outcome = 'correct'", (sid_guess,))[0],
                1,
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions WHERE game_id = ?", (sid_lost,))[0],
                1,
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM entity_proposals WHERE first_game_id = ?", (sid_lost,))[0],
                1,
            )

    def test_sqlite_lock_contention_returns_503_and_recovers(self):
        short_timeout_app = create_app(
            backend=build_sqlite_backend(self.db_path, timeout=0.05)
        )
        with TestClient(short_timeout_app) as client:
            started = client.post("/api/game/start").json()
            sid = started["session_id"]
            q1_id = started["current_question"]["id"]

            # Hold an external SQLite RESERVED write lock across the request
            blocker = sqlite3.connect(self.db_path, isolation_level=None)
            try:
                blocker.execute("BEGIN IMMEDIATE")
                locked_resp = client.post(
                    f"/api/game/{sid}/answer",
                    json={"question_id": q1_id, "answer_value": 1.0},
                )
                self.assertEqual(locked_resp.status_code, 503)
                self.assertEqual(
                    locked_resp.json(),
                    {"detail": "Database is temporarily busy; please retry"},
                )
                self.assertNotIn(self.db_path, json.dumps(locked_resp.json()))
            finally:
                if blocker.in_transaction:
                    blocker.execute("ROLLBACK")
                blocker.close()

            # Once lock is released, the session remains intact and the retry succeeds
            recovered = client.post(
                f"/api/game/{sid}/answer",
                json={"question_id": q1_id, "answer_value": 1.0},
            )
            self.assertEqual(recovered.status_code, 200)
            self.assertEqual(recovered.json()["questions_count"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

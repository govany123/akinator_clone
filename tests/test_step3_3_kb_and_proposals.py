import ast
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager

import numpy as np

from db import SQLiteDatabase, SQLiteSqlClient
from engine import KnowledgeBase, SessionEvaluator
from migrations import apply_migrations
import proposal_service
from sqlite_repositories import SQLiteUnitOfWork

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


def _layer3_digest(db_path: str) -> str:
    conn = sqlite3.connect(db_path)
    try:
        payload = {
            "entities": conn.execute("SELECT id, name, description FROM entities ORDER BY id").fetchall(),
            "questions": conn.execute("SELECT id, text FROM questions ORDER BY id").fetchall(),
            "weights": conn.execute(
                "SELECT entity_id, question_id, weight, count, state FROM weights ORDER BY entity_id, question_id"
            ).fetchall(),
        }
    finally:
        conn.close()
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


class _StubKBRepo:
    def __init__(self, entities, questions, weights):
        self._entities = entities
        self._questions = questions
        self._weights = weights

    def get_entity(self, entity_id: int):
        return self._entities.get(entity_id)

    def find_entity_by_name(self, normalized_name: str):
        norm = proposal_service.normalize_text(normalized_name)
        for ent in self._entities.values():
            if proposal_service.normalize_text(ent["name"]) == norm:
                return ent
        return None

    def get_question(self, question_id: int):
        return self._questions.get(question_id)

    def find_question_by_text(self, normalized_text: str):
        norm = proposal_service.normalize_text(normalized_text)
        for q in self._questions.values():
            if proposal_service.normalize_text(q["text"]) == norm:
                return q
        return None

    def get_weight(self, entity_id: int, question_id: int):
        return self._weights.get((entity_id, question_id))


class _StubProposalRepo:
    def __init__(self):
        self.entity_proposals = []
        self.question_proposals = []
        self.weight_proposals = []

    def create_entity_proposal(self, **kwargs):
        pid = len(self.entity_proposals) + 1
        self.entity_proposals.append({"id": pid, "status": "pending", **kwargs})
        return pid

    def get_entity_proposal(self, proposal_id: int):
        return next((p for p in self.entity_proposals if p["id"] == proposal_id), None)

    def list_entity_proposals(self, *, status="pending"):
        return [p for p in self.entity_proposals if status is None or p["status"] == status]

    def create_question_proposal(self, **kwargs):
        pid = len(self.question_proposals) + 1
        self.question_proposals.append({"id": pid, "status": "pending", **kwargs})
        return pid

    def get_question_proposal(self, proposal_id: int):
        return next((p for p in self.question_proposals if p["id"] == proposal_id), None)

    def list_question_proposals(self, *, status="pending"):
        return [p for p in self.question_proposals if status is None or p["status"] == status]

    def insert_weight_proposal_if_new(self, **kwargs):
        key = (
            kwargs["entity_id"],
            kwargs["entity_proposal_id"],
            kwargs["question_id"],
            kwargs["question_proposal_id"],
            kwargs["proposed_weight"],
            kwargs["game_id"],
            kwargs["session_id"],
        )
        for existing in self.weight_proposals:
            ekey = (
                existing["entity_id"],
                existing["entity_proposal_id"],
                existing["question_id"],
                existing["question_proposal_id"],
                existing["proposed_weight"],
                existing["game_id"],
                existing["session_id"],
            )
            if ekey == key and (kwargs["game_id"] is not None or kwargs["session_id"] is not None):
                return False
        self.weight_proposals.append(kwargs)
        return True


class _MinimalStubUoW:
    def __init__(self, entities, questions, weights):
        self.kb = _StubKBRepo(entities, questions, weights)
        self.proposals = _StubProposalRepo()
        self.sessions = None
        self.review = None
        self.cache_key = "stub:memory"
        self.in_transaction = False

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE"):
        self.in_transaction = True
        try:
            yield self
        finally:
            self.in_transaction = False

    def close(self):
        pass


class Step33KnowledgeBaseAndProposalTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_s33_")
        self.db_path = os.path.join(self.tmpdir, "work.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_knowledge_base_from_data_exact_parity_with_from_connection(self):
        with SQLiteSqlClient(self.db_path) as client:
            with client.transaction():
                e1 = client.fetchone("SELECT id FROM entities ORDER BY id LIMIT 1")[0]
                e2 = client.fetchone("SELECT id FROM entities ORDER BY id LIMIT 1 OFFSET 1")[0]
                q_ids = [r[0] for r in client.fetchall("SELECT id FROM questions ORDER BY id LIMIT 4")]
                client.run(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'not_applicable')",
                    (e1, q_ids[0]),
                )
                client.run(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'unknown')",
                    (e1, q_ids[1]),
                )
                client.run(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, NULL, 1, 'known')",
                    (e1, q_ids[2]),
                )
                client.run(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'known')",
                    (e2, q_ids[3]),
                )
                client.run("DELETE FROM weights WHERE entity_id = ? AND question_id = ?", (e2, q_ids[0]))

        kb_conn = KnowledgeBase.from_sqlite_path(self.db_path, load_known_only=False)
        with SQLiteUnitOfWork(self.db_path) as uow:
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
        kb_data = KnowledgeBase.from_data(snapshot)

        self.assertEqual(kb_conn.entities, kb_data.entities)
        self.assertEqual(kb_conn.questions, kb_data.questions)
        self.assertEqual(kb_conn.e_index, kb_data.e_index)
        self.assertEqual(kb_conn.q_index, kb_data.q_index)
        self.assertEqual(kb_conn.kb_version, kb_data.kb_version)
        self.assertTrue(np.array_equal(kb_conn.weight_matrix, kb_data.weight_matrix))
        self.assertTrue(np.array_equal(kb_conn.known_mask, kb_data.known_mask))
        self.assertFalse(kb_data.weight_matrix.flags.writeable)
        self.assertFalse(kb_data.known_mask.flags.writeable)

        p_conn = SessionEvaluator.initial_probs(kb_conn)
        p_data = SessionEvaluator.initial_probs(kb_data)
        asked: set[int] = set()
        answers: dict[int, float] = {}
        rejected: set[int] = set()

        for step_idx, ans_val in enumerate((1.0, 0.25, 0.5, 0.75, 0.0)):
            q_conn = SessionEvaluator.get_best_next_question(kb_conn, p_conn, asked)
            q_data = SessionEvaluator.get_best_next_question(kb_data, p_data, asked)
            self.assertEqual(q_conn, q_data)
            self.assertIsNotNone(q_conn)
            q_id = q_conn[0]

            r_conn = SessionEvaluator.apply_answer(kb_conn, p_conn, rejected, q_id, ans_val)
            r_data = SessionEvaluator.apply_answer(kb_data, p_data, rejected, q_id, ans_val)
            self.assertTrue(np.allclose(r_conn["probs"], r_data["probs"], atol=1e-12))
            self.assertAlmostEqual(r_conn["entropy_before"], r_data["entropy_before"], places=12)
            self.assertAlmostEqual(r_conn["entropy_after"], r_data["entropy_after"], places=12)
            self.assertAlmostEqual(r_conn["top_prob_after"], r_data["top_prob_after"], places=12)
            p_conn, p_data = r_conn["probs"], r_data["probs"]
            asked.add(q_id)
            answers[q_id] = ans_val

            if step_idx == 2:
                top_id = SessionEvaluator.get_top_guess(kb_conn, p_conn)[0]
                p_conn, rej_c, _ = SessionEvaluator.apply_rejection(kb_conn, p_conn, rejected, top_id)
                p_data, rej_d, _ = SessionEvaluator.apply_rejection(kb_data, p_data, rejected, top_id)
                self.assertEqual(rej_c, rej_d)
                rejected = rej_c

            c_conn = SessionEvaluator.get_top_candidates(kb_conn, p_conn, 5)
            c_data = SessionEvaluator.get_top_candidates(kb_data, p_data, 5)
            self.assertEqual([c[:3] for c in c_conn], [c[:3] for c in c_data])
            for a, b in zip(c_conn, c_data):
                self.assertAlmostEqual(a[3], b[3], places=12)

            d_conn = SessionEvaluator.get_guess_decision(kb_conn, p_conn, asked, answers)
            d_data = SessionEvaluator.get_guess_decision(kb_data, p_data, asked, answers)
            self.assertEqual(d_conn["ready"], d_data["ready"])
            self.assertEqual(d_conn["known_evidence"], d_data["known_evidence"])
            self.assertAlmostEqual(d_conn["top_probability"], d_data["top_probability"], places=12)
            self.assertAlmostEqual(d_conn["margin"], d_data["margin"], places=12)

    def test_proposal_service_has_no_sqlite_or_internal_conn_coupling(self):
        with open(os.path.join(BASE_DIR, "proposal_service.py"), "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="proposal_service.py")

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, ("sqlite3", "tkinter", "sqlite_repositories"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertNotIn(mod, ("sqlite3", "tkinter", "sqlite_repositories"))
                if mod == "db":
                    names = {alias.name for alias in node.names}
                    self.assertNotIn("SQLiteDatabase", names)
                    self.assertNotIn("SQLiteSqlClient", names)

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "_require_conn")

    def test_proposal_service_with_minimal_in_memory_uow(self):
        entities = {1: {"id": 1, "name": "Existing Hero", "description": "Desc"}}
        questions = {
            10: {"id": 10, "text": "Is hero real?"},
            11: {"id": 11, "text": "Does hero fly?"},
        }
        weights = {(1, 10): {"weight": 1.0, "count": 1, "state": "known"}}
        uow = _MinimalStubUoW(entities, questions, weights)

        # Duplicate detection (case + whitespace variants)
        with self.assertRaises(ValueError):
            proposal_service.create_entity_proposal(uow, name="  existing   HERO  ")

        # Entity proposal stages non-0.5 answers
        ep = proposal_service.create_entity_proposal(
            uow,
            name="  New   Hero  ",
            description="  From stub  ",
            answers={10: 1.0, 11: 0.5},
            game_id="g-stub-1",
        )
        self.assertEqual(ep, {"entity_proposal_id": 1, "proposals_created": 1})
        self.assertEqual(proposal_service.list_entity_proposals(uow)[0]["name"], "New Hero")

        # Distinguishing question reusing existing verified question vs creating new one
        q_reuse = proposal_service.create_question_proposal(
            uow,
            question_text="  is hero   real? ",
            target_entity_proposal_id=1,
            wrong_entity_id=1,
            target_answer=0.0,
            wrong_answer=1.0,
            game_id="g-stub-1",
        )
        self.assertIsNone(q_reuse["question_proposal_id"])
        self.assertEqual(q_reuse["existing_question_id"], 10)
        self.assertEqual(q_reuse["proposals_created"], 2)

        q_new = proposal_service.create_question_proposal(
            uow,
            question_text="Does hero use magic?",
            target_entity_proposal_id=1,
            wrong_entity_id=1,
            target_answer=1.0,
            wrong_answer=0.0,
            game_id="g-stub-1",
        )
        self.assertEqual(q_new["question_proposal_id"], 1)
        self.assertIsNone(q_new["existing_question_id"])
        self.assertEqual(len(proposal_service.list_question_proposals(uow)), 1)

        # propose_weights_from_answers skips matching verified weight & duplicates, keeps conflict
        created = proposal_service.propose_weights_from_answers(
            uow,
            entity_id=1,
            answers={10: 1.0, 11: 0.0},
            game_id="g-stub-2",
        )
        self.assertEqual(created, 1)
        dup_created = proposal_service.propose_weights_from_answers(
            uow,
            entity_id=1,
            answers={11: 0.0},
            game_id="g-stub-2",
        )
        self.assertEqual(dup_created, 0)

    def test_proposal_service_sqlite_uow_and_legacy_db_compatibility(self):
        before_digest = _layer3_digest(self.db_path)

        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data()
            q1_id = snap.questions[0][0]
            e1_id = snap.entities[0][0]
            uow.sessions.create_session(
                "g-uow",
                started_at="2026-12-12T12:00:00.000000Z",
                kb_version=snap.kb_version,
                source_channel="web",
            )
            res = proposal_service.create_entity_proposal(
                uow,
                name="UoW Test Hero",
                description="Via SQLiteUnitOfWork",
                answers={q1_id: 1.0},
                game_id="g-uow",
            )
            self.assertEqual(res["proposals_created"], 1)

        # Legacy SQLiteDatabase caller outside and inside transaction
        with SQLiteDatabase(self.db_path) as legacy_db:
            q_res_out = proposal_service.create_question_proposal(
                legacy_db,
                question_text="Legacy DB outside tx question?",
                target_entity_id=e1_id,
                target_answer=1.0,
                session_id="s-leg-1",
            )
            self.assertIsNotNone(q_res_out["question_proposal_id"])

            with legacy_db.transaction("IMMEDIATE"):
                cnt_in = proposal_service.propose_weights_from_answers(
                    legacy_db,
                    entity_id=e1_id,
                    answers={q1_id: 0.0},
                    session_id="s-leg-2",
                    skip_matching_verified=False,
                )
                self.assertEqual(cnt_in, 1)

        self.assertEqual(_layer3_digest(self.db_path), before_digest)


if __name__ == "__main__":
    unittest.main(verbosity=2)

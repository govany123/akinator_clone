import ast
from contextlib import contextmanager
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from db import SQLiteDatabase, utc_now_iso
from game_service import (
    GameService,
    KnowledgeBaseCache,
    SessionAbandonedError,
)
from knowledge_review import KnowledgeReviewService, record_audit_and_bump_kb
from migrations import apply_migrations
from repositories import KnowledgeBaseSnapshotData
from sqlite_repositories import SQLiteUnitOfWork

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


class _MinimalGameStubUoW:
    """Minimal in-memory UnitOfWork stub proving GameService has no SQLite runtime dependency."""

    def __init__(self, state: dict):
        self._state = state
        self._in_tx = False
        self.kb = self
        self.sessions = self
        self.proposals = self
        self.review = self

    @property
    def cache_key(self) -> str:
        return "stub:game"

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE"):
        self._in_tx = True
        try:
            yield self
        finally:
            self._in_tx = False

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    # KnowledgeBaseRepository minimal methods
    def get_kb_version(self) -> int:
        return 7

    def fetch_snapshot_data(self, *, load_known_only: bool = True) -> KnowledgeBaseSnapshotData:
        return KnowledgeBaseSnapshotData(
            entities=((1, "Hero One", "First hero"), (2, "Hero Two", "Second hero")),
            questions=((10, "Is the hero real?"), (11, "Does the hero fly?")),
            known_weights=((1, 10, 1.0), (2, 10, 0.0), (1, 11, 1.0)),
            kb_version=7,
        )

    def search_entities(self, query: str = "", limit: int = 20):
        rows = [
            {"id": 1, "name": "Hero One", "description": "First hero"},
            {"id": 2, "name": "Hero Two", "description": "Second hero"},
        ]
        if query:
            rows = [r for r in rows if query.lower() in r["name"].lower()]
        return rows[:limit]

    # GameSessionRepository minimal methods
    def create_session(self, game_id: str, *, started_at: str, kb_version: int, source_channel: str) -> None:
        self._state["sessions"][game_id] = {
            "id": game_id,
            "status": "in_progress",
            "started_at": started_at,
            "last_activity_at": started_at,
            "ended_at": None,
            "questions_count": 0,
            "guesses_count": 0,
            "wrong_guesses_count": 0,
            "final_guessed_entity_id": None,
            "final_guessed_entity_name_snapshot": None,
            "correct_entity_id": None,
            "correct_entity_name_snapshot": None,
            "submission_mode": "none",
            "kb_version": kb_version,
            "source_channel": source_channel,
        }
        self._state["answers"][game_id] = []
        self._state["guesses"][game_id] = []

    def get_session_bundle(self, game_id: str):
        session = self._state["sessions"].get(game_id)
        if session is None:
            return None
        return {
            "session": dict(session),
            "active_answers": [dict(a) for a in self._state["answers"][game_id]],
            "guesses": [dict(g) for g in self._state["guesses"][game_id]],
            "failed_submission": None,
        }

    def record_answer(
        self,
        game_id: str,
        *,
        question_id: int,
        question_text_snapshot: str,
        answer_value: float,
        entropy_before,
        entropy_after,
        top_prob_after,
        answered_at: str,
    ) -> int:
        ans_id = len(self._state["answers"][game_id]) + 1
        self._state["answers"][game_id].append(
            {
                "id": ans_id,
                "seq_no": ans_id,
                "question_id": question_id,
                "question_text": question_text_snapshot,
                "answer_value": answer_value,
                "entropy_before": entropy_before,
                "entropy_after": entropy_after,
                "top_prob_after": top_prob_after,
                "answered_at": answered_at,
            }
        )
        return ans_id

    def update_session(self, game_id: str, **kwargs) -> bool:
        s = self._state["sessions"][game_id]
        if kwargs.get("require_in_progress") and s["status"] != "in_progress":
            return False
        if kwargs.get("last_activity_at") is not None:
            s["last_activity_at"] = kwargs["last_activity_at"]
        if kwargs.get("questions_count") is not None:
            s["questions_count"] = kwargs["questions_count"]
        return True


class _MinimalReviewStubUoW:
    """Minimal in-memory UnitOfWork stub proving KnowledgeReviewService has no SQLite dependency."""

    def __init__(self, state: dict):
        self._state = state
        self._in_tx = False
        self.kb = self
        self.sessions = self
        self.proposals = self
        self.review = self

    @property
    def cache_key(self) -> str:
        return "stub:review"

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE"):
        self._in_tx = True
        try:
            yield self
        finally:
            self._in_tx = False

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    # KB lookups
    def find_entity_by_name(self, normalized_name: str):
        return None

    def find_question_by_text(self, normalized_text: str):
        return None

    def get_weight(self, entity_id: int, question_id: int):
        return self._state["weights"].get((entity_id, question_id))

    # Proposal lookups
    def get_entity_proposal(self, proposal_id: int):
        return self._state["entity_proposals"].get(proposal_id)

    def get_question_proposal(self, proposal_id: int):
        return self._state["question_proposals"].get(proposal_id)

    # Review & Audit
    def list_pending_weight_proposals(self, *, include_descriptions: bool = False):
        items = [dict(p) for p in self._state["weight_proposals"].values() if p["status"] == "pending"]
        if not include_descriptions:
            for item in items:
                item.pop("entity_description", None)
        return items

    def get_weight_proposal(self, proposal_id: int):
        p = self._state["weight_proposals"].get(proposal_id)
        return dict(p) if p else None

    def upsert_verified_weight(self, entity_id: int, question_id: int, *, weight: float, count: int, state: str):
        self._state["weights"][(entity_id, question_id)] = {
            "weight": weight,
            "count": count,
            "state": state,
        }

    def update_weight_proposal_status(self, proposal_id: int, *, status: str, reviewer_note: str, reviewed_at):
        self._state["weight_proposals"][proposal_id]["status"] = status
        self._state["weight_proposals"][proposal_id]["reviewer_note"] = reviewer_note
        self._state["weight_proposals"][proposal_id]["reviewed_at"] = reviewed_at

    def insert_verified_entity(self, name: str, description: str) -> int:
        self._state["next_entity_id"] += 1
        return self._state["next_entity_id"]

    def resolve_entity_proposal(
        self,
        proposal_id: int,
        *,
        status: str,
        approved_entity_id,
        entity_name_snapshot: str,
        reviewer_note: str,
        reviewed_at: str,
        reject_children: bool = False,
    ) -> None:
        self._state["entity_proposals"][proposal_id]["status"] = status
        self._state["entity_proposals"][proposal_id]["approved_entity_id"] = approved_entity_id

    def insert_verified_question(self, text: str) -> int:
        self._state["next_question_id"] += 1
        return self._state["next_question_id"]

    def resolve_question_proposal(
        self,
        proposal_id: int,
        *,
        status: str,
        approved_question_id,
        question_text_snapshot: str,
        reviewer_note: str,
        reviewed_at: str,
        reject_children: bool = False,
    ) -> None:
        self._state["question_proposals"][proposal_id]["status"] = status
        self._state["question_proposals"][proposal_id]["approved_question_id"] = approved_question_id

    def record_audit_and_bump_kb(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str,
        target_label: str,
        old_value,
        new_value,
        proposal_id,
        note: str,
        bump_version: bool,
        created_at: str,
    ) -> None:
        self._state["audits"].append(
            {"action": action, "target_type": target_type, "target_id": target_id}
        )
        if bump_version:
            self._state["kb_version"] += 1


class Step34ServicesDecouplingTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_s34_")
        self.db_path = os.path.join(self.tmpdir, "work.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_ast_decoupling_for_game_service_and_knowledge_review(self):
        with open(os.path.join(BASE_DIR, "game_service.py"), "r", encoding="utf-8") as f:
            gs_src = f.read()
        gs_tree = ast.parse(gs_src, filename="game_service.py")
        for node in ast.walk(gs_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, ("sqlite3", "tkinter"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertFalse(mod.startswith("sqlite3"))
                self.assertFalse(mod.startswith("tkinter"))
            elif isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "_require_conn")

        with open(os.path.join(BASE_DIR, "knowledge_review.py"), "r", encoding="utf-8") as f:
            kr_tree = ast.parse(f.read(), filename="knowledge_review.py")
        for node in kr_tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, ("sqlite3", "tkinter"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertFalse(mod.startswith("sqlite3"))
                self.assertFalse(mod.startswith("tkinter"))

    def test_injected_stub_uow_runs_game_and_review_services_without_sqlite_file(self):
        missing_path = os.path.join(self.tmpdir, "does_not_exist.db")

        game_state = {"sessions": {}, "answers": {}, "guesses": {}}
        gs = GameService(missing_path, uow_factory=lambda: _MinimalGameStubUoW(game_state))
        st = gs.start_session(source_channel="web")
        self.assertEqual(st["kb_version"], 7)
        self.assertEqual(st["mode"], "question")
        q_id = st["current_question"]["id"]
        st2 = gs.submit_answer(st["game_id"], q_id, 1.0)
        self.assertEqual(st2["questions_count"], 1)
        self.assertEqual(len(gs.search_verified_entities("Two")), 1)
        self.assertFalse(os.path.exists(missing_path))

        review_state = {
            "kb_version": 1,
            "next_entity_id": 100,
            "next_question_id": 200,
            "weights": {(1, 10): {"weight": 1.0, "count": 1, "state": "known"}},
            "entity_proposals": {
                5: {"id": 5, "name": "Stub Hero", "description": "Stub desc", "status": "pending"}
            },
            "question_proposals": {
                8: {"id": 8, "text": "Is Stub Hero real?", "status": "pending"}
            },
            "weight_proposals": {
                12: {
                    "id": 12,
                    "entity_id": 1,
                    "entity_name": "Hero One",
                    "entity_description": "Desc",
                    "question_id": 10,
                    "question_text": "Is the hero real?",
                    "entity_name_snapshot": "Hero One",
                    "question_text_snapshot": "Is the hero real?",
                    "proposed_weight": 0.75,
                    "status": "pending",
                    "source": "test",
                    "created_at": "2026-12-12T00:00:00Z",
                    "ai_verdict": "correct",
                    "ai_confidence": "high",
                    "evidence": "{}",
                }
            },
            "audits": [],
        }
        krs = KnowledgeReviewService(missing_path, uow_factory=lambda: _MinimalReviewStubUoW(review_state))
        exported = krs.export_pending()
        self.assertEqual(len(exported["records"]), 1)
        self.assertEqual(krs.review_proposal(12, "approve", apply_mode="merge"), "approved")
        self.assertAlmostEqual(review_state["weights"][(1, 10)]["weight"], 0.875, places=6)
        self.assertEqual(krs.review_entity_proposal(5, "approve")["approved_entity_id"], 101)
        self.assertEqual(krs.review_question_proposal(8, "approve")["approved_question_id"], 201)
        self.assertEqual(review_state["kb_version"], 4)
        self.assertFalse(os.path.exists(missing_path))

    def test_game_service_with_sqlite_uow_factory_and_write_time_abandonment_commits(self):
        before_digest = _layer3_digest(self.db_path)
        cache = KnowledgeBaseCache()
        gs = GameService(
            self.db_path,
            uow_factory=lambda: SQLiteUnitOfWork(self.db_path),
            inactivity_timeout_minutes=30,
            kb_cache=cache,
        )
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        st = gs.start_session(source_channel="web", now_iso=_iso(t0))
        gid = st["game_id"]
        q1 = st["current_question"]["id"]
        t_act = t0 + timedelta(minutes=2)
        st = gs.submit_answer(gid, q1, 1.0, now_iso=_iso(t_act))
        q2 = st["current_question"]["id"]

        # Exceed 30-minute timeout on write -> raises SessionAbandonedError AND persists abandonment
        with self.assertRaises(SessionAbandonedError):
            gs.submit_answer(gid, q2, 1.0, now_iso=_iso(t_act + timedelta(minutes=31)))

        with SQLiteDatabase(self.db_path) as db:
            row = db.fetchone("SELECT status, ended_at FROM game_sessions WHERE id=?", (gid,))
            self.assertEqual(row, ("abandoned", _iso(t_act)))
        self.assertEqual(_layer3_digest(self.db_path), before_digest)

    def test_submit_failed_guess_rolls_back_atomically_on_midway_failure(self):
        gs = GameService(self.db_path, uow_factory=lambda: SQLiteUnitOfWork(self.db_path))
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        st = gs.start_session(now_iso=_iso(t0))
        gid = st["game_id"]
        tick = 5
        while st["mode"] == "question":
            st = gs.submit_answer(
                gid, st["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(seconds=tick))
            )
            tick += 5
        st = gs.respond_to_guess(
            gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick))
        )
        self.assertEqual(st["status"], "lost")

        def failing_uow_factory():
            uow = SQLiteUnitOfWork(self.db_path)
            orig_create = uow.proposals.create_entity_proposal

            def fail_create(*args, **kwargs):
                orig_create(*args, **kwargs)
                raise RuntimeError("Simulated midway failure after entity_proposal insert")

            uow.proposals.create_entity_proposal = fail_create  # type: ignore[method-assign]
            return uow

        gs_fail = GameService(self.db_path, uow_factory=failing_uow_factory)
        with self.assertRaises(RuntimeError):
            gs_fail.submit_failed_guess(
                gid,
                submission_type="new_entity",
                proposed_name="Atomic Rollback Hero",
                proposed_description="Should roll back",
                distinguishing_question="Should this roll back?",
                target_answer=1.0,
                wrong_answer=0.0,
                now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
            )

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions WHERE game_id=?", (gid,))[0],
                0,
            )
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM entity_proposals")[0], 0)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM question_proposals")[0], 0)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM knowledge_proposals")[0], 0)
            self.assertEqual(
                db.fetchone("SELECT submission_mode FROM game_sessions WHERE id=?", (gid,))[0],
                "none",
            )

    def test_knowledge_review_service_promotions_cache_and_rollback(self):
        cache = KnowledgeBaseCache()
        gs = GameService(self.db_path, kb_cache=cache)
        krs = KnowledgeReviewService(self.db_path, uow_factory=lambda: SQLiteUnitOfWork(self.db_path))

        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        st = gs.start_session(now_iso=_iso(t0))
        gid = st["game_id"]
        tick = 5
        while st["mode"] == "question":
            st = gs.submit_answer(
                gid, st["current_question"]["id"], 0.0, now_iso=_iso(t0 + timedelta(seconds=tick))
            )
            tick += 5
        gs.respond_to_guess(
            gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick))
        )
        gs.submit_failed_guess(
            gid,
            submission_type="new_entity",
            proposed_name="Service Review Hero",
            proposed_description="Added via review service",
            distinguishing_question="Does Service Review Hero exist?",
            target_answer=1.0,
            wrong_answer=0.0,
            now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
        )

        ep_id = krs.list_entity_proposals(status="pending")[0]["id"]
        qp_id = krs.list_question_proposals(status="pending")[0]["id"]

        # Inject rollback midway through entity approval before commit
        def failing_review_uow():
            uow = SQLiteUnitOfWork(self.db_path)

            def fail_audit(**kwargs):
                raise RuntimeError("Simulated audit failure")

            uow.review.record_audit_and_bump_kb = fail_audit  # type: ignore[method-assign]
            return uow

        krs_fail = KnowledgeReviewService(self.db_path, uow_factory=failing_review_uow)
        with self.assertRaises(RuntimeError):
            krs_fail.review_entity_proposal(ep_id, "approve")

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(
                db.fetchone("SELECT status FROM entity_proposals WHERE id=?", (ep_id,))[0],
                "pending",
            )
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM entities WHERE name='Service Review Hero'")[0],
                0,
            )

        # Now approve cleanly
        ep_res = krs.review_entity_proposal(ep_id, "approve", note="ok")
        qp_res = krs.review_question_proposal(qp_id, "approve", note="ok")
        pending_w = krs.get_pending()
        target_kp = next(
            p for p in pending_w if p[1] == "Service Review Hero" and p[2] == "Does Service Review Hero exist?"
        )
        # Verify Gemini advisory uncertain blocks approval, then overwrite with correct
        krs.import_gemini_payload(
            {
                "results": [
                    {
                        "proposal_id": target_kp[0],
                        "verdict": "uncertain",
                        "confidence": "low",
                        "explanation": "Unsure",
                        "sources": [],
                    }
                ]
            }
        )
        with self.assertRaises(ValueError):
            krs.review_proposal(target_kp[0], "approve")

        krs.import_gemini_payload(
            {
                "results": [
                    {
                        "proposal_id": target_kp[0],
                        "verdict": "correct",
                        "corrected_weight": 1.0,
                        "confidence": "high",
                        "explanation": "Confirmed",
                        "sources": [],
                    }
                ]
            }
        )
        self.assertEqual(krs.review_proposal(target_kp[0], "approve", apply_mode="set"), "approved")

        with SQLiteDatabase(self.db_path) as db:
            kb = cache.get(db)
            self.assertEqual(kb.kb_version, 4)
            self.assertIn(ep_res["approved_entity_id"], kb.e_index)
            self.assertIn(qp_res["approved_question_id"], kb.q_index)

    def test_legacy_desktop_and_audit_compat_with_uow_and_connection(self):
        import admin_panel
        import knowledge_review
        import main

        self.assertTrue(hasattr(main, "AkinatorGUI"))
        self.assertTrue(hasattr(admin_panel, "AdminPanelWindow"))
        self.assertTrue(hasattr(knowledge_review, "KnowledgeReviewWindow"))

        with SQLiteUnitOfWork(self.db_path) as uow:
            with uow.transaction("IMMEDIATE"):
                record_audit_and_bump_kb(
                    uow,
                    action="uow_audit_test",
                    target_type="weight",
                    target_id="1:1",
                    target_label="E|Q",
                    old_value=None,
                    new_value={"weight": 1.0},
                    bump_version=True,
                )
            self.assertEqual(uow.kb.get_kb_version(), 2)

        conn = sqlite3.connect(self.db_path)
        try:
            record_audit_and_bump_kb(
                conn,
                action="conn_audit_test",
                target_type="weight",
                target_id="1:2",
                target_label="E|Q2",
                old_value=None,
                new_value={"weight": 0.0},
                bump_version=True,
            )
            conn.commit()
            self.assertEqual(conn.execute("SELECT version FROM kb_meta WHERE id=1").fetchone()[0], 3)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

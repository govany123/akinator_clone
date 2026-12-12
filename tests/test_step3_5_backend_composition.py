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

from backend import BackendContainer, build_backend, build_desktop_backend, build_sqlite_backend
from db import SQLiteDatabase, compute_file_sha256
from engine import AkinatorEngine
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


class _FakeCompositionStubUoW:
    """Minimal in-memory UnitOfWork proving composition root has zero SQLite requirement."""

    def __init__(self, state: dict):
        self._state = state
        self._in_tx = False
        self.kb = self
        self.sessions = self
        self.proposals = self
        self.review = self

    @property
    def cache_key(self) -> str:
        return "stub:composition"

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

    # KnowledgeBaseRepository
    def get_kb_version(self) -> int:
        return int(self._state["kb_version"])

    def fetch_snapshot_data(self, *, load_known_only: bool = True) -> KnowledgeBaseSnapshotData:
        return KnowledgeBaseSnapshotData(
            entities=tuple(self._state["entities"]),
            questions=tuple(self._state["questions"]),
            known_weights=tuple(self._state["weights"]),
            kb_version=int(self._state["kb_version"]),
        )

    def find_entity_by_name(self, normalized_name: str):
        for eid, name, desc in self._state["entities"]:
            if " ".join(name.strip().split()).lower() == normalized_name:
                return {"id": eid, "name": name, "description": desc}
        return None

    # GameSessionRepository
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

    def get_session_bundle(self, game_id: str):
        s = self._state["sessions"].get(game_id)
        if not s:
            return None
        return {
            "session": dict(s),
            "active_answers": [dict(a) for a in self._state["answers"][game_id]],
            "guesses": [],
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
        aid = len(self._state["answers"][game_id]) + 1
        self._state["answers"][game_id].append(
            {
                "id": aid,
                "seq_no": aid,
                "question_id": question_id,
                "question_text": question_text_snapshot,
                "answer_value": answer_value,
                "entropy_before": entropy_before,
                "entropy_after": entropy_after,
                "top_prob_after": top_prob_after,
                "answered_at": answered_at,
            }
        )
        return aid

    def update_session(self, game_id: str, **kwargs) -> bool:
        s = self._state["sessions"][game_id]
        if kwargs.get("require_in_progress") and s["status"] != "in_progress":
            return False
        if kwargs.get("last_activity_at") is not None:
            s["last_activity_at"] = kwargs["last_activity_at"]
        if kwargs.get("questions_count") is not None:
            s["questions_count"] = kwargs["questions_count"]
        return True

    # ProposalRepository
    def create_entity_proposal(
        self,
        *,
        name: str,
        normalized_name: str,
        description: str,
        first_game_id,
        submission_id,
        created_at: str,
    ) -> int:
        pid = self._state["next_ep_id"]
        self._state["next_ep_id"] += 1
        self._state["entity_proposals"][pid] = {
            "id": pid,
            "name": name,
            "normalized_name": normalized_name,
            "description": description,
            "status": "pending",
            "approved_entity_id": None,
            "first_game_id": first_game_id,
            "submission_id": submission_id,
            "reviewer_note": None,
            "created_at": created_at,
            "reviewed_at": None,
            "occurrence_count": 1,
        }
        return pid

    def get_entity_proposal(self, proposal_id: int):
        p = self._state["entity_proposals"].get(proposal_id)
        return dict(p) if p else None

    def list_entity_proposals(self, *, status: str | None = "pending"):
        return [
            dict(p)
            for p in self._state["entity_proposals"].values()
            if status is None or p["status"] == status
        ]

    # ReviewAuditRepository
    def insert_verified_entity(self, name: str, description: str) -> int:
        eid = max(e[0] for e in self._state["entities"]) + 1
        self._state["entities"].append((eid, name, description))
        return eid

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
        self._state["audits"].append((action, target_type, target_id))
        if bump_version:
            self._state["kb_version"] += 1


class Step35BackendCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_s35_")
        self.db_path = os.path.join(self.tmpdir, "work.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_core_services_and_composition_root_have_no_sqlite_leaks(self):
        strict_core = ("repositories.py", "proposal_service.py", "game_service.py", "backend.py")
        for rel in strict_core:
            with open(os.path.join(BASE_DIR, rel), "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, ("sqlite3", "tkinter"), rel)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod.startswith(("sqlite3", "tkinter")), rel)
            for top_node in tree.body:
                if isinstance(top_node, ast.Import):
                    for alias in top_node.names:
                        self.assertNotEqual(alias.name, "sqlite_repositories", rel)
                elif isinstance(top_node, ast.ImportFrom):
                    self.assertNotEqual(top_node.module, "sqlite_repositories", rel)

        with open(os.path.join(BASE_DIR, "knowledge_review.py"), "r", encoding="utf-8") as f:
            kr_tree = ast.parse(f.read(), filename="knowledge_review.py")
        for top_node in kr_tree.body:
            if isinstance(top_node, ast.Import):
                for alias in top_node.names:
                    self.assertNotIn(alias.name, ("sqlite3", "sqlite_repositories", "tkinter"))
            elif isinstance(top_node, ast.ImportFrom):
                self.assertFalse(
                    (top_node.module or "").startswith(("sqlite3", "sqlite_repositories", "tkinter"))
                )

    def test_sqlite_composition_root_end_to_end_lifecycle_and_cache_invalidation(self):
        container = build_sqlite_backend(self.db_path)
        self.assertIsInstance(container, BackendContainer)
        self.assertIs(container.game_service.kb_cache, container.kb_cache)

        initial_digest = _layer3_digest(self.db_path)
        kb0 = container.load_knowledge_base()
        self.assertEqual(kb0.kb_version, 1)

        t0 = datetime(2026, 12, 12, 14, 0, 0, tzinfo=timezone.utc)
        st = container.game_service.start_session(source_channel="web", now_iso=_iso(t0))
        gid = st["game_id"]
        q1 = st["current_question"]["id"]
        st = container.game_service.submit_answer(
            gid, q1, 1.0, now_iso=_iso(t0 + timedelta(seconds=5))
        )
        st = container.game_service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=10)))
        self.assertEqual(st["questions_count"], 0)

        tick = 15
        while st["mode"] == "question":
            st = container.game_service.submit_answer(
                gid,
                st["current_question"]["id"],
                0.0,
                now_iso=_iso(t0 + timedelta(seconds=tick)),
            )
            tick += 5
        st = container.game_service.respond_to_guess(
            gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick))
        )
        self.assertEqual(st["status"], "lost")

        container.game_service.submit_failed_guess(
            gid,
            submission_type="new_entity",
            proposed_name="Composed Hero",
            proposed_description="Created via BackendContainer",
            distinguishing_question="Does Composed Hero belong to step 3.5?",
            target_answer=1.0,
            wrong_answer=0.0,
            now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
        )

        # Stage a separate entity proposal directly through container.proposal_service -> rejects cleanly later
        staged_junk = container.proposal_service.create_entity_proposal(
            name="Rejected Composition Hero",
            description="Should be rejected",
            answers={q1: 1.0},
            source="admin_staging_test",
        )
        # Normal gameplay + staging MUST NOT touch Layer 3
        self.assertEqual(_layer3_digest(self.db_path), initial_digest)

        pending_eps = container.proposal_service.list_entity_proposals(status="pending")
        self.assertEqual(len(pending_eps), 2)
        junk_id = staged_junk["entity_proposal_id"]
        composed_ep_id = next(p["id"] for p in pending_eps if p["name"] == "Composed Hero")
        composed_qp_id = container.proposal_service.list_question_proposals(status="pending")[0]["id"]

        # Reject junk proposal -> cascades, does NOT bump KB version or invalidate KB
        rej = container.review_service.review_entity_proposal(junk_id, "reject", note="spam")
        self.assertEqual(rej["status"], "rejected")
        self.assertEqual(container.load_knowledge_base().kb_version, 1)
        self.assertEqual(_layer3_digest(self.db_path), initial_digest)

        # Approve Composed Hero entity, distinguishing question, and weight proposal
        ep_res = container.review_service.review_entity_proposal(composed_ep_id, "approve", note="valid")
        new_e_id = ep_res["approved_entity_id"]
        qp_res = container.review_service.review_question_proposal(composed_qp_id, "approve", note="clear")
        new_q_id = qp_res["approved_question_id"]

        # Cache must already have invalidated and reflect KB v3 immediately
        kb_v3 = container.load_knowledge_base()
        self.assertEqual(kb_v3.kb_version, 3)
        self.assertIn(new_e_id, kb_v3.e_index)
        self.assertIn(new_q_id, kb_v3.q_index)

        with SQLiteDatabase(self.db_path) as db:
            kp_id = db.fetchone(
                "SELECT id FROM knowledge_proposals WHERE entity_id = ? AND question_id = ?",
                (new_e_id, new_q_id),
            )[0]
        self.assertEqual(
            container.review_service.review_proposal(kp_id, "approve", apply_mode="set"),
            "approved",
        )

        # Cache must automatically invalidate again and load the new known weight in KB v4
        kb_v4 = container.load_knowledge_base()
        self.assertEqual(kb_v4.kb_version, 4)
        self.assertTrue(kb_v4.known_mask[kb_v4.e_index[new_e_id], kb_v4.q_index[new_q_id]])
        self.assertEqual(kb_v4.weight_matrix[kb_v4.e_index[new_e_id], kb_v4.q_index[new_q_id]], 1.0)

        with SQLiteDatabase(self.db_path) as db:
            actions = [r[0] for r in db.fetchall("SELECT action FROM knowledge_audit_log ORDER BY id")]
        self.assertEqual(actions, ["approve_entity", "approve_question", "approve_weight"])

    def test_composition_root_transaction_rollback_preserves_db_and_cache(self):
        fail_state = {"fail_session": False, "fail_review": False}

        def guarded_uow_factory():
            uow = SQLiteUnitOfWork(self.db_path)
            orig_create_ep = uow.proposals.create_entity_proposal
            orig_audit = uow.review.record_audit_and_bump_kb

            def maybe_fail_ep(*args, **kwargs):
                res = orig_create_ep(*args, **kwargs)
                if fail_state["fail_session"]:
                    raise RuntimeError("Injected failure during failed_guess staging")
                return res

            def maybe_fail_audit(*args, **kwargs):
                if fail_state["fail_review"]:
                    raise RuntimeError("Injected failure during review audit")
                return orig_audit(*args, **kwargs)

            uow.proposals.create_entity_proposal = maybe_fail_ep  # type: ignore[method-assign]
            uow.review.record_audit_and_bump_kb = maybe_fail_audit  # type: ignore[method-assign]
            return uow

        container = build_backend(guarded_uow_factory)
        kb_initial = container.load_knowledge_base()
        self.assertEqual(kb_initial.kb_version, 1)

        # Play to lost state
        t0 = datetime(2026, 12, 12, 15, 0, 0, tzinfo=timezone.utc)
        st = container.game_service.start_session(now_iso=_iso(t0))
        gid = st["game_id"]
        tick = 5
        while st["mode"] == "question":
            st = container.game_service.submit_answer(
                gid, st["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(seconds=tick))
            )
            tick += 5
        container.game_service.respond_to_guess(
            gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick))
        )

        # Rollback on gameplay submission failure
        fail_state["fail_session"] = True
        with self.assertRaises(RuntimeError):
            container.game_service.submit_failed_guess(
                gid,
                submission_type="new_entity",
                proposed_name="Rollback Composition Hero",
                proposed_description="Desc",
                now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
            )
        fail_state["fail_session"] = False

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions")[0], 0)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM entity_proposals")[0], 0)

        # Stage valid entity proposal, then fail halfway during approval -> DB & cache stay intact
        ep_res = container.proposal_service.create_entity_proposal(name="Audit Rollback Hero", description="Desc")
        ep_id = ep_res["entity_proposal_id"]

        invalidation_calls = []
        orig_invalidate = container.kb_cache.invalidate

        def spy_invalidate(cache_key=None):
            invalidation_calls.append(cache_key)
            orig_invalidate(cache_key)

        container.kb_cache.invalidate = spy_invalidate  # type: ignore[method-assign]
        container.review_service._on_kb_changed = spy_invalidate

        fail_state["fail_review"] = True
        with self.assertRaises(RuntimeError):
            container.review_service.review_entity_proposal(ep_id, "approve")
        fail_state["fail_review"] = False

        self.assertEqual(invalidation_calls, [])
        self.assertIs(container.load_knowledge_base(), kb_initial)
        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(db.fetchone("SELECT status FROM entity_proposals WHERE id=?", (ep_id,))[0], "pending")
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM entities WHERE name='Audit Rollback Hero'")[0], 0)

    def test_build_backend_works_with_injected_stub_uow_without_sqlite(self):
        state = {
            "kb_version": 10,
            "entities": [(1, "Alpha", "First"), (2, "Beta", "Second")],
            "questions": [(10, "Is it Alpha?"), (11, "Is it fast?")],
            "weights": [(1, 10, 1.0), (2, 10, 0.0), (1, 11, 1.0)],
            "sessions": {},
            "answers": {},
            "entity_proposals": {},
            "next_ep_id": 1,
            "audits": [],
        }
        container = build_backend(lambda: _FakeCompositionStubUoW(state))
        kb1 = container.load_knowledge_base()
        self.assertEqual(kb1.kb_version, 10)
        self.assertEqual(len(kb1.entities), 2)

        st = container.game_service.start_session(source_channel="web")
        st2 = container.game_service.submit_answer(st["game_id"], st["current_question"]["id"], 1.0)
        self.assertEqual(st2["questions_count"], 1)

        ep = container.proposal_service.create_entity_proposal(name="Gamma", description="Third")
        self.assertEqual(len(container.proposal_service.list_entity_proposals()), 1)

        res = container.review_service.review_entity_proposal(ep["entity_proposal_id"], "approve")
        self.assertEqual(res["status"], "approved")

        kb2 = container.load_knowledge_base()
        self.assertEqual(kb2.kb_version, 11)
        self.assertEqual(len(kb2.entities), 3)

    def test_desktop_composition_root_preserves_source_db_and_legacy_apis(self):
        src_copy = os.path.join(self.tmpdir, "orig_v2.db")
        local_copy = os.path.join(self.tmpdir, "desktop_local.db")
        shutil.copy2(SOURCE_DB, src_copy)
        before_hash = compute_file_sha256(src_copy)

        container = build_desktop_backend(
            db_path=local_copy,
            source_db_path=src_copy,
            prepare_local_copy=True,
        )
        self.assertEqual(compute_file_sha256(src_copy), before_hash)
        self.assertTrue(os.path.exists(local_copy))

        kb = container.load_knowledge_base()
        self.assertEqual(len(kb.entities), 304)

        engine = AkinatorEngine(local_copy)
        try:
            q_id, _ = engine.get_best_next_question()
            engine.update_probabilities(q_id, 1.0)
            ep_id = engine.add_new_entity("Desktop Composed Hero", "Offline test")
            self.assertEqual(len(container.proposal_service.list_entity_proposals()), 1)
            res = container.review_service.review_entity_proposal(ep_id, "approve")
            self.assertEqual(res["status"], "approved")
            self.assertEqual(container.load_knowledge_base().kb_version, 2)
        finally:
            engine.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

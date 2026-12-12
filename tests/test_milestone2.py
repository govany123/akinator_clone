import ast
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np

from db import (
    SQLiteDatabase,
    compute_file_sha256,
    inspect_sqlite_database,
    prepare_desktop_testing_db,
)
from engine import AkinatorEngine, KnowledgeBase, SessionEvaluator
from game_service import (
    GameService,
    InvalidInputError,
    KnowledgeBaseCache,
    SessionAbandonedError,
    SessionStateError,
    finalize_stale_sessions,
)
from knowledge_review import (
    get_pending,
    list_entity_proposals,
    list_question_proposals,
    record_audit_and_bump_kb,
    review_entity_proposal,
    review_proposal,
    review_question_proposal,
)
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


class Milestone2SeparationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m2_")
        self.db_path = os.path.join(self.tmpdir, "work.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_knowledge_base_known_only_loader_exact_parity(self):
        # Inject edge cases: not_applicable, unknown, NULL weight, dirty (0.5, 'known'), deleted pair
        with SQLiteDatabase(self.db_path) as db:
            with db.transaction():
                e1 = db.fetchone("SELECT id FROM entities ORDER BY id LIMIT 1")[0]
                e2 = db.fetchone("SELECT id FROM entities ORDER BY id LIMIT 1 OFFSET 1")[0]
                q_ids = [r[0] for r in db.fetchall("SELECT id FROM questions ORDER BY id LIMIT 4")]
                db.execute(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'not_applicable')",
                    (e1, q_ids[0]),
                )
                db.execute(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'unknown')",
                    (e1, q_ids[1]),
                )
                db.execute(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, NULL, 1, 'known')",
                    (e1, q_ids[2]),
                )
                db.execute(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 0.5, 1, 'known')",
                    (e2, q_ids[3]),
                )
                db.execute("DELETE FROM weights WHERE entity_id = ? AND question_id = ?", (e2, q_ids[0]))

        kb_full = KnowledgeBase.from_sqlite_path(self.db_path, load_known_only=False)
        kb_known = KnowledgeBase.from_sqlite_path(self.db_path, load_known_only=True)

        self.assertEqual(kb_full.entities, kb_known.entities)
        self.assertEqual(kb_full.questions, kb_known.questions)
        self.assertTrue(np.array_equal(kb_full.weight_matrix, kb_known.weight_matrix))
        self.assertTrue(np.array_equal(kb_full.known_mask, kb_known.known_mask))

        probs_full = SessionEvaluator.initial_probs(kb_full)
        probs_known = SessionEvaluator.initial_probs(kb_known)
        asked: set[int] = set()
        answers: dict[int, float] = {}
        for ans_val in (1.0, 0.25, 0.5, 0.75, 0.0):
            q_full = SessionEvaluator.get_best_next_question(kb_full, probs_full, asked)
            q_known = SessionEvaluator.get_best_next_question(kb_known, probs_known, asked)
            self.assertEqual(q_full, q_known)
            if not q_full:
                break
            q_id = q_full[0]
            r_full = SessionEvaluator.apply_answer(kb_full, probs_full, (), q_id, ans_val)
            r_known = SessionEvaluator.apply_answer(kb_known, probs_known, (), q_id, ans_val)
            self.assertTrue(np.allclose(r_full["probs"], r_known["probs"], atol=1e-15))
            self.assertAlmostEqual(r_full["entropy_after"], r_known["entropy_after"], places=12)
            probs_full = r_full["probs"]
            probs_known = r_known["probs"]
            asked.add(q_id)
            answers[q_id] = ans_val
            self.assertEqual(
                SessionEvaluator.get_top_candidates(kb_full, probs_full, 3),
                SessionEvaluator.get_top_candidates(kb_known, probs_known, 3),
            )
            self.assertEqual(
                SessionEvaluator.get_guess_decision(kb_full, probs_full, asked, answers),
                SessionEvaluator.get_guess_decision(kb_known, probs_known, asked, answers),
            )

    def test_stateless_evaluator_matches_stateful_engine(self):
        engine = AkinatorEngine(self.db_path)
        try:
            q1, _ = engine.get_best_next_question()
            engine.update_probabilities(q1, 1.0)
            q2, _ = engine.get_best_next_question()
            engine.update_probabilities(q2, 0.0)
            rejected_id = engine.get_top_guess()[0]
            engine.reject_guess(rejected_id)
            q3, _ = engine.get_best_next_question()
            engine.update_probabilities(q3, 0.75)
            # Undo q3 and ask another answer
            engine.undo_last_step()
            q3_again, _ = engine.get_best_next_question()
            self.assertEqual(q3, q3_again)
            engine.update_probabilities(q3_again, 0.25)

            events = [
                ("answer", q1, 1.0),
                ("answer", q2, 0.0),
                ("reject", rejected_id),
                ("answer", q3_again, 0.25),
            ]
            replayed = SessionEvaluator.evaluate_events(engine.kb, events)
            self.assertTrue(np.allclose(engine.probs, replayed["probs"], atol=1e-15))
            self.assertEqual(engine.asked_questions, replayed["asked_questions"])
            self.assertEqual(engine.session_answers, replayed["session_answers"])
            self.assertEqual(engine.rejected_entities, replayed["rejected_entities"])
            self.assertEqual(
                engine.get_best_next_question(),
                SessionEvaluator.get_best_next_question(engine.kb, replayed["probs"], replayed["asked_questions"]),
            )
            c_eng = engine.get_top_candidates(5)
            c_rep = SessionEvaluator.get_top_candidates(engine.kb, replayed["probs"], 5)
            self.assertEqual([c[:3] for c in c_eng], [c[:3] for c in c_rep])
            for a, b in zip(c_eng, c_rep):
                self.assertAlmostEqual(a[3], b[3], places=12)
        finally:
            engine.close()

    def test_session_lifecycle_win_and_persistence(self):
        before_digest = _layer3_digest(self.db_path)
        service = GameService(self.db_path)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        state = service.start_session(source_channel="web", now_iso=_iso(t0))
        game_id = state["game_id"]
        # Valid UUIDv4
        parsed = uuid.UUID(game_id)
        self.assertEqual(parsed.version, 4)

        kb = KnowledgeBase.from_sqlite_path(self.db_path)
        target_idx = 0
        target_id = kb.entities[target_idx][0]

        step = 1
        while state["mode"] == "question":
            q_id = state["current_question"]["id"]
            q_idx = kb.q_index[q_id]
            ans = float(kb.weight_matrix[target_idx, q_idx]) if kb.known_mask[target_idx, q_idx] else 0.5
            # Snap to valid 5-point scale
            ans = min((0.0, 0.25, 0.5, 0.75, 1.0), key=lambda v: abs(v - ans))
            state = service.submit_answer(game_id, q_id, ans, now_iso=_iso(t0 + timedelta(seconds=step * 10)))
            step += 1
            if state["mode"] == "guess":
                if state["pending_guess"]["entity_id"] == target_id:
                    state = service.respond_to_guess(game_id, True, now_iso=_iso(t0 + timedelta(seconds=step * 10)))
                    break
                else:
                    state = service.respond_to_guess(game_id, False, now_iso=_iso(t0 + timedelta(seconds=step * 10)))
                    step += 1

        self.assertEqual(state["status"], "won")
        self.assertEqual(state["correct_entity_id"], target_id)
        self.assertEqual(state["submission_mode"], "confirmed_guess")
        self.assertGreater(state["questions_count"], 0)
        self.assertEqual(len(state["answers"]), state["questions_count"])
        self.assertTrue(all(a["question_text"] for a in state["answers"]))
        self.assertTrue(all(a["entropy_before"] is not None and a["entropy_after"] is not None for a in state["answers"]))
        self.assertEqual(state["guesses"][-1]["outcome"], "correct")
        self.assertEqual(_layer3_digest(self.db_path), before_digest)

    def test_undo_answer_and_undo_guess_persistence_consistency(self):
        service = GameService(self.db_path)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        s0 = service.start_session(now_iso=_iso(t0))
        gid = s0["game_id"]
        q1 = s0["current_question"]["id"]

        s1 = service.submit_answer(gid, q1, 1.0, now_iso=_iso(t0 + timedelta(seconds=5)))
        q2 = s1["current_question"]["id"]
        s2 = service.submit_answer(gid, q2, 0.75, now_iso=_iso(t0 + timedelta(seconds=10)))
        self.assertEqual(s2["questions_count"], 2)

        # Undo Q2 -> allows re-answering Q2 and keeps Q1 probs consistent
        s_undo = service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=15)))
        self.assertEqual(s_undo["questions_count"], 1)
        self.assertAlmostEqual(s_undo["top_confidence"], s1["top_confidence"], places=6)

        with SQLiteDatabase(self.db_path) as db:
            undone_rows = db.fetchall(
                "SELECT question_id, is_undone FROM game_answers WHERE game_id=? ORDER BY seq_no",
                (gid,),
            )
            self.assertEqual(undone_rows, [(q1, 0), (q2, 1)])

        # Re-answer Q2 with a different value
        s2b = service.submit_answer(gid, q2, 0.0, now_iso=_iso(t0 + timedelta(seconds=20)))
        self.assertEqual(s2b["questions_count"], 2)

        # Drive until first guess, reject it, then undo the rejection
        kb = KnowledgeBase.from_sqlite_path(self.db_path)
        state = s2b
        tick = 25
        while state["mode"] == "question":
            qid = state["current_question"]["id"]
            state = service.submit_answer(gid, qid, 1.0 if kb.known_mask[0, kb.q_index[qid]] and kb.weight_matrix[0, kb.q_index[qid]] > 0.5 else 0.0, now_iso=_iso(t0 + timedelta(seconds=tick)))
            tick += 5
        self.assertEqual(state["mode"], "guess")

        # First test undoing a pending guess directly
        q_count_before_pending_undo = state["questions_count"]
        state_after_pending_undo = service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=tick)))
        self.assertEqual(state_after_pending_undo["mode"], "question")
        self.assertEqual(state_after_pending_undo["questions_count"], q_count_before_pending_undo - 1)
        tick += 5

        # Trigger the guess again, reject it, then undo the rejection
        state = service.submit_answer(
            gid,
            state_after_pending_undo["current_question"]["id"],
            1.0 if kb.known_mask[0, kb.q_index[state_after_pending_undo["current_question"]["id"]]] and kb.weight_matrix[0, kb.q_index[state_after_pending_undo["current_question"]["id"]]] > 0.5 else 0.0,
            now_iso=_iso(t0 + timedelta(seconds=tick)),
        )
        self.assertEqual(state["mode"], "guess")
        tick += 5
        state_wrong = service.respond_to_guess(gid, False, now_iso=_iso(t0 + timedelta(seconds=tick)))
        self.assertEqual(state_wrong["wrong_guesses_count"], 1)
        tick += 5
        state_unrejected = service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=tick)))
        self.assertEqual(state_unrejected["wrong_guesses_count"], 0)
        self.assertEqual(state_unrejected["guesses_count"], 0)

    def test_wrong_guess_and_failed_guess_existing_entity_isolation(self):
        before_digest = _layer3_digest(self.db_path)
        service = GameService(self.db_path)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        state = service.start_session(now_iso=_iso(t0))
        gid = state["game_id"]

        tick = 5
        while state["mode"] == "question":
            state = service.submit_answer(gid, state["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(seconds=tick)))
            tick += 5
        self.assertEqual(state["mode"], "guess")
        guessed_id = state["pending_guess"]["entity_id"]

        # End immediately on wrong guess (early failed-guess path)
        state = service.respond_to_guess(gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick)))
        self.assertEqual(state["status"], "lost")

        matches = service.search_verified_entities("", limit=5)
        target = next(m for m in matches if m["id"] != guessed_id)

        final_state = service.submit_failed_guess(
            gid,
            submission_type="existing_entity",
            existing_entity_id=target["id"],
            distinguishing_question="هل ظهرت الشخصية في سلسلة حديثة؟",
            target_answer=1.0,
            wrong_answer=0.0,
            now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
        )
        self.assertEqual(final_state["correct_entity_id"], target["id"])
        self.assertEqual(final_state["submission_mode"], "selected_existing")
        self.assertIsNotNone(final_state["failed_submission"])
        self.assertEqual(_layer3_digest(self.db_path), before_digest)

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM question_proposals")[0], 1)
            self.assertGreaterEqual(db.fetchone("SELECT COUNT(*) FROM knowledge_proposals")[0], 2)

    def test_failed_guess_new_entity_repeated_never_touches_layer3(self):
        before_digest = _layer3_digest(self.db_path)
        service = GameService(self.db_path)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

        for i in range(5):
            st = service.start_session(now_iso=_iso(t0 + timedelta(minutes=i)))
            gid = st["game_id"]
            tick = 5
            while st["mode"] == "question":
                st = service.submit_answer(
                    gid,
                    st["current_question"]["id"],
                    0.0,
                    now_iso=_iso(t0 + timedelta(minutes=i, seconds=tick)),
                )
                tick += 5
            st = service.respond_to_guess(
                gid,
                False,
                end_now_on_wrong=True,
                now_iso=_iso(t0 + timedelta(minutes=i, seconds=tick)),
            )
            self.assertEqual(st["status"], "lost")
            res = service.submit_failed_guess(
                gid,
                submission_type="new_entity",
                proposed_name="  Hero   Alpha  " if i % 2 == 0 else "hero alpha",
                proposed_description="Brand new character",
                distinguishing_question="Does Hero Alpha wield a blue blade?",
                target_answer=1.0,
                wrong_answer=0.0,
                now_iso=_iso(t0 + timedelta(minutes=i, seconds=tick + 5)),
            )
            self.assertEqual(res["submission_mode"], "suggested_new")
            self.assertIsNone(res["correct_entity_id"])

        # Repetition 5 times MUST NOT touch verified KB
        self.assertEqual(_layer3_digest(self.db_path), before_digest)
        eps = list_entity_proposals(self.db_path, status="pending")
        self.assertEqual(len(eps), 5)
        self.assertEqual(eps[0]["occurrence_count"], 5)
        qps = list_question_proposals(self.db_path, status="pending")
        self.assertEqual(len(qps), 5)
        self.assertEqual(qps[0]["occurrence_count"], 5)

    def test_abandoned_session_write_time_and_read_time_30min_rule(self):
        service = GameService(self.db_path, inactivity_timeout_minutes=30)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

        # Session 1: write-time guard after 31 minutes of inactivity
        s1 = service.start_session(now_iso=_iso(t0))
        gid1 = s1["game_id"]
        q1 = s1["current_question"]["id"]
        t_act1 = t0 + timedelta(minutes=5)
        s1 = service.submit_answer(gid1, q1, 1.0, now_iso=_iso(t_act1))
        q2 = s1["current_question"]["id"]

        # At 25m since last_activity_at (< 30m), still active
        still_active = service.get_session_state(gid1, now_iso=_iso(t_act1 + timedelta(minutes=25)))
        self.assertEqual(still_active["status"], "in_progress")

        # At 31m since last_activity_at (> 30m), write raises SessionAbandonedError and finalizes DB
        with self.assertRaises(SessionAbandonedError):
            service.submit_answer(gid1, q2, 1.0, now_iso=_iso(t_act1 + timedelta(minutes=31)))

        after1 = service.get_session_state(gid1, now_iso=_iso(t_act1 + timedelta(minutes=31)))
        self.assertEqual(after1["status"], "abandoned")
        self.assertEqual(after1["ended_at"], _iso(t_act1))

        # Session 2: read-time guard marks both session and pending guess abandoned
        s2 = service.start_session(now_iso=_iso(t0))
        gid2 = s2["game_id"]
        tick = 1
        while s2["mode"] == "question":
            s2 = service.submit_answer(
                gid2,
                s2["current_question"]["id"],
                1.0,
                now_iso=_iso(t0 + timedelta(minutes=tick)),
            )
            tick += 1
        self.assertEqual(s2["mode"], "guess")
        last_act2 = s2["last_activity_at"]

        stale_view = service.get_session_state(gid2, now_iso=_iso(t0 + timedelta(minutes=tick + 40)))
        self.assertEqual(stale_view["status"], "abandoned")
        self.assertEqual(stale_view["ended_at"], last_act2)
        self.assertEqual(stale_view["guesses"][-1]["outcome"], "abandoned")

    def test_legacy_engine_learning_paths_cannot_bypass_proposal_review(self):
        before_digest = _layer3_digest(self.db_path)
        engine = AkinatorEngine(self.db_path)
        try:
            q_id, _ = engine.get_best_next_question()
            top_id = engine.get_top_guess()[0]
            engine.update_probabilities(q_id, 1.0)
            engine.propose_learning(top_id)
            engine.reinforce_learning(top_id)
            ep_id = engine.add_new_entity("Legacy Desktop Candidate", "From desktop testing")
            self.assertNotIn("Legacy Desktop Candidate", [e[1] for e in engine.entities])
            engine.add_distinguishing_question(
                ep_id,
                top_id,
                "Is this character exclusively from desktop test?",
                1.0,
                0.0,
            )
            # Engine KB remains unchanged until admin approval
            self.assertEqual(_layer3_digest(self.db_path), before_digest)
        finally:
            engine.close()

        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM entity_proposals WHERE status='pending'")[0], 1)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM question_proposals WHERE status='pending'")[0], 1)
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM knowledge_proposals WHERE entity_proposal_id = ? AND status='pending'", (ep_id,))[0],
                2,
            )

    def test_proposal_review_and_auditable_promotion(self):
        cache = KnowledgeBaseCache()
        service = GameService(self.db_path, kb_cache=cache)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        st = service.start_session(now_iso=_iso(t0))
        gid = st["game_id"]
        tick = 5
        while st["mode"] == "question":
            st = service.submit_answer(gid, st["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(seconds=tick)))
            tick += 5
        st = service.respond_to_guess(gid, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(seconds=tick)))
        service.submit_failed_guess(
            gid,
            submission_type="new_entity",
            proposed_name="Approved Hero Test",
            proposed_description="Test hero desc",
            distinguishing_question="Does Approved Hero Test wear a cape?",
            target_answer=1.0,
            wrong_answer=0.0,
            now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
        )

        ep_id = list_entity_proposals(self.db_path, status="pending")[0]["id"]
        qp_id = list_question_proposals(self.db_path, status="pending")[0]["id"]

        # Weight proposals tied to pending entity/question cannot be approved yet
        pending_kps = get_pending(self.db_path)
        self.assertGreaterEqual(len(pending_kps), 2)
        with self.assertRaises(ValueError):
            review_proposal(pending_kps[0][0], "approve", db_path=self.db_path)

        # Approve entity proposal -> creates entity, leaves child weight proposals pending, bumps kb_version
        ep_res = review_entity_proposal(ep_id, "approve", note="Looks legit", db_path=self.db_path)
        new_e_id = ep_res["approved_entity_id"]
        self.assertIsNotNone(new_e_id)

        # Approve question proposal -> creates question, links child proposal
        qp_res = review_question_proposal(qp_id, "approve", note="Clear question", db_path=self.db_path)
        new_q_id = qp_res["approved_question_id"]
        self.assertIsNotNone(new_q_id)

        with SQLiteDatabase(self.db_path) as db:
            # Child weight proposals are STILL pending until human reviews them
            still_pending = db.fetchall(
                "SELECT id, entity_id, question_id, status FROM knowledge_proposals WHERE entity_id = ?",
                (new_e_id,),
            )
            self.assertTrue(still_pending)
            self.assertTrue(all(r[3] == "pending" for r in still_pending))
            kb_after_ep_qp = cache.get(db)
            self.assertEqual(kb_after_ep_qp.kb_version, 3)
            self.assertIn(new_e_id, kb_after_ep_qp.e_index)
            self.assertIn(new_q_id, kb_after_ep_qp.q_index)

        # Approve a weight proposal for the new entity + new question in 'set' mode
        target_kp_id = next(r[0] for r in still_pending if r[2] == new_q_id)
        self.assertEqual(
            review_proposal(target_kp_id, "approve", apply_mode="set", note="Verified", db_path=self.db_path),
            "approved",
        )

        with SQLiteDatabase(self.db_path) as db:
            kb_final = cache.get(db)
            self.assertEqual(kb_final.kb_version, 4)
            self.assertTrue(kb_final.known_mask[kb_final.e_index[new_e_id], kb_final.q_index[new_q_id]])
            self.assertEqual(kb_final.weight_matrix[kb_final.e_index[new_e_id], kb_final.q_index[new_q_id]], 1.0)
            audit_actions = [r[0] for r in db.fetchall("SELECT action FROM knowledge_audit_log ORDER BY id")]
            self.assertEqual(audit_actions, ["approve_entity", "approve_question", "approve_weight"])

        # Test reject cascade on a second entity proposal
        st2 = service.start_session(now_iso=_iso(t0 + timedelta(minutes=10)))
        gid2 = st2["game_id"]
        st2 = service.submit_answer(gid2, st2["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(minutes=10, seconds=5)))
        # Drive to guess
        tick = 10
        while st2["mode"] == "question":
            st2 = service.submit_answer(gid2, st2["current_question"]["id"], 1.0, now_iso=_iso(t0 + timedelta(minutes=10, seconds=tick)))
            tick += 5
        service.respond_to_guess(gid2, False, end_now_on_wrong=True, now_iso=_iso(t0 + timedelta(minutes=10, seconds=tick)))
        service.submit_failed_guess(
            gid2,
            submission_type="new_entity",
            proposed_name="Spam Hero",
            proposed_description="Junk",
            now_iso=_iso(t0 + timedelta(minutes=10, seconds=tick + 5)),
        )
        ep2_id = list_entity_proposals(self.db_path, status="pending")[0]["id"]
        rej = review_entity_proposal(ep2_id, "reject", note="Spam", db_path=self.db_path)
        self.assertEqual(rej["status"], "rejected")
        with SQLiteDatabase(self.db_path) as db:
            child_statuses = [
                r[0]
                for r in db.fetchall(
                    "SELECT status FROM knowledge_proposals WHERE entity_proposal_id = ?",
                    (ep2_id,),
                )
            ]
            self.assertTrue(child_statuses)
            self.assertTrue(all(s == "rejected" for s in child_statuses))

    def test_legacy_desktop_modules_import_and_audit_helper(self):
        import admin_panel
        import main

        self.assertTrue(hasattr(main, "AkinatorGUI"))
        self.assertTrue(hasattr(admin_panel, "AdminPanelWindow"))

        conn = sqlite3.connect(self.db_path)
        try:
            record_audit_and_bump_kb(
                conn,
                action="admin_panel_save_weight",
                target_type="weight",
                target_id="1:1",
                target_label="Test",
                old_value={"weight": 0.5, "state": "unknown"},
                new_value={"weight": 1.0, "state": "known"},
            )
            conn.commit()
            ver = conn.execute("SELECT version FROM kb_meta WHERE id=1").fetchone()[0]
            self.assertEqual(ver, 2)
        finally:
            conn.close()

    def test_desktop_local_testing_db_preserves_original_and_supports_all_workflows(self):
        src_copy = os.path.join(self.tmpdir, "orig_v2_copy.db")
        local_test_db = os.path.join(self.tmpdir, "desktop_local_test.db")
        shutil.copy2(SOURCE_DB, src_copy)
        src_hash_before = compute_file_sha256(src_copy)

        prepared_path = prepare_desktop_testing_db(src_copy, local_test_db)
        self.assertEqual(prepared_path, os.path.abspath(local_test_db))
        self.assertEqual(compute_file_sha256(src_copy), src_hash_before)

        info = inspect_sqlite_database(prepared_path)
        self.assertEqual(info["integrity_check"], [("ok",)])
        self.assertEqual(info["foreign_key_violations"], [])
        self.assertIn("entity_proposals", info["tables"])

        before_digest = _layer3_digest(prepared_path)
        engine = AkinatorEngine(prepared_path)
        try:
            q_id, _ = engine.get_best_next_question()
            wrong_id = engine.get_top_guess()[0]
            engine.update_probabilities(q_id, 1.0)
            ep_id = engine.add_new_entity("Desktop Offline Test Hero", "Offline test")
            engine.add_distinguishing_question(
                ep_id,
                wrong_id,
                "Is this hero exclusively for offline desktop testing?",
                1.0,
                0.0,
                target_is_proposal=True,
            )
            self.assertEqual(_layer3_digest(prepared_path), before_digest)
        finally:
            engine.close()

        ep_res = review_entity_proposal(ep_id, "approve", db_path=prepared_path)
        self.assertEqual(ep_res["status"], "approved")
        self.assertEqual(len(list_question_proposals(prepared_path, status="pending")), 1)

    def test_core_modules_have_no_tkinter_dependency(self):
        strict_no_tk = ("db.py", "migrations.py", "engine.py", "proposal_service.py", "game_service.py")
        for rel in strict_no_tk:
            with open(os.path.join(BASE_DIR, rel), "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("tkinter"), f"{rel} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod.startswith("tkinter"), f"{rel} imports from {mod}")

        # knowledge_review.py must have zero top-level tkinter imports (only lazy inside KnowledgeReviewWindow)
        with open(os.path.join(BASE_DIR, "knowledge_review.py"), "r", encoding="utf-8") as f:
            kr_tree = ast.parse(f.read(), filename="knowledge_review.py")
        for node in kr_tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("tkinter"))
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("tkinter"))

    def test_session_edge_cases_undo_exhaustion_rollback_and_deleted_kb_snapshots(self):
        service = GameService(self.db_path, max_guesses=3)
        t0 = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
        st = service.start_session(now_iso=_iso(t0))
        gid = st["game_id"]
        self.assertFalse(st["can_undo"])

        q1 = st["current_question"]["id"]
        st = service.submit_answer(gid, q1, 1.0, now_iso=_iso(t0 + timedelta(seconds=5)))
        self.assertTrue(st["can_undo"])
        st = service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=10)))
        self.assertFalse(st["can_undo"])
        with self.assertRaises(SessionStateError):
            service.undo_last_step(gid, now_iso=_iso(t0 + timedelta(seconds=15)))

        # Exhaust max_guesses=3
        kb = KnowledgeBase.from_sqlite_path(self.db_path)
        tick = 20
        while st["status"] == "in_progress":
            if st["mode"] == "question":
                st = service.submit_answer(
                    gid,
                    st["current_question"]["id"],
                    1.0,
                    now_iso=_iso(t0 + timedelta(seconds=tick)),
                )
            else:
                st = service.respond_to_guess(gid, False, now_iso=_iso(t0 + timedelta(seconds=tick)))
            tick += 5
        self.assertEqual(st["status"], "lost")
        self.assertEqual(st["wrong_guesses_count"], 3)

        # Duplicate verified name with whitespace variant rolls back failed_guess_submissions cleanly
        existing_name = kb.entities[0][1]
        spaced_variant = f"  {existing_name.replace(' ', '   ')}  "
        with self.assertRaises(InvalidInputError):
            service.submit_failed_guess(
                gid,
                submission_type="new_entity",
                proposed_name=spaced_variant,
                now_iso=_iso(t0 + timedelta(seconds=tick)),
            )
        with SQLiteDatabase(self.db_path) as db:
            self.assertEqual(
                db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions WHERE game_id=?", (gid,))[0],
                0,
            )

        # Valid existing_entity submission; second submission rejected
        target_id = kb.entities[1][0]
        res = service.submit_failed_guess(
            gid,
            submission_type="existing_entity",
            existing_entity_id=target_id,
            now_iso=_iso(t0 + timedelta(seconds=tick + 5)),
        )
        self.assertEqual(res["correct_entity_id"], target_id)
        with self.assertRaises(SessionStateError):
            service.submit_failed_guess(
                gid,
                submission_type="existing_entity",
                existing_entity_id=target_id,
                now_iso=_iso(t0 + timedelta(seconds=tick + 10)),
            )

        # Delete referenced question & guessed entity from Layer 3; historical snapshots still readable
        guessed_eid = res["guesses"][0]["entity_id"]
        answered_qid = res["answers"][0]["question_id"]
        guessed_name = res["guesses"][0]["entity_name"]
        answered_text = res["answers"][0]["question_text"]
        with SQLiteDatabase(self.db_path) as db:
            with db.transaction():
                db.execute("DELETE FROM weights WHERE entity_id = ?", (guessed_eid,))
                db.execute("DELETE FROM entities WHERE id = ?", (guessed_eid,))
                db.execute("DELETE FROM weights WHERE question_id = ?", (answered_qid,))
                db.execute("DELETE FROM questions WHERE id = ?", (answered_qid,))

        historical = service.get_session_state(gid, now_iso=_iso(t0 + timedelta(hours=2)))
        self.assertEqual(historical["status"], "lost")
        self.assertIsNone(historical["guesses"][0]["entity_id"])
        self.assertEqual(historical["guesses"][0]["entity_name"], guessed_name)
        self.assertIsNone(historical["answers"][0]["question_id"])
        self.assertEqual(historical["answers"][0]["question_text"], answered_text)

    def test_review_merge_modes_and_not_applicable(self):
        cache = KnowledgeBaseCache()
        with SQLiteDatabase(self.db_path) as db:
            e_id = db.fetchone("SELECT id FROM entities ORDER BY id LIMIT 1")[0]
            q_ids = [r[0] for r in db.fetchall("SELECT id FROM questions ORDER BY id LIMIT 2")]
            with db.transaction():
                db.execute(
                    "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) "
                    "VALUES (?, ?, 1.0, 1, 'known')",
                    (e_id, q_ids[0]),
                )
                db.execute(
                    "INSERT INTO knowledge_proposals(entity_id, entity_name_snapshot, question_id, "
                    "question_text_snapshot, proposed_weight, status, source, created_at) "
                    "VALUES (?, 'E', ?, 'Q1', 0.75, 'pending', 'test', '2026-12-12T00:00:00Z')",
                    (e_id, q_ids[0]),
                )
                p_merge_id = db.fetchone("SELECT MAX(id) FROM knowledge_proposals")[0]
                db.execute(
                    "INSERT INTO knowledge_proposals(entity_id, entity_name_snapshot, question_id, "
                    "question_text_snapshot, proposed_weight, status, source, created_at) "
                    "VALUES (?, 'E', ?, 'Q2', 0.75, 'pending', 'test', '2026-12-12T00:00:00Z')",
                    (e_id, q_ids[1]),
                )
                p_na_id = db.fetchone("SELECT MAX(id) FROM knowledge_proposals")[0]
                db.execute(
                    "INSERT INTO entity_proposals(name, normalized_name, description, status, created_at) "
                    "VALUES ('Alias Name', 'alias name', '', 'pending', '2026-12-12T00:00:00Z')"
                )
                ep_id = db.fetchone("SELECT MAX(id) FROM entity_proposals")[0]
                db.execute(
                    "INSERT INTO question_proposals(text, normalized_text, status, created_at) "
                    "VALUES ('Duplicate Q?', 'duplicate q?', 'pending', '2026-12-12T00:00:00Z')"
                )
                qp_id = db.fetchone("SELECT MAX(id) FROM question_proposals")[0]

        self.assertEqual(review_proposal(p_merge_id, "approve", apply_mode="merge", db_path=self.db_path), "approved")
        self.assertEqual(review_proposal(p_na_id, "approve", mark_not_applicable=True, db_path=self.db_path), "approved")
        ep_merge = review_entity_proposal(ep_id, "merge_existing", target_entity_id=e_id, db_path=self.db_path)
        self.assertEqual(ep_merge["status"], "merged_existing")
        qp_merge = review_question_proposal(qp_id, "merge_existing", target_question_id=q_ids[0], db_path=self.db_path)
        self.assertEqual(qp_merge["status"], "merged_existing")

        with SQLiteDatabase(self.db_path) as db:
            w_merged = db.fetchone(
                "SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
                (e_id, q_ids[0]),
            )
            self.assertAlmostEqual(w_merged[0], 0.875, places=6)
            self.assertEqual(w_merged[1], 2)
            self.assertEqual(w_merged[2], "known")
            w_na = db.fetchone(
                "SELECT weight, state FROM weights WHERE entity_id=? AND question_id=?",
                (e_id, q_ids[1]),
            )
            self.assertEqual(w_na, (0.5, "not_applicable"))
            kb = cache.get(db)
            self.assertEqual(kb.kb_version, 3)
            self.assertTrue(kb.known_mask[kb.e_index[e_id], kb.q_index[q_ids[0]]])
            self.assertAlmostEqual(kb.weight_matrix[kb.e_index[e_id], kb.q_index[q_ids[0]]], 0.875, places=6)
            self.assertFalse(kb.known_mask[kb.e_index[e_id], kb.q_index[q_ids[1]]])


if __name__ == "__main__":
    unittest.main(verbosity=2)

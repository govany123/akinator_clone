import ast
import os
import shutil
import tempfile
import unittest

from db import IntegrityConstraintError, SQLiteSqlClient, inspect_sqlite_database
from migrations import apply_migrations
from repositories import (
    GameSessionRepository,
    KnowledgeBaseRepository,
    KnowledgeBaseSnapshotData,
    ProposalRepository,
    ReviewAuditRepository,
    UnitOfWork,
)
from sqlite_repositories import SQLiteUnitOfWork

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")


class RepositoryContractTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_repos_")
        self.db_path = os.path.join(self.tmpdir, "work.db")
        shutil.copy2(SOURCE_DB, self.db_path)
        apply_migrations(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_protocols_and_module_import_boundaries(self):
        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertIsInstance(uow, UnitOfWork)
            self.assertIsInstance(uow.kb, KnowledgeBaseRepository)
            self.assertIsInstance(uow.sessions, GameSessionRepository)
            self.assertIsInstance(uow.proposals, ProposalRepository)
            self.assertIsInstance(uow.review, ReviewAuditRepository)

        forbidden_prefixes = ("sqlite3", "tkinter", "numpy", "engine")
        for filename in ("repositories.py", "sqlite_repositories.py"):
            with open(os.path.join(BASE_DIR, filename), "r", encoding="utf-8") as f:
                source = f.read()
            tree = ast.parse(source, filename=filename)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in forbidden_prefixes:
                            self.assertFalse(
                                alias.name == bad or alias.name.startswith(bad + "."),
                                f"{filename} imports forbidden module {alias.name}",
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in forbidden_prefixes:
                        self.assertFalse(
                            mod == bad or mod.startswith(bad + "."),
                            f"{filename} imports from forbidden module {mod}",
                        )
                elif isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "_require_conn", f"{filename} accesses _require_conn")

    def test_shared_client_and_nested_transaction_rejection(self):
        with SQLiteUnitOfWork(self.db_path) as uow:
            self.assertIs(uow.kb._client, uow.sessions._client)
            self.assertIs(uow.kb._client, uow.proposals._client)
            self.assertIs(uow.kb._client, uow.review._client)
            self.assertFalse(uow.in_transaction)

            with uow.transaction("IMMEDIATE"):
                self.assertTrue(uow.in_transaction)
                with self.assertRaises(RuntimeError):
                    with uow.transaction("IMMEDIATE"):
                        pass
                # Outer transaction remains active and usable
                self.assertTrue(uow.in_transaction)
                uow.sessions.create_session(
                    "g-outer",
                    started_at="2026-12-12T10:00:00.000000Z",
                    kb_version=1,
                    source_channel="web",
                )
            self.assertFalse(uow.in_transaction)
            self.assertIsNotNone(uow.sessions.get_session_bundle("g-outer"))

    def test_knowledge_base_snapshot_data_parity_and_queries(self):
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

        with SQLiteUnitOfWork(self.db_path) as uow:
            snap_known = uow.kb.fetch_snapshot_data(load_known_only=True)
            snap_full = uow.kb.fetch_snapshot_data(load_known_only=False)
            self.assertIsInstance(snap_known, KnowledgeBaseSnapshotData)
            self.assertEqual(snap_known, snap_full)
            self.assertEqual(uow.kb.get_kb_version(), 1)

            ent = uow.kb.get_entity(e1)
            self.assertIsNotNone(ent)
            spaced = f"  {ent['name'].replace(' ', '   ')}  "
            self.assertEqual(uow.kb.find_entity_by_name(spaced)["id"], e1)

            q = uow.kb.get_question(q_ids[0])
            self.assertIsNotNone(q)
            self.assertEqual(uow.kb.find_question_by_text(f"  {q['text']}  ")["id"], q_ids[0])

            w_na = uow.kb.get_weight(e1, q_ids[0])
            self.assertEqual(w_na["state"], "not_applicable")
            self.assertIsNone(uow.kb.get_weight(e2, q_ids[0]))
            self.assertGreaterEqual(len(uow.kb.search_entities(ent["name"][:3], limit=5)), 1)

    def test_game_session_repo_crud_fk_partial_unique_and_set_null_snapshots(self):
        with SQLiteUnitOfWork(self.db_path) as uow:
            ent = uow.kb.search_entities("", limit=2)[0]
            ent2 = uow.kb.search_entities("", limit=2)[1]
            snap = uow.kb.fetch_snapshot_data()
            q1_id, q1_text = snap.questions[0]

            with uow.transaction():
                uow.sessions.create_session(
                    "g-crud",
                    started_at="2026-12-12T10:00:00.000000Z",
                    kb_version=snap.kb_version,
                    source_channel="web",
                )
                ans1_id = uow.sessions.record_answer(
                    "g-crud",
                    question_id=q1_id,
                    question_text_snapshot=q1_text,
                    answer_value=1.0,
                    entropy_before=8.0,
                    entropy_after=6.5,
                    top_prob_after=0.12,
                    answered_at="2026-12-12T10:01:00.000000Z",
                )
                self.assertTrue(
                    uow.sessions.update_session(
                        "g-crud",
                        questions_count=1,
                        last_activity_at="2026-12-12T10:01:00.000000Z",
                        require_in_progress=True,
                    )
                )

            # FK violation: unknown game_id
            with self.assertRaises(IntegrityConstraintError):
                uow.sessions.record_answer(
                    "missing-game",
                    question_id=q1_id,
                    question_text_snapshot=q1_text,
                    answer_value=1.0,
                    entropy_before=None,
                    entropy_after=None,
                    top_prob_after=None,
                    answered_at="2026-12-12T10:01:00.000000Z",
                )

            # Partial unique violation: duplicate active answer on same (game_id, question_id)
            with self.assertRaises(IntegrityConstraintError):
                uow.sessions.record_answer(
                    "g-crud",
                    question_id=q1_id,
                    question_text_snapshot=q1_text,
                    answer_value=0.0,
                    entropy_before=None,
                    entropy_after=None,
                    top_prob_after=None,
                    answered_at="2026-12-12T10:01:30.000000Z",
                )

            # Undo allows re-answering same question
            with uow.transaction():
                uow.sessions.apply_undo(
                    "g-crud",
                    answer_id_to_undo=ans1_id,
                    guess_id_to_undo=None,
                    q_delta=-1,
                    g_delta=0,
                    w_delta=0,
                    now_iso="2026-12-12T10:02:00.000000Z",
                )
                uow.sessions.record_answer(
                    "g-crud",
                    question_id=q1_id,
                    question_text_snapshot=q1_text,
                    answer_value=0.0,
                    entropy_before=8.0,
                    entropy_after=7.0,
                    top_prob_after=0.08,
                    answered_at="2026-12-12T10:02:10.000000Z",
                )
                uow.sessions.update_session(
                    "g-crud",
                    questions_count=1,
                    last_activity_at="2026-12-12T10:02:10.000000Z",
                )

            # Pending guess partial unique constraint + FK check
            with uow.transaction():
                guess1_id = uow.sessions.record_guess(
                    "g-crud",
                    entity_id=ent["id"],
                    entity_name_snapshot=ent["name"],
                    entity_description_snapshot=ent["description"],
                    confidence_score=0.85,
                    margin_score=0.40,
                    questions_asked_so_far=1,
                    guessed_at="2026-12-12T10:02:20.000000Z",
                )
            with self.assertRaises(IntegrityConstraintError):
                uow.sessions.record_guess(
                    "g-crud",
                    entity_id=ent2["id"],
                    entity_name_snapshot=ent2["name"],
                    entity_description_snapshot=ent2["description"],
                    confidence_score=0.5,
                    margin_score=0.1,
                    questions_asked_so_far=1,
                    guessed_at="2026-12-12T10:02:25.000000Z",
                )

            # Resolve guess as wrong -> abandon_session -> finalize_stale_sessions
            with uow.transaction():
                uow.sessions.resolve_guess(
                    guess1_id,
                    outcome="wrong",
                    resolved_at="2026-12-12T10:02:30.000000Z",
                )
                uow.sessions.record_guess(
                    "g-crud",
                    entity_id=ent2["id"],
                    entity_name_snapshot=ent2["name"],
                    entity_description_snapshot=ent2["description"],
                    confidence_score=0.80,
                    margin_score=0.30,
                    questions_asked_so_far=1,
                    guessed_at="2026-12-12T10:02:35.000000Z",
                )
                stale_cnt = uow.sessions.finalize_stale_sessions(cutoff_iso="2026-12-12T10:05:00.000000Z")
                self.assertEqual(stale_cnt, 1)

            bundle = uow.sessions.get_session_bundle("g-crud")
            self.assertEqual(bundle["session"]["status"], "abandoned")
            self.assertEqual(bundle["session"]["ended_at"], "2026-12-12T10:02:10.000000Z")
            self.assertEqual(bundle["guesses"][-1]["outcome"], "abandoned")

        # Deleting referenced question and entity sets FKs to NULL while preserving immutable snapshots
        with SQLiteSqlClient(self.db_path) as client:
            with client.transaction():
                client.run("DELETE FROM weights WHERE entity_id = ?", (ent["id"],))
                client.run("DELETE FROM entities WHERE id = ?", (ent["id"],))
                client.run("DELETE FROM weights WHERE question_id = ?", (q1_id,))
                client.run("DELETE FROM questions WHERE id = ?", (q1_id,))

        with SQLiteUnitOfWork(self.db_path) as uow:
            bundle = uow.sessions.get_session_bundle("g-crud")
            self.assertIsNone(bundle["active_answers"][0]["question_id"])
            self.assertEqual(bundle["active_answers"][0]["question_text"], q1_text)
            self.assertIsNone(bundle["guesses"][0]["entity_id"])
            self.assertEqual(bundle["guesses"][0]["entity_name"], ent["name"])

    def test_proposal_and_review_repos_and_audit_log(self):
        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data()
            q1_id, q1_text = snap.questions[0]
            e1_id, e1_name, _ = snap.entities[0]

            with uow.transaction():
                uow.sessions.create_session(
                    "g-prop",
                    started_at="2026-12-12T11:00:00.000000Z",
                    kb_version=1,
                    source_channel="web",
                )
                ep_id = uow.proposals.create_entity_proposal(
                    name="Repo Test Hero",
                    normalized_name="repo test hero",
                    description="Hero desc",
                    first_game_id="g-prop",
                    submission_id=None,
                    created_at="2026-12-12T11:01:00.000000Z",
                )
                qp_id = uow.proposals.create_question_proposal(
                    text="Repo Test Q?",
                    normalized_text="repo test q?",
                    first_game_id="g-prop",
                    submission_id=None,
                    created_at="2026-12-12T11:01:00.000000Z",
                )
                inserted_1 = uow.proposals.insert_weight_proposal_if_new(
                    entity_id=None,
                    entity_proposal_id=ep_id,
                    entity_name_snapshot="Repo Test Hero",
                    question_id=q1_id,
                    question_proposal_id=None,
                    question_text_snapshot=q1_text,
                    proposed_weight=1.0,
                    source="new_entity_session",
                    game_id="g-prop",
                    session_id=None,
                    submission_id=None,
                    created_at="2026-12-12T11:01:00.000000Z",
                )
                inserted_dup = uow.proposals.insert_weight_proposal_if_new(
                    entity_id=None,
                    entity_proposal_id=ep_id,
                    entity_name_snapshot="Repo Test Hero",
                    question_id=q1_id,
                    question_proposal_id=None,
                    question_text_snapshot=q1_text,
                    proposed_weight=1.0,
                    source="new_entity_session",
                    game_id="g-prop",
                    session_id=None,
                    submission_id=None,
                    created_at="2026-12-12T11:01:00.000000Z",
                )
                self.assertTrue(inserted_1)
                self.assertFalse(inserted_dup)

            self.assertEqual(len(uow.proposals.list_entity_proposals(status="pending")), 1)
            self.assertEqual(len(uow.proposals.list_question_proposals(status="pending")), 1)

            with uow.transaction():
                new_eid = uow.review.insert_verified_entity("Repo Test Hero", "Hero desc")
                uow.review.resolve_entity_proposal(
                    ep_id,
                    status="approved",
                    approved_entity_id=new_eid,
                    entity_name_snapshot="Repo Test Hero",
                    reviewer_note="ok",
                    reviewed_at="2026-12-12T11:02:00.000000Z",
                )
                new_qid = uow.review.insert_verified_question("Repo Test Q?")
                uow.review.resolve_question_proposal(
                    qp_id,
                    status="approved",
                    approved_question_id=new_qid,
                    question_text_snapshot="Repo Test Q?",
                    reviewer_note="ok",
                    reviewed_at="2026-12-12T11:02:00.000000Z",
                )
                pending = uow.review.list_pending_weight_proposals(include_descriptions=True)
                self.assertEqual(len(pending), 1)
                kp_id = pending[0]["id"]
                self.assertTrue(
                    uow.review.update_weight_proposal_ai_review(
                        kp_id,
                        verdict="correct",
                        confidence="high",
                        evidence_json='{"explanation":"ok","sources":[]}',
                    )
                )
                uow.review.upsert_verified_weight(new_eid, q1_id, weight=1.0, count=1, state="known")
                uow.review.update_weight_proposal_status(
                    kp_id,
                    status="approved",
                    reviewer_note="verified",
                    reviewed_at="2026-12-12T11:03:00.000000Z",
                )
                uow.review.record_audit_and_bump_kb(
                    action="approve_weight",
                    target_type="weight",
                    target_id=f"{new_eid}:{q1_id}",
                    target_label=f"Repo Test Hero | {q1_text}",
                    old_value=None,
                    new_value={"weight": 1.0, "count": 1, "state": "known"},
                    proposal_id=kp_id,
                    note="verified",
                    bump_version=True,
                    created_at="2026-12-12T11:03:00.000000Z",
                )

            self.assertEqual(uow.kb.get_kb_version(), 2)
            self.assertEqual(uow.kb.get_weight(new_eid, q1_id), {"weight": 1.0, "count": 1, "state": "known"})
            self.assertEqual(uow.kb.get_entity(new_eid)["name"], "Repo Test Hero")
            self.assertEqual(uow.kb.get_question(new_qid)["text"], "Repo Test Q?")

    def test_multi_repository_atomic_rollback_on_midway_failure(self):
        with SQLiteUnitOfWork(self.db_path) as uow:
            snap = uow.kb.fetch_snapshot_data()
            q1_id, q1_text = snap.questions[0]
            with uow.transaction():
                uow.sessions.create_session(
                    "g-rb",
                    started_at="2026-12-12T12:00:00.000000Z",
                    kb_version=1,
                    source_channel="web",
                )
                uow.sessions.update_session(
                    "g-rb",
                    status="lost",
                    ended_at="2026-12-12T12:01:00.000000Z",
                    last_activity_at="2026-12-12T12:01:00.000000Z",
                )

            # Case A: Python exception halfway through multi-repo transaction
            with self.assertRaises(RuntimeError):
                with uow.transaction():
                    sub_id = uow.sessions.record_failed_submission(
                        "g-rb",
                        payload={
                            "submission_type": "new_entity",
                            "proposed_name": "Rollback Hero",
                            "proposed_normalized_name": "rollback hero",
                            "proposed_description": "Should roll back",
                            "created_at": "2026-12-12T12:02:00.000000Z",
                        },
                    )
                    ep_id = uow.proposals.create_entity_proposal(
                        name="Rollback Hero",
                        normalized_name="rollback hero",
                        description="Should roll back",
                        first_game_id="g-rb",
                        submission_id=sub_id,
                        created_at="2026-12-12T12:02:00.000000Z",
                    )
                    uow.proposals.insert_weight_proposal_if_new(
                        entity_id=None,
                        entity_proposal_id=ep_id,
                        entity_name_snapshot="Rollback Hero",
                        question_id=q1_id,
                        question_proposal_id=None,
                        question_text_snapshot=q1_text,
                        proposed_weight=1.0,
                        source="new_entity_session",
                        game_id="g-rb",
                        session_id=None,
                        submission_id=sub_id,
                        created_at="2026-12-12T12:02:00.000000Z",
                    )
                    raise RuntimeError("Deliberate failure before session update")

            self.assertIsNone(uow.sessions.get_session_bundle("g-rb")["failed_submission"])
            self.assertEqual(uow.proposals.list_entity_proposals(status=None), [])
            self.assertEqual(uow.review.list_pending_weight_proposals(), [])

            # Case B: DB IntegrityConstraintError halfway through multi-repo transaction
            with self.assertRaises(IntegrityConstraintError):
                with uow.transaction():
                    sub_id = uow.sessions.record_failed_submission(
                        "g-rb",
                        payload={
                            "submission_type": "new_entity",
                            "proposed_name": "Rollback Hero DB",
                            "proposed_normalized_name": "rollback hero db",
                            "proposed_description": "Should roll back on FK",
                            "created_at": "2026-12-12T12:03:00.000000Z",
                        },
                    )
                    uow.proposals.create_entity_proposal(
                        name="Rollback Hero DB",
                        normalized_name="rollback hero db",
                        description="Should roll back on FK",
                        first_game_id="g-rb",
                        submission_id=sub_id,
                        created_at="2026-12-12T12:03:00.000000Z",
                    )
                    # Trigger IntegrityConstraintError with nonexistent verified question_id
                    uow.proposals.insert_weight_proposal_if_new(
                        entity_id=snap.entities[0][0],
                        entity_proposal_id=None,
                        entity_name_snapshot=snap.entities[0][1],
                        question_id=999999,
                        question_proposal_id=None,
                        question_text_snapshot="Ghost Q",
                        proposed_weight=1.0,
                        source="new_entity_session",
                        game_id="g-rb",
                        session_id=None,
                        submission_id=sub_id,
                        created_at="2026-12-12T12:03:00.000000Z",
                    )

            bundle_after = uow.sessions.get_session_bundle("g-rb")
            self.assertIsNone(bundle_after["failed_submission"])
            self.assertEqual(bundle_after["session"]["submission_mode"], "none")
            self.assertEqual(uow.proposals.list_entity_proposals(status=None), [])
            self.assertEqual(uow.review.list_pending_weight_proposals(), [])

        info = inspect_sqlite_database(self.db_path)
        self.assertEqual(info["integrity_check"], [("ok",)])
        self.assertEqual(info["foreign_key_violations"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

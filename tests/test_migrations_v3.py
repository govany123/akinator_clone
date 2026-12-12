import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from db import (
    DEFAULT_DB_PATH,
    SQLiteDatabase,
    create_verified_backup,
    inspect_sqlite_database,
    restore_verified_backup,
    utc_now_iso,
)
from engine import AkinatorEngine
from knowledge_review import export_pending, get_pending, import_gemini_results, review_proposal
from migrations import (
    MIGRATIONS,
    MigrationError,
    MigrationStep,
    apply_migrations,
    get_applied_migrations,
    main as migrations_cli_main,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DB = os.path.join(BASE_DIR, "database.db")
LEGACY_DB = os.path.join(BASE_DIR, "database_before_v2.db")

EXPECTED_V3_TABLES = {
    "admin_login_throttle",
    "admin_sessions",
    "entities",
    "entity_proposals",
    "failed_guess_submissions",
    "game_answers",
    "game_guesses",
    "game_sessions",
    "kb_meta",
    "knowledge_audit_log",
    "knowledge_proposals",
    "question_proposals",
    "questions",
    "schema_migrations",
    "weights",
}


class Milestone1MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="akinator_m1_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _copy_fixture(self, src_path: str, name: str = "work.db") -> str:
        dst = os.path.join(self.tmpdir, name)
        shutil.copy2(src_path, dst)
        return dst

    def test_migrate_current_v2_database_with_existing_proposals(self):
        db_path = self._copy_fixture(SOURCE_DB)
        engine = AkinatorEngine(db_path)
        try:
            q_id, q_text = engine.get_best_next_question()
            target_id, target_name, _, _ = engine.get_top_guess()
            engine.update_probabilities(q_id, 1.0)
            self.assertEqual(engine.propose_learning(target_id), 1)
            old_row = engine.conn.execute(
                "SELECT id, entity_id, question_id, proposed_weight, status FROM knowledge_proposals"
            ).fetchone()
        finally:
            engine.close()

        before = inspect_sqlite_database(db_path)
        applied = apply_migrations(db_path)
        self.assertEqual(applied, [1, 2, 3, 4])

        after = inspect_sqlite_database(db_path)
        self.assertEqual(set(after["tables"].keys()), EXPECTED_V3_TABLES)
        self.assertEqual(after["tables"]["entities"], before["tables"]["entities"])
        self.assertEqual(after["tables"]["questions"], before["tables"]["questions"])
        self.assertEqual(after["tables"]["weights"], before["tables"]["weights"])
        self.assertEqual(after["tables"]["knowledge_proposals"], 1)
        self.assertEqual(after["weight_states"], [("known", 17653), ("unknown", 109633)])
        self.assertEqual(after["integrity_check"], [("ok",)])
        self.assertEqual(after["foreign_key_violations"], [])
        self.assertEqual([row[0] for row in after["schema_migrations"]], [1, 2, 3, 4])

        with SQLiteDatabase(db_path) as db:
            self.assertTrue(db.get_foreign_keys_enabled())
            self.assertEqual(db.fetchone("SELECT version FROM kb_meta WHERE id=1")[0], 1)
            migrated = db.fetchone(
                "SELECT id, entity_id, question_id, entity_name_snapshot, question_text_snapshot, "
                "proposed_weight, status FROM knowledge_proposals WHERE id=?",
                (old_row[0],),
            )
            self.assertEqual(migrated[0], old_row[0])
            self.assertEqual(migrated[1], target_id)
            self.assertEqual(migrated[2], q_id)
            self.assertEqual(migrated[3], target_name)
            self.assertEqual(migrated[4], q_text)
            self.assertEqual(migrated[5], 1.0)
            self.assertEqual(migrated[6], "pending")

            # Verify AUTOINCREMENT sequence survived 12-step table rebuild
            db.execute(
                "INSERT INTO knowledge_proposals "
                "(entity_id, entity_name_snapshot, question_id, question_text_snapshot, "
                "proposed_weight, status, source, created_at) "
                "VALUES (?, ?, ?, ?, 0.0, 'pending', 'test', ?)",
                (target_id, target_name, q_id, q_text, utc_now_iso()),
            )
            new_id = db.fetchone("SELECT MAX(id) FROM knowledge_proposals")[0]
            self.assertGreater(new_id, old_row[0])

    def test_migrate_legacy_v1_database(self):
        db_path = self._copy_fixture(LEGACY_DB, "legacy.db")
        applied = apply_migrations(db_path)
        self.assertEqual(applied, [1, 2, 3, 4])

        info = inspect_sqlite_database(db_path)
        self.assertEqual(set(info["tables"].keys()), EXPECTED_V3_TABLES)
        self.assertEqual(info["tables"]["entities"], 304)
        self.assertEqual(info["tables"]["questions"], 420)
        self.assertEqual(info["tables"]["weights"], 127286)
        self.assertEqual(info["weight_states"], [("known", 17653), ("unknown", 109633)])
        self.assertEqual(info["integrity_check"], [("ok",)])
        self.assertEqual(info["foreign_key_violations"], [])

    def test_migrate_fresh_empty_database(self):
        db_path = os.path.join(self.tmpdir, "fresh.db")
        applied = apply_migrations(db_path)
        self.assertEqual(applied, [1, 2, 3, 4])

        info = inspect_sqlite_database(db_path)
        self.assertEqual(set(info["tables"].keys()), EXPECTED_V3_TABLES)
        self.assertEqual(info["integrity_check"], [("ok",)])
        self.assertEqual(info["foreign_key_violations"], [])
        with SQLiteDatabase(db_path) as db:
            self.assertEqual(db.fetchone("SELECT version FROM kb_meta WHERE id=1")[0], 1)

    def test_repeated_migration_is_idempotent(self):
        db_path = self._copy_fixture(SOURCE_DB)
        first = apply_migrations(db_path)
        self.assertEqual(first, [1, 2, 3, 4])
        snapshot_after_first = inspect_sqlite_database(db_path)

        second = apply_migrations(db_path)
        self.assertEqual(second, [])
        snapshot_after_second = inspect_sqlite_database(db_path)

        self.assertEqual(snapshot_after_first["tables"], snapshot_after_second["tables"])
        self.assertEqual(snapshot_after_first["schema"], snapshot_after_second["schema"])
        self.assertEqual(
            [r[:2] for r in get_applied_migrations(db_path)],
            [(m.version, m.name) for m in MIGRATIONS],
        )

    def test_foreign_key_enforcement_and_snapshot_preservation(self):
        db_path = os.path.join(self.tmpdir, "fk_test.db")
        apply_migrations(db_path)
        now = utc_now_iso()

        with SQLiteDatabase(db_path) as db:
            self.assertTrue(db.get_foreign_keys_enabled())
            with db.transaction():
                db.execute("INSERT INTO entities(id, name, description) VALUES (1, 'Hero A', 'Desc A')")
                db.execute("INSERT INTO entities(id, name, description) VALUES (2, 'Hero B', 'Desc B')")
                db.execute("INSERT INTO questions(id, text) VALUES (10, 'Is hero real?')")
                db.execute("INSERT INTO questions(id, text) VALUES (11, 'Is hero flying?')")
                db.execute(
                    "INSERT INTO game_sessions(id, status, started_at, last_activity_at, "
                    "final_guessed_entity_id, final_guessed_entity_name_snapshot, "
                    "correct_entity_id, correct_entity_name_snapshot, submission_mode) "
                    "VALUES ('g1', 'lost', ?, ?, 2, 'Hero B', 1, 'Hero A', 'selected_existing')",
                    (now, now),
                )
                db.execute(
                    "INSERT INTO game_answers(game_id, seq_no, question_id, question_text_snapshot, "
                    "answer_value, answered_at) VALUES ('g1', 1, 10, 'Is hero real?', 1.0, ?)",
                    (now,),
                )
                db.execute(
                    "INSERT INTO game_guesses(game_id, attempt_no, entity_id, entity_name_snapshot, "
                    "entity_description_snapshot, confidence_score, margin_score, questions_asked_so_far, "
                    "outcome, guessed_at) VALUES ('g1', 1, 2, 'Hero B', 'Desc B', 0.85, 0.25, 1, 'wrong', ?)",
                    (now,),
                )
                db.execute(
                    "INSERT INTO failed_guess_submissions(game_id, submission_type, existing_entity_id, "
                    "existing_entity_name_snapshot, last_wrong_entity_id, last_wrong_entity_name_snapshot, created_at) "
                    "VALUES ('g1', 'existing_entity', 1, 'Hero A', 2, 'Hero B', ?)",
                    (now,),
                )
                db.execute(
                    "INSERT INTO entity_proposals(name, normalized_name, description, first_game_id, created_at) "
                    "VALUES ('New Hero', 'new hero', 'Desc', 'g1', ?)",
                    (now,),
                )
                db.execute(
                    "INSERT INTO knowledge_proposals(entity_id, entity_name_snapshot, question_id, "
                    "question_text_snapshot, proposed_weight, status, source, game_id, created_at) "
                    "VALUES (1, 'Hero A', 10, 'Is hero real?', 1.0, 'pending', 'game_session', 'g1', ?)",
                    (now,),
                )

            # Invalid FK inserts must raise IntegrityError
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO game_answers(game_id, seq_no, question_id, question_text_snapshot, "
                    "answer_value, answered_at) VALUES ('missing_game', 1, 10, 'Q', 1.0, ?)",
                    (now,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO game_guesses(game_id, attempt_no, entity_id, entity_name_snapshot, "
                    "confidence_score, margin_score, questions_asked_so_far, guessed_at) "
                    "VALUES ('g1', 2, 999, 'Ghost', 0.9, 0.3, 2, ?)",
                    (now,),
                )
            # Trigger rejects knowledge_proposals without any entity target
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO knowledge_proposals(entity_id, entity_proposal_id, entity_name_snapshot, "
                    "question_id, question_text_snapshot, proposed_weight, status, source, created_at) "
                    "VALUES (NULL, NULL, 'Missing', 10, 'Is hero real?', 1.0, 'pending', 'test', ?)",
                    (now,),
                )

            # Partial unique indexes prevent duplicate active answer & duplicate pending guess
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO game_answers(game_id, seq_no, question_id, question_text_snapshot, "
                    "answer_value, is_undone, answered_at) VALUES ('g1', 2, 10, 'Is hero real?', 0.0, 0, ?)",
                    (now,),
                )
            # Marking existing answer undone allows re-asking same question_id
            db.execute("UPDATE game_answers SET is_undone=1 WHERE game_id='g1' AND question_id=10")
            db.execute(
                "INSERT INTO game_answers(game_id, seq_no, question_id, question_text_snapshot, "
                "answer_value, is_undone, answered_at) VALUES ('g1', 2, 10, 'Is hero real?', 0.0, 0, ?)",
                (now,),
            )

            db.execute(
                "INSERT INTO game_guesses(game_id, attempt_no, entity_id, entity_name_snapshot, "
                "confidence_score, margin_score, questions_asked_so_far, outcome, guessed_at) "
                "VALUES ('g1', 2, 1, 'Hero A', 0.9, 0.3, 2, 'pending', ?)",
                (now,),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO game_guesses(game_id, attempt_no, entity_id, entity_name_snapshot, "
                    "confidence_score, margin_score, questions_asked_so_far, outcome, guessed_at) "
                    "VALUES ('g1', 3, 2, 'Hero B', 0.5, 0.1, 2, 'pending', ?)",
                    (now,),
                )

            # Deleting referenced entity & question sets FKs to NULL without deleting game history
            db.execute("DELETE FROM entities WHERE id=1")
            db.execute("DELETE FROM questions WHERE id=10")

            sess = db.fetchone(
                "SELECT correct_entity_id, correct_entity_name_snapshot FROM game_sessions WHERE id='g1'"
            )
            self.assertEqual(sess, (None, "Hero A"))
            ans = db.fetchone(
                "SELECT question_id, question_text_snapshot FROM game_answers WHERE game_id='g1' AND is_undone=0"
            )
            self.assertEqual(ans, (None, "Is hero real?"))
            kp = db.fetchone(
                "SELECT entity_id, entity_name_snapshot, question_id, question_text_snapshot "
                "FROM knowledge_proposals"
            )
            self.assertEqual(kp, (None, "Hero A", None, "Is hero real?"))

            # Deleting game_sessions cascades to answers/guesses/submissions and NULLs proposal game refs
            db.execute("DELETE FROM game_sessions WHERE id='g1'")
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM game_answers")[0], 0)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM game_guesses")[0], 0)
            self.assertEqual(db.fetchone("SELECT COUNT(*) FROM failed_guess_submissions")[0], 0)
            self.assertEqual(db.fetchone("SELECT game_id FROM knowledge_proposals")[0], None)
            self.assertEqual(db.fetchone("SELECT first_game_id FROM entity_proposals")[0], None)

    def test_pragma_foreign_keys_rejected_inside_transaction(self):
        db_path = os.path.join(self.tmpdir, "pragma_guard.db")
        with SQLiteDatabase(db_path) as db:
            with db.transaction():
                with self.assertRaises(RuntimeError):
                    db.set_foreign_keys(False)

    def test_migration_failure_rolls_back_atomically(self):
        db_path = self._copy_fixture(SOURCE_DB)
        apply_migrations(db_path)
        before = inspect_sqlite_database(db_path)

        def broken_step(db: SQLiteDatabase) -> None:
            db.execute("CREATE TABLE temp_should_rollback (id INTEGER PRIMARY KEY)")
            raise RuntimeError("boom during migration")

        bad_migrations = list(MIGRATIONS) + [
            MigrationStep(99, "broken_test_step", broken_step, requires_fk_off=True)
        ]
        with self.assertRaises(MigrationError):
            apply_migrations(db_path, migrations=bad_migrations)

        after = inspect_sqlite_database(db_path)
        self.assertEqual(before["tables"], after["tables"])
        self.assertEqual(before["schema"], after["schema"])
        self.assertEqual(after["integrity_check"], [("ok",)])
        self.assertEqual(after["foreign_key_violations"], [])
        with SQLiteDatabase(db_path) as db:
            self.assertTrue(db.get_foreign_keys_enabled())

    def test_verified_backup_and_snapshot_rollback(self):
        db_path = self._copy_fixture(SOURCE_DB, "prod_copy.db")
        backup_path = os.path.join(self.tmpdir, "pre_m1_backup.db")

        pre_info = inspect_sqlite_database(db_path)
        bak_info = create_verified_backup(db_path, backup_path)
        self.assertEqual(pre_info["tables"], bak_info["tables"])
        self.assertEqual(pre_info["schema"], bak_info["schema"])

        apply_migrations(db_path)
        migrated_info = inspect_sqlite_database(db_path)
        self.assertIn("game_sessions", migrated_info["tables"])

        restored_info = restore_verified_backup(backup_path, db_path)
        self.assertNotIn("game_sessions", restored_info["tables"])
        self.assertEqual(restored_info["tables"], pre_info["tables"])
        self.assertEqual(restored_info["schema"], pre_info["schema"])
        self.assertEqual(restored_info["integrity_check"], [("ok",)])
        self.assertEqual(restored_info["foreign_key_violations"], [])

    def test_legacy_engine_review_and_admin_compatibility_after_migration(self):
        db_path = self._copy_fixture(SOURCE_DB)
        apply_migrations(db_path)

        engine = AkinatorEngine(db_path)
        try:
            q_id, _ = engine.get_best_next_question()
            target_id = engine.get_top_guess()[0]
            engine.update_probabilities(q_id, 1.0)
            engine.reject_guess(target_id)
            engine.undo_last_step()
            created = engine.propose_learning(target_id)
            self.assertEqual(created, 1)
        finally:
            engine.close()

        pending = get_pending(db_path)
        self.assertEqual(len(pending), 1)
        proposal_id = pending[0][0]
        exported = export_pending(db_path)
        self.assertEqual(len(exported["records"]), 1)

        gemini_json = os.path.join(self.tmpdir, "gemini.json")
        with open(gemini_json, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "results": [
                        {
                            "proposal_id": proposal_id,
                            "verdict": "correct",
                            "corrected_weight": 1.0,
                            "confidence": "high",
                            "explanation": "verified",
                            "sources": [],
                        }
                    ]
                },
                f,
            )
        self.assertEqual(import_gemini_results(gemini_json, db_path), 1)
        self.assertEqual(review_proposal(proposal_id, "approve", db_path=db_path), "approved")

        # Exercise admin_panel queries directly against migrated DB
        conn = sqlite3.connect(db_path)
        try:
            missing_rows = conn.execute("""
                SELECT e.id, e.name, e.description,
                       (SELECT COUNT(*) FROM questions q
                        LEFT JOIN weights w ON w.entity_id = e.id AND w.question_id = q.id
                        WHERE w.entity_id IS NULL OR w.state='unknown' OR w.state IS NULL) as missing_cnt
                FROM entities e
                ORDER BY missing_cnt DESC, e.id ASC
            """).fetchall()
            self.assertEqual(len(missing_rows), 304)
            conn.execute(
                """
                INSERT INTO weights (entity_id, question_id, weight, count, state)
                VALUES (?, ?, 0.5, 1, 'not_applicable')
                ON CONFLICT(entity_id, question_id) DO UPDATE SET
                    weight=0.5, count=weights.count+1, state='not_applicable'
                """,
                (target_id, q_id),
            )
            conn.commit()
        finally:
            conn.close()

    def test_cli_refuses_default_production_db_without_flag(self):
        exit_code = migrations_cli_main(["--db", DEFAULT_DB_PATH])
        self.assertEqual(exit_code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

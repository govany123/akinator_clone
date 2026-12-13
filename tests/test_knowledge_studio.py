"""Tests for Akinator Knowledge Studio three-layer workflow, rollback, FKs, and local UI/API."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

from engine import KnowledgeBase
import knowledge_studio
from knowledge_studio_core import KnowledgeStudioWorkspace
import migrations

PROJECT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database.db")


def _copy_project_db(dst_path: str) -> None:
    src = sqlite3.connect(Path(PROJECT_DB).as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest().upper()


class TestKnowledgeStudio(unittest.TestCase):
    def test_three_layer_merge_reject_edit_rollback_and_export(self) -> None:
        if not os.path.exists(PROJECT_DB):
            self.skipTest("database.db not present")

        with tempfile.TemporaryDirectory() as td:
            source_db = os.path.join(td, "source_copy.db")
            _copy_project_db(source_db)
            src_hash_before = _sha256(source_db)

            ws_dir = os.path.join(td, "workspace")
            ws = KnowledgeStudioWorkspace(source_db, ws_dir)
            status0 = ws.get_status()
            self.assertEqual(status0["validation"]["entities"], 304)
            self.assertEqual(status0["validation"]["foreign_key_violations"], 0)

            # Preview duplicate entity merge with transferable weights (7 <- 306 إيرين ييغر)
            preview = ws.preview_entity_merge(7, 306)
            self.assertEqual(preview["stats"]["transferable_count"], 3)
            transferred_qids = [t["question_id"] for t in preview["transferable_weights"]]

            # Approve entity merge on working copy
            rev_merge = ws.apply_entity_merge(7, 306)
            self.assertEqual(rev_merge["validation"]["entities"], 303)
            self.assertEqual(rev_merge["validation"]["foreign_key_violations"], 0)

            # Verify transferable weights landed on entity 7
            detail_7 = ws.get_entity_detail(7, filter_state="known")
            known_qids_7 = {q["question_id"] for q in detail_7["questions"]}
            for qid in transferred_qids:
                self.assertIn(qid, known_qids_7)

            # Reject a proposal manually and verify persistence across workspace reload
            ws.reject_proposal("dup_entity:275:50", "duplicate_entity", note="Keep separate for test")
            ws_reloaded = KnowledgeStudioWorkspace(source_db, ws_dir)
            analysis = ws_reloaded.get_analysis()
            rec_50 = next(
                p for p in analysis["duplicate_entities"] if {p["keep_entity_id"], p["merge_entity_id"]} == {50, 275}
            )
            self.assertEqual(rec_50["review_status"], "rejected")

            # Edit entity metadata & weight manually
            ws_reloaded.update_entity_metadata(7, "إيرين ييغر (محدث)", "بطل هجوم العمالقة")
            ws_reloaded.set_entity_weight(7, 1, 0.0, "known")

            # Approve a question merge (Q29 <- Q609)
            q_preview = ws_reloaded.preview_question_merge(29, 609)
            self.assertEqual(q_preview["keep_question"]["id"], 29)
            q_rev = ws_reloaded.apply_question_merge(29, 609)
            self.assertEqual(q_rev["validation"]["questions"], 419)
            self.assertEqual(q_rev["validation"]["foreign_key_violations"], 0)

            # Export validated approved DB to a separate file
            export_path = os.path.join(td, "approved_out.db")
            export_res = ws_reloaded.export_approved_db(export_path)
            self.assertTrue(os.path.exists(export_path))
            self.assertEqual(export_res["validation"]["entities"], 303)
            self.assertEqual(export_res["validation"]["questions"], 419)
            kb = KnowledgeBase.from_sqlite_path(export_path, load_known_only=True)
            self.assertEqual(len(kb.entities), 303)
            self.assertEqual(len(kb.questions), 419)

            # Protected source / project DB overwrite must be refused
            with self.assertRaises(ValueError):
                ws_reloaded.export_approved_db(source_db)
            with self.assertRaises(ValueError):
                ws_reloaded.export_approved_db(PROJECT_DB)

            # Rollback back to before the very first entity merge (rev_merge['revision_id'])
            rb = ws_reloaded.rollback_to_revision(rev_merge["revision_id"])
            self.assertEqual(rb["validation"]["entities"], 304)
            self.assertEqual(rb["validation"]["questions"], 420)
            self.assertEqual(rb["validation"]["foreign_key_violations"], 0)

            # Layer-1 source DB hash remained 100% untouched
            self.assertEqual(_sha256(source_db), src_hash_before)

    def test_migrated_v4_schema_foreign_key_preservation(self) -> None:
        if not os.path.exists(PROJECT_DB):
            self.skipTest("database.db not present")

        with tempfile.TemporaryDirectory() as td:
            v4_source = os.path.join(td, "v4_source.db")
            _copy_project_db(v4_source)
            migrations.apply_migrations(v4_source)

            # Seed realistic V4 game session / answer / guess references to merged entity & retired question
            conn = sqlite3.connect(v4_source)
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute(
                    "INSERT INTO game_sessions (id, status, started_at, last_activity_at, final_guessed_entity_id, kb_version, source_channel) "
                    "VALUES ('g1', 'won', '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z', 306, 1, 'web')"
                )
                conn.execute(
                    "INSERT INTO game_answers (game_id, seq_no, question_id, question_text_snapshot, answer_value, is_undone, answered_at) "
                    "VALUES ('g1', 1, 29, 'Q29', 1.0, 0, '2026-01-01T00:00:10Z'), "
                    "('g1', 2, 609, 'Q609', 1.0, 0, '2026-01-01T00:00:20Z')"
                )
                conn.execute(
                    "INSERT INTO game_guesses (game_id, attempt_no, entity_id, entity_name_snapshot, confidence_score, margin_score, questions_asked_so_far, outcome, guessed_at) "
                    "VALUES ('g1', 1, 306, 'Eren', 0.9, 0.5, 2, 'correct', '2026-01-01T00:00:30Z')"
                )
                conn.commit()
            finally:
                conn.close()

            ws = KnowledgeStudioWorkspace(v4_source, os.path.join(td, "ws"))
            rev_e = ws.apply_entity_merge(7, 306)
            self.assertEqual(rev_e["validation"]["foreign_key_violations"], 0)
            rev_q = ws.apply_question_merge(29, 609)
            self.assertEqual(rev_q["validation"]["foreign_key_violations"], 0)

    def test_studio_fastapi_routes_and_loopback_guard(self) -> None:
        if not os.path.exists(PROJECT_DB):
            self.skipTest("database.db not present")

        with tempfile.TemporaryDirectory() as td:
            source_db = os.path.join(td, "source.db")
            _copy_project_db(source_db)
            ws = KnowledgeStudioWorkspace(source_db, os.path.join(td, "ws"))
            app = knowledge_studio.create_studio_app(ws)

            with TestClient(app) as client:
                home = client.get("/")
                self.assertEqual(home.status_code, 200)
                self.assertIn("Akinator Knowledge Studio", home.text)

                an = client.get("/api/analysis")
                self.assertEqual(an.status_code, 200)
                self.assertEqual(an.json()["overview"]["entities"], 304)

                pv = client.get("/api/entities/merge-preview", params={"keep_id": 7, "merge_id": 306})
                self.assertEqual(pv.status_code, 200)
                self.assertEqual(pv.json()["stats"]["transferable_count"], 3)

                mg = client.post("/api/entities/merge", json={"keep_id": 7, "merge_id": 306})
                self.assertEqual(mg.status_code, 200)
                self.assertEqual(mg.json()["validation"]["entities"], 303)

                rb = client.post("/api/rollback", json={"revision_id": mg.json()["revision_id"]})
                self.assertEqual(rb.status_code, 200)
                self.assertEqual(rb.json()["validation"]["entities"], 304)

                out_file = os.path.join(td, "via_api.db")
                exp = client.post("/api/export", json={"output_path": out_file})
                self.assertEqual(exp.status_code, 200)
                self.assertTrue(os.path.exists(out_file))

            # Refuses non-loopback binding
            with self.assertRaises(ValueError):
                knowledge_studio.main(["--source", source_db, "--workspace", os.path.join(td, "ws"), "--host", "0.0.0.0"])


if __name__ == "__main__":
    unittest.main()

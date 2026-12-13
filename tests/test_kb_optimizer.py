"""Tests for the read-only Knowledge Base Optimizer (kb_optimizer.py)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import kb_optimizer

PROJECT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database.db")


def _build_synthetic_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE entities (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT DEFAULT ''
        );
        CREATE TABLE questions (
            id INTEGER PRIMARY KEY,
            text TEXT NOT NULL
        );
        CREATE TABLE weights (
            entity_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            weight REAL,
            state TEXT NOT NULL DEFAULT 'known',
            PRIMARY KEY (entity_id, question_id)
        );
        """
    )
    entities = [
        (1, "كريستيانو رونالدو (Cristiano Ronaldo)", "لاعب كرة قدم برتغالي"),
        (2, "ليونيل ميسي (Lionel Messi)", "لاعب كرة قدم أرجنتيني"),
        (3, "شوتو تودوروكي (Shouto Todoroki)", "شخصية أنمي"),
        (4, "شوتو تودوروكي (Shoto Todoroki)", "شخصية أنمي أكاديمية بطلي"),
        (5, "باور (Power)", "شخصية مانجا"),
        (6, "باوزر (Bowser)", "شرير ماريو"),
    ]
    conn.executemany("INSERT INTO entities (id, name, description) VALUES (?, ?, ?)", entities)

    questions = [
        (1, "هل الشخصية حقيقية (ليست خيالية)؟"),
        (2, "هل الشخصية لاعب كرة قدم؟"),
        (3, "هل ترتدي الشخصية قناعاً لإخفاء هويتها؟"),
        (4, "هل الشخصية ترتدي قناعاً لإخفاء هويتها؟"),
        (5, "هل الشخصية مصرية الجنسية؟"),
        (6, "هل الشخصية أمريكية الجنسية؟"),
        (7, "هل الشخصية شريرة؟"),
        (8, "هل الشخصية بشرية؟"),
        (9, "هل تنتمي الشخصية إلى عالم مارفل؟"),
        (10, "هل تنتمي الشخصية إلى عالم مارفل أو دي سي؟"),
        (11, "هل لدى الشخصية علامة نادرة لا يعرفها أحد؟"),
        (12, "هل ظهرت الشخصية في مشهد واحد فقط؟"),
        (13, "هل الشخصية متكررة بلا تباين؟"),
    ]
    # Add 20 shared real-person questions to put entities 1 & 2 into a real-person confusion cluster
    for qid in range(20, 41):
        questions.append((qid, f"سؤال مشترك رقم {qid}؟"))
    conn.executemany("INSERT INTO questions (id, text) VALUES (?, ?)", questions)

    rows = [
        # Entity 1 & 2 identical across Q1, Q2, Q20..Q40
        (1, 1, 1.0, "known"),
        (2, 1, 1.0, "known"),
        (1, 2, 1.0, "known"),
        (2, 2, 1.0, "known"),
        # Entity 3 & 4 duplicate characters
        (3, 1, 0.0, "known"),
        (4, 1, 0.0, "known"),
        (3, 2, 0.0, "known"),
        (4, 2, 0.0, "known"),
        (4, 3, 0.0, "known"),
        # Distinct entities 5 & 6
        (5, 1, 0.0, "known"),
        (6, 1, 0.0, "known"),
        (5, 7, 0.2, "known"),  # non-discrete weight
        (6, 7, 1.0, "known"),
        # Single-entity question Q12
        (5, 12, 1.0, "known"),
        # Zero-variance multi question Q13
        (1, 13, 0.0, "known"),
        (2, 13, 0.0, "known"),
        # Q4 near-dup of Q3
        (3, 4, 0.0, "known"),
    ]
    for qid in range(20, 41):
        rows.append((1, qid, 1.0, "known"))
        rows.append((2, qid, 1.0, "known"))
        rows.append((5, qid, 0.0, "known"))
    conn.executemany(
        "INSERT INTO weights (entity_id, question_id, weight, state) VALUES (?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


class TestKnowledgeBaseOptimizer(unittest.TestCase):
    def test_synthetic_detection_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "synth.db")
            _build_synthetic_db(db_path)

            analysis = kb_optimizer.analyze_knowledge_base(db_path)
            self.assertTrue(analysis["safety"]["read_only_enforced"])
            self.assertEqual(analysis["safety"]["auto_applied_changes"], 0)

            # Duplicate entities: catches 3 vs 4 (keeps richer 4), ignores 5 vs 6
            dup_pairs = {(p["keep_entity_id"], p["merge_entity_id"]) for p in analysis["duplicate_entities"]}
            self.assertIn((4, 3), dup_pairs)
            self.assertNotIn((5, 6), dup_pairs)
            self.assertNotIn((6, 5), dup_pairs)

            # Duplicate questions: catches Q3 vs Q4, rejects contrasting swaps & OR-broadening
            dup_q_pairs = {
                (min(p["keep_question_id"], p["retire_question_id"]), max(p["keep_question_id"], p["retire_question_id"]))
                for p in analysis["duplicate_questions"]
            }
            self.assertIn((3, 4), dup_q_pairs)
            self.assertNotIn((5, 6), dup_q_pairs)   # مصرية vs أمريكية
            self.assertNotIn((7, 8), dup_q_pairs)   # شريرة vs بشرية
            self.assertNotIn((9, 10), dup_q_pairs)  # مارفل vs مارفل أو دي سي

            # Poor coverage buckets
            poor = analysis["poor_coverage_questions"]["items"]
            self.assertTrue(any(q["question_id"] == 11 for q in poor["dead_zero_known"]))
            self.assertTrue(any(q["question_id"] == 12 for q in poor["single_entity_known"]))
            self.assertTrue(any(q["question_id"] == 13 for q in poor["zero_variance_multi"]))

            # Confusion cluster includes entities 1 & 2 and prioritizes real-person cluster
            clusters = analysis["hard_to_distinguish_entities"]["confusion_clusters"]
            self.assertTrue(clusters)
            self.assertTrue(clusters[0]["is_real_person_cluster"])
            member_ids = {m["id"] for m in clusters[0]["members"]}
            self.assertEqual(member_ids, {1, 2})

            # Non-discrete weight discretization suggestion (0.2 -> 0.25)
            wn = analysis["suggested_corrections"]["weight_normalizations"]
            self.assertEqual(len(wn), 1)
            self.assertEqual(wn[0]["current_weight"], 0.2)
            self.assertEqual(wn[0]["suggested_weight"], 0.25)

            # Confidence & category fields present on proposals
            self.assertIn("inconsistent_patterns", analysis)
            for p in analysis["duplicate_entities"]:
                self.assertEqual(p["category"], "duplicate_entity")
                self.assertTrue(0.0 <= p["confidence"] <= 1.0)
            for p in analysis["duplicate_questions"]:
                self.assertEqual(p["category"], "duplicate_question")
                self.assertTrue(0.0 <= p["confidence"] <= 1.0)

            # Markdown report renders required sections with reasons
            md = kb_optimizer.render_markdown_report(analysis)
            for heading in (
                "## 1. Executive Summary",
                "## 2. Duplicate Entities",
                "## 3. Duplicate & Near-Duplicate Questions",
                "## 4. Poor-Coverage Questions",
                "## 5. Hard-to-Distinguish Entities & Real-Person Confusion Clusters",
                "## 6. Suggested Corrections & Missing Knowledge Entries",
            ):
                self.assertIn(heading, md)

    def test_copy_of_project_db_readonly_and_repeatable(self) -> None:
        if not os.path.exists(PROJECT_DB):
            self.skipTest("database.db not present")

        with tempfile.TemporaryDirectory() as td:
            copy_db = os.path.join(td, "copy.db")
            src = sqlite3.connect(Path(PROJECT_DB).as_uri() + "?mode=ro", uri=True)
            dst = sqlite3.connect(copy_db)
            src.backup(dst)
            dst.close()
            src.close()

            before_sha = hashlib.sha256(Path(copy_db).read_bytes()).hexdigest()
            md_1 = os.path.join(td, "r1.md")
            md_2 = os.path.join(td, "r2.md")
            json_1 = os.path.join(td, "r1.json")
            json_2 = os.path.join(td, "r2.json")

            rc1 = kb_optimizer.main(["--db", copy_db, "--markdown", md_1, "--json", json_1])
            rc2 = kb_optimizer.main(["--db", copy_db, "--markdown", md_2, "--json", json_2])
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)

            after_sha = hashlib.sha256(Path(copy_db).read_bytes()).hexdigest()
            self.assertEqual(before_sha, after_sha)

            # Deterministic repeatability
            self.assertEqual(Path(md_1).read_text(encoding="utf-8"), Path(md_2).read_text(encoding="utf-8"))
            self.assertEqual(Path(json_1).read_text(encoding="utf-8"), Path(json_2).read_text(encoding="utf-8"))

            analysis = kb_optimizer.analyze_knowledge_base(copy_db)
            dup_ids = {
                (min(p["keep_entity_id"], p["merge_entity_id"]), max(p["keep_entity_id"], p["merge_entity_id"]))
                for p in analysis["duplicate_entities"]
            }
            self.assertIn((50, 275), dup_ids)    # Shoto Todoroki
            self.assertIn((233, 265), dup_ids)   # Catwoman / كات وومن
            self.assertNotIn((42, 242), dup_ids) # Power vs Bowser
            self.assertTrue(analysis["hard_to_distinguish_entities"]["confusion_clusters"][0]["is_real_person_cluster"])


if __name__ == "__main__":
    unittest.main()

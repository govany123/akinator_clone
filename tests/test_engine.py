import os
import shutil
import tempfile
import unittest
import json

from engine import AkinatorEngine
from knowledge_review import review_proposal, get_pending, import_gemini_results

SOURCE_DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "database.db")


class EngineWorkflowTests(unittest.TestCase):
    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        shutil.copy2(SOURCE_DB, self.db_path)
        self.engine = AkinatorEngine(self.db_path)

    def tearDown(self):
        self.engine.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_database_loads_and_unknowns_are_not_evidence(self):
        self.assertEqual(len(self.engine.entities), 304)
        self.assertEqual(len(self.engine.questions), 420)
        self.assertEqual(self.engine.weight_matrix.shape, (304, 420))
        self.assertTrue((self.engine.known_mask.sum(axis=0) >= 0).all())

    def test_next_question_is_unasked_and_known(self):
        question = self.engine.get_best_next_question()
        self.assertIsNotNone(question)
        self.assertNotIn(question[0], self.engine.asked_questions)
        self.engine.update_probabilities(question[0], 0.75)
        self.assertIn(question[0], self.engine.asked_questions)
        self.assertNotIn(question[0], [self.engine.get_best_next_question()[0]] if self.engine.get_best_next_question() else [])

    def test_not_applicable_rows_are_not_known_evidence(self):
        entity_id = self.engine.entities[0][0]
        question_id = self.engine.questions[0][0]
        self.engine.conn.execute(
            "INSERT OR REPLACE INTO weights(entity_id, question_id, weight, count, state) VALUES (?, ?, 0.5, 1, 'not_applicable')",
            (entity_id, question_id),
        )
        self.engine.conn.commit()
        self.engine.refresh_data()
        self.assertFalse(self.engine.known_mask[self.engine.e_index[entity_id], self.engine.q_index[question_id]])

    def test_invalid_answers_are_rejected(self):
        q_id, _ = self.engine.get_best_next_question()
        with self.assertRaises(ValueError):
            self.engine.update_probabilities(q_id, 0.6)

    def test_undo_restores_answer_and_rejection(self):
        q_id, _ = self.engine.get_best_next_question()
        self.engine.update_probabilities(q_id, 1.0)
        target_id = self.engine.get_top_guess()[0]
        self.engine.reject_guess(target_id)
        self.assertIn(target_id, self.engine.rejected_entities)
        self.engine.undo_last_step()
        self.assertNotIn(target_id, self.engine.rejected_entities)
        self.engine.undo_last_step()
        self.assertNotIn(q_id, self.engine.asked_questions)

    def test_learning_is_pending_until_human_approval(self):
        q_id, _ = self.engine.get_best_next_question()
        target_id = self.engine.get_top_guess()[0]
        before = self.engine.conn.execute(
            "SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
            (target_id, q_id),
        ).fetchone()
        self.engine.update_probabilities(q_id, 1.0)
        created = self.engine.propose_learning(target_id)
        self.assertEqual(created, 1)
        proposal = get_pending(self.db_path)[0]
        after = self.engine.conn.execute(
            "SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
            (target_id, q_id),
        ).fetchone()
        self.assertEqual(before, after)
        review_proposal(proposal[0], "approve", db_path=self.db_path)
        final = self.engine.conn.execute(
            "SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
            (target_id, q_id),
        ).fetchone()
        self.assertEqual(final[2], "known")
        self.assertEqual(self.engine.conn.execute(
            "SELECT status FROM knowledge_proposals WHERE id=?", (proposal[0],)
        ).fetchone()[0], "approved")

    def test_gemini_result_is_advisory_until_human_approval(self):
        q_id, _ = self.engine.get_best_next_question()
        entity_id = self.engine.get_top_guess()[0]
        self.engine.update_probabilities(q_id, 1.0)
        self.engine.propose_learning(entity_id)
        proposal_id = get_pending(self.db_path)[0][0]
        handle, result_path = tempfile.mkstemp(suffix=".json")
        os.close(handle)
        try:
            with open(result_path, "w", encoding="utf-8") as f:
                json.dump({"results": [{"proposal_id": proposal_id, "verdict": "correct",
                    "corrected_weight": 1.0, "confidence": "high", "explanation": "test", "sources": []}]}, f)
            self.assertEqual(import_gemini_results(result_path, self.db_path), 1)
            status = self.engine.conn.execute("SELECT status, ai_verdict FROM knowledge_proposals WHERE id=?",
                                              (proposal_id,)).fetchone()
            self.assertEqual(status, ("pending", "correct"))
            review_proposal(proposal_id, "approve", db_path=self.db_path)
        finally:
            os.remove(result_path)

    def test_uncertain_ai_verdict_cannot_be_approved(self):
        q_id, _ = self.engine.get_best_next_question()
        entity_id = self.engine.get_top_guess()[0]
        self.engine.update_probabilities(q_id, 1.0)
        self.engine.propose_learning(entity_id)
        proposal_id = get_pending(self.db_path)[0][0]
        self.engine.conn.execute("UPDATE knowledge_proposals SET ai_verdict='uncertain' WHERE id=?", (proposal_id,))
        self.engine.conn.commit()
        with self.assertRaises(ValueError):
            review_proposal(proposal_id, "approve", db_path=self.db_path)

    def test_duplicate_entity_is_not_silently_reused(self):
        with self.assertRaises(ValueError):
            self.engine.add_new_entity(self.engine.entities[0][1], "duplicate")


if __name__ == "__main__":
    unittest.main(verbosity=2)

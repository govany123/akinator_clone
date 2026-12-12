"""Adaptive Akinator engine with explicit knowledge states and safe learning proposals."""
from __future__ import annotations

import math
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Optional

import numpy as np

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")
ANSWER_VALUES = (0.0, 0.25, 0.5, 0.75, 1.0)
UNKNOWN_WEIGHT = 0.5


class AkinatorEngine:
    def __init__(self, db_path: str = DB_NAME):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path, timeout=15)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 15000")
        self._ensure_schema()
        self.load_data()

    def _ensure_schema(self):
        """Apply backward-compatible migrations; legacy 0.5 values remain unknown."""
        cur = self.conn.cursor()
        cur.execute("PRAGMA table_info(weights)")
        columns = {row[1] for row in cur.fetchall()}
        if "state" not in columns:
            cur.execute("ALTER TABLE weights ADD COLUMN state TEXT NOT NULL DEFAULT 'known'")
            cur.execute("UPDATE weights SET state='unknown' WHERE weight IS NULL OR weight=0.5")
        else:
            cur.execute("UPDATE weights SET state='unknown' WHERE weight IS NULL OR weight=0.5 AND state='known'")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                proposed_weight REAL NOT NULL CHECK(proposed_weight >= 0 AND proposed_weight <= 1),
                status TEXT NOT NULL DEFAULT 'pending',
                source TEXT NOT NULL DEFAULT 'game_session',
                session_id TEXT,
                ai_verdict TEXT,
                ai_confidence TEXT,
                evidence TEXT,
                reviewer_note TEXT,
                created_at TEXT NOT NULL,
                reviewed_at TEXT,
                FOREIGN KEY(entity_id) REFERENCES entities(id) ON DELETE CASCADE,
                FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_proposals_status ON knowledge_proposals(status, created_at)")
        self.conn.commit()

    def load_data(self):
        cur = self.conn.cursor()
        cur.execute("SELECT id, name, description FROM entities ORDER BY id")
        self.entities = cur.fetchall()
        cur.execute("SELECT id, text FROM questions ORDER BY id")
        self.questions = cur.fetchall()

        self.e_index = {row[0]: i for i, row in enumerate(self.entities)}
        self.q_index = {row[0]: i for i, row in enumerate(self.questions)}
        self.weight_matrix = np.full((len(self.entities), len(self.questions)), UNKNOWN_WEIGHT, dtype=float)
        self.known_mask = np.zeros((len(self.entities), len(self.questions)), dtype=bool)

        cur.execute("SELECT entity_id, question_id, weight, state FROM weights")
        for entity_id, question_id, weight, state in cur.fetchall():
            if entity_id in self.e_index and question_id in self.q_index:
                i, j = self.e_index[entity_id], self.q_index[question_id]
                if state == "known" and weight is not None and float(weight) != UNKNOWN_WEIGHT:
                    self.weight_matrix[i, j] = float(weight)
                    self.known_mask[i, j] = True

        self.reset_session()

    def refresh_data(self):
        """Reload DB-backed caches after an admin operation without replacing the connection."""
        self.load_data()

    def reset_session(self):
        n = len(self.entities)
        self.probs = np.full(n, 1.0 / n, dtype=float) if n else np.array([], dtype=float)
        self.asked_questions = set()
        self.session_answers = {}
        self.history = []
        self.rejected_entities = set()
        self.contradiction_detected = False
        self.session_id = str(uuid.uuid4())

    def _snapshot(self):
        return (self.probs.copy(), self.asked_questions.copy(), self.session_answers.copy(),
                self.rejected_entities.copy(), self.contradiction_detected)

    def _restore(self, snapshot):
        (self.probs, self.asked_questions, self.session_answers,
         self.rejected_entities, self.contradiction_detected) = snapshot
        self._normalize_probs()

    def update_probabilities(self, question_id, answer_val):
        if question_id not in self.q_index:
            raise ValueError(f"Unknown question_id: {question_id}")
        answer_val = float(answer_val)
        if answer_val not in ANSWER_VALUES:
            raise ValueError("answer_val must be one of 0, 0.25, 0.5, 0.75, 1")
        if question_id in self.asked_questions:
            raise ValueError("This question has already been answered in this session")

        self.history.append((self._snapshot(), question_id))
        self.asked_questions.add(question_id)
        self.session_answers[question_id] = answer_val

        # 'Not sure' records the question as asked but contributes no evidence.
        if answer_val != 0.5 and len(self.entities):
            q_idx = self.q_index[question_id]
            known = self.known_mask[:, q_idx]
            weights = self.weight_matrix[:, q_idx]
            likelihood = np.ones(len(self.entities), dtype=float)
            likelihood[known] = 0.02 + 0.96 * (1.0 - np.abs(weights[known] - answer_val))
            known_mass = float(np.sum(self.probs[known]))
            if known_mass > 1e-12:
                # Missing values are marginalized using this question's current population baseline.
                likelihood[~known] = float(np.sum(self.probs[known] * likelihood[known]) / known_mass)
            self.probs *= likelihood
            self._normalize_probs()
        return self.get_top_guess() if self.entities else None

    def _normalize_probs(self):
        if not len(self.entities):
            self.probs = np.array([], dtype=float)
            return
        for entity_id in self.rejected_entities:
            idx = self.e_index.get(entity_id)
            if idx is not None:
                self.probs[idx] = 0.0
        total = float(np.sum(self.probs))
        if not math.isfinite(total) or total <= 1e-300:
            self.contradiction_detected = True
            # Preserve exclusions but recover softly instead of silently pretending the evidence agreed.
            mask = np.ones(len(self.entities), dtype=float)
            for entity_id in self.rejected_entities:
                idx = self.e_index.get(entity_id)
                if idx is not None:
                    mask[idx] = 0.0
            if mask.sum() == 0:
                self.probs = np.zeros(len(self.entities), dtype=float)
            else:
                self.probs = mask / mask.sum()
        else:
            self.probs /= total

    @staticmethod
    def _entropy(probabilities):
        p = np.asarray(probabilities, dtype=float)
        p = p[p > 1e-15]
        if not len(p):
            return 0.0
        return float(-np.sum(p * np.log2(p)))

    def get_best_next_question(self):
        """Hybrid selection: expected information gain plus coverage-aware split quality."""
        if not self.entities or not self.questions:
            return None
        current_entropy = self._entropy(self.probs)
        response_values = np.asarray(ANSWER_VALUES, dtype=float)
        broad_keywords = ("حقيقية", "ذكر", "الأنمي", "كرة قدم", "ألعاب الفيديو",
                          "الأبطال الخارقين", "المسلسلات", "على قيد الحياة", "قوى خارقة", "لون شعر")
        scored = []

        for q_id, q_text in self.questions:
            if q_id in self.asked_questions:
                continue
            j = self.q_index[q_id]
            known = self.known_mask[:, j]
            known_mass = float(np.sum(self.probs[known]))
            if known_mass <= 1e-8:
                continue

            response_matrix = np.full((len(self.entities), len(response_values)), 1.0 / len(response_values))
            likelihoods = 0.02 + 0.96 * (1.0 - np.abs(
                self.weight_matrix[known, j][:, None] - response_values[None, :]
            ))
            response_matrix[known] = likelihoods / np.maximum(likelihoods.sum(axis=1, keepdims=True), 1e-15)
            response_matrix[~known] = np.sum(self.probs[known, None] * response_matrix[known], axis=0) / known_mass
            expected_entropy = 0.0
            for r_idx in range(len(response_values)):
                p_response = float(np.sum(self.probs * response_matrix[:, r_idx]))
                if p_response > 1e-15:
                    posterior = self.probs * response_matrix[:, r_idx] / p_response
                    expected_entropy += p_response * self._entropy(posterior)
            information_gain = max(0.0, current_entropy - expected_entropy)

            certainty = float(np.sum(self.probs[known] * np.abs(self.weight_matrix[known, j] - 0.5) * 2.0))
            p_yes = float(np.sum(self.probs[known] * self.weight_matrix[known, j]) / known_mass)
            split_balance = 1.0 - abs(0.5 - p_yes) * 2.0
            heuristic = ((split_balance + 0.15) ** 1.5) * certainty
            if len(self.asked_questions) < 5 and any(word in q_text for word in broad_keywords):
                heuristic *= 1.5
            scored.append((q_id, information_gain, heuristic))

        if not scored:
            return None
        max_gain = max(row[1] for row in scored) or 1.0
        max_heuristic = max(row[2] for row in scored) or 1.0
        best = max(scored, key=lambda row: 0.65 * (row[1] / max_gain) + 0.35 * (row[2] / max_heuristic))
        if best[1] < 1e-7 and best[2] < 1e-7:
            return None
        return best[0], self.questions[self.q_index[best[0]]][1]

    def get_top_guess(self):
        if not self.entities:
            return None
        idx = int(np.argmax(self.probs))
        entity_id, name, desc = self.entities[idx]
        return entity_id, name, desc, float(self.probs[idx])

    def get_top_candidates(self, n=3):
        if not self.entities or n <= 0:
            return []
        indices = np.argsort(self.probs)[::-1][:n]
        return [(self.entities[i][0], self.entities[i][1], self.entities[i][2], float(self.probs[i]))
                for i in indices if self.probs[i] > 0]

    def get_guess_decision(self, min_questions=2, min_probability=0.78,
                           min_margin=0.15, min_known_answers=2):
        """Conservative guess gate; probability is a model score, not calibrated certainty."""
        candidates = self.get_top_candidates(2)
        if not candidates:
            return {"ready": False, "reason": "no_candidates", "top_probability": 0.0, "margin": 0.0, "known_evidence": 0}
        top = candidates[0]
        second_probability = candidates[1][3] if len(candidates) > 1 else 0.0
        margin = top[3] - second_probability
        top_idx = self.e_index[top[0]]
        answered_known = sum(
            1 for q_id, answer in self.session_answers.items()
            if answer != 0.5 and self.known_mask[top_idx, self.q_index[q_id]]
        )
        ready = (len(self.asked_questions) >= min_questions
                 and top[3] >= min_probability
                 and margin >= min_margin
                 and answered_known >= min_known_answers)
        return {
            "ready": ready, "reason": "thresholds_met" if ready else "more_evidence_needed",
            "top_probability": top[3], "margin": margin, "known_evidence": answered_known,
            "top_entity_id": top[0],
        }

    def undo_last_step(self):
        if not self.history:
            return None
        snapshot, question_id = self.history.pop()
        self._restore(snapshot)
        if question_id is None:
            return (None, None)
        return question_id, self.questions[self.q_index[question_id]][1]

    def reject_guess(self, entity_id):
        if entity_id not in self.e_index:
            return False
        self.history.append((self._snapshot(), None))
        self.rejected_entities.add(entity_id)
        self._normalize_probs()
        return True

    def propose_learning(self, entity_id, source="game_session"):
        """Store session answers for human/AI verification; never mutate trusted weights."""
        if entity_id not in self.e_index:
            raise ValueError("Entity does not exist")
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.cursor()
        created = 0
        for question_id, answer in self.session_answers.items():
            if answer == 0.5:
                continue
            cur.execute("""
                SELECT 1 FROM knowledge_proposals
                WHERE entity_id=? AND question_id=? AND proposed_weight=? AND session_id=?
            """, (entity_id, question_id, answer, self.session_id))
            if cur.fetchone():
                continue
            cur.execute("""
                INSERT INTO knowledge_proposals
                (entity_id, question_id, proposed_weight, status, source, session_id, created_at)
                VALUES (?, ?, ?, 'pending', ?, ?, ?)
            """, (entity_id, question_id, answer, source, self.session_id, now))
            created += 1
        self.conn.commit()
        return created

    def reinforce_learning(self, entity_id):
        """Backward-compatible name: queue proposals instead of directly changing trusted data."""
        return self.propose_learning(entity_id)

    def add_new_entity(self, name, description):
        name = (name or "").strip()
        if not name:
            raise ValueError("Entity name cannot be empty")
        cur = self.conn.cursor()
        cur.execute("SELECT id FROM entities WHERE lower(trim(name))=lower(trim(?))", (name,))
        existing = cur.fetchone()
        if existing:
            raise ValueError("This entity already exists. Select it from the existing candidates instead.")
        cur.execute("INSERT INTO entities (name, description) VALUES (?, ?)", (name, description or ""))
        entity_id = cur.lastrowid
        now = datetime.now(timezone.utc).isoformat()
        for question_id, answer in self.session_answers.items():
            if answer != 0.5:
                cur.execute("""INSERT INTO knowledge_proposals
                    (entity_id, question_id, proposed_weight, status, source, session_id, created_at)
                    VALUES (?, ?, ?, 'pending', 'new_entity_session', ?, ?)""",
                    (entity_id, question_id, float(answer), self.session_id, now))
        self.conn.commit()
        self.refresh_data()
        return entity_id

    def add_distinguishing_question(self, new_entity_id, wrong_entity_id, question_text,
                                    new_ans_val, wrong_ans_val):
        """Create a question and queue both asserted answers for review, not direct trust."""
        question_text = (question_text or "").strip()
        if not question_text:
            return None
        for value in (new_ans_val, wrong_ans_val):
            if float(value) not in (0.0, 0.25, 0.75, 1.0):
                raise ValueError("Distinguishing answers must be a known value")
        cur = self.conn.cursor()
        cur.execute("INSERT OR IGNORE INTO questions(text) VALUES (?)", (question_text,))
        cur.execute("SELECT id FROM questions WHERE text=?", (question_text,))
        question_id = cur.fetchone()[0]
        now = datetime.now(timezone.utc).isoformat()
        for entity_id, value in ((new_entity_id, float(new_ans_val)), (wrong_entity_id, float(wrong_ans_val))):
            cur.execute("""INSERT INTO knowledge_proposals
                (entity_id, question_id, proposed_weight, status, source, session_id, created_at)
                VALUES (?, ?, ?, 'pending', 'distinguishing_question', ?, ?)""",
                (entity_id, question_id, value, self.session_id, now))
        self.conn.commit()
        self.refresh_data()
        return question_id

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

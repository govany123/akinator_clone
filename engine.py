"""Adaptive Akinator inference core (backend-ready) and legacy-compatible engine facade."""
from __future__ import annotations

import math
import os
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

import numpy as np

from db import SQLiteDatabase, StatementResult, _translate_sqlite_error
import proposal_service
from repositories import KnowledgeBaseSnapshotData

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")
ANSWER_VALUES = (0.0, 0.25, 0.5, 0.75, 1.0)
UNKNOWN_WEIGHT = 0.5
BROAD_KEYWORDS = (
    "حقيقية",
    "ذكر",
    "الأنمي",
    "كرة قدم",
    "ألعاب الفيديو",
    "الأبطال الخارقين",
    "المسلسلات",
    "على قيد الحياة",
    "قوى خارقة",
    "لون شعر",
)


@dataclass(frozen=True)
class KnowledgeBase:
    """Immutable snapshot of Layer-3 verified entities, questions, and weights."""

    entities: tuple[tuple[int, str, str], ...]
    questions: tuple[tuple[int, str], ...]
    e_index: dict[int, int]
    q_index: dict[int, int]
    weight_matrix: np.ndarray
    known_mask: np.ndarray
    kb_version: int = 1

    @classmethod
    def from_data(cls, snapshot: KnowledgeBaseSnapshotData) -> "KnowledgeBase":
        """Construct an immutable KnowledgeBase strictly from plain snapshot tuples."""
        entities = tuple(
            (int(r[0]), str(r[1]), "" if r[2] is None else str(r[2]))
            for r in snapshot.entities
        )
        questions = tuple(
            (int(r[0]), str(r[1]))
            for r in snapshot.questions
        )
        e_index = {row[0]: i for i, row in enumerate(entities)}
        q_index = {row[0]: i for i, row in enumerate(questions)}
        weight_matrix = np.full((len(entities), len(questions)), UNKNOWN_WEIGHT, dtype=float)
        known_mask = np.zeros((len(entities), len(questions)), dtype=bool)

        for entity_id, question_id, weight in snapshot.known_weights:
            if entity_id in e_index and question_id in q_index and weight is not None:
                val = float(weight)
                if val != UNKNOWN_WEIGHT:
                    i, j = e_index[entity_id], q_index[question_id]
                    weight_matrix[i, j] = val
                    known_mask[i, j] = True

        weight_matrix.setflags(write=False)
        known_mask.setflags(write=False)
        return cls(
            entities=entities,
            questions=questions,
            e_index=e_index,
            q_index=q_index,
            weight_matrix=weight_matrix,
            known_mask=known_mask,
            kb_version=int(snapshot.kb_version),
        )

    @classmethod
    def from_connection(
        cls,
        conn: sqlite3.Connection,
        *,
        load_known_only: bool = True,
    ) -> "KnowledgeBase":
        cur = conn.cursor()
        entities = tuple(
            (int(r[0]), str(r[1]), "" if r[2] is None else str(r[2]))
            for r in cur.execute("SELECT id, name, description FROM entities ORDER BY id").fetchall()
        )
        questions = tuple(
            (int(r[0]), str(r[1]))
            for r in cur.execute("SELECT id, text FROM questions ORDER BY id").fetchall()
        )

        kb_version = 1
        has_meta = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kb_meta'"
        ).fetchone()
        if has_meta:
            meta_row = cur.execute("SELECT version FROM kb_meta WHERE id = 1").fetchone()
            if meta_row is not None:
                kb_version = int(meta_row[0])

        weight_cols = {row[1] for row in cur.execute("PRAGMA table_info(weights)").fetchall()}
        has_state = "state" in weight_cols

        known_weights: list[tuple[int, int, float]] = []
        if load_known_only:
            if has_state:
                rows = cur.execute(
                    "SELECT entity_id, question_id, weight FROM weights "
                    "WHERE state = 'known' AND weight IS NOT NULL AND weight != ?",
                    (UNKNOWN_WEIGHT,),
                ).fetchall()
            else:
                rows = cur.execute(
                    "SELECT entity_id, question_id, weight FROM weights "
                    "WHERE weight IS NOT NULL AND weight != ?",
                    (UNKNOWN_WEIGHT,),
                ).fetchall()
            for entity_id, question_id, weight in rows:
                known_weights.append((int(entity_id), int(question_id), float(weight)))
        else:
            if has_state:
                rows = cur.execute(
                    "SELECT entity_id, question_id, weight, state FROM weights"
                ).fetchall()
                for entity_id, question_id, weight, state in rows:
                    if state == "known" and weight is not None and float(weight) != UNKNOWN_WEIGHT:
                        known_weights.append((int(entity_id), int(question_id), float(weight)))
            else:
                rows = cur.execute("SELECT entity_id, question_id, weight FROM weights").fetchall()
                for entity_id, question_id, weight in rows:
                    if weight is not None and float(weight) != UNKNOWN_WEIGHT:
                        known_weights.append((int(entity_id), int(question_id), float(weight)))

        snapshot = KnowledgeBaseSnapshotData(
            entities=entities,
            questions=questions,
            known_weights=tuple(known_weights),
            kb_version=kb_version,
        )
        return cls.from_data(snapshot)

    @classmethod
    def from_database(
        cls,
        db: SQLiteDatabase,
        *,
        load_known_only: bool = True,
    ) -> "KnowledgeBase":
        return cls.from_connection(db._require_conn(), load_known_only=load_known_only)

    @classmethod
    def from_sqlite_path(
        cls,
        db_path: str = DB_NAME,
        *,
        load_known_only: bool = True,
    ) -> "KnowledgeBase":
        uri = Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15.0)
        try:
            return cls.from_connection(conn, load_known_only=load_known_only)
        finally:
            conn.close()

    def get_entity(self, entity_id: int) -> tuple[int, str, str] | None:
        idx = self.e_index.get(entity_id)
        return self.entities[idx] if idx is not None else None

    def get_question(self, question_id: int) -> tuple[int, str] | None:
        idx = self.q_index.get(question_id)
        return self.questions[idx] if idx is not None else None


class SessionEvaluator:
    """Pure, stateless Bayesian inference over an immutable KnowledgeBase."""

    @staticmethod
    def entropy(probabilities: np.ndarray) -> float:
        p = np.asarray(probabilities, dtype=float)
        p = p[p > 1e-15]
        if not len(p):
            return 0.0
        return float(-np.sum(p * np.log2(p)))

    @staticmethod
    def initial_probs(kb: KnowledgeBase) -> np.ndarray:
        n = len(kb.entities)
        return np.full(n, 1.0 / n, dtype=float) if n else np.array([], dtype=float)

    @staticmethod
    def normalize_probs(
        kb: KnowledgeBase,
        probs: np.ndarray,
        rejected_entity_ids: Iterable[int] = (),
    ) -> tuple[np.ndarray, bool]:
        if not len(kb.entities):
            return np.array([], dtype=float), False
        out = np.array(probs, dtype=float, copy=True)
        rejected = set(rejected_entity_ids)
        for entity_id in rejected:
            idx = kb.e_index.get(entity_id)
            if idx is not None:
                out[idx] = 0.0
        total = float(np.sum(out))
        if not math.isfinite(total) or total <= 1e-300:
            mask = np.ones(len(kb.entities), dtype=float)
            for entity_id in rejected:
                idx = kb.e_index.get(entity_id)
                if idx is not None:
                    mask[idx] = 0.0
            if mask.sum() == 0:
                return np.zeros(len(kb.entities), dtype=float), True
            return mask / mask.sum(), True
        out /= total
        return out, False

    @classmethod
    def apply_answer(
        cls,
        kb: KnowledgeBase,
        probs: np.ndarray,
        rejected_entity_ids: Iterable[int],
        question_id: int,
        answer_val: float,
    ) -> dict[str, Any]:
        if question_id not in kb.q_index:
            raise ValueError(f"Unknown question_id: {question_id}")
        val = float(answer_val)
        if val not in ANSWER_VALUES:
            raise ValueError("answer_val must be one of 0, 0.25, 0.5, 0.75, 1")

        entropy_before = cls.entropy(probs)
        new_probs = np.array(probs, dtype=float, copy=True)
        contradiction = False

        if val != 0.5 and len(kb.entities):
            q_idx = kb.q_index[question_id]
            known = kb.known_mask[:, q_idx]
            weights = kb.weight_matrix[:, q_idx]
            likelihood = np.ones(len(kb.entities), dtype=float)
            likelihood[known] = 0.02 + 0.96 * (1.0 - np.abs(weights[known] - val))
            known_mass = float(np.sum(new_probs[known]))
            if known_mass > 1e-12:
                likelihood[~known] = float(np.sum(new_probs[known] * likelihood[known]) / known_mass)
            new_probs *= likelihood
            new_probs, contradiction = cls.normalize_probs(kb, new_probs, rejected_entity_ids)

        entropy_after = cls.entropy(new_probs)
        top_guess = cls.get_top_guess(kb, new_probs)
        top_prob_after = float(top_guess[3]) if top_guess else 0.0
        return {
            "probs": new_probs,
            "entropy_before": entropy_before,
            "entropy_after": entropy_after,
            "top_prob_after": top_prob_after,
            "contradiction_detected": contradiction,
        }

    @classmethod
    def apply_rejection(
        cls,
        kb: KnowledgeBase,
        probs: np.ndarray,
        rejected_entity_ids: Iterable[int],
        entity_id: int,
    ) -> tuple[np.ndarray, set[int], bool]:
        rejected = set(rejected_entity_ids)
        if entity_id not in kb.e_index:
            return np.array(probs, dtype=float, copy=True), rejected, False
        rejected.add(entity_id)
        new_probs, contradiction = cls.normalize_probs(kb, probs, rejected)
        return new_probs, rejected, contradiction

    @classmethod
    def evaluate_events(
        cls,
        kb: KnowledgeBase,
        events: Sequence[tuple[Any, ...]],
    ) -> dict[str, Any]:
        """Replay chronological ('answer', q_id, val) and ('reject', entity_id) events."""
        probs = cls.initial_probs(kb)
        asked_questions: set[int] = set()
        session_answers: dict[int, float] = {}
        rejected_entities: set[int] = set()
        contradiction_detected = False

        for event in events:
            kind = event[0]
            if kind == "answer":
                _, q_id, val = event
                if q_id in asked_questions:
                    raise ValueError("This question has already been answered in this session")
                res = cls.apply_answer(kb, probs, rejected_entities, int(q_id), float(val))
                probs = res["probs"]
                asked_questions.add(int(q_id))
                session_answers[int(q_id)] = float(val)
                if res["contradiction_detected"]:
                    contradiction_detected = True
            elif kind == "reject":
                _, entity_id = event
                probs, rejected_entities, contra = cls.apply_rejection(kb, probs, rejected_entities, int(entity_id))
                if contra:
                    contradiction_detected = True
            else:
                raise ValueError(f"Unsupported replay event: {kind}")

        return {
            "probs": probs,
            "asked_questions": asked_questions,
            "session_answers": session_answers,
            "rejected_entities": rejected_entities,
            "contradiction_detected": contradiction_detected,
            "entropy": cls.entropy(probs),
        }

    @classmethod
    def evaluate_history(
        cls,
        kb: KnowledgeBase,
        ordered_answers: Sequence[tuple[int, float]],
        rejected_entity_ids: Iterable[int] = (),
    ) -> dict[str, Any]:
        events: list[tuple[Any, ...]] = [("answer", q_id, val) for q_id, val in ordered_answers]
        for entity_id in rejected_entity_ids:
            events.append(("reject", entity_id))
        return cls.evaluate_events(kb, events)

    @classmethod
    def get_best_next_question(
        cls,
        kb: KnowledgeBase,
        probs: np.ndarray,
        asked_questions: set[int],
    ) -> tuple[int, str] | None:
        """Hybrid selection: expected information gain plus coverage-aware split quality."""
        if not kb.entities or not kb.questions:
            return None
        current_entropy = cls.entropy(probs)
        response_values = np.asarray(ANSWER_VALUES, dtype=float)
        scored: list[tuple[int, float, float]] = []

        for q_id, q_text in kb.questions:
            if q_id in asked_questions:
                continue
            j = kb.q_index[q_id]
            known = kb.known_mask[:, j]
            known_mass = float(np.sum(probs[known]))
            if known_mass <= 1e-8:
                continue

            response_matrix = np.full((len(kb.entities), len(response_values)), 1.0 / len(response_values))
            likelihoods = 0.02 + 0.96 * (
                1.0 - np.abs(kb.weight_matrix[known, j][:, None] - response_values[None, :])
            )
            response_matrix[known] = likelihoods / np.maximum(likelihoods.sum(axis=1, keepdims=True), 1e-15)
            response_matrix[~known] = np.sum(probs[known, None] * response_matrix[known], axis=0) / known_mass

            expected_entropy = 0.0
            for r_idx in range(len(response_values)):
                p_response = float(np.sum(probs * response_matrix[:, r_idx]))
                if p_response > 1e-15:
                    posterior = probs * response_matrix[:, r_idx] / p_response
                    expected_entropy += p_response * cls.entropy(posterior)
            information_gain = max(0.0, current_entropy - expected_entropy)

            certainty = float(np.sum(probs[known] * np.abs(kb.weight_matrix[known, j] - 0.5) * 2.0))
            p_yes = float(np.sum(probs[known] * kb.weight_matrix[known, j]) / known_mass)
            split_balance = 1.0 - abs(0.5 - p_yes) * 2.0
            heuristic = ((split_balance + 0.15) ** 1.5) * certainty
            if len(asked_questions) < 5 and any(word in q_text for word in BROAD_KEYWORDS):
                heuristic *= 1.5
            scored.append((q_id, information_gain, heuristic))

        if not scored:
            return None
        max_gain = max(row[1] for row in scored) or 1.0
        max_heuristic = max(row[2] for row in scored) or 1.0
        best = max(scored, key=lambda row: 0.65 * (row[1] / max_gain) + 0.35 * (row[2] / max_heuristic))
        if best[1] < 1e-7 and best[2] < 1e-7:
            return None
        return best[0], kb.questions[kb.q_index[best[0]]][1]

    @staticmethod
    def get_top_guess(kb: KnowledgeBase, probs: np.ndarray) -> tuple[int, str, str, float] | None:
        if not kb.entities:
            return None
        idx = int(np.argmax(probs))
        entity_id, name, desc = kb.entities[idx]
        return entity_id, name, desc, float(probs[idx])

    @staticmethod
    def get_top_candidates(
        kb: KnowledgeBase,
        probs: np.ndarray,
        n: int = 3,
    ) -> list[tuple[int, str, str, float]]:
        if not kb.entities or n <= 0:
            return []
        indices = np.argsort(probs)[::-1][:n]
        return [
            (kb.entities[i][0], kb.entities[i][1], kb.entities[i][2], float(probs[i]))
            for i in indices
            if probs[i] > 0
        ]

    @classmethod
    def get_guess_decision(
        cls,
        kb: KnowledgeBase,
        probs: np.ndarray,
        asked_questions: set[int],
        session_answers: Mapping[int, float],
        *,
        min_questions: int = 2,
        min_probability: float = 0.78,
        min_margin: float = 0.15,
        min_known_answers: int = 2,
    ) -> dict[str, Any]:
        candidates = cls.get_top_candidates(kb, probs, 2)
        if not candidates:
            return {
                "ready": False,
                "reason": "no_candidates",
                "top_probability": 0.0,
                "margin": 0.0,
                "known_evidence": 0,
            }
        top = candidates[0]
        second_probability = candidates[1][3] if len(candidates) > 1 else 0.0
        margin = top[3] - second_probability
        top_idx = kb.e_index[top[0]]
        answered_known = sum(
            1
            for q_id, answer in session_answers.items()
            if answer != 0.5 and q_id in kb.q_index and kb.known_mask[top_idx, kb.q_index[q_id]]
        )
        ready = (
            len(asked_questions) >= min_questions
            and top[3] >= min_probability
            and margin >= min_margin
            and answered_known >= min_known_answers
        )
        return {
            "ready": ready,
            "reason": "thresholds_met" if ready else "more_evidence_needed",
            "top_probability": top[3],
            "margin": margin,
            "known_evidence": answered_known,
            "top_entity_id": top[0],
        }


class _ConnectionBridge:
    """Minimal SqlClient adapter over an open sqlite3.Connection for legacy engine calls."""

    def __init__(self, conn: sqlite3.Connection, db_path: str = ":memory:"):
        self.conn = conn
        self._cache_key = f"sqlite:{db_path}"

    @property
    def cache_key(self) -> str:
        return self._cache_key

    @property
    def in_transaction(self) -> bool:
        return bool(self.conn.in_transaction)

    def run(self, sql: str, params: Sequence[Any] = ()) -> StatementResult:
        try:
            cur = self.conn.execute(sql, params)
            rows = cur.fetchall() if cur.description is not None else []
            lastrowid = int(cur.lastrowid) if (cur.description is None and cur.lastrowid) else None
            return StatementResult(rows=rows, rowcount=int(cur.rowcount), lastrowid=lastrowid)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None:
        try:
            return self.conn.execute(sql, params).fetchone()
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        try:
            return self.conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["_ConnectionBridge"]:
        if self.conn.in_transaction:
            raise RuntimeError("Nested transactions are not supported")
        try:
            yield self
        except sqlite3.Error as exc:
            self.conn.rollback()
            raise _translate_sqlite_error(exc) from exc
        except BaseException:
            self.conn.rollback()
            raise
        else:
            self.conn.commit()

    def close(self) -> None:
        pass


class AkinatorEngine:
    """Backward-compatible stateful engine backed by KnowledgeBase + SessionEvaluator."""

    def __init__(self, db_path: str = DB_NAME):
        self.db_path = db_path
        self.conn: sqlite3.Connection | None = sqlite3.connect(self.db_path, timeout=15)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 15000")
        self._ensure_schema()
        self.load_data()

    def _ensure_schema(self):
        """Apply backward-compatible V2 checks without altering V3 or production schema."""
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
        self.kb = KnowledgeBase.from_connection(self.conn, load_known_only=True)
        self.entities = list(self.kb.entities)
        self.questions = list(self.kb.questions)
        self.e_index = dict(self.kb.e_index)
        self.q_index = dict(self.kb.q_index)
        self.weight_matrix = self.kb.weight_matrix
        self.known_mask = self.kb.known_mask
        self.reset_session()

    def refresh_data(self):
        """Reload DB-backed caches after an admin operation without replacing the connection."""
        self.load_data()

    def reset_session(self):
        self.probs = SessionEvaluator.initial_probs(self.kb)
        self.asked_questions: set[int] = set()
        self.session_answers: dict[int, float] = {}
        self.history: list[tuple[Any, int | None]] = []
        self.rejected_entities: set[int] = set()
        self.contradiction_detected = False
        self.session_id = str(uuid.uuid4())
        self._staged_entity_proposal_ids: set[int] = set()

    def _snapshot(self):
        return (
            self.probs.copy(),
            self.asked_questions.copy(),
            self.session_answers.copy(),
            self.rejected_entities.copy(),
            self.contradiction_detected,
        )

    def _restore(self, snapshot):
        (
            self.probs,
            self.asked_questions,
            self.session_answers,
            self.rejected_entities,
            self.contradiction_detected,
        ) = snapshot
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

        res = SessionEvaluator.apply_answer(
            self.kb,
            self.probs,
            self.rejected_entities,
            question_id,
            answer_val,
        )
        self.probs = res["probs"]
        if res["contradiction_detected"]:
            self.contradiction_detected = True
        return self.get_top_guess() if self.entities else None

    def _normalize_probs(self):
        self.probs, contra = SessionEvaluator.normalize_probs(
            self.kb,
            self.probs,
            self.rejected_entities,
        )
        if contra:
            self.contradiction_detected = True

    @staticmethod
    def _entropy(probabilities):
        return SessionEvaluator.entropy(probabilities)

    def get_best_next_question(self):
        return SessionEvaluator.get_best_next_question(self.kb, self.probs, self.asked_questions)

    def get_top_guess(self):
        return SessionEvaluator.get_top_guess(self.kb, self.probs)

    def get_top_candidates(self, n=3):
        return SessionEvaluator.get_top_candidates(self.kb, self.probs, n=n)

    def get_guess_decision(
        self,
        min_questions=2,
        min_probability=0.78,
        min_margin=0.15,
        min_known_answers=2,
    ):
        return SessionEvaluator.get_guess_decision(
            self.kb,
            self.probs,
            self.asked_questions,
            self.session_answers,
            min_questions=min_questions,
            min_probability=min_probability,
            min_margin=min_margin,
            min_known_answers=min_known_answers,
        )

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
        self.probs, self.rejected_entities, contra = SessionEvaluator.apply_rejection(
            self.kb,
            self.probs,
            self.rejected_entities,
            entity_id,
        )
        if contra:
            self.contradiction_detected = True
        return True

    def _has_table(self, name: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (name,),
            ).fetchone()
            is not None
        )

    def propose_learning(self, entity_id, source="game_session"):
        """Store session answers as Layer-2 proposals; never mutate verified weights."""
        if entity_id not in self.e_index:
            raise ValueError("Entity does not exist")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        cur = self.conn.cursor()
        kp_cols = {row[1] for row in cur.execute("PRAGMA table_info(knowledge_proposals)").fetchall()}
        has_v3_snapshots = "entity_name_snapshot" in kp_cols and "question_text_snapshot" in kp_cols
        entity_name = self.entities[self.e_index[entity_id]][1]

        created = 0
        for question_id, answer in self.session_answers.items():
            if answer == 0.5:
                continue
            cur.execute(
                """
                SELECT 1 FROM knowledge_proposals
                WHERE entity_id=? AND question_id=? AND proposed_weight=? AND session_id=?
                """,
                (entity_id, question_id, answer, self.session_id),
            )
            if cur.fetchone():
                continue
            if has_v3_snapshots:
                q_text = self.questions[self.q_index[question_id]][1]
                cur.execute(
                    """
                    INSERT INTO knowledge_proposals
                    (entity_id, entity_name_snapshot, question_id, question_text_snapshot,
                     proposed_weight, status, source, session_id, created_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (entity_id, entity_name, question_id, q_text, answer, source, self.session_id, now),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO knowledge_proposals
                    (entity_id, question_id, proposed_weight, status, source, session_id, created_at)
                    VALUES (?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (entity_id, question_id, answer, source, self.session_id, now),
                )
            created += 1
        self.conn.commit()
        return created

    def reinforce_learning(self, entity_id):
        """Backward-compatible wrapper: queues Layer-2 proposals instead of mutating weights."""
        return self.propose_learning(entity_id)

    def add_new_entity(self, name, description):
        """Stage a new entity suggestion in Layer-2 entity_proposals (never writes entities)."""
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("Entity name cannot be empty")
        cur = self.conn.cursor()
        cur.execute("SELECT id FROM entities WHERE lower(trim(name))=lower(trim(?))", (cleaned,))
        if cur.fetchone():
            raise ValueError("This entity already exists. Select it from the existing candidates instead.")
        if not self._has_table("entity_proposals"):
            raise RuntimeError("Schema v3 migration is required to propose new entities safely.")

        self.conn.commit()
        result = proposal_service.create_entity_proposal(
            _ConnectionBridge(self.conn),
            name=cleaned,
            description=description or "",
            answers=self.session_answers,
            session_id=self.session_id,
            source="new_entity_session",
        )
        ep_id = int(result["entity_proposal_id"])
        self._staged_entity_proposal_ids.add(ep_id)
        return ep_id

    def add_distinguishing_question(
        self,
        new_entity_id,
        wrong_entity_id,
        question_text,
        new_ans_val,
        wrong_ans_val,
        *,
        target_is_proposal: bool = False,
    ):
        """Stage a distinguishing question in Layer-2 question_proposals (never writes questions)."""
        cleaned = (question_text or "").strip()
        if not cleaned:
            return None
        for value in (new_ans_val, wrong_ans_val):
            if float(value) not in (0.0, 0.25, 0.75, 1.0):
                raise ValueError("Distinguishing answers must be a known value")
        if not self._has_table("question_proposals"):
            raise RuntimeError("Schema v3 migration is required to propose distinguishing questions safely.")

        is_proposal_target = target_is_proposal or (
            new_entity_id in self._staged_entity_proposal_ids
        )
        self.conn.commit()
        result = proposal_service.create_question_proposal(
            _ConnectionBridge(self.conn),
            question_text=cleaned,
            target_entity_id=None if is_proposal_target else int(new_entity_id),
            target_entity_proposal_id=int(new_entity_id) if is_proposal_target else None,
            wrong_entity_id=int(wrong_entity_id) if wrong_entity_id is not None else None,
            target_answer=float(new_ans_val),
            wrong_answer=float(wrong_ans_val),
            session_id=self.session_id,
            source="distinguishing_question",
        )
        return result["question_proposal_id"] or result["existing_question_id"]

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

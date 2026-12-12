"""Stateless backend game session service with lazy 30-minute abandonment."""
from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from db import DEFAULT_DB_PATH, SQLiteDatabase, utc_now_iso
from engine import ANSWER_VALUES, KnowledgeBase, SessionEvaluator
import proposal_service

DEFAULT_MAX_QUESTIONS = 35
DEFAULT_MAX_GUESSES = 3
DEFAULT_INACTIVITY_TIMEOUT_MINUTES = 30
GUESS_COOLDOWN_AFTER_WRONG = 5


class GameServiceError(Exception):
    """Base error for game session service operations."""


class GameNotFoundError(GameServiceError):
    """Raised when a game_id does not exist."""


class SessionAbandonedError(GameServiceError):
    """Raised when attempting to mutate a session finalized as abandoned."""


class SessionStateError(GameServiceError):
    """Raised when an operation conflicts with the session's current state."""


class InvalidInputError(GameServiceError):
    """Raised when player-supplied input fails validation."""


def _parse_utc_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class KnowledgeBaseCache:
    """In-process KnowledgeBase cache invalidated by kb_meta.version."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[int, KnowledgeBase]] = {}

    def get(self, db: SQLiteDatabase) -> KnowledgeBase:
        key = os.path.abspath(db.db_path)
        meta_row = db.fetchone("SELECT version FROM kb_meta WHERE id = 1")
        version = int(meta_row[0]) if meta_row is not None else 1
        cached = self._entries.get(key)
        if cached is not None and cached[0] == version:
            return cached[1]
        kb = KnowledgeBase.from_database(db, load_known_only=True)
        self._entries[key] = (kb.kb_version, kb)
        return kb

    def invalidate(self, db_path: str | None = None) -> None:
        if db_path is None:
            self._entries.clear()
        else:
            self._entries.pop(os.path.abspath(db_path), None)


def finalize_stale_sessions(
    db: SQLiteDatabase,
    *,
    now_iso: str | None = None,
    timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> int:
    """Atomically finalize in_progress sessions older than timeout_minutes."""
    now_dt = _parse_utc_iso(now_iso) if now_iso else datetime.now(timezone.utc)
    cutoff_iso = _format_utc_iso(now_dt - timedelta(minutes=timeout_minutes))

    def _run() -> int:
        stale_rows = db.fetchall(
            "SELECT id, last_activity_at FROM game_sessions "
            "WHERE status = 'in_progress' AND last_activity_at < ?",
            (cutoff_iso,),
        )
        for game_id, last_activity in stale_rows:
            db.execute(
                "UPDATE game_guesses SET outcome = 'abandoned', resolved_at = ? "
                "WHERE game_id = ? AND outcome = 'pending'",
                (last_activity, game_id),
            )
            db.execute(
                "UPDATE game_sessions SET status = 'abandoned', ended_at = ? "
                "WHERE id = ? AND status = 'in_progress'",
                (last_activity, game_id),
            )
        return len(stale_rows)

    if db._require_conn().in_transaction:
        return _run()
    with db.transaction("IMMEDIATE"):
        return _run()


class GameService:
    """Persistent, privacy-safe game lifecycle manager backed by Layer 1/2/3 separation."""

    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        *,
        max_questions: int = DEFAULT_MAX_QUESTIONS,
        max_guesses: int = DEFAULT_MAX_GUESSES,
        inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
        kb_cache: KnowledgeBaseCache | None = None,
    ):
        self.db_path = os.path.abspath(db_path)
        self.max_questions = int(max_questions)
        self.max_guesses = int(max_guesses)
        self.inactivity_timeout_minutes = int(inactivity_timeout_minutes)
        self.kb_cache = kb_cache or KnowledgeBaseCache()

    def _open_db(self) -> SQLiteDatabase:
        return SQLiteDatabase(self.db_path)

    @staticmethod
    def _fetch_session(db: SQLiteDatabase, game_id: str) -> tuple[Any, ...]:
        row = db.fetchone(
            """
            SELECT id, status, started_at, last_activity_at, ended_at,
                   questions_count, guesses_count, wrong_guesses_count,
                   final_guessed_entity_id, final_guessed_entity_name_snapshot,
                   correct_entity_id, correct_entity_name_snapshot,
                   submission_mode, kb_version, source_channel
            FROM game_sessions
            WHERE id = ?
            """,
            (game_id,),
        )
        if not row:
            raise GameNotFoundError(f"Game session not found: {game_id}")
        return row

    def _enforce_not_stale_in_tx(
        self,
        db: SQLiteDatabase,
        session_row: tuple[Any, ...],
        now_iso: str,
    ) -> None:
        game_id = str(session_row[0])
        status = str(session_row[1])
        last_activity = str(session_row[3])
        if status == "abandoned":
            raise SessionAbandonedError("Game session has already been abandoned")
        if status != "in_progress":
            return

        now_dt = _parse_utc_iso(now_iso)
        last_dt = _parse_utc_iso(last_activity)
        if now_dt - last_dt > timedelta(minutes=self.inactivity_timeout_minutes):
            db.execute(
                "UPDATE game_guesses SET outcome = 'abandoned', resolved_at = ? "
                "WHERE game_id = ? AND outcome = 'pending'",
                (last_activity, game_id),
            )
            db.execute(
                "UPDATE game_sessions SET status = 'abandoned', ended_at = ? "
                "WHERE id = ? AND status = 'in_progress'",
                (last_activity, game_id),
            )
            raise SessionAbandonedError("Game session expired due to inactivity")

    @staticmethod
    def _load_active_answers(db: SQLiteDatabase, game_id: str) -> list[dict[str, Any]]:
        rows = db.fetchall(
            """
            SELECT id, seq_no, question_id, question_text_snapshot, answer_value,
                   entropy_before, entropy_after, top_prob_after, answered_at
            FROM game_answers
            WHERE game_id = ? AND is_undone = 0
            ORDER BY seq_no ASC, id ASC
            """,
            (game_id,),
        )
        return [
            {
                "id": int(r[0]),
                "seq_no": int(r[1]),
                "question_id": int(r[2]) if r[2] is not None else None,
                "question_text": str(r[3]),
                "answer_value": float(r[4]),
                "entropy_before": float(r[5]) if r[5] is not None else None,
                "entropy_after": float(r[6]) if r[6] is not None else None,
                "top_prob_after": float(r[7]) if r[7] is not None else None,
                "answered_at": str(r[8]),
            }
            for r in rows
        ]

    @staticmethod
    def _load_guesses(db: SQLiteDatabase, game_id: str) -> list[dict[str, Any]]:
        rows = db.fetchall(
            """
            SELECT id, attempt_no, entity_id, entity_name_snapshot, entity_description_snapshot,
                   confidence_score, margin_score, questions_asked_so_far, outcome,
                   guessed_at, resolved_at
            FROM game_guesses
            WHERE game_id = ?
            ORDER BY attempt_no ASC, id ASC
            """,
            (game_id,),
        )
        return [
            {
                "id": int(r[0]),
                "attempt_no": int(r[1]),
                "entity_id": int(r[2]) if r[2] is not None else None,
                "entity_name": str(r[3]),
                "entity_description": str(r[4] or ""),
                "confidence_score": float(r[5]),
                "margin_score": float(r[6]),
                "questions_asked_so_far": int(r[7]),
                "outcome": str(r[8]),
                "guessed_at": str(r[9]),
                "resolved_at": r[10],
            }
            for r in rows
        ]

    @staticmethod
    def _replay_from_records(
        kb: KnowledgeBase,
        active_answers: list[dict[str, Any]],
        guesses: list[dict[str, Any]],
    ) -> dict[str, Any]:
        wrong_by_step: dict[int, list[int]] = {}
        for g in guesses:
            if g["outcome"] == "wrong" and g["entity_id"] is not None:
                step = int(g["questions_asked_so_far"])
                wrong_by_step.setdefault(step, []).append(int(g["entity_id"]))

        events: list[tuple[Any, ...]] = []
        for eid in wrong_by_step.get(0, []):
            events.append(("reject", eid))

        for idx, ans in enumerate(active_answers, start=1):
            if ans["question_id"] is not None and ans["question_id"] in kb.q_index:
                events.append(("answer", ans["question_id"], ans["answer_value"]))
            for eid in wrong_by_step.get(idx, []):
                events.append(("reject", eid))

        max_step = len(active_answers)
        for step, eids in sorted(wrong_by_step.items()):
            if step > max_step:
                for eid in eids:
                    events.append(("reject", eid))

        return SessionEvaluator.evaluate_events(kb, events)

    def _build_state_payload(
        self,
        db: SQLiteDatabase,
        kb: KnowledgeBase,
        session_row: tuple[Any, ...],
    ) -> dict[str, Any]:
        game_id = str(session_row[0])
        status = str(session_row[1])
        active_answers = self._load_active_answers(db, game_id)
        guesses = self._load_guesses(db, game_id)
        eval_state = self._replay_from_records(kb, active_answers, guesses)

        pending_guess = next((g for g in guesses if g["outcome"] == "pending"), None)
        wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
        top_guess = SessionEvaluator.get_top_guess(kb, eval_state["probs"])
        top_conf = float(top_guess[3]) if top_guess else 0.0
        next_q = None
        if status == "in_progress" and pending_guess is None:
            next_q = SessionEvaluator.get_best_next_question(
                kb,
                eval_state["probs"],
                eval_state["asked_questions"],
            )

        submission_row = db.fetchone(
            "SELECT id, submission_type, existing_entity_id, existing_entity_name_snapshot, "
            "proposed_name, proposed_description, distinguishing_question, created_at "
            "FROM failed_guess_submissions WHERE game_id = ?",
            (game_id,),
        )
        submission = (
            {
                "id": int(submission_row[0]),
                "submission_type": str(submission_row[1]),
                "existing_entity_id": int(submission_row[2]) if submission_row[2] is not None else None,
                "existing_entity_name": submission_row[3],
                "proposed_name": submission_row[4],
                "proposed_description": submission_row[5],
                "distinguishing_question": submission_row[6],
                "created_at": str(submission_row[7]),
            }
            if submission_row
            else None
        )

        mode = status
        if status == "in_progress":
            mode = "guess" if pending_guess is not None else "question"

        can_undo = status == "in_progress" and (
            len(active_answers) > 0 or pending_guess is not None or len(wrong_guesses) > 0
        )
        top_candidates = [
            {
                "entity_id": c[0],
                "name": c[1],
                "description": c[2],
                "confidence": round(c[3], 6),
            }
            for c in SessionEvaluator.get_top_candidates(kb, eval_state["probs"], n=5)
        ]

        return {
            "game_id": game_id,
            "status": status,
            "mode": mode,
            "started_at": str(session_row[2]),
            "last_activity_at": str(session_row[3]),
            "ended_at": session_row[4],
            "questions_count": int(session_row[5]),
            "max_questions": self.max_questions,
            "guesses_count": int(session_row[6]),
            "max_guesses": self.max_guesses,
            "wrong_guesses_count": int(session_row[7]),
            "final_guessed_entity_id": session_row[8],
            "final_guessed_entity_name": session_row[9],
            "correct_entity_id": session_row[10],
            "correct_entity_name": session_row[11],
            "submission_mode": str(session_row[12]),
            "kb_version": int(session_row[13]),
            "source_channel": str(session_row[14]),
            "top_confidence": round(top_conf, 6),
            "can_undo": can_undo,
            "current_question": {"id": next_q[0], "text": next_q[1]} if next_q else None,
            "pending_guess": pending_guess,
            "top_candidates": top_candidates if status == "lost" else top_candidates[:3],
            "answers": active_answers,
            "guesses": guesses,
            "wrong_guesses": wrong_guesses,
            "failed_submission": submission,
        }

    def start_session(
        self,
        *,
        source_channel: str = "web",
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        if source_channel not in ("web", "desktop"):
            raise InvalidInputError("source_channel must be 'web' or 'desktop'")
        now = now_iso or utc_now_iso()
        game_id = str(uuid.uuid4())

        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            if not kb.entities or not kb.questions:
                raise SessionStateError("Knowledge base has no entities or questions")

            with db.transaction("IMMEDIATE"):
                db.execute(
                    """
                    INSERT INTO game_sessions (
                        id, status, started_at, last_activity_at, kb_version, source_channel
                    ) VALUES (?, 'in_progress', ?, ?, ?, ?)
                    """,
                    (game_id, now, now, kb.kb_version, source_channel),
                )
                session_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, session_row)

    def get_session_state(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_db() as db:
            finalize_stale_sessions(
                db,
                now_iso=now,
                timeout_minutes=self.inactivity_timeout_minutes,
            )
            kb = self.kb_cache.get(db)
            session_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, session_row)

    def submit_answer(
        self,
        game_id: str,
        question_id: int,
        answer_value: float,
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        val = float(answer_value)
        if val not in ANSWER_VALUES:
            raise InvalidInputError("answer_value must be one of 0, 0.25, 0.5, 0.75, 1")
        now = now_iso or utc_now_iso()

        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            if int(question_id) not in kb.q_index:
                raise InvalidInputError(f"Unknown question_id: {question_id}")

            with db.transaction("IMMEDIATE"):
                session_row = self._fetch_session(db, game_id)
                self._enforce_not_stale_in_tx(db, session_row, now)
                if session_row[1] != "in_progress":
                    raise SessionStateError(f"Cannot answer question while session is '{session_row[1]}'")

                guesses = self._load_guesses(db, game_id)
                if any(g["outcome"] == "pending" for g in guesses):
                    raise SessionStateError("Respond to the current guess before answering more questions")

                active_answers = self._load_active_answers(db, game_id)
                if any(a["question_id"] == int(question_id) for a in active_answers):
                    raise SessionStateError("This question has already been answered in this session")

                eval_before = self._replay_from_records(kb, active_answers, guesses)
                step_result = SessionEvaluator.apply_answer(
                    kb,
                    eval_before["probs"],
                    eval_before["rejected_entities"],
                    int(question_id),
                    val,
                )

                max_seq_row = db.fetchone(
                    "SELECT COALESCE(MAX(seq_no), 0) FROM game_answers WHERE game_id = ?",
                    (game_id,),
                )
                next_seq = int(max_seq_row[0]) + 1
                q_text = kb.questions[kb.q_index[int(question_id)]][1]

                try:
                    db.execute(
                        """
                        INSERT INTO game_answers (
                            game_id, seq_no, question_id, question_text_snapshot,
                            answer_value, is_undone, entropy_before, entropy_after,
                            top_prob_after, answered_at
                        ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                        """,
                        (
                            game_id,
                            next_seq,
                            int(question_id),
                            q_text,
                            val,
                            step_result["entropy_before"],
                            step_result["entropy_after"],
                            step_result["top_prob_after"],
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise SessionStateError("Duplicate active question answer") from exc

                new_q_count = len(active_answers) + 1
                asked = set(eval_before["asked_questions"]) | {int(question_id)}
                answers_map = dict(eval_before["session_answers"])
                answers_map[int(question_id)] = val
                new_probs = step_result["probs"]

                wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                last_wrong_step = int(wrong_guesses[-1]["questions_asked_so_far"]) if wrong_guesses else 0
                cooldown_ok = (not wrong_guesses) or (
                    (new_q_count - last_wrong_step) >= GUESS_COOLDOWN_AFTER_WRONG
                )

                decision = SessionEvaluator.get_guess_decision(kb, new_probs, asked, answers_map)
                next_q = SessionEvaluator.get_best_next_question(kb, new_probs, asked)
                should_guess = (
                    (decision["ready"] and cooldown_ok)
                    or new_q_count >= self.max_questions
                    or next_q is None
                )

                if should_guess:
                    candidates = SessionEvaluator.get_top_candidates(kb, new_probs, n=2)
                    if not candidates:
                        db.execute(
                            """
                            UPDATE game_sessions
                            SET status = 'lost', ended_at = ?, last_activity_at = ?,
                                questions_count = ?
                            WHERE id = ? AND status = 'in_progress'
                            """,
                            (now, now, new_q_count, game_id),
                        )
                    else:
                        top = candidates[0]
                        second_prob = candidates[1][3] if len(candidates) > 1 else 0.0
                        margin = top[3] - second_prob
                        max_att_row = db.fetchone(
                            "SELECT COALESCE(MAX(attempt_no), 0) FROM game_guesses WHERE game_id = ?",
                            (game_id,),
                        )
                        next_attempt = int(max_att_row[0]) + 1
                        db.execute(
                            """
                            INSERT INTO game_guesses (
                                game_id, attempt_no, entity_id, entity_name_snapshot,
                                entity_description_snapshot, confidence_score, margin_score,
                                questions_asked_so_far, outcome, guessed_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                            """,
                            (
                                game_id,
                                next_attempt,
                                top[0],
                                top[1],
                                top[2],
                                top[3],
                                margin,
                                new_q_count,
                                now,
                            ),
                        )
                        cur = db.execute(
                            """
                            UPDATE game_sessions
                            SET questions_count = ?, guesses_count = guesses_count + 1,
                                last_activity_at = ?
                            WHERE id = ? AND status = 'in_progress'
                            """,
                            (new_q_count, now, game_id),
                        )
                        if cur.rowcount != 1:
                            raise SessionStateError("Session state changed concurrently")
                else:
                    cur = db.execute(
                        """
                        UPDATE game_sessions
                        SET questions_count = ?, last_activity_at = ?
                        WHERE id = ? AND status = 'in_progress'
                        """,
                        (new_q_count, now, game_id),
                    )
                    if cur.rowcount != 1:
                        raise SessionStateError("Session state changed concurrently")

                updated_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, updated_row)

    def undo_last_step(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            with db.transaction("IMMEDIATE"):
                session_row = self._fetch_session(db, game_id)
                self._enforce_not_stale_in_tx(db, session_row, now)
                if session_row[1] != "in_progress":
                    raise SessionStateError(f"Cannot undo while session is '{session_row[1]}'")

                active_answers = self._load_active_answers(db, game_id)
                guesses = self._load_guesses(db, game_id)
                pending_guess = next((g for g in guesses if g["outcome"] == "pending"), None)

                q_delta = 0
                g_delta = 0
                w_delta = 0

                if pending_guess is not None:
                    db.execute(
                        "UPDATE game_guesses SET outcome = 'undone', resolved_at = ? WHERE id = ?",
                        (now, pending_guess["id"]),
                    )
                    g_delta -= 1
                    if active_answers and pending_guess["questions_asked_so_far"] == len(active_answers):
                        db.execute(
                            "UPDATE game_answers SET is_undone = 1 WHERE id = ?",
                            (active_answers[-1]["id"],),
                        )
                        q_delta -= 1
                else:
                    wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                    if wrong_guesses and wrong_guesses[-1]["questions_asked_so_far"] == len(active_answers):
                        db.execute(
                            "UPDATE game_guesses SET outcome = 'undone', resolved_at = ? WHERE id = ?",
                            (now, wrong_guesses[-1]["id"]),
                        )
                        g_delta -= 1
                        w_delta -= 1
                    elif active_answers:
                        db.execute(
                            "UPDATE game_answers SET is_undone = 1 WHERE id = ?",
                            (active_answers[-1]["id"],),
                        )
                        q_delta -= 1
                    else:
                        raise SessionStateError("Nothing to undo in this session")

                db.execute(
                    """
                    UPDATE game_sessions
                    SET questions_count = MAX(0, questions_count + ?),
                        guesses_count = MAX(0, guesses_count + ?),
                        wrong_guesses_count = MAX(0, wrong_guesses_count + ?),
                        last_activity_at = ?
                    WHERE id = ? AND status = 'in_progress'
                    """,
                    (q_delta, g_delta, w_delta, now, game_id),
                )
                updated_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, updated_row)

    def respond_to_guess(
        self,
        game_id: str,
        is_correct: bool,
        *,
        end_now_on_wrong: bool = False,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            with db.transaction("IMMEDIATE"):
                session_row = self._fetch_session(db, game_id)
                self._enforce_not_stale_in_tx(db, session_row, now)
                if session_row[1] != "in_progress":
                    raise SessionStateError(f"Cannot respond to guess while session is '{session_row[1]}'")

                guesses = self._load_guesses(db, game_id)
                pending = next((g for g in guesses if g["outcome"] == "pending"), None)
                if pending is None:
                    raise SessionStateError("No pending guess to respond to")

                active_answers = self._load_active_answers(db, game_id)

                if is_correct:
                    db.execute(
                        "UPDATE game_guesses SET outcome = 'correct', resolved_at = ? WHERE id = ?",
                        (now, pending["id"]),
                    )
                    db.execute(
                        """
                        UPDATE game_sessions
                        SET status = 'won', ended_at = ?, last_activity_at = ?,
                            final_guessed_entity_id = ?, final_guessed_entity_name_snapshot = ?,
                            correct_entity_id = ?, correct_entity_name_snapshot = ?,
                            submission_mode = 'confirmed_guess'
                        WHERE id = ? AND status = 'in_progress'
                        """,
                        (
                            now,
                            now,
                            pending["entity_id"],
                            pending["entity_name"],
                            pending["entity_id"],
                            pending["entity_name"],
                            game_id,
                        ),
                    )
                    if pending["entity_id"] is not None:
                        answers_map = {
                            a["question_id"]: a["answer_value"]
                            for a in active_answers
                            if a["question_id"] is not None
                        }
                        proposal_service.propose_weights_from_answers(
                            db,
                            entity_id=pending["entity_id"],
                            answers=answers_map,
                            source="won_session",
                            game_id=game_id,
                            skip_matching_verified=True,
                        )
                else:
                    db.execute(
                        "UPDATE game_guesses SET outcome = 'wrong', resolved_at = ? WHERE id = ?",
                        (now, pending["id"]),
                    )
                    pending["outcome"] = "wrong"
                    pending["resolved_at"] = now
                    new_wrong_count = int(session_row[7]) + 1
                    eval_after = self._replay_from_records(kb, active_answers, guesses)
                    next_q = SessionEvaluator.get_best_next_question(
                        kb,
                        eval_after["probs"],
                        eval_after["asked_questions"],
                    )
                    can_continue = (
                        not end_now_on_wrong
                        and new_wrong_count < self.max_guesses
                        and len(active_answers) < self.max_questions
                        and next_q is not None
                    )
                    if can_continue:
                        db.execute(
                            """
                            UPDATE game_sessions
                            SET wrong_guesses_count = ?, last_activity_at = ?
                            WHERE id = ? AND status = 'in_progress'
                            """,
                            (new_wrong_count, now, game_id),
                        )
                    else:
                        db.execute(
                            """
                            UPDATE game_sessions
                            SET status = 'lost', ended_at = ?, last_activity_at = ?,
                                wrong_guesses_count = ?,
                                final_guessed_entity_id = ?, final_guessed_entity_name_snapshot = ?
                            WHERE id = ? AND status = 'in_progress'
                            """,
                            (
                                now,
                                now,
                                new_wrong_count,
                                pending["entity_id"],
                                pending["entity_name"],
                                game_id,
                            ),
                        )

                updated_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, updated_row)

    def submit_failed_guess(
        self,
        game_id: str,
        *,
        submission_type: str,
        existing_entity_id: int | None = None,
        proposed_name: str | None = None,
        proposed_description: str = "",
        distinguishing_question: str | None = None,
        target_answer: float | None = None,
        wrong_answer: float | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        if submission_type not in ("existing_entity", "new_entity"):
            raise InvalidInputError("submission_type must be 'existing_entity' or 'new_entity'")
        now = now_iso or utc_now_iso()

        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            with db.transaction("IMMEDIATE"):
                session_row = self._fetch_session(db, game_id)
                if session_row[1] == "abandoned":
                    raise SessionAbandonedError("Cannot submit feedback for an abandoned session")
                if session_row[1] != "lost":
                    raise SessionStateError("Failed-guess submission is only allowed after a lost round")

                if db.fetchone("SELECT 1 FROM failed_guess_submissions WHERE game_id = ?", (game_id,)):
                    raise SessionStateError("Feedback has already been submitted for this round")

                guesses = self._load_guesses(db, game_id)
                wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                last_wrong = wrong_guesses[-1] if wrong_guesses else (guesses[-1] if guesses else None)
                last_wrong_id = last_wrong["entity_id"] if last_wrong else None
                last_wrong_name = last_wrong["entity_name"] if last_wrong else None

                active_answers = self._load_active_answers(db, game_id)
                answers_map = {
                    a["question_id"]: a["answer_value"]
                    for a in active_answers
                    if a["question_id"] is not None
                }
                cleaned_dq = " ".join((distinguishing_question or "").strip().split()) or None
                if cleaned_dq is not None:
                    if target_answer is None or wrong_answer is None:
                        raise InvalidInputError(
                            "Both target_answer and wrong_answer are required with a distinguishing question"
                        )
                    for ans in (target_answer, wrong_answer):
                        if float(ans) not in (0.0, 0.25, 0.75, 1.0):
                            raise InvalidInputError("Distinguishing answers must be 0, 0.25, 0.75, or 1")

                if submission_type == "existing_entity":
                    if existing_entity_id is None:
                        raise InvalidInputError("existing_entity_id is required")
                    ent_row = db.fetchone(
                        "SELECT id, name FROM entities WHERE id = ?",
                        (int(existing_entity_id),),
                    )
                    if not ent_row:
                        raise InvalidInputError(f"Selected entity does not exist: {existing_entity_id}")
                    e_id, e_name = int(ent_row[0]), str(ent_row[1])

                    cur = db.execute(
                        """
                        INSERT INTO failed_guess_submissions (
                            game_id, submission_type, existing_entity_id, existing_entity_name_snapshot,
                            distinguishing_question, distinguishing_answer_for_target,
                            distinguishing_answer_for_wrong, last_wrong_entity_id,
                            last_wrong_entity_name_snapshot, created_at
                        ) VALUES (?, 'existing_entity', ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            game_id,
                            e_id,
                            e_name,
                            cleaned_dq,
                            float(target_answer) if cleaned_dq else None,
                            float(wrong_answer) if cleaned_dq else None,
                            last_wrong_id,
                            last_wrong_name,
                            now,
                        ),
                    )
                    sub_id = int(cur.lastrowid)
                    db.execute(
                        """
                        UPDATE game_sessions
                        SET correct_entity_id = ?, correct_entity_name_snapshot = ?,
                            submission_mode = 'selected_existing'
                        WHERE id = ?
                        """,
                        (e_id, e_name, game_id),
                    )
                    proposal_service.propose_weights_from_answers(
                        db,
                        entity_id=e_id,
                        answers=answers_map,
                        source="failed_existing_session",
                        game_id=game_id,
                        submission_id=sub_id,
                        skip_matching_verified=True,
                    )
                    if cleaned_dq:
                        proposal_service.create_question_proposal(
                            db,
                            question_text=cleaned_dq,
                            target_entity_id=e_id,
                            wrong_entity_id=last_wrong_id,
                            target_answer=float(target_answer),
                            wrong_answer=float(wrong_answer),
                            game_id=game_id,
                            submission_id=sub_id,
                            source="distinguishing_question",
                        )
                else:
                    cleaned_name = " ".join((proposed_name or "").strip().split())
                    if not cleaned_name:
                        raise InvalidInputError("proposed_name is required for a new entity")
                    cleaned_desc = " ".join((proposed_description or "").strip().split())
                    norm_name = proposal_service.normalize_text(cleaned_name)

                    cur = db.execute(
                        """
                        INSERT INTO failed_guess_submissions (
                            game_id, submission_type, proposed_name, proposed_normalized_name,
                            proposed_description, distinguishing_question,
                            distinguishing_answer_for_target, distinguishing_answer_for_wrong,
                            last_wrong_entity_id, last_wrong_entity_name_snapshot, created_at
                        ) VALUES (?, 'new_entity', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            game_id,
                            cleaned_name,
                            norm_name,
                            cleaned_desc,
                            cleaned_dq,
                            float(target_answer) if cleaned_dq else None,
                            float(wrong_answer) if cleaned_dq else None,
                            last_wrong_id,
                            last_wrong_name,
                            now,
                        ),
                    )
                    sub_id = int(cur.lastrowid)
                    try:
                        ep_res = proposal_service.create_entity_proposal(
                            db,
                            name=cleaned_name,
                            description=cleaned_desc,
                            answers=answers_map,
                            game_id=game_id,
                            submission_id=sub_id,
                            source="new_entity_session",
                        )
                    except ValueError as exc:
                        raise InvalidInputError(str(exc)) from exc

                    db.execute(
                        """
                        UPDATE game_sessions
                        SET correct_entity_id = NULL, correct_entity_name_snapshot = ?,
                            submission_mode = 'suggested_new'
                        WHERE id = ?
                        """,
                        (cleaned_name, game_id),
                    )
                    if cleaned_dq:
                        proposal_service.create_question_proposal(
                            db,
                            question_text=cleaned_dq,
                            target_entity_proposal_id=ep_res["entity_proposal_id"],
                            wrong_entity_id=last_wrong_id,
                            target_answer=float(target_answer),
                            wrong_answer=float(wrong_answer),
                            game_id=game_id,
                            submission_id=sub_id,
                            source="distinguishing_question",
                        )

                updated_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, updated_row)

    def abandon_session(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_db() as db:
            kb = self.kb_cache.get(db)
            with db.transaction("IMMEDIATE"):
                session_row = self._fetch_session(db, game_id)
                if session_row[1] == "in_progress":
                    db.execute(
                        "UPDATE game_guesses SET outcome = 'abandoned', resolved_at = ? "
                        "WHERE game_id = ? AND outcome = 'pending'",
                        (now, game_id),
                    )
                    db.execute(
                        "UPDATE game_sessions SET status = 'abandoned', ended_at = ?, last_activity_at = ? "
                        "WHERE id = ? AND status = 'in_progress'",
                        (now, now, game_id),
                    )
                updated_row = self._fetch_session(db, game_id)
            return self._build_state_payload(db, kb, updated_row)

    def search_verified_entities(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        cleaned = (query or "").strip()
        capped_limit = max(1, min(int(limit), 100))
        with self._open_db() as db:
            if not cleaned:
                rows = db.fetchall(
                    "SELECT id, name, COALESCE(description, '') FROM entities ORDER BY name ASC LIMIT ?",
                    (capped_limit,),
                )
            else:
                pattern = f"%{cleaned}%"
                rows = db.fetchall(
                    """
                    SELECT id, name, COALESCE(description, '')
                    FROM entities
                    WHERE name LIKE ? OR COALESCE(description, '') LIKE ?
                    ORDER BY CASE WHEN lower(name) LIKE lower(?) THEN 0 ELSE 1 END, name ASC
                    LIMIT ?
                    """,
                    (pattern, pattern, f"{cleaned}%", capped_limit),
                )
            return [
                {"id": int(r[0]), "name": str(r[1]), "description": str(r[2])}
                for r in rows
            ]

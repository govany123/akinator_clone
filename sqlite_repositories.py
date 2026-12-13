"""SQLite repository implementations and SQLiteUnitOfWork backed strictly by SqlClient."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator

from db import DEFAULT_DB_PATH, SQLiteDatabase, SQLiteSqlClient, SqlClient, utc_now_iso
from repositories import KnowledgeBaseSnapshotData, UNSET


def _normalize_text(text: str) -> str:
    return " ".join((text or "").strip().split()).lower()


def _has_table(client: SqlClient, table_name: str) -> bool:
    return (
        client.fetchone(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        is not None
    )


def _table_columns(client: SqlClient, table_name: str) -> set[str]:
    return {str(row[1]) for row in client.fetchall(f"PRAGMA table_info({table_name})")}


class SQLiteKnowledgeBaseRepository:
    """Read-only SQLite implementation of KnowledgeBaseRepository."""

    def __init__(self, client: SqlClient):
        self._client = client

    def get_kb_version(self) -> int:
        if not _has_table(self._client, "kb_meta"):
            return 1
        row = self._client.fetchone("SELECT version FROM kb_meta WHERE id = 1")
        return int(row[0]) if row is not None else 1

    def fetch_snapshot_data(self, *, load_known_only: bool = True) -> KnowledgeBaseSnapshotData:
        entities = tuple(
            (int(r[0]), str(r[1]), "" if r[2] is None else str(r[2]))
            for r in self._client.fetchall("SELECT id, name, description FROM entities ORDER BY id")
        )
        questions = tuple(
            (int(r[0]), str(r[1]))
            for r in self._client.fetchall("SELECT id, text FROM questions ORDER BY id")
        )
        kb_version = self.get_kb_version()
        has_state = "state" in _table_columns(self._client, "weights")

        known_weights: list[tuple[int, int, float]] = []
        if load_known_only:
            if has_state:
                rows = self._client.fetchall(
                    "SELECT entity_id, question_id, weight FROM weights "
                    "WHERE state = 'known' AND weight IS NOT NULL AND weight != 0.5 "
                    "ORDER BY entity_id, question_id"
                )
            else:
                rows = self._client.fetchall(
                    "SELECT entity_id, question_id, weight FROM weights "
                    "WHERE weight IS NOT NULL AND weight != 0.5 "
                    "ORDER BY entity_id, question_id"
                )
            for entity_id, question_id, weight in rows:
                known_weights.append((int(entity_id), int(question_id), float(weight)))
        else:
            if has_state:
                rows = self._client.fetchall(
                    "SELECT entity_id, question_id, weight, state FROM weights "
                    "ORDER BY entity_id, question_id"
                )
                for entity_id, question_id, weight, state in rows:
                    if state == "known" and weight is not None and float(weight) != 0.5:
                        known_weights.append((int(entity_id), int(question_id), float(weight)))
            else:
                rows = self._client.fetchall(
                    "SELECT entity_id, question_id, weight FROM weights ORDER BY entity_id, question_id"
                )
                for entity_id, question_id, weight in rows:
                    if weight is not None and float(weight) != 0.5:
                        known_weights.append((int(entity_id), int(question_id), float(weight)))

        return KnowledgeBaseSnapshotData(
            entities=entities,
            questions=questions,
            known_weights=tuple(known_weights),
            kb_version=kb_version,
        )

    def get_entity(self, entity_id: int) -> dict[str, Any] | None:
        row = self._client.fetchone(
            "SELECT id, name, COALESCE(description, '') FROM entities WHERE id = ?",
            (int(entity_id),),
        )
        if not row:
            return None
        return {"id": int(row[0]), "name": str(row[1]), "description": str(row[2])}

    def find_entity_by_name(self, normalized_name: str) -> dict[str, Any] | None:
        norm = _normalize_text(normalized_name)
        row = self._client.fetchone(
            "SELECT id, name, COALESCE(description, '') FROM entities WHERE lower(trim(name)) = ?",
            (norm,),
        )
        if row:
            return {"id": int(row[0]), "name": str(row[1]), "description": str(row[2])}
        for eid, ename, edesc in self._client.fetchall(
            "SELECT id, name, COALESCE(description, '') FROM entities"
        ):
            if _normalize_text(str(ename)) == norm:
                return {"id": int(eid), "name": str(ename), "description": str(edesc)}
        return None

    def get_question(self, question_id: int) -> dict[str, Any] | None:
        row = self._client.fetchone("SELECT id, text FROM questions WHERE id = ?", (int(question_id),))
        if not row:
            return None
        return {"id": int(row[0]), "text": str(row[1])}

    def find_question_by_text(self, normalized_text: str) -> dict[str, Any] | None:
        norm = _normalize_text(normalized_text)
        row = self._client.fetchone(
            "SELECT id, text FROM questions WHERE lower(trim(text)) = ?",
            (norm,),
        )
        if row:
            return {"id": int(row[0]), "text": str(row[1])}
        for qid, qtext in self._client.fetchall("SELECT id, text FROM questions"):
            if _normalize_text(str(qtext)) == norm:
                return {"id": int(qid), "text": str(qtext)}
        return None

    def get_weight(self, entity_id: int, question_id: int) -> dict[str, Any] | None:
        row = self._client.fetchone(
            "SELECT weight, count, state FROM weights WHERE entity_id = ? AND question_id = ?",
            (int(entity_id), int(question_id)),
        )
        if not row:
            return None
        return {
            "weight": float(row[0]) if row[0] is not None else None,
            "count": int(row[1]) if row[1] is not None else 0,
            "state": str(row[2]),
        }

    def search_entities(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        cleaned = (query or "").strip()
        capped = max(1, min(int(limit), 100))
        if not cleaned:
            rows = self._client.fetchall(
                "SELECT id, name, COALESCE(description, '') FROM entities ORDER BY name ASC LIMIT ?",
                (capped,),
            )
        else:
            pattern = f"%{cleaned}%"
            rows = self._client.fetchall(
                """
                SELECT id, name, COALESCE(description, '')
                FROM entities
                WHERE name LIKE ? OR COALESCE(description, '') LIKE ?
                ORDER BY CASE WHEN lower(name) LIKE lower(?) THEN 0 ELSE 1 END, name ASC
                LIMIT ?
                """,
                (pattern, pattern, f"{cleaned}%", capped),
            )
        return [{"id": int(r[0]), "name": str(r[1]), "description": str(r[2])} for r in rows]

    def list_entity_weights(self, entity_id: int) -> list[dict[str, Any]]:
        has_state = "state" in _table_columns(self._client, "weights")
        if has_state:
            rows = self._client.fetchall(
                "SELECT question_id, weight, count, COALESCE(state, 'unknown') "
                "FROM weights WHERE entity_id = ? ORDER BY question_id ASC",
                (int(entity_id),),
            )
            return [
                {
                    "question_id": int(r[0]),
                    "weight": float(r[1]) if r[1] is not None else None,
                    "count": int(r[2]) if r[2] is not None else 0,
                    "state": str(r[3]),
                }
                for r in rows
            ]
        rows = self._client.fetchall(
            "SELECT question_id, weight, count FROM weights WHERE entity_id = ? ORDER BY question_id ASC",
            (int(entity_id),),
        )
        return [
            {
                "question_id": int(r[0]),
                "weight": float(r[1]) if r[1] is not None else None,
                "count": int(r[2]) if r[2] is not None else 0,
                "state": "known" if (r[1] is not None and float(r[1]) != 0.5) else "unknown",
            }
            for r in rows
        ]

    def get_weight_state_counts(self) -> dict[str, int]:
        has_state = "state" in _table_columns(self._client, "weights")
        if not has_state:
            row = self._client.fetchone("SELECT COUNT(*) FROM weights")
            return {"known": int(row[0]) if row is not None else 0}
        rows = self._client.fetchall(
            "SELECT COALESCE(state, 'NULL'), COUNT(*) FROM weights GROUP BY state"
        )
        return {str(r[0]): int(r[1]) for r in rows}


class SQLiteGameSessionRepository:
    """SQLite implementation of GameSessionRepository using SqlClient."""

    def __init__(self, client: SqlClient):
        self._client = client

    def create_session(
        self,
        game_id: str,
        *,
        started_at: str,
        kb_version: int,
        source_channel: str,
    ) -> None:
        self._client.run(
            """
            INSERT INTO game_sessions (
                id, status, started_at, last_activity_at, kb_version, source_channel
            ) VALUES (?, 'in_progress', ?, ?, ?, ?)
            """,
            (game_id, started_at, started_at, int(kb_version), source_channel),
        )

    def get_session_bundle(self, game_id: str) -> dict[str, Any] | None:
        srow = self._client.fetchone(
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
        if not srow:
            return None

        session = {
            "id": str(srow[0]),
            "status": str(srow[1]),
            "started_at": str(srow[2]),
            "last_activity_at": str(srow[3]),
            "ended_at": srow[4],
            "questions_count": int(srow[5]),
            "guesses_count": int(srow[6]),
            "wrong_guesses_count": int(srow[7]),
            "final_guessed_entity_id": int(srow[8]) if srow[8] is not None else None,
            "final_guessed_entity_name_snapshot": srow[9],
            "correct_entity_id": int(srow[10]) if srow[10] is not None else None,
            "correct_entity_name_snapshot": srow[11],
            "submission_mode": str(srow[12]),
            "kb_version": int(srow[13]),
            "source_channel": str(srow[14]),
        }

        arows = self._client.fetchall(
            """
            SELECT id, seq_no, question_id, question_text_snapshot, answer_value,
                   entropy_before, entropy_after, top_prob_after, answered_at
            FROM game_answers
            WHERE game_id = ? AND is_undone = 0
            ORDER BY seq_no ASC, id ASC
            """,
            (game_id,),
        )
        active_answers = [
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
            for r in arows
        ]

        grows = self._client.fetchall(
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
        guesses = [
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
            for r in grows
        ]

        sub_row = self._client.fetchone(
            """
            SELECT id, submission_type, existing_entity_id, existing_entity_name_snapshot,
                   proposed_name, proposed_description, distinguishing_question, created_at
            FROM failed_guess_submissions
            WHERE game_id = ?
            """,
            (game_id,),
        )
        failed_submission = (
            {
                "id": int(sub_row[0]),
                "submission_type": str(sub_row[1]),
                "existing_entity_id": int(sub_row[2]) if sub_row[2] is not None else None,
                "existing_entity_name": sub_row[3],
                "proposed_name": sub_row[4],
                "proposed_description": sub_row[5],
                "distinguishing_question": sub_row[6],
                "created_at": str(sub_row[7]),
            }
            if sub_row
            else None
        )

        return {
            "session": session,
            "active_answers": active_answers,
            "guesses": guesses,
            "failed_submission": failed_submission,
        }

    def record_answer(
        self,
        game_id: str,
        *,
        question_id: int,
        question_text_snapshot: str,
        answer_value: float,
        entropy_before: float | None,
        entropy_after: float | None,
        top_prob_after: float | None,
        answered_at: str,
    ) -> int:
        max_row = self._client.fetchone(
            "SELECT COALESCE(MAX(seq_no), 0) FROM game_answers WHERE game_id = ?",
            (game_id,),
        )
        next_seq = int(max_row[0]) + 1
        res = self._client.run(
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
                question_text_snapshot,
                float(answer_value),
                entropy_before,
                entropy_after,
                top_prob_after,
                answered_at,
            ),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def record_guess(
        self,
        game_id: str,
        *,
        entity_id: int,
        entity_name_snapshot: str,
        entity_description_snapshot: str,
        confidence_score: float,
        margin_score: float,
        questions_asked_so_far: int,
        guessed_at: str,
    ) -> int:
        max_row = self._client.fetchone(
            "SELECT COALESCE(MAX(attempt_no), 0) FROM game_guesses WHERE game_id = ?",
            (game_id,),
        )
        next_attempt = int(max_row[0]) + 1
        res = self._client.run(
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
                int(entity_id),
                entity_name_snapshot,
                entity_description_snapshot,
                float(confidence_score),
                float(margin_score),
                int(questions_asked_so_far),
                guessed_at,
            ),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def resolve_guess(self, guess_id: int, *, outcome: str, resolved_at: str) -> None:
        self._client.run(
            "UPDATE game_guesses SET outcome = ?, resolved_at = ? WHERE id = ?",
            (outcome, resolved_at, int(guess_id)),
        )

    def apply_undo(
        self,
        game_id: str,
        *,
        answer_id_to_undo: int | None,
        guess_id_to_undo: int | None,
        q_delta: int,
        g_delta: int,
        w_delta: int,
        now_iso: str,
    ) -> None:
        if guess_id_to_undo is not None:
            self._client.run(
                "UPDATE game_guesses SET outcome = 'undone', resolved_at = ? WHERE id = ?",
                (now_iso, int(guess_id_to_undo)),
            )
        if answer_id_to_undo is not None:
            self._client.run(
                "UPDATE game_answers SET is_undone = 1 WHERE id = ?",
                (int(answer_id_to_undo),),
            )
        self._client.run(
            """
            UPDATE game_sessions
            SET questions_count = MAX(0, questions_count + ?),
                guesses_count = MAX(0, guesses_count + ?),
                wrong_guesses_count = MAX(0, wrong_guesses_count + ?),
                last_activity_at = ?
            WHERE id = ? AND status = 'in_progress'
            """,
            (int(q_delta), int(g_delta), int(w_delta), now_iso, game_id),
        )

    def update_session(
        self,
        game_id: str,
        *,
        status: str | None = None,
        ended_at: Any = UNSET,
        last_activity_at: str | None = None,
        questions_count: int | None = None,
        guesses_delta: int = 0,
        wrong_guesses_count: int | None = None,
        final_guessed_entity_id: Any = UNSET,
        final_guessed_entity_name: Any = UNSET,
        correct_entity_id: Any = UNSET,
        correct_entity_name: Any = UNSET,
        submission_mode: str | None = None,
        require_in_progress: bool = False,
    ) -> bool:
        sets: list[str] = []
        params: list[Any] = []

        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if ended_at is not UNSET:
            sets.append("ended_at = ?")
            params.append(ended_at)
        if last_activity_at is not None:
            sets.append("last_activity_at = ?")
            params.append(last_activity_at)
        if questions_count is not None:
            sets.append("questions_count = ?")
            params.append(int(questions_count))
        if guesses_delta != 0:
            sets.append("guesses_count = guesses_count + ?")
            params.append(int(guesses_delta))
        if wrong_guesses_count is not None:
            sets.append("wrong_guesses_count = ?")
            params.append(int(wrong_guesses_count))
        if final_guessed_entity_id is not UNSET:
            sets.append("final_guessed_entity_id = ?")
            params.append(final_guessed_entity_id)
        if final_guessed_entity_name is not UNSET:
            sets.append("final_guessed_entity_name_snapshot = ?")
            params.append(final_guessed_entity_name)
        if correct_entity_id is not UNSET:
            sets.append("correct_entity_id = ?")
            params.append(correct_entity_id)
        if correct_entity_name is not UNSET:
            sets.append("correct_entity_name_snapshot = ?")
            params.append(correct_entity_name)
        if submission_mode is not None:
            sets.append("submission_mode = ?")
            params.append(submission_mode)

        if not sets:
            return True

        where = "WHERE id = ? AND status = 'in_progress'" if require_in_progress else "WHERE id = ?"
        params.append(game_id)
        res = self._client.run(f"UPDATE game_sessions SET {', '.join(sets)} {where}", tuple(params))
        return res.rowcount == 1

    def abandon_session(
        self,
        game_id: str,
        *,
        ended_at: str,
        last_activity_at: str | None = None,
    ) -> bool:
        self._client.run(
            "UPDATE game_guesses SET outcome = 'abandoned', resolved_at = ? "
            "WHERE game_id = ? AND outcome = 'pending'",
            (ended_at, game_id),
        )
        if last_activity_at is not None:
            res = self._client.run(
                "UPDATE game_sessions SET status = 'abandoned', ended_at = ?, last_activity_at = ? "
                "WHERE id = ? AND status = 'in_progress'",
                (ended_at, last_activity_at, game_id),
            )
        else:
            res = self._client.run(
                "UPDATE game_sessions SET status = 'abandoned', ended_at = ? "
                "WHERE id = ? AND status = 'in_progress'",
                (ended_at, game_id),
            )
        return res.rowcount == 1

    def finalize_stale_sessions(self, *, cutoff_iso: str) -> int:
        stale_rows = self._client.fetchall(
            "SELECT id, last_activity_at FROM game_sessions "
            "WHERE status = 'in_progress' AND last_activity_at < ?",
            (cutoff_iso,),
        )
        for game_id, last_activity in stale_rows:
            self.abandon_session(str(game_id), ended_at=str(last_activity))
        return len(stale_rows)

    def record_failed_submission(self, game_id: str, *, payload: dict[str, Any]) -> int:
        res = self._client.run(
            """
            INSERT INTO failed_guess_submissions (
                game_id, submission_type, existing_entity_id, existing_entity_name_snapshot,
                proposed_name, proposed_normalized_name, proposed_description,
                distinguishing_question, distinguishing_answer_for_target,
                distinguishing_answer_for_wrong, last_wrong_entity_id,
                last_wrong_entity_name_snapshot, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                game_id,
                payload["submission_type"],
                payload.get("existing_entity_id"),
                payload.get("existing_entity_name_snapshot"),
                payload.get("proposed_name"),
                payload.get("proposed_normalized_name"),
                payload.get("proposed_description"),
                payload.get("distinguishing_question"),
                payload.get("distinguishing_answer_for_target"),
                payload.get("distinguishing_answer_for_wrong"),
                payload.get("last_wrong_entity_id"),
                payload.get("last_wrong_entity_name_snapshot"),
                payload["created_at"],
            ),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)


class SQLiteProposalRepository:
    """SQLite implementation of Layer-2 ProposalRepository (zero Layer-3 writes)."""

    def __init__(self, client: SqlClient):
        self._client = client

    def _proposal_exists_for_context(
        self,
        *,
        entity_id: int | None,
        entity_proposal_id: int | None,
        question_id: int | None,
        question_proposal_id: int | None,
        proposed_weight: float,
        game_id: str | None,
        session_id: str | None,
    ) -> bool:
        clauses = ["proposed_weight = ?"]
        params: list[Any] = [float(proposed_weight)]

        if entity_id is not None:
            clauses.append("entity_id = ?")
            params.append(int(entity_id))
        else:
            clauses.append("entity_proposal_id = ?")
            params.append(int(entity_proposal_id))  # type: ignore[arg-type]

        if question_id is not None:
            clauses.append("question_id = ?")
            params.append(int(question_id))
        else:
            clauses.append("question_proposal_id = ?")
            params.append(int(question_proposal_id))  # type: ignore[arg-type]

        if game_id is not None:
            clauses.append("game_id = ?")
            params.append(game_id)
        elif session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        else:
            return False

        row = self._client.fetchone(
            f"SELECT 1 FROM knowledge_proposals WHERE {' AND '.join(clauses)} LIMIT 1",
            tuple(params),
        )
        return row is not None

    def insert_weight_proposal_if_new(
        self,
        *,
        entity_id: int | None,
        entity_proposal_id: int | None,
        entity_name_snapshot: str,
        question_id: int | None,
        question_proposal_id: int | None,
        question_text_snapshot: str,
        proposed_weight: float,
        source: str,
        game_id: str | None,
        session_id: str | None,
        submission_id: int | None,
        created_at: str,
    ) -> bool:
        if self._proposal_exists_for_context(
            entity_id=entity_id,
            entity_proposal_id=entity_proposal_id,
            question_id=question_id,
            question_proposal_id=question_proposal_id,
            proposed_weight=proposed_weight,
            game_id=game_id,
            session_id=session_id,
        ):
            return False

        self._client.run(
            """
            INSERT INTO knowledge_proposals (
                entity_id, entity_proposal_id, entity_name_snapshot,
                question_id, question_proposal_id, question_text_snapshot,
                proposed_weight, status, source, session_id, game_id, submission_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                entity_id,
                entity_proposal_id,
                entity_name_snapshot,
                question_id,
                question_proposal_id,
                question_text_snapshot,
                float(proposed_weight),
                source,
                session_id,
                game_id,
                submission_id,
                created_at,
            ),
        )
        return True

    def create_entity_proposal(
        self,
        *,
        name: str,
        normalized_name: str,
        description: str,
        first_game_id: str | None,
        submission_id: int | None,
        created_at: str,
    ) -> int:
        res = self._client.run(
            """
            INSERT INTO entity_proposals (
                name, normalized_name, description, status, first_game_id, submission_id, created_at
            ) VALUES (?, ?, ?, 'pending', ?, ?, ?)
            """,
            (name, normalized_name, description, first_game_id, submission_id, created_at),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def get_entity_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        row = self._client.fetchone(
            "SELECT id, name, normalized_name, description, status, approved_entity_id, "
            "first_game_id, submission_id, reviewer_note, created_at, reviewed_at "
            "FROM entity_proposals WHERE id = ?",
            (int(proposal_id),),
        )
        if not row:
            return None
        return {
            "id": int(row[0]),
            "name": str(row[1]),
            "normalized_name": str(row[2]),
            "description": str(row[3] or ""),
            "status": str(row[4]),
            "approved_entity_id": int(row[5]) if row[5] is not None else None,
            "first_game_id": str(row[6]) if row[6] is not None else None,
            "submission_id": int(row[7]) if row[7] is not None else None,
            "reviewer_note": row[8],
            "created_at": str(row[9]),
            "reviewed_at": row[10],
        }

    def list_entity_proposals(self, *, status: str | None = "pending") -> list[dict[str, Any]]:
        where = "WHERE ep.status = ?" if status is not None else ""
        params: tuple[Any, ...] = (status,) if status is not None else ()
        rows = self._client.fetchall(
            f"""
            SELECT ep.id, ep.name, ep.normalized_name, ep.description, ep.status,
                   ep.approved_entity_id, ep.first_game_id, ep.submission_id,
                   ep.reviewer_note, ep.created_at, ep.reviewed_at,
                   (SELECT COUNT(*) FROM entity_proposals ep2
                    WHERE ep2.normalized_name = ep.normalized_name) AS occurrence_count
            FROM entity_proposals ep
            {where}
            ORDER BY occurrence_count DESC, ep.id ASC
            """,
            params,
        )
        return [
            {
                "id": int(r[0]),
                "name": str(r[1]),
                "normalized_name": str(r[2]),
                "description": str(r[3] or ""),
                "status": str(r[4]),
                "approved_entity_id": int(r[5]) if r[5] is not None else None,
                "first_game_id": str(r[6]) if r[6] is not None else None,
                "submission_id": int(r[7]) if r[7] is not None else None,
                "reviewer_note": r[8],
                "created_at": str(r[9]),
                "reviewed_at": r[10],
                "occurrence_count": int(r[11]),
            }
            for r in rows
        ]

    def create_question_proposal(
        self,
        *,
        text: str,
        normalized_text: str,
        first_game_id: str | None,
        submission_id: int | None,
        created_at: str,
    ) -> int:
        res = self._client.run(
            """
            INSERT INTO question_proposals (
                text, normalized_text, status, first_game_id, submission_id, created_at
            ) VALUES (?, ?, 'pending', ?, ?, ?)
            """,
            (text, normalized_text, first_game_id, submission_id, created_at),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def get_question_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        row = self._client.fetchone(
            "SELECT id, text, normalized_text, status, approved_question_id, "
            "first_game_id, submission_id, reviewer_note, created_at, reviewed_at "
            "FROM question_proposals WHERE id = ?",
            (int(proposal_id),),
        )
        if not row:
            return None
        return {
            "id": int(row[0]),
            "text": str(row[1]),
            "normalized_text": str(row[2]),
            "status": str(row[3]),
            "approved_question_id": int(row[4]) if row[4] is not None else None,
            "first_game_id": str(row[5]) if row[5] is not None else None,
            "submission_id": int(row[6]) if row[6] is not None else None,
            "reviewer_note": row[7],
            "created_at": str(row[8]),
            "reviewed_at": row[9],
        }

    def list_question_proposals(self, *, status: str | None = "pending") -> list[dict[str, Any]]:
        where = "WHERE qp.status = ?" if status is not None else ""
        params: tuple[Any, ...] = (status,) if status is not None else ()
        rows = self._client.fetchall(
            f"""
            SELECT qp.id, qp.text, qp.normalized_text, qp.status,
                   qp.approved_question_id, qp.first_game_id, qp.submission_id,
                   qp.reviewer_note, qp.created_at, qp.reviewed_at,
                   (SELECT COUNT(*) FROM question_proposals qp2
                    WHERE qp2.normalized_text = qp.normalized_text) AS occurrence_count
            FROM question_proposals qp
            {where}
            ORDER BY occurrence_count DESC, qp.id ASC
            """,
            params,
        )
        return [
            {
                "id": int(r[0]),
                "text": str(r[1]),
                "normalized_text": str(r[2]),
                "status": str(r[3]),
                "approved_question_id": int(r[4]) if r[4] is not None else None,
                "first_game_id": str(r[5]) if r[5] is not None else None,
                "submission_id": int(r[6]) if r[6] is not None else None,
                "reviewer_note": r[7],
                "created_at": str(r[8]),
                "reviewed_at": r[9],
                "occurrence_count": int(r[10]),
            }
            for r in rows
        ]


class SQLiteReviewAuditRepository:
    """SQLite implementation of ReviewAuditRepository supporting V2 and V3 schemas."""

    def __init__(self, client: SqlClient):
        self._client = client

    def _has_v3_proposal_columns(self) -> bool:
        cols = _table_columns(self._client, "knowledge_proposals")
        return "entity_proposal_id" in cols and "question_proposal_id" in cols

    def list_pending_weight_proposals(self, *, include_descriptions: bool = False) -> list[dict[str, Any]]:
        if self._has_v3_proposal_columns():
            rows = self._client.fetchall(
                """
                SELECT p.id,
                       COALESCE(e.name, ep.name, p.entity_name_snapshot, ''),
                       COALESCE(e.description, ep.description, ''),
                       COALESCE(q.text, qp.text, p.question_text_snapshot, ''),
                       p.proposed_weight, p.source, p.created_at,
                       p.ai_verdict, p.ai_confidence, p.evidence
                FROM knowledge_proposals p
                LEFT JOIN entities e ON e.id = p.entity_id
                LEFT JOIN entity_proposals ep ON ep.id = p.entity_proposal_id
                LEFT JOIN questions q ON q.id = p.question_id
                LEFT JOIN question_proposals qp ON qp.id = p.question_proposal_id
                WHERE p.status = 'pending'
                ORDER BY p.id
                """
            )
        else:
            rows = self._client.fetchall(
                """
                SELECT p.id, e.name, COALESCE(e.description, ''), q.text,
                       p.proposed_weight, p.source, p.created_at,
                       p.ai_verdict, p.ai_confidence, p.evidence
                FROM knowledge_proposals p
                JOIN entities e ON e.id = p.entity_id
                JOIN questions q ON q.id = p.question_id
                WHERE p.status = 'pending'
                ORDER BY p.id
                """
            )
        items: list[dict[str, Any]] = []
        for r in rows:
            item = {
                "id": int(r[0]),
                "entity_name": str(r[1]),
                "question_text": str(r[3]),
                "proposed_weight": float(r[4]),
                "source": str(r[5]),
                "created_at": str(r[6]),
                "ai_verdict": r[7],
                "ai_confidence": r[8],
                "evidence": r[9],
            }
            if include_descriptions:
                item["entity_description"] = str(r[2])
            items.append(item)
        return items

    def get_weight_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        if self._has_v3_proposal_columns():
            row = self._client.fetchone(
                """
                SELECT entity_id, question_id, proposed_weight, status, ai_verdict,
                       entity_name_snapshot, question_text_snapshot
                FROM knowledge_proposals WHERE id = ?
                """,
                (int(proposal_id),),
            )
            if not row:
                return None
            return {
                "id": int(proposal_id),
                "entity_id": int(row[0]) if row[0] is not None else None,
                "question_id": int(row[1]) if row[1] is not None else None,
                "proposed_weight": float(row[2]),
                "status": str(row[3]),
                "ai_verdict": row[4],
                "entity_name_snapshot": str(row[5] or ""),
                "question_text_snapshot": str(row[6] or ""),
            }
        row = self._client.fetchone(
            """
            SELECT entity_id, question_id, proposed_weight, status, ai_verdict
            FROM knowledge_proposals WHERE id = ?
            """,
            (int(proposal_id),),
        )
        if not row:
            return None
        return {
            "id": int(proposal_id),
            "entity_id": int(row[0]) if row[0] is not None else None,
            "question_id": int(row[1]) if row[1] is not None else None,
            "proposed_weight": float(row[2]),
            "status": str(row[3]),
            "ai_verdict": row[4],
            "entity_name_snapshot": str(row[0]),
            "question_text_snapshot": str(row[1]),
        }

    def update_weight_proposal_ai_review(
        self,
        proposal_id: int,
        *,
        verdict: str,
        confidence: str,
        evidence_json: str,
    ) -> bool:
        res = self._client.run(
            """
            UPDATE knowledge_proposals
            SET ai_verdict = ?, ai_confidence = ?, evidence = ?
            WHERE id = ? AND status = 'pending'
            """,
            (verdict, confidence, evidence_json, int(proposal_id)),
        )
        return res.rowcount > 0

    def update_weight_proposal_status(
        self,
        proposal_id: int,
        *,
        status: str,
        reviewer_note: str,
        reviewed_at: str | None,
    ) -> None:
        self._client.run(
            "UPDATE knowledge_proposals SET status = ?, reviewer_note = ?, reviewed_at = ? WHERE id = ?",
            (status, reviewer_note, reviewed_at, int(proposal_id)),
        )

    def upsert_verified_weight(
        self,
        entity_id: int,
        question_id: int,
        *,
        weight: float,
        count: int,
        state: str,
    ) -> None:
        self._client.run(
            """
            INSERT INTO weights(entity_id, question_id, weight, count, state)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(entity_id, question_id) DO UPDATE SET
                weight = excluded.weight, count = excluded.count, state = excluded.state
            """,
            (int(entity_id), int(question_id), float(weight), int(count), state),
        )

    def delete_verified_weight(self, entity_id: int, question_id: int) -> None:
        self._client.run(
            "DELETE FROM weights WHERE entity_id = ? AND question_id = ?",
            (int(entity_id), int(question_id)),
        )

    def insert_verified_entity(self, name: str, description: str) -> int:
        res = self._client.run(
            "INSERT INTO entities(name, description) VALUES (?, ?)",
            (name, description),
        )
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def resolve_entity_proposal(
        self,
        proposal_id: int,
        *,
        status: str,
        approved_entity_id: int | None,
        entity_name_snapshot: str,
        reviewer_note: str,
        reviewed_at: str,
        reject_children: bool = False,
    ) -> None:
        self._client.run(
            """
            UPDATE entity_proposals
            SET status = ?, approved_entity_id = ?, reviewer_note = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (status, approved_entity_id, reviewer_note, reviewed_at, int(proposal_id)),
        )
        if reject_children:
            self._client.run(
                """
                UPDATE knowledge_proposals
                SET status = 'rejected', reviewer_note = ?, reviewed_at = ?
                WHERE entity_proposal_id = ? AND status = 'pending'
                """,
                (reviewer_note or "Parent entity proposal rejected", reviewed_at, int(proposal_id)),
            )
        elif approved_entity_id is not None:
            self._client.run(
                """
                UPDATE knowledge_proposals
                SET entity_id = ?, entity_proposal_id = NULL, entity_name_snapshot = ?
                WHERE entity_proposal_id = ? AND status = 'pending'
                """,
                (int(approved_entity_id), entity_name_snapshot, int(proposal_id)),
            )

    def insert_verified_question(self, text: str) -> int:
        res = self._client.run("INSERT INTO questions(text) VALUES (?)", (text,))
        assert res.lastrowid is not None
        return int(res.lastrowid)

    def resolve_question_proposal(
        self,
        proposal_id: int,
        *,
        status: str,
        approved_question_id: int | None,
        question_text_snapshot: str,
        reviewer_note: str,
        reviewed_at: str,
        reject_children: bool = False,
    ) -> None:
        self._client.run(
            """
            UPDATE question_proposals
            SET status = ?, approved_question_id = ?, reviewer_note = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (status, approved_question_id, reviewer_note, reviewed_at, int(proposal_id)),
        )
        if reject_children:
            self._client.run(
                """
                UPDATE knowledge_proposals
                SET status = 'rejected', reviewer_note = ?, reviewed_at = ?
                WHERE question_proposal_id = ? AND status = 'pending'
                """,
                (reviewer_note or "Parent question proposal rejected", reviewed_at, int(proposal_id)),
            )
        elif approved_question_id is not None:
            self._client.run(
                """
                UPDATE knowledge_proposals
                SET question_id = ?, question_proposal_id = NULL, question_text_snapshot = ?
                WHERE question_proposal_id = ? AND status = 'pending'
                """,
                (int(approved_question_id), question_text_snapshot, int(proposal_id)),
            )

    def record_audit_and_bump_kb(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str,
        target_label: str,
        old_value: Any,
        new_value: Any,
        proposal_id: int | None,
        note: str,
        bump_version: bool,
        created_at: str,
    ) -> None:
        ts = created_at or utc_now_iso()
        if _has_table(self._client, "knowledge_audit_log"):
            self._client.run(
                """
                INSERT INTO knowledge_audit_log (
                    action, target_type, target_id, target_label_snapshot,
                    old_value, new_value, proposal_id, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action,
                    target_type,
                    str(target_id),
                    target_label,
                    json.dumps(old_value, ensure_ascii=False) if old_value is not None else None,
                    json.dumps(new_value, ensure_ascii=False) if new_value is not None else None,
                    proposal_id,
                    note or None,
                    ts,
                ),
            )
        if bump_version and _has_table(self._client, "kb_meta"):
            self._client.run(
                "INSERT OR IGNORE INTO kb_meta(id, version, updated_at) VALUES (1, 1, ?)",
                (ts,),
            )
            self._client.run(
                "UPDATE kb_meta SET version = version + 1, updated_at = ? WHERE id = 1",
                (ts,),
            )

    @staticmethod
    def _decode_audit_row(row: Any) -> dict[str, Any]:
        def _parse_json(raw: Any) -> Any:
            if raw is None:
                return None
            if isinstance(raw, (dict, list)):
                return raw
            try:
                return json.loads(str(raw))
            except (ValueError, TypeError):
                return str(raw)

        return {
            "id": int(row[0]),
            "action": str(row[1]),
            "target_type": str(row[2]),
            "target_id": str(row[3]),
            "target_label": str(row[4] or ""),
            "old_value": _parse_json(row[5]),
            "new_value": _parse_json(row[6]),
            "proposal_id": int(row[7]) if row[7] is not None else None,
            "note": "" if row[8] is None else str(row[8]),
            "created_at": str(row[9]),
        }

    def list_audit_log(
        self,
        *,
        limit: int = 100,
        target_type: str | None = None,
        target_id_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        if not _has_table(self._client, "knowledge_audit_log"):
            return []
        capped = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if target_type is not None:
            clauses.append("target_type = ?")
            params.append(target_type)
        if target_id_prefix is not None:
            clauses.append("target_id LIKE ?")
            params.append(f"{target_id_prefix}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(capped)
        rows = self._client.fetchall(
            f"""
            SELECT id, action, target_type, target_id, target_label_snapshot,
                   old_value, new_value, proposal_id, note, created_at
            FROM knowledge_audit_log
            {where}
            ORDER BY id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [self._decode_audit_row(r) for r in rows]

    def get_audit_entry(self, audit_id: int) -> dict[str, Any] | None:
        if not _has_table(self._client, "knowledge_audit_log"):
            return None
        row = self._client.fetchone(
            """
            SELECT id, action, target_type, target_id, target_label_snapshot,
                   old_value, new_value, proposal_id, note, created_at
            FROM knowledge_audit_log
            WHERE id = ?
            """,
            (int(audit_id),),
        )
        if not row:
            return None
        return self._decode_audit_row(row)


class SQLiteUnitOfWork:
    """UnitOfWork coordinating all SQLite repositories over one shared SqlClient."""

    def __init__(
        self,
        client_or_path: SqlClient | SQLiteDatabase | str = DEFAULT_DB_PATH,
        *,
        timeout: float = 15.0,
    ):
        if isinstance(client_or_path, SqlClient):
            self._client: SqlClient = client_or_path
            self._owns_client = False
        else:
            self._client = SQLiteSqlClient(client_or_path, timeout=timeout)
            self._owns_client = True

        self._kb = SQLiteKnowledgeBaseRepository(self._client)
        self._sessions = SQLiteGameSessionRepository(self._client)
        self._proposals = SQLiteProposalRepository(self._client)
        self._review = SQLiteReviewAuditRepository(self._client)

    @property
    def kb(self) -> SQLiteKnowledgeBaseRepository:
        return self._kb

    @property
    def sessions(self) -> SQLiteGameSessionRepository:
        return self._sessions

    @property
    def proposals(self) -> SQLiteProposalRepository:
        return self._proposals

    @property
    def review(self) -> SQLiteReviewAuditRepository:
        return self._review

    @property
    def cache_key(self) -> str:
        return self._client.cache_key

    @property
    def in_transaction(self) -> bool:
        return self._client.in_transaction

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["SQLiteUnitOfWork"]:
        if self._client.in_transaction:
            raise RuntimeError("Nested UnitOfWork transactions are not supported")
        with self._client.transaction(mode):
            yield self

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "SQLiteUnitOfWork":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

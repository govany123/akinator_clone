"""Backend Layer-2 proposal service (strictly isolated from Layer-3 verified KB)."""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Mapping

from db import SQLiteDatabase, utc_now_iso

KNOWN_ANSWER_VALUES = (0.0, 0.25, 0.75, 1.0)
ALL_ANSWER_VALUES = (0.0, 0.25, 0.5, 0.75, 1.0)
MAX_ENTITY_NAME_LEN = 120
MAX_ENTITY_DESC_LEN = 300
MAX_QUESTION_TEXT_LEN = 250


def normalize_text(text: str) -> str:
    """Trim, collapse internal whitespace, and lowercase for grouping/dedup checks."""
    return " ".join((text or "").strip().split()).lower()


def _tx_context(db: SQLiteDatabase):
    conn = db._require_conn()
    return nullcontext(db) if conn.in_transaction else db.transaction("IMMEDIATE")


def _validate_known_answer(value: float, label: str = "answer") -> float:
    val = float(value)
    if val not in KNOWN_ANSWER_VALUES:
        raise ValueError(f"{label} must be a known value in {KNOWN_ANSWER_VALUES}")
    return val


def _resolve_entity_target(
    db: SQLiteDatabase,
    entity_id: int | None,
    entity_proposal_id: int | None,
) -> tuple[int | None, int | None, str]:
    if entity_id is not None and entity_proposal_id is not None:
        raise ValueError("Provide either entity_id or entity_proposal_id, not both")
    if entity_id is None and entity_proposal_id is None:
        raise ValueError("Either entity_id or entity_proposal_id is required")

    if entity_id is not None:
        row = db.fetchone("SELECT name FROM entities WHERE id = ?", (int(entity_id),))
        if not row:
            raise ValueError(f"Verified entity not found: {entity_id}")
        return int(entity_id), None, str(row[0])

    row = db.fetchone("SELECT name FROM entity_proposals WHERE id = ?", (int(entity_proposal_id),))
    if not row:
        raise ValueError(f"Entity proposal not found: {entity_proposal_id}")
    return None, int(entity_proposal_id), str(row[0])


def _resolve_question_target(
    db: SQLiteDatabase,
    question_id: int | None,
    question_proposal_id: int | None,
) -> tuple[int | None, int | None, str]:
    if question_id is not None and question_proposal_id is not None:
        raise ValueError("Provide either question_id or question_proposal_id, not both")
    if question_id is None and question_proposal_id is None:
        raise ValueError("Either question_id or question_proposal_id is required")

    if question_id is not None:
        row = db.fetchone("SELECT text FROM questions WHERE id = ?", (int(question_id),))
        if not row:
            raise ValueError(f"Verified question not found: {question_id}")
        return int(question_id), None, str(row[0])

    row = db.fetchone("SELECT text FROM question_proposals WHERE id = ?", (int(question_proposal_id),))
    if not row:
        raise ValueError(f"Question proposal not found: {question_proposal_id}")
    return None, int(question_proposal_id), str(row[0])


def _proposal_exists_for_context(
    db: SQLiteDatabase,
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
    params: list[Any] = [proposed_weight]

    if entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    else:
        clauses.append("entity_proposal_id = ?")
        params.append(entity_proposal_id)

    if question_id is not None:
        clauses.append("question_id = ?")
        params.append(question_id)
    else:
        clauses.append("question_proposal_id = ?")
        params.append(question_proposal_id)

    if game_id is not None:
        clauses.append("game_id = ?")
        params.append(game_id)
    elif session_id is not None:
        clauses.append("session_id = ?")
        params.append(session_id)
    else:
        return False

    sql = f"SELECT 1 FROM knowledge_proposals WHERE {' AND '.join(clauses)} LIMIT 1"
    return db.fetchone(sql, tuple(params)) is not None


def _insert_weight_proposal(
    db: SQLiteDatabase,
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
    if _proposal_exists_for_context(
        db,
        entity_id=entity_id,
        entity_proposal_id=entity_proposal_id,
        question_id=question_id,
        question_proposal_id=question_proposal_id,
        proposed_weight=proposed_weight,
        game_id=game_id,
        session_id=session_id,
    ):
        return False

    db.execute(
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
            proposed_weight,
            source,
            session_id,
            game_id,
            submission_id,
            created_at,
        ),
    )
    return True


def propose_weights_from_answers(
    db: SQLiteDatabase,
    *,
    entity_id: int | None = None,
    entity_proposal_id: int | None = None,
    answers: Mapping[int, float],
    source: str = "game_session",
    game_id: str | None = None,
    session_id: str | None = None,
    submission_id: int | None = None,
    skip_matching_verified: bool = True,
) -> int:
    """Queue Layer-2 weight proposals from session answers; never writes Layer-3 weights."""
    with _tx_context(db):
        resolved_e_id, resolved_ep_id, entity_name = _resolve_entity_target(
            db, entity_id, entity_proposal_id
        )
        now = utc_now_iso()
        created = 0

        for raw_qid, raw_val in answers.items():
            answer_val = float(raw_val)
            if answer_val not in ALL_ANSWER_VALUES:
                raise ValueError(f"Answer value must be one of {ALL_ANSWER_VALUES}")
            if answer_val == 0.5:
                continue

            q_id, _, q_text = _resolve_question_target(db, int(raw_qid), None)

            if resolved_e_id is not None and skip_matching_verified:
                existing_weight = db.fetchone(
                    "SELECT weight, state FROM weights WHERE entity_id = ? AND question_id = ?",
                    (resolved_e_id, q_id),
                )
                if (
                    existing_weight
                    and existing_weight[1] == "known"
                    and existing_weight[0] is not None
                    and abs(float(existing_weight[0]) - answer_val) < 0.25
                ):
                    continue

            if _insert_weight_proposal(
                db,
                entity_id=resolved_e_id,
                entity_proposal_id=resolved_ep_id,
                entity_name_snapshot=entity_name,
                question_id=q_id,
                question_proposal_id=None,
                question_text_snapshot=q_text,
                proposed_weight=answer_val,
                source=source,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                created_at=now,
            ):
                created += 1

        return created


def create_entity_proposal(
    db: SQLiteDatabase,
    *,
    name: str,
    description: str = "",
    answers: Mapping[int, float] | None = None,
    game_id: str | None = None,
    session_id: str | None = None,
    submission_id: int | None = None,
    source: str = "new_entity_session",
) -> dict[str, Any]:
    """Stage a new character suggestion in Layer-2 entity_proposals (never entities)."""
    cleaned_name = " ".join((name or "").strip().split())
    if not cleaned_name:
        raise ValueError("Entity name cannot be empty")
    if len(cleaned_name) > MAX_ENTITY_NAME_LEN:
        raise ValueError(f"Entity name must be at most {MAX_ENTITY_NAME_LEN} characters")

    cleaned_desc = " ".join((description or "").strip().split())
    if len(cleaned_desc) > MAX_ENTITY_DESC_LEN:
        raise ValueError(f"Description must be at most {MAX_ENTITY_DESC_LEN} characters")

    norm_name = normalize_text(cleaned_name)

    with _tx_context(db):
        existing_rows = db.fetchall(
            "SELECT id, name FROM entities WHERE lower(trim(name)) = lower(trim(?))",
            (cleaned_name,),
        )
        if existing_rows:
            raise ValueError("This entity already exists. Select it from the existing candidates instead.")

        # Also catch whitespace-variant duplicates against verified entities
        for _, existing_name in db.fetchall("SELECT id, name FROM entities"):
            if normalize_text(str(existing_name)) == norm_name:
                raise ValueError("This entity already exists. Select it from the existing candidates instead.")

        now = utc_now_iso()
        cur = db.execute(
            """
            INSERT INTO entity_proposals (
                name, normalized_name, description, status, first_game_id, submission_id, created_at
            ) VALUES (?, ?, ?, 'pending', ?, ?, ?)
            """,
            (cleaned_name, norm_name, cleaned_desc, game_id, submission_id, now),
        )
        ep_id = int(cur.lastrowid)

        proposals_created = 0
        if answers:
            proposals_created = propose_weights_from_answers(
                db,
                entity_proposal_id=ep_id,
                answers=answers,
                source=source,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                skip_matching_verified=False,
            )

        return {"entity_proposal_id": ep_id, "proposals_created": proposals_created}


def create_question_proposal(
    db: SQLiteDatabase,
    *,
    question_text: str,
    target_entity_id: int | None = None,
    target_entity_proposal_id: int | None = None,
    wrong_entity_id: int | None = None,
    target_answer: float | None = None,
    wrong_answer: float | None = None,
    game_id: str | None = None,
    session_id: str | None = None,
    submission_id: int | None = None,
    source: str = "distinguishing_question",
) -> dict[str, Any]:
    """Stage a new distinguishing question in Layer-2 question_proposals (never questions)."""
    cleaned_q = " ".join((question_text or "").strip().split())
    if not cleaned_q:
        raise ValueError("Question text cannot be empty")
    if len(cleaned_q) > MAX_QUESTION_TEXT_LEN:
        raise ValueError(f"Question text must be at most {MAX_QUESTION_TEXT_LEN} characters")

    if target_answer is not None:
        target_answer = _validate_known_answer(target_answer, "target_answer")
    if wrong_answer is not None:
        wrong_answer = _validate_known_answer(wrong_answer, "wrong_answer")

    norm_q = normalize_text(cleaned_q)

    with _tx_context(db):
        existing_q_id: int | None = None
        qp_id: int | None = None
        q_snapshot = cleaned_q

        for qid, qtext in db.fetchall("SELECT id, text FROM questions"):
            if normalize_text(str(qtext)) == norm_q:
                existing_q_id = int(qid)
                q_snapshot = str(qtext)
                break

        now = utc_now_iso()
        if existing_q_id is None:
            cur = db.execute(
                """
                INSERT INTO question_proposals (
                    text, normalized_text, status, first_game_id, submission_id, created_at
                ) VALUES (?, ?, 'pending', ?, ?, ?)
                """,
                (cleaned_q, norm_q, game_id, submission_id, now),
            )
            qp_id = int(cur.lastrowid)

        created = 0
        if target_answer is not None and (target_entity_id is not None or target_entity_proposal_id is not None):
            e_id, ep_id, e_name = _resolve_entity_target(db, target_entity_id, target_entity_proposal_id)
            if _insert_weight_proposal(
                db,
                entity_id=e_id,
                entity_proposal_id=ep_id,
                entity_name_snapshot=e_name,
                question_id=existing_q_id,
                question_proposal_id=qp_id,
                question_text_snapshot=q_snapshot,
                proposed_weight=target_answer,
                source=source,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                created_at=now,
            ):
                created += 1

        if wrong_entity_id is not None and wrong_answer is not None:
            we_id, wep_id, we_name = _resolve_entity_target(db, wrong_entity_id, None)
            if _insert_weight_proposal(
                db,
                entity_id=we_id,
                entity_proposal_id=wep_id,
                entity_name_snapshot=we_name,
                question_id=existing_q_id,
                question_proposal_id=qp_id,
                question_text_snapshot=q_snapshot,
                proposed_weight=wrong_answer,
                source=source,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                created_at=now,
            ):
                created += 1

        return {
            "question_proposal_id": qp_id,
            "existing_question_id": existing_q_id,
            "proposals_created": created,
        }


def list_entity_proposals(db: SQLiteDatabase, status: str | None = "pending") -> list[dict[str, Any]]:
    """Return entity proposals with advisory occurrence counts (never auto-approved)."""
    where = "WHERE ep.status = ?" if status is not None else ""
    params: tuple[Any, ...] = (status,) if status is not None else ()
    rows = db.fetchall(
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


def list_question_proposals(db: SQLiteDatabase, status: str | None = "pending") -> list[dict[str, Any]]:
    """Return question proposals with advisory occurrence counts (never auto-approved)."""
    where = "WHERE qp.status = ?" if status is not None else ""
    params: tuple[Any, ...] = (status,) if status is not None else ()
    rows = db.fetchall(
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

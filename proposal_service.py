"""Backend Layer-2 proposal service (repository-backed, zero Layer-3 writes)."""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Callable, Mapping

from db import DEFAULT_DB_PATH, utc_now_iso
from repositories import UnitOfWork

KNOWN_ANSWER_VALUES = (0.0, 0.25, 0.75, 1.0)
ALL_ANSWER_VALUES = (0.0, 0.25, 0.5, 0.75, 1.0)
MAX_ENTITY_NAME_LEN = 120
MAX_ENTITY_DESC_LEN = 300
MAX_QUESTION_TEXT_LEN = 250


def normalize_text(text: str) -> str:
    """Trim, collapse internal whitespace, and lowercase for grouping/dedup checks."""
    return " ".join((text or "").strip().split()).lower()


def _as_uow(uow_or_db: Any) -> UnitOfWork:
    """Adapt legacy SQLiteDatabase or SqlClient callers to UnitOfWork without owning their connection."""
    if isinstance(uow_or_db, UnitOfWork):
        return uow_or_db
    from sqlite_repositories import SQLiteUnitOfWork

    return SQLiteUnitOfWork(uow_or_db)


def _tx_context(uow: UnitOfWork):
    return nullcontext(uow) if uow.in_transaction else uow.transaction("IMMEDIATE")


def _validate_known_answer(value: float, label: str = "answer") -> float:
    val = float(value)
    if val not in KNOWN_ANSWER_VALUES:
        raise ValueError(f"{label} must be a known value in {KNOWN_ANSWER_VALUES}")
    return val


def _resolve_entity_target(
    uow: UnitOfWork,
    entity_id: int | None,
    entity_proposal_id: int | None,
) -> tuple[int | None, int | None, str]:
    if entity_id is not None and entity_proposal_id is not None:
        raise ValueError("Provide either entity_id or entity_proposal_id, not both")
    if entity_id is None and entity_proposal_id is None:
        raise ValueError("Either entity_id or entity_proposal_id is required")

    if entity_id is not None:
        ent = uow.kb.get_entity(int(entity_id))
        if not ent:
            raise ValueError(f"Verified entity not found: {entity_id}")
        return int(entity_id), None, str(ent["name"])

    prop = uow.proposals.get_entity_proposal(int(entity_proposal_id))  # type: ignore[arg-type]
    if not prop:
        raise ValueError(f"Entity proposal not found: {entity_proposal_id}")
    return None, int(entity_proposal_id), str(prop["name"])


def _resolve_question_target(
    uow: UnitOfWork,
    question_id: int | None,
    question_proposal_id: int | None,
) -> tuple[int | None, int | None, str]:
    if question_id is not None and question_proposal_id is not None:
        raise ValueError("Provide either question_id or question_proposal_id, not both")
    if question_id is None and question_proposal_id is None:
        raise ValueError("Either question_id or question_proposal_id is required")

    if question_id is not None:
        q = uow.kb.get_question(int(question_id))
        if not q:
            raise ValueError(f"Verified question not found: {question_id}")
        return int(question_id), None, str(q["text"])

    prop = uow.proposals.get_question_proposal(int(question_proposal_id))  # type: ignore[arg-type]
    if not prop:
        raise ValueError(f"Question proposal not found: {question_proposal_id}")
    return None, int(question_proposal_id), str(prop["text"])


def propose_weights_from_answers(
    uow_or_db: UnitOfWork | Any,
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
    uow = _as_uow(uow_or_db)
    with _tx_context(uow):
        resolved_e_id, resolved_ep_id, entity_name = _resolve_entity_target(
            uow, entity_id, entity_proposal_id
        )
        now = utc_now_iso()
        created = 0

        for raw_qid, raw_val in answers.items():
            answer_val = float(raw_val)
            if answer_val not in ALL_ANSWER_VALUES:
                raise ValueError(f"Answer value must be one of {ALL_ANSWER_VALUES}")
            if answer_val == 0.5:
                continue

            q_id, _, q_text = _resolve_question_target(uow, int(raw_qid), None)

            if resolved_e_id is not None and skip_matching_verified:
                existing_weight = uow.kb.get_weight(resolved_e_id, q_id)  # type: ignore[arg-type]
                if (
                    existing_weight
                    and existing_weight["state"] == "known"
                    and existing_weight["weight"] is not None
                    and abs(float(existing_weight["weight"]) - answer_val) < 0.25
                ):
                    continue

            if uow.proposals.insert_weight_proposal_if_new(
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
    uow_or_db: UnitOfWork | Any,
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
    uow = _as_uow(uow_or_db)

    with _tx_context(uow):
        if uow.kb.find_entity_by_name(norm_name) is not None:
            raise ValueError("This entity already exists. Select it from the existing candidates instead.")

        now = utc_now_iso()
        ep_id = uow.proposals.create_entity_proposal(
            name=cleaned_name,
            normalized_name=norm_name,
            description=cleaned_desc,
            first_game_id=game_id,
            submission_id=submission_id,
            created_at=now,
        )

        proposals_created = 0
        if answers:
            proposals_created = propose_weights_from_answers(
                uow,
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
    uow_or_db: UnitOfWork | Any,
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
    uow = _as_uow(uow_or_db)

    with _tx_context(uow):
        existing = uow.kb.find_question_by_text(norm_q)
        existing_q_id: int | None = int(existing["id"]) if existing else None
        qp_id: int | None = None
        q_snapshot = str(existing["text"]) if existing else cleaned_q

        now = utc_now_iso()
        if existing_q_id is None:
            qp_id = uow.proposals.create_question_proposal(
                text=cleaned_q,
                normalized_text=norm_q,
                first_game_id=game_id,
                submission_id=submission_id,
                created_at=now,
            )

        created = 0
        if target_answer is not None and (target_entity_id is not None or target_entity_proposal_id is not None):
            e_id, ep_id, e_name = _resolve_entity_target(uow, target_entity_id, target_entity_proposal_id)
            if uow.proposals.insert_weight_proposal_if_new(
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
            we_id, wep_id, we_name = _resolve_entity_target(uow, wrong_entity_id, None)
            if uow.proposals.insert_weight_proposal_if_new(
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


def list_entity_proposals(uow_or_db: UnitOfWork | Any, status: str | None = "pending") -> list[dict[str, Any]]:
    """Return entity proposals with advisory occurrence counts (never auto-approved)."""
    return _as_uow(uow_or_db).proposals.list_entity_proposals(status=status)


def list_question_proposals(uow_or_db: UnitOfWork | Any, status: str | None = "pending") -> list[dict[str, Any]]:
    """Return question proposals with advisory occurrence counts (never auto-approved)."""
    return _as_uow(uow_or_db).proposals.list_question_proposals(status=status)


class ProposalService:
    """Backend-agnostic service for staging and listing Layer-2 proposals."""

    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        *,
        uow_factory: Callable[[], UnitOfWork] | None = None,
    ):
        self.db_path = db_path
        self._uow_factory = uow_factory

    def _open_uow(self) -> UnitOfWork:
        if self._uow_factory is not None:
            return self._uow_factory()
        from sqlite_repositories import SQLiteUnitOfWork

        return SQLiteUnitOfWork(self.db_path)

    def propose_weights_from_answers(
        self,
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
        with self._open_uow() as uow:
            return propose_weights_from_answers(
                uow,
                entity_id=entity_id,
                entity_proposal_id=entity_proposal_id,
                answers=answers,
                source=source,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                skip_matching_verified=skip_matching_verified,
            )

    def create_entity_proposal(
        self,
        *,
        name: str,
        description: str = "",
        answers: Mapping[int, float] | None = None,
        game_id: str | None = None,
        session_id: str | None = None,
        submission_id: int | None = None,
        source: str = "new_entity_session",
    ) -> dict[str, Any]:
        with self._open_uow() as uow:
            return create_entity_proposal(
                uow,
                name=name,
                description=description,
                answers=answers,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                source=source,
            )

    def create_question_proposal(
        self,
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
        with self._open_uow() as uow:
            return create_question_proposal(
                uow,
                question_text=question_text,
                target_entity_id=target_entity_id,
                target_entity_proposal_id=target_entity_proposal_id,
                wrong_entity_id=wrong_entity_id,
                target_answer=target_answer,
                wrong_answer=wrong_answer,
                game_id=game_id,
                session_id=session_id,
                submission_id=submission_id,
                source=source,
            )

    def list_entity_proposals(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self._open_uow() as uow:
            return list_entity_proposals(uow, status=status)

    def list_question_proposals(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self._open_uow() as uow:
            return list_question_proposals(uow, status=status)

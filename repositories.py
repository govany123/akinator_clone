"""Storage-agnostic domain repository protocols, UnitOfWork, and pure snapshot DTO."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

UNSET: Any = object()


@dataclass(frozen=True)
class KnowledgeBaseSnapshotData:
    """Plain immutable snapshot of verified Layer-3 knowledge (zero DB/NumPy coupling)."""

    entities: tuple[tuple[int, str, str], ...]
    questions: tuple[tuple[int, str], ...]
    known_weights: tuple[tuple[int, int, float], ...]
    kb_version: int = 1


@runtime_checkable
class KnowledgeBaseRepository(Protocol):
    """Read-only access to Layer-3 verified entities, questions, weights, and version."""

    def get_kb_version(self) -> int: ...

    def fetch_snapshot_data(self, *, load_known_only: bool = True) -> KnowledgeBaseSnapshotData: ...

    def get_entity(self, entity_id: int) -> dict[str, Any] | None: ...

    def find_entity_by_name(self, normalized_name: str) -> dict[str, Any] | None: ...

    def get_question(self, question_id: int) -> dict[str, Any] | None: ...

    def find_question_by_text(self, normalized_text: str) -> dict[str, Any] | None: ...

    def get_weight(self, entity_id: int, question_id: int) -> dict[str, Any] | None: ...

    def search_entities(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]: ...

    def list_entity_weights(self, entity_id: int) -> list[dict[str, Any]]: ...

    def get_weight_state_counts(self) -> dict[str, int]: ...


@runtime_checkable
class GameSessionRepository(Protocol):
    """Persistence port for Layer-1 game sessions, answers, guesses, and failure submissions."""

    def create_session(
        self,
        game_id: str,
        *,
        started_at: str,
        kb_version: int,
        source_channel: str,
    ) -> None: ...

    def get_session_bundle(self, game_id: str) -> dict[str, Any] | None: ...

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
    ) -> int: ...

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
    ) -> int: ...

    def resolve_guess(self, guess_id: int, *, outcome: str, resolved_at: str) -> None: ...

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
    ) -> None: ...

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
    ) -> bool: ...

    def abandon_session(
        self,
        game_id: str,
        *,
        ended_at: str,
        last_activity_at: str | None = None,
    ) -> bool: ...

    def finalize_stale_sessions(self, *, cutoff_iso: str) -> int: ...

    def record_failed_submission(self, game_id: str, *, payload: dict[str, Any]) -> int: ...


@runtime_checkable
class ProposalRepository(Protocol):
    """Staging port for Layer-2 entity, question, and weight proposals (zero Layer-3 writes)."""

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
    ) -> bool: ...

    def create_entity_proposal(
        self,
        *,
        name: str,
        normalized_name: str,
        description: str,
        first_game_id: str | None,
        submission_id: int | None,
        created_at: str,
    ) -> int: ...

    def get_entity_proposal(self, proposal_id: int) -> dict[str, Any] | None: ...

    def list_entity_proposals(self, *, status: str | None = "pending") -> list[dict[str, Any]]: ...

    def create_question_proposal(
        self,
        *,
        text: str,
        normalized_text: str,
        first_game_id: str | None,
        submission_id: int | None,
        created_at: str,
    ) -> int: ...

    def get_question_proposal(self, proposal_id: int) -> dict[str, Any] | None: ...

    def list_question_proposals(self, *, status: str | None = "pending") -> list[dict[str, Any]]: ...


@runtime_checkable
class ReviewAuditRepository(Protocol):
    """Admin-only promotion and audit port bridging Layer-2 proposals to Layer-3 knowledge."""

    def list_pending_weight_proposals(self, *, include_descriptions: bool = False) -> list[dict[str, Any]]: ...

    def get_weight_proposal(self, proposal_id: int) -> dict[str, Any] | None: ...

    def update_weight_proposal_ai_review(
        self,
        proposal_id: int,
        *,
        verdict: str,
        confidence: str,
        evidence_json: str,
    ) -> bool: ...

    def update_weight_proposal_status(
        self,
        proposal_id: int,
        *,
        status: str,
        reviewer_note: str,
        reviewed_at: str | None,
    ) -> None: ...

    def upsert_verified_weight(
        self,
        entity_id: int,
        question_id: int,
        *,
        weight: float,
        count: int,
        state: str,
    ) -> None: ...

    def delete_verified_weight(self, entity_id: int, question_id: int) -> None: ...

    def insert_verified_entity(self, name: str, description: str) -> int: ...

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
    ) -> None: ...

    def insert_verified_question(self, text: str) -> int: ...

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
    ) -> None: ...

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
    ) -> None: ...

    def list_audit_log(
        self,
        *,
        limit: int = 100,
        target_type: str | None = None,
        target_id_prefix: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_audit_entry(self, audit_id: int) -> dict[str, Any] | None: ...


@runtime_checkable
class UnitOfWork(Protocol):
    """Atomic unit-of-work coordinating all repositories over one shared backend session."""

    @property
    def kb(self) -> KnowledgeBaseRepository: ...

    @property
    def sessions(self) -> GameSessionRepository: ...

    @property
    def proposals(self) -> ProposalRepository: ...

    @property
    def review(self) -> ReviewAuditRepository: ...

    @property
    def cache_key(self) -> str: ...

    @property
    def in_transaction(self) -> bool: ...

    def transaction(self, mode: str = "IMMEDIATE") -> AbstractContextManager["UnitOfWork"]: ...

    def close(self) -> None: ...

"""Application composition root wiring repositories, caches, and core services."""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Callable

from db import DEFAULT_DB_PATH, prepare_desktop_testing_db
from engine import KnowledgeBase
from game_service import (
    DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
    DEFAULT_MAX_GUESSES,
    DEFAULT_MAX_QUESTIONS,
    GameService,
    KnowledgeBaseCache,
)
from knowledge_review import KnowledgeReviewService
from proposal_service import ProposalService
from repositories import UnitOfWork


@dataclass(frozen=True)
class BackendContainer:
    """Injected backend container sharing one UnitOfWork factory and KnowledgeBaseCache."""

    uow_factory: Callable[[], UnitOfWork]
    kb_cache: KnowledgeBaseCache
    game_service: GameService
    proposal_service: ProposalService
    review_service: KnowledgeReviewService

    def open_uow(self) -> UnitOfWork:
        return self.uow_factory()

    def load_knowledge_base(self) -> KnowledgeBase:
        with self.open_uow() as uow:
            return self.kb_cache.get(uow)


def build_backend(
    uow_factory: Callable[[], UnitOfWork],
    *,
    kb_cache: KnowledgeBaseCache | None = None,
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_guesses: int = DEFAULT_MAX_GUESSES,
    inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> BackendContainer:
    """Construct all core services over an injected storage-agnostic UnitOfWork factory."""
    cache = kb_cache or KnowledgeBaseCache()
    game_svc = GameService(
        uow_factory=uow_factory,
        max_questions=max_questions,
        max_guesses=max_guesses,
        inactivity_timeout_minutes=inactivity_timeout_minutes,
        kb_cache=cache,
    )
    proposal_svc = ProposalService(uow_factory=uow_factory)
    review_svc = KnowledgeReviewService(
        uow_factory=uow_factory,
        on_kb_changed=cache.invalidate,
    )
    return BackendContainer(
        uow_factory=uow_factory,
        kb_cache=cache,
        game_service=game_svc,
        proposal_service=proposal_svc,
        review_service=review_svc,
    )


def build_sqlite_backend(
    db_path: str = DEFAULT_DB_PATH,
    *,
    timeout: float = 15.0,
    kb_cache: KnowledgeBaseCache | None = None,
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_guesses: int = DEFAULT_MAX_GUESSES,
    inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> BackendContainer:
    """Boundary adapter: compose BackendContainer over local SQLite."""
    from sqlite_repositories import SQLiteUnitOfWork

    resolved_path = os.path.abspath(db_path)

    def _uow_factory() -> UnitOfWork:
        return SQLiteUnitOfWork(resolved_path, timeout=timeout)

    return build_backend(
        _uow_factory,
        kb_cache=kb_cache,
        max_questions=max_questions,
        max_guesses=max_guesses,
        inactivity_timeout_minutes=inactivity_timeout_minutes,
    )


def build_desktop_backend(
    db_path: str | None = None,
    *,
    source_db_path: str = DEFAULT_DB_PATH,
    prepare_local_copy: bool = False,
    timeout: float = 15.0,
    kb_cache: KnowledgeBaseCache | None = None,
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_guesses: int = DEFAULT_MAX_GUESSES,
    inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> BackendContainer:
    """Explicit Desktop SQLite composition preserving isolated local testing copies."""
    target_path = (
        prepare_desktop_testing_db(source_db_path, db_path)
        if prepare_local_copy
        else os.path.abspath(db_path or source_db_path)
    )
    return build_sqlite_backend(
        target_path,
        timeout=timeout,
        kb_cache=kb_cache,
        max_questions=max_questions,
        max_guesses=max_guesses,
        inactivity_timeout_minutes=inactivity_timeout_minutes,
    )

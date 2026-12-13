"""Application composition root wiring repositories, caches, and core services."""
from __future__ import annotations

from dataclasses import dataclass
import os
import ssl
from typing import Callable, Sequence

from db import DEFAULT_DB_PATH, DatabaseConfigurationError, prepare_desktop_testing_db
from engine import KnowledgeBase
from game_service import (
    DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
    DEFAULT_MAX_GUESSES,
    DEFAULT_MAX_QUESTIONS,
    GameService,
    KnowledgeBaseCache,
)
from knowledge_lab import KnowledgeLabService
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
    lab_service: KnowledgeLabService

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
    lab_svc = KnowledgeLabService(
        uow_factory=uow_factory,
        on_kb_changed=cache.invalidate,
    )
    return BackendContainer(
        uow_factory=uow_factory,
        kb_cache=cache,
        game_service=game_svc,
        proposal_service=proposal_svc,
        review_service=review_svc,
        lab_service=lab_svc,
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


def build_turso_backend(
    url: str,
    auth_token: str,
    *,
    op_timeout: float = 5.0,
    total_timeout: float = 10.0,
    allowed_base_hosts: Sequence[str] | None = None,
    ssl_context: ssl.SSLContext | None = None,
    kb_cache: KnowledgeBaseCache | None = None,
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_guesses: int = DEFAULT_MAX_GUESSES,
    inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> BackendContainer:
    """Boundary adapter: compose BackendContainer over remote Turso (Hrana v3 HTTP)."""
    from turso_repositories import HranaUnitOfWork

    if not isinstance(url, str) or not url.strip():
        raise DatabaseConfigurationError("TURSO_DATABASE_URL is required for Turso backend")
    if not isinstance(auth_token, str) or not auth_token.strip():
        raise DatabaseConfigurationError("TURSO_AUTH_TOKEN is required for Turso backend")

    resolved_url = url.strip()
    resolved_token = auth_token.strip()
    resolved_hosts = tuple(allowed_base_hosts) if allowed_base_hosts is not None else None

    def _uow_factory() -> UnitOfWork:
        return HranaUnitOfWork(
            resolved_url,
            resolved_token,
            op_timeout=op_timeout,
            total_timeout=total_timeout,
            allowed_base_hosts=resolved_hosts,
            ssl_context=ssl_context,
        )

    return build_backend(
        _uow_factory,
        kb_cache=kb_cache,
        max_questions=max_questions,
        max_guesses=max_guesses,
        inactivity_timeout_minutes=inactivity_timeout_minutes,
    )


def _parse_positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise DatabaseConfigurationError(f"{name} must be a positive float") from exc
    if val <= 0:
        raise DatabaseConfigurationError(f"{name} must be a positive float")
    return val


def is_production_env() -> bool:
    """Return True when environment variables indicate a hosted production deployment."""
    env = (os.environ.get("AKINATOR_ENV") or "").strip().lower()
    if env == "production":
        return True
    if env in ("development", "dev", "test", "testing", "local"):
        return False
    return bool(os.environ.get("RENDER") or os.environ.get("VERCEL"))


def build_backend_from_env(
    *,
    db_path: str | None = None,
    allow_production_db: bool = False,
    kb_cache: KnowledgeBaseCache | None = None,
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_guesses: int = DEFAULT_MAX_GUESSES,
    inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> BackendContainer:
    """Construct BackendContainer strictly from environment configuration."""
    raw_backend = (os.environ.get("AKINATOR_STORAGE_BACKEND") or "").strip().lower()
    prod = is_production_env()

    if not raw_backend:
        raw_backend = "turso" if prod else "sqlite"

    if raw_backend not in ("sqlite", "turso"):
        raise DatabaseConfigurationError(
            f"Unsupported AKINATOR_STORAGE_BACKEND {raw_backend!r}; expected 'sqlite' or 'turso'"
        )

    if prod and raw_backend != "turso":
        raise DatabaseConfigurationError(
            "Production environment refuses local SQLite fallback; set AKINATOR_STORAGE_BACKEND=turso"
        )

    if raw_backend == "turso":
        url = (os.environ.get("TURSO_DATABASE_URL") or "").strip()
        token = (os.environ.get("TURSO_AUTH_TOKEN") or "").strip()
        if not url or not token:
            raise DatabaseConfigurationError(
                "Turso backend requires both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN environment variables"
            )
        op_timeout = _parse_positive_float_env("TURSO_OP_TIMEOUT", 5.0)
        total_timeout = _parse_positive_float_env("TURSO_TOTAL_TIMEOUT", 10.0)
        raw_hosts = (os.environ.get("TURSO_ALLOWED_BASE_HOSTS") or "").strip()
        allowed_hosts = [h.strip() for h in raw_hosts.split(",") if h.strip()] if raw_hosts else None
        return build_turso_backend(
            url,
            token,
            op_timeout=op_timeout,
            total_timeout=total_timeout,
            allowed_base_hosts=allowed_hosts,
            kb_cache=kb_cache,
            max_questions=max_questions,
            max_guesses=max_guesses,
            inactivity_timeout_minutes=inactivity_timeout_minutes,
        )

    resolved_path = db_path or os.environ.get("AKINATOR_DB_PATH") or DEFAULT_DB_PATH
    if os.path.normcase(os.path.abspath(resolved_path)) == os.path.normcase(os.path.abspath(DEFAULT_DB_PATH)) and not allow_production_db:
        raise DatabaseConfigurationError(
            "Refusing to run SQLite backend directly against protected original database.db"
        )
    return build_sqlite_backend(
        resolved_path,
        kb_cache=kb_cache,
        max_questions=max_questions,
        max_guesses=max_guesses,
        inactivity_timeout_minutes=inactivity_timeout_minutes,
    )

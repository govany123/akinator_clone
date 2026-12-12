"""FastAPI application factory and core JSON game lifecycle endpoints."""
from __future__ import annotations

import math
import os
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend import BackendContainer, build_backend, build_sqlite_backend
from db import (
    DEFAULT_DB_PATH,
    DEFAULT_DESKTOP_TEST_DB_PATH,
    DatabaseError,
    OperationalLockError,
)
from engine import ANSWER_VALUES
from game_service import (
    GameNotFoundError,
    InvalidInputError,
    SessionAbandonedError,
    SessionStateError,
)
from proposal_service import (
    KNOWN_ANSWER_VALUES,
    MAX_ENTITY_DESC_LEN,
    MAX_ENTITY_NAME_LEN,
    MAX_QUESTION_TEXT_LEN,
)
from repositories import UnitOfWork

DB_PATH_ENV_VAR = "AKINATOR_DB_PATH"
DEFAULT_DEV_DB_PATH = DEFAULT_DESKTOP_TEST_DB_PATH
DEFAULT_ENTITY_SEARCH_LIMIT = 20
MAX_ENTITY_SEARCH_LIMIT = 50


class AnswerRequest(BaseModel):
    """Player answer payload for the active session's question."""

    model_config = ConfigDict(extra="forbid")

    question_id: int
    answer_value: float

    @field_validator("question_id", mode="before")
    @classmethod
    def _reject_bool_question_id(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("question_id must be an integer")
        return value

    @field_validator("answer_value", mode="before")
    @classmethod
    def _validate_answer_value(cls, value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError("answer_value must be one of 0, 0.25, 0.5, 0.75, 1")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("answer_value must be a number in 0, 0.25, 0.5, 0.75, 1") from exc
        if not math.isfinite(numeric) or numeric not in ANSWER_VALUES:
            raise ValueError("answer_value must be one of 0, 0.25, 0.5, 0.75, 1")
        return numeric


class GuessRequest(BaseModel):
    """Player confirmation or rejection for the current pending guess."""

    model_config = ConfigDict(extra="forbid")

    is_correct: bool
    end_now_on_wrong: bool = False


class FailedGuessRequest(BaseModel):
    """Player feedback submission after a lost game session (staged to Layer 2)."""

    model_config = ConfigDict(extra="forbid")

    submission_type: Literal["existing_entity", "new_entity"]
    existing_entity_id: int | None = None
    proposed_name: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LEN)
    proposed_description: str = Field(default="", max_length=MAX_ENTITY_DESC_LEN)
    distinguishing_question: str | None = Field(default=None, max_length=MAX_QUESTION_TEXT_LEN)
    target_answer: float | None = None
    wrong_answer: float | None = None

    @field_validator("existing_entity_id", mode="before")
    @classmethod
    def _reject_bool_existing_entity_id(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("existing_entity_id must be an integer")
        return value

    @field_validator("target_answer", "wrong_answer", mode="before")
    @classmethod
    def _validate_distinguishing_answer(cls, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError(f"answer must be one of {KNOWN_ANSWER_VALUES}")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"answer must be a number in {KNOWN_ANSWER_VALUES}") from exc
        if not math.isfinite(numeric) or numeric not in KNOWN_ANSWER_VALUES:
            raise ValueError(f"answer must be one of {KNOWN_ANSWER_VALUES}")
        return numeric

    @model_validator(mode="after")
    def _validate_submission_shape(self) -> "FailedGuessRequest":
        if self.submission_type == "existing_entity" and self.existing_entity_id is None:
            raise ValueError("existing_entity_id is required when submission_type is 'existing_entity'")
        if self.submission_type == "new_entity" and not (self.proposed_name or "").strip():
            raise ValueError("proposed_name is required when submission_type is 'new_entity'")
        if (self.distinguishing_question or "").strip():
            if self.target_answer is None or self.wrong_answer is None:
                raise ValueError(
                    "Both target_answer and wrong_answer are required with a distinguishing question"
                )
        return self


class HealthResponse(BaseModel):
    """Service health indicator."""

    status: Literal["ok"]


class EntitySearchItem(BaseModel):
    """Public verified entity record returned by search."""

    id: int
    name: str
    description: str


class EntitySearchResponse(BaseModel):
    """Public verified-entity search response."""

    query: str
    limit: int
    count: int
    items: list[EntitySearchItem]


class QuestionOut(BaseModel):
    id: int
    text: str


class GuessOut(BaseModel):
    attempt_no: int
    entity_id: int | None
    entity_name: str
    entity_description: str
    confidence_score: float
    questions_asked_so_far: int
    outcome: str


class CandidateOut(BaseModel):
    entity_id: int
    name: str
    description: str
    confidence: float


class GameStateResponse(BaseModel):
    """Public JSON-safe projection of a game session state."""

    session_id: str
    status: Literal["in_progress", "won", "lost", "abandoned"]
    mode: Literal["question", "guess", "won", "lost", "abandoned"]
    questions_count: int
    max_questions: int
    guesses_count: int
    max_guesses: int
    wrong_guesses_count: int
    can_undo: bool
    current_question: QuestionOut | None
    pending_guess: GuessOut | None
    final_guessed_entity_id: int | None
    final_guessed_entity_name: str | None
    correct_entity_id: int | None
    correct_entity_name: str | None
    submission_mode: Literal["none", "confirmed_guess", "selected_existing", "suggested_new"]
    top_candidates: list[CandidateOut]
    started_at: str
    last_activity_at: str
    ended_at: str | None


def _to_game_state_response(state: dict[str, Any]) -> GameStateResponse:
    q = state.get("current_question")
    pg = state.get("pending_guess")
    is_lost = state.get("status") == "lost"

    return GameStateResponse(
        session_id=str(state["game_id"]),
        status=state["status"],
        mode=state["mode"],
        questions_count=int(state["questions_count"]),
        max_questions=int(state["max_questions"]),
        guesses_count=int(state["guesses_count"]),
        max_guesses=int(state["max_guesses"]),
        wrong_guesses_count=int(state["wrong_guesses_count"]),
        can_undo=bool(state["can_undo"]),
        current_question=QuestionOut(id=int(q["id"]), text=str(q["text"])) if q else None,
        pending_guess=(
            GuessOut(
                attempt_no=int(pg["attempt_no"]),
                entity_id=int(pg["entity_id"]) if pg["entity_id"] is not None else None,
                entity_name=str(pg["entity_name"]),
                entity_description=str(pg["entity_description"]),
                confidence_score=float(pg["confidence_score"]),
                questions_asked_so_far=int(pg["questions_asked_so_far"]),
                outcome=str(pg["outcome"]),
            )
            if pg
            else None
        ),
        final_guessed_entity_id=state["final_guessed_entity_id"],
        final_guessed_entity_name=state["final_guessed_entity_name"],
        correct_entity_id=state["correct_entity_id"],
        correct_entity_name=state["correct_entity_name"],
        submission_mode=state["submission_mode"],
        top_candidates=(
            [
                CandidateOut(
                    entity_id=int(c["entity_id"]),
                    name=str(c["name"]),
                    description=str(c["description"]),
                    confidence=float(c["confidence"]),
                )
                for c in state.get("top_candidates", [])
            ]
            if is_lost
            else []
        ),
        started_at=str(state["started_at"]),
        last_activity_at=str(state["last_activity_at"]),
        ended_at=state["ended_at"],
    )


def resolve_db_path(
    db_path: str | None = None,
    *,
    allow_production_db: bool = False,
) -> str:
    """Resolve the configured SQLite database path without opening or migrating it."""
    raw = db_path if db_path is not None else os.environ.get(DB_PATH_ENV_VAR)
    if raw is None or not str(raw).strip():
        raw = DEFAULT_DEV_DB_PATH

    resolved = os.path.abspath(str(raw).strip())
    protected_prod = os.path.abspath(DEFAULT_DB_PATH)
    if os.path.normcase(resolved) == os.path.normcase(protected_prod) and not allow_production_db:
        raise ValueError(
            "Refusing to point FastAPI skeleton at protected original database.db; "
            f"set {DB_PATH_ENV_VAR} to a dedicated migrated database path"
        )
    return resolved


def get_backend(request: Request) -> BackendContainer:
    """Retrieve the wired BackendContainer from FastAPI application state."""
    return request.app.state.backend


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(GameNotFoundError)
    def _not_found(_request: Request, _exc: GameNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Game session not found"})

    @app.exception_handler(SessionAbandonedError)
    def _abandoned(_request: Request, exc: SessionAbandonedError) -> JSONResponse:
        return JSONResponse(status_code=410, content={"detail": str(exc)})

    @app.exception_handler(SessionStateError)
    def _conflict(_request: Request, exc: SessionStateError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(InvalidInputError)
    def _bad_input(_request: Request, exc: InvalidInputError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(OperationalLockError)
    def _db_busy(_request: Request, _exc: OperationalLockError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Database is temporarily busy; please retry"},
        )

    @app.exception_handler(DatabaseError)
    def _db_error(_request: Request, _exc: DatabaseError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "Internal database error"})


def create_app(
    *,
    db_path: str | None = None,
    uow_factory: Callable[[], UnitOfWork] | None = None,
    backend: BackendContainer | None = None,
    allow_production_db: bool = False,
) -> FastAPI:
    """Create a FastAPI instance wired to BackendContainer with core game routes."""
    if backend is not None:
        container = backend
        resolved_db_path: str | None = None
    elif uow_factory is not None:
        container = build_backend(uow_factory)
        resolved_db_path = None
    else:
        resolved_db_path = resolve_db_path(db_path, allow_production_db=allow_production_db)
        container = build_sqlite_backend(resolved_db_path)

    app = FastAPI(title="Akinator Clone API", version="0.1.0")
    app.state.backend = container
    app.state.db_path = resolved_db_path
    _register_exception_handlers(app)

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get(
        "/api/entities/search",
        response_model=EntitySearchResponse,
    )
    def search_verified_entities(
        q: str = Query(default="", max_length=MAX_ENTITY_NAME_LEN),
        limit: int = Query(default=DEFAULT_ENTITY_SEARCH_LIMIT, ge=1, le=MAX_ENTITY_SEARCH_LIMIT),
        container: BackendContainer = Depends(get_backend),
    ) -> EntitySearchResponse:
        rows = container.game_service.search_verified_entities(query=q, limit=limit)
        items = [
            EntitySearchItem(
                id=int(item["id"]),
                name=str(item["name"]),
                description=str(item["description"]),
            )
            for item in rows
        ]
        return EntitySearchResponse(
            query=q.strip(),
            limit=limit,
            count=len(items),
            items=items,
        )

    @app.post(
        "/api/game/start",
        response_model=GameStateResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def start_game(container: BackendContainer = Depends(get_backend)) -> GameStateResponse:
        state = container.game_service.start_session(source_channel="web")
        return _to_game_state_response(state)

    @app.post(
        "/api/game/{session_id}/answer",
        response_model=GameStateResponse,
    )
    def submit_answer(
        session_id: str,
        payload: AnswerRequest,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.submit_answer(
            session_id,
            payload.question_id,
            payload.answer_value,
        )
        return _to_game_state_response(state)

    @app.post(
        "/api/game/{session_id}/guess",
        response_model=GameStateResponse,
    )
    def respond_to_guess(
        session_id: str,
        payload: GuessRequest,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.respond_to_guess(
            session_id,
            payload.is_correct,
            end_now_on_wrong=payload.end_now_on_wrong,
        )
        return _to_game_state_response(state)

    @app.get(
        "/api/game/{session_id}",
        response_model=GameStateResponse,
    )
    def get_game_session(
        session_id: str,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.get_session_state(session_id)
        return _to_game_state_response(state)

    @app.post(
        "/api/game/{session_id}/undo",
        response_model=GameStateResponse,
    )
    def undo_last_step(
        session_id: str,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.undo_last_step(session_id)
        return _to_game_state_response(state)

    @app.post(
        "/api/game/{session_id}/failed-guess",
        response_model=GameStateResponse,
    )
    def submit_failed_guess(
        session_id: str,
        payload: FailedGuessRequest,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.submit_failed_guess(
            session_id,
            submission_type=payload.submission_type,
            existing_entity_id=payload.existing_entity_id,
            proposed_name=payload.proposed_name,
            proposed_description=payload.proposed_description,
            distinguishing_question=payload.distinguishing_question,
            target_answer=payload.target_answer,
            wrong_answer=payload.wrong_answer,
        )
        return _to_game_state_response(state)

    @app.post(
        "/api/game/{session_id}/abandon",
        response_model=GameStateResponse,
    )
    def abandon_game_session(
        session_id: str,
        container: BackendContainer = Depends(get_backend),
    ) -> GameStateResponse:
        state = container.game_service.abandon_session(session_id)
        return _to_game_state_response(state)

    return app


_cached_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Lazily construct the default ASGI app for `uvicorn api:app` without import-time side effects."""
    global _cached_default_app
    if name == "app":
        if _cached_default_app is None:
            _cached_default_app = create_app()
        return _cached_default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

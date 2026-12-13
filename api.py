"""FastAPI application factory and core JSON game lifecycle endpoints."""
from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import hmac
import math
import os
import secrets
import time
from typing import Any, Callable, Literal, Sequence

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from admin_auth import (
    ADMIN_SESSION_COOKIE,
    AdminAuthConfig,
    create_session_token,
    load_admin_auth_config,
    verify_password,
    verify_session_token,
)

from backend import (
    BackendContainer,
    build_backend,
    build_backend_from_env,
    build_sqlite_backend,
    is_production_env,
)
from db import (
    DEFAULT_DB_PATH,
    DEFAULT_DESKTOP_TEST_DB_PATH,
    DatabaseConfigurationError,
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
MAX_REQUEST_BODY_BYTES = 16384
ADMIN_LAB_MAX_BODY_BYTES = 262144
DEFAULT_RATE_LIMIT_RPM = 120
DEFAULT_DEV_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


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


def resolve_cors_origins(cors_origins: Sequence[str] | None = None) -> list[str]:
    """Resolve explicit CORS origins from argument or AKINATOR_CORS_ORIGINS env var."""
    if cors_origins is not None:
        return [o.strip().rstrip("/") for o in cors_origins if isinstance(o, str) and o.strip()]
    raw = (os.environ.get("AKINATOR_CORS_ORIGINS") or "").strip()
    if raw:
        return [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    if not is_production_env():
        return list(DEFAULT_DEV_CORS_ORIGINS)
    return []


def resolve_rate_limit_rpm(rate_limit_rpm: int | None = None) -> int:
    if rate_limit_rpm is not None:
        return max(0, int(rate_limit_rpm))
    raw = (os.environ.get("AKINATOR_RATE_LIMIT_RPM") or "").strip()
    if not raw:
        return DEFAULT_RATE_LIMIT_RPM
    try:
        return max(0, int(raw))
    except ValueError as exc:
        raise ValueError("AKINATOR_RATE_LIMIT_RPM must be an integer") from exc


class _SlidingWindowRateLimiter:
    """In-memory per-process rate limiter hashing client keys with an ephemeral salt."""

    def __init__(self, limit_rpm: int, *, window_seconds: float = 60.0) -> None:
        self._limit = limit_rpm
        self._window = window_seconds
        self._salt = secrets.token_bytes(16)
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._max_buckets = 4096

    def _bucket_key(self, raw_key: str) -> str:
        return hashlib.sha256(self._salt + raw_key.encode("utf-8", errors="replace")).hexdigest()[:24]

    def allow(self, raw_key: str) -> bool:
        if self._limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self._window
        key = self._bucket_key(raw_key)
        bucket = self._buckets[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self._limit:
            return False
        bucket.append(now)
        if len(self._buckets) > self._max_buckets:
            stale = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
            for k in stale:
                self._buckets.pop(k, None)
        return True

    def reset(self, raw_key: str) -> None:
        self._buckets.pop(self._bucket_key(raw_key), None)


def _client_key_from_request(request: Request) -> str:
    raw_fwd = (request.headers.get("x-forwarded-for") or "").strip()
    if is_production_env() and raw_fwd:
        return raw_fwd.split(",")[-1].strip() or "unknown"
    return request.client.host if request.client else "unknown"


class AdminLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=256)


class AdminSessionResponse(BaseModel):
    authenticated: bool
    expires_at: int
    csrf_token: str


class EntityProposalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "merge_existing", "reject"]
    target_entity_id: int | None = None
    name_override: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LEN)
    description_override: str | None = Field(default=None, max_length=MAX_ENTITY_DESC_LEN)
    note: str = Field(default="", max_length=500)


class QuestionProposalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "merge_existing", "reject"]
    target_question_id: int | None = None
    text_override: str | None = Field(default=None, max_length=MAX_QUESTION_TEXT_LEN)
    note: str = Field(default="", max_length=500)


class WeightProposalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "defer"]
    corrected_weight: float | None = None
    note: str = Field(default="", max_length=500)
    apply_mode: Literal["merge", "set"] = "merge"
    mark_not_applicable: bool = False


class GeminiPromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["entity", "selected_questions", "batch_entities"]
    entity_id: int | None = None
    entity_ids: list[int] | None = None
    question_ids: list[int] | None = None
    include_existing: bool = True
    max_questions: int = Field(default=30, ge=1, le=80)


class GeminiParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_text: str = Field(..., min_length=1, max_length=250_000)


class LabCorrectionItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_id: int
    question_id: int
    answer: str | float
    source: Literal["manual_edit", "gemini_import", "quality_suggestion"] = "manual_edit"
    evidence: str = Field(default="", max_length=1000)
    source_urls: list[str] = Field(default_factory=list, max_length=10)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    note: str = Field(default="", max_length=500)


class LabApplyCorrectionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corrections: list[LabCorrectionItemRequest] = Field(..., min_length=1, max_length=100)
    reviewer_note: str = Field(default="", max_length=500)


class LabRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=500)


def _raise_review_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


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

    @app.exception_handler(DatabaseConfigurationError)
    def _db_config_error(_request: Request, _exc: DatabaseConfigurationError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "Internal server configuration error"})

    @app.exception_handler(DatabaseError)
    def _db_error(_request: Request, _exc: DatabaseError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "Internal database error"})


def create_app(
    *,
    db_path: str | None = None,
    uow_factory: Callable[[], UnitOfWork] | None = None,
    backend: BackendContainer | None = None,
    allow_production_db: bool = False,
    cors_origins: Sequence[str] | None = None,
    admin_auth_config: AdminAuthConfig | None = None,
    enable_admin: bool | None = None,
    rate_limit_rpm: int | None = None,
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> FastAPI:
    """Create a FastAPI instance wired to BackendContainer with core game routes."""
    if backend is not None:
        container = backend
        resolved_db_path: str | None = None
    elif uow_factory is not None:
        container = build_backend(uow_factory)
        resolved_db_path = None
    elif db_path is not None:
        resolved_db_path = resolve_db_path(db_path, allow_production_db=allow_production_db)
        container = build_sqlite_backend(resolved_db_path)
    else:
        raw_storage = (os.environ.get("AKINATOR_STORAGE_BACKEND") or "").strip().lower()
        if raw_storage == "turso" or is_production_env() or (raw_storage and raw_storage != "sqlite"):
            container = build_backend_from_env(allow_production_db=allow_production_db)
            resolved_db_path = None
        else:
            resolved_db_path = resolve_db_path(None, allow_production_db=allow_production_db)
            container = build_sqlite_backend(resolved_db_path)

    prod = is_production_env()
    app = FastAPI(
        title="Akinator Clone API",
        version="0.1.0",
        docs_url=None if prod else "/docs",
        redoc_url=None if prod else "/redoc",
        openapi_url=None if prod else "/openapi.json",
    )
    app.state.backend = container
    app.state.db_path = resolved_db_path
    _register_exception_handlers(app)

    limiter = _SlidingWindowRateLimiter(resolve_rate_limit_rpm(rate_limit_rpm))
    resolved_admin_cfg = admin_auth_config or load_admin_auth_config(is_production=prod)
    mount_admin = (
        enable_admin
        if enable_admin is not None
        else (
            admin_auth_config is not None
            or resolved_admin_cfg.is_configured
            or os.environ.get("AKINATOR_ENABLE_ADMIN", "").strip() == "1"
        )
    )

    @app.middleware("http")
    async def _guard_api_requests(request: Request, call_next: Callable[[Request], Any]) -> Any:
        path = request.url.path
        if path.startswith("/api/") and request.method != "OPTIONS":
            limit_bytes = (
                max(max_body_bytes, ADMIN_LAB_MAX_BODY_BYTES)
                if path.startswith("/api/admin/lab/")
                else max_body_bytes
            )
            content_len = request.headers.get("content-length")
            if content_len is not None:
                try:
                    if int(content_len) > limit_bytes:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "Request payload too large"},
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header"},
                    )
            if request.method in ("POST", "PUT", "PATCH"):
                body = await request.body()
                if len(body) > limit_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request payload too large"},
                    )

            client_key = _client_key_from_request(request)
            if not limiter.allow(client_key):
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": "60"},
                    content={"detail": "Too many requests; please wait a moment and retry"},
                )
        return await call_next(request)

    # Register CORSMiddleware after _guard_api_requests so Starlette places it outermost
    # and CORS headers are still attached to 400/413/429 short-circuit error responses.
    allowed_origins = resolve_cors_origins(cors_origins)
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", "Accept"],
        )

    if mount_admin:
        login_limiter = _SlidingWindowRateLimiter(5, window_seconds=900.0)
        admin_allowed_origins = set(resolved_admin_cfg.cors_origins)

        @app.middleware("http")
        async def _admin_cors_and_security_headers(request: Request, call_next: Callable[[Request], Any]) -> Any:
            if not request.url.path.startswith("/api/admin/"):
                return await call_next(request)

            origin = (request.headers.get("origin") or "").strip().rstrip("/")
            if request.method == "OPTIONS":
                if origin and origin in admin_allowed_origins:
                    return Response(
                        status_code=200,
                        headers={
                            "Access-Control-Allow-Origin": origin,
                            "Access-Control-Allow-Credentials": "true",
                            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                            "Access-Control-Allow-Headers": "Content-Type, Accept, X-CSRF-Token",
                            "Vary": "Origin",
                            "Cache-Control": "no-store",
                        },
                    )
                return JSONResponse(status_code=403, content={"detail": "Admin origin not allowed"})

            response = await call_next(request)
            response.headers.setdefault("Cache-Control", "no-store")
            if origin and origin in admin_allowed_origins:
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
                response.headers["Vary"] = "Origin"
            return response

        def require_admin_session(request: Request) -> dict[str, Any]:
            if not resolved_admin_cfg.is_configured:
                raise HTTPException(status_code=401, detail="Admin authentication is not configured")
            token = request.cookies.get(ADMIN_SESSION_COOKIE, "")
            payload = verify_session_token(token, resolved_admin_cfg.session_secret)
            if not payload:
                raise HTTPException(status_code=401, detail="Admin session missing or expired")
            return payload

        def require_admin_csrf(
            request: Request,
            session: dict[str, Any] = Depends(require_admin_session),
        ) -> dict[str, Any]:
            supplied = (request.headers.get("x-csrf-token") or "").strip()
            if not supplied or not hmac.compare_digest(supplied, str(session["csrf"])):
                raise HTTPException(status_code=403, detail="Invalid or missing CSRF token")
            return session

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

    if mount_admin:
        @app.post("/api/admin/auth/login", response_model=AdminSessionResponse, include_in_schema=False)
        def admin_login(
            request: Request,
            response: Response,
            payload: AdminLoginRequest,
        ) -> AdminSessionResponse:
            if not resolved_admin_cfg.is_configured:
                raise HTTPException(status_code=503, detail="Admin authentication is not configured")
            client_key = _client_key_from_request(request)
            if not login_limiter.allow(client_key):
                raise HTTPException(
                    status_code=429,
                    headers={"Retry-After": "900"},
                    detail="Too many failed login attempts; wait 15 minutes and retry",
                )
            if not verify_password(payload.password, resolved_admin_cfg.password_hash):
                raise HTTPException(status_code=401, detail="Invalid admin password")
            login_limiter.reset(client_key)

            token, claims = create_session_token(
                resolved_admin_cfg.session_secret,
                ttl_seconds=resolved_admin_cfg.session_ttl_seconds,
            )
            response.set_cookie(
                key=ADMIN_SESSION_COOKIE,
                value=token,
                max_age=resolved_admin_cfg.session_ttl_seconds,
                path="/api/admin",
                httponly=True,
                secure=prod,
                samesite="none" if prod else "lax",
            )
            return AdminSessionResponse(
                authenticated=True,
                expires_at=int(claims["exp"]),
                csrf_token=str(claims["csrf"]),
            )

        @app.post("/api/admin/auth/logout", include_in_schema=False)
        def admin_logout(
            response: Response,
            _session: dict[str, Any] = Depends(require_admin_csrf),
        ) -> dict[str, bool]:
            response.delete_cookie(
                key=ADMIN_SESSION_COOKIE,
                path="/api/admin",
                httponly=True,
                secure=prod,
                samesite="none" if prod else "lax",
            )
            return {"authenticated": False}

        @app.get("/api/admin/auth/session", response_model=AdminSessionResponse, include_in_schema=False)
        def admin_session_status(
            session: dict[str, Any] = Depends(require_admin_session),
        ) -> AdminSessionResponse:
            return AdminSessionResponse(
                authenticated=True,
                expires_at=int(session["exp"]),
                csrf_token=str(session["csrf"]),
            )

        @app.get("/api/admin/overview", include_in_schema=False)
        def admin_overview(
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            kb = container.load_knowledge_base()
            entity_props = container.review_service.list_entity_proposals(status="pending")
            question_props = container.review_service.list_question_proposals(status="pending")
            weight_records = container.review_service.export_pending()["records"]
            return {
                "entities_count": len(kb.entities),
                "questions_count": len(kb.questions),
                "kb_version": int(kb.kb_version),
                "pending_entity_proposals": len(entity_props),
                "pending_question_proposals": len(question_props),
                "pending_weight_proposals": len(weight_records),
            }

        @app.get("/api/admin/proposals/entities", include_in_schema=False)
        def admin_list_entity_proposals(
            status_filter: Literal["pending", "approved", "rejected", "merged_existing", "all"] = Query(
                default="pending", alias="status"
            ),
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            arg = None if status_filter == "all" else status_filter
            items = container.review_service.list_entity_proposals(status=arg)
            return {"items": items, "count": len(items)}

        @app.post("/api/admin/proposals/entities/{proposal_id}/review", include_in_schema=False)
        def admin_review_entity_proposal(
            proposal_id: int,
            payload: EntityProposalReviewRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.review_service.review_entity_proposal(
                    proposal_id,
                    payload.decision,
                    target_entity_id=payload.target_entity_id,
                    name_override=payload.name_override,
                    description_override=payload.description_override,
                    note=payload.note,
                )
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.get("/api/admin/proposals/questions", include_in_schema=False)
        def admin_list_question_proposals(
            status_filter: Literal["pending", "approved", "rejected", "merged_existing", "all"] = Query(
                default="pending", alias="status"
            ),
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            arg = None if status_filter == "all" else status_filter
            items = container.review_service.list_question_proposals(status=arg)
            return {"items": items, "count": len(items)}

        @app.post("/api/admin/proposals/questions/{proposal_id}/review", include_in_schema=False)
        def admin_review_question_proposal(
            proposal_id: int,
            payload: QuestionProposalReviewRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.review_service.review_question_proposal(
                    proposal_id,
                    payload.decision,
                    target_question_id=payload.target_question_id,
                    text_override=payload.text_override,
                    note=payload.note,
                )
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.get("/api/admin/proposals/weights", include_in_schema=False)
        def admin_list_weight_proposals(
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            items = container.review_service.export_pending()["records"]
            return {"items": items, "count": len(items)}

        @app.post("/api/admin/proposals/weights/{proposal_id}/review", include_in_schema=False)
        def admin_review_weight_proposal(
            proposal_id: int,
            payload: WeightProposalReviewRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                res_status = container.review_service.review_proposal(
                    proposal_id,
                    payload.decision,
                    corrected_weight=payload.corrected_weight,
                    note=payload.note,
                    apply_mode=payload.apply_mode,
                    mark_not_applicable=payload.mark_not_applicable,
                )
                return {"status": res_status, "proposal_id": proposal_id}
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.get("/api/admin/lab/entities", include_in_schema=False)
        def admin_lab_entities(
            q: str = Query(default="", max_length=MAX_ENTITY_NAME_LEN),
            limit: int = Query(default=30, ge=1, le=100),
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            items = container.lab_service.search_entities(query=q, limit=limit)
            return {"items": items, "count": len(items)}

        @app.get("/api/admin/lab/entities/{entity_id}/answers", include_in_schema=False)
        def admin_lab_entity_answers(
            entity_id: int,
            filter_mode: Literal["all", "missing", "suspicious", "known"] = Query(
                default="all", alias="filter"
            ),
            q: str = Query(default="", max_length=MAX_QUESTION_TEXT_LEN),
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.lab_service.get_entity_answers(
                    entity_id, filter_mode=filter_mode, query=q
                )
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.post("/api/admin/lab/gemini/prompt", include_in_schema=False)
        def admin_lab_gemini_prompt(
            payload: GeminiPromptRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.lab_service.build_gemini_prompt(
                    mode=payload.mode,
                    entity_id=payload.entity_id,
                    entity_ids=payload.entity_ids,
                    question_ids=payload.question_ids,
                    include_existing=payload.include_existing,
                    max_questions=payload.max_questions,
                )
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.post("/api/admin/lab/gemini/parse", include_in_schema=False)
        def admin_lab_gemini_parse(
            payload: GeminiParseRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.lab_service.parse_and_validate_gemini_response(payload.raw_text)
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.post("/api/admin/lab/corrections/apply", include_in_schema=False)
        def admin_lab_apply_corrections(
            payload: LabApplyCorrectionsRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.lab_service.apply_corrections(
                    [c.model_dump() for c in payload.corrections],
                    reviewer_note=payload.reviewer_note,
                )
            except ValueError as exc:
                _raise_review_error(exc)
                raise

        @app.get("/api/admin/lab/quality", include_in_schema=False)
        def admin_lab_quality(
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            return container.lab_service.get_quality_report()

        @app.get("/api/admin/lab/history", include_in_schema=False)
        def admin_lab_history(
            limit: int = Query(default=100, ge=1, le=500),
            entity_id: int | None = Query(default=None),
            _session: dict[str, Any] = Depends(require_admin_session),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            return container.lab_service.list_history(limit=limit, entity_id=entity_id)

        @app.post("/api/admin/lab/history/{audit_id}/rollback", include_in_schema=False)
        def admin_lab_rollback(
            audit_id: int,
            payload: LabRollbackRequest,
            _session: dict[str, Any] = Depends(require_admin_csrf),
            container: BackendContainer = Depends(get_backend),
        ) -> dict[str, Any]:
            try:
                return container.lab_service.rollback_change(audit_id, note=payload.note)
            except ValueError as exc:
                _raise_review_error(exc)
                raise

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

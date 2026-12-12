"""Stateless backend game session service with lazy 30-minute abandonment."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import os
from typing import Any, Callable
import uuid

from db import DEFAULT_DB_PATH, IntegrityConstraintError, utc_now_iso
from engine import ANSWER_VALUES, KnowledgeBase, SessionEvaluator
import proposal_service
from repositories import UnitOfWork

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


def _as_uow(uow_or_db: Any) -> UnitOfWork:
    """Adapt legacy SQLiteDatabase or SqlClient callers to UnitOfWork without owning their connection."""
    if isinstance(uow_or_db, UnitOfWork):
        return uow_or_db
    from sqlite_repositories import SQLiteUnitOfWork

    return SQLiteUnitOfWork(uow_or_db)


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

    def get(self, uow_or_db: Any) -> KnowledgeBase:
        uow = _as_uow(uow_or_db)
        key = uow.cache_key
        version = uow.kb.get_kb_version()
        cached = self._entries.get(key)
        if cached is not None and cached[0] == version:
            return cached[1]
        snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
        kb = KnowledgeBase.from_data(snapshot)
        self._entries[key] = (kb.kb_version, kb)
        return kb

    def invalidate(self, cache_key_or_path: str | None = None) -> None:
        if cache_key_or_path is None:
            self._entries.clear()
            return
        self._entries.pop(cache_key_or_path, None)
        if ":" not in cache_key_or_path or os.path.isabs(cache_key_or_path):
            self._entries.pop(f"sqlite:{os.path.abspath(cache_key_or_path)}", None)


def finalize_stale_sessions(
    uow_or_db: Any,
    *,
    now_iso: str | None = None,
    timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
) -> int:
    """Atomically finalize in_progress sessions older than timeout_minutes."""
    now_dt = _parse_utc_iso(now_iso) if now_iso else datetime.now(timezone.utc)
    cutoff_iso = _format_utc_iso(now_dt - timedelta(minutes=timeout_minutes))
    uow = _as_uow(uow_or_db)
    tx_ctx = nullcontext(uow) if uow.in_transaction else uow.transaction("IMMEDIATE")
    with tx_ctx:
        return uow.sessions.finalize_stale_sessions(cutoff_iso=cutoff_iso)


class GameService:
    """Persistent, privacy-safe game lifecycle manager backed by UnitOfWork repositories."""

    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        *,
        uow_factory: Callable[[], UnitOfWork] | None = None,
        max_questions: int = DEFAULT_MAX_QUESTIONS,
        max_guesses: int = DEFAULT_MAX_GUESSES,
        inactivity_timeout_minutes: int = DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
        kb_cache: KnowledgeBaseCache | None = None,
    ):
        self.db_path = os.path.abspath(db_path)
        self._uow_factory = uow_factory
        self.max_questions = int(max_questions)
        self.max_guesses = int(max_guesses)
        self.inactivity_timeout_minutes = int(inactivity_timeout_minutes)
        self.kb_cache = kb_cache or KnowledgeBaseCache()

    def _open_uow(self) -> UnitOfWork:
        if self._uow_factory is not None:
            return self._uow_factory()
        from sqlite_repositories import SQLiteUnitOfWork

        return SQLiteUnitOfWork(self.db_path)

    @staticmethod
    def _require_bundle(uow: UnitOfWork, game_id: str) -> dict[str, Any]:
        bundle = uow.sessions.get_session_bundle(game_id)
        if bundle is None:
            raise GameNotFoundError(f"Game session not found: {game_id}")
        return bundle

    def _check_and_abandon_if_stale_in_tx(
        self,
        uow: UnitOfWork,
        session: dict[str, Any],
        now_iso: str,
    ) -> bool:
        """Abandon an expired session inside the current transaction and report whether it expired."""
        status = str(session["status"])
        last_activity = str(session["last_activity_at"])
        if status == "abandoned":
            raise SessionAbandonedError("Game session has already been abandoned")
        if status != "in_progress":
            return False

        now_dt = _parse_utc_iso(now_iso)
        last_dt = _parse_utc_iso(last_activity)
        if now_dt - last_dt > timedelta(minutes=self.inactivity_timeout_minutes):
            uow.sessions.abandon_session(str(session["id"]), ended_at=last_activity)
            return True
        return False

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
        kb: KnowledgeBase,
        bundle: dict[str, Any],
    ) -> dict[str, Any]:
        session = bundle["session"]
        game_id = str(session["id"])
        status = str(session["status"])
        active_answers = bundle["active_answers"]
        guesses = bundle["guesses"]
        submission = bundle["failed_submission"]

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
            "started_at": str(session["started_at"]),
            "last_activity_at": str(session["last_activity_at"]),
            "ended_at": session["ended_at"],
            "questions_count": int(session["questions_count"]),
            "max_questions": self.max_questions,
            "guesses_count": int(session["guesses_count"]),
            "max_guesses": self.max_guesses,
            "wrong_guesses_count": int(session["wrong_guesses_count"]),
            "final_guessed_entity_id": session["final_guessed_entity_id"],
            "final_guessed_entity_name": session["final_guessed_entity_name_snapshot"],
            "correct_entity_id": session["correct_entity_id"],
            "correct_entity_name": session["correct_entity_name_snapshot"],
            "submission_mode": str(session["submission_mode"]),
            "kb_version": int(session["kb_version"]),
            "source_channel": str(session["source_channel"]),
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

        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            if not kb.entities or not kb.questions:
                raise SessionStateError("Knowledge base has no entities or questions")

            with uow.transaction("IMMEDIATE"):
                uow.sessions.create_session(
                    game_id,
                    started_at=now,
                    kb_version=kb.kb_version,
                    source_channel=source_channel,
                )
                bundle = self._require_bundle(uow, game_id)
            return self._build_state_payload(kb, bundle)

    def get_session_state(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_uow() as uow:
            finalize_stale_sessions(
                uow,
                now_iso=now,
                timeout_minutes=self.inactivity_timeout_minutes,
            )
            kb = self.kb_cache.get(uow)
            bundle = self._require_bundle(uow, game_id)
            return self._build_state_payload(kb, bundle)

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

        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            qid = int(question_id)
            if qid not in kb.q_index:
                raise InvalidInputError(f"Unknown question_id: {question_id}")

            abandoned_by_timeout = False
            with uow.transaction("IMMEDIATE"):
                bundle = self._require_bundle(uow, game_id)
                session = bundle["session"]
                if self._check_and_abandon_if_stale_in_tx(uow, session, now):
                    abandoned_by_timeout = True
                else:
                    if session["status"] != "in_progress":
                        raise SessionStateError(
                            f"Cannot answer question while session is '{session['status']}'"
                        )

                    guesses = bundle["guesses"]
                    if any(g["outcome"] == "pending" for g in guesses):
                        raise SessionStateError(
                            "Respond to the current guess before answering more questions"
                        )

                    active_answers = bundle["active_answers"]
                    if any(a["question_id"] == qid for a in active_answers):
                        raise SessionStateError("This question has already been answered in this session")

                    eval_before = self._replay_from_records(kb, active_answers, guesses)
                    step_result = SessionEvaluator.apply_answer(
                        kb,
                        eval_before["probs"],
                        eval_before["rejected_entities"],
                        qid,
                        val,
                    )
                    q_text = kb.questions[kb.q_index[qid]][1]

                    try:
                        uow.sessions.record_answer(
                            game_id,
                            question_id=qid,
                            question_text_snapshot=q_text,
                            answer_value=val,
                            entropy_before=step_result["entropy_before"],
                            entropy_after=step_result["entropy_after"],
                            top_prob_after=step_result["top_prob_after"],
                            answered_at=now,
                        )
                    except IntegrityConstraintError as exc:
                        raise SessionStateError("Duplicate active question answer") from exc

                    new_q_count = len(active_answers) + 1
                    asked = set(eval_before["asked_questions"]) | {qid}
                    answers_map = dict(eval_before["session_answers"])
                    answers_map[qid] = val
                    new_probs = step_result["probs"]

                    wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                    last_wrong_step = (
                        int(wrong_guesses[-1]["questions_asked_so_far"]) if wrong_guesses else 0
                    )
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
                            updated = uow.sessions.update_session(
                                game_id,
                                status="lost",
                                ended_at=now,
                                last_activity_at=now,
                                questions_count=new_q_count,
                                require_in_progress=True,
                            )
                            if not updated:
                                raise SessionStateError("Session state changed concurrently")
                        else:
                            top = candidates[0]
                            second_prob = candidates[1][3] if len(candidates) > 1 else 0.0
                            margin = top[3] - second_prob
                            uow.sessions.record_guess(
                                game_id,
                                entity_id=top[0],
                                entity_name_snapshot=top[1],
                                entity_description_snapshot=top[2],
                                confidence_score=top[3],
                                margin_score=margin,
                                questions_asked_so_far=new_q_count,
                                guessed_at=now,
                            )
                            updated = uow.sessions.update_session(
                                game_id,
                                last_activity_at=now,
                                questions_count=new_q_count,
                                guesses_delta=1,
                                require_in_progress=True,
                            )
                            if not updated:
                                raise SessionStateError("Session state changed concurrently")
                    else:
                        updated = uow.sessions.update_session(
                            game_id,
                            last_activity_at=now,
                            questions_count=new_q_count,
                            require_in_progress=True,
                        )
                        if not updated:
                            raise SessionStateError("Session state changed concurrently")

                    updated_bundle = self._require_bundle(uow, game_id)

            if abandoned_by_timeout:
                raise SessionAbandonedError("Game session expired due to inactivity")
            return self._build_state_payload(kb, updated_bundle)

    def undo_last_step(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            abandoned_by_timeout = False
            with uow.transaction("IMMEDIATE"):
                bundle = self._require_bundle(uow, game_id)
                session = bundle["session"]
                if self._check_and_abandon_if_stale_in_tx(uow, session, now):
                    abandoned_by_timeout = True
                else:
                    if session["status"] != "in_progress":
                        raise SessionStateError(
                            f"Cannot undo while session is '{session['status']}'"
                        )

                    active_answers = bundle["active_answers"]
                    guesses = bundle["guesses"]
                    pending_guess = next((g for g in guesses if g["outcome"] == "pending"), None)

                    answer_id_to_undo: int | None = None
                    guess_id_to_undo: int | None = None
                    q_delta = 0
                    g_delta = 0
                    w_delta = 0

                    if pending_guess is not None:
                        guess_id_to_undo = int(pending_guess["id"])
                        g_delta = -1
                        if active_answers and pending_guess["questions_asked_so_far"] == len(active_answers):
                            answer_id_to_undo = int(active_answers[-1]["id"])
                            q_delta = -1
                    else:
                        wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                        if wrong_guesses and wrong_guesses[-1]["questions_asked_so_far"] == len(
                            active_answers
                        ):
                            guess_id_to_undo = int(wrong_guesses[-1]["id"])
                            g_delta = -1
                            w_delta = -1
                        elif active_answers:
                            answer_id_to_undo = int(active_answers[-1]["id"])
                            q_delta = -1
                        else:
                            raise SessionStateError("Nothing to undo in this session")

                    uow.sessions.apply_undo(
                        game_id,
                        answer_id_to_undo=answer_id_to_undo,
                        guess_id_to_undo=guess_id_to_undo,
                        q_delta=q_delta,
                        g_delta=g_delta,
                        w_delta=w_delta,
                        now_iso=now,
                    )
                    updated_bundle = self._require_bundle(uow, game_id)

            if abandoned_by_timeout:
                raise SessionAbandonedError("Game session expired due to inactivity")
            return self._build_state_payload(kb, updated_bundle)

    def respond_to_guess(
        self,
        game_id: str,
        is_correct: bool,
        *,
        end_now_on_wrong: bool = False,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            abandoned_by_timeout = False
            with uow.transaction("IMMEDIATE"):
                bundle = self._require_bundle(uow, game_id)
                session = bundle["session"]
                if self._check_and_abandon_if_stale_in_tx(uow, session, now):
                    abandoned_by_timeout = True
                else:
                    if session["status"] != "in_progress":
                        raise SessionStateError(
                            f"Cannot respond to guess while session is '{session['status']}'"
                        )

                    guesses = bundle["guesses"]
                    pending = next((g for g in guesses if g["outcome"] == "pending"), None)
                    if pending is None:
                        raise SessionStateError("No pending guess to respond to")

                    active_answers = bundle["active_answers"]

                    if is_correct:
                        uow.sessions.resolve_guess(
                            int(pending["id"]), outcome="correct", resolved_at=now
                        )
                        uow.sessions.update_session(
                            game_id,
                            status="won",
                            ended_at=now,
                            last_activity_at=now,
                            final_guessed_entity_id=pending["entity_id"],
                            final_guessed_entity_name=pending["entity_name"],
                            correct_entity_id=pending["entity_id"],
                            correct_entity_name=pending["entity_name"],
                            submission_mode="confirmed_guess",
                            require_in_progress=True,
                        )
                        if pending["entity_id"] is not None:
                            answers_map = {
                                a["question_id"]: a["answer_value"]
                                for a in active_answers
                                if a["question_id"] is not None
                            }
                            proposal_service.propose_weights_from_answers(
                                uow,
                                entity_id=pending["entity_id"],
                                answers=answers_map,
                                source="won_session",
                                game_id=game_id,
                                skip_matching_verified=True,
                            )
                    else:
                        uow.sessions.resolve_guess(
                            int(pending["id"]), outcome="wrong", resolved_at=now
                        )
                        pending["outcome"] = "wrong"
                        pending["resolved_at"] = now
                        new_wrong_count = int(session["wrong_guesses_count"]) + 1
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
                            uow.sessions.update_session(
                                game_id,
                                last_activity_at=now,
                                wrong_guesses_count=new_wrong_count,
                                require_in_progress=True,
                            )
                        else:
                            uow.sessions.update_session(
                                game_id,
                                status="lost",
                                ended_at=now,
                                last_activity_at=now,
                                wrong_guesses_count=new_wrong_count,
                                final_guessed_entity_id=pending["entity_id"],
                                final_guessed_entity_name=pending["entity_name"],
                                require_in_progress=True,
                            )

                    updated_bundle = self._require_bundle(uow, game_id)

            if abandoned_by_timeout:
                raise SessionAbandonedError("Game session expired due to inactivity")
            return self._build_state_payload(kb, updated_bundle)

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

        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            with uow.transaction("IMMEDIATE"):
                bundle = self._require_bundle(uow, game_id)
                session = bundle["session"]
                if session["status"] == "abandoned":
                    raise SessionAbandonedError("Cannot submit feedback for an abandoned session")
                if session["status"] != "lost":
                    raise SessionStateError(
                        "Failed-guess submission is only allowed after a lost round"
                    )
                if bundle["failed_submission"] is not None:
                    raise SessionStateError("Feedback has already been submitted for this round")

                guesses = bundle["guesses"]
                wrong_guesses = [g for g in guesses if g["outcome"] == "wrong"]
                last_wrong = wrong_guesses[-1] if wrong_guesses else (guesses[-1] if guesses else None)
                last_wrong_id = last_wrong["entity_id"] if last_wrong else None
                last_wrong_name = last_wrong["entity_name"] if last_wrong else None

                active_answers = bundle["active_answers"]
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
                            raise InvalidInputError(
                                "Distinguishing answers must be 0, 0.25, 0.75, or 1"
                            )

                if submission_type == "existing_entity":
                    if existing_entity_id is None:
                        raise InvalidInputError("existing_entity_id is required")
                    ent = uow.kb.get_entity(int(existing_entity_id))
                    if not ent:
                        raise InvalidInputError(
                            f"Selected entity does not exist: {existing_entity_id}"
                        )
                    e_id, e_name = int(ent["id"]), str(ent["name"])

                    try:
                        sub_id = uow.sessions.record_failed_submission(
                            game_id,
                            payload={
                                "submission_type": "existing_entity",
                                "existing_entity_id": e_id,
                                "existing_entity_name_snapshot": e_name,
                                "distinguishing_question": cleaned_dq,
                                "distinguishing_answer_for_target": float(target_answer)
                                if cleaned_dq
                                else None,
                                "distinguishing_answer_for_wrong": float(wrong_answer)
                                if cleaned_dq
                                else None,
                                "last_wrong_entity_id": last_wrong_id,
                                "last_wrong_entity_name_snapshot": last_wrong_name,
                                "created_at": now,
                            },
                        )
                    except IntegrityConstraintError as exc:
                        raise SessionStateError("Feedback has already been submitted for this round") from exc

                    uow.sessions.update_session(
                        game_id,
                        correct_entity_id=e_id,
                        correct_entity_name=e_name,
                        submission_mode="selected_existing",
                    )
                    proposal_service.propose_weights_from_answers(
                        uow,
                        entity_id=e_id,
                        answers=answers_map,
                        source="failed_existing_session",
                        game_id=game_id,
                        submission_id=sub_id,
                        skip_matching_verified=True,
                    )
                    if cleaned_dq:
                        proposal_service.create_question_proposal(
                            uow,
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

                    try:
                        sub_id = uow.sessions.record_failed_submission(
                            game_id,
                            payload={
                                "submission_type": "new_entity",
                                "proposed_name": cleaned_name,
                                "proposed_normalized_name": norm_name,
                                "proposed_description": cleaned_desc,
                                "distinguishing_question": cleaned_dq,
                                "distinguishing_answer_for_target": float(target_answer)
                                if cleaned_dq
                                else None,
                                "distinguishing_answer_for_wrong": float(wrong_answer)
                                if cleaned_dq
                                else None,
                                "last_wrong_entity_id": last_wrong_id,
                                "last_wrong_entity_name_snapshot": last_wrong_name,
                                "created_at": now,
                            },
                        )
                    except IntegrityConstraintError as exc:
                        raise SessionStateError("Feedback has already been submitted for this round") from exc

                    try:
                        ep_res = proposal_service.create_entity_proposal(
                            uow,
                            name=cleaned_name,
                            description=cleaned_desc,
                            answers=answers_map,
                            game_id=game_id,
                            submission_id=sub_id,
                            source="new_entity_session",
                        )
                    except ValueError as exc:
                        raise InvalidInputError(str(exc)) from exc

                    uow.sessions.update_session(
                        game_id,
                        correct_entity_id=None,
                        correct_entity_name=cleaned_name,
                        submission_mode="suggested_new",
                    )
                    if cleaned_dq:
                        proposal_service.create_question_proposal(
                            uow,
                            question_text=cleaned_dq,
                            target_entity_proposal_id=ep_res["entity_proposal_id"],
                            wrong_entity_id=last_wrong_id,
                            target_answer=float(target_answer),
                            wrong_answer=float(wrong_answer),
                            game_id=game_id,
                            submission_id=sub_id,
                            source="distinguishing_question",
                        )

                updated_bundle = self._require_bundle(uow, game_id)
            return self._build_state_payload(kb, updated_bundle)

    def abandon_session(self, game_id: str, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        with self._open_uow() as uow:
            kb = self.kb_cache.get(uow)
            with uow.transaction("IMMEDIATE"):
                bundle = self._require_bundle(uow, game_id)
                if bundle["session"]["status"] == "in_progress":
                    uow.sessions.abandon_session(game_id, ended_at=now, last_activity_at=now)
                updated_bundle = self._require_bundle(uow, game_id)
            return self._build_state_payload(kb, updated_bundle)

    def search_verified_entities(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        with self._open_uow() as uow:
            return uow.kb.search_entities(query=query, limit=limit)

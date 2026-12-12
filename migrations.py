"""Versioned, deterministic SQLite schema migrations for Akinator Clone."""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from typing import Callable, Sequence

from db import DEFAULT_DB_PATH, SQLiteDatabase, utc_now_iso


class MigrationError(RuntimeError):
    """Raised when schema migration, foreign-key, or integrity verification fails."""


@dataclass(frozen=True)
class MigrationStep:
    version: int
    name: str
    fn: Callable[[SQLiteDatabase], None]
    requires_fk_off: bool = False


def _table_exists(db: SQLiteDatabase, table_name: str) -> bool:
    row = db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return row is not None


def _v1_core_verified_knowledge_and_states(db: SQLiteDatabase) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            description TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT UNIQUE NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS weights (
            entity_id INTEGER,
            question_id INTEGER,
            weight REAL DEFAULT 0.5,
            count INTEGER DEFAULT 1,
            state TEXT NOT NULL DEFAULT 'known',
            PRIMARY KEY (entity_id, question_id),
            FOREIGN KEY (entity_id) REFERENCES entities(id),
            FOREIGN KEY (question_id) REFERENCES questions(id)
        )
    """)

    cols = {row[1] for row in db.fetchall("PRAGMA table_info(weights)")}
    if "state" not in cols:
        db.execute("ALTER TABLE weights ADD COLUMN state TEXT NOT NULL DEFAULT 'known'")
        db.execute("UPDATE weights SET state='unknown' WHERE weight IS NULL OR weight=0.5")
    else:
        db.execute(
            "UPDATE weights SET state='unknown' WHERE (weight IS NULL OR weight=0.5) AND state='known'"
        )

    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_weights_known_partial "
        "ON weights(entity_id, question_id) WHERE state = 'known'"
    )

    db.execute("""
        CREATE TABLE IF NOT EXISTS kb_meta (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
    """)
    db.execute(
        "INSERT OR IGNORE INTO kb_meta(id, version, updated_at) VALUES (1, 1, ?)",
        (utc_now_iso(),),
    )

    db.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            target_label_snapshot TEXT NOT NULL DEFAULT '',
            old_value TEXT NULL,
            new_value TEXT NULL,
            proposal_id INTEGER NULL,
            note TEXT NULL,
            created_at TEXT NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_log_created "
        "ON knowledge_audit_log(created_at, id)"
    )


def _v2_game_history_layer(db: SQLiteDatabase) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS game_sessions (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'in_progress'
                CHECK(status IN ('in_progress', 'won', 'lost', 'abandoned')),
            started_at TEXT NOT NULL,
            last_activity_at TEXT NOT NULL,
            ended_at TEXT NULL,
            questions_count INTEGER NOT NULL DEFAULT 0,
            guesses_count INTEGER NOT NULL DEFAULT 0,
            wrong_guesses_count INTEGER NOT NULL DEFAULT 0,
            final_guessed_entity_id INTEGER NULL
                REFERENCES entities(id) ON DELETE SET NULL,
            final_guessed_entity_name_snapshot TEXT NULL,
            correct_entity_id INTEGER NULL
                REFERENCES entities(id) ON DELETE SET NULL,
            correct_entity_name_snapshot TEXT NULL,
            submission_mode TEXT NOT NULL DEFAULT 'none'
                CHECK(submission_mode IN ('none', 'confirmed_guess', 'selected_existing', 'suggested_new')),
            kb_version INTEGER NOT NULL DEFAULT 1,
            source_channel TEXT NOT NULL DEFAULT 'web'
                CHECK(source_channel IN ('web', 'desktop'))
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS game_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id TEXT NOT NULL REFERENCES game_sessions(id) ON DELETE CASCADE,
            seq_no INTEGER NOT NULL,
            question_id INTEGER NULL REFERENCES questions(id) ON DELETE SET NULL,
            question_text_snapshot TEXT NOT NULL,
            answer_value REAL NOT NULL CHECK(answer_value IN (0.0, 0.25, 0.5, 0.75, 1.0)),
            is_undone INTEGER NOT NULL DEFAULT 0 CHECK(is_undone IN (0, 1)),
            entropy_before REAL NULL,
            entropy_after REAL NULL,
            top_prob_after REAL NULL,
            answered_at TEXT NOT NULL
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS game_guesses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id TEXT NOT NULL REFERENCES game_sessions(id) ON DELETE CASCADE,
            attempt_no INTEGER NOT NULL,
            entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
            entity_name_snapshot TEXT NOT NULL,
            entity_description_snapshot TEXT NOT NULL DEFAULT '',
            confidence_score REAL NOT NULL,
            margin_score REAL NOT NULL,
            questions_asked_so_far INTEGER NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'pending'
                CHECK(outcome IN ('pending', 'correct', 'wrong', 'undone', 'abandoned')),
            guessed_at TEXT NOT NULL,
            resolved_at TEXT NULL
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS failed_guess_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id TEXT NOT NULL UNIQUE REFERENCES game_sessions(id) ON DELETE CASCADE,
            submission_type TEXT NOT NULL CHECK(submission_type IN ('existing_entity', 'new_entity')),
            existing_entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
            existing_entity_name_snapshot TEXT NULL,
            proposed_name TEXT NULL,
            proposed_normalized_name TEXT NULL,
            proposed_description TEXT NULL,
            distinguishing_question TEXT NULL,
            distinguishing_answer_for_target REAL NULL
                CHECK(distinguishing_answer_for_target IS NULL OR distinguishing_answer_for_target IN (0.0, 0.25, 0.75, 1.0)),
            distinguishing_answer_for_wrong REAL NULL
                CHECK(distinguishing_answer_for_wrong IS NULL OR distinguishing_answer_for_wrong IN (0.0, 0.25, 0.75, 1.0)),
            last_wrong_entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
            last_wrong_entity_name_snapshot TEXT NULL,
            created_at TEXT NOT NULL
        )
    """)

    db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_status_activity ON game_sessions(status, last_activity_at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_status_started ON game_sessions(status, started_at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_correct_entity ON game_sessions(correct_entity_id, status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_answers_game_seq ON game_answers(game_id, is_undone, seq_no)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_answers_question ON game_answers(question_id, is_undone)")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_answers_active_unique "
        "ON game_answers(game_id, question_id) WHERE is_undone = 0 AND question_id IS NOT NULL"
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_guesses_game_attempt ON game_guesses(game_id, attempt_no)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_guesses_entity_outcome ON game_guesses(entity_id, outcome)")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_guesses_one_pending "
        "ON game_guesses(game_id) WHERE outcome = 'pending'"
    )


def _v3_proposal_isolation_and_rebuild(db: SQLiteDatabase) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS entity_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'rejected', 'merged_existing')),
            approved_entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
            first_game_id TEXT NULL REFERENCES game_sessions(id) ON DELETE SET NULL,
            submission_id INTEGER NULL REFERENCES failed_guess_submissions(id) ON DELETE SET NULL,
            reviewer_note TEXT NULL,
            created_at TEXT NOT NULL,
            reviewed_at TEXT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_entity_proposals_norm ON entity_proposals(normalized_name, status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_entity_proposals_status_created ON entity_proposals(status, created_at)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS question_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            normalized_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'rejected', 'merged_existing')),
            approved_question_id INTEGER NULL REFERENCES questions(id) ON DELETE SET NULL,
            first_game_id TEXT NULL REFERENCES game_sessions(id) ON DELETE SET NULL,
            submission_id INTEGER NULL REFERENCES failed_guess_submissions(id) ON DELETE SET NULL,
            reviewer_note TEXT NULL,
            created_at TEXT NOT NULL,
            reviewed_at TEXT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_question_proposals_norm ON question_proposals(normalized_text, status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_question_proposals_status_created ON question_proposals(status, created_at)")

    # SQLite 12-step table rebuild for knowledge_proposals (nullable FKs + ON DELETE SET NULL + snapshots)
    db.execute("DROP TABLE IF EXISTS knowledge_proposals_new")
    db.execute("""
        CREATE TABLE knowledge_proposals_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
            entity_proposal_id INTEGER NULL REFERENCES entity_proposals(id) ON DELETE CASCADE,
            entity_name_snapshot TEXT NOT NULL DEFAULT '',
            question_id INTEGER NULL REFERENCES questions(id) ON DELETE SET NULL,
            question_proposal_id INTEGER NULL REFERENCES question_proposals(id) ON DELETE CASCADE,
            question_text_snapshot TEXT NOT NULL DEFAULT '',
            proposed_weight REAL NOT NULL CHECK(proposed_weight >= 0 AND proposed_weight <= 1),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'rejected', 'superseded')),
            source TEXT NOT NULL DEFAULT 'game_session',
            session_id TEXT NULL,
            game_id TEXT NULL REFERENCES game_sessions(id) ON DELETE SET NULL,
            submission_id INTEGER NULL REFERENCES failed_guess_submissions(id) ON DELETE SET NULL,
            ai_verdict TEXT NULL,
            ai_confidence TEXT NULL,
            evidence TEXT NULL,
            reviewer_note TEXT NULL,
            created_at TEXT NOT NULL,
            reviewed_at TEXT NULL
        )
    """)

    if _table_exists(db, "knowledge_proposals"):
        existing_cols = {row[1] for row in db.fetchall("PRAGMA table_info(knowledge_proposals)")}
        if "entity_name_snapshot" in existing_cols and "question_text_snapshot" in existing_cols:
            db.execute("""
                INSERT INTO knowledge_proposals_new (
                    id, entity_id, entity_proposal_id, entity_name_snapshot,
                    question_id, question_proposal_id, question_text_snapshot,
                    proposed_weight, status, source, session_id, game_id, submission_id,
                    ai_verdict, ai_confidence, evidence, reviewer_note, created_at, reviewed_at
                )
                SELECT
                    kp.id,
                    kp.entity_id,
                    kp.entity_proposal_id,
                    COALESCE(NULLIF(kp.entity_name_snapshot, ''), (SELECT e.name FROM entities e WHERE e.id = kp.entity_id), ''),
                    kp.question_id,
                    kp.question_proposal_id,
                    COALESCE(NULLIF(kp.question_text_snapshot, ''), (SELECT q.text FROM questions q WHERE q.id = kp.question_id), ''),
                    kp.proposed_weight,
                    kp.status,
                    kp.source,
                    kp.session_id,
                    kp.game_id,
                    kp.submission_id,
                    kp.ai_verdict,
                    kp.ai_confidence,
                    kp.evidence,
                    kp.reviewer_note,
                    kp.created_at,
                    kp.reviewed_at
                FROM knowledge_proposals kp
            """)
        else:
            db.execute("""
                INSERT INTO knowledge_proposals_new (
                    id, entity_id, entity_proposal_id, entity_name_snapshot,
                    question_id, question_proposal_id, question_text_snapshot,
                    proposed_weight, status, source, session_id, game_id, submission_id,
                    ai_verdict, ai_confidence, evidence, reviewer_note, created_at, reviewed_at
                )
                SELECT
                    kp.id,
                    kp.entity_id,
                    NULL,
                    COALESCE((SELECT e.name FROM entities e WHERE e.id = kp.entity_id), ''),
                    kp.question_id,
                    NULL,
                    COALESCE((SELECT q.text FROM questions q WHERE q.id = kp.question_id), ''),
                    kp.proposed_weight,
                    kp.status,
                    kp.source,
                    kp.session_id,
                    NULL,
                    NULL,
                    kp.ai_verdict,
                    kp.ai_confidence,
                    kp.evidence,
                    kp.reviewer_note,
                    kp.created_at,
                    kp.reviewed_at
                FROM knowledge_proposals kp
            """)
        db.execute("DROP TABLE knowledge_proposals")

    db.execute("ALTER TABLE knowledge_proposals_new RENAME TO knowledge_proposals")
    db.execute("CREATE INDEX IF NOT EXISTS idx_proposals_status ON knowledge_proposals(status, created_at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_proposals_game ON knowledge_proposals(game_id)")
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_kp_require_target_insert
        BEFORE INSERT ON knowledge_proposals
        WHEN (NEW.entity_id IS NULL AND NEW.entity_proposal_id IS NULL)
          OR (NEW.question_id IS NULL AND NEW.question_proposal_id IS NULL)
        BEGIN
            SELECT RAISE(ABORT, 'knowledge_proposals requires entity and question target on insert');
        END
    """)


def _v4_admin_security_tables(db: SQLiteDatabase) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS admin_sessions (
            id TEXT PRIMARY KEY,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS admin_login_throttle (
            bucket_key TEXT PRIMARY KEY,
            failed_count INTEGER NOT NULL DEFAULT 0,
            lockout_count INTEGER NOT NULL DEFAULT 0,
            window_started_at TEXT NOT NULL,
            locked_until TEXT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_login_throttle_expires ON admin_login_throttle(expires_at)")


MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep(1, "v1_core_verified_knowledge_and_states", _v1_core_verified_knowledge_and_states),
    MigrationStep(2, "v2_game_history_layer", _v2_game_history_layer),
    MigrationStep(3, "v3_proposal_isolation_and_rebuild", _v3_proposal_isolation_and_rebuild, requires_fk_off=True),
    MigrationStep(4, "v4_admin_security_tables", _v4_admin_security_tables),
)


def _ensure_migrations_table(db: SQLiteDatabase) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
    """)


def get_applied_migrations(db_or_path: SQLiteDatabase | str) -> list[tuple[int, str, str]]:
    """Return applied (version, name, applied_at) rows ordered by version."""
    owns_db = isinstance(db_or_path, str)
    db = SQLiteDatabase(db_or_path) if owns_db else db_or_path
    try:
        if not _table_exists(db, "schema_migrations"):
            return []
        rows = db.fetchall("SELECT version, name, applied_at FROM schema_migrations ORDER BY version")
        return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]
    finally:
        if owns_db:
            db.close()


def apply_migrations(
    db_or_path: SQLiteDatabase | str,
    migrations: Sequence[MigrationStep] = MIGRATIONS,
    target_version: int | None = None,
) -> list[int]:
    """Apply pending schema migrations deterministically with FK and integrity verification."""
    owns_db = isinstance(db_or_path, str)
    db = SQLiteDatabase(db_or_path) if owns_db else db_or_path
    try:
        conn = db._require_conn()
        if conn.in_transaction:
            raise MigrationError("Migrations must not be invoked inside an active transaction")

        ordered = sorted(migrations, key=lambda m: m.version)
        seen_versions: set[int] = set()
        for step in ordered:
            if step.version in seen_versions:
                raise MigrationError(f"Duplicate migration version: {step.version}")
            seen_versions.add(step.version)

        _ensure_migrations_table(db)
        applied_rows = db.fetchall("SELECT version FROM schema_migrations ORDER BY version")
        applied_versions = {int(r[0]) for r in applied_rows}

        newly_applied: list[int] = []
        for step in ordered:
            if target_version is not None and step.version > target_version:
                continue
            if step.version in applied_versions:
                continue

            if step.requires_fk_off:
                db.set_foreign_keys(False)
            elif not db.get_foreign_keys_enabled():
                db.set_foreign_keys(True)

            try:
                with db.transaction("IMMEDIATE"):
                    step.fn(db)
                    db.execute(
                        "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                        (step.version, step.name, utc_now_iso()),
                    )
                    fk_violations = db.fetchall("PRAGMA foreign_key_check")
                    if fk_violations:
                        raise MigrationError(
                            f"Migration v{step.version} ({step.name}) failed foreign_key_check: {fk_violations}"
                        )
            except Exception as exc:
                if isinstance(exc, MigrationError):
                    raise
                raise MigrationError(f"Migration v{step.version} ({step.name}) failed: {exc}") from exc
            finally:
                if not db.get_foreign_keys_enabled():
                    db.set_foreign_keys(True)

            if not db.get_foreign_keys_enabled():
                raise MigrationError("Foreign keys failed to re-enable after migration")

            integrity = db.fetchall("PRAGMA integrity_check")
            if integrity != [("ok",)]:
                raise MigrationError(
                    f"Migration v{step.version} ({step.name}) failed integrity_check: {integrity}"
                )

            applied_versions.add(step.version)
            newly_applied.append(step.version)

        return newly_applied
    finally:
        if owns_db:
            db.close()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply versioned SQLite migrations to a specified database.")
    parser.add_argument("--db", required=True, help="Explicit path to target SQLite database.")
    parser.add_argument(
        "--allow-production-db",
        action="store_true",
        help="Required confirmation if targeting the default database.db path.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    target = os.path.abspath(args.db)
    if target == os.path.abspath(DEFAULT_DB_PATH) and not args.allow_production_db:
        print(
            "Refusing to migrate default database.db without --allow-production-db.",
            file=sys.stderr,
        )
        return 2
    applied = apply_migrations(target)
    print(f"Applied migrations to {target}: {applied}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Remote Turso database schema bootstrap, read-only KB seeding, and staging verification."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable

from db import IntegrityConstraintError, utc_now_iso
from hrana_client import HranaHttpClient, build_execute_request
from hrana_sql_client import HranaSqlClient

REQUIRED_TABLES: tuple[str, ...] = (
    "entities",
    "questions",
    "weights",
    "kb_meta",
    "knowledge_audit_log",
    "game_sessions",
    "game_answers",
    "game_guesses",
    "failed_guess_submissions",
    "entity_proposals",
    "question_proposals",
    "knowledge_proposals",
    "admin_sessions",
    "admin_login_throttle",
    "schema_migrations",
)

_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS entities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        description TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT UNIQUE NOT NULL
    )
    """,
    """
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
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_weights_known_partial
    ON weights(entity_id, question_id) WHERE state = 'known'
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_meta (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        version INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL
    )
    """,
    """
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
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_log_created ON knowledge_audit_log(created_at, id)",
    """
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
    """,
    """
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
    """,
    """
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
    """,
    """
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
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_status_activity ON game_sessions(status, last_activity_at)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_status_started ON game_sessions(status, started_at)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_correct_entity ON game_sessions(correct_entity_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_answers_game_seq ON game_answers(game_id, is_undone, seq_no)",
    "CREATE INDEX IF NOT EXISTS idx_answers_question ON game_answers(question_id, is_undone)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_answers_active_unique
    ON game_answers(game_id, question_id) WHERE is_undone = 0 AND question_id IS NOT NULL
    """,
    "CREATE INDEX IF NOT EXISTS idx_guesses_game_attempt ON game_guesses(game_id, attempt_no)",
    "CREATE INDEX IF NOT EXISTS idx_guesses_entity_outcome ON game_guesses(entity_id, outcome)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_guesses_one_pending
    ON game_guesses(game_id) WHERE outcome = 'pending'
    """,
    """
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
    """,
    "CREATE INDEX IF NOT EXISTS idx_entity_proposals_norm ON entity_proposals(normalized_name, status)",
    "CREATE INDEX IF NOT EXISTS idx_entity_proposals_status_created ON entity_proposals(status, created_at)",
    """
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
    """,
    "CREATE INDEX IF NOT EXISTS idx_question_proposals_norm ON question_proposals(normalized_text, status)",
    "CREATE INDEX IF NOT EXISTS idx_question_proposals_status_created ON question_proposals(status, created_at)",
    """
    CREATE TABLE IF NOT EXISTS knowledge_proposals (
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
    """,
    "CREATE INDEX IF NOT EXISTS idx_proposals_status ON knowledge_proposals(status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_proposals_game ON knowledge_proposals(game_id)",
    """
    CREATE TRIGGER IF NOT EXISTS trg_kp_require_target_insert
    BEFORE INSERT ON knowledge_proposals
    WHEN (NEW.entity_id IS NULL AND NEW.entity_proposal_id IS NULL)
      OR (NEW.question_id IS NULL AND NEW.question_proposal_id IS NULL)
    BEGIN
        SELECT RAISE(ABORT, 'knowledge_proposals requires entity and question target on insert');
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS admin_sessions (
        id TEXT PRIMARY KEY,
        csrf_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS admin_login_throttle (
        bucket_key TEXT PRIMARY KEY,
        failed_count INTEGER NOT NULL DEFAULT 0,
        lockout_count INTEGER NOT NULL DEFAULT 0,
        window_started_at TEXT NOT NULL,
        locked_until TEXT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_login_throttle_expires ON admin_login_throttle(expires_at)",
)

_MIGRATION_RECORDS: tuple[tuple[int, str], ...] = (
    (1, "v1_core_verified_knowledge_and_states"),
    (2, "v2_game_history_layer"),
    (3, "v3_proposal_isolation_and_rebuild"),
    (4, "v4_admin_security_tables"),
)


def apply_remote_schema(client: HranaSqlClient) -> list[int]:
    """Idempotently create the full V4 schema on a remote Turso database."""
    now = utc_now_iso()
    chunk_size = 15
    for idx in range(0, len(_SCHEMA_DDL), chunk_size):
        reqs = [build_execute_request("BEGIN IMMEDIATE", want_rows=False)]
        for stmt in _SCHEMA_DDL[idx : idx + chunk_size]:
            reqs.append(build_execute_request(stmt, want_rows=False))
        reqs.append(build_execute_request("COMMIT", want_rows=False))
        resp = client._transport.pipeline(reqs, track_autocommit=True)
        for item in resp.results:
            if item["type"] == "error":
                raise RuntimeError(f"Schema DDL failed: {item['error'].get('message')}")
        if resp.is_autocommit is not True:
            raise RuntimeError("Schema DDL left transaction open")

    meta_reqs = [
        build_execute_request("BEGIN IMMEDIATE", want_rows=False),
        build_execute_request(
            "INSERT OR IGNORE INTO kb_meta(id, version, updated_at) VALUES (1, 1, ?)",
            (now,),
            want_rows=False,
        ),
    ]
    for ver, name in _MIGRATION_RECORDS:
        meta_reqs.append(
            build_execute_request(
                "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (ver, name, now),
                want_rows=False,
            )
        )
    meta_reqs.append(build_execute_request("COMMIT", want_rows=False))
    meta_resp = client._transport.pipeline(meta_reqs, track_autocommit=True)
    for item in meta_resp.results:
        if item["type"] == "error":
            raise RuntimeError(f"Schema migration tracking failed: {item['error'].get('message')}")
    if meta_resp.is_autocommit is not True:
        raise RuntimeError("Schema migration tracking left transaction open")
    return [ver for ver, _ in _MIGRATION_RECORDS]


def _read_source_kb_readonly(sqlite_path: str) -> dict[str, Any]:
    abs_path = os.path.abspath(sqlite_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Source SQLite database not found: {abs_path}")
    uri = Path(abs_path).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    try:
        entities = [
            (int(r[0]), str(r[1]), "" if r[2] is None else str(r[2]))
            for r in conn.execute("SELECT id, name, description FROM entities ORDER BY id").fetchall()
        ]
        questions = [
            (int(r[0]), str(r[1]))
            for r in conn.execute("SELECT id, text FROM questions ORDER BY id").fetchall()
        ]
        w_cols = {row[1] for row in conn.execute("PRAGMA table_info(weights)").fetchall()}
        if "state" in w_cols:
            raw_weights = conn.execute(
                "SELECT entity_id, question_id, weight, count, state FROM weights ORDER BY entity_id, question_id"
            ).fetchall()
            weights = [
                (
                    int(eid),
                    int(qid),
                    float(w) if w is not None else 0.5,
                    int(cnt) if cnt is not None else 1,
                    ("unknown" if (w is None or float(w) == 0.5) and st == "known" else str(st)),
                )
                for eid, qid, w, cnt, st in raw_weights
            ]
        else:
            raw_weights = conn.execute(
                "SELECT entity_id, question_id, weight, count FROM weights ORDER BY entity_id, question_id"
            ).fetchall()
            weights = [
                (
                    int(eid),
                    int(qid),
                    float(w) if w is not None else 0.5,
                    int(cnt) if cnt is not None else 1,
                    "unknown" if (w is None or float(w) == 0.5) else "known",
                )
                for eid, qid, w, cnt in raw_weights
            ]
        kb_version = 1
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kb_meta'"
        ).fetchone()
        if has_meta:
            vrow = conn.execute("SELECT version FROM kb_meta WHERE id = 1").fetchone()
            if vrow is not None:
                kb_version = int(vrow[0])
    finally:
        conn.close()

    return {
        "entities": entities,
        "questions": questions,
        "weights": weights,
        "kb_version": kb_version,
    }


def _batch_insert(
    client: HranaSqlClient,
    table: str,
    columns: tuple[str, ...],
    rows: list[tuple[Any, ...]],
    *,
    rows_per_stmt: int = 180,
    stmts_per_tx: int = 5,
    transport_factory: Callable[[], HranaHttpClient] | None = None,
) -> None:
    if not rows:
        return
    cols_sql = ", ".join(columns)
    placeholder_row = "(" + ", ".join("?" for _ in columns) + ")"
    chunks = [rows[i : i + rows_per_stmt] for i in range(0, len(rows), rows_per_stmt)]
    total_txs = (len(chunks) + stmts_per_tx - 1) // stmts_per_tx
    if transport_factory is not None:
        # Send each batch as a single stateless baton=null pipeline (FK pragma + inserts + COMMIT + close)
        # so multi-KB uploads never hold an idle baton past Turso edge's 10s stream timeout.
        for tx_index, tx_start in enumerate(range(0, len(chunks), stmts_per_tx), start=1):
            tx_chunks = chunks[tx_start : tx_start + stmts_per_tx]
            reqs: list[dict[str, Any]] = [
                build_execute_request("PRAGMA foreign_keys = ON", want_rows=False),
                build_execute_request("BEGIN IMMEDIATE", want_rows=False),
            ]
            for batch in tx_chunks:
                values_sql = ", ".join(placeholder_row for _ in batch)
                flat_params: list[Any] = []
                for item in batch:
                    flat_params.extend(item)
                reqs.append(
                    build_execute_request(
                        f"INSERT OR IGNORE INTO {table} ({cols_sql}) VALUES {values_sql}",
                        flat_params,
                        want_rows=False,
                    )
                )
            reqs.append(build_execute_request("COMMIT", want_rows=False))
            reqs.append({"type": "close"})
            with transport_factory() as transport:
                resp = transport.pipeline(reqs, track_autocommit=False)
                for item in resp.results:
                    if item["type"] == "error":
                        raise RuntimeError(
                            f"Seed batch failed on {table}: {item['error'].get('message')}"
                        )
            done_rows = min(len(rows), (tx_start + stmts_per_tx) * rows_per_stmt)
            print(f"  seeded {table}: {done_rows}/{len(rows)} ({tx_index}/{total_txs})", flush=True)
        return

    for tx_start in range(0, len(chunks), stmts_per_tx):
        tx_chunks = chunks[tx_start : tx_start + stmts_per_tx]
        reqs = [build_execute_request("BEGIN IMMEDIATE", want_rows=False)]
        for batch in tx_chunks:
            values_sql = ", ".join(placeholder_row for _ in batch)
            flat_params = []
            for item in batch:
                flat_params.extend(item)
            reqs.append(
                build_execute_request(
                    f"INSERT OR IGNORE INTO {table} ({cols_sql}) VALUES {values_sql}",
                    flat_params,
                    want_rows=False,
                )
            )
        reqs.append(build_execute_request("COMMIT", want_rows=False))
        resp = client._transport.pipeline(reqs, track_autocommit=True)
        for item in resp.results:
            if item["type"] == "error":
                raise RuntimeError(
                    f"Seed batch failed on {table}: {item['error'].get('message')}"
                )
        if resp.is_autocommit is not True:
            raise RuntimeError(f"Seed batch left transaction open on {table}")


def seed_verified_kb_from_sqlite(
    client: HranaSqlClient,
    sqlite_path: str,
    *,
    rows_per_stmt: int = 180,
    stmts_per_tx: int = 5,
    transport_factory: Callable[[], HranaHttpClient] | None = None,
) -> dict[str, int]:
    """Read verified entities/questions/weights strictly read-only and seed into Turso."""
    source = _read_source_kb_readonly(sqlite_path)
    if int(client.fetchone("SELECT COUNT(*) FROM entities")[0]) != len(source["entities"]):  # type: ignore[index]
        _batch_insert(
            client,
            "entities",
            ("id", "name", "description"),
            source["entities"],
            rows_per_stmt=rows_per_stmt,
            stmts_per_tx=stmts_per_tx,
            transport_factory=transport_factory,
        )
    if int(client.fetchone("SELECT COUNT(*) FROM questions")[0]) != len(source["questions"]):  # type: ignore[index]
        _batch_insert(
            client,
            "questions",
            ("id", "text"),
            source["questions"],
            rows_per_stmt=rows_per_stmt,
            stmts_per_tx=stmts_per_tx,
            transport_factory=transport_factory,
        )
    existing_weight_cnt = int(client.fetchone("SELECT COUNT(*) FROM weights")[0])  # type: ignore[index]
    if existing_weight_cnt != len(source["weights"]):
        weights_to_insert = source["weights"]
        if existing_weight_cnt > 0:
            existing_pairs = {
                (int(r[0]), int(r[1]))
                for r in client.fetchall("SELECT entity_id, question_id FROM weights")
            }
            weights_to_insert = [
                w for w in source["weights"] if (w[0], w[1]) not in existing_pairs
            ]
        _batch_insert(
            client,
            "weights",
            ("entity_id", "question_id", "weight", "count", "state"),
            weights_to_insert,
            rows_per_stmt=rows_per_stmt,
            stmts_per_tx=stmts_per_tx,
            transport_factory=transport_factory,
        )

    count_client = client
    owns_count = False
    if transport_factory is not None:
        # Previous seed_client may have sat idle beyond Turso's 10s stream timeout during uploads
        sample = client
        count_client = HranaSqlClient(
            sample._transport.base_url,
            sample._auth_token,
            op_timeout=15.0,
            total_timeout=30.0,
        )
        owns_count = True
    try:
        remote_entities = int(count_client.fetchone("SELECT COUNT(*) FROM entities")[0])  # type: ignore[index]
        remote_questions = int(count_client.fetchone("SELECT COUNT(*) FROM questions")[0])  # type: ignore[index]
        remote_weights = int(count_client.fetchone("SELECT COUNT(*) FROM weights")[0])  # type: ignore[index]
    finally:
        if owns_count:
            count_client.close()

    expected = {
        "entities": len(source["entities"]),
        "questions": len(source["questions"]),
        "weights": len(source["weights"]),
    }
    actual = {
        "entities": remote_entities,
        "questions": remote_questions,
        "weights": remote_weights,
    }
    if actual != expected:
        raise RuntimeError(
            f"Seed verification mismatch: expected={expected}, remote={actual}"
        )
    return actual


def verify_remote_database(client: HranaSqlClient) -> dict[str, Any]:
    """Verify remote schema, foreign keys, and transaction rollback without leaving probe data."""
    fk_row = client.fetchone("PRAGMA foreign_keys")
    if not fk_row or int(fk_row[0]) != 1:
        raise RuntimeError(f"Expected PRAGMA foreign_keys = 1, got {fk_row!r}")

    fk_violations = client.fetchall("PRAGMA foreign_key_check")
    if fk_violations:
        raise RuntimeError(f"Remote database has foreign-key violations: {fk_violations}")

    table_rows = client.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    present_tables = {str(r[0]) for r in table_rows}
    missing = [t for t in REQUIRED_TABLES if t not in present_tables]
    if missing:
        raise RuntimeError(f"Remote database missing required tables: {missing}")

    probe_game_id = "__turso_verify_probe__"
    now = utc_now_iso()

    # Verify rollback cleanly undoes uncommitted writes
    class _RollbackProbe(Exception):
        pass

    try:
        with client.transaction("IMMEDIATE"):
            client.run(
                "INSERT INTO game_sessions(id, status, started_at, last_activity_at) "
                "VALUES (?, 'in_progress', ?, ?)",
                (probe_game_id, now, now),
            )
            raise _RollbackProbe()
    except _RollbackProbe:
        pass

    if client.fetchone("SELECT 1 FROM game_sessions WHERE id = ?", (probe_game_id,)) is not None:
        raise RuntimeError("Rollback verification failed: probe session persisted")

    # Verify FK constraint triggers IntegrityConstraintError
    fk_blocked = False
    try:
        with client.transaction("IMMEDIATE"):
            client.run(
                "INSERT INTO game_answers(game_id, seq_no, question_id, question_text_snapshot, "
                "answer_value, answered_at) VALUES (?, 1, 99999999, 'q', 1.0, ?)",
                ("__missing_parent_game__", now),
            )
    except IntegrityConstraintError:
        fk_blocked = True

    if not fk_blocked:
        raise RuntimeError("Foreign-key enforcement check did not reject orphan child insert")

    return {
        "foreign_keys_enabled": True,
        "foreign_key_violations": 0,
        "rollback_verified": True,
        "entities_count": int(client.fetchone("SELECT COUNT(*) FROM entities")[0]),  # type: ignore[index]
        "questions_count": int(client.fetchone("SELECT COUNT(*) FROM questions")[0]),  # type: ignore[index]
        "weights_count": int(client.fetchone("SELECT COUNT(*) FROM weights")[0]),  # type: ignore[index]
        "kb_version": int(client.fetchone("SELECT version FROM kb_meta WHERE id = 1")[0]),  # type: ignore[index]
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap and verify a remote Turso database")
    parser.add_argument("--apply-schema", action="store_true", help="Create V4 schema tables/indexes")
    parser.add_argument("--seed-from", type=str, default=None, help="Read-only local SQLite DB path to seed KB from")
    parser.add_argument("--verify-only", action="store_true", help="Run non-destructive remote DB verification")
    args = parser.parse_args(argv)

    if not (args.apply_schema or args.seed_from or args.verify_only):
        parser.error("Specify at least one of --apply-schema, --seed-from, or --verify-only")

    url = (os.environ.get("TURSO_DATABASE_URL") or "").strip()
    token = (os.environ.get("TURSO_AUTH_TOKEN") or "").strip()
    if not url or not token:
        print("ERROR: Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN environment variables.", file=sys.stderr)
        return 2

    def _make_client() -> HranaSqlClient:
        return HranaSqlClient(url, token, op_timeout=45.0, total_timeout=90.0)

    def _make_transport() -> HranaHttpClient:
        return HranaHttpClient(url, token, op_timeout=45.0, total_timeout=90.0)

    if args.apply_schema:
        with _make_client() as schema_client:
            applied = apply_remote_schema(schema_client)
            print(f"Schema ensured for versions: {applied}", flush=True)
    if args.seed_from:
        with _make_client() as seed_client:
            seeded = seed_verified_kb_from_sqlite(
                seed_client,
                args.seed_from,
                rows_per_stmt=4000,
                stmts_per_tx=1,
                transport_factory=_make_transport,
            )
            print(f"Seeded verified KB counts: {seeded}", flush=True)
    with _make_client() as verify_client:
        summary = verify_remote_database(verify_client)
        print(f"Verification OK: {summary}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

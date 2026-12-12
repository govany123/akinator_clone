"""SQLite database adapter and verified backup/restore helpers."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Protocol, Sequence, runtime_checkable

DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")
DEFAULT_DESKTOP_TEST_DB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "database_local_test.db",
)
_VALID_TX_MODES = frozenset({"DEFERRED", "IMMEDIATE", "EXCLUSIVE"})


def utc_now_iso() -> str:
    """Return canonical UTC ISO-8601 timestamp with microsecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_file_sha256(path: str) -> str:
    """Compute uppercase SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _readonly_uri(db_path: str) -> str:
    return Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"


class DatabaseError(RuntimeError):
    """Base backend-agnostic database error."""


class IntegrityConstraintError(DatabaseError):
    """Raised on foreign-key, unique, check, or trigger constraint violations."""


class OperationalLockError(DatabaseError):
    """Raised when a database lock or busy timeout occurs."""


class DatabaseConfigurationError(DatabaseError):
    """Raised when required connection/PRAGMA invariants fail verification."""


@dataclass(frozen=True)
class StatementResult:
    """Normalized execution result returned by SqlClient.run()."""

    rows: list[tuple[Any, ...]]
    rowcount: int
    lastrowid: int | None


@runtime_checkable
class SqlClient(Protocol):
    """Backend-agnostic SQL execution and transaction boundary."""

    @property
    def cache_key(self) -> str: ...

    @property
    def in_transaction(self) -> bool: ...

    def run(self, sql: str, params: Sequence[Any] = ()) -> StatementResult: ...

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None: ...

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]: ...

    def transaction(self, mode: str = "IMMEDIATE") -> AbstractContextManager["SqlClient"]: ...

    def close(self) -> None: ...


def _translate_sqlite_error(exc: sqlite3.Error) -> DatabaseError:
    if isinstance(exc, sqlite3.IntegrityError):
        return IntegrityConstraintError(str(exc))
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc).lower()
        if "locked" in msg or "busy" in msg:
            return OperationalLockError(str(exc))
    return DatabaseError(str(exc))


class SQLiteSqlClient:
    """SqlClient adapter over SQLiteDatabase without altering legacy SQLiteDatabase API."""

    def __init__(self, db_or_path: "SQLiteDatabase | str" = DEFAULT_DB_PATH, *, timeout: float = 15.0):
        if isinstance(db_or_path, SQLiteDatabase):
            self._db = db_or_path
            self._owns_db = False
        else:
            self._db = SQLiteDatabase(db_or_path, timeout=timeout)
            self._owns_db = True

    @property
    def cache_key(self) -> str:
        return f"sqlite:{self._db.db_path}"

    @property
    def in_transaction(self) -> bool:
        return bool(self._db._require_conn().in_transaction)

    def run(self, sql: str, params: Sequence[Any] = ()) -> StatementResult:
        try:
            cur = self._db.execute(sql, params)
            rows = cur.fetchall() if cur.description is not None else []
            lastrowid = int(cur.lastrowid) if (cur.description is None and cur.lastrowid) else None
            return StatementResult(rows=rows, rowcount=int(cur.rowcount), lastrowid=lastrowid)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None:
        try:
            return self._db.fetchone(sql, params)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        try:
            return self._db.fetchall(sql, params)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["SQLiteSqlClient"]:
        try:
            with self._db.transaction(mode):
                yield self
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def close(self) -> None:
        if self._owns_db:
            self._db.close()

    def __enter__(self) -> "SQLiteSqlClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class SQLiteDatabase:
    """Explicit-autocommit SQLite wrapper enforcing PRAGMA and transaction rules."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH, timeout: float = 15.0):
        self.db_path = os.path.abspath(db_path)
        self.conn: sqlite3.Connection | None = sqlite3.connect(
            self.db_path,
            timeout=timeout,
            isolation_level=None,
        )
        try:
            self.conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
            self.set_foreign_keys(True)
        except Exception:
            self.close()
            raise

    def _require_conn(self) -> sqlite3.Connection:
        if self.conn is None:
            raise RuntimeError("Database connection is closed")
        return self.conn

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        conn = self._require_conn()
        return conn.execute(sql, params)

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None:
        return self.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        return self.execute(sql, params).fetchall()

    def get_foreign_keys_enabled(self) -> bool:
        row = self.fetchone("PRAGMA foreign_keys")
        return bool(row and int(row[0]) == 1)

    def set_foreign_keys(self, enabled: bool) -> None:
        """Toggle PRAGMA foreign_keys strictly outside an active transaction."""
        conn = self._require_conn()
        if conn.in_transaction:
            raise RuntimeError("Cannot change PRAGMA foreign_keys inside an active transaction")
        target = 1 if enabled else 0
        conn.execute(f"PRAGMA foreign_keys = {'ON' if enabled else 'OFF'}")
        actual = self.fetchone("PRAGMA foreign_keys")
        if not actual or int(actual[0]) != target:
            raise RuntimeError(f"Failed to set PRAGMA foreign_keys={target}; got {actual}")

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["SQLiteDatabase"]:
        """Run an explicit non-nested transaction with automatic rollback on error."""
        conn = self._require_conn()
        tx_mode = mode.upper()
        if tx_mode not in _VALID_TX_MODES:
            raise ValueError(f"Unsupported transaction mode: {mode}")
        if conn.in_transaction:
            raise RuntimeError("Nested transactions are not supported")
        conn.execute(f"BEGIN {tx_mode}")
        try:
            yield self
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        else:
            if conn.in_transaction:
                conn.execute("COMMIT")

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def __enter__(self) -> "SQLiteDatabase":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


def _collect_schema_and_counts(conn: sqlite3.Connection) -> dict[str, Any]:
    table_rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    tables: dict[str, int] = {}
    for (table_name,) in table_rows:
        escaped = table_name.replace('"', '""')
        tables[table_name] = int(conn.execute(f'SELECT COUNT(*) FROM "{escaped}"').fetchone()[0])

    schema = conn.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    integrity = conn.execute("PRAGMA integrity_check").fetchall()
    fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()

    weight_states: list[tuple[Any, int]] = []
    if "weights" in tables:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(weights)").fetchall()}
        if "state" in cols:
            weight_states = conn.execute(
                "SELECT state, COUNT(*) FROM weights GROUP BY state ORDER BY state"
            ).fetchall()

    applied_migrations: list[tuple[int, str, str]] = []
    if "schema_migrations" in tables:
        applied_migrations = conn.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()

    return {
        "tables": tables,
        "schema": schema,
        "integrity_check": integrity,
        "foreign_key_violations": fk_violations,
        "weight_states": weight_states,
        "schema_migrations": applied_migrations,
    }


def inspect_sqlite_database(db_path: str) -> dict[str, Any]:
    """Read-only inspection of schema, counts, integrity, and foreign keys."""
    abs_path = os.path.abspath(db_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Database file not found: {abs_path}")

    conn = sqlite3.connect(_readonly_uri(abs_path), uri=True, timeout=15.0)
    try:
        info = _collect_schema_and_counts(conn)
    finally:
        conn.close()

    info["path"] = abs_path
    info["size_bytes"] = os.path.getsize(abs_path)
    info["sha256"] = compute_file_sha256(abs_path)
    return info


def _verify_backup_equivalence(source_info: dict[str, Any], target_info: dict[str, Any], label: str) -> None:
    if target_info["integrity_check"] != [("ok",)]:
        raise RuntimeError(f"{label} failed integrity_check: {target_info['integrity_check']}")
    if target_info["foreign_key_violations"]:
        raise RuntimeError(f"{label} has foreign-key violations: {target_info['foreign_key_violations']}")
    if source_info["tables"] != target_info["tables"]:
        raise RuntimeError(f"{label} table counts mismatch: {source_info['tables']} != {target_info['tables']}")
    if source_info["schema"] != target_info["schema"]:
        raise RuntimeError(f"{label} schema mismatch against source")


def create_verified_backup(source_path: str, backup_path: str, overwrite: bool = False) -> dict[str, Any]:
    """Create and verify a consistent SQLite snapshot using sqlite3.Connection.backup()."""
    abs_source = os.path.abspath(source_path)
    abs_backup = os.path.abspath(backup_path)
    if not os.path.exists(abs_source):
        raise FileNotFoundError(f"Source database not found: {abs_source}")
    if os.path.exists(abs_backup) and not overwrite:
        raise FileExistsError(f"Backup target already exists: {abs_backup}")

    backup_dir = os.path.dirname(abs_backup)
    os.makedirs(backup_dir, exist_ok=True)
    source_info = inspect_sqlite_database(abs_source)

    fd, tmp_path = tempfile.mkstemp(prefix=".bak_", suffix=".db", dir=backup_dir)
    os.close(fd)
    try:
        src = sqlite3.connect(_readonly_uri(abs_source), uri=True, timeout=15.0)
        dst = sqlite3.connect(tmp_path, timeout=15.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        backup_info = inspect_sqlite_database(tmp_path)
        _verify_backup_equivalence(source_info, backup_info, "Backup")
        os.replace(tmp_path, abs_backup)
        return inspect_sqlite_database(abs_backup)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def restore_verified_backup(backup_path: str, target_path: str) -> dict[str, Any]:
    """Restore a verified SQLite backup onto target_path atomically."""
    abs_backup = os.path.abspath(backup_path)
    abs_target = os.path.abspath(target_path)
    backup_info = inspect_sqlite_database(abs_backup)
    if backup_info["integrity_check"] != [("ok",)]:
        raise RuntimeError(f"Refusing restore from corrupt backup: {backup_info['integrity_check']}")
    if backup_info["foreign_key_violations"]:
        raise RuntimeError(f"Refusing restore from backup with FK violations: {backup_info['foreign_key_violations']}")

    target_dir = os.path.dirname(abs_target)
    os.makedirs(target_dir, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix=".restore_", suffix=".db", dir=target_dir)
    os.close(fd)
    try:
        src = sqlite3.connect(_readonly_uri(abs_backup), uri=True, timeout=15.0)
        dst = sqlite3.connect(tmp_path, timeout=15.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        restored_info = inspect_sqlite_database(tmp_path)
        _verify_backup_equivalence(backup_info, restored_info, "Restored database")

        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = abs_target + suffix
            if os.path.exists(sidecar):
                os.remove(sidecar)

        os.replace(tmp_path, abs_target)
        return inspect_sqlite_database(abs_target)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def prepare_desktop_testing_db(
    source_db_path: str = DEFAULT_DB_PATH,
    target_db_path: str = DEFAULT_DESKTOP_TEST_DB_PATH,
) -> str:
    """Ensure an isolated V3-migrated local desktop testing DB without mutating source_db_path."""
    abs_source = os.path.abspath(source_db_path)
    abs_target = os.path.abspath(target_db_path)
    if abs_source == abs_target:
        raise ValueError("Desktop testing DB path must be separate from source database.db")

    if not os.path.exists(abs_target):
        create_verified_backup(abs_source, abs_target)

    from migrations import apply_migrations

    apply_migrations(abs_target)
    return abs_target

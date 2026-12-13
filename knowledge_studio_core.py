"""Three-layer local workspace engine for Akinator Knowledge Studio.

Enforces strict separation:
1. Read-only Source DB: never opened read-write or modified.
2. Isolated Working Copy: backed-up copy where manual edits/merges run with
   pre-operation SQLite snapshots and post-operation integrity/FK checks.
3. Validated Approved Export: standalone DB file verified for integrity,
   foreign keys, and KnowledgeBase load compatibility before export.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from engine import KnowledgeBase
import kb_optimizer

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
PROTECTED_DB_PATHS = frozenset(
    os.path.normcase(os.path.abspath(os.path.join(PROJECT_ROOT, name)))
    for name in (
        "database.db",
        "database_backup.db",
        "database_before_v2.db",
        "database_local_test.db",
    )
)
ALLOWED_EDIT_WEIGHTS = (0.0, 0.25, 0.75, 1.0)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _is_same_or_protected_path(candidate_path: str, source_db_path: str) -> bool:
    norm = os.path.normcase(os.path.abspath(candidate_path))
    if norm == os.path.normcase(os.path.abspath(source_db_path)):
        return True
    return norm in PROTECTED_DB_PATHS


def _backup_sqlite(src_path: str, dst_path: str, *, source_readonly: bool = True) -> None:
    Path(dst_path).parent.mkdir(parents=True, exist_ok=True)
    if source_readonly:
        src = sqlite3.connect(Path(os.path.abspath(src_path)).as_uri() + "?mode=ro", uri=True, timeout=15.0)
        src.execute("PRAGMA query_only = ON")
    else:
        src = sqlite3.connect(src_path, timeout=15.0)
    try:
        tmp_path = f"{dst_path}.tmp"
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        dst = sqlite3.connect(tmp_path, timeout=15.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
        os.replace(tmp_path, dst_path)
    finally:
        src.close()


def _validate_sqlite(db_path: str) -> dict[str, Any]:
    conn = sqlite3.connect(Path(os.path.abspath(db_path)).as_uri() + "?mode=ro", uri=True, timeout=15.0)
    try:
        conn.execute("PRAGMA query_only = ON")
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        entities_cnt = int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
        questions_cnt = int(conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0])
        weights_cnt = int(conn.execute("SELECT COUNT(*) FROM weights").fetchone()[0])
    finally:
        conn.close()

    if integrity != "ok":
        raise ValueError(f"Database integrity check failed: {integrity}")
    if fk_rows:
        raise ValueError(f"Database foreign_key_check failed with {len(fk_rows)} violation(s)")

    return {
        "integrity": integrity,
        "foreign_key_violations": 0,
        "entities": entities_cnt,
        "questions": questions_cnt,
        "weights": weights_cnt,
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not exists:
        return set()
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _proposal_key_entity_dup(keep_id: int, merge_id: int) -> str:
    return f"dup_entity:{keep_id}:{merge_id}"


def _proposal_key_question_dup(keep_id: int, retire_id: int) -> str:
    return f"dup_question:{keep_id}:{retire_id}"


def _proposal_key_weight_norm(entity_id: int, question_id: int) -> str:
    return f"norm_weight:{entity_id}:{question_id}"


class KnowledgeStudioWorkspace:
    """Manages an isolated working copy, manual decisions, snapshots, rollback, and validated export."""

    def __init__(
        self,
        source_db_path: str,
        workspace_dir: str,
    ) -> None:
        self.source_db_path = os.path.abspath(source_db_path)
        if not os.path.exists(self.source_db_path):
            raise FileNotFoundError(f"Source database does not exist: {self.source_db_path}")

        self.workspace_dir = os.path.abspath(workspace_dir)
        self.working_db_path = os.path.join(self.workspace_dir, "working.db")
        self.state_path = os.path.join(self.workspace_dir, "studio_state.json")
        self.snapshots_dir = os.path.join(self.workspace_dir, "snapshots")
        self.exports_dir = os.path.join(self.workspace_dir, "exports")

        if _is_same_or_protected_path(self.working_db_path, self.source_db_path):
            raise ValueError("Working database path cannot match source or protected database paths")

        Path(self.workspace_dir).mkdir(parents=True, exist_ok=True)
        Path(self.snapshots_dir).mkdir(parents=True, exist_ok=True)
        Path(self.exports_dir).mkdir(parents=True, exist_ok=True)

        if not os.path.exists(self.working_db_path) or not os.path.exists(self.state_path):
            self._initialize_workspace()
        else:
            self._state = self._load_state()

    def _initialize_workspace(self) -> None:
        _backup_sqlite(self.source_db_path, self.working_db_path, source_readonly=True)
        validation = _validate_sqlite(self.working_db_path)
        src_sha = _file_sha256(self.source_db_path)
        baseline_snap = os.path.join(self.snapshots_dir, "rev_0000_baseline.db")
        _backup_sqlite(self.working_db_path, baseline_snap, source_readonly=True)

        self._state = {
            "source_db_path": self.source_db_path,
            "source_sha256": src_sha,
            "created_at": _utc_now_iso(),
            "next_rev": 1,
            "decisions": {},
            "history": [
                {
                    "revision_id": 0,
                    "action": "workspace_initialized",
                    "summary": f"Initialized isolated working copy from {os.path.basename(self.source_db_path)}",
                    "timestamp": _utc_now_iso(),
                    "snapshot_before": baseline_snap,
                    "rolled_back": False,
                    "stats": validation,
                }
            ],
        }
        self._save_state()

    def reset_workspace(self) -> dict[str, Any]:
        """Re-clone the read-only source DB into a fresh working copy."""
        self._initialize_workspace()
        return self.get_status()

    def _load_state(self) -> dict[str, Any]:
        return json.loads(Path(self.state_path).read_text(encoding="utf-8"))

    def _save_state(self) -> None:
        tmp = f"{self.state_path}.tmp"
        Path(tmp).write_text(json.dumps(self._state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _open_working_rw(self) -> sqlite3.Connection:
        if _is_same_or_protected_path(self.working_db_path, self.source_db_path):
            raise RuntimeError("Refusing write access to source or protected database")
        conn = sqlite3.connect(self.working_db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        if int(fk) != 1:
            conn.close()
            raise RuntimeError("Failed to enable PRAGMA foreign_keys = ON on working DB")
        return conn

    def _snapshot_before_mutation(self, rev_id: int) -> str:
        snap_path = os.path.join(self.snapshots_dir, f"rev_{rev_id:04d}_before.db")
        _backup_sqlite(self.working_db_path, snap_path, source_readonly=True)
        return snap_path

    def _bump_kb_version_if_present(self, conn: sqlite3.Connection) -> None:
        cols = _table_columns(conn, "kb_meta")
        if "version" in cols:
            conn.execute(
                "UPDATE kb_meta SET version = version + 1, updated_at = ? WHERE id = 1",
                (_utc_now_iso(),),
            )

    def _upsert_known_weight(
        self,
        conn: sqlite3.Connection,
        entity_id: int,
        question_id: int,
        weight: float,
        state: str = "known",
    ) -> None:
        cols = _table_columns(conn, "weights")
        now = _utc_now_iso()
        exists = conn.execute(
            "SELECT 1 FROM weights WHERE entity_id = ? AND question_id = ?",
            (entity_id, question_id),
        ).fetchone()
        if exists:
            sets = ["weight = ?"]
            params: list[Any] = [float(weight)]
            if "state" in cols:
                sets.append("state = ?")
                params.append(state)
            if "updated_at" in cols:
                sets.append("updated_at = ?")
                params.append(now)
            params.extend([entity_id, question_id])
            conn.execute(
                f"UPDATE weights SET {', '.join(sets)} WHERE entity_id = ? AND question_id = ?",
                params,
            )
            return

        insert_cols = ["entity_id", "question_id", "weight"]
        insert_vals: list[Any] = [entity_id, question_id, float(weight)]
        if "state" in cols:
            insert_cols.append("state")
            insert_vals.append(state)
        if "count" in cols:
            insert_cols.append("count")
            insert_vals.append(1)
        if "updated_at" in cols:
            insert_cols.append("updated_at")
            insert_vals.append(now)
        placeholders = ", ".join("?" for _ in insert_cols)
        conn.execute(
            f"INSERT INTO weights ({', '.join(insert_cols)}) VALUES ({placeholders})",
            insert_vals,
        )

    def _run_mutating_op(
        self,
        *,
        action: str,
        summary: str,
        fn: Any,
        proposal_key: str | None = None,
    ) -> dict[str, Any]:
        rev_id = int(self._state["next_rev"])
        snap_before = self._snapshot_before_mutation(rev_id)

        conn = self._open_working_rw()
        try:
            with conn:
                op_result = fn(conn)
                self._bump_kb_version_if_present(conn)
        except Exception:
            conn.close()
            _backup_sqlite(snap_before, self.working_db_path, source_readonly=True)
            raise
        conn.close()

        try:
            validation = _validate_sqlite(self.working_db_path)
        except Exception:
            _backup_sqlite(snap_before, self.working_db_path, source_readonly=True)
            raise

        self._state["next_rev"] = rev_id + 1
        if proposal_key:
            self._state["decisions"][proposal_key] = {
                "status": "approved",
                "revision_id": rev_id,
                "updated_at": _utc_now_iso(),
            }
        entry = {
            "revision_id": rev_id,
            "action": action,
            "summary": summary,
            "proposal_key": proposal_key,
            "timestamp": _utc_now_iso(),
            "snapshot_before": snap_before,
            "rolled_back": False,
            "details": op_result,
            "validation": validation,
        }
        self._state["history"].append(entry)
        self._save_state()
        return entry

    def get_status(self) -> dict[str, Any]:
        validation = _validate_sqlite(self.working_db_path)
        decisions = self._state.get("decisions", {})
        return {
            "layer_1_source_db": self.source_db_path,
            "layer_1_source_sha256": self._state.get("source_sha256"),
            "layer_2_working_db": self.working_db_path,
            "layer_3_exports_dir": self.exports_dir,
            "validation": validation,
            "approved_count": sum(1 for d in decisions.values() if d.get("status") == "approved"),
            "rejected_count": sum(1 for d in decisions.values() if d.get("status") == "rejected"),
            "revision_count": len(self._state.get("history", [])) - 1,
        }

    def get_analysis(self) -> dict[str, Any]:
        analysis = kb_optimizer.analyze_knowledge_base(self.working_db_path)
        decisions = self._state.get("decisions", {})

        for item in analysis["duplicate_entities"]:
            key = _proposal_key_entity_dup(item["keep_entity_id"], item["merge_entity_id"])
            item["proposal_key"] = key
            item["review_status"] = decisions.get(key, {}).get("status", "pending")

        for item in analysis["duplicate_questions"]:
            key = _proposal_key_question_dup(item["keep_question_id"], item["retire_question_id"])
            item["proposal_key"] = key
            item["review_status"] = decisions.get(key, {}).get("status", "pending")

        for item in analysis["suggested_corrections"]["weight_normalizations"]:
            key = _proposal_key_weight_norm(item["entity_id"], item["question_id"])
            item["proposal_key"] = key
            item["review_status"] = decisions.get(key, {}).get("status", "pending")

        analysis["studio_status"] = self.get_status()
        return analysis

    def reject_proposal(self, proposal_key: str, category: str, note: str = "") -> dict[str, Any]:
        if not proposal_key.strip():
            raise ValueError("proposal_key is required")
        rev_id = int(self._state["next_rev"])
        self._state["next_rev"] = rev_id + 1
        self._state["decisions"][proposal_key] = {
            "status": "rejected",
            "category": category,
            "note": note.strip(),
            "revision_id": rev_id,
            "updated_at": _utc_now_iso(),
        }
        entry = {
            "revision_id": rev_id,
            "action": "reject_proposal",
            "summary": f"Rejected {category} proposal ({proposal_key})",
            "proposal_key": proposal_key,
            "timestamp": _utc_now_iso(),
            "snapshot_before": None,
            "rolled_back": False,
            "details": {"category": category, "note": note.strip()},
        }
        self._state["history"].append(entry)
        self._save_state()
        return entry

    def unreject_proposal(self, proposal_key: str) -> dict[str, Any]:
        cur = self._state.get("decisions", {}).get(proposal_key)
        if cur and cur.get("status") == "rejected":
            del self._state["decisions"][proposal_key]
            self._save_state()
        return {"proposal_key": proposal_key, "status": "pending"}

    def preview_entity_merge(self, keep_id: int, merge_id: int) -> dict[str, Any]:
        if keep_id == merge_id:
            raise ValueError("keep_id and merge_id must be distinct")
        conn = sqlite3.connect(
            Path(self.working_db_path).as_uri() + "?mode=ro", uri=True, timeout=15.0
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            keep = conn.execute("SELECT id, name, description FROM entities WHERE id = ?", (keep_id,)).fetchone()
            merge = conn.execute("SELECT id, name, description FROM entities WHERE id = ?", (merge_id,)).fetchone()
            if not keep or not merge:
                raise ValueError("One or both entities do not exist in working DB")

            q_texts = {int(r["id"]): str(r["text"]) for r in conn.execute("SELECT id, text FROM questions").fetchall()}
            w_cols = _table_columns(conn, "weights")
            state_cond = "AND state = 'known'" if "state" in w_cols else ""
            keep_w = {
                int(r["question_id"]): float(r["weight"])
                for r in conn.execute(
                    f"SELECT question_id, weight FROM weights WHERE entity_id = ? {state_cond} AND weight IS NOT NULL AND weight != 0.5",
                    (keep_id,),
                ).fetchall()
            }
            merge_w = {
                int(r["question_id"]): float(r["weight"])
                for r in conn.execute(
                    f"SELECT question_id, weight FROM weights WHERE entity_id = ? {state_cond} AND weight IS NOT NULL AND weight != 0.5",
                    (merge_id,),
                ).fetchall()
            }

            transferable: list[dict[str, Any]] = []
            conflicts: list[dict[str, Any]] = []
            agreeing = 0
            for qid, mw in sorted(merge_w.items()):
                if qid not in keep_w:
                    transferable.append({"question_id": qid, "question_text": q_texts.get(qid, ""), "weight": mw})
                else:
                    kw = keep_w[qid]
                    if abs(kw - mw) >= 0.5:
                        conflicts.append({
                            "question_id": qid,
                            "question_text": q_texts.get(qid, ""),
                            "keep_weight": kw,
                            "merge_weight": mw,
                        })
                    else:
                        agreeing += 1

            fk_refs: dict[str, int] = {}
            for tbl, col in (
                ("knowledge_proposals", "entity_id"),
                ("game_sessions", "final_guessed_entity_id"),
                ("game_sessions", "correct_entity_id"),
                ("game_guesses", "entity_id"),
                ("failed_guess_submissions", "existing_entity_id"),
                ("entity_proposals", "approved_entity_id"),
            ):
                if col in _table_columns(conn, tbl):
                    cnt = int(conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {col} = ?", (merge_id,)).fetchone()[0])
                    if cnt:
                        fk_refs[f"{tbl}.{col}"] = cnt
        finally:
            conn.close()

        return {
            "keep_entity": {"id": int(keep["id"]), "name": str(keep["name"]), "description": str(keep["description"] or "")},
            "merge_entity": {"id": int(merge["id"]), "name": str(merge["name"]), "description": str(merge["description"] or "")},
            "stats": {
                "keep_known": len(keep_w),
                "merge_known": len(merge_w),
                "shared_known": len(set(keep_w) & set(merge_w)),
                "agreeing_known": agreeing,
                "transferable_count": len(transferable),
                "conflict_count": len(conflicts),
                "fk_references_to_repoint": fk_refs,
            },
            "transferable_weights": transferable,
            "conflicting_weights": conflicts,
        }

    def apply_entity_merge(
        self,
        keep_id: int,
        merge_id: int,
        *,
        proposal_key: str | None = None,
    ) -> dict[str, Any]:
        preview = self.preview_entity_merge(keep_id, merge_id)
        key = proposal_key or _proposal_key_entity_dup(keep_id, merge_id)

        def _op(conn: sqlite3.Connection) -> dict[str, Any]:
            transferred = 0
            for item in preview["transferable_weights"]:
                self._upsert_known_weight(conn, keep_id, int(item["question_id"]), float(item["weight"]), "known")
                transferred += 1

            # Re-point non-weight references safely before deleting merge_id
            kp_cols = _table_columns(conn, "knowledge_proposals")
            if "entity_id" in kp_cols:
                conn.execute("UPDATE knowledge_proposals SET entity_id = ? WHERE entity_id = ?", (keep_id, merge_id))
            for tbl, col in (
                ("game_sessions", "final_guessed_entity_id"),
                ("game_sessions", "correct_entity_id"),
                ("game_guesses", "entity_id"),
                ("failed_guess_submissions", "existing_entity_id"),
                ("failed_guess_submissions", "last_wrong_entity_id"),
                ("entity_proposals", "approved_entity_id"),
            ):
                if col in _table_columns(conn, tbl):
                    conn.execute(f"UPDATE {tbl} SET {col} = ? WHERE {col} = ?", (keep_id, merge_id))

            conn.execute("DELETE FROM weights WHERE entity_id = ?", (merge_id,))
            conn.execute("DELETE FROM entities WHERE id = ?", (merge_id,))
            return {
                "keep_id": keep_id,
                "merge_id": merge_id,
                "transferred_weights": transferred,
                "fk_repointed": preview["stats"]["fk_references_to_repoint"],
            }

        return self._run_mutating_op(
            action="merge_entity",
            summary=f"Merged entity [{merge_id}] {preview['merge_entity']['name']} into [{keep_id}] {preview['keep_entity']['name']}",
            fn=_op,
            proposal_key=key,
        )

    def preview_question_merge(self, keep_id: int, retire_id: int) -> dict[str, Any]:
        if keep_id == retire_id:
            raise ValueError("keep_id and retire_id must be distinct")
        conn = sqlite3.connect(
            Path(self.working_db_path).as_uri() + "?mode=ro", uri=True, timeout=15.0
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            keep = conn.execute("SELECT id, text FROM questions WHERE id = ?", (keep_id,)).fetchone()
            retire = conn.execute("SELECT id, text FROM questions WHERE id = ?", (retire_id,)).fetchone()
            if not keep or not retire:
                raise ValueError("One or both questions do not exist in working DB")

            e_names = {int(r["id"]): str(r["name"]) for r in conn.execute("SELECT id, name FROM entities").fetchall()}
            w_cols = _table_columns(conn, "weights")
            state_cond = "AND state = 'known'" if "state" in w_cols else ""
            keep_w = {
                int(r["entity_id"]): float(r["weight"])
                for r in conn.execute(
                    f"SELECT entity_id, weight FROM weights WHERE question_id = ? {state_cond} AND weight IS NOT NULL AND weight != 0.5",
                    (keep_id,),
                ).fetchall()
            }
            retire_w = {
                int(r["entity_id"]): float(r["weight"])
                for r in conn.execute(
                    f"SELECT entity_id, weight FROM weights WHERE question_id = ? {state_cond} AND weight IS NOT NULL AND weight != 0.5",
                    (retire_id,),
                ).fetchall()
            }

            transferable: list[dict[str, Any]] = []
            conflicts: list[dict[str, Any]] = []
            for eid, rw in sorted(retire_w.items()):
                if eid not in keep_w:
                    transferable.append({"entity_id": eid, "entity_name": e_names.get(eid, ""), "weight": rw})
                elif abs(keep_w[eid] - rw) >= 0.5:
                    conflicts.append({
                        "entity_id": eid,
                        "entity_name": e_names.get(eid, ""),
                        "keep_weight": keep_w[eid],
                        "retire_weight": rw,
                    })
        finally:
            conn.close()

        return {
            "keep_question": {"id": int(keep["id"]), "text": str(keep["text"])},
            "retire_question": {"id": int(retire["id"]), "text": str(retire["text"])},
            "stats": {
                "keep_known": len(keep_w),
                "retire_known": len(retire_w),
                "transferable_count": len(transferable),
                "conflict_count": len(conflicts),
            },
            "transferable_weights": transferable,
            "conflicting_weights": conflicts,
        }

    def apply_question_merge(
        self,
        keep_id: int,
        retire_id: int,
        *,
        proposal_key: str | None = None,
    ) -> dict[str, Any]:
        preview = self.preview_question_merge(keep_id, retire_id)
        key = proposal_key or _proposal_key_question_dup(keep_id, retire_id)

        def _op(conn: sqlite3.Connection) -> dict[str, Any]:
            transferred = 0
            for item in preview["transferable_weights"]:
                self._upsert_known_weight(conn, int(item["entity_id"]), keep_id, float(item["weight"]), "known")
                transferred += 1

            if "question_id" in _table_columns(conn, "knowledge_proposals"):
                conn.execute("UPDATE knowledge_proposals SET question_id = ? WHERE question_id = ?", (keep_id, retire_id))
            if "approved_question_id" in _table_columns(conn, "question_proposals"):
                conn.execute("UPDATE question_proposals SET approved_question_id = ? WHERE approved_question_id = ?", (keep_id, retire_id))
            ga_cols = _table_columns(conn, "game_answers")
            if "question_id" in ga_cols:
                if "is_undone" in ga_cols:
                    conn.execute(
                        "UPDATE game_answers SET question_id = ? WHERE question_id = ? "
                        "AND NOT EXISTS (SELECT 1 FROM game_answers g2 WHERE g2.game_id = game_answers.game_id AND g2.question_id = ? AND g2.is_undone = 0)",
                        (keep_id, retire_id, keep_id),
                    )
                    conn.execute("UPDATE game_answers SET question_id = NULL WHERE question_id = ?", (retire_id,))
                else:
                    conn.execute("UPDATE game_answers SET question_id = ? WHERE question_id = ?", (keep_id, retire_id))

            conn.execute("DELETE FROM weights WHERE question_id = ?", (retire_id,))
            conn.execute("DELETE FROM questions WHERE id = ?", (retire_id,))
            return {"keep_id": keep_id, "retire_id": retire_id, "transferred_weights": transferred}

        return self._run_mutating_op(
            action="merge_question",
            summary=f"Merged question Q{retire_id} into Q{keep_id}",
            fn=_op,
            proposal_key=key,
        )

    def set_entity_weight(
        self,
        entity_id: int,
        question_id: int,
        weight: float,
        state: str = "known",
        *,
        proposal_key: str | None = None,
    ) -> dict[str, Any]:
        if state not in ("known", "unknown"):
            raise ValueError("state must be 'known' or 'unknown'")
        w = float(weight)
        if state == "unknown":
            w = 0.5
        elif not any(abs(w - dv) < 1e-6 for dv in ALLOWED_EDIT_WEIGHTS):
            raise ValueError("known weight must be one of 0.0, 0.25, 0.75, 1.0")

        def _op(conn: sqlite3.Connection) -> dict[str, Any]:
            e_row = conn.execute("SELECT name FROM entities WHERE id = ?", (entity_id,)).fetchone()
            q_row = conn.execute("SELECT text FROM questions WHERE id = ?", (question_id,)).fetchone()
            if not e_row or not q_row:
                raise ValueError("Entity or question does not exist in working DB")
            self._upsert_known_weight(conn, entity_id, question_id, w, state)
            return {
                "entity_id": entity_id,
                "entity_name": str(e_row["name"]),
                "question_id": question_id,
                "weight": w,
                "state": state,
            }

        return self._run_mutating_op(
            action="update_weight",
            summary=f"Updated weight ({entity_id}, Q{question_id}) -> {w} ({state})",
            fn=_op,
            proposal_key=proposal_key,
        )

    def update_entity_metadata(self, entity_id: int, name: str, description: str = "") -> dict[str, Any]:
        cleaned_name = " ".join((name or "").split())
        cleaned_desc = " ".join((description or "").split())
        if not cleaned_name:
            raise ValueError("Entity name must not be empty")

        def _op(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute("SELECT id FROM entities WHERE id = ?", (entity_id,)).fetchone()
            if not row:
                raise ValueError("Entity does not exist in working DB")
            conn.execute(
                "UPDATE entities SET name = ?, description = ? WHERE id = ?",
                (cleaned_name, cleaned_desc, entity_id),
            )
            return {"entity_id": entity_id, "name": cleaned_name, "description": cleaned_desc}

        return self._run_mutating_op(
            action="update_entity_metadata",
            summary=f"Updated entity [{entity_id}] metadata -> {cleaned_name}",
            fn=_op,
        )

    def list_entities(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        conn = sqlite3.connect(
            Path(self.working_db_path).as_uri() + "?mode=ro", uri=True, timeout=15.0
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            w_cols = _table_columns(conn, "weights")
            known_expr = (
                "SUM(CASE WHEN w.state = 'known' AND w.weight IS NOT NULL AND w.weight != 0.5 THEN 1 ELSE 0 END)"
                if "state" in w_cols
                else "SUM(CASE WHEN w.weight IS NOT NULL AND w.weight != 0.5 THEN 1 ELSE 0 END)"
            )
            q = (query or "").strip().lower()
            if q:
                like = f"%{q}%"
                rows = conn.execute(
                    f"""
                    SELECT e.id, e.name, e.description, COALESCE({known_expr}, 0) AS known_count
                    FROM entities e
                    LEFT JOIN weights w ON w.entity_id = e.id
                    WHERE lower(e.name) LIKE ? OR lower(COALESCE(e.description, '')) LIKE ?
                    GROUP BY e.id, e.name, e.description
                    ORDER BY known_count ASC, e.id ASC
                    LIMIT ?
                    """,
                    (like, like, max(1, min(limit, 500))),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT e.id, e.name, e.description, COALESCE({known_expr}, 0) AS known_count
                    FROM entities e
                    LEFT JOIN weights w ON w.entity_id = e.id
                    GROUP BY e.id, e.name, e.description
                    ORDER BY known_count ASC, e.id ASC
                    LIMIT ?
                    """,
                    (max(1, min(limit, 500)),),
                ).fetchall()
        finally:
            conn.close()
        return [
            {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "description": str(r["description"] or ""),
                "known_count": int(r["known_count"] or 0),
            }
            for r in rows
        ]

    def get_entity_detail(self, entity_id: int, filter_state: str = "all") -> dict[str, Any]:
        conn = sqlite3.connect(
            Path(self.working_db_path).as_uri() + "?mode=ro", uri=True, timeout=15.0
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            ent = conn.execute("SELECT id, name, description FROM entities WHERE id = ?", (entity_id,)).fetchone()
            if not ent:
                raise ValueError(f"Entity {entity_id} not found in working DB")
            w_cols = _table_columns(conn, "weights")
            state_sel = "COALESCE(w.state, CASE WHEN w.weight IS NULL OR w.weight = 0.5 THEN 'unknown' ELSE 'known' END)" if "state" in w_cols else "CASE WHEN w.weight IS NULL OR w.weight = 0.5 THEN 'unknown' ELSE 'known' END"
            rows = conn.execute(
                f"""
                SELECT q.id AS question_id, q.text AS question_text,
                       COALESCE(w.weight, 0.5) AS weight,
                       {state_sel} AS state
                FROM questions q
                LEFT JOIN weights w ON w.question_id = q.id AND w.entity_id = ?
                ORDER BY CASE WHEN {state_sel} = 'known' THEN 0 ELSE 1 END, q.id ASC
                """,
                (entity_id,),
            ).fetchall()
        finally:
            conn.close()

        items = []
        known_total = 0
        for r in rows:
            st = str(r["state"])
            w = float(r["weight"])
            if st == "known" and w != 0.5:
                known_total += 1
            if filter_state == "known" and st != "known":
                continue
            if filter_state == "unknown" and st == "known":
                continue
            items.append({
                "question_id": int(r["question_id"]),
                "question_text": str(r["question_text"]),
                "weight": w,
                "state": st,
            })

        return {
            "entity": {
                "id": int(ent["id"]),
                "name": str(ent["name"]),
                "description": str(ent["description"] or ""),
                "known_count": known_total,
            },
            "questions": items,
        }

    def get_history(self) -> list[dict[str, Any]]:
        return list(reversed(self._state.get("history", [])))

    def rollback_to_revision(self, revision_id: int) -> dict[str, Any]:
        target_entry = next(
            (h for h in self._state.get("history", []) if int(h["revision_id"]) == int(revision_id)),
            None,
        )
        if not target_entry:
            raise ValueError(f"Revision {revision_id} not found")
        snap_path = target_entry.get("snapshot_before")
        if not snap_path or not os.path.exists(snap_path):
            raise ValueError(f"Revision {revision_id} does not have a database snapshot to roll back to")

        _backup_sqlite(snap_path, self.working_db_path, source_readonly=True)
        validation = _validate_sqlite(self.working_db_path)

        # Mark rolled-back DB revisions and revert their approval decisions cleanly
        for h in self._state.get("history", []):
            if int(h["revision_id"]) >= int(revision_id) and h.get("snapshot_before"):
                h["rolled_back"] = True
                pk = h.get("proposal_key")
                if pk and pk in self._state.get("decisions", {}):
                    if self._state["decisions"][pk].get("revision_id") == h["revision_id"]:
                        del self._state["decisions"][pk]

        new_rev = int(self._state["next_rev"])
        self._state["next_rev"] = new_rev + 1
        entry = {
            "revision_id": new_rev,
            "action": "rollback",
            "summary": f"Rolled back working copy to pre-revision #{revision_id} state",
            "proposal_key": None,
            "timestamp": _utc_now_iso(),
            "snapshot_before": snap_path,
            "rolled_back": False,
            "validation": validation,
        }
        self._state["history"].append(entry)
        self._save_state()
        return entry

    def export_approved_db(self, output_path: str | None = None) -> dict[str, Any]:
        if output_path is None or not str(output_path).strip():
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            target = os.path.join(self.exports_dir, f"database_approved_{ts}.db")
        else:
            target = os.path.abspath(str(output_path).strip())

        if _is_same_or_protected_path(target, self.source_db_path):
            raise ValueError("Refusing to overwrite source or protected database")
        if os.path.normcase(target) == os.path.normcase(os.path.abspath(self.working_db_path)):
            raise ValueError("Export output path must be separate from working.db")

        validation = _validate_sqlite(self.working_db_path)
        kb = KnowledgeBase.from_sqlite_path(self.working_db_path, load_known_only=True)
        if not kb.entities or not kb.questions:
            raise ValueError("Exported knowledge base has no entities or questions")

        _backup_sqlite(self.working_db_path, target, source_readonly=True)
        exported_validation = _validate_sqlite(target)
        sha = _file_sha256(target)

        rev_id = int(self._state["next_rev"])
        self._state["next_rev"] = rev_id + 1
        self._state["history"].append({
            "revision_id": rev_id,
            "action": "export_approved",
            "summary": f"Validated and exported approved DB to {os.path.basename(target)}",
            "proposal_key": None,
            "timestamp": _utc_now_iso(),
            "snapshot_before": None,
            "rolled_back": False,
            "details": {"output_path": target, "sha256": sha, "kb_version": kb.kb_version},
            "validation": exported_validation,
        })
        self._save_state()

        return {
            "output_path": target,
            "sha256": sha,
            "kb_version": kb.kb_version,
            "validation": exported_validation,
            "source_validation": validation,
        }

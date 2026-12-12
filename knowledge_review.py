"""Human-in-the-loop knowledge review and Gemini batch exchange."""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from db import utc_now_iso
import proposal_service
from repositories import UnitOfWork

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")
ANSWER_LABELS = {0.0: "لا", 0.25: "غالباً لا", 0.5: "غير متأكد", 0.75: "غالباً نعم", 1.0: "نعم"}

GEMINI_INSTRUCTIONS = """أنت مدقق معلومات لقاعدة بيانات لعبة تخمين شخصيات. راجع كل سجل اعتماداً على مصادر موثوقة، وخصوصاً المصادر الرسمية أو الأولية عند توفرها.
لا تخمّن. إذا كانت صياغة السؤال ملتبسة أو الدليل غير كافٍ فاستخدم verdict='uncertain'. لا تعتبر تكرار الإجابة دليلاً مستقلاً.
أعد JSON فقط بالشكل التالي:
{
  \"results\": [
    {
      \"proposal_id\": 123,
      \"verdict\": \"correct|incorrect|uncertain|ambiguous\",
      \"corrected_weight\": 0.0,
      \"confidence\": \"high|medium|low\",
      \"explanation\": \"سبب مختصر\",
      \"sources\": [{\"title\": \"اسم المصدر\", \"url\": \"https://...\"}]
    }
  ]
}
في حالة verdict='correct' اجعل corrected_weight مساوياً للقيمة المقترحة. في حالة incorrect ضع القيمة الصحيحة إن أمكن. لا تضع corrected_weight عند عدم التأكد.
"""


def connect(db_path=DB_NAME):
    import sqlite3

    conn = sqlite3.connect(db_path, timeout=15)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _has_table(conn, name):
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
        is not None
    )


def record_audit_and_bump_kb(
    conn_or_uow,
    *,
    action,
    target_type,
    target_id,
    target_label="",
    old_value=None,
    new_value=None,
    proposal_id=None,
    note="",
    bump_version=True,
    now=None,
):
    """Write an audit record and increment kb_meta.version for UnitOfWork or legacy sqlite3 callers."""
    ts = now or utc_now_iso()
    if isinstance(conn_or_uow, UnitOfWork):
        conn_or_uow.review.record_audit_and_bump_kb(
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            target_label=target_label,
            old_value=old_value,
            new_value=new_value,
            proposal_id=proposal_id,
            note=note,
            bump_version=bump_version,
            created_at=ts,
        )
        return

    conn = conn_or_uow
    if _has_table(conn, "knowledge_audit_log"):
        conn.execute(
            """
            INSERT INTO knowledge_audit_log (
                action, target_type, target_id, target_label_snapshot,
                old_value, new_value, proposal_id, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action,
                target_type,
                str(target_id),
                target_label,
                json.dumps(old_value, ensure_ascii=False) if old_value is not None else None,
                json.dumps(new_value, ensure_ascii=False) if new_value is not None else None,
                proposal_id,
                note or None,
                ts,
            ),
        )
    if bump_version and _has_table(conn, "kb_meta"):
        conn.execute(
            "INSERT OR IGNORE INTO kb_meta(id, version, updated_at) VALUES (1, 1, ?)",
            (ts,),
        )
        conn.execute(
            "UPDATE kb_meta SET version = version + 1, updated_at = ? WHERE id = 1",
            (ts,),
        )


class KnowledgeReviewService:
    """Backend-agnostic service for reviewing Layer-2 proposals and promoting to Layer-3."""

    def __init__(
        self,
        db_path: str = DB_NAME,
        *,
        uow_factory: Callable[[], UnitOfWork] | None = None,
        on_kb_changed: Callable[[str], None] | None = None,
    ):
        self.db_path = db_path
        self._uow_factory = uow_factory
        self._on_kb_changed = on_kb_changed

    def _notify_kb_changed(self, cache_key: str) -> None:
        if self._on_kb_changed is not None:
            self._on_kb_changed(cache_key)

    def _open_uow(self) -> UnitOfWork:
        if self._uow_factory is not None:
            return self._uow_factory()
        from sqlite_repositories import SQLiteUnitOfWork

        return SQLiteUnitOfWork(self.db_path)

    def export_pending(self) -> dict[str, Any]:
        with self._open_uow() as uow:
            items = uow.review.list_pending_weight_proposals(include_descriptions=True)
        records = []
        for item in items:
            weight = float(item["proposed_weight"])
            verdict = item["ai_verdict"]
            confidence = item["ai_confidence"]
            evidence = item["evidence"]
            records.append(
                {
                    "proposal_id": item["id"],
                    "entity": item["entity_name"],
                    "description": item.get("entity_description", ""),
                    "question": item["question_text"],
                    "proposed_answer": ANSWER_LABELS.get(weight, str(weight)),
                    "proposed_weight": weight,
                    "source": item["source"],
                    "created_at": item["created_at"],
                    "ai_review": (
                        {"verdict": verdict, "confidence": confidence, "evidence": evidence}
                        if verdict
                        else None
                    ),
                }
            )
        return {"schema_version": 1, "instructions": GEMINI_INSTRUCTIONS, "records": records}

    def get_pending(self) -> list[tuple[Any, ...]]:
        with self._open_uow() as uow:
            items = uow.review.list_pending_weight_proposals(include_descriptions=False)
        return [
            (
                item["id"],
                item["entity_name"],
                item["question_text"],
                item["proposed_weight"],
                item["source"],
                item["ai_verdict"],
                item["ai_confidence"],
                item["evidence"],
            )
            for item in items
        ]

    def import_gemini_payload(self, payload: Any) -> int:
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise ValueError("Expected a JSON object containing a 'results' array")

        updated = 0
        allowed = {"correct", "incorrect", "uncertain", "ambiguous"}
        with self._open_uow() as uow:
            with uow.transaction("IMMEDIATE"):
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    pid = item.get("proposal_id")
                    verdict = str(item.get("verdict", "uncertain")).lower()
                    if not isinstance(pid, int) or isinstance(pid, bool) or verdict not in allowed:
                        continue
                    corrected = item.get("corrected_weight")
                    if corrected is not None:
                        corrected = float(corrected)
                        if not 0.0 <= corrected <= 1.0:
                            continue
                    evidence_obj = {
                        "explanation": str(item.get("explanation", "")),
                        "sources": (
                            item.get("sources", [])
                            if isinstance(item.get("sources", []), list)
                            else []
                        ),
                        "corrected_weight": corrected,
                    }
                    if uow.review.update_weight_proposal_ai_review(
                        pid,
                        verdict=verdict,
                        confidence=str(item.get("confidence", "low")),
                        evidence_json=json.dumps(evidence_obj, ensure_ascii=False),
                    ):
                        updated += 1
        return updated

    def import_gemini_results(self, path: str) -> int:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        return self.import_gemini_payload(payload)

    def review_proposal(
        self,
        proposal_id: int,
        decision: str,
        corrected_weight: float | None = None,
        note: str = "",
        apply_mode: str = "merge",
        mark_not_applicable: bool = False,
    ) -> str:
        if decision not in {"approve", "reject", "defer"}:
            raise ValueError("decision must be approve, reject, or defer")
        if apply_mode not in {"merge", "set"}:
            raise ValueError("apply_mode must be 'merge' or 'set'")

        notify_key: str | None = None
        with self._open_uow() as uow:
            with uow.transaction("IMMEDIATE"):
                prop = uow.review.get_weight_proposal(int(proposal_id))
                if not prop:
                    raise ValueError("Proposal not found")
                entity_id = prop["entity_id"]
                question_id = prop["question_id"]
                proposed = prop["proposed_weight"]
                status = prop["status"]
                verdict = prop["ai_verdict"]
                label_snapshot = (
                    f"{prop.get('entity_name_snapshot', entity_id)} | "
                    f"{prop.get('question_text_snapshot', question_id)}"
                )
                if status != "pending":
                    raise ValueError("Proposal is no longer pending")

                if decision == "approve":
                    if entity_id is None or question_id is None:
                        raise ValueError(
                            "Cannot approve weight proposal until its parent entity and question proposals are approved"
                        )
                    if verdict in {"uncertain", "ambiguous"}:
                        raise ValueError(
                            "AI review is uncertain or ambiguous; this proposal needs further review"
                        )
                    if not mark_not_applicable and verdict == "incorrect" and corrected_weight is None:
                        raise ValueError(
                            "AI marked the proposal incorrect; provide a corrected value before approval"
                        )

                now = utc_now_iso()
                if decision == "approve":
                    existing = uow.kb.get_weight(int(entity_id), int(question_id))
                    old_val = (
                        {
                            "weight": (
                                float(existing["weight"])
                                if existing.get("weight") is not None
                                else None
                            ),
                            "count": int(existing["count"]),
                            "state": str(existing["state"]),
                        }
                        if existing
                        else None
                    )

                    if mark_not_applicable:
                        uow.review.upsert_verified_weight(
                            int(entity_id),
                            int(question_id),
                            weight=0.5,
                            count=1,
                            state="not_applicable",
                        )
                        new_val = {"weight": 0.5, "count": 1, "state": "not_applicable"}
                        action_name = "approve_weight_na"
                    else:
                        value = float(proposed if corrected_weight is None else corrected_weight)
                        if not 0.0 <= value <= 1.0 or value == 0.5:
                            raise ValueError(
                                "Approved knowledge must be a known value between 0 and 1, excluding 0.5"
                            )
                        if (
                            apply_mode == "merge"
                            and existing
                            and existing["state"] == "known"
                            and int(existing["count"]) > 0
                            and existing.get("weight") is not None
                        ):
                            old_count = int(existing["count"])
                            new_count = old_count + 1
                            merged = (float(existing["weight"]) * old_count + value) / new_count
                            uow.review.upsert_verified_weight(
                                int(entity_id),
                                int(question_id),
                                weight=merged,
                                count=new_count,
                                state="known",
                            )
                            new_val = {"weight": merged, "count": new_count, "state": "known"}
                        else:
                            uow.review.upsert_verified_weight(
                                int(entity_id),
                                int(question_id),
                                weight=value,
                                count=1,
                                state="known",
                            )
                            new_val = {"weight": value, "count": 1, "state": "known"}
                        action_name = "approve_weight"

                    record_audit_and_bump_kb(
                        uow,
                        action=action_name,
                        target_type="weight",
                        target_id=f"{entity_id}:{question_id}",
                        target_label=label_snapshot,
                        old_value=old_val,
                        new_value=new_val,
                        proposal_id=int(proposal_id),
                        note=note,
                        bump_version=True,
                        now=now,
                    )
                    status_value = "approved"
                    notify_key = uow.cache_key
                elif decision == "reject":
                    status_value = "rejected"
                else:
                    status_value = "pending"

                uow.review.update_weight_proposal_status(
                    int(proposal_id),
                    status=status_value,
                    reviewer_note=note,
                    reviewed_at=now if decision != "defer" else None,
                )
        if notify_key is not None:
            self._notify_kb_changed(notify_key)
        return status_value

    def review_entity_proposal(
        self,
        entity_proposal_id: int,
        decision: str,
        *,
        target_entity_id: int | None = None,
        name_override: str | None = None,
        description_override: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Human review for Layer-2 entity_proposals (approve, merge_existing, or reject)."""
        if decision not in {"approve", "merge_existing", "reject"}:
            raise ValueError("decision must be approve, merge_existing, or reject")

        notify_key: str | None = None
        with self._open_uow() as uow:
            with uow.transaction("IMMEDIATE"):
                prop = uow.proposals.get_entity_proposal(int(entity_proposal_id))
                if not prop:
                    raise ValueError("Entity proposal not found")
                prop_name = str(prop["name"])
                prop_desc = str(prop["description"])
                if prop["status"] != "pending":
                    raise ValueError("Entity proposal is no longer pending")

                now = utc_now_iso()
                approved_entity_id: int | None = None

                if decision == "approve":
                    final_name = " ".join(
                        (name_override if name_override is not None else prop_name).strip().split()
                    )
                    final_desc = " ".join(
                        (
                            description_override
                            if description_override is not None
                            else prop_desc
                        )
                        .strip()
                        .split()
                    )
                    if not final_name:
                        raise ValueError("Approved entity name cannot be empty")
                    norm_name = proposal_service.normalize_text(final_name)
                    existing = uow.kb.find_entity_by_name(norm_name)
                    if existing:
                        raise ValueError(
                            f"Entity '{existing['name']}' already exists (id={existing['id']}); use merge_existing instead"
                        )

                    approved_entity_id = uow.review.insert_verified_entity(final_name, final_desc)
                    uow.review.resolve_entity_proposal(
                        int(entity_proposal_id),
                        status="approved",
                        approved_entity_id=approved_entity_id,
                        entity_name_snapshot=final_name,
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=False,
                    )
                    record_audit_and_bump_kb(
                        uow,
                        action="approve_entity",
                        target_type="entity",
                        target_id=approved_entity_id,
                        target_label=final_name,
                        old_value=None,
                        new_value={"name": final_name, "description": final_desc},
                        proposal_id=int(entity_proposal_id),
                        note=note,
                        bump_version=True,
                        now=now,
                    )
                    final_status = "approved"
                    notify_key = uow.cache_key
                elif decision == "merge_existing":
                    if target_entity_id is None:
                        raise ValueError("target_entity_id is required for merge_existing")
                    ent = uow.kb.get_entity(int(target_entity_id))
                    if not ent:
                        raise ValueError("Target verified entity not found")
                    approved_entity_id, target_name = int(ent["id"]), str(ent["name"])
                    uow.review.resolve_entity_proposal(
                        int(entity_proposal_id),
                        status="merged_existing",
                        approved_entity_id=approved_entity_id,
                        entity_name_snapshot=target_name,
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=False,
                    )
                    record_audit_and_bump_kb(
                        uow,
                        action="merge_entity_proposal",
                        target_type="entity",
                        target_id=approved_entity_id,
                        target_label=target_name,
                        old_value={"proposed_name": prop_name},
                        new_value={"merged_into_entity_id": approved_entity_id},
                        proposal_id=int(entity_proposal_id),
                        note=note,
                        bump_version=False,
                        now=now,
                    )
                    final_status = "merged_existing"
                else:
                    uow.review.resolve_entity_proposal(
                        int(entity_proposal_id),
                        status="rejected",
                        approved_entity_id=None,
                        entity_name_snapshot="",
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=True,
                    )
                    final_status = "rejected"

        if notify_key is not None:
            self._notify_kb_changed(notify_key)
        return {"status": final_status, "approved_entity_id": approved_entity_id}

    def review_question_proposal(
        self,
        question_proposal_id: int,
        decision: str,
        *,
        target_question_id: int | None = None,
        text_override: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Human review for Layer-2 question_proposals (approve, merge_existing, or reject)."""
        if decision not in {"approve", "merge_existing", "reject"}:
            raise ValueError("decision must be approve, merge_existing, or reject")

        notify_key: str | None = None
        with self._open_uow() as uow:
            with uow.transaction("IMMEDIATE"):
                prop = uow.proposals.get_question_proposal(int(question_proposal_id))
                if not prop:
                    raise ValueError("Question proposal not found")
                prop_text = str(prop["text"])
                if prop["status"] != "pending":
                    raise ValueError("Question proposal is no longer pending")

                now = utc_now_iso()
                approved_question_id: int | None = None

                if decision == "approve":
                    final_text = " ".join(
                        (text_override if text_override is not None else prop_text).strip().split()
                    )
                    if not final_text:
                        raise ValueError("Approved question text cannot be empty")
                    norm_text = proposal_service.normalize_text(final_text)
                    existing = uow.kb.find_question_by_text(norm_text)
                    if existing:
                        raise ValueError(
                            f"Question '{existing['text']}' already exists (id={existing['id']}); use merge_existing instead"
                        )

                    approved_question_id = uow.review.insert_verified_question(final_text)
                    uow.review.resolve_question_proposal(
                        int(question_proposal_id),
                        status="approved",
                        approved_question_id=approved_question_id,
                        question_text_snapshot=final_text,
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=False,
                    )
                    record_audit_and_bump_kb(
                        uow,
                        action="approve_question",
                        target_type="question",
                        target_id=approved_question_id,
                        target_label=final_text,
                        old_value=None,
                        new_value={"text": final_text},
                        proposal_id=int(question_proposal_id),
                        note=note,
                        bump_version=True,
                        now=now,
                    )
                    final_status = "approved"
                    notify_key = uow.cache_key
                elif decision == "merge_existing":
                    if target_question_id is None:
                        raise ValueError("target_question_id is required for merge_existing")
                    qrow = uow.kb.get_question(int(target_question_id))
                    if not qrow:
                        raise ValueError("Target verified question not found")
                    approved_question_id, target_text = int(qrow["id"]), str(qrow["text"])
                    uow.review.resolve_question_proposal(
                        int(question_proposal_id),
                        status="merged_existing",
                        approved_question_id=approved_question_id,
                        question_text_snapshot=target_text,
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=False,
                    )
                    record_audit_and_bump_kb(
                        uow,
                        action="merge_question_proposal",
                        target_type="question",
                        target_id=approved_question_id,
                        target_label=target_text,
                        old_value={"proposed_text": prop_text},
                        new_value={"merged_into_question_id": approved_question_id},
                        proposal_id=int(question_proposal_id),
                        note=note,
                        bump_version=False,
                        now=now,
                    )
                    final_status = "merged_existing"
                else:
                    uow.review.resolve_question_proposal(
                        int(question_proposal_id),
                        status="rejected",
                        approved_question_id=None,
                        question_text_snapshot="",
                        reviewer_note=note,
                        reviewed_at=now,
                        reject_children=True,
                    )
                    final_status = "rejected"

        if notify_key is not None:
            self._notify_kb_changed(notify_key)
        return {"status": final_status, "approved_question_id": approved_question_id}

    def list_entity_proposals(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self._open_uow() as uow:
            return proposal_service.list_entity_proposals(uow, status=status)

    def list_question_proposals(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self._open_uow() as uow:
            return proposal_service.list_question_proposals(uow, status=status)


def export_pending(db_path=DB_NAME):
    return KnowledgeReviewService(db_path=db_path).export_pending()


def import_gemini_results(path, db_path=DB_NAME):
    return KnowledgeReviewService(db_path=db_path).import_gemini_results(path)


def review_proposal(
    proposal_id,
    decision,
    corrected_weight=None,
    note="",
    db_path=DB_NAME,
    apply_mode="merge",
    mark_not_applicable=False,
):
    return KnowledgeReviewService(db_path=db_path).review_proposal(
        proposal_id,
        decision,
        corrected_weight=corrected_weight,
        note=note,
        apply_mode=apply_mode,
        mark_not_applicable=mark_not_applicable,
    )


def review_entity_proposal(
    entity_proposal_id,
    decision,
    *,
    target_entity_id=None,
    name_override=None,
    description_override=None,
    note="",
    db_path=DB_NAME,
):
    """Human review for Layer-2 entity_proposals (approve, merge_existing, or reject)."""
    return KnowledgeReviewService(db_path=db_path).review_entity_proposal(
        entity_proposal_id,
        decision,
        target_entity_id=target_entity_id,
        name_override=name_override,
        description_override=description_override,
        note=note,
    )


def review_question_proposal(
    question_proposal_id,
    decision,
    *,
    target_question_id=None,
    text_override=None,
    note="",
    db_path=DB_NAME,
):
    """Human review for Layer-2 question_proposals (approve, merge_existing, or reject)."""
    return KnowledgeReviewService(db_path=db_path).review_question_proposal(
        question_proposal_id,
        decision,
        target_question_id=target_question_id,
        text_override=text_override,
        note=note,
    )


def list_entity_proposals(db_path=DB_NAME, status="pending"):
    return KnowledgeReviewService(db_path=db_path).list_entity_proposals(status=status)


def list_question_proposals(db_path=DB_NAME, status="pending"):
    return KnowledgeReviewService(db_path=db_path).list_question_proposals(status=status)


def get_pending(db_path=DB_NAME):
    return KnowledgeReviewService(db_path=db_path).get_pending()


class KnowledgeReviewWindow:
    def __init__(self, parent, db_path=DB_NAME):
        import tkinter as tk
        from tkinter import ttk, messagebox, filedialog
        self.tk, self.ttk = tk, ttk
        self.messagebox, self.filedialog = messagebox, filedialog
        self.db_path = db_path
        self.win = tk.Toplevel(parent)
        self.win.title("مراجعة المعرفة والتحقق منها")
        self.win.geometry("1000x620")
        self.win.configure(bg="#121212")
        self.selected_id = None
        self._build()
        self.refresh()

    def _build(self):
        tk = self.tk
        header = tk.Frame(self.win, bg="#1E1E2E", padx=12, pady=10)
        header.pack(fill="x")
        tk.Label(header, text="مركز مراجعة المعرفة", bg="#1E1E2E", fg="#00E5FF",
                 font=("Segoe UI", 14, "bold")).pack(side="right")
        actions = tk.Frame(self.win, bg="#121212", padx=10, pady=8)
        actions.pack(fill="x")
        tk.Button(actions, text="تصدير لـ Gemini", command=self.export_file,
                  bg="#455A64", fg="white", bd=0, padx=12, pady=7).pack(side="right", padx=4)
        tk.Button(actions, text="استيراد نتائج Gemini", command=self.import_file,
                  bg="#3949AB", fg="white", bd=0, padx=12, pady=7).pack(side="right", padx=4)
        tk.Button(actions, text="تحديث", command=self.refresh,
                  bg="#252538", fg="white", bd=0, padx=12, pady=7).pack(side="left", padx=4)

        body = tk.Frame(self.win, bg="#121212", padx=10, pady=5)
        body.pack(fill="both", expand=True)
        cols = ("id", "entity", "question", "answer", "ai", "confidence")
        self.tree = self.ttk.Treeview(body, columns=cols, show="headings", height=15)
        headings = {"id":"ID", "entity":"الشخصية", "question":"السؤال", "answer":"الإجابة المقترحة", "ai":"حكم Gemini", "confidence":"الثقة"}
        widths = {"id":55, "entity":150, "question":390, "answer":110, "ai":110, "confidence":90}
        for col in cols:
            self.tree.heading(col, text=headings[col])
            self.tree.column(col, width=widths[col], anchor="center")
        self.tree.pack(side="right", fill="both", expand=True)
        scroll = self.ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        self.detail = tk.Text(self.win, height=5, bg="#1E1E2E", fg="white", wrap="word", font=("Segoe UI", 9))
        self.detail.pack(fill="x", padx=12, pady=6)
        footer = tk.Frame(self.win, bg="#121212", padx=10, pady=8)
        footer.pack(fill="x")
        tk.Button(footer, text="اعتماد الإجابة المقترحة", command=lambda: self.decide("approve"),
                  bg="#2E7D32", fg="white", bd=0, padx=12, pady=8).pack(side="right", padx=4)
        tk.Button(footer, text="رفض المعلومة", command=lambda: self.decide("reject"),
                  bg="#C62828", fg="white", bd=0, padx=12, pady=8).pack(side="right", padx=4)
        tk.Button(footer, text="تأجيل", command=lambda: self.decide("defer"),
                  bg="#455A64", fg="white", bd=0, padx=12, pady=8).pack(side="right", padx=4)
        tk.Label(footer, text="اعتماد المعلومة يحتاج مراجعتك. التعديلات تسري في الجولة التالية.",
                 bg="#121212", fg="#FFD54F", font=("Segoe UI", 9)).pack(side="left")

    def refresh(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for row in get_pending(self.db_path):
            pid, name, question, weight, source, verdict, confidence, evidence = row
            label = ANSWER_LABELS.get(float(weight), str(weight))
            self.tree.insert("", "end", iid=str(pid), values=(pid, name, question, label, verdict or "لم يُراجع", confidence or "-"))
        self.selected_id = None
        self.detail.delete("1.0", "end")

    def on_select(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            return
        self.selected_id = int(selected[0])
        row = next((r for r in get_pending(self.db_path) if r[0] == self.selected_id), None)
        if row:
            self.detail.delete("1.0", "end")
            self.detail.insert("end", f"المصدر: {row[4]}\n")
            self.detail.insert("end", f"حكم Gemini: {row[5] or 'لم تتم المراجعة'} | الثقة: {row[6] or '-'}\n")
            self.detail.insert("end", row[7] or "لا توجد أدلة مرفقة بعد.")

    def decide(self, decision):
        if self.selected_id is None:
            self.messagebox.showwarning("اختيار مطلوب", "اختر معلومة من القائمة أولاً.", parent=self.win)
            return
        try:
            corrected_weight = None
            if decision == "approve":
                row = next((r for r in get_pending(self.db_path) if r[0] == self.selected_id), None)
                if row and row[5] in {"uncertain", "ambiguous"}:
                    raise ValueError("Gemini لم يحسم المعلومة. لا يمكن اعتمادها قبل مراجعة بشرية إضافية.")
                if row and row[5] == "incorrect":
                    evidence = json.loads(row[7] or "{}")
                    corrected_weight = evidence.get("corrected_weight")
                    if corrected_weight is None:
                        raise ValueError("Gemini قال إن الإجابة المقترحة خطأ ولم يقدم قيمة بديلة. ارفض الاقتراح أو راجعه يدوياً.")
            review_proposal(self.selected_id, decision, corrected_weight=corrected_weight, db_path=self.db_path)
            self.refresh()
        except Exception as exc:
            self.messagebox.showwarning("مراجعة مطلوبة", str(exc), parent=self.win)

    def export_file(self):
        path = self.filedialog.asksaveasfilename(parent=self.win, defaultextension=".json",
            filetypes=[("JSON", "*.json")], initialfile="gemini_review_batch.json")
        if not path:
            return
        payload = export_pending(self.db_path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        self.messagebox.showinfo("تم التصدير", f"تم تصدير {len(payload['records'])} اقتراح للمراجعة.", parent=self.win)

    def import_file(self):
        path = self.filedialog.askopenfilename(parent=self.win, filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            count = import_gemini_results(path, self.db_path)
            self.refresh()
            self.messagebox.showinfo("تم الاستيراد", f"تم استيراد نتائج {count} اقتراح. راجعها قبل الاعتماد.", parent=self.win)
        except Exception as exc:
            self.messagebox.showerror("ملف غير صالح", str(exc), parent=self.win)

"""Human-in-the-loop knowledge review and Gemini batch exchange."""
import json
import os
import sqlite3
from datetime import datetime, timezone

from db import SQLiteDatabase, utc_now_iso
import proposal_service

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


def _has_v3_proposal_columns(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(knowledge_proposals)").fetchall()}
    return "entity_proposal_id" in cols and "question_proposal_id" in cols


def record_audit_and_bump_kb(
    conn,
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
    """Write an audit record and increment kb_meta.version when V3 governance tables exist."""
    ts = now or utc_now_iso()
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


def export_pending(db_path=DB_NAME):
    conn = connect(db_path)
    if _has_v3_proposal_columns(conn):
        rows = conn.execute("""
            SELECT p.id,
                   COALESCE(e.name, ep.name, p.entity_name_snapshot, ''),
                   COALESCE(e.description, ep.description, ''),
                   COALESCE(q.text, qp.text, p.question_text_snapshot, ''),
                   p.proposed_weight, p.source, p.created_at,
                   p.ai_verdict, p.ai_confidence, p.evidence
            FROM knowledge_proposals p
            LEFT JOIN entities e ON e.id = p.entity_id
            LEFT JOIN entity_proposals ep ON ep.id = p.entity_proposal_id
            LEFT JOIN questions q ON q.id = p.question_id
            LEFT JOIN question_proposals qp ON qp.id = p.question_proposal_id
            WHERE p.status='pending'
            ORDER BY p.id
        """).fetchall()
    else:
        rows = conn.execute("""
            SELECT p.id, e.name, COALESCE(e.description,''), q.text, p.proposed_weight,
                   p.source, p.created_at, p.ai_verdict, p.ai_confidence, p.evidence
            FROM knowledge_proposals p
            JOIN entities e ON e.id=p.entity_id
            JOIN questions q ON q.id=p.question_id
            WHERE p.status='pending'
            ORDER BY p.id
        """).fetchall()
    conn.close()
    records = []
    for row in rows:
        pid, name, desc, question, weight, source, created, verdict, confidence, evidence = row
        records.append({
            "proposal_id": pid,
            "entity": name,
            "description": desc,
            "question": question,
            "proposed_answer": ANSWER_LABELS.get(float(weight), str(weight)),
            "proposed_weight": float(weight),
            "source": source,
            "created_at": created,
            "ai_review": {"verdict": verdict, "confidence": confidence, "evidence": evidence} if verdict else None,
        })
    return {"schema_version": 1, "instructions": GEMINI_INSTRUCTIONS, "records": records}


def import_gemini_results(path, db_path=DB_NAME):
    with open(path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise ValueError("Expected a JSON object containing a 'results' array")
    conn = connect(db_path)
    updated = 0
    allowed = {"correct", "incorrect", "uncertain", "ambiguous"}
    for item in results:
        if not isinstance(item, dict):
            continue
        pid = item.get("proposal_id")
        verdict = str(item.get("verdict", "uncertain")).lower()
        if not isinstance(pid, int) or verdict not in allowed:
            continue
        corrected = item.get("corrected_weight")
        if corrected is not None:
            corrected = float(corrected)
            if not 0.0 <= corrected <= 1.0:
                continue
        evidence_obj = {
            "explanation": str(item.get("explanation", "")),
            "sources": item.get("sources", []) if isinstance(item.get("sources", []), list) else [],
            "corrected_weight": corrected,
        }
        cur = conn.execute("""
            UPDATE knowledge_proposals
            SET ai_verdict=?, ai_confidence=?, evidence=?
            WHERE id=? AND status='pending'
        """, (verdict, str(item.get("confidence", "low")), json.dumps(evidence_obj, ensure_ascii=False), pid))
        updated += cur.rowcount
    conn.commit()
    conn.close()
    return updated


def review_proposal(
    proposal_id,
    decision,
    corrected_weight=None,
    note="",
    db_path=DB_NAME,
    apply_mode="merge",
    mark_not_applicable=False,
):
    if decision not in {"approve", "reject", "defer"}:
        raise ValueError("decision must be approve, reject, or defer")
    if apply_mode not in {"merge", "set"}:
        raise ValueError("apply_mode must be 'merge' or 'set'")
    conn = connect(db_path)
    try:
        has_v3 = _has_v3_proposal_columns(conn)
        if has_v3:
            row = conn.execute(
                """
                SELECT entity_id, question_id, proposed_weight, status, ai_verdict,
                       entity_name_snapshot, question_text_snapshot
                FROM knowledge_proposals WHERE id=?
                """,
                (proposal_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT entity_id, question_id, proposed_weight, status, ai_verdict
                FROM knowledge_proposals WHERE id=?
                """,
                (proposal_id,),
            ).fetchone()
        if not row:
            raise ValueError("Proposal not found")
        entity_id, question_id, proposed, status, verdict = row[:5]
        label_snapshot = f"{row[5]} | {row[6]}" if has_v3 else f"{entity_id}:{question_id}"
        if status != "pending":
            raise ValueError("Proposal is no longer pending")

        if decision == "approve":
            if entity_id is None or question_id is None:
                raise ValueError(
                    "Cannot approve weight proposal until its parent entity and question proposals are approved"
                )
            if verdict in {"uncertain", "ambiguous"}:
                raise ValueError("AI review is uncertain or ambiguous; this proposal needs further review")
            if not mark_not_applicable and verdict == "incorrect" and corrected_weight is None:
                raise ValueError("AI marked the proposal incorrect; provide a corrected value before approval")

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if decision == "approve":
            existing = conn.execute(
                "SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
                (entity_id, question_id),
            ).fetchone()
            old_val = (
                {"weight": float(existing[0]), "count": int(existing[1]), "state": str(existing[2])}
                if existing
                else None
            )

            if mark_not_applicable:
                conn.execute(
                    """
                    INSERT INTO weights(entity_id, question_id, weight, count, state)
                    VALUES (?, ?, 0.5, 1, 'not_applicable')
                    ON CONFLICT(entity_id, question_id) DO UPDATE SET
                        weight=0.5, count=1, state='not_applicable'
                    """,
                    (entity_id, question_id),
                )
                new_val = {"weight": 0.5, "count": 1, "state": "not_applicable"}
                action_name = "approve_weight_na"
            else:
                value = float(proposed if corrected_weight is None else corrected_weight)
                if not 0.0 <= value <= 1.0 or value == 0.5:
                    raise ValueError("Approved knowledge must be a known value between 0 and 1, excluding 0.5")
                if apply_mode == "merge" and existing and existing[2] == "known" and existing[1] > 0:
                    old_weight, old_count, _ = existing
                    new_count = int(old_count) + 1
                    merged = (float(old_weight) * int(old_count) + value) / new_count
                    conn.execute(
                        "UPDATE weights SET weight=?, count=?, state='known' WHERE entity_id=? AND question_id=?",
                        (merged, new_count, entity_id, question_id),
                    )
                    new_val = {"weight": merged, "count": new_count, "state": "known"}
                else:
                    conn.execute(
                        """
                        INSERT INTO weights(entity_id, question_id, weight, count, state)
                        VALUES (?, ?, ?, 1, 'known')
                        ON CONFLICT(entity_id, question_id) DO UPDATE SET
                            weight=excluded.weight, count=1, state='known'
                        """,
                        (entity_id, question_id, value),
                    )
                    new_val = {"weight": value, "count": 1, "state": "known"}
                action_name = "approve_weight"

            record_audit_and_bump_kb(
                conn,
                action=action_name,
                target_type="weight",
                target_id=f"{entity_id}:{question_id}",
                target_label=label_snapshot,
                old_value=old_val,
                new_value=new_val,
                proposal_id=proposal_id,
                note=note,
                bump_version=True,
                now=now,
            )
            status_value = "approved"
        elif decision == "reject":
            status_value = "rejected"
        else:
            status_value = "pending"

        conn.execute(
            "UPDATE knowledge_proposals SET status=?, reviewer_note=?, reviewed_at=? WHERE id=?",
            (status_value, note, now if decision != "defer" else None, proposal_id),
        )
        conn.commit()
        return status_value
    finally:
        conn.close()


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
    if decision not in {"approve", "merge_existing", "reject"}:
        raise ValueError("decision must be approve, merge_existing, or reject")

    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT name, description, status FROM entity_proposals WHERE id=?",
            (entity_proposal_id,),
        ).fetchone()
        if not row:
            raise ValueError("Entity proposal not found")
        prop_name, prop_desc, status = row
        if status != "pending":
            raise ValueError("Entity proposal is no longer pending")

        now = utc_now_iso()
        approved_entity_id = None

        if decision == "approve":
            final_name = " ".join((name_override if name_override is not None else prop_name).strip().split())
            final_desc = " ".join((description_override if description_override is not None else prop_desc).strip().split())
            if not final_name:
                raise ValueError("Approved entity name cannot be empty")
            norm_name = proposal_service.normalize_text(final_name)
            for eid, existing_name in conn.execute("SELECT id, name FROM entities").fetchall():
                if proposal_service.normalize_text(existing_name) == norm_name:
                    raise ValueError(
                        f"Entity '{existing_name}' already exists (id={eid}); use merge_existing instead"
                    )

            cur = conn.execute(
                "INSERT INTO entities(name, description) VALUES (?, ?)",
                (final_name, final_desc),
            )
            approved_entity_id = int(cur.lastrowid)
            conn.execute(
                """
                UPDATE entity_proposals
                SET status='approved', approved_entity_id=?, reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (approved_entity_id, note, now, entity_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET entity_id=?, entity_proposal_id=NULL, entity_name_snapshot=?
                WHERE entity_proposal_id=? AND status='pending'
                """,
                (approved_entity_id, final_name, entity_proposal_id),
            )
            record_audit_and_bump_kb(
                conn,
                action="approve_entity",
                target_type="entity",
                target_id=approved_entity_id,
                target_label=final_name,
                old_value=None,
                new_value={"name": final_name, "description": final_desc},
                proposal_id=entity_proposal_id,
                note=note,
                bump_version=True,
                now=now,
            )
            final_status = "approved"
        elif decision == "merge_existing":
            if target_entity_id is None:
                raise ValueError("target_entity_id is required for merge_existing")
            ent = conn.execute(
                "SELECT id, name FROM entities WHERE id=?",
                (int(target_entity_id),),
            ).fetchone()
            if not ent:
                raise ValueError("Target verified entity not found")
            approved_entity_id, target_name = int(ent[0]), str(ent[1])
            conn.execute(
                """
                UPDATE entity_proposals
                SET status='merged_existing', approved_entity_id=?, reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (approved_entity_id, note, now, entity_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET entity_id=?, entity_proposal_id=NULL, entity_name_snapshot=?
                WHERE entity_proposal_id=? AND status='pending'
                """,
                (approved_entity_id, target_name, entity_proposal_id),
            )
            record_audit_and_bump_kb(
                conn,
                action="merge_entity_proposal",
                target_type="entity",
                target_id=approved_entity_id,
                target_label=target_name,
                old_value={"proposed_name": prop_name},
                new_value={"merged_into_entity_id": approved_entity_id},
                proposal_id=entity_proposal_id,
                note=note,
                bump_version=False,
                now=now,
            )
            final_status = "merged_existing"
        else:
            conn.execute(
                """
                UPDATE entity_proposals
                SET status='rejected', reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (note, now, entity_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET status='rejected', reviewer_note=?, reviewed_at=?
                WHERE entity_proposal_id=? AND status='pending'
                """,
                (note or "Parent entity proposal rejected", now, entity_proposal_id),
            )
            final_status = "rejected"

        conn.commit()
        return {"status": final_status, "approved_entity_id": approved_entity_id}
    finally:
        conn.close()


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
    if decision not in {"approve", "merge_existing", "reject"}:
        raise ValueError("decision must be approve, merge_existing, or reject")

    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT text, status FROM question_proposals WHERE id=?",
            (question_proposal_id,),
        ).fetchone()
        if not row:
            raise ValueError("Question proposal not found")
        prop_text, status = row
        if status != "pending":
            raise ValueError("Question proposal is no longer pending")

        now = utc_now_iso()
        approved_question_id = None

        if decision == "approve":
            final_text = " ".join((text_override if text_override is not None else prop_text).strip().split())
            if not final_text:
                raise ValueError("Approved question text cannot be empty")
            norm_text = proposal_service.normalize_text(final_text)
            for qid, existing_text in conn.execute("SELECT id, text FROM questions").fetchall():
                if proposal_service.normalize_text(existing_text) == norm_text:
                    raise ValueError(
                        f"Question '{existing_text}' already exists (id={qid}); use merge_existing instead"
                    )

            cur = conn.execute("INSERT INTO questions(text) VALUES (?)", (final_text,))
            approved_question_id = int(cur.lastrowid)
            conn.execute(
                """
                UPDATE question_proposals
                SET status='approved', approved_question_id=?, reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (approved_question_id, note, now, question_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET question_id=?, question_proposal_id=NULL, question_text_snapshot=?
                WHERE question_proposal_id=? AND status='pending'
                """,
                (approved_question_id, final_text, question_proposal_id),
            )
            record_audit_and_bump_kb(
                conn,
                action="approve_question",
                target_type="question",
                target_id=approved_question_id,
                target_label=final_text,
                old_value=None,
                new_value={"text": final_text},
                proposal_id=question_proposal_id,
                note=note,
                bump_version=True,
                now=now,
            )
            final_status = "approved"
        elif decision == "merge_existing":
            if target_question_id is None:
                raise ValueError("target_question_id is required for merge_existing")
            qrow = conn.execute(
                "SELECT id, text FROM questions WHERE id=?",
                (int(target_question_id),),
            ).fetchone()
            if not qrow:
                raise ValueError("Target verified question not found")
            approved_question_id, target_text = int(qrow[0]), str(qrow[1])
            conn.execute(
                """
                UPDATE question_proposals
                SET status='merged_existing', approved_question_id=?, reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (approved_question_id, note, now, question_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET question_id=?, question_proposal_id=NULL, question_text_snapshot=?
                WHERE question_proposal_id=? AND status='pending'
                """,
                (approved_question_id, target_text, question_proposal_id),
            )
            record_audit_and_bump_kb(
                conn,
                action="merge_question_proposal",
                target_type="question",
                target_id=approved_question_id,
                target_label=target_text,
                old_value={"proposed_text": prop_text},
                new_value={"merged_into_question_id": approved_question_id},
                proposal_id=question_proposal_id,
                note=note,
                bump_version=False,
                now=now,
            )
            final_status = "merged_existing"
        else:
            conn.execute(
                """
                UPDATE question_proposals
                SET status='rejected', reviewer_note=?, reviewed_at=?
                WHERE id=?
                """,
                (note, now, question_proposal_id),
            )
            conn.execute(
                """
                UPDATE knowledge_proposals
                SET status='rejected', reviewer_note=?, reviewed_at=?
                WHERE question_proposal_id=? AND status='pending'
                """,
                (note or "Parent question proposal rejected", now, question_proposal_id),
            )
            final_status = "rejected"

        conn.commit()
        return {"status": final_status, "approved_question_id": approved_question_id}
    finally:
        conn.close()


def list_entity_proposals(db_path=DB_NAME, status="pending"):
    with SQLiteDatabase(db_path) as db:
        return proposal_service.list_entity_proposals(db, status=status)


def list_question_proposals(db_path=DB_NAME, status="pending"):
    with SQLiteDatabase(db_path) as db:
        return proposal_service.list_question_proposals(db, status=status)


def get_pending(db_path=DB_NAME):
    conn = connect(db_path)
    if _has_v3_proposal_columns(conn):
        rows = conn.execute("""
            SELECT p.id,
                   COALESCE(e.name, ep.name, p.entity_name_snapshot, ''),
                   COALESCE(q.text, qp.text, p.question_text_snapshot, ''),
                   p.proposed_weight, p.source,
                   p.ai_verdict, p.ai_confidence, p.evidence
            FROM knowledge_proposals p
            LEFT JOIN entities e ON e.id = p.entity_id
            LEFT JOIN entity_proposals ep ON ep.id = p.entity_proposal_id
            LEFT JOIN questions q ON q.id = p.question_id
            LEFT JOIN question_proposals qp ON qp.id = p.question_proposal_id
            WHERE p.status='pending' ORDER BY p.id
        """).fetchall()
    else:
        rows = conn.execute("""
            SELECT p.id, e.name, q.text, p.proposed_weight, p.source,
                   p.ai_verdict, p.ai_confidence, p.evidence
            FROM knowledge_proposals p
            JOIN entities e ON e.id=p.entity_id
            JOIN questions q ON q.id=p.question_id
            WHERE p.status='pending' ORDER BY p.id
        """).fetchall()
    conn.close()
    return rows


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

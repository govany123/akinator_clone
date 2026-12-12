"""Human-in-the-loop knowledge review and Gemini batch exchange."""
import json
import os
import sqlite3
from datetime import datetime, timezone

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


def export_pending(db_path=DB_NAME):
    conn = connect(db_path)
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


def review_proposal(proposal_id, decision, corrected_weight=None, note="", db_path=DB_NAME):
    if decision not in {"approve", "reject", "defer"}:
        raise ValueError("decision must be approve, reject, or defer")
    conn = connect(db_path)
    row = conn.execute("""
        SELECT entity_id, question_id, proposed_weight, status, ai_verdict
        FROM knowledge_proposals WHERE id=?
    """, (proposal_id,)).fetchone()
    if not row:
        conn.close()
        raise ValueError("Proposal not found")
    entity_id, question_id, proposed, status, verdict = row
    if status != "pending":
        conn.close()
        raise ValueError("Proposal is no longer pending")

    if decision == "approve" and verdict in {"uncertain", "ambiguous"}:
        conn.close()
        raise ValueError("AI review is uncertain or ambiguous; this proposal needs further review")
    if decision == "approve" and verdict == "incorrect" and corrected_weight is None:
        conn.close()
        raise ValueError("AI marked the proposal incorrect; provide a corrected value before approval")

    now = datetime.now(timezone.utc).isoformat()
    if decision == "approve":
        value = float(proposed if corrected_weight is None else corrected_weight)
        if not 0.0 <= value <= 1.0 or value == 0.5:
            conn.close()
            raise ValueError("Approved knowledge must be a known value between 0 and 1, excluding 0.5")
        existing = conn.execute("SELECT weight, count, state FROM weights WHERE entity_id=? AND question_id=?",
                                (entity_id, question_id)).fetchone()
        if existing and existing[2] == "known" and existing[1] > 0:
            old_weight, old_count, _ = existing
            merged = (float(old_weight) * int(old_count) + value) / (int(old_count) + 1)
            conn.execute("UPDATE weights SET weight=?, count=?, state='known' WHERE entity_id=? AND question_id=?",
                         (merged, int(old_count) + 1, entity_id, question_id))
        else:
            conn.execute("""
                INSERT INTO weights(entity_id, question_id, weight, count, state)
                VALUES (?, ?, ?, 1, 'known')
                ON CONFLICT(entity_id, question_id) DO UPDATE SET
                    weight=excluded.weight, count=1, state='known'
            """, (entity_id, question_id, value))
        status_value = "approved"
    elif decision == "reject":
        status_value = "rejected"
    else:
        status_value = "pending"
    conn.execute("""UPDATE knowledge_proposals SET status=?, reviewer_note=?, reviewed_at=? WHERE id=?""",
                 (status_value, note, now if decision != "defer" else None, proposal_id))
    conn.commit()
    conn.close()
    return status_value


def get_pending(db_path=DB_NAME):
    conn = connect(db_path)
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

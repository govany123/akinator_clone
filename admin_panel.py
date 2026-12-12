import os
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from knowledge_review import record_audit_and_bump_kb

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

class AdminPanelWindow:
    def __init__(self, parent, db_path=DB_NAME):
        self.db_path = db_path
        self.win = tk.Toplevel(parent)
        self.win.title("لوحة الأدمن - استكمال البيانات الناقصة")
        self.win.geometry("760x540")
        self.win.configure(bg="#121212")
        self.win.grab_set()

        self.selected_entity_id = None
        self.selected_entity_name = ""
        self.missing_questions = []
        self.current_q_idx = 0

        self.setup_ui()
        self.load_incomplete_entities()

    def setup_ui(self):
        # العنوان العلوي
        header = tk.Frame(self.win, bg="#1E1E2E", pady=10, padx=15)
        header.pack(fill="x")

        tk.Label(
            header,
            text="🛠️ لوحة الأدمن: مراجعة واستكمال الأسئلة غير المجابة (0.5 أو فارغة)",
            font=("Segoe UI", 12, "bold"),
            bg="#1E1E2E",
            fg="#00E5FF"
        ).pack(side="right")

        self.stats_lbl = tk.Label(
            header,
            text="",
            font=("Segoe UI", 9, "bold"),
            bg="#1E1E2E",
            fg="#FFD54F"
        )
        self.stats_lbl.pack(side="left")

        # تقسيم الشاشة: يمين (قائمة الشخصيات) - شمال (منطقة الإجابة)
        body = tk.Frame(self.win, bg="#121212")
        body.pack(fill="both", expand=True, padx=15, pady=15)

        # --- الجزء الأيمن: قائمة الشخصيات اللي ناقصها أسئلة ---
        right_frame = tk.Frame(body, bg="#1E1E2E", width=310)
        right_frame.pack(side="right", fill="y", padx=(10, 0))
        right_frame.pack_propagate(False)

        tk.Label(
            right_frame,
            text="اختر شخصية لاستكمال أسئلتها:",
            font=("Segoe UI", 10, "bold"),
            bg="#1E1E2E",
            fg="#BB86FC"
        ).pack(pady=(10, 5))

        # شريط بحث سريع
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *args: self.filter_list())
        search_entry = tk.Entry(
            right_frame,
            textvariable=self.search_var,
            font=("Segoe UI", 10),
            bg="#252538",
            fg="white",
            insertbackground="white",
            bd=0,
            justify="right"
        )
        search_entry.pack(fill="x", padx=10, pady=(0, 8), ipady=4)

        list_container = tk.Frame(right_frame, bg="#1E1E2E")
        list_container.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        scrollbar = tk.Scrollbar(list_container)
        scrollbar.pack(side="left", fill="y")

        self.entity_listbox = tk.Listbox(
            list_container,
            font=("Segoe UI", 9, "bold"),
            bg="#161622",
            fg="#FFFFFF",
            selectbackground="#00E5FF",
            selectforeground="#121212",
            bd=0,
            justify="right",
            yscrollcommand=scrollbar.set
        )
        self.entity_listbox.pack(side="right", fill="both", expand=True)
        scrollbar.config(command=self.entity_listbox.yview)
        self.entity_listbox.bind("<<ListboxSelect>>", self.on_select_entity)

        # --- الجزء الأيسر: كارت الأسئلة الناقصة ---
        left_frame = tk.Frame(body, bg="#1E1E2E")
        left_frame.pack(side="left", fill="both", expand=True)

        self.entity_title_lbl = tk.Label(
            left_frame,
            text="👈 اختر شخصية من القائمة على اليمين",
            font=("Segoe UI", 12, "bold"),
            bg="#1E1E2E",
            fg="#00E5FF",
            wraplength=380
        )
        self.entity_title_lbl.pack(pady=(20, 5), padx=10)

        self.q_counter_lbl = tk.Label(
            left_frame,
            text="",
            font=("Segoe UI", 9, "bold"),
            bg="#1E1E2E",
            fg="#AAAAAA"
        )
        self.q_counter_lbl.pack(pady=(0, 15))

        self.q_text_lbl = tk.Label(
            left_frame,
            text="هنا هيظهر لك كل سؤال مش متجاوب للشخصية عشان تقيمه بسرعة",
            font=("Segoe UI", 13, "bold"),
            bg="#252538",
            fg="white",
            wraplength=360,
            pady=20,
            padx=15
        )
        self.q_text_lbl.pack(fill="x", padx=20, pady=10)

        # أزرار التقييم
        self.ans_frame = tk.Frame(left_frame, bg="#1E1E2E")
        self.ans_frame.pack(pady=10)

        buttons = [
            ("نعم (1.0)", 1.0, "#2E7D32"),
            ("غالباً نعم (0.75)", 0.75, "#388E3C"),
            ("غير معروف (0.5)", 0.5, "#455A64"),
            ("غالباً لأ (0.25)", 0.25, "#D84315"),
            ("لأ (0.0)", 0.0, "#C62828"),
        ]

        self.ans_buttons = []
        for text, val, color in buttons:
            btn = tk.Button(
                self.ans_frame,
                text=text,
                font=("Segoe UI", 10, "bold"),
                bg=color,
                fg="white",
                width=26,
                bd=0,
                pady=5,
                cursor="hand2",
                state="disabled",
                command=lambda v=val: self.save_answer(v)
            )
            btn.pack(pady=3)
            self.ans_buttons.append(btn)

        self.na_btn = tk.Button(
            left_frame, text="غير منطبق على الشخصية", font=("Segoe UI", 9, "bold"),
            bg="#37474F", fg="white", bd=0, padx=15, pady=5, cursor="hand2",
            state="disabled", command=self.save_not_applicable
        )
        self.na_btn.pack(pady=(2, 5))

        self.skip_btn = tk.Button(
            left_frame,
            text="⏭️ تخطي السؤال الحالي",
            font=("Segoe UI", 9, "bold"),
            bg="#2E2E42",
            fg="#FFD54F",
            bd=0,
            padx=15,
            pady=5,
            cursor="hand2",
            state="disabled",
            command=self.skip_question
        )
        self.skip_btn.pack(pady=(5, 10))

    def load_incomplete_entities(self):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()

        c.execute("SELECT COUNT(*) FROM questions")
        total_q = c.fetchone()[0]

        # جلب الشخصيات وعدد الأسئلة الناقصة (غير موجودة في weights أو قيمتها = 0.5)
        c.execute("""
            SELECT e.id, e.name, e.description,
                   (SELECT COUNT(*) FROM questions q
                    LEFT JOIN weights w ON w.entity_id = e.id AND w.question_id = q.id
                    WHERE w.entity_id IS NULL OR w.state='unknown' OR w.state IS NULL) as missing_cnt
            FROM entities e
            ORDER BY missing_cnt DESC, e.id ASC
        """)
        self.all_entities = c.fetchall()
        conn.close()

        incomplete_count = sum(1 for row in self.all_entities if row[3] > 0)
        self.stats_lbl.config(text=f"شخصيات ناقصة: {incomplete_count} / {len(self.all_entities)} (إجمالي الأسئلة: {total_q})")
        self.filter_list()

    def filter_list(self):
        query = self.search_var.get().strip().lower()
        self.entity_listbox.delete(0, tk.END)
        self.displayed_entities = []

        for e_id, name, desc, missing_cnt in self.all_entities:
            if query and query not in name.lower() and (not desc or query not in desc.lower()):
                continue
            self.displayed_entities.append((e_id, name, desc, missing_cnt))
            status = f"ناقص {missing_cnt}" if missing_cnt > 0 else "✅ مكتملة"
            self.entity_listbox.insert(tk.END, f" [{status}] {name} ")

    def on_select_entity(self, event):
        sel = self.entity_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        e_id, name, desc, _ = self.displayed_entities[idx]
        self.selected_entity_id = e_id
        self.selected_entity_name = name

        desc_str = desc if desc else "بدون وصف"
        self.entity_title_lbl.config(text=f"{name}\n({desc_str})")

        self.load_missing_questions_for_entity(e_id)

    def load_missing_questions_for_entity(self, e_id):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("""
            SELECT q.id, q.text
            FROM questions q
            LEFT JOIN weights w ON w.entity_id = ? AND w.question_id = q.id
            WHERE w.entity_id IS NULL OR w.state='unknown' OR w.state IS NULL
            ORDER BY q.id ASC
        """, (e_id,))
        self.missing_questions = c.fetchall()
        conn.close()

        self.current_q_idx = 0
        self.show_current_question()

    def show_current_question(self):
        if not self.missing_questions or self.current_q_idx >= len(self.missing_questions):
            self.q_counter_lbl.config(text="🎉 تم الانتهاء من كل الأسئلة الناقصة لهذه الشخصية!")
            self.q_text_lbl.config(text="الشخصية دي دلوقتي مكتملة وجاهزة في المحرك ✅", fg="#69F0AE")
            for btn in self.ans_buttons:
                btn.config(state="disabled")
            self.skip_btn.config(state="disabled")
            self.na_btn.config(state="disabled")
            return

        total = len(self.missing_questions)
        q_id, q_text = self.missing_questions[self.current_q_idx]
        self.q_counter_lbl.config(text=f"سؤال ناقص {self.current_q_idx + 1} من {total}")
        self.q_text_lbl.config(text=q_text, fg="white")

        for btn in self.ans_buttons:
            btn.config(state="normal")
        self.skip_btn.config(state="normal")
        self.na_btn.config(state="normal")

    def save_answer(self, weight_val):
        if self.selected_entity_id is None or self.current_q_idx >= len(self.missing_questions):
            return

        q_id, q_text = self.missing_questions[self.current_q_idx]
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        old_row = c.execute(
            "SELECT weight, count, state FROM weights WHERE entity_id = ? AND question_id = ?",
            (self.selected_entity_id, q_id),
        ).fetchone()
        state = "unknown" if float(weight_val) == 0.5 else "known"
        c.execute("""
            INSERT INTO weights (entity_id, question_id, weight, count, state)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(entity_id, question_id) DO UPDATE SET
                weight=excluded.weight, count=weights.count+1, state=excluded.state
        """, (self.selected_entity_id, q_id, weight_val, state))
        record_audit_and_bump_kb(
            conn,
            action="admin_panel_save_weight",
            target_type="weight",
            target_id=f"{self.selected_entity_id}:{q_id}",
            target_label=f"{self.selected_entity_name} | {q_text}",
            old_value={"weight": float(old_row[0]), "count": int(old_row[1]), "state": str(old_row[2])} if old_row else None,
            new_value={"weight": float(weight_val), "state": state},
        )
        conn.commit()
        conn.close()

        self.current_q_idx += 1
        self.show_current_question()
        # تحديث العدادات في القائمة الجانبية بدون فقدان الاختيار
        self.load_incomplete_entities()

    def save_not_applicable(self):
        if self.selected_entity_id is None or self.current_q_idx >= len(self.missing_questions):
            return
        q_id, q_text = self.missing_questions[self.current_q_idx]
        conn = sqlite3.connect(self.db_path)
        old_row = conn.execute(
            "SELECT weight, count, state FROM weights WHERE entity_id = ? AND question_id = ?",
            (self.selected_entity_id, q_id),
        ).fetchone()
        conn.execute("""
            INSERT INTO weights(entity_id, question_id, weight, count, state)
            VALUES (?, ?, 0.5, 1, 'not_applicable')
            ON CONFLICT(entity_id, question_id) DO UPDATE SET
                weight=0.5, count=weights.count+1, state='not_applicable'
        """, (self.selected_entity_id, q_id))
        record_audit_and_bump_kb(
            conn,
            action="admin_panel_set_na",
            target_type="weight",
            target_id=f"{self.selected_entity_id}:{q_id}",
            target_label=f"{self.selected_entity_name} | {q_text}",
            old_value={"weight": float(old_row[0]), "count": int(old_row[1]), "state": str(old_row[2])} if old_row else None,
            new_value={"weight": 0.5, "state": "not_applicable"},
        )
        conn.commit()
        conn.close()
        self.current_q_idx += 1
        self.show_current_question()
        self.load_incomplete_entities()

    def skip_question(self):
        self.current_q_idx += 1
        self.show_current_question()
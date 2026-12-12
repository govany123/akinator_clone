import argparse
import os
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox
from db import DEFAULT_DESKTOP_TEST_DB_PATH, prepare_desktop_testing_db
from seed_data import init_db, DB_NAME
from engine import AkinatorEngine
from admin_panel import AdminPanelWindow
from knowledge_review import KnowledgeReviewWindow


def resolve_desktop_db_path(cli_db_path=None):
    """Use an isolated V3-migrated local testing DB unless a path is explicitly provided."""
    if cli_db_path:
        return os.path.abspath(cli_db_path)
    env_db = os.environ.get("AKINATOR_DESKTOP_DB")
    if env_db:
        return os.path.abspath(env_db)
    if not os.path.exists(DB_NAME):
        init_db()
    return prepare_desktop_testing_db(DB_NAME, DEFAULT_DESKTOP_TEST_DB_PATH)


class AkinatorGUI:
    def __init__(self, root, db_path=None):
        self.root = root
        self.root.title("المارد الذكي - Akinator")
        self.root.geometry("580x700")
        self.root.resizable(False, False)
        self.root.configure(bg="#121212")

        self.db_path = os.path.abspath(db_path) if db_path else resolve_desktop_db_path()
        self.engine = AkinatorEngine(self.db_path)
        self.step = 0
        self.max_questions = 35
        self.max_guesses = 3
        self.next_guess_step = 2
        self.current_q_id = None
        self.guesses_made = 0
        self.in_guess_mode = False

        self.setup_ui()
        self.bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self.close_app)
        self.start_new_game()

    def bind_shortcuts(self):
        """اختصارات الكيبورد للعب السريع"""
        self.root.bind("1", lambda e: self.on_answer(1.0) if not self.in_guess_mode else None)
        self.root.bind("2", lambda e: self.on_answer(0.75) if not self.in_guess_mode else None)
        self.root.bind("3", lambda e: self.on_answer(0.5) if not self.in_guess_mode else None)
        self.root.bind("4", lambda e: self.on_answer(0.25) if not self.in_guess_mode else None)
        self.root.bind("5", lambda e: self.on_answer(0.0) if not self.in_guess_mode else None)
        self.root.bind("<BackSpace>", lambda e: self.on_undo() if not self.in_guess_mode else None)

    def setup_ui(self):
        # شريط الأدوات العلوي
        top_bar = tk.Frame(self.root, bg="#121212")
        top_bar.pack(fill="x", padx=25, pady=(15, 0))

        db_btn = tk.Button(
            top_bar,
            text="📊 قاعدة البيانات",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#00E5FF",
            activebackground="#00E5FF",
            activeforeground="#121212",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=self.open_db_viewer
        )
        db_btn.pack(side="left")

        admin_btn = tk.Button(
            top_bar,
            text="🛠️ الأدمن",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#69F0AE",
            activebackground="#69F0AE",
            activeforeground="#121212",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=lambda: AdminPanelWindow(self.root, db_path=self.db_path)
        )
        admin_btn.pack(side="left", padx=(6, 0))

        review_btn = tk.Button(
            top_bar, text="🧠 المراجعة", font=("Segoe UI", 9, "bold"),
            bg="#252538", fg="#FFD54F", activebackground="#FFD54F",
            activeforeground="#121212", bd=0, padx=10, pady=5, cursor="hand2",
            command=lambda: KnowledgeReviewWindow(self.root, db_path=self.db_path)
        )
        review_btn.pack(side="left", padx=(6, 0))

        self.undo_btn = tk.Button(
            top_bar,
            text="↩️ تراجع",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#FFD54F",
            activebackground="#FFD54F",
            activeforeground="#121212",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            state="disabled",
            command=self.on_undo
        )
        self.undo_btn.pack(side="left", padx=(6, 0))

        restart_btn = tk.Button(
            top_bar,
            text="🔄 جولة جديدة",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#BB86FC",
            activebackground="#BB86FC",
            activeforeground="#121212",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=self.start_new_game
        )
        restart_btn.pack(side="right")

        # أفاتار وتعبيرات المارد
        self.avatar_label = tk.Label(
            self.root,
            text="🔮",
            font=("Segoe UI Emoji", 42),
            bg="#121212",
            fg="#00E5FF"
        )
        self.avatar_label.pack(pady=(5, 0))

        self.mood_label = tk.Label(
            self.root,
            text="فكر في شخصية وهحاول أقرأ أفكارك!",
            font=("Segoe UI", 10, "bold"),
            bg="#121212",
            fg="#00E5FF"
        )
        self.mood_label.pack(pady=(2, 2))

        self.count_label = tk.Label(
            self.root,
            text="",
            font=("Segoe UI", 9),
            bg="#121212",
            fg="#888888"
        )
        self.count_label.pack(pady=(0, 10))

        # الكارت الرئيسي (للأسئلة والتخمين)
        self.card = tk.Frame(
            self.root,
            bg="#1E1E2E",
            bd=0,
            highlightthickness=1,
            highlightbackground="#2E2E42"
        )
        self.card.pack(padx=25, pady=5, fill="both", expand=True)

        # --- وضع الأسئلة ---
        self.question_frame = tk.Frame(self.card, bg="#1E1E2E")
        self.question_frame.pack(fill="both", expand=True)

        self.step_label = tk.Label(
            self.question_frame,
            text="سؤال 1",
            font=("Segoe UI", 11, "bold"),
            bg="#1E1E2E",
            fg="#BB86FC"
        )
        self.step_label.pack(pady=(18, 5))

        self.question_label = tk.Label(
            self.question_frame,
            text="جاري التحميل...",
            font=("Segoe UI", 15, "bold"),
            bg="#1E1E2E",
            fg="#FFFFFF",
            wraplength=480,
            justify="center"
        )
        self.question_label.pack(pady=(8, 18), padx=15)

        self.buttons_frame = tk.Frame(self.question_frame, bg="#1E1E2E")
        self.buttons_frame.pack(pady=5)

        answers = [
            ("نعم  [1]", 1.0, "#2E7D32"),
            ("غالباً نعم  [2]", 0.75, "#388E3C"),
            ("مش متأكد  [3]", 0.5, "#455A64"),
            ("غالباً لأ  [4]", 0.25, "#D84315"),
            ("لأ  [5]", 0.0, "#C62828")
        ]

        for text, val, color in answers:
            btn = tk.Button(
                self.buttons_frame,
                text=text,
                font=("Segoe UI", 11, "bold"),
                bg=color,
                fg="white",
                activebackground="#00E5FF",
                activeforeground="#121212",
                width=25,
                bd=0,
                pady=6,
                cursor="hand2",
                command=lambda v=val: self.on_answer(v)
            )
            btn.pack(pady=4)

        # --- وضع التخمين المدمج داخل الكارت ---
        self.guess_frame = tk.Frame(self.card, bg="#1E1E2E")

        self.guess_attempt_label = tk.Label(
            self.guess_frame,
            text="محاولة التخمين 1 من 3",
            font=("Segoe UI", 10, "bold"),
            bg="#1E1E2E",
            fg="#FFD54F"
        )
        self.guess_attempt_label.pack(pady=(22, 5))

        tk.Label(
            self.guess_frame,
            text="الشخصية اللي في دماغك هي:",
            font=("Segoe UI", 11),
            bg="#1E1E2E",
            fg="#B0BEC5"
        ).pack(pady=(2, 8))

        self.guess_name_label = tk.Label(
            self.guess_frame,
            text="",
            font=("Segoe UI", 18, "bold"),
            bg="#1E1E2E",
            fg="#69F0AE",
            wraplength=480,
            justify="center"
        )
        self.guess_name_label.pack(pady=(4, 6), padx=15)

        self.guess_desc_label = tk.Label(
            self.guess_frame,
            text="",
            font=("Segoe UI", 11),
            bg="#1E1E2E",
            fg="#CCCCCC",
            wraplength=460,
            justify="center"
        )
        self.guess_desc_label.pack(pady=(0, 22), padx=15)

        self.confirm_yes_btn = tk.Button(
            self.guess_frame,
            text="✅ أيوة، تخمينك صح!",
            font=("Segoe UI", 12, "bold"),
            bg="#2E7D32",
            fg="white",
            activebackground="#69F0AE",
            activeforeground="#121212",
            width=26,
            bd=0,
            pady=8,
            cursor="hand2"
        )
        self.confirm_yes_btn.pack(pady=6)

        self.confirm_no_btn = tk.Button(
            self.guess_frame,
            text="❌ لأ غلط — كمّل أسئلة",
            font=("Segoe UI", 11, "bold"),
            bg="#C62828",
            fg="white",
            activebackground="#FF5252",
            activeforeground="#121212",
            width=26,
            bd=0,
            pady=8,
            cursor="hand2"
        )
        self.confirm_no_btn.pack(pady=6)

        # شريط نسبة الثقة في الأسفل
        footer_frame = tk.Frame(self.root, bg="#121212")
        footer_frame.pack(fill="x", padx=25, pady=(8, 18))

        self.conf_label = tk.Label(
            footer_frame,
            text="ترجيح المارد الحالي: 0%",
            font=("Segoe UI", 9, "bold"),
            bg="#121212",
            fg="#AAAAAA"
        )
        self.conf_label.pack(anchor="e")

        style = ttk.Style()
        style.theme_use("default")
        style.configure(
            "Custom.Horizontal.TProgressbar",
            troughcolor="#252538",
            background="#00E5FF",
            thickness=10
        )

        self.progress = ttk.Progressbar(
            footer_frame,
            orient="horizontal",
            length=530,
            mode="determinate",
            style="Custom.Horizontal.TProgressbar"
        )
        self.progress.pack(pady=4)

    def show_question_view(self):
        self.in_guess_mode = False
        self.guess_frame.pack_forget()
        self.question_frame.pack(fill="both", expand=True)

    def show_guess_view(self):
        self.in_guess_mode = True
        self.question_frame.pack_forget()
        self.guess_frame.pack(fill="both", expand=True)

    def update_genie_mood(self, conf):
        if self.step == 0:
            self.avatar_label.config(text="🔮")
            self.mood_label.config(text="فكر في شخصية وهحاول أقرأ أفكارك!", fg="#00E5FF")
        elif conf < 0.25:
            self.avatar_label.config(text="🤔")
            self.mood_label.config(text="اممم... لسه بحاول أجمع خيوط الشخصية...", fg="#B0BEC5")
        elif conf < 0.50:
            self.avatar_label.config(text="🧐")
            self.mood_label.config(text="بدأت الصورة توضح شوية... كمل!", fg="#FFD54F")
        elif conf < 0.75:
            self.avatar_label.config(text="😏")
            self.mood_label.config(text="قربت أوصل جداً! حاسس إني عرفته...", fg="#FF8A65")
        else:
            self.avatar_label.config(text="😎")
            self.mood_label.config(text="الترجيح بقى عالي جداً!", fg="#69F0AE")

    def start_new_game(self):
        old_engine = getattr(self, "engine", None)
        if old_engine is not None:
            old_engine.close()
        self.engine = AkinatorEngine(self.db_path)
        self.step = 0
        self.guesses_made = 0
        self.next_guess_step = 2
        self.undo_btn.config(state="disabled")
        self.show_question_view()
        num_entities = len(self.engine.entities)
        num_questions = len(self.engine.questions)
        self.count_label.config(text=f"متاح حالياً {num_entities} شخصية و {num_questions} سؤال في الذاكرة")
        self.next_turn()

    def next_turn(self, force_question=False):
        self.show_question_view()
        e_id, name, desc, conf = self.engine.get_top_guess()
        self.progress["value"] = conf * 100
        self.conf_label.config(text=f"ترجيح المارد الحالي: {conf * 100:.1f}%")
        self.update_genie_mood(conf)

        if not force_question:
            decision = self.engine.get_guess_decision()
            if (decision["ready"] and self.step >= self.next_guess_step) or self.step >= self.max_questions:
                self.make_guess()
                return

        next_q = self.engine.get_best_next_question()
        if not next_q:
            self.make_guess()
            return

        self.current_q_id, q_text = next_q
        self.step += 1
        self.step_label.config(text=f"سؤال {self.step} من {self.max_questions}")
        self.question_label.config(text=q_text)

    def on_answer(self, val):
        if self.current_q_id is None:
            return
        self.engine.update_probabilities(self.current_q_id, val)
        self.undo_btn.config(state="normal")
        self.next_turn()

    def on_undo(self):
        prev = self.engine.undo_last_step()
        if prev is None:
            return
        if prev == (None, None):
            _, _, _, conf = self.engine.get_top_guess()
            self.progress["value"] = conf * 100
            self.conf_label.config(text=f"ترجيح المارد الحالي: {conf * 100:.1f}%")
            self.update_genie_mood(conf)
            if not self.engine.history:
                self.undo_btn.config(state="disabled")
            return
        self.current_q_id, q_text = prev
        self.step = max(1, self.step - 1)
        self.step_label.config(text=f"سؤال {self.step} من {self.max_questions}")
        self.question_label.config(text=q_text)

        _, _, _, conf = self.engine.get_top_guess()
        self.progress["value"] = conf * 100
        self.conf_label.config(text=f"ترجيح المارد الحالي: {conf * 100:.1f}%")
        self.update_genie_mood(conf)

        if not self.engine.history:
            self.undo_btn.config(state="disabled")

    def make_guess(self):
        e_id, name, desc, conf = self.engine.get_top_guess()
        self.progress["value"] = conf * 100
        self.conf_label.config(text=f"ترجيح المارد الحالي: {conf * 100:.1f}%")
        self.avatar_label.config(text="🎉")
        self.mood_label.config(text="وصلت للتخمين!", fg="#69F0AE")
        self.guesses_made += 1

        desc_text = desc if desc else "شخصية مسجلة"
        self.guess_attempt_label.config(text=f"محاولة التخمين {self.guesses_made} من {self.max_guesses}")
        self.guess_name_label.config(text=name)
        self.guess_desc_label.config(text=f"({desc_text})")

        has_more_questions = self.engine.get_best_next_question() is not None
        can_continue = (
            self.guesses_made < self.max_guesses
            and self.step < self.max_questions
            and has_more_questions
        )

        self.confirm_no_btn.config(
            text="❌ لأ غلط — كمّل أسئلة" if can_continue else "❌ لأ غلط — علمني الشخصية"
        )

        self.confirm_yes_btn.config(command=lambda: self.handle_guess_correct(e_id))
        self.confirm_no_btn.config(command=lambda: self.handle_guess_wrong(e_id, name, can_continue))

        self.show_guess_view()

    def handle_guess_correct(self, e_id):
        queued = self.engine.propose_learning(e_id)
        messagebox.showinfo(
            "تم تسجيل اقتراحات التعلم",
            f"تم إرسال {queued} معلومة إلى قائمة المراجعة. لن تتغير قاعدة المعرفة إلا بعد التحقق والاعتماد. 🧠"
        )
        self.ask_play_again()

    def handle_guess_wrong(self, e_id, name, can_continue):
        self.engine.reject_guess(e_id)

        if can_continue:
            self.next_guess_step = self.step + 5
            self.avatar_label.config(text="🤔")
            self.mood_label.config(text="طيب ركز معايا... هسألك كام سؤال كمان!", fg="#FFD54F")
            self.next_turn(force_question=True)
            return

        self.avatar_label.config(text="😲")
        self.mood_label.config(text="طلعت أذكى مني! علمني الشخصية دي...", fg="#FF5252")
        self.open_add_entity_dialog(last_wrong_id=e_id, last_wrong_name=name)

    def open_add_entity_dialog(self, last_wrong_id, last_wrong_name):
        dialog = tk.Toplevel(self.root)
        dialog.title("علمني الشخصية الجديدة")
        dialog.geometry("460x480")
        dialog.configure(bg="#1E1E2E")
        dialog.grab_set()

        # عرض أقرب 3 مرشحين متبقيين للاختيار السريع
        candidates = self.engine.get_top_candidates(n=3)
        if candidates:
            tk.Label(
                dialog,
                text="هل شخصيتك واحدة من دول؟ (اضغط للتأكيد السريع):",
                font=("Segoe UI", 9, "bold"),
                bg="#1E1E2E",
                fg="#FFD54F"
            ).pack(pady=(12, 4))

            cand_frame = tk.Frame(dialog, bg="#1E1E2E")
            cand_frame.pack(fill="x", padx=20)

            for c_id, c_name, _, c_prob in candidates:
                def select_existing(eid=c_id, ename=c_name):
                    queued = self.engine.propose_learning(eid)
                    messagebox.showinfo("تم تسجيل الاقتراحات",
                        f"تم إرسال {queued} معلومة عن '{ename}' إلى قائمة المراجعة.", parent=dialog)
                    dialog.destroy()
                    self.ask_play_again()

                tk.Button(
                    cand_frame,
                    text=f"👈 {c_name} ({c_prob * 100:.0f}%)",
                    font=("Segoe UI", 9, "bold"),
                    bg="#252538",
                    fg="#69F0AE",
                    bd=0,
                    pady=4,
                    cursor="hand2",
                    command=select_existing
                ).pack(fill="x", pady=2)

        tk.Label(
            dialog,
            text="أو اكتب اسم الشخصية الجديدة لو مش موجودة:",
            font=("Segoe UI", 10, "bold"),
            bg="#1E1E2E",
            fg="white"
        ).pack(pady=(14, 3))
        name_entry = tk.Entry(dialog, font=("Segoe UI", 11), width=36, justify="right")
        name_entry.pack(pady=3)

        tk.Label(
            dialog,
            text="وصف مختصر ليها (مثلاً: بطل ون بيس):",
            font=("Segoe UI", 9),
            bg="#1E1E2E",
            fg="#CCCCCC"
        ).pack(pady=(8, 3))
        desc_entry = tk.Entry(dialog, font=("Segoe UI", 11), width=36, justify="right")
        desc_entry.pack(pady=3)

        tk.Label(
            dialog,
            text=f"سؤال يفرق بين شخصيتك وبين 【 {last_wrong_name} 】 (اختياري):",
            font=("Segoe UI", 9, "bold"),
            bg="#1E1E2E",
            fg="#00E5FF",
            wraplength=410
        ).pack(pady=(12, 3))
        q_entry = tk.Entry(dialog, font=("Segoe UI", 11), width=36, justify="right")
        q_entry.pack(pady=3)

        ans_var = tk.StringVar(value="yes")
        radio_frame = tk.Frame(dialog, bg="#1E1E2E")
        radio_frame.pack(pady=4)

        tk.Radiobutton(
            radio_frame,
            text="نعم (ولـ " + last_wrong_name + " لأ)",
            variable=ans_var,
            value="yes",
            bg="#1E1E2E",
            fg="white",
            selectcolor="#2E2E42",
            activebackground="#1E1E2E",
            font=("Segoe UI", 9)
        ).pack(anchor="e")

        tk.Radiobutton(
            radio_frame,
            text="لأ (ولـ " + last_wrong_name + " نعم)",
            variable=ans_var,
            value="no",
            bg="#1E1E2E",
            fg="white",
            selectcolor="#2E2E42",
            activebackground="#1E1E2E",
            font=("Segoe UI", 9)
        ).pack(anchor="e")

        def save_entity():
            new_name = name_entry.get().strip()
            new_desc = desc_entry.get().strip() or "شخصية مضافة"
            new_q = q_entry.get().strip()

            if not new_name:
                messagebox.showwarning("تنبيه", "اكتب اسم الشخصية الأول أو اختر من القائمة فوق!", parent=dialog)
                return

            try:
                new_e_id = self.engine.add_new_entity(new_name, new_desc)
                if new_q:
                    if not new_q.endswith("؟"):
                        new_q += "؟"
                    new_val = 1.0 if ans_var.get() == "yes" else 0.0
                    wrong_val = 0.0 if ans_var.get() == "yes" else 1.0
                    self.engine.add_distinguishing_question(
                        new_e_id, last_wrong_id, new_q, new_val, wrong_val, target_is_proposal=True
                    )
            except (ValueError, RuntimeError) as exc:
                messagebox.showwarning("تعذر إضافة الشخصية", str(exc), parent=dialog)
                return

            messagebox.showinfo("تمت الإضافة",
                f"تم حفظ '{new_name}' وإرسال معلومات الجولة للمراجعة قبل اعتمادها.", parent=dialog)
            dialog.destroy()
            self.ask_play_again()

        tk.Button(
            dialog,
            text="💾 حفظ وتدريب المارد",
            font=("Segoe UI", 10, "bold"),
            bg="#00E5FF",
            fg="#121212",
            bd=0,
            padx=22,
            pady=7,
            cursor="hand2",
            command=save_entity
        ).pack(pady=12)

    def open_db_viewer(self):
        viewer = tk.Toplevel(self.root)
        viewer.title("محتوى قاعدة البيانات")
        viewer.geometry("580x560")
        viewer.configure(bg="#1E1E2E")

        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("SELECT id, name, description FROM entities ORDER BY id")
        entities = c.fetchall()
        c.execute("SELECT id, text FROM questions ORDER BY id")
        questions = c.fetchall()
        conn.close()

        header = tk.Label(
            viewer,
            text=f"📊 الشخصيات ({len(entities)})  |  الأسئلة ({len(questions)})",
            font=("Segoe UI", 12, "bold"),
            bg="#1E1E2E",
            fg="#00E5FF"
        )
        header.pack(pady=(12, 8))

        # شريط البحث الفوري
        search_frame = tk.Frame(viewer, bg="#1E1E2E")
        search_frame.pack(fill="x", padx=15, pady=(0, 8))

        search_var = tk.StringVar()
        search_entry = tk.Entry(
            search_frame,
            textvariable=search_var,
            font=("Segoe UI", 10),
            bg="#121212",
            fg="white",
            insertbackground="white",
            justify="right"
        )
        search_entry.pack(side="right", fill="x", expand=True, ipady=4)

        tk.Label(
            search_frame,
            text="🔍 بحث:",
            font=("Segoe UI", 9, "bold"),
            bg="#1E1E2E",
            fg="#AAAAAA"
        ).pack(side="right", padx=(0, 6))

        copy_bar = tk.Frame(viewer, bg="#1E1E2E")
        copy_bar.pack(fill="x", padx=15, pady=(0, 8))

        def copy_all_entities():
            lines = [
                f"{idx}. {name} ({desc if desc else 'بدون وصف'})"
                for idx, (_, name, desc) in enumerate(entities, 1)
            ]
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self.root.update()
            messagebox.showinfo("تم النسخ!", f"تم نسخ {len(entities)} شخصية إلى الحافظة 📋", parent=viewer)

        def copy_all_questions():
            lines = [f"{idx}. {q_text}" for idx, (_, q_text) in enumerate(questions, 1)]
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self.root.update()
            messagebox.showinfo("تم النسخ!", f"تم نسخ {len(questions)} سؤال إلى الحافظة 📋", parent=viewer)

        tk.Button(
            copy_bar,
            text="📋 نسخ الشخصيات",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#69F0AE",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=copy_all_entities
        ).pack(side="right", padx=(5, 0))

        tk.Button(
            copy_bar,
            text="📋 نسخ الأسئلة",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#FFD54F",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=copy_all_questions
        ).pack(side="right", padx=(5, 0))

        view_mode = tk.StringVar(value="entities")

        text_frame = tk.Frame(viewer, bg="#1E1E2E")
        text_frame.pack(fill="both", expand=True, padx=15, pady=(0, 15))

        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="left", fill="y")

        listbox = tk.Listbox(
            text_frame,
            font=("Segoe UI", 10),
            bg="#121212",
            fg="#FFFFFF",
            selectbackground="#00E5FF",
            selectforeground="#121212",
            bd=0,
            justify="right",
            yscrollcommand=scrollbar.set
        )
        listbox.pack(side="right", fill="both", expand=True)
        scrollbar.config(command=listbox.yview)

        def refresh_list(*args):
            query = search_var.get().strip().lower()
            listbox.delete(0, tk.END)
            if view_mode.get() == "entities":
                for idx, (_, name, desc) in enumerate(entities, 1):
                    desc_str = desc if desc else "بدون وصف"
                    if not query or query in name.lower() or query in desc_str.lower():
                        listbox.insert(tk.END, f" {idx}. {name}  —  ({desc_str}) ")
            else:
                for idx, (_, q_text) in enumerate(questions, 1):
                    if not query or query in q_text.lower():
                        listbox.insert(tk.END, f" {idx}. {q_text} ")

        search_var.trace_add("write", refresh_list)

        toggle_btn = tk.Button(
            copy_bar,
            text="🔄 عرض الأسئلة",
            font=("Segoe UI", 9, "bold"),
            bg="#252538",
            fg="#BB86FC",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=lambda: (
                view_mode.set("questions" if view_mode.get() == "entities" else "entities"),
                toggle_btn.config(text="🔄 عرض الشخصيات" if view_mode.get() == "questions" else "🔄 عرض الأسئلة"),
                refresh_list()
            )
        )
        toggle_btn.pack(side="left")

        refresh_list()

    def close_app(self):
        try:
            if getattr(self, "engine", None) is not None:
                self.engine.close()
        finally:
            self.root.destroy()

    def ask_play_again(self):
        if messagebox.askyesno("جولة جديدة", "تحب تلعب جولة تانية؟"):
            self.start_new_game()
        else:
            self.close_app()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Akinator Desktop Local Testing Tool")
    parser.add_argument("--db", dest="db_path", default=None, help="Optional explicit SQLite DB path")
    args = parser.parse_args()
    root = tk.Tk()
    app = AkinatorGUI(root, db_path=args.db_path)
    root.mainloop()
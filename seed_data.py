import os
import sqlite3

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

def init_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    c.execute("""
    CREATE TABLE IF NOT EXISTS entities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        description TEXT
    )
    """)

    c.execute("""
    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT UNIQUE NOT NULL
    )
    """)

    # الوزن (weight) من 0.0 (لأ قطعاً) إلى 1.0 (نعم قطعاً)، و 0.5 معناها غير معروف
    c.execute("""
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

    questions = [
        "هل الشخصية حقيقية (ليست خيالية)؟",          # Q1
        "هل الشخصية ذكر؟",                           # Q2
        "هل الشخصية من عالم الأنمي أو المانجا؟",       # Q3
        "هل الشخصية تمتلك قوى خارقة أو سحرية؟",        # Q4
        "هل الشخصية لاعب كرة قدم؟",                   # Q5
        "هل الشخصية مصرية الجنسية؟",                  # Q6
        "هل الشخصية شريرة أو عدوة للبطل؟",           # Q7
        "هل الشخصية ترتدي نظارة؟",                    # Q8
        "هل الشخصية عالم أو مخترع؟",                  # Q9
        "هل الشخصية على قيد الحياة حالياً؟"            # Q10
    ]

    for q in questions:
        c.execute("INSERT OR IGNORE INTO questions (text) VALUES (?)", (q,))

    # بيانات الشخصيات: (الاسم, الوصف, [أوزان الأسئلة من Q1 إلى Q10])
    entities_data = [
        ("محمد صلاح", "لاعب كرة قدم مصري", [1.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0]),
        ("ليونيل ميسي", "لاعب كرة قدم أرجنتيني", [1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]),
        ("أحمد زويل", "عالم كيمياء مصري حاصل على نوبل", [1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0]),
        ("ألبرت أينشتاين", "عالم فيزياء صاحب النظرية النسبية", [1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0]),
        ("ناروتو أوزوماكي", "نينجا من قرية الورق", [0.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.5]),
        ("أيزن سوسكي", "قائد سابق في مجتمع الأرواح - بليتش", [0.0, 1.0, 1.0, 1.0, 0.0, 0.0, 1.0, 0.5, 0.0, 0.5]),
        ("إيرين ييغر", "بطل هجوم العمالقة", [0.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.5, 0.0, 0.0, 0.0]),
        ("ميكاسا أكرمان", "مقاتلة من فيلق الاستطلاع", [0.0, 0.0, 1.0, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.5]),
        ("كونان إيدوجاوا", "محقق ذكي في جسد طفل", [0.0, 1.0, 1.0, 0.0, 0.2, 0.0, 0.0, 1.0, 0.0, 0.5]),
        ("باتمان", "بطل مدينة جوثام الخارق", [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.2, 0.5]),
    ]

    c.execute("SELECT id FROM questions ORDER BY id")
    q_ids = [row[0] for row in c.fetchall()]

    for name, desc, w_list in entities_data:
        c.execute("INSERT OR IGNORE INTO entities (name, description) VALUES (?, ?)", (name, desc))
        c.execute("SELECT id FROM entities WHERE name = ?", (name,))
        e_id = c.fetchone()[0]

        for q_id, w in zip(q_ids, w_list):
            c.execute("""
            INSERT OR IGNORE INTO weights (entity_id, question_id, weight, count, state)
            VALUES (?, ?, ?, 1, ?)
            """, (e_id, q_id, w, "unknown" if float(w) == 0.5 else "known"))

    conn.commit()
    conn.close()
    print("تم إنشاء قاعدة البيانات وإضافة الشخصيات بنجاح!")

if __name__ == "__main__":
    init_db()
import os
import sqlite3

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

def merge_questions(keep_id, drop_id):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    # نقل أي أوزان موجودة في السؤال المكرر للسؤال الأساسي لو مش متجاوبة
    c.execute("SELECT entity_id, weight, count FROM weights WHERE question_id = ?", (drop_id,))
    for e_id, w, cnt in c.fetchall():
        c.execute("SELECT weight FROM weights WHERE entity_id = ? AND question_id = ?", (e_id, keep_id))
        row = c.fetchone()
        if not row or row[0] == 0.5:
            c.execute("""
                INSERT OR REPLACE INTO weights (entity_id, question_id, weight, count)
                VALUES (?, ?, ?, ?)
            """, (e_id, keep_id, w, cnt))

    # حذف السؤال المكرر وأوزانه القديمة
    c.execute("DELETE FROM weights WHERE question_id = ?", (drop_id,))
    c.execute("DELETE FROM questions WHERE id = ?", (drop_id,))
    conn.commit()
    conn.close()
    print(f"✅ تم دمج السؤال [{drop_id}] في [{keep_id}] وحذف التكرار.")

if __name__ == "__main__":
    # دمج (43: طبيب أو جراح) في (52: طبيب أو متخصصة في العلوم الطبية)
    merge_questions(keep_id=52, drop_id=43)
    # دمج (44: كاتب أو أديب) في (48: اشتهرت في مجال الأدب أو الكتابة أو الصحافة)
    merge_questions(keep_id=48, drop_id=44)
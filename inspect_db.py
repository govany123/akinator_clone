import os
import sqlite3

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

def inspect():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    # 1. الإحصائيات العامة
    c.execute("SELECT COUNT(*) FROM entities")
    total_e = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM questions")
    total_q = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM weights")
    total_w = c.fetchone()[0]

    print("=" * 50)
    print(f"📊 ملخص قاعدة البيانات ({DB_NAME}):")
    print(f"• عدد الشخصيات: {total_e}")
    print(f"• عدد الأسئلة: {total_q}")
    print(f"• إجمالي الأوزان المسجلة: {total_w} (من أصل {total_e * total_q} خانة ممكنة)")
    print("=" * 50)

    # 2. عرض كل الشخصيات + نسبة اكتمال بياناتها
    print("\n🧑 قائمة الشخصيات المسجلة:")
    c.execute("""
        SELECT e.id, e.name, e.description,
               COUNT(CASE WHEN w.weight != 0.5 THEN 1 END) as known_answers
        FROM entities e
        LEFT JOIN weights w ON e.id = w.entity_id
        GROUP BY e.id
        ORDER BY e.id
    """)
    for e_id, name, desc, known in c.fetchall():
        desc_str = desc if desc else "⚠️ بدون وصف"
        pct = (known / total_q * 100) if total_q > 0 else 0
        print(f"  [{e_id:02d}] {name} ({desc_str}) -> متجاوب على {known}/{total_q} سؤال ({pct:.0f}%)")

    # 3. عرض كل الأسئلة + مدى فاعليتها (كم شخصية متجاوب عليها بوضوح)
    print("\n❓ قائمة الأسئلة وقوتها التمييزية:")
    c.execute("""
        SELECT q.id, q.text,
               COUNT(CASE WHEN w.weight >= 0.75 THEN 1 END) as yes_cnt,
               COUNT(CASE WHEN w.weight <= 0.25 THEN 1 END) as no_cnt,
               COUNT(CASE WHEN w.weight > 0.25 AND w.weight < 0.75 THEN 1 END) as unknown_cnt
        FROM questions q
        LEFT JOIN weights w ON q.id = w.question_id
        GROUP BY q.id
        ORDER BY q.id
    """)
    for q_id, text, yes_c, no_c, unk_c in c.fetchall():
        # لو سؤال كل إجاباته نعم أو كل إجاباته لأ، يبقى ملوش لازمة في التمييز
        flag = "⚠️ ضعيف (مبيقسمش الشخصيات)" if (yes_c == 0 or no_c == 0) else "✅ فعال"
        print(f"  [Q{q_id:02d}] {text}")
        print(f"        نعم: {yes_c} | لأ: {no_c} | غير معروف: {unk_c}  --> {flag}")

    conn.close()

if __name__ == "__main__":
    inspect()
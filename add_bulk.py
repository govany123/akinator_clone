import json
import os
import sqlite3
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def shorten_description(desc: str, max_words: int = 6) -> str:
    """اختصار الوصف لـ 4-6 كلمات مع إزالة التفاصيل الزائدة بعد الفاصلة"""
    if not desc:
        return "شخصية مشهورة"
    first_part = desc.split("،")[0].split(",")[0].strip()
    words = first_part.split()
    return " ".join(words[:max_words])

def import_from_json(json_path: str = os.path.join(BASE_DIR, "batch.json"), db_path: str = os.path.join(BASE_DIR, "database.db")):
    file_path = Path(json_path)
    if not file_path.exists():
        print(f"❌ الملف {json_path} غير موجود! حط الداتا فيه وشغّل السكربت تاني.")
        return

    with open(file_path, "r", encoding="utf-8") as f:
        raw_data = json.load(f)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # 1. جلب كل الأسئلة الموجودة حالياً مرتبة بالـ ID (عشان فهرس الأرقام 1..60)
    cursor.execute("SELECT id, text FROM questions ORDER BY id")
    all_questions = cursor.fetchall()
    question_ids = {text: q_id for q_id, text in all_questions}
    ordered_q_ids = [q_id for q_id, _ in all_questions]

    # 2. اكتشاف وإضافة أي أسئلة جديدة جاية في الصيغة القديمة (qa)
    new_questions = []
    for item in raw_data:
        for qa_pair in item.get("qa", []):
            q_text = qa_pair["q_ar"].strip()
            if q_text not in question_ids:
                cursor.execute("INSERT OR IGNORE INTO questions (text) VALUES (?)", (q_text,))
                cursor.execute("SELECT id FROM questions WHERE text = ?", (q_text,))
                new_id = cursor.fetchone()[0]
                question_ids[q_text] = new_id
                ordered_q_ids.append(new_id)
                new_questions.append(q_text)

    # 3. جلب الشخصيات القديمة لتحديثها بالأسئلة الجديدة (بقيمة 0.5) ومنع التكرار
    cursor.execute("SELECT id, name FROM entities")
    existing_entities = {name: e_id for e_id, name in cursor.fetchall()}

    if new_questions:
        for old_name, old_id in existing_entities.items():
            for nq in new_questions:
                cursor.execute("""
                    INSERT OR IGNORE INTO weights (entity_id, question_id, weight, count)
                    VALUES (?, ?, 0.5, 1)
                """, (old_id, question_ids[nq]))

    # 4. إدخال أو تحديث الشخصيات الجديدة (سواء بصيغة w المضغوطة أو qa القديمة)
    added_count = 0
    for item in raw_data:
        name = item.get("character_name") or item.get("name")
        if not name:
            continue

        raw_desc = item.get("description") or item.get("desc") or item.get("description_ar", "")
        short_desc = shorten_description(raw_desc, max_words=6)

        # بناء خريطة الأوزان حسب ID السؤال
        weights_by_id = {}

        # أ) لو جاي بالصيغة المضغوطة السريعة: "w": {"1": 1.0, "56": 1.0}
        if "w" in item and isinstance(item["w"], dict):
            for idx_str, val in item["w"].items():
                try:
                    idx = int(idx_str) - 1
                    if 0 <= idx < len(ordered_q_ids):
                        weights_by_id[ordered_q_ids[idx]] = float(val)
                except ValueError:
                    continue

        # ب) لو جاي بالصيغة القديمة: "qa": [{"q_ar": "...", "weight": 1.0}]
        for qa in item.get("qa", []):
            q_text = qa["q_ar"].strip()
            if q_text in question_ids:
                weights_by_id[question_ids[q_text]] = float(qa["weight"])

        if name not in existing_entities:
            cursor.execute("INSERT INTO entities (name, description) VALUES (?, ?)", (name, short_desc))
            entity_id = cursor.lastrowid
            existing_entities[name] = entity_id
            added_count += 1
        else:
            entity_id = existing_entities[name]

        # تعبئة كل الأسئلة (أي سؤال مش مكتوب في الـ JSON هياخد 0.5 تلقائياً)
        for q_id in ordered_q_ids:
            weight = weights_by_id.get(q_id, 0.5)
            cursor.execute("""
                INSERT OR REPLACE INTO weights (entity_id, question_id, weight, count)
                VALUES (?, ?, ?, 1)
            """, (entity_id, q_id, weight))

    conn.commit()
    conn.close()
    print(f"✅ تم بنجاح! تمت إضافة {added_count} شخصية جديدة، وإضافة {len(new_questions)} سؤال جديد إلى {db_path}.")

if __name__ == "__main__":
    import_from_json()
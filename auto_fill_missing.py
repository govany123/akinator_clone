import os
import json
import shutil
import sqlite3
import sys
from pathlib import Path

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")
CORE_LIMIT = 64  # التركيز على أهم 64 سؤال أساسي فقط

def backup_db():
    if Path(DB_NAME).exists() and not Path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "database_backup.db")).exists():
        shutil.copy2(DB_NAME, os.path.join(os.path.dirname(os.path.abspath(__file__)), "database_backup.db"))
        print("🛡️ تم إنشاء نسخة احتياطية: database_backup.db")

def export_missing(batch_size=100, out_file="missing_batch.json"):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    # جلب أول 64 سؤال أساسي مرتبين بالـ ID
    c.execute("SELECT id, text FROM questions ORDER BY id ASC LIMIT ?", (CORE_LIMIT,))
    core_questions = c.fetchall()
    core_q_ids = [q[0] for q in core_questions]
    q_id_to_num = {q_id: idx + 1 for idx, q_id in enumerate(core_q_ids)}
    num_to_text = {idx + 1: text for idx, (_, text) in enumerate(core_questions)}

    c.execute("SELECT id, name, description FROM entities ORDER BY id ASC")
    entities = c.fetchall()

    batches = []
    for e_id, name, desc in entities:
        placeholders = ",".join("?" * len(core_q_ids))
        c.execute(f"""
            SELECT question_id FROM weights
            WHERE entity_id = ? AND question_id IN ({placeholders}) AND weight = 0.5
        """, [e_id] + core_q_ids)
        missing_ids = [r[0] for r in c.fetchall()]

        # نعتبر الشخصية محتاجة استكمال لو ناقصها أكتر من 15 سؤال من الـ 64 الأساسيين
        if len(missing_ids) > 15:
            missing_nums = sorted([q_id_to_num[qid] for qid in missing_ids])
            batches.append({
                "entity_id": e_id,
                "name": name,
                "description": desc,
                "missing_nums": missing_nums
            })
            if len(batches) >= batch_size:
                break

    conn.close()

    output = {
        "core_index": num_to_text,
        "characters": batches
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"📤 تم استخراج {len(batches)} شخصية ناقصة في {out_file} (بنظام الأرقام السريع 1..{CORE_LIMIT}).")

def import_filled(in_file="filled_batch.json"):
    if not Path(in_file).exists():
        print(f"❌ الملف {in_file} غير موجود!")
        return

    backup_db()
    with open(in_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    # دعم سواء الملف جاي كقائمة مباشرة أو جوه مفتاح characters
    items = data.get("characters", data) if isinstance(data, dict) else data

    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    c.execute("SELECT id FROM questions ORDER BY id ASC LIMIT ?", (CORE_LIMIT,))
    core_q_ids = [r[0] for r in c.fetchall()]

    updated = 0
    for item in items:
        e_id = item.get("entity_id")
        if not e_id and item.get("name"):
            c.execute("SELECT id FROM entities WHERE name = ?", (item["name"],))
            row = c.fetchone()
            e_id = row[0] if row else None

        if not e_id:
            continue

        weights_dict = item.get("w", {})
        for num_str, val in weights_dict.items():
            try:
                idx = int(num_str) - 1
                if 0 <= idx < len(core_q_ids):
                    q_id = core_q_ids[idx]
                    c.execute("""
                        INSERT OR REPLACE INTO weights (entity_id, question_id, weight, count)
                        VALUES (?, ?, ?, 1)
                    """, (e_id, q_id, float(val)))
                    updated += 1
            except ValueError:
                continue

    conn.commit()
    conn.close()
    print(f"✅ تم تحديث {updated} إجابة في قاعدة البيانات بنجاح!")

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "export"
    if mode == "export":
        export_missing()
    elif mode == "import":
        target = sys.argv[2] if len(sys.argv) > 2 else "filled_batch.json"
        import_filled(target)
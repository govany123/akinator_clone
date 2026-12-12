import os
import urllib.request
import urllib.parse
import json
import sqlite3

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

def get_existing_names():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT LOWER(name) FROM entities")
    names = [row[0] for row in c.fetchall()]
    conn.close()
    return names

def fetch_real_people(limit=40):
    existing = get_existing_names()
    
    # جلب أشهر المقالات في ويكيبيديا العربية من تصنيفات مشاهير وأعلام
    categories = [
        "تصنيف:أشخاص_على_قيد_الحياة",
        "تصنيف:علماء_مصريون",
        "تصنيف:لاعبو_كرة_قدم_مصريون",
        "تصنيف:ممثلون_مصريون"
    ]

    collected = []
    seen = set()

    print("⏳ جاري سحب شخصيات حقيقية من Wikipedia API...")

    for cat in categories:
        if len(collected) >= limit:
            break

        params = {
            "action": "query",
            "generator": "categorymembers",
            "gcmtitle": cat,
            "gcmtype": "page",
            "gcmlimit": 25,
            "prop": "description|extracts",
            "exintro": 1,
            "explaintext": 1,
            "exchars": 200,
            "format": "json"
        }

        url = "https://ar.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "AkinatorClone/1.0"})

        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))

        pages = data.get("query", {}).get("pages", {})
        for page_id, info in pages.items():
            if len(collected) >= limit:
                break

            name = info.get("title", "").strip()
            if not name or ":" in name or name in seen:
                continue
            if any(name.lower() in ex or ex in name.lower() for ex in existing):
                continue

            seen.add(name)
            desc = info.get("description") or info.get("extract", "").replace("\n", " ")[:120]

            collected.append({
                "name": name,
                "description_ar": desc.strip()
            })

    with open("raw_real_people.json", "w", encoding="utf-8") as f:
        json.dump(collected, f, ensure_ascii=False, indent=2)

    print(f"✅ تم سحب {len(collected)} شخصية حقيقية في ثواني وحفظها في raw_real_people.json!")

if __name__ == "__main__":
    fetch_real_people(limit=40)
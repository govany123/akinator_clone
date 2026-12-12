import os
import urllib.request
import json
import sqlite3
import time

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

def get_existing_names():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT LOWER(name) FROM entities")
    names = [row[0] for row in c.fetchall()]
    conn.close()
    return names

def fetch_from_anilist(pages=2):
    existing = get_existing_names()
    collected = []
    url = "https://graphql.anilist.co"

    query = """
    query ($page: Int, $perPage: Int) {
      Page(page: $page, perPage: $perPage) {
        characters(sort: FAVOURITES_DESC) {
          name { full }
          gender
          description
          media(perPage: 1, sort: POPULARITY_DESC) {
            nodes { title { romaji } }
          }
        }
      }
    }
    """

    for page in range(1, pages + 1):
        print(f"⏳ جاري سحب الصفحة {page} من AniList API...")
        payload = json.dumps({"query": query, "variables": {"page": page, "perPage": 25}}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "AkinatorClone/1.0"}
        )

        with urllib.request.urlopen(req, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8"))

        chars = data.get("data", {}).get("Page", {}).get("characters", [])
        for item in chars:
            name = item.get("name", {}).get("full", "").strip()
            if not name or any(name.lower() in ex or ex in name.lower() for ex in existing):
                continue

            media_nodes = item.get("media", {}).get("nodes", [])
            anime_title = media_nodes[0]["title"]["romaji"] if media_nodes else ""
            desc = (item.get("description") or "").replace("\n", " ")[:250]

            collected.append({
                "name": name,
                "anime": anime_title,
                "gender": item.get("gender"),
                "about": desc
            })

        time.sleep(1)

    with open("raw_characters.json", "w", encoding="utf-8") as f:
        json.dump(collected, f, ensure_ascii=False, indent=2)

    print(f"✅ تم سحب {len(collected)} شخصية وحفظها في raw_characters.json!")

if __name__ == "__main__":
    fetch_from_anilist(pages=2)
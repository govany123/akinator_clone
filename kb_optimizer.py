"""Read-only Knowledge Base Optimizer & Quality Proposal Generator.

Analyzes an Akinator SQLite database strictly in read-only mode (URI ``?mode=ro``
plus ``PRAGMA query_only = ON``), detects data-quality issues, prioritizes
improvements that boost real-person guessing accuracy, and outputs deterministic
JSON proposals and a Markdown review report without modifying any database.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Sequence

DISCRETE_KNOWN_VALUES: tuple[float, ...] = (0.0, 0.25, 0.75, 1.0)
DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")

_AR_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670]")
_NON_WORD_RE = re.compile(r"[^\w\s\u0600-\u06ff]")
_PARENS_RE = re.compile(r"\(([^)]*)\)")

_Q_FILLERS = frozenset({
    "هل",
    "الشخصيه",
    "شخصيه",
    "هي",
    "هو",
    "من",
    "في",
    "الي",
    "علي",
    "عن",
    "مع",
    "او",
    "و",
    "عالم",
    "الاصل",
    "داخل",
    "خارج",
    "اكثر",
    "احد",
    "احدي",
    "القصه",
    "قصتها",
    "قصته",
    "انتظام",
    "بانتظام",
    "القتال",
    "تستخدم",
    "تستند",
    "ترتدي",
    "تعيش",
    "تنتمي",
    "تمتلك",
    "لديها",
    "تعمل",
    "كانت",
    "تعد",
    "تعتبر",
    "المسلسلات",
    "الافلام",
})

_Q_SYNONYM_MAP = {
    "وجهها": "identity_face",
    "هويتها": "identity_face",
    "وجهه": "identity_face",
    "هويته": "identity_face",
    "الياباني": "anime_manga",
    "والمانغا": "anime_manga",
    "والمانجا": "anime_manga",
    "المانغا": "anime_manga",
    "المانجا": "anime_manga",
    "ناريه": "firearms",
    "ومسدسات": "firearms",
    "مسدسات": "firearms",
    "القتل": "combat",
    "القتال": "combat",
}

_REAL_PERSON_Q_KEYWORDS = (
    "حقيقية",
    "مصرية",
    "عربية",
    "أمريكية",
    "إيطالية",
    "إسبانية",
    "فرنسية",
    "بريطانية",
    "كرة قدم",
    "سياسية",
    "رئيس",
    "ممثل",
    "ممثلة",
    "مغني",
    "مطرب",
    "عالم",
    "طبيب",
    "كاتب",
    "أديب",
    "رجل أعمال",
    "القرن العشرين",
    "عصر قديم",
    "على قيد الحياة",
    "جائزة",
    "يوتيوبر",
)

_CLUSTER_SPLIT_RECOMMENDATIONS: tuple[tuple[tuple[str, ...], str, list[str]], ...] = (
    (
        ("محمد صلاح", "ميسي", "رونالدو", "راموس", "حكيمي", "محرز", "بونو", "بنزيما", "زيدان", "مبابي", "مارادونا", "بيليه"),
        "لاعبي كرة القدم (Footballers)",
        [
            "هل لعبت الشخصية أو اشتهرت في مركز الهجوم أو الجناح؟",
            "هل تحمل الشخصية الجنسية العربية أو تنتمي لمنتخب عربي؟",
            "هل فازت الشخصية بجائزة الكرة الذهبية (Ballon d'Or)؟",
            "هل لعبت الشخصية لنادي ريال مدريد في مسيرتها؟",
            "هل اعتزلت الشخصية اللعب وتعمل أو عملت في التدريب؟",
        ],
    ),
    (
        ("صلاح الدين", "يوليوس قيصر", "الإسكندر", "جنكيز خان"),
        "القادة والشخصيات التاريخية (Historical Leaders)",
        [
            "هل حكمت الشخصية أو قادت جيوشاً في العالم الإسلامي؟",
            "هل عاشت الشخصية في العصور القديمة (قبل الميلاد)؟",
            "هل اشتهرت الشخصية في قارة آسيا في الأصل؟",
        ],
    ),
    (
        ("السقا", "أحمد عز", "عادل إمام", "هنيدي", "يسرا", "كريم عبد العزيز", "أحمد حلمي"),
        "الممثلين العرب (Arab Actors)",
        [
            "هل اشتهرت الشخصية بأدوار الأكشن والحركة في السينما؟",
            "هل اشتهرت الشخصية في الأساس بالأدوار الكوميدية والمسرحية؟",
            "هل بدأت الشخصية شهرتها في التسعينيات أو ما قبلها؟",
            "هل الشخصية أنثى (ممثلة)؟",
        ],
    ),
    (
        ("الساهر", "الجسمي", "راغب علامة", "فيروز", "نانسي عجرم", "أصالة نصري"),
        "المطربين والمشاهير العرب (Arab Singers & Public Figures)",
        [
            "هل تحمل الشخصية الجنسية الخليجية أو العراقية؟",
            "هل اشتهرت الشخصية باللون الطربي الكلاسيكي أو القصائد الفصحى؟",
            "هل شاركت الشخصية كعضو لجنة تحكيم في برامج المواهب الغنائية؟",
            "هل الشخصية أنثى؟",
        ],
    ),
    (
        ("زويل", "مشرفة", "سعفان", "حلمي نصر", "علي حلمي", "سمير أمين", "صبرة", "رشاد خليفة", "الخوارزمي"),
        "العلماء والباحثين (Scientists & Scholars)",
        [
            "هل فازت الشخصية بجائزة نوبل؟",
            "هل تخصصت الشخصية في الفيزياء أو الكيمياء أو الرياضيات؟",
            "هل عاشت الشخصية في العصر الإسلامي الذهبي (قبل العصر الحديث)؟",
            "هل تحمل الشخصية الجنسية المصرية؟",
        ],
    ),
)


def normalize_arabic(text: str) -> str:
    """Normalize Arabic text for deterministic comparison."""
    cleaned = (text or "").strip().lower()
    cleaned = _AR_DIACRITICS_RE.sub("", cleaned)
    cleaned = re.sub(r"[أإآ]", "ا", cleaned)
    cleaned = cleaned.replace("ى", "ي").replace("ة", "ه")
    cleaned = _NON_WORD_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def strip_parentheses(name: str) -> str:
    """Remove parenthetical aliases from an entity name."""
    return _PARENS_RE.sub(" ", name or "").strip()


def extract_english_aliases(name: str) -> set[str]:
    """Extract normalized Latin/English alias variants inside parentheses."""
    aliases: set[str] = set()
    for match in _PARENS_RE.findall(name or ""):
        for part in match.split("/"):
            token = re.sub(r"[^a-z0-9]+", " ", part.lower()).strip()
            if len(token) >= 3:
                aliases.add(token)
    return aliases


def _open_readonly_sqlite(db_path: str) -> sqlite3.Connection:
    abs_path = os.path.abspath(db_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Database file does not exist: {abs_path}")
    uri = Path(abs_path).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _tokens_match_or_inflect(tok_a: str, tok_b: str) -> bool:
    if tok_a == tok_b:
        return True
    if _Q_SYNONYM_MAP.get(tok_a) and _Q_SYNONYM_MAP.get(tok_a) == _Q_SYNONYM_MAP.get(tok_b):
        return True

    def _stem(tok: str) -> str:
        t = re.sub(r"^(ال|و|ب|ل)", "", tok)
        t = re.sub(r"(ات|ون|ين|ها|هم|ه)$", "", t)
        return t

    sa, sb = _stem(tok_a), _stem(tok_b)
    if sa and sb and sa == sb:
        return True
    if tok_a and tok_b and tok_a[0] == tok_b[0] and SequenceMatcher(None, tok_a, tok_b).ratio() >= 0.78:
        return True
    return False


def _questions_are_near_duplicate(text_a: str, text_b: str) -> tuple[bool, float, str]:
    """Return (is_near_dup, similarity, reason) guarding against contrasting attribute swaps."""
    na = normalize_arabic(text_a)
    nb = normalize_arabic(text_b)
    if na == nb:
        return True, 1.0, "exact normalized text match"

    sim = SequenceMatcher(None, na, nb).ratio()
    if sim < 0.82:
        return False, sim, ""

    toks_a = [t for t in na.split() if t not in _Q_FILLERS]
    toks_b = [t for t in nb.split() if t not in _Q_FILLERS]
    set_a = set(toks_a)
    set_b = set(toks_b)
    only_a = sorted(set_a - set_b)
    only_b = sorted(set_b - set_a)

    # Guard against one contrasting attribute swapped for another (e.g. nationalities, colors, eras),
    # and against OR-broadening clauses where one side adds "أو <distinct topic>".
    unmatched_a = [ta for ta in only_a if not any(_tokens_match_or_inflect(ta, tb) for tb in only_b)]
    unmatched_b = [tb for tb in only_b if not any(_tokens_match_or_inflect(ta, tb) for ta in only_a)]
    if unmatched_a and unmatched_b:
        return False, sim, ""
    if ("او" in na.split()) != ("او" in nb.split()) and (unmatched_a or unmatched_b):
        return False, sim, ""

    return True, sim, "near-identical phrasing with minor grammar/filler differences"


def _is_real_entity(known_map: dict[int, float]) -> bool | None:
    if 1 not in known_map:
        return None
    if known_map[1] >= 0.75:
        return True
    if known_map[1] <= 0.25:
        return False
    return None


def detect_duplicate_entities(
    entities: list[dict[str, Any]],
    e_known_map: dict[int, dict[int, float]],
) -> list[dict[str, Any]]:
    """Detect duplicate entities via Arabic normalization, English aliases, and fuzzy overlap."""
    proposals: list[dict[str, Any]] = []
    n = len(entities)
    for i in range(n):
        ea = entities[i]
        ida = ea["id"]
        ma = e_known_map[ida]
        na_full = normalize_arabic(ea["name"])
        na_ar = normalize_arabic(strip_parentheses(ea["name"]))
        al_a = extract_english_aliases(ea["name"])
        real_a = _is_real_entity(ma)

        for j in range(i + 1, n):
            eb = entities[j]
            idb = eb["id"]
            mb = e_known_map[idb]
            real_b = _is_real_entity(mb)
            if real_a is not None and real_b is not None and real_a != real_b:
                continue

            nb_full = normalize_arabic(eb["name"])
            nb_ar = normalize_arabic(strip_parentheses(eb["name"]))
            al_b = extract_english_aliases(eb["name"])

            shared = set(ma.keys()) & set(mb.keys())
            conflicting = sum(1 for qid in shared if abs(ma[qid] - mb[qid]) >= 0.5)
            agreeing = sum(1 for qid in shared if abs(ma[qid] - mb[qid]) < 0.5)

            shared_aliases = sorted(al_a & al_b)
            max_alias_sim = (
                max(
                    (
                        1.0 if (x in y.split() or y in x.split()) else SequenceMatcher(None, x, y).ratio()
                        for x in al_a
                        for y in al_b
                    ),
                    default=0.0,
                )
                if (al_a and al_b)
                else None
            )
            distinct_english = max_alias_sim is not None and max_alias_sim < 0.75
            sim_full = SequenceMatcher(None, na_full, nb_full).ratio()
            sim_ar = SequenceMatcher(None, na_ar, nb_ar).ratio() if (na_ar and nb_ar) else 0.0
            best_sim = round(max(sim_full, sim_ar), 3)

            match_reasons: list[str] = []
            if na_full == nb_full or (not distinct_english and na_ar and na_ar == nb_ar and len(na_ar) >= 4):
                match_reasons.append("identical normalized Arabic name")
            if shared_aliases:
                match_reasons.append(f"shared English alias ({', '.join(shared_aliases[:2])})")
            if not distinct_english and best_sim >= 0.85 and conflicting <= 2:
                match_reasons.append(f"high name similarity ({best_sim})")

            # Fallback: identical known signature (0 strong conflicts across >= 45 shared Qs) + alias/translit check
            if not match_reasons and len(shared) >= 45 and conflicting == 0 and (al_a and al_b and any(SequenceMatcher(None, x, y).ratio() >= 0.85 for x in al_a for y in al_b)):
                match_reasons.append("identical weight profile with near-identical English alias")

            if not match_reasons or conflicting >= 3:
                continue

            # Keep entity with more known answers -> richer description -> smaller id
            score_a = (len(ma), len(ea["description"]), -ida)
            score_b = (len(mb), len(eb["description"]), -idb)
            keep, merge = (ea, eb) if score_a >= score_b else (eb, ea)
            keep_map, merge_map = e_known_map[keep["id"]], e_known_map[merge["id"]]
            transferable = sum(1 for qid in merge_map if qid not in keep_map)
            is_real = _is_real_entity(keep_map) is True or _is_real_entity(merge_map) is True
            agreement_ratio = (agreeing / len(shared)) if shared else 0.75
            conf = round(
                max(0.5, min(0.99, 0.55 * best_sim + 0.35 * agreement_ratio + (0.10 if shared_aliases else 0.0) - 0.12 * conflicting)),
                3,
            )

            proposals.append({
                "priority": "P0",
                "category": "duplicate_entity",
                "confidence": conf,
                "action": "merge_entity_for_review",
                "keep_entity_id": keep["id"],
                "keep_entity_name": keep["name"],
                "merge_entity_id": merge["id"],
                "merge_entity_name": merge["name"],
                "is_real_person": is_real,
                "reason": "; ".join(match_reasons),
                "stats": {
                    "similarity": best_sim,
                    "keep_known": len(keep_map),
                    "merge_known": len(merge_map),
                    "shared_known": len(shared),
                    "agreeing_known": agreeing,
                    "conflicting_known": conflicting,
                    "transferable_known": transferable,
                },
            })

    proposals.sort(
        key=lambda p: (
            0 if p["is_real_person"] else 1,
            -p["stats"]["similarity"],
            p["keep_entity_id"],
            p["merge_entity_id"],
        )
    )
    return proposals


def detect_duplicate_questions(
    questions: list[dict[str, Any]],
    q_known_map: dict[int, dict[int, float]],
) -> list[dict[str, Any]]:
    """Detect exact and near-duplicate questions with attribute-swap guards."""
    proposals: list[dict[str, Any]] = []
    n = len(questions)
    for i in range(n):
        qa = questions[i]
        ma = q_known_map[qa["id"]]
        for j in range(i + 1, n):
            qb = questions[j]
            mb = q_known_map[qb["id"]]
            is_dup, sim, reason = _questions_are_near_duplicate(qa["text"], qb["text"])
            if not is_dup:
                continue

            shared = set(ma.keys()) & set(mb.keys())
            conflicting = sum(1 for eid in shared if abs(ma[eid] - mb[eid]) >= 0.5)
            if conflicting >= 5:
                continue

            two_sided_a = any(v >= 0.75 for v in ma.values()) and any(v <= 0.25 for v in ma.values())
            two_sided_b = any(v >= 0.75 for v in mb.values()) and any(v <= 0.25 for v in mb.values())
            score_a = (1 if two_sided_a else 0, len(ma), -qa["id"])
            score_b = (1 if two_sided_b else 0, len(mb), -qb["id"])
            keep, retire = (qa, qb) if score_a >= score_b else (qb, qa)
            keep_map, retire_map = q_known_map[keep["id"]], q_known_map[retire["id"]]
            transferable = sum(1 for eid in retire_map if eid not in keep_map)
            is_real_q = any(kw in keep["text"] or kw in retire["text"] for kw in _REAL_PERSON_Q_KEYWORDS)
            agreement_ratio = ((len(shared) - conflicting) / len(shared)) if shared else 0.85
            q_conf = round(max(0.5, min(0.99, 0.70 * sim + 0.30 * agreement_ratio - 0.08 * conflicting)), 3)

            proposals.append({
                "priority": "P1",
                "category": "duplicate_question",
                "confidence": q_conf,
                "action": "merge_or_retire_question_for_review",
                "keep_question_id": keep["id"],
                "keep_question_text": keep["text"],
                "retire_question_id": retire["id"],
                "retire_question_text": retire["text"],
                "real_person_relevant": is_real_q,
                "reason": reason,
                "stats": {
                    "similarity": round(sim, 3),
                    "keep_known": len(keep_map),
                    "retire_known": len(retire_map),
                    "shared_known": len(shared),
                    "conflicting_known": conflicting,
                    "transferable_known": transferable,
                },
            })

    proposals.sort(
        key=lambda p: (
            0 if p["real_person_relevant"] else 1,
            -p["stats"]["similarity"],
            -p["stats"]["keep_known"],
            p["keep_question_id"],
            p["retire_question_id"],
        )
    )
    return proposals


def detect_poor_coverage_questions(
    questions: list[dict[str, Any]],
    q_known_map: dict[int, dict[int, float]],
    entity_count: int,
) -> dict[str, Any]:
    """Identify dead, single-entity, zero-variance, and low-coverage questions."""
    buckets: dict[str, list[dict[str, Any]]] = {
        "dead_zero_known": [],
        "single_entity_known": [],
        "zero_variance_multi": [],
        "low_coverage_two_sided": [],
    }
    for q in questions:
        qid = q["id"]
        text = q["text"]
        km = q_known_map[qid]
        kc = len(km)
        pos = sum(1 for v in km.values() if v >= 0.75)
        neg = sum(1 for v in km.values() if v <= 0.25)
        distinct_vals = sorted({round(v, 4) for v in km.values()})
        real_rel = any(kw in text for kw in _REAL_PERSON_Q_KEYWORDS)
        cov_pct = round((kc / entity_count * 100.0) if entity_count else 0.0, 2)

        entry = {
            "question_id": qid,
            "text": text,
            "real_person_relevant": real_rel,
            "stats": {
                "known_count": kc,
                "coverage_pct": cov_pct,
                "pos_ge_075": pos,
                "neg_le_025": neg,
                "distinct_values": distinct_vals,
            },
        }
        if kc == 0:
            entry["priority"] = "P1"
            entry["category"] = "dead_zero_known"
            entry["confidence"] = 1.0
            entry["reason"] = "0 known entity weights; never contributes to inference"
            buckets["dead_zero_known"].append(entry)
        elif kc == 1:
            entry["priority"] = "P1"
            entry["category"] = "single_entity_known"
            entry["confidence"] = 1.0
            entry["reason"] = "Only 1 known entity; ~known likelihood smoothing neutralizes separation"
            buckets["single_entity_known"].append(entry)
        elif len(distinct_vals) <= 1 or pos == 0 or neg == 0:
            entry["priority"] = "P1"
            entry["category"] = "zero_variance_multi"
            entry["confidence"] = 0.95
            entry["reason"] = f"One-sided coverage ({kc} known, pos={pos}, neg={neg}); cannot split entities"
            buckets["zero_variance_multi"].append(entry)
        elif kc < 20:
            entry["priority"] = "P2"
            entry["category"] = "low_coverage_two_sided"
            entry["confidence"] = 0.85
            entry["reason"] = f"Low coverage ({cov_pct}%) despite having both positive and negative examples"
            buckets["low_coverage_two_sided"].append(entry)

    for items in buckets.values():
        items.sort(key=lambda r: (0 if r["real_person_relevant"] else 1, r["stats"]["known_count"], r["question_id"]))

    return {
        "summary": {k: len(v) for k, v in buckets.items()},
        "items": buckets,
    }


def detect_hard_to_distinguish_entities(
    entities: list[dict[str, Any]],
    e_known_map: dict[int, dict[int, float]],
    duplicate_pairs: set[tuple[int, int]],
) -> dict[str, Any]:
    """Identify hard-to-distinguish non-duplicate entity pairs and confusion clusters."""
    pairs: list[dict[str, Any]] = []
    adj: dict[int, set[int]] = defaultdict(set)
    e_by_id = {e["id"]: e for e in entities}

    n = len(entities)
    for i in range(n):
        ea = entities[i]
        ida = ea["id"]
        ma = e_known_map[ida]
        for j in range(i + 1, n):
            eb = entities[j]
            idb = eb["id"]
            if (min(ida, idb), max(ida, idb)) in duplicate_pairs:
                continue
            mb = e_known_map[idb]
            shared = set(ma.keys()) & set(mb.keys())
            if len(shared) < 10:
                continue
            strong_diffs = sum(1 for qid in shared if abs(ma[qid] - mb[qid]) >= 0.5)
            mild_diffs = sum(1 for qid in shared if abs(ma[qid] - mb[qid]) >= 0.25)
            if strong_diffs == 0 or (len(shared) >= 25 and strong_diffs <= 1):
                real_a = _is_real_entity(ma) is True
                real_b = _is_real_entity(mb) is True
                pairs.append({
                    "priority": "P1" if (real_a or real_b) else "P2",
                    "entity_a_id": ida,
                    "entity_a_name": ea["name"],
                    "entity_b_id": idb,
                    "entity_b_name": eb["name"],
                    "is_real_person_pair": real_a and real_b,
                    "reason": (
                        f"{strong_diffs} strong difference(s) across {len(shared)} shared known questions"
                    ),
                    "stats": {
                        "shared_known": len(shared),
                        "strong_diffs_ge_05": strong_diffs,
                        "any_diffs_ge_025": mild_diffs,
                        "entity_a_known": len(ma),
                        "entity_b_known": len(mb),
                    },
                })
                if strong_diffs == 0 and len(shared) >= 20:
                    adj[ida].add(idb)
                    adj[idb].add(ida)

    pairs.sort(
        key=lambda p: (
            0 if p["is_real_person_pair"] else 1,
            p["stats"]["strong_diffs_ge_05"],
            -p["stats"]["shared_known"],
            p["entity_a_id"],
            p["entity_b_id"],
        )
    )

    visited: set[int] = set()
    clusters: list[dict[str, Any]] = []
    for start_id in sorted(adj.keys()):
        if start_id in visited:
            continue
        comp: list[int] = []
        queue = deque([start_id])
        visited.add(start_id)
        while queue:
            cur = queue.popleft()
            comp.append(cur)
            for nxt in sorted(adj[cur]):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        comp.sort()
        if len(comp) < 2:
            continue
        real_count = sum(1 for eid in comp if _is_real_entity(e_known_map[eid]) is True)
        is_real_cluster = real_count >= len(comp) / 2
        avg_known = round(sum(len(e_known_map[eid]) for eid in comp) / len(comp), 1)
        clusters.append({
            "priority": "P0" if is_real_cluster else "P2",
            "is_real_person_cluster": is_real_cluster,
            "member_count": len(comp),
            "avg_known_answers": avg_known,
            "members": [
                {"id": eid, "name": e_by_id[eid]["name"], "known_count": len(e_known_map[eid])}
                for eid in comp
            ],
            "reason": (
                f"{len(comp)} entities connected by 0-difference known profiles across >=20 shared questions"
            ),
        })

    clusters.sort(
        key=lambda c: (0 if c["is_real_person_cluster"] else 1, -c["member_count"], c["members"][0]["id"])
    )
    sparse_entities = sorted(
        [
            {
                "entity_id": e["id"],
                "name": e["name"],
                "description": e["description"],
                "is_real_person": _is_real_entity(e_known_map[e["id"]]) is True,
                "known_count": len(e_known_map[e["id"]]),
            }
            for e in entities
            if len(e_known_map[e["id"]]) < 25
        ],
        key=lambda r: (0 if r["is_real_person"] else 1, r["known_count"], r["entity_id"]),
    )

    return {
        "total_hard_pairs": len(pairs),
        "real_person_hard_pairs": sum(1 for p in pairs if p["is_real_person_pair"]),
        "confusion_clusters": clusters,
        "top_pairs": pairs[:40],
        "sparse_entities_lt_25": sparse_entities,
    }


def generate_suggested_corrections(
    entities: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    weights_rows: Sequence[Any] | None,
    e_known_map: dict[int, dict[int, float]],
    q_known_map: dict[int, dict[int, float]],
    hard_to_distinguish: dict[str, Any],
) -> dict[str, Any]:
    """Generate human-reviewable weight corrections, backfill entries, and new-question suggestions."""
    e_by_id = {e["id"]: e for e in entities}
    q_by_id = {q["id"]: q for q in questions}

    # 1. Non-discrete known weights -> snap proposal to nearest UI value
    weight_normalizations: list[dict[str, Any]] = []
    if weights_rows is not None:
        for r in weights_rows:
            if isinstance(r, tuple):
                eid, qid, raw_w = int(r[0]), int(r[1]), r[2]
                if raw_w is None:
                    continue
                w = float(raw_w)
            else:
                if r["state"] != "known" or r["weight"] is None:
                    continue
                eid = int(r["entity_id"])
                qid = int(r["question_id"])
                w = float(r["weight"])
            if any(abs(w - dv) < 1e-6 or abs(w - 0.5) < 1e-6 for dv in DISCRETE_KNOWN_VALUES):
                continue
            nearest = min(DISCRETE_KNOWN_VALUES, key=lambda dv: abs(dv - w))
            weight_normalizations.append({
                "priority": "P2",
                "category": "weight_normalization",
                "confidence": round(max(0.7, 1.0 - abs(nearest - w)), 3),
                "entity_id": eid,
                "entity_name": e_by_id[eid]["name"],
                "question_id": qid,
                "question_text": q_by_id[qid]["text"],
                "current_weight": round(w, 4),
                "suggested_weight": nearest,
                "reason": "Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood",
            })
    else:
        for eid, km in e_known_map.items():
            for qid, w in km.items():
                if any(abs(w - dv) < 1e-6 or abs(w - 0.5) < 1e-6 for dv in DISCRETE_KNOWN_VALUES):
                    continue
                nearest = min(DISCRETE_KNOWN_VALUES, key=lambda dv: abs(dv - w))
                weight_normalizations.append({
                    "priority": "P2",
                    "category": "weight_normalization",
                    "confidence": round(max(0.7, 1.0 - abs(nearest - w)), 3),
                    "entity_id": eid,
                    "entity_name": e_by_id[eid]["name"],
                    "question_id": qid,
                    "question_text": q_by_id[qid]["text"],
                    "current_weight": round(w, 4),
                    "suggested_weight": nearest,
                    "reason": "Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood",
                })
    weight_normalizations.sort(key=lambda x: (x["entity_id"], x["question_id"]))

    # 2. High-coverage two-sided questions prioritizing real-person discrimination
    discriminative_qs = []
    for q in questions:
        qid = q["id"]
        km = q_known_map[qid]
        if len(km) < 20:
            continue
        pos = sum(1 for v in km.values() if v >= 0.75)
        neg = sum(1 for v in km.values() if v <= 0.25)
        if pos >= 3 and neg >= 3:
            is_real_q = any(kw in q["text"] for kw in _REAL_PERSON_Q_KEYWORDS)
            discriminative_qs.append((0 if is_real_q else 1, -len(km), qid, q["text"], len(km)))
    discriminative_qs.sort()

    # Prioritize real-person entities in clusters or sparse coverage (< 30 known)
    cluster_real_ids = [
        m["id"]
        for c in hard_to_distinguish["confusion_clusters"]
        if c["is_real_person_cluster"]
        for m in c["members"]
    ]
    sparse_real_ids = [
        r["entity_id"] for r in hard_to_distinguish["sparse_entities_lt_25"] if r["is_real_person"]
    ]
    seen_target_ids: set[int] = set()
    target_real_ids: list[int] = []
    for eid in sparse_real_ids + cluster_real_ids:
        if eid not in seen_target_ids:
            seen_target_ids.add(eid)
            target_real_ids.append(eid)

    # Logical contradiction-free proposals for real people missing obvious fictional gates (for review)
    fictional_only_qids = (3, 4, 21, 28)
    backfill_entries: list[dict[str, Any]] = []
    for eid in target_real_ids[:25]:
        em = e_known_map[eid]
        added_for_entity = 0
        for _, _, qid, qtext, qcov in discriminative_qs:
            if qid in em:
                continue
            suggested_val: float | None = None
            reason = (
                f"Real-person entity ({len(em)} known answers) lacks coverage on high-impact question ({qcov} known)"
            )
            if qid in fictional_only_qids and em.get(1, 0.0) >= 0.75:
                suggested_val = 0.0
                reason = "Real person (Q1 >= 0.75) missing fictional-domain gate; candidate 0.0 for human review"
            backfill_entries.append({
                "priority": "P0" if len(em) < 25 else "P1",
                "category": "missing_backfill",
                "confidence": 0.9 if suggested_val is not None else 0.75,
                "entity_id": eid,
                "entity_name": e_by_id[eid]["name"],
                "question_id": qid,
                "question_text": qtext,
                "suggested_weight_for_review": suggested_val,
                "reason": reason,
                "stats": {"entity_known_count": len(em), "question_known_count": qcov},
            })
            added_for_entity += 1
            if added_for_entity >= 4:
                break

    # 3. Cluster-splitting new distinguishing question recommendations
    cluster_question_suggestions: list[dict[str, Any]] = []
    for c in hard_to_distinguish["confusion_clusters"]:
        if not c["is_real_person_cluster"]:
            continue
        blob = " ".join(m["name"] for m in c["members"])
        matched_recs: list[str] | None = None
        label = "Real-person confusion cluster"
        for kws, rec_label, rec_qs in _CLUSTER_SPLIT_RECOMMENDATIONS:
            if any(kw in blob for kw in kws):
                label = rec_label
                matched_recs = rec_qs
                break
        cluster_question_suggestions.append({
            "priority": "P0",
            "cluster_label": label,
            "member_count": c["member_count"],
            "sample_members": [m["name"] for m in c["members"][:5]],
            "suggested_distinguishing_questions": matched_recs or [
                "هل حصلت الشخصية على جائزة دولية كبرى أو لقب عالمي مشهور؟",
                "هل تنتمي الشخصية إلى نفس الدولة أو الحقبة الزمنية لبقية المجموعة؟",
            ],
            "reason": f"{c['member_count']} real-person entities currently tie with 0 strong differences",
        })

    return {
        "weight_normalizations": weight_normalizations,
        "missing_knowledge_backfill_queue": backfill_entries,
        "cluster_splitting_questions": cluster_question_suggestions,
    }


def detect_inconsistent_patterns(
    entities: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    e_known_map: dict[int, dict[int, float]],
    dup_questions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect suspicious or conflicting answer patterns strictly for human review."""
    q_by_id = {q["id"]: q for q in questions}
    e_by_id = {e["id"]: e for e in entities}
    findings: list[dict[str, Any]] = []

    fictional_gate_qids = (3, 4, 21, 28, 101, 146, 244, 245)
    for ent in entities:
        eid = ent["id"]
        km = e_known_map[eid]
        # 1. Real person (Q1 >= 0.75) marked positive for fictional-domain questions
        if 1 in km and "حقيقية" in q_by_id.get(1, {}).get("text", "") and km[1] >= 0.75:
            for fq in fictional_gate_qids:
                if fq in km and km[fq] >= 0.75 and fq in q_by_id:
                    findings.append({
                        "priority": "P0",
                        "category": "inconsistent_pattern",
                        "confidence": 0.92,
                        "entity_id": eid,
                        "entity_name": ent["name"],
                        "question_ids": [1, fq],
                        "summary": f"Real person (Q1={km[1]}) marked {km[fq]} on fictional trait Q{fq}",
                        "reason": f"Q1 ({q_by_id[1]['text']}) conflicts with Q{fq} ({q_by_id[fq]['text']})",
                    })

        # 2. Explicit male/female contradiction (Q2 vs Q414 if both present)
        if 2 in km and 414 in km and "ذكر" in q_by_id.get(2, {}).get("text", "") and "أنثى" in q_by_id.get(414, {}).get("text", ""):
            if (km[2] >= 0.75 and km[414] >= 0.75) or (km[2] <= 0.25 and km[414] <= 0.25):
                findings.append({
                    "priority": "P1",
                    "category": "inconsistent_pattern",
                    "confidence": 0.95,
                    "entity_id": eid,
                    "entity_name": ent["name"],
                    "question_ids": [2, 414],
                    "summary": f"Gender polarity mismatch: Q2={km[2]} vs Q414={km[414]}",
                    "reason": "Both 'male' (Q2) and 'female' (Q414) share same polarity",
                })

    # 3. Conflicting answers across near-identical duplicate questions (sim >= 0.90)
    for dq in dup_questions:
        if dq["stats"]["similarity"] < 0.90 or dq["stats"]["conflicting_known"] == 0:
            continue
        k_qid = dq["keep_question_id"]
        r_qid = dq["retire_question_id"]
        for eid, km in e_known_map.items():
            if k_qid in km and r_qid in km and abs(km[k_qid] - km[r_qid]) >= 0.5:
                findings.append({
                    "priority": "P1",
                    "category": "inconsistent_pattern",
                    "confidence": round(dq["stats"]["similarity"], 3),
                    "entity_id": eid,
                    "entity_name": e_by_id[eid]["name"],
                    "question_ids": [k_qid, r_qid],
                    "summary": f"Opposing answers on near-duplicate questions: Q{k_qid}={km[k_qid]} vs Q{r_qid}={km[r_qid]}",
                    "reason": f"Q{k_qid} vs Q{r_qid} (sim={dq['stats']['similarity']}) disagree by >= 0.5",
                })

    findings.sort(key=lambda f: (f["priority"], -f["confidence"], f["entity_id"], f["question_ids"][0]))
    return findings


def analyze_snapshot(
    entities: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    known_weights: Sequence[tuple[int, int, float]],
    *,
    state_counts: dict[str, int] | None = None,
    total_weight_rows: int | None = None,
    source_label: str = "snapshot",
    integrity: str = "ok",
    fk_violations: int = 0,
) -> dict[str, Any]:
    """Run all read-only quality analyses against an in-memory knowledge snapshot."""
    e_known_map: dict[int, dict[int, float]] = defaultdict(dict)
    q_known_map: dict[int, dict[int, float]] = defaultdict(dict)

    filtered_known: list[tuple[int, int, float]] = []
    for raw_eid, raw_qid, raw_w in known_weights:
        eid, qid, w = int(raw_eid), int(raw_qid), float(raw_w)
        if w != 0.5:
            e_known_map[eid][qid] = w
            q_known_map[qid][eid] = w
            filtered_known.append((eid, qid, w))

    e_count = len(entities)
    q_count = len(questions)
    resolved_states = dict(sorted((state_counts or {"known": len(filtered_known)}).items()))
    w_count = int(total_weight_rows) if total_weight_rows is not None else sum(resolved_states.values())

    dup_entities = detect_duplicate_entities(entities, e_known_map)
    dup_pair_set = {
        (min(p["keep_entity_id"], p["merge_entity_id"]), max(p["keep_entity_id"], p["merge_entity_id"]))
        for p in dup_entities
    }
    dup_questions = detect_duplicate_questions(questions, q_known_map)
    poor_questions = detect_poor_coverage_questions(questions, q_known_map, e_count)
    hard_entities = detect_hard_to_distinguish_entities(entities, e_known_map, dup_pair_set)
    suggestions = generate_suggested_corrections(
        entities, questions, filtered_known, e_known_map, q_known_map, hard_entities
    )
    inconsistent_patterns = detect_inconsistent_patterns(entities, questions, e_known_map, dup_questions)

    real_entities = [e for e in entities if _is_real_entity(e_known_map[e["id"]]) is True]
    avg_real_known = (
        round(sum(len(e_known_map[e["id"]]) for e in real_entities) / len(real_entities), 2)
        if real_entities
        else 0.0
    )
    avg_all_known = round(sum(len(e_known_map[e["id"]]) for e in entities) / e_count, 2) if e_count else 0.0

    return {
        "database": source_label,
        "safety": {"read_only_enforced": True, "auto_applied_changes": 0},
        "overview": {
            "integrity": integrity,
            "foreign_key_violations": fk_violations,
            "entities": e_count,
            "real_person_entities": len(real_entities),
            "questions": q_count,
            "weight_rows": w_count,
            "missing_pairs": max(0, e_count * q_count - w_count),
            "weight_states": resolved_states,
            "avg_known_per_entity": avg_all_known,
            "avg_known_per_real_entity": avg_real_known,
        },
        "duplicate_entities": dup_entities,
        "duplicate_questions": dup_questions,
        "poor_coverage_questions": poor_questions,
        "hard_to_distinguish_entities": hard_entities,
        "inconsistent_patterns": inconsistent_patterns,
        "suggested_corrections": suggestions,
    }


def analyze_knowledge_base(db_path: str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Run all read-only quality analyses on the given SQLite database path."""
    conn = _open_readonly_sqlite(db_path)
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        entities = [
            {"id": int(r["id"]), "name": str(r["name"]), "description": "" if r["description"] is None else str(r["description"])}
            for r in conn.execute("SELECT id, name, description FROM entities ORDER BY id").fetchall()
        ]
        questions = [
            {"id": int(r["id"]), "text": str(r["text"])}
            for r in conn.execute("SELECT id, text FROM questions ORDER BY id").fetchall()
        ]
        weights_rows = conn.execute(
            "SELECT entity_id, question_id, weight, state FROM weights ORDER BY entity_id, question_id"
        ).fetchall()
    finally:
        conn.close()

    state_counts: Counter[str] = Counter()
    known_weights: list[tuple[int, int, float]] = []
    for r in weights_rows:
        st = "NULL" if r["state"] is None else str(r["state"])
        state_counts[st] += 1
        if st == "known" and r["weight"] is not None:
            w = float(r["weight"])
            if w != 0.5:
                known_weights.append((int(r["entity_id"]), int(r["question_id"]), w))

    return analyze_snapshot(
        entities,
        questions,
        known_weights,
        state_counts=dict(state_counts),
        total_weight_rows=len(weights_rows),
        source_label=os.path.abspath(db_path),
        integrity=integrity,
        fk_violations=fk_violations,
    )


def render_markdown_report(analysis: dict[str, Any]) -> str:
    """Render an unambiguous, reviewer-ready Markdown optimization plan."""
    ov = analysis["overview"]
    dups_e = analysis["duplicate_entities"]
    dups_q = analysis["duplicate_questions"]
    poor_q = analysis["poor_coverage_questions"]
    hard = analysis["hard_to_distinguish_entities"]
    sugg = analysis["suggested_corrections"]

    lines: list[str] = [
        "# Knowledge Base Optimization Plan (Proposed Only — Zero Auto-Edits)",
        "",
        "> **Safety Guarantee:** Generated in strict read-only mode (`?mode=ro` + `PRAGMA query_only = ON`). "
        "No entities were merged, no weights modified, and no production or local databases were altered. "
        "Every item below requires explicit human review before promotion.",
        "",
        "## 1. Executive Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Integrity / FK Violations | `{ov['integrity']}` / `{ov['foreign_key_violations']}` |",
        f"| Entities (`real_person` / total) | `{ov['real_person_entities']}` / `{ov['entities']}` |",
        f"| Questions | `{ov['questions']}` |",
        f"| Weight Rows (`known` / `unknown` / missing) | `{ov['weight_states'].get('known', 0)}` / `{ov['weight_states'].get('unknown', 0)}` / `{ov['missing_pairs']}` |",
        f"| Avg Known Answers (All / Real Persons) | `{ov['avg_known_per_entity']}` / `{ov['avg_known_per_real_entity']}` |",
        f"| Proposed Duplicate Entity Merges | `{len(dups_e)}` |",
        f"| Proposed Duplicate/Near-Dup Question Merges | `{len(dups_q)}` |",
        f"| Poor-Coverage Questions (`0-known` / `1-known` / `zero-var`) | `{poor_q['summary']['dead_zero_known']}` / `{poor_q['summary']['single_entity_known']}` / `{poor_q['summary']['zero_variance_multi']}` |",
        f"| Hard-to-Distinguish Entity Pairs (`real` / total) | `{hard['real_person_hard_pairs']}` / `{hard['total_hard_pairs']}` |",
        f"| Confusion Clusters (`0` strong diffs across `>=20` Qs) | `{len(hard['confusion_clusters'])}` |",
        f"| Suggested Non-Discrete Weight Normalizations | `{len(sugg['weight_normalizations'])}` |",
        "",
        "## 2. Duplicate Entities (Suggested Merge Candidates)",
        "",
        "Merging duplicate entries prevents probability splitting (e.g., identical characters tying near `0.50` each).",
        "",
        "| Priority | Keep (Richer) | Merge Candidate | Real? | Sim | Known (Keep/Merge/Shared/Transfer) | Reason |",
        "|---|---|---|---|---:|---|---|",
    ]
    for p in dups_e:
        st = p["stats"]
        lines.append(
            f"| {p['priority']} | `{p['keep_entity_id']}`: {p['keep_entity_name']} | "
            f"`{p['merge_entity_id']}`: {p['merge_entity_name']} | "
            f"{'Yes' if p['is_real_person'] else 'No'} | `{st['similarity']}` | "
            f"`{st['keep_known']}` / `{st['merge_known']}` / `{st['shared_known']}` / `+{st['transferable_known']}` | "
            f"{p['reason']} |"
        )

    lines.extend([
        "",
        "## 3. Duplicate & Near-Duplicate Questions (Real-Person Relevant First)",
        "",
        "| Priority | Keep Question | Retire/Merge Candidate | Real? | Sim | Known (Keep/Retire/+Transfer) | Reason |",
        "|---|---|---|---|---:|---|---|",
    ])
    for p in dups_q[:30]:
        st = p["stats"]
        lines.append(
            f"| {p['priority']} | `Q{p['keep_question_id']}`: {p['keep_question_text']} | "
            f"`Q{p['retire_question_id']}`: {p['retire_question_text']} | "
            f"{'Yes' if p['real_person_relevant'] else 'No'} | `{st['similarity']}` | "
            f"`{st['keep_known']}` / `{st['retire_known']}` / `+{st['transferable_known']}` | "
            f"{p['reason']} |"
        )

    lines.extend([
        "",
        "## 4. Poor-Coverage Questions",
        "",
        f"- **Dead (`0` known answers):** `{poor_q['summary']['dead_zero_known']}` questions",
        f"- **Single-entity (`1` known answer):** `{poor_q['summary']['single_entity_known']}` questions",
        f"- **Zero-variance (`>= 2` known, single polarity):** `{poor_q['summary']['zero_variance_multi']}` questions",
        f"- **Low-coverage two-sided (`< 20` known):** `{poor_q['summary']['low_coverage_two_sided']}` questions",
        "",
        "### Top Priority Real-Person Relevant Poor-Coverage Questions (Sample of 25)",
        "",
        "| Priority | Category | Question | Known | Pos / Neg | Reason |",
        "|---|---|---|---:|---|---|",
    ])
    combined_poor = (
        poor_q["items"]["zero_variance_multi"]
        + poor_q["items"]["dead_zero_known"]
        + poor_q["items"]["low_coverage_two_sided"]
        + poor_q["items"]["single_entity_known"][:10]
    )
    combined_poor.sort(key=lambda r: (0 if r["real_person_relevant"] else 1, r["category"], r["question_id"]))
    for q in combined_poor[:25]:
        st = q["stats"]
        lines.append(
            f"| {q['priority']} | `{q['category']}` | `Q{q['question_id']}`: {q['text']} | "
            f"`{st['known_count']}` (`{st['coverage_pct']}%`) | `{st['pos_ge_075']}` / `{st['neg_le_025']}` | "
            f"{q['reason']} |"
        )

    lines.extend([
        "",
        "## 5. Hard-to-Distinguish Entities & Real-Person Confusion Clusters",
        "",
        "Real people account for the highest failure rates and longest games (`25.11` avg questions vs `13.15` for fictional characters). Below are non-duplicate entity clusters tied across `>= 20` shared known questions with `0` strong differences.",
        "",
    ])
    for idx, c in enumerate(hard["confusion_clusters"], start=1):
        tag = "Real Person Cluster" if c["is_real_person_cluster"] else "Fictional Cluster"
        members_str = ", ".join(f"`{m['id']}` {m['name']} ({m['known_count']}k)" for m in c["members"])
        lines.append(
            f"{idx}. **[{c['priority']}] {tag} ({c['member_count']} entities, avg `{c['avg_known_answers']}` known):** {members_str}"
        )

    lines.extend([
        "",
        "### Ultra-Sparse Entities (`< 25` Known Answers, Real-Person Prioritized)",
        "",
        "| Entity | Real? | Known Answers | Description |",
        "|---|---|---:|---|",
    ])
    for sp in hard["sparse_entities_lt_25"]:
        lines.append(
            f"| `{sp['entity_id']}`: {sp['name']} | {'Yes' if sp['is_real_person'] else 'No'} | `{sp['known_count']}` | {sp['description']} |"
        )

    lines.extend([
        "",
        "## 6. Suggested Corrections & Missing Knowledge Entries (Human Review Queue)",
        "",
        "### 6.1 Cluster-Splitting Questions to Boost Real-Person Accuracy",
        "",
    ])
    for rec in sugg["cluster_splitting_questions"]:
        lines.append(f"- **[{rec['priority']}] {rec['cluster_label']}** — *{rec['reason']}* (e.g., {', '.join(rec['sample_members'])})")
        for q_text in rec["suggested_distinguishing_questions"]:
            lines.append(f"  - Proposed question: `{q_text}`")

    lines.extend([
        "",
        "### 6.2 Priority Missing Knowledge Backfill Queue (Real-Person Sparse & Tied Entities)",
        "",
        "| Priority | Entity | Question | Suggested Value (Review) | Reason |",
        "|---|---|---|---|---|",
    ])
    for item in sugg["missing_knowledge_backfill_queue"][:30]:
        sval = "`0.0`" if item["suggested_weight_for_review"] is not None else "_Needs verification_"
        lines.append(
            f"| {item['priority']} | `{item['entity_id']}`: {item['entity_name']} | "
            f"`Q{item['question_id']}`: {item['question_text']} | {sval} | {item['reason']} |"
        )

    lines.extend([
        "",
        "### 6.3 Weight Discretization Suggestions (First 20 of "
        f"{len(sugg['weight_normalizations'])})",
        "",
        "| Entity | Question | Current | Suggested | Reason |",
        "|---|---|---:|---:|---|",
    ])
    for wn in sugg["weight_normalizations"][:20]:
        lines.append(
            f"| `{wn['entity_id']}`: {wn['entity_name']} | `Q{wn['question_id']}`: {wn['question_text']} | "
            f"`{wn['current_weight']}` | `{wn['suggested_weight']}` | {wn['reason']} |"
        )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Knowledge Base Optimizer & proposal generator."
    )
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="SQLite database path (opened read-only).")
    parser.add_argument("--markdown", help="Optional path to write Markdown review report.")
    parser.add_argument("--json", help="Optional path to write structured JSON proposals.")
    args = parser.parse_args(argv)

    analysis = analyze_knowledge_base(args.db)
    report = render_markdown_report(analysis)

    if args.markdown:
        Path(args.markdown).write_text(report, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(
            json.dumps(analysis, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if not args.markdown and not args.json:
        print(report)
    else:
        print(
            json.dumps(
                {
                    "database": analysis["database"],
                    "overview": analysis["overview"],
                    "duplicate_entities": len(analysis["duplicate_entities"]),
                    "duplicate_questions": len(analysis["duplicate_questions"]),
                    "poor_coverage_summary": analysis["poor_coverage_questions"]["summary"],
                    "confusion_clusters": len(analysis["hard_to_distinguish_entities"]["confusion_clusters"]),
                    "weight_normalizations": len(analysis["suggested_corrections"]["weight_normalizations"]),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

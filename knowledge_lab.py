"""Web Knowledge Lab service: answer inspection, Gemini copy/paste assistant, quality checks, and audit rollback.

Storage-independent: operates solely through the injected ``UnitOfWork`` factory and reuses
pure analysis routines from ``kb_optimizer`` without touching SQLite files or external AI APIs.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any, Callable, Iterable, Literal
from urllib.parse import urlparse

import kb_optimizer
from repositories import KnowledgeBaseSnapshotData, UnitOfWork

ALLOWED_SOURCES = frozenset({"manual_edit", "gemini_import", "quality_suggestion"})
VALID_ANSWER_LABELS = ("yes", "probably_yes", "probably_no", "no", "unknown")

_ANSWER_TEXT_TO_CANONICAL: dict[str, tuple[str, float, str]] = {
    "yes": ("yes", 1.0, "known"),
    "y": ("yes", 1.0, "known"),
    "true": ("yes", 1.0, "known"),
    "1": ("yes", 1.0, "known"),
    "1.0": ("yes", 1.0, "known"),
    "نعم": ("yes", 1.0, "known"),
    "ايوه": ("yes", 1.0, "known"),
    "أجل": ("yes", 1.0, "known"),
    "probably_yes": ("probably_yes", 0.75, "known"),
    "probably yes": ("probably_yes", 0.75, "known"),
    "0.75": ("probably_yes", 0.75, "known"),
    "غالبا نعم": ("probably_yes", 0.75, "known"),
    "غالباً نعم": ("probably_yes", 0.75, "known"),
    "من المحتمل": ("probably_yes", 0.75, "known"),
    "probably_no": ("probably_no", 0.25, "known"),
    "probably no": ("probably_no", 0.25, "known"),
    "0.25": ("probably_no", 0.25, "known"),
    "غالبا لا": ("probably_no", 0.25, "known"),
    "غالباً لا": ("probably_no", 0.25, "known"),
    "على الاغلب لا": ("probably_no", 0.25, "known"),
    "على الأغلب لا": ("probably_no", 0.25, "known"),
    "no": ("no", 0.0, "known"),
    "n": ("no", 0.0, "known"),
    "false": ("no", 0.0, "known"),
    "0": ("no", 0.0, "known"),
    "0.0": ("no", 0.0, "known"),
    "لا": ("no", 0.0, "known"),
    "كلا": ("no", 0.0, "known"),
    "unknown": ("unknown", 0.5, "unknown"),
    "unk": ("unknown", 0.5, "unknown"),
    "0.5": ("unknown", 0.5, "unknown"),
    "لا اعلم": ("unknown", 0.5, "unknown"),
    "لا أعلم": ("unknown", 0.5, "unknown"),
    "غير معروف": ("unknown", 0.5, "unknown"),
    "skip": ("unknown", 0.5, "unknown"),
}

_LABEL_TO_AR: dict[str, str] = {
    "yes": "نعم (1.0)",
    "probably_yes": "غالباً نعم (0.75)",
    "probably_no": "غالباً لا (0.25)",
    "no": "لا (0.0)",
    "unknown": "غير معروف (0.5)",
    "missing": "مفقود",
    "not_applicable": "لا ينطبق",
    "non_discrete": "وزن غير قياسي",
}

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_FICTIONAL_GATE_QIDS = frozenset({3, 4, 21, 28, 101, 146, 244, 245})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _weight_state_to_label(weight: float | None, state: str | None) -> str:
    st = (state or "").strip().lower()
    if not st:
        return "missing"
    if st == "not_applicable":
        return "not_applicable"
    if st != "known" or weight is None or abs(float(weight) - 0.5) < 1e-6:
        return "unknown"
    w = float(weight)
    if abs(w - 1.0) < 1e-6:
        return "yes"
    if abs(w - 0.75) < 1e-6:
        return "probably_yes"
    if abs(w - 0.25) < 1e-6:
        return "probably_no"
    if abs(w) < 1e-6:
        return "no"
    return "non_discrete"


def normalize_answer_input(raw_answer: Any) -> tuple[str, float, str]:
    """Convert a string label or numeric weight into (canonical_label, weight, state)."""
    if isinstance(raw_answer, bool):
        raise ValueError("Answer cannot be boolean; use yes/probably_yes/probably_no/no/unknown")
    if isinstance(raw_answer, (int, float)):
        w = float(raw_answer)
        if abs(w - 1.0) < 1e-6:
            return ("yes", 1.0, "known")
        if abs(w - 0.75) < 1e-6:
            return ("probably_yes", 0.75, "known")
        if abs(w - 0.5) < 1e-6:
            return ("unknown", 0.5, "unknown")
        if abs(w - 0.25) < 1e-6:
            return ("probably_no", 0.25, "known")
        if abs(w) < 1e-6:
            return ("no", 0.0, "known")
        raise ValueError(f"Unsupported numeric weight {raw_answer!r}; allowed values: 0, 0.25, 0.5, 0.75, 1")

    key = " ".join(str(raw_answer or "").strip().lower().split())
    if key in _ANSWER_TEXT_TO_CANONICAL:
        return _ANSWER_TEXT_TO_CANONICAL[key]
    raise ValueError(f"Unsupported answer value: {raw_answer!r}")


def _extract_json_payload(raw_text: str) -> Any:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Gemini response text cannot be empty")
    match = _CODE_FENCE_RE.search(text)
    if match:
        text = match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        obj_start = text.find("{")
        arr_start = text.find("[")
        starts = [idx for idx in (obj_start, arr_start) if idx >= 0]
        if starts:
            start = min(starts)
            end = max(text.rfind("}"), text.rfind("]"))
            if end > start:
                return json.loads(text[start : end + 1])
        raise


def _validate_http_urls(raw_urls: Any) -> tuple[list[str], list[str]]:
    if raw_urls is None:
        return [], []
    if not isinstance(raw_urls, list):
        return [], ["source_urls must be a JSON array of http(s) URLs"]
    valid: list[str] = []
    errors: list[str] = []
    for item in raw_urls:
        url = str(item or "").strip()
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append(f"Invalid source URL: {url}")
        else:
            valid.append(url)
    return valid, errors


def _build_snapshot_maps(
    snapshot: KnowledgeBaseSnapshotData,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, dict[int, float]], dict[int, dict[int, float]]]:
    entities = [{"id": int(eid), "name": str(name), "description": str(desc)} for eid, name, desc in snapshot.entities]
    questions = [{"id": int(qid), "text": str(text)} for qid, text in snapshot.questions]
    e_known: dict[int, dict[int, float]] = {e["id"]: {} for e in entities}
    q_known: dict[int, dict[int, float]] = {q["id"]: {} for q in questions}
    for eid, qid, w in snapshot.known_weights:
        e_known.setdefault(int(eid), {})[int(qid)] = float(w)
        q_known.setdefault(int(qid), {})[int(eid)] = float(w)
    return entities, questions, e_known, q_known


def _infer_entity_category(entity_known: dict[int, float], description: str) -> str:
    real_flag = kb_optimizer._is_real_entity(entity_known)
    if real_flag is True:
        return "شخصية حقيقية"
    if real_flag is False:
        return "شخصية خيالية"
    if description.strip():
        return description.strip()
    return "غير محدد"


class KnowledgeLabService:
    """Application service backing the Admin Knowledge Lab workflows."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        *,
        on_kb_changed: Callable[[], None] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._on_kb_changed = on_kb_changed

    def search_entities(self, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 100))
        raw_q = (query or "").strip()
        norm_q = kb_optimizer.normalize_arabic(raw_q)
        raw_lower = raw_q.lower()

        with self._uow_factory() as uow:
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)

        entities, questions, e_known, _ = _build_snapshot_maps(snapshot)
        total_q = len(questions)
        results: list[tuple[int, int, str, dict[str, Any]]] = []
        for ent in entities:
            eid = ent["id"]
            name = ent["name"]
            desc = ent["description"]
            known_cnt = len(e_known.get(eid, {}))
            if raw_q:
                norm_name = kb_optimizer.normalize_arabic(name)
                norm_desc = kb_optimizer.normalize_arabic(desc)
                if (
                    raw_lower not in name.lower()
                    and raw_lower not in desc.lower()
                    and (not norm_q or (norm_q not in norm_name and norm_q not in norm_desc))
                ):
                    continue
                is_prefix = name.lower().startswith(raw_lower) or (norm_q and norm_name.startswith(norm_q))
                rank = 0 if is_prefix else 1
            else:
                rank = 0

            cov = round((known_cnt / total_q * 100.0) if total_q else 0.0, 1)
            item = {
                "id": eid,
                "name": name,
                "description": desc,
                "known_count": known_cnt,
                "total_questions": total_q,
                "coverage_pct": cov,
                "is_real_person": kb_optimizer._is_real_entity(e_known.get(eid, {})),
                "category": _infer_entity_category(e_known.get(eid, {}), desc),
            }
            results.append((rank, -known_cnt, name, item))

        results.sort(key=lambda t: (t[0], t[1], t[2]))
        return [t[3] for t in results[:capped]]

    def get_entity_answers(
        self,
        entity_id: int,
        *,
        filter_mode: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        if filter_mode not in ("all", "missing", "suspicious", "known"):
            raise ValueError("filter_mode must be one of: all, missing, suspicious, known")

        with self._uow_factory() as uow:
            entity = uow.kb.get_entity(int(entity_id))
            if not entity:
                raise ValueError(f"Entity {entity_id} not found")
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
            weight_rows = uow.kb.list_entity_weights(int(entity_id))

        entities, questions, e_known, q_known = _build_snapshot_maps(snapshot)
        ent_known = e_known.get(entity["id"], {})
        raw_by_q = {int(r["question_id"]): r for r in weight_rows}

        dup_qs = kb_optimizer.detect_duplicate_questions(questions, q_known)
        inconsistencies = kb_optimizer.detect_inconsistent_patterns(
            [entity],
            questions,
            {entity["id"]: ent_known},
            dup_qs,
        )
        contradiction_by_q: dict[int, dict[str, Any]] = {}
        for finding in inconsistencies:
            for qid in finding.get("question_ids", []):
                if qid not in contradiction_by_q:
                    contradiction_by_q[int(qid)] = finding

        norm_filter_q = kb_optimizer.normalize_arabic(query)
        raw_filter_lower = (query or "").strip().lower()

        items: list[dict[str, Any]] = []
        counts = {"total": len(questions), "known": 0, "missing": 0, "suspicious": 0}
        real_flag = kb_optimizer._is_real_entity(ent_known)

        for q in questions:
            qid = q["id"]
            qtext = q["text"]
            row = raw_by_q.get(qid)
            cur_weight = row["weight"] if row is not None else None
            cur_state = row["state"] if row is not None else "missing"
            cur_count = row["count"] if row is not None else 0
            label = _weight_state_to_label(cur_weight, cur_state)

            issue_type = "none"
            issue_reason: str | None = None
            confidence: float | None = None
            suggested_weight: float | None = None
            suggested_answer: str | None = None

            if label == "non_discrete" and cur_weight is not None:
                nearest = min(kb_optimizer.DISCRETE_KNOWN_VALUES, key=lambda dv: abs(dv - cur_weight))
                issue_type = "non_discrete"
                issue_reason = (
                    f"وزن قديم غير قياسي ({round(cur_weight, 4)}); يُفضّل تقريبه إلى {nearest}."
                )
                confidence = round(max(0.7, 1.0 - abs(nearest - cur_weight)), 3)
                suggested_weight = nearest
                suggested_answer = _weight_state_to_label(nearest, "known")
            elif qid in contradiction_by_q:
                finding = contradiction_by_q[qid]
                issue_type = "contradiction"
                issue_reason = str(finding["reason"])
                confidence = float(finding["confidence"])
                if real_flag is True and qid in _FICTIONAL_GATE_QIDS and cur_weight is not None and cur_weight >= 0.75:
                    suggested_weight = 0.0
                    suggested_answer = "no"
            elif cur_state not in ("known", "unknown", "not_applicable", "missing") or (
                cur_state in ("unknown", "not_applicable") and cur_weight is not None and abs(cur_weight - 0.5) > 1e-6
            ):
                issue_type = "suspicious"
                issue_reason = f"حالة غير متسقة ({cur_state}, weight={cur_weight})."
                confidence = 0.85
            elif label in ("missing", "unknown"):
                issue_type = "missing"
                if real_flag is True and qid in _FICTIONAL_GATE_QIDS:
                    issue_reason = "شخصية حقيقية بدون إجابة لبوابة خيالية؛ مرشح لإجابة لا (0.0)."
                    confidence = 0.9
                    suggested_weight = 0.0
                    suggested_answer = "no"

            if label in ("yes", "probably_yes", "probably_no", "no", "non_discrete"):
                counts["known"] += 1
            else:
                counts["missing"] += 1
            if issue_type in ("contradiction", "suspicious", "non_discrete"):
                counts["suspicious"] += 1

            # Filtering
            if filter_mode == "missing" and issue_type != "missing":
                continue
            if filter_mode == "suspicious" and issue_type not in ("contradiction", "suspicious", "non_discrete"):
                continue
            if filter_mode == "known" and cur_state != "known":
                continue
            if raw_filter_lower:
                norm_qt = kb_optimizer.normalize_arabic(qtext)
                if (
                    raw_filter_lower not in qtext.lower()
                    and str(qid) != raw_filter_lower
                    and (not norm_filter_q or norm_filter_q not in norm_qt)
                ):
                    continue

            items.append(
                {
                    "question_id": qid,
                    "question_text": qtext,
                    "state": cur_state,
                    "weight": cur_weight,
                    "count": cur_count,
                    "answer_label": label,
                    "answer_label_ar": _LABEL_TO_AR.get(label, label),
                    "issue_type": issue_type,
                    "issue_reason": issue_reason,
                    "confidence": confidence,
                    "suggested_weight": suggested_weight,
                    "suggested_answer": suggested_answer,
                }
            )

        # Sort suspicious/contradictions first so reviewers see high-impact fixes immediately
        priority_order = {"contradiction": 0, "non_discrete": 1, "suspicious": 2, "missing": 3, "none": 4}
        items.sort(key=lambda r: (priority_order.get(r["issue_type"], 5), r["question_id"]))

        cov = round((counts["known"] / counts["total"] * 100.0) if counts["total"] else 0.0, 1)
        return {
            "entity": {
                "id": entity["id"],
                "name": entity["name"],
                "description": entity["description"],
                "category": _infer_entity_category(ent_known, entity["description"]),
                "is_real_person": real_flag,
                "known_count": counts["known"],
                "missing_count": counts["missing"],
                "suspicious_count": counts["suspicious"],
                "total_questions": counts["total"],
                "coverage_pct": cov,
            },
            "summary": counts,
            "items": items,
        }

    def build_gemini_prompt(
        self,
        *,
        mode: Literal["entity", "selected_questions", "batch_entities"],
        entity_id: int | None = None,
        entity_ids: list[int] | None = None,
        question_ids: list[int] | None = None,
        include_existing: bool = True,
        max_questions: int = 30,
    ) -> dict[str, Any]:
        capped_q = max(1, min(int(max_questions), 80))
        with self._uow_factory() as uow:
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
            entities, questions, e_known, q_known = _build_snapshot_maps(snapshot)
            e_by_id = {e["id"]: e for e in entities}
            q_by_id = {q["id"]: q for q in questions}

            target_entities: list[dict[str, Any]] = []
            if mode in ("entity", "selected_questions"):
                if entity_id is None or int(entity_id) not in e_by_id:
                    raise ValueError(f"Valid entity_id is required for mode '{mode}'")
                target_entities = [e_by_id[int(entity_id)]]
            elif mode == "batch_entities":
                raw_ids = [int(x) for x in (entity_ids or [])]
                if not raw_ids:
                    raise ValueError("entity_ids must not be empty for batch_entities mode")
                if len(raw_ids) > 15:
                    raise ValueError("Batch prompt supports at most 15 entities per request")
                seen_e: set[int] = set()
                for eid in raw_ids:
                    if eid not in e_by_id:
                        raise ValueError(f"Entity {eid} not found")
                    if eid not in seen_e:
                        seen_e.add(eid)
                        target_entities.append(e_by_id[eid])
            else:
                raise ValueError(f"Unsupported prompt mode: {mode}")

            # Load raw weights for target entities when existing answers are requested
            weights_by_entity: dict[int, dict[int, dict[str, Any]]] = {}
            if include_existing:
                for ent in target_entities:
                    rows = uow.kb.list_entity_weights(ent["id"])
                    weights_by_entity[ent["id"]] = {int(r["question_id"]): r for r in rows}

        target_questions: list[dict[str, Any]] = []
        if mode == "selected_questions":
            q_ids = [int(x) for x in (question_ids or [])]
            if not q_ids:
                raise ValueError("question_ids must not be empty for selected_questions mode")
            seen_q: set[int] = set()
            for qid in q_ids:
                if qid not in q_by_id:
                    raise ValueError(f"Question {qid} not found")
                if qid not in seen_q:
                    seen_q.add(qid)
                    target_questions.append(q_by_id[qid])
        else:
            if question_ids:
                seen_q = set()
                for qid in question_ids:
                    qint = int(qid)
                    if qint not in q_by_id:
                        raise ValueError(f"Question {qint} not found")
                    if qint not in seen_q:
                        seen_q.add(qint)
                        target_questions.append(q_by_id[qint])
                target_questions = target_questions[:capped_q]
            else:
                # Prioritize questions missing on target entities & high discriminative impact
                scored_qs: list[tuple[int, int, int, int, dict[str, Any]]] = []
                for q in questions:
                    qid = q["id"]
                    missing_cnt = sum(1 for ent in target_entities if qid not in e_known.get(ent["id"], {}))
                    is_real_kw = any(kw in q["text"] for kw in kb_optimizer._REAL_PERSON_Q_KEYWORDS)
                    q_cov = len(q_known.get(qid, {}))
                    scored_qs.append((0 if missing_cnt > 0 else 1, -missing_cnt, 0 if is_real_kw else 1, -q_cov, q))
                scored_qs.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4]["id"]))
                target_questions = [t[4] for t in scored_qs[:capped_q]]

        entity_lines: list[str] = []
        for ent in target_entities:
            eid = ent["id"]
            cat = _infer_entity_category(e_known.get(eid, {}), ent["description"])
            desc_part = f" | الوصف: {ent['description']}" if ent["description"].strip() else ""
            entity_lines.append(f"- entity_id={eid} | الاسم: {ent['name']} | التصنيف: {cat}{desc_part}")

        question_lines: list[str] = []
        for q in target_questions:
            qid = q["id"]
            existing_notes: list[str] = []
            if include_existing:
                for ent in target_entities:
                    row = weights_by_entity.get(ent["id"], {}).get(qid)
                    if row is not None:
                        lbl = _weight_state_to_label(row["weight"], row["state"])
                        if len(target_entities) == 1:
                            existing_notes.append(f"الإجابة الحالية: {lbl} ({row['weight']})")
                        else:
                            existing_notes.append(f"entity {ent['id']}: {lbl}")
            suffix = f" [{'؛ '.join(existing_notes)}]" if existing_notes else ""
            question_lines.append(f"- question_id={qid} | {q['text']}{suffix}")

        schema_example = {
            "version": "1.0",
            "items": [
                {
                    "entity_id": target_entities[0]["id"],
                    "entity_name": target_entities[0]["name"],
                    "question_id": target_questions[0]["id"],
                    "question_text": target_questions[0]["text"],
                    "answer": "yes | probably_yes | probably_no | no | unknown",
                    "confidence": 0.95,
                    "evidence": "تفسير موجز ودقيق للحقيقة مع ذكر سبب الاختيار",
                    "source_urls": ["https://ar.wikipedia.org/wiki/..."],
                }
            ],
        }

        prompt_parts = [
            "أنت مساعد تدقيق معرفي للعبة المارد الذكي (Akinator).",
            "المطلوب: التحقق من صحة الإجابات أو إكمال الإجابات المفقودة للشخصيات والأسئلة المحددة أدناه.",
            "",
            "الشخصيات المستهدفة:",
            *entity_lines,
            "",
            "الأسئلة المطلوب مراجعتها:",
            *question_lines,
            "",
            "تعليمات الإجابة الصارمة:",
            '1. استخدم فقط أحد القيم الخمس الدقيقة في حقل "answer":',
            '   - "yes" (نعم أكيد)',
            '   - "probably_yes" (غالباً نعم)',
            '   - "probably_no" (غالباً لا)',
            '   - "no" (لا أكيد)',
            '   - "unknown" (غير مؤكد / لا تتوفر معلومة موثوقة)',
            "2. لا تخمّن بدون مصدر. إذا لم تجد دليلاً موثوقاً اختر \"unknown\".",
            "3. لكل إجابة غير unknown، اكتب دليلاً واضحاً في \"evidence\" وضع روابط مصادر موثوقة كاملة تبدأ بـ https:// في \"source_urls\".",
            "4. حافظ على تطابق entity_id و question_id بدقة كما وردت أعلاه.",
            "5. أخرج JSON صالحاً فقط (بدون أي نص أو شرح خارج JSON) مطابقاً للمخطط التالي تماماً:",
            json.dumps(schema_example, ensure_ascii=False, indent=2),
        ]

        return {
            "mode": mode,
            "entity_count": len(target_entities),
            "question_count": len(target_questions),
            "prompt": "\n".join(prompt_parts),
        }

    def parse_and_validate_gemini_response(self, raw_text: str) -> dict[str, Any]:
        """Parse and validate pasted Gemini JSON read-only against verified entities/questions."""
        parse_errors: list[str] = []
        try:
            payload = _extract_json_payload(raw_text)
        except json.JSONDecodeError as exc:
            return {
                "summary": {
                    "total": 0,
                    "valid": 0,
                    "new_fill": 0,
                    "changed": 0,
                    "conflict": 0,
                    "unchanged": 0,
                    "invalid": 0,
                },
                "items": [],
                "parse_errors": [f"تنسيق JSON غير صالح: {exc.msg} (سطر {exc.lineno})"],
            }

        if isinstance(payload, dict):
            raw_items = payload.get("items")
            if raw_items is None and all(k in payload for k in ("question_id", "answer")):
                raw_items = [payload]
        elif isinstance(payload, list):
            raw_items = payload
        else:
            raw_items = None

        if not isinstance(raw_items, list):
            return {
                "summary": {
                    "total": 0,
                    "valid": 0,
                    "new_fill": 0,
                    "changed": 0,
                    "conflict": 0,
                    "unchanged": 0,
                    "invalid": 0,
                },
                "items": [],
                "parse_errors": ["يجب أن يحتوي الرد على مصفوفة items أو قائمة كائنات JSON صالحة."],
            }

        with self._uow_factory() as uow:
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
            entities, questions, e_known, _ = _build_snapshot_maps(snapshot)
            e_by_id = {e["id"]: e for e in entities}
            q_by_id = {q["id"]: q for q in questions}
            e_by_norm = {kb_optimizer.normalize_arabic(e["name"]): e for e in entities if kb_optimizer.normalize_arabic(e["name"])}
            q_by_norm = {kb_optimizer.normalize_arabic(q["text"]): q for q in questions if kb_optimizer.normalize_arabic(q["text"])}

            # Load raw DB weights for referenced entities on demand (including unknown/not_applicable/0.5)
            candidate_eids: set[int] = set()
            for row in raw_items:
                if isinstance(row, dict) and isinstance(row.get("entity_id"), int) and row["entity_id"] in e_by_id:
                    candidate_eids.add(int(row["entity_id"]))
                elif isinstance(row, dict) and isinstance(row.get("entity_name"), str):
                    matched_e = e_by_norm.get(kb_optimizer.normalize_arabic(row["entity_name"]))
                    if matched_e:
                        candidate_eids.add(matched_e["id"])

            raw_weights_by_entity: dict[int, dict[int, dict[str, Any]]] = {}
            for eid in sorted(candidate_eids):
                raw_weights_by_entity[eid] = {
                    int(r["question_id"]): r for r in uow.kb.list_entity_weights(eid)
                }

        validated_items: list[dict[str, Any]] = []
        seen_pairs: dict[tuple[int, int], list[int]] = {}

        for idx, entry in enumerate(raw_items):
            if not isinstance(entry, dict):
                validated_items.append(
                    {
                        "index": idx,
                        "status": "invalid",
                        "entity_id": None,
                        "entity_name": "",
                        "question_id": None,
                        "question_text": "",
                        "current_answer": None,
                        "current_weight": None,
                        "current_state": None,
                        "proposed_answer": None,
                        "proposed_weight": None,
                        "proposed_state": None,
                        "confidence": None,
                        "evidence": "",
                        "source_urls": [],
                        "warnings": [],
                        "errors": ["العنصر ليس كائن JSON صالحاً."],
                    }
                )
                continue

            errors: list[str] = []
            warnings: list[str] = []

            # Match entity
            matched_entity: dict[str, Any] | None = None
            raw_eid = entry.get("entity_id")
            raw_ename = str(entry.get("entity_name") or "").strip()
            if raw_eid is not None and not isinstance(raw_eid, bool):
                try:
                    eid_int = int(raw_eid)
                except (ValueError, TypeError):
                    eid_int = -1
                matched_entity = e_by_id.get(eid_int)
                if matched_entity is None:
                    errors.append(f"entity_id={raw_eid} غير موجود في قاعدة المعرفة المعتمدة.")
                elif raw_ename and kb_optimizer.normalize_arabic(raw_ename) != kb_optimizer.normalize_arabic(matched_entity["name"]):
                    warnings.append(
                        f"اسم الشخصية في الرد ({raw_ename}) لا يطابق اسم المعرف ({matched_entity['name']})."
                    )
            elif raw_ename:
                matched_entity = e_by_norm.get(kb_optimizer.normalize_arabic(raw_ename))
                if matched_entity is None:
                    errors.append(f"تعذّر مطابقة اسم الشخصية: {raw_ename}")
            else:
                errors.append("entity_id أو entity_name مطلوب.")

            # Match question
            matched_question: dict[str, Any] | None = None
            raw_qid = entry.get("question_id")
            raw_qtext = str(entry.get("question_text") or "").strip()
            if raw_qid is not None and not isinstance(raw_qid, bool):
                try:
                    qid_int = int(raw_qid)
                except (ValueError, TypeError):
                    qid_int = -1
                matched_question = q_by_id.get(qid_int)
                if matched_question is None:
                    errors.append(f"question_id={raw_qid} غير موجود في الأسئلة المعتمدة.")
                elif raw_qtext and kb_optimizer.normalize_arabic(raw_qtext) != kb_optimizer.normalize_arabic(matched_question["text"]):
                    warnings.append(
                        f"نص السؤال في الرد يختلف عن نص المعرف Q{matched_question['id']}."
                    )
            elif raw_qtext:
                matched_question = q_by_norm.get(kb_optimizer.normalize_arabic(raw_qtext))
                if matched_question is None:
                    errors.append(f"تعذّر مطابقة نص السؤال: {raw_qtext}")
            else:
                errors.append("question_id أو question_text مطلوب.")

            # Parse answer
            prop_label: str | None = None
            prop_weight: float | None = None
            prop_state: str | None = None
            raw_ans = entry.get("answer")
            if raw_ans is None and "weight" in entry:
                raw_ans = entry.get("weight")
            try:
                prop_label, prop_weight, prop_state = normalize_answer_input(raw_ans)
            except ValueError as exc:
                errors.append(str(exc))

            # Confidence
            conf: float | None = None
            if "confidence" in entry and entry["confidence"] is not None:
                try:
                    conf_val = float(entry["confidence"])
                    if 0.0 <= conf_val <= 1.0:
                        conf = round(conf_val, 3)
                    else:
                        warnings.append("قيمة confidence خارج النطاق 0..1.")
                except (ValueError, TypeError):
                    warnings.append("قيمة confidence ليست رقماً صالحاً.")

            evidence = str(entry.get("evidence") or "").strip()
            urls, url_errors = _validate_http_urls(entry.get("source_urls"))
            errors.extend(url_errors)

            if prop_state == "known":
                if not evidence:
                    warnings.append("لا يوجد دليل (evidence) مرفق لهذه الإجابة.")
                if not urls:
                    warnings.append("لا توجد روابط مصادر (source_urls) مرفقة لهذه الإجابة.")

            cur_weight: float | None = None
            cur_state: str | None = None
            cur_label: str | None = None
            status = "invalid"

            if not errors and matched_entity is not None and matched_question is not None and prop_weight is not None and prop_state is not None:
                eid = matched_entity["id"]
                qid = matched_question["id"]
                cur_row = raw_weights_by_entity.get(eid, {}).get(qid)
                cur_weight = cur_row["weight"] if cur_row is not None else None
                cur_state = cur_row["state"] if cur_row is not None else "missing"
                cur_label = _weight_state_to_label(cur_weight, cur_state)

                is_conflict = False
                if cur_state == "known" and cur_weight is not None:
                    if prop_state == "known" and abs(prop_weight - cur_weight) >= 0.5:
                        is_conflict = True
                        warnings.append(
                            f"تعارض قوي مع القيمة الحالية ({_LABEL_TO_AR.get(cur_label, str(cur_weight))})."
                        )

                # Real-person vs fictional gate contradiction guard
                ent_known_map = e_known.get(eid, {})
                is_real = kb_optimizer._is_real_entity(ent_known_map)
                if is_real is True and qid in _FICTIONAL_GATE_QIDS and prop_weight >= 0.75:
                    is_conflict = True
                    warnings.append("يتعارض مع كون الشخصية حقيقية (Q1 >= 0.75).")
                elif qid == 1 and prop_weight <= 0.25 and any(ent_known_map.get(fq, 0.0) >= 0.75 for fq in _FICTIONAL_GATE_QIDS) is False and ent_known_map.get(1, 0.0) >= 0.75:
                    is_conflict = True
                    warnings.append("يغيّر تصنيف الشخصية من حقيقية إلى خيالية.")

                if is_conflict:
                    status = "conflict"
                elif cur_label == prop_label or (
                    cur_state in ("missing", "unknown") and prop_label == "unknown"
                ):
                    status = "unchanged"
                elif cur_label in ("missing", "unknown", "not_applicable"):
                    status = "new_fill"
                else:
                    status = "changed"

                seen_pairs.setdefault((eid, qid), []).append(idx)

            validated_items.append(
                {
                    "index": idx,
                    "status": status,
                    "entity_id": matched_entity["id"] if matched_entity else None,
                    "entity_name": matched_entity["name"] if matched_entity else raw_ename,
                    "question_id": matched_question["id"] if matched_question else None,
                    "question_text": matched_question["text"] if matched_question else raw_qtext,
                    "current_answer": cur_label,
                    "current_answer_ar": _LABEL_TO_AR.get(cur_label or "", cur_label or "غير معروف"),
                    "current_weight": cur_weight,
                    "current_state": cur_state,
                    "proposed_answer": prop_label,
                    "proposed_answer_ar": _LABEL_TO_AR.get(prop_label or "", prop_label or ""),
                    "proposed_weight": prop_weight,
                    "proposed_state": prop_state,
                    "confidence": conf,
                    "evidence": evidence,
                    "source_urls": urls,
                    "warnings": warnings,
                    "errors": errors,
                }
            )

        # Mark conflicting duplicate items in the same Gemini response batch
        for indices in seen_pairs.values():
            if len(indices) > 1:
                answers = {validated_items[i]["proposed_answer"] for i in indices}
                msg = (
                    "تكرار نفس السؤال والشخصية بإجابات متعارضة داخل نفس الرد."
                    if len(answers) > 1
                    else "تكرار نفس السؤال والشخصية أكثر من مرة داخل الرد."
                )
                for i in indices:
                    if msg not in validated_items[i]["warnings"]:
                        validated_items[i]["warnings"].append(msg)
                    if len(answers) > 1:
                        validated_items[i]["status"] = "conflict"

        summary = {
            "total": len(validated_items),
            "valid": sum(1 for it in validated_items if it["status"] != "invalid"),
            "new_fill": sum(1 for it in validated_items if it["status"] == "new_fill"),
            "changed": sum(1 for it in validated_items if it["status"] == "changed"),
            "conflict": sum(1 for it in validated_items if it["status"] == "conflict"),
            "unchanged": sum(1 for it in validated_items if it["status"] == "unchanged"),
            "invalid": sum(1 for it in validated_items if it["status"] == "invalid"),
        }
        return {"summary": summary, "items": validated_items, "parse_errors": parse_errors}

    def apply_corrections(
        self,
        corrections: list[dict[str, Any]],
        *,
        reviewer_note: str = "",
    ) -> dict[str, Any]:
        """Explicitly approve and persist validated weight corrections with full audit history."""
        if not corrections:
            raise ValueError("At least one correction item is required")

        normalized_items: list[dict[str, Any]] = []
        seen_keys: set[tuple[int, int]] = set()
        for raw in corrections:
            eid = int(raw["entity_id"])
            qid = int(raw["question_id"])
            if (eid, qid) in seen_keys:
                raise ValueError(f"Duplicate correction for entity {eid}, question {qid}")
            seen_keys.add((eid, qid))

            raw_ans = raw.get("answer")
            if raw_ans is None:
                raw_ans = raw.get("weight")
            label, weight, state = normalize_answer_input(raw_ans)

            source = str(raw.get("source") or "manual_edit").strip()
            if source not in ALLOWED_SOURCES:
                raise ValueError(f"Unsupported correction source: {source}")

            urls, url_errors = _validate_http_urls(raw.get("source_urls"))
            if url_errors:
                raise ValueError(url_errors[0])

            evidence = str(raw.get("evidence") or "").strip()
            raw_conf = raw.get("confidence")
            conf = round(float(raw_conf), 3) if raw_conf is not None else None
            item_note = str(raw.get("note") or reviewer_note or "").strip()

            normalized_items.append(
                {
                    "entity_id": eid,
                    "question_id": qid,
                    "answer_label": label,
                    "weight": weight,
                    "state": state,
                    "source": source,
                    "evidence": evidence,
                    "source_urls": urls,
                    "confidence": conf,
                    "note": item_note,
                }
            )

        now_iso = _utc_now_iso()
        applied: list[dict[str, Any]] = []
        with self._uow_factory() as uow:
            with uow.transaction("IMMEDIATE"):
                for item in normalized_items:
                    eid = item["entity_id"]
                    qid = item["question_id"]
                    entity = uow.kb.get_entity(eid)
                    if not entity:
                        raise ValueError(f"Entity {eid} not found")
                    question = uow.kb.get_question(qid)
                    if not question:
                        raise ValueError(f"Question {qid} not found")

                    existing = uow.kb.get_weight(eid, qid)
                    if existing is None:
                        old_snapshot: dict[str, Any] = {
                            "existed": False,
                            "weight": None,
                            "state": "missing",
                            "count": 0,
                        }
                        old_count = 0
                    else:
                        old_snapshot = {
                            "existed": True,
                            "weight": existing["weight"],
                            "state": existing["state"],
                            "count": existing["count"],
                        }
                        old_count = int(existing["count"])

                    new_count = max(1, old_count + 1) if item["state"] == "known" else old_count
                    uow.review.upsert_verified_weight(
                        eid,
                        qid,
                        weight=item["weight"],
                        count=new_count,
                        state=item["state"],
                    )

                    new_snapshot = {
                        "existed": True,
                        "entity_id": eid,
                        "question_id": qid,
                        "answer_label": item["answer_label"],
                        "weight": item["weight"],
                        "state": item["state"],
                        "count": new_count,
                        "source": item["source"],
                        "evidence": item["evidence"],
                        "source_urls": item["source_urls"],
                        "confidence": item["confidence"],
                        "reviewer_action": "approved",
                    }
                    uow.review.record_audit_and_bump_kb(
                        action="lab_weight_correction",
                        target_type="weight",
                        target_id=f"{eid}:{qid}",
                        target_label=f"{entity['name']} | {question['text']}",
                        old_value=old_snapshot,
                        new_value=new_snapshot,
                        proposal_id=None,
                        note=item["note"],
                        bump_version=True,
                        created_at=now_iso,
                    )
                    applied.append(
                        {
                            "entity_id": eid,
                            "question_id": qid,
                            "entity_name": entity["name"],
                            "question_text": question["text"],
                            "answer_label": item["answer_label"],
                            "weight": item["weight"],
                            "state": item["state"],
                        }
                    )
                kb_version = uow.kb.get_kb_version()

        if self._on_kb_changed is not None:
            self._on_kb_changed()

        return {"applied_count": len(applied), "kb_version": kb_version, "items": applied}

    def get_quality_report(self) -> dict[str, Any]:
        """Run kb_optimizer snapshot analysis over the configured knowledge repository."""
        with self._uow_factory() as uow:
            snapshot = uow.kb.fetch_snapshot_data(load_known_only=True)
            state_counts = uow.kb.get_weight_state_counts()

        entities, questions, _, _ = _build_snapshot_maps(snapshot)
        total_weight_rows = sum(state_counts.values()) if state_counts else len(snapshot.known_weights)
        analysis = kb_optimizer.analyze_snapshot(
            entities,
            questions,
            snapshot.known_weights,
            state_counts=state_counts,
            total_weight_rows=total_weight_rows,
            source_label="active_repository",
        )
        return {
            "overview": analysis["overview"],
            "duplicate_entities": analysis["duplicate_entities"][:40],
            "duplicate_questions": analysis["duplicate_questions"][:40],
            "poor_coverage_questions": {
                "summary": analysis["poor_coverage_questions"]["summary"],
                "items": {
                    k: v[:30] for k, v in analysis["poor_coverage_questions"]["items"].items()
                },
            },
            "hard_to_distinguish_entities": {
                "total_hard_pairs": analysis["hard_to_distinguish_entities"]["total_hard_pairs"],
                "real_person_hard_pairs": analysis["hard_to_distinguish_entities"]["real_person_hard_pairs"],
                "confusion_clusters": analysis["hard_to_distinguish_entities"]["confusion_clusters"][:20],
                "top_pairs": analysis["hard_to_distinguish_entities"]["top_pairs"][:25],
                "sparse_entities_lt_25": analysis["hard_to_distinguish_entities"]["sparse_entities_lt_25"][:40],
            },
            "inconsistent_patterns": analysis["inconsistent_patterns"][:50],
            "suggested_corrections": {
                "weight_normalizations": analysis["suggested_corrections"]["weight_normalizations"][:40],
                "missing_knowledge_backfill_queue": analysis["suggested_corrections"]["missing_knowledge_backfill_queue"][:40],
                "cluster_splitting_questions": analysis["suggested_corrections"]["cluster_splitting_questions"][:20],
            },
        }

    def list_history(self, *, limit: int = 100, entity_id: int | None = None) -> dict[str, Any]:
        """Return recent audit log entries with rollback eligibility status."""
        prefix = f"{int(entity_id)}:" if entity_id is not None else None
        with self._uow_factory() as uow:
            rows = uow.review.list_audit_log(
                limit=limit,
                target_type="weight" if prefix is not None else None,
                target_id_prefix=prefix,
            )
            rollback_rows = uow.review.list_audit_log(limit=500, target_type="weight")

        rolled_back_ids: set[int] = set()
        for rb in rollback_rows:
            if rb["action"] == "lab_weight_rollback" and isinstance(rb["new_value"], dict):
                ref = rb["new_value"].get("rolled_back_audit_id")
                if ref is not None:
                    rolled_back_ids.add(int(ref))

        items: list[dict[str, Any]] = []
        for row in rows:
            eid: int | None = None
            qid: int | None = None
            if row["target_type"] == "weight" and ":" in row["target_id"]:
                parts = row["target_id"].split(":", 1)
                try:
                    eid, qid = int(parts[0]), int(parts[1])
                except ValueError:
                    eid, qid = None, None

            new_val = row["new_value"] if isinstance(row["new_value"], dict) else {}
            old_val = row["old_value"] if isinstance(row["old_value"], dict) else {}
            is_rolled_back = row["id"] in rolled_back_ids
            can_rollback = (
                row["action"] == "lab_weight_correction"
                and row["target_type"] == "weight"
                and eid is not None
                and qid is not None
                and not is_rolled_back
            )
            items.append(
                {
                    "id": row["id"],
                    "action": row["action"],
                    "target_type": row["target_type"],
                    "entity_id": eid,
                    "question_id": qid,
                    "target_label": row["target_label"],
                    "old_value": old_val or row["old_value"],
                    "new_value": new_val or row["new_value"],
                    "source": new_val.get("source") or ("review_service" if row["proposal_id"] else row["action"]),
                    "evidence": new_val.get("evidence") or "",
                    "source_urls": new_val.get("source_urls") if isinstance(new_val.get("source_urls"), list) else [],
                    "reviewer_action": new_val.get("reviewer_action") or row["action"],
                    "note": row["note"],
                    "created_at": row["created_at"],
                    "can_rollback": can_rollback,
                    "is_rolled_back": is_rolled_back,
                }
            )
        return {"items": items, "count": len(items)}

    def rollback_change(self, audit_id: int, *, note: str = "") -> dict[str, Any]:
        """Safely restore the exact weight/state recorded before a Lab correction."""
        now_iso = _utc_now_iso()
        with self._uow_factory() as uow:
            with uow.transaction("IMMEDIATE"):
                entry = uow.review.get_audit_entry(int(audit_id))
                if not entry:
                    raise ValueError(f"Audit entry {audit_id} not found")
                if entry["action"] != "lab_weight_correction" or entry["target_type"] != "weight":
                    raise ValueError(f"Audit entry {audit_id} is not a reversible Knowledge Lab weight correction")
                if ":" not in entry["target_id"]:
                    raise ValueError(f"Invalid weight target_id in audit entry {audit_id}")

                eid_str, qid_str = entry["target_id"].split(":", 1)
                eid, qid = int(eid_str), int(qid_str)

                existing_audits = uow.review.list_audit_log(
                    limit=500,
                    target_type="weight",
                    target_id_prefix=entry["target_id"],
                )
                for other in existing_audits:
                    if (
                        other["action"] == "lab_weight_rollback"
                        and isinstance(other["new_value"], dict)
                        and other["new_value"].get("rolled_back_audit_id") == int(audit_id)
                    ):
                        raise ValueError(f"Audit entry {audit_id} has already been rolled back")

                old_val = entry["old_value"]
                if not isinstance(old_val, dict):
                    raise ValueError(f"Audit entry {audit_id} has no valid pre-change snapshot")

                current_weight = uow.kb.get_weight(eid, qid)
                current_snapshot = (
                    {
                        "existed": True,
                        "weight": current_weight["weight"],
                        "state": current_weight["state"],
                        "count": current_weight["count"],
                    }
                    if current_weight is not None
                    else {"existed": False, "weight": None, "state": "missing", "count": 0}
                )

                if old_val.get("existed"):
                    prev_weight = old_val.get("weight")
                    prev_state = str(old_val.get("state") or "unknown")
                    prev_count = int(old_val.get("count") or 0)
                    uow.review.upsert_verified_weight(
                        eid,
                        qid,
                        weight=0.5 if prev_weight is None else float(prev_weight),
                        count=prev_count,
                        state=prev_state,
                    )
                else:
                    uow.review.delete_verified_weight(eid, qid)

                uow.review.record_audit_and_bump_kb(
                    action="lab_weight_rollback",
                    target_type="weight",
                    target_id=entry["target_id"],
                    target_label=entry["target_label"],
                    old_value=current_snapshot,
                    new_value={
                        "rolled_back_audit_id": int(audit_id),
                        "restored_value": old_val,
                        "source": "rollback",
                        "reviewer_action": "rolled_back",
                    },
                    proposal_id=None,
                    note=(note or "").strip() or f"Rollback of audit #{audit_id}",
                    bump_version=True,
                    created_at=now_iso,
                )
                kb_version = uow.kb.get_kb_version()

        if self._on_kb_changed is not None:
            self._on_kb_changed()

        return {
            "status": "rolled_back",
            "audit_id": int(audit_id),
            "entity_id": eid,
            "question_id": qid,
            "kb_version": kb_version,
        }

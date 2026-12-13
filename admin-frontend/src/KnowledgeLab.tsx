import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCopy,
  FileJson,
  History,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  Wrench,
  XCircle,
} from "lucide-react";
import {
  applyLabCorrections,
  buildGeminiPrompt,
  fetchLabEntityAnswers,
  fetchLabHistory,
  fetchLabQualityReport,
  parseGeminiResponse,
  rollbackLabChange,
  searchLabEntities,
} from "./api";
import type {
  GeminiParseResponse,
  GeminiPromptResponse,
  LabAnswerValue,
  LabCorrectionInput,
  LabEntityAnswersResponse,
  LabEntitySummary,
  LabHistoryItem,
  LabQualityReport,
} from "./types";

type LabSubTab = "answers" | "gemini_import" | "quality" | "history";

const ANSWER_OPTIONS: Array<{ value: LabAnswerValue; label: string; short: string }> = [
  { value: "yes", label: "نعم (1.0)", short: "نعم" },
  { value: "probably_yes", label: "غالباً نعم (0.75)", short: "غالباً نعم" },
  { value: "probably_no", label: "غالباً لا (0.25)", short: "غالباً لا" },
  { value: "no", label: "لا (0.0)", short: "لا" },
  { value: "unknown", label: "غير معروف (0.5)", short: "غير معروف" },
];

interface StagedItem {
  key: string;
  entity_id: number;
  entity_name: string;
  question_id: number;
  question_text: string;
  current_label: string;
  answer: LabAnswerValue;
  source: "manual_edit" | "quality_suggestion";
  evidence: string;
  confidence?: number;
}

interface Props {
  onError: (err: unknown) => void;
  onNotice: (text: string, isError?: boolean) => void;
  onKnowledgeChanged: () => Promise<void>;
}

function formatAuditValue(val: Record<string, unknown> | null): string {
  if (!val) return "—";
  if (val.existed === false) return "غير موجود";
  const st = typeof val.state === "string" ? val.state : "";
  const w = val.weight !== undefined && val.weight !== null ? String(val.weight) : "";
  const lbl = typeof val.answer_label === "string" ? val.answer_label : st;
  return w ? `${lbl} (${w})` : lbl || JSON.stringify(val);
}

function statusBadgeClass(status: string): string {
  if (status === "new_fill") return "badge badge-ok";
  if (status === "changed") return "badge badge-warn";
  if (status === "conflict" || status === "invalid") return "badge badge-bad";
  return "badge";
}

function statusLabelAr(status: string): string {
  switch (status) {
    case "new_fill":
      return "إكمال جديد";
    case "changed":
      return "تعديل";
    case "conflict":
      return "تعارض";
    case "invalid":
      return "غير صالح";
    case "unchanged":
      return "بدون تغيير";
    default:
      return status;
  }
}

export default function KnowledgeLab({ onError, onNotice, onKnowledgeChanged }: Props) {
  const [subTab, setSubTab] = useState<LabSubTab>("answers");
  const [busy, setBusy] = useState(false);

  // A. Entity list & answer editor
  const [entityQuery, setEntityQuery] = useState("");
  const [entities, setEntities] = useState<LabEntitySummary[]>([]);
  const [selectedEntityId, setSelectedEntityId] = useState<number | null>(null);
  const [batchEntityIds, setBatchEntityIds] = useState<number[]>([]);
  const [answerFilter, setAnswerFilter] = useState<"all" | "missing" | "suspicious" | "known">("all");
  const [questionQuery, setQuestionQuery] = useState("");
  const [entityAnswers, setEntityAnswers] = useState<LabEntityAnswersResponse | null>(null);
  const [selectedQuestionIds, setSelectedQuestionIds] = useState<number[]>([]);
  const [staged, setStaged] = useState<Record<string, StagedItem>>({});
  const [stagedNote, setStagedNote] = useState("");

  // B. Gemini prompt assistant
  const [includeExistingInPrompt, setIncludeExistingInPrompt] = useState(true);
  const [generatedPrompt, setGeneratedPrompt] = useState<GeminiPromptResponse | null>(null);

  // C. Gemini JSON importer
  const [rawGeminiText, setRawGeminiText] = useState("");
  const [parsedResult, setParsedResult] = useState<GeminiParseResponse | null>(null);
  const [importSelected, setImportSelected] = useState<Record<number, boolean>>({});
  const [importOverrides, setImportOverrides] = useState<Record<number, LabAnswerValue>>({});
  const [importRejected, setImportRejected] = useState<Record<number, boolean>>({});

  // D. Quality report
  const [qualityReport, setQualityReport] = useState<LabQualityReport | null>(null);

  // E. Change history & rollback
  const [historyItems, setHistoryItems] = useState<LabHistoryItem[]>([]);
  const [confirmRollbackId, setConfirmRollbackId] = useState<number | null>(null);

  const loadEntities = useCallback(
    async (q = entityQuery) => {
      try {
        const res = await searchLabEntities(q, 40);
        setEntities(res.items);
        if (res.items.length > 0 && selectedEntityId === null) {
          setSelectedEntityId(res.items[0].id);
        }
      } catch (err) {
        onError(err);
      }
    },
    [entityQuery, onError, selectedEntityId],
  );

  const loadEntityAnswers = useCallback(
    async (eid: number, filter = answerFilter, q = questionQuery) => {
      setBusy(true);
      try {
        const res = await fetchLabEntityAnswers(eid, filter, q);
        setEntityAnswers(res);
      } catch (err) {
        onError(err);
      } finally {
        setBusy(false);
      }
    },
    [answerFilter, onError, questionQuery],
  );

  const loadQuality = useCallback(async () => {
    setBusy(true);
    try {
      const report = await fetchLabQualityReport();
      setQualityReport(report);
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }, [onError]);

  const loadHistory = useCallback(async () => {
    setBusy(true);
    try {
      const res = await fetchLabHistory(100);
      setHistoryItems(res.items);
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }, [onError]);

  useEffect(() => {
    void loadEntities("");
    // Initial mount load
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (selectedEntityId !== null) {
      void loadEntityAnswers(selectedEntityId, answerFilter, questionQuery);
    }
  }, [selectedEntityId, answerFilter, questionQuery, loadEntityAnswers]);

  useEffect(() => {
    if (subTab === "quality" && !qualityReport) {
      void loadQuality();
    } else if (subTab === "history") {
      void loadHistory();
    }
  }, [subTab, qualityReport, loadQuality, loadHistory]);

  const stagedList = useMemo(() => Object.values(staged), [staged]);

  function stageCorrection(
    eid: number,
    ename: string,
    qid: number,
    qtext: string,
    currentLabel: string,
    answer: LabAnswerValue,
    source: "manual_edit" | "quality_suggestion" = "manual_edit",
    evidence = "",
    confidence?: number,
  ) {
    const key = `${eid}:${qid}`;
    setStaged((prev) => ({
      ...prev,
      [key]: {
        key,
        entity_id: eid,
        entity_name: ename,
        question_id: qid,
        question_text: qtext,
        current_label: currentLabel,
        answer,
        source,
        evidence,
        confidence,
      },
    }));
  }

  function unstageKey(key: string) {
    setStaged((prev) => {
      const copy = { ...prev };
      delete copy[key];
      return copy;
    });
  }

  async function handleApproveStaged() {
    if (stagedList.length === 0) return;
    setBusy(true);
    try {
      const payload: LabCorrectionInput[] = stagedList.map((s) => ({
        entity_id: s.entity_id,
        question_id: s.question_id,
        answer: s.answer,
        source: s.source,
        evidence: s.evidence,
        confidence: s.confidence,
        note: stagedNote,
      }));
      const res = await applyLabCorrections(payload, stagedNote);
      setStaged({});
      setStagedNote("");
      onNotice(`تم اعتماد ${res.applied_count} تعديل(ات) بنجاح (الإصدار v${res.kb_version}).`, false);
      if (selectedEntityId !== null) {
        await loadEntityAnswers(selectedEntityId, answerFilter, questionQuery);
      }
      setQualityReport(null);
      await onKnowledgeChanged();
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleGenerateAndCopyPrompt(mode: "entity" | "selected_questions" | "batch_entities") {
    setBusy(true);
    try {
      const res = await buildGeminiPrompt({
        mode,
        entity_id: selectedEntityId ?? undefined,
        entity_ids: mode === "batch_entities" ? batchEntityIds : undefined,
        question_ids: mode === "selected_questions" ? selectedQuestionIds : undefined,
        include_existing: includeExistingInPrompt,
        max_questions: 30,
      });
      setGeneratedPrompt(res);
      try {
        await navigator.clipboard.writeText(res.prompt);
        onNotice(`تم إنشاء ونسخ Prompt (${res.entity_count} شخصية × ${res.question_count} سؤال) إلى الحافظة.`, false);
      } catch {
        onNotice("تم إنشاء Prompt أسفل الصفحة؛ انسخه يدوياً من مربع النص.", false);
      }
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleParseGemini() {
    if (!rawGeminiText.trim()) {
      onNotice("ألصق رد Gemini أولاً قبل التحليل.", true);
      return;
    }
    setBusy(true);
    try {
      const res = await parseGeminiResponse(rawGeminiText);
      setParsedResult(res);
      const nextSel: Record<number, boolean> = {};
      const nextOver: Record<number, LabAnswerValue> = {};
      for (const item of res.items) {
        if (item.proposed_answer) {
          nextOver[item.index] = item.proposed_answer;
        }
        if (item.status === "new_fill" || item.status === "changed") {
          nextSel[item.index] = true;
        }
      }
      setImportSelected(nextSel);
      setImportOverrides(nextOver);
      setImportRejected({});
      onNotice(
        `تم تحليل الرد (قراءة فقط): ${res.summary.total} عنصر — ${res.summary.new_fill} إكمال جديد، ${res.summary.changed} تعديل، ${res.summary.conflict} تعارض، ${res.summary.invalid} غير صالح.`,
        false,
      );
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleApproveImportRows(indices: number[]) {
    if (!parsedResult || indices.length === 0) return;
    const corrections: LabCorrectionInput[] = [];
    for (const idx of indices) {
      const item = parsedResult.items.find((it) => it.index === idx);
      if (!item || item.status === "invalid" || !item.entity_id || !item.question_id) continue;
      const chosenAns = importOverrides[idx] ?? item.proposed_answer;
      if (!chosenAns) continue;
      corrections.push({
        entity_id: item.entity_id,
        question_id: item.question_id,
        answer: chosenAns,
        source: "gemini_import",
        evidence: item.evidence,
        source_urls: item.source_urls,
        confidence: item.confidence ?? undefined,
      });
    }
    if (corrections.length === 0) {
      onNotice("لا توجد صفوف صالحة محددة للاعتماد.", true);
      return;
    }
    setBusy(true);
    try {
      const res = await applyLabCorrections(corrections, "Gemini response review approval");
      onNotice(`تم اعتماد ${res.applied_count} تعديل من رد Gemini (الإصدار v${res.kb_version}).`, false);
      await handleParseGemini();
      if (selectedEntityId !== null) {
        await loadEntityAnswers(selectedEntityId, answerFilter, questionQuery);
      }
      setQualityReport(null);
      await onKnowledgeChanged();
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleRollback(auditId: number) {
    setBusy(true);
    try {
      const res = await rollbackLabChange(auditId, "Rollback from Web Knowledge Lab");
      setConfirmRollbackId(null);
      onNotice(`تم التراجع بأمان عن التعديل #${auditId} (الإصدار v${res.kb_version}).`, false);
      await loadHistory();
      if (selectedEntityId !== null) {
        await loadEntityAnswers(selectedEntityId, answerFilter, questionQuery);
      }
      setQualityReport(null);
      await onKnowledgeChanged();
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }

  function jumpToEntity(eid: number) {
    setSelectedEntityId(eid);
    setSubTab("answers");
  }

  const selectedImportIndices = useMemo(() => {
    if (!parsedResult) return [];
    return parsedResult.items
      .filter((it) => it.status !== "invalid" && !importRejected[it.index] && importSelected[it.index])
      .map((it) => it.index);
  }, [parsedResult, importRejected, importSelected]);

  return (
    <section>
      <div className="tabs" role="tablist">
        <button
          type="button"
          className={`tab ${subTab === "answers" ? "active" : ""}`}
          onClick={() => setSubTab("answers")}
        >
          <Wrench size={15} style={{ marginLeft: 6, verticalAlign: "middle" }} />
          تصحيح الإجابات و Gemini
        </button>
        <button
          type="button"
          className={`tab ${subTab === "gemini_import" ? "active" : ""}`}
          onClick={() => setSubTab("gemini_import")}
        >
          <FileJson size={15} style={{ marginLeft: 6, verticalAlign: "middle" }} />
          استيراد رد Gemini
        </button>
        <button
          type="button"
          className={`tab ${subTab === "quality" ? "active" : ""}`}
          onClick={() => setSubTab("quality")}
        >
          <AlertTriangle size={15} style={{ marginLeft: 6, verticalAlign: "middle" }} />
          فحوصات الجودة
        </button>
        <button
          type="button"
          className={`tab ${subTab === "history" ? "active" : ""}`}
          onClick={() => setSubTab("history")}
        >
          <History size={15} style={{ marginLeft: 6, verticalAlign: "middle" }} />
          السجل والتراجع ({historyItems.length})
        </button>
      </div>

      {subTab === "answers" && (
        <div className="lab-grid">
          <aside className="card" style={{ marginBottom: 0 }}>
            <h3 style={{ marginTop: 0, marginBottom: 10, fontSize: "1rem" }}>الشخصيات المعتمدة</h3>
            <div className="row" style={{ marginBottom: 10 }}>
              <input
                className="input"
                type="text"
                placeholder="ابحث عن شخصية..."
                value={entityQuery}
                onChange={(e) => {
                  const val = e.target.value;
                  setEntityQuery(val);
                  void loadEntities(val);
                }}
              />
            </div>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
              <span className="muted" style={{ fontSize: "0.8rem" }}>
                محدد للدفعة: {batchEntityIds.length}
              </span>
              {batchEntityIds.length > 0 && (
                <button
                  type="button"
                  className="btn btn-xs"
                  onClick={() => void handleGenerateAndCopyPrompt("batch_entities")}
                  disabled={busy}
                >
                  <Sparkles size={13} />
                  نسخ Prompt الدفعة
                </button>
              )}
            </div>
            <div className="entity-list">
              {entities.map((ent) => {
                const inBatch = batchEntityIds.includes(ent.id);
                return (
                  <div
                    key={ent.id}
                    className={`entity-row ${selectedEntityId === ent.id ? "selected" : ""}`}
                    onClick={() => {
                      setSelectedEntityId(ent.id);
                      setSelectedQuestionIds([]);
                    }}
                  >
                    <input
                      type="checkbox"
                      aria-label={`تضمين ${ent.name} في الدفعة`}
                      checked={inBatch}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => {
                        setBatchEntityIds((prev) =>
                          e.target.checked ? [...prev, ent.id] : prev.filter((id) => id !== ent.id),
                        );
                      }}
                    />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontWeight: 700, fontSize: "0.9rem" }}>{ent.name}</div>
                      <div className="muted" style={{ fontSize: "0.76rem" }}>
                        #{ent.id} · {ent.known_count}/{ent.total_questions} ({ent.coverage_pct}%) · {ent.category}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </aside>

          <div>
            {entityAnswers && (
              <>
                <div className="card">
                  <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                    <div>
                      <h2 style={{ margin: 0, fontSize: "1.15rem" }}>
                        #{entityAnswers.entity.id} — {entityAnswers.entity.name}
                      </h2>
                      <div className="muted" style={{ fontSize: "0.85rem", marginTop: 4 }}>
                        {entityAnswers.entity.category}
                        {entityAnswers.entity.description ? ` · ${entityAnswers.entity.description}` : ""}
                      </div>
                    </div>
                    <div className="row">
                      <span className="badge badge-ok">معروفة: {entityAnswers.entity.known_count}</span>
                      <span className="badge">مفقودة: {entityAnswers.entity.missing_count}</span>
                      <span className="badge badge-warn">مشبوهة: {entityAnswers.entity.suspicious_count}</span>
                    </div>
                  </div>

                  <div className="row" style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busy}
                      onClick={() => void handleGenerateAndCopyPrompt("entity")}
                    >
                      <ClipboardCopy size={15} />
                      <span>نسخ Gemini Prompt للشخصية</span>
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={busy || selectedQuestionIds.length === 0}
                      onClick={() => void handleGenerateAndCopyPrompt("selected_questions")}
                    >
                      <Sparkles size={15} />
                      <span>نسخ للأسئلة المحددة ({selectedQuestionIds.length})</span>
                    </button>
                    <label className="row muted" style={{ fontSize: "0.82rem", cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        checked={includeExistingInPrompt}
                        onChange={(e) => setIncludeExistingInPrompt(e.target.checked)}
                      />
                      تضمين الإجابات الحالية
                    </label>
                  </div>

                  {generatedPrompt && (
                    <div style={{ marginTop: 10 }}>
                      <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                        <span className="muted" style={{ fontSize: "0.8rem" }}>
                          Prompt جاهز للنسخ ({generatedPrompt.entity_count} شخصية × {generatedPrompt.question_count} سؤال)
                        </span>
                        <button
                          type="button"
                          className="btn btn-xs"
                          onClick={() => setGeneratedPrompt(null)}
                        >
                          إخفاء
                        </button>
                      </div>
                      <textarea className="codebox" dir="auto" readOnly value={generatedPrompt.prompt} />
                    </div>
                  )}
                </div>

                {stagedList.length > 0 && (
                  <div className="card" style={{ borderColor: "var(--gold)" }}>
                    <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
                      <strong style={{ color: "var(--gold)" }}>
                        تعديلات جاهزة للمراجعة قبل الاعتماد ({stagedList.length})
                      </strong>
                      <button type="button" className="btn btn-xs btn-bad" onClick={() => setStaged({})}>
                        <Trash2 size={13} />
                        إلغاء الكل
                      </button>
                    </div>
                    <div className="table-wrap" style={{ marginBottom: 10 }}>
                      <table className="lab-table">
                        <thead>
                          <tr>
                            <th>الشخصية / السؤال</th>
                            <th>الحالية</th>
                            <th>الجديدة</th>
                            <th>السبب / المصدر</th>
                            <th></th>
                          </tr>
                        </thead>
                        <tbody>
                          {stagedList.map((s) => (
                            <tr key={s.key}>
                              <td>
                                <strong>{s.entity_name}</strong>
                                <div className="muted" style={{ fontSize: "0.8rem" }}>
                                  Q{s.question_id}: {s.question_text}
                                </div>
                              </td>
                              <td>{s.current_label}</td>
                              <td>
                                <span className="badge badge-warn">{s.answer}</span>
                              </td>
                              <td className="muted" style={{ fontSize: "0.8rem" }}>
                                {s.source}
                                {s.evidence ? ` — ${s.evidence}` : ""}
                              </td>
                              <td>
                                <button type="button" className="btn btn-xs" onClick={() => unstageKey(s.key)}>
                                  حذف
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="row">
                      <input
                        className="input"
                        style={{ flex: 1, minWidth: 220 }}
                        type="text"
                        placeholder="ملاحظة المراجع أو سبب التعديل (اختياري)"
                        value={stagedNote}
                        onChange={(e) => setStagedNote(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn btn-ok"
                        disabled={busy}
                        onClick={() => void handleApproveStaged()}
                      >
                        <CheckCircle2 size={16} />
                        <span>اعتماد التعديلات المحددة ({stagedList.length})</span>
                      </button>
                    </div>
                  </div>
                )}

                <div className="card">
                  <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
                    <div className="ans-pills">
                      {(
                        [
                          ["all", "الكل"],
                          ["suspicious", "مشبوهة / متعارضة"],
                          ["missing", "مفقودة"],
                          ["known", "معروفة"],
                        ] as const
                      ).map(([mode, lbl]) => (
                        <button
                          key={mode}
                          type="button"
                          className={`btn btn-xs ${answerFilter === mode ? "active" : ""}`}
                          onClick={() => setAnswerFilter(mode)}
                        >
                          {lbl}
                        </button>
                      ))}
                    </div>
                    <div className="row" style={{ flex: 1, maxWidth: 320 }}>
                      <Search size={15} className="muted" />
                      <input
                        className="input"
                        type="text"
                        placeholder="ابحث داخل الأسئلة أو رقم السؤال..."
                        value={questionQuery}
                        onChange={(e) => setQuestionQuery(e.target.value)}
                      />
                    </div>
                  </div>

                  <div className="table-wrap">
                    <table className="lab-table">
                      <thead>
                        <tr>
                          <th>
                            <input
                              type="checkbox"
                              aria-label="تحديد كل الأسئلة الظاهرة"
                              checked={
                                entityAnswers.items.length > 0 &&
                                entityAnswers.items.slice(0, 40).every((r) => selectedQuestionIds.includes(r.question_id))
                              }
                              onChange={(e) => {
                                const visibleIds = entityAnswers.items.slice(0, 40).map((r) => r.question_id);
                                setSelectedQuestionIds(e.target.checked ? visibleIds : []);
                              }}
                            />
                          </th>
                          <th>السؤال</th>
                          <th>الحالية</th>
                          <th>تحرير للمراجعة</th>
                        </tr>
                      </thead>
                      <tbody>
                        {entityAnswers.items.slice(0, 120).map((row) => {
                          const stagedItem = staged[`${entityAnswers.entity.id}:${row.question_id}`];
                          const activeVal = stagedItem ? stagedItem.answer : row.answer_label;
                          return (
                            <tr key={row.question_id}>
                              <td>
                                <input
                                  type="checkbox"
                                  aria-label={`تحديد السؤال ${row.question_id}`}
                                  checked={selectedQuestionIds.includes(row.question_id)}
                                  onChange={(e) => {
                                    setSelectedQuestionIds((prev) =>
                                      e.target.checked
                                        ? [...prev, row.question_id]
                                        : prev.filter((id) => id !== row.question_id),
                                    );
                                  }}
                                />
                              </td>
                              <td>
                                <div>
                                  <strong>Q{row.question_id}:</strong> {row.question_text}
                                </div>
                                {row.issue_reason && (
                                  <div className="muted" style={{ fontSize: "0.78rem", marginTop: 4 }}>
                                    <span
                                      className={`badge ${
                                        row.issue_type === "contradiction"
                                          ? "badge-bad"
                                          : row.issue_type === "non_discrete" || row.issue_type === "suspicious"
                                            ? "badge-warn"
                                            : ""
                                      }`}
                                      style={{ marginLeft: 6 }}
                                    >
                                      {row.issue_type}
                                      {row.confidence !== null ? ` · ${Math.round(row.confidence * 100)}%` : ""}
                                    </span>
                                    {row.issue_reason}
                                    {row.suggested_answer && (
                                      <button
                                        type="button"
                                        className="btn btn-xs btn-ok"
                                        style={{ marginRight: 6 }}
                                        onClick={() =>
                                          stageCorrection(
                                            entityAnswers.entity.id,
                                            entityAnswers.entity.name,
                                            row.question_id,
                                            row.question_text,
                                            row.answer_label_ar,
                                            row.suggested_answer!,
                                            "quality_suggestion",
                                            row.issue_reason || "",
                                            row.confidence ?? undefined,
                                          )
                                        }
                                      >
                                        تجهيز الاقتراح ({row.suggested_answer})
                                      </button>
                                    )}
                                  </div>
                                )}
                              </td>
                              <td style={{ whiteSpace: "nowrap" }}>
                                <span className="badge">{row.answer_label_ar}</span>
                              </td>
                              <td>
                                <div className="ans-pills">
                                  {ANSWER_OPTIONS.map((opt) => (
                                    <button
                                      key={opt.value}
                                      type="button"
                                      className={`btn btn-xs ${activeVal === opt.value ? "active" : ""}`}
                                      onClick={() =>
                                        stageCorrection(
                                          entityAnswers.entity.id,
                                          entityAnswers.entity.name,
                                          row.question_id,
                                          row.question_text,
                                          row.answer_label_ar,
                                          opt.value,
                                          "manual_edit",
                                        )
                                      }
                                    >
                                      {opt.short}
                                    </button>
                                  ))}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  {entityAnswers.items.length > 120 && (
                    <p className="muted" style={{ marginTop: 10, marginBottom: 0, fontSize: "0.82rem" }}>
                      يتم عرض أول 120 سؤالاً. استخدم الفلتر أو البحث للوصول السريع.
                    </p>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {subTab === "gemini_import" && (
        <section className="card">
          <h3 style={{ marginTop: 0 }}>استيراد ومراجعة رد Gemini</h3>
          <p className="muted" style={{ fontSize: "0.88rem", marginTop: 0 }}>
            ألصق مخرجات JSON من Gemini أدناه. يقوم النظام بالتحقق من البنية والمطابقة والتعارضات في وضع القراءة فقط، ولا يعدّل قاعدة المعرفة إلا بعد اعتمادك الصريح.
          </p>
          <textarea
            className="codebox"
            dir="ltr"
            placeholder='{"version":"1.0","items":[...]}'
            value={rawGeminiText}
            onChange={(e) => setRawGeminiText(e.target.value)}
          />
          <div className="row" style={{ marginTop: 10 }}>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void handleParseGemini()}>
              <FileJson size={16} />
              <span>تحليل والتحقق من الرد</span>
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={busy}
              onClick={() => {
                setRawGeminiText("");
                setParsedResult(null);
              }}
            >
              مسح
            </button>
          </div>

          {parsedResult && (
            <div style={{ marginTop: 16 }}>
              {parsedResult.parse_errors.length > 0 && (
                <div className="banner banner-err">
                  {parsedResult.parse_errors.map((e, i) => (
                    <div key={i}>{e}</div>
                  ))}
                </div>
              )}

              <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
                <div className="row">
                  <span className="badge">الإجمالي: {parsedResult.summary.total}</span>
                  <span className="badge badge-ok">إكمال: {parsedResult.summary.new_fill}</span>
                  <span className="badge badge-warn">تعديل: {parsedResult.summary.changed}</span>
                  <span className="badge badge-bad">تعارض: {parsedResult.summary.conflict}</span>
                  <span className="badge badge-bad">غير صالح: {parsedResult.summary.invalid}</span>
                  <span className="badge">بدون تغيير: {parsedResult.summary.unchanged}</span>
                </div>
                <button
                  type="button"
                  className="btn btn-ok"
                  disabled={busy || selectedImportIndices.length === 0}
                  onClick={() => void handleApproveImportRows(selectedImportIndices)}
                >
                  <CheckCircle2 size={16} />
                  <span>اعتماد المحدد فقط ({selectedImportIndices.length})</span>
                </button>
              </div>

              <div className="table-wrap">
                <table className="lab-table">
                  <thead>
                    <tr>
                      <th>تحديد</th>
                      <th>الحالة</th>
                      <th>الشخصية والسؤال</th>
                      <th>الحالية ← المقترحة</th>
                      <th>الدليل والمصادر</th>
                      <th>إجراء فردي</th>
                    </tr>
                  </thead>
                  <tbody>
                    {parsedResult.items.map((item) => {
                      const rejected = !!importRejected[item.index];
                      const canApprove = item.status !== "invalid" && !rejected;
                      const editedVal = importOverrides[item.index] ?? item.proposed_answer ?? "unknown";
                      return (
                        <tr key={item.index} style={{ opacity: rejected ? 0.5 : 1 }}>
                          <td>
                            <input
                              type="checkbox"
                              disabled={!canApprove}
                              checked={!!importSelected[item.index] && canApprove}
                              onChange={(e) =>
                                setImportSelected((prev) => ({ ...prev, [item.index]: e.target.checked }))
                              }
                            />
                          </td>
                          <td>
                            <span className={statusBadgeClass(item.status)}>{statusLabelAr(item.status)}</span>
                            {item.confidence !== null && (
                              <div className="muted" style={{ fontSize: "0.76rem", marginTop: 4 }}>
                                ثقة: {Math.round(item.confidence * 100)}%
                              </div>
                            )}
                          </td>
                          <td>
                            <div>
                              <strong>{item.entity_name || `#${item.entity_id ?? "?"}`}</strong>
                              {item.entity_id && <span className="muted"> (#{item.entity_id})</span>}
                            </div>
                            <div className="muted" style={{ fontSize: "0.82rem" }}>
                              {item.question_id ? `Q${item.question_id}: ` : ""}
                              {item.question_text}
                            </div>
                            {item.errors.map((err, ei) => (
                              <div key={ei} style={{ color: "#fca5a5", fontSize: "0.78rem", marginTop: 3 }}>
                                خطأ: {err}
                              </div>
                            ))}
                            {item.warnings.map((w, wi) => (
                              <div key={wi} style={{ color: "#fcd34d", fontSize: "0.78rem", marginTop: 3 }}>
                                تنبيه: {w}
                              </div>
                            ))}
                          </td>
                          <td>
                            <div className="muted" style={{ fontSize: "0.8rem", marginBottom: 4 }}>
                              الحالية: {item.current_answer_ar || "—"}
                            </div>
                            {item.status !== "invalid" && (
                              <select
                                className="input"
                                style={{ minHeight: 34, padding: "4px 8px", fontSize: "0.84rem" }}
                                value={editedVal}
                                onChange={(e) =>
                                  setImportOverrides((prev) => ({
                                    ...prev,
                                    [item.index]: e.target.value as LabAnswerValue,
                                  }))
                                }
                              >
                                {ANSWER_OPTIONS.map((opt) => (
                                  <option key={opt.value} value={opt.value}>
                                    {opt.label}
                                  </option>
                                ))}
                              </select>
                            )}
                          </td>
                          <td>
                            <div style={{ fontSize: "0.82rem" }}>{item.evidence || "—"}</div>
                            {item.source_urls.length > 0 && (
                              <div className="link-list" style={{ marginTop: 4 }}>
                                {item.source_urls.map((u, ui) => (
                                  <a key={ui} href={u} target="_blank" rel="noopener noreferrer">
                                    {u}
                                  </a>
                                ))}
                              </div>
                            )}
                          </td>
                          <td>
                            <div className="ans-pills">
                              <button
                                type="button"
                                className="btn btn-xs btn-ok"
                                disabled={busy || item.status === "invalid"}
                                onClick={() => void handleApproveImportRows([item.index])}
                              >
                                <CheckCircle2 size={13} />
                                اعتماد
                              </button>
                              <button
                                type="button"
                                className="btn btn-xs btn-bad"
                                disabled={busy || rejected}
                                onClick={() => {
                                  setImportRejected((prev) => ({ ...prev, [item.index]: true }));
                                  setImportSelected((prev) => ({ ...prev, [item.index]: false }));
                                }}
                              >
                                <XCircle size={13} />
                                رفض
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      )}

      {subTab === "quality" && (
        <section>
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
            <h3 style={{ margin: 0 }}>تحليل جودة المعرفة (إعادة استخدام kb_optimizer)</h3>
            <button type="button" className="btn" disabled={busy} onClick={() => void loadQuality()}>
              تحديث الفحص
            </button>
          </div>

          {qualityReport && (
            <>
              <div className="stats-grid">
                <div className="stat">
                  <div className="stat-val">{qualityReport.inconsistent_patterns.length}</div>
                  <div className="stat-lbl">تناقضات مكتشفة</div>
                </div>
                <div className="stat">
                  <div className="stat-val">{qualityReport.overview.missing_pairs}</div>
                  <div className="stat-lbl">أوزان مفقودة</div>
                </div>
                <div className="stat">
                  <div className="stat-val">{qualityReport.duplicate_entities.length}</div>
                  <div className="stat-lbl">شخصيات متشابهة</div>
                </div>
                <div className="stat">
                  <div className="stat-val">{qualityReport.duplicate_questions.length}</div>
                  <div className="stat-lbl">أسئلة متشابهة</div>
                </div>
                <div className="stat">
                  <div className="stat-val">{qualityReport.hard_to_distinguish_entities.confusion_clusters.length}</div>
                  <div className="stat-lbl">عناقيد تشابه صعبة</div>
                </div>
                <div className="stat">
                  <div className="stat-val">{qualityReport.suggested_corrections.weight_normalizations.length}</div>
                  <div className="stat-lbl">أوزان غير قياسية</div>
                </div>
              </div>

              <div className="card">
                <h4 style={{ marginTop: 0 }}>التناقضات والإجابات المشبوهة</h4>
                {qualityReport.inconsistent_patterns.length === 0 ? (
                  <p className="muted" style={{ margin: 0 }}>لا توجد تناقضات حرجة حالياً.</p>
                ) : (
                  qualityReport.inconsistent_patterns.slice(0, 20).map((f, idx) => (
                    <div key={idx} className="proposal-item">
                      <div className="row" style={{ justifyContent: "space-between" }}>
                        <strong>
                          #{f.entity_id} {f.entity_name} — {f.summary}
                        </strong>
                        <button type="button" className="btn btn-xs" onClick={() => jumpToEntity(f.entity_id)}>
                          مراجعة الشخصية
                        </button>
                      </div>
                      <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>{f.reason}</div>
                    </div>
                  ))
                )}
              </div>

              <div className="card">
                <h4 style={{ marginTop: 0 }}>أولويات إكمال المعرفة والأوزان غير القياسية</h4>
                {qualityReport.suggested_corrections.weight_normalizations.slice(0, 12).map((w, idx) => (
                  <div key={`wn-${idx}`} className="proposal-item">
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>{w.entity_name} — Q{w.question_id}</strong>
                      <div className="row">
                        <span className="badge badge-warn">{w.current_weight} ← {w.suggested_weight}</span>
                        <button type="button" className="btn btn-xs" onClick={() => jumpToEntity(w.entity_id)}>
                          تعديل
                        </button>
                      </div>
                    </div>
                    <div className="muted" style={{ fontSize: "0.82rem" }}>{w.question_text}</div>
                  </div>
                ))}
                {qualityReport.suggested_corrections.missing_knowledge_backfill_queue.slice(0, 12).map((m, idx) => (
                  <div key={`bf-${idx}`} className="proposal-item">
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>{m.entity_name} — Q{m.question_id}</strong>
                      <button type="button" className="btn btn-xs" onClick={() => jumpToEntity(m.entity_id)}>
                        إكمال الإجابة
                      </button>
                    </div>
                    <div className="muted" style={{ fontSize: "0.82rem" }}>{m.question_text} · {m.reason}</div>
                  </div>
                ))}
              </div>

              <div className="card">
                <h4 style={{ marginTop: 0 }}>شخصيات متشابهة وصعبة التمييز</h4>
                {qualityReport.duplicate_entities.slice(0, 10).map((d, idx) => (
                  <div key={`de-${idx}`} className="proposal-item">
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>
                        {d.keep_entity_name} (#{d.keep_entity_id}) ↔ {d.merge_entity_name} (#{d.merge_entity_id})
                      </strong>
                      <span className="badge badge-warn">تشابه {Math.round(d.confidence * 100)}%</span>
                    </div>
                    <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>{d.reason}</div>
                  </div>
                ))}
                {qualityReport.hard_to_distinguish_entities.top_pairs.slice(0, 10).map((p, idx) => (
                  <div key={`hp-${idx}`} className="proposal-item">
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>
                        {p.entity_a_name} (#{p.entity_a_id}) ↔ {p.entity_b_name} (#{p.entity_b_id})
                      </strong>
                      <button type="button" className="btn btn-xs" onClick={() => jumpToEntity(p.entity_a_id)}>
                        تحسين التمييز
                      </button>
                    </div>
                    <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>{p.reason}</div>
                  </div>
                ))}
              </div>

              <div className="card">
                <h4 style={{ marginTop: 0 }}>أسئلة متشابهة أو ضعيفة التغطية</h4>
                {qualityReport.duplicate_questions.slice(0, 12).map((dq, idx) => (
                  <div key={`dq-${idx}`} className="proposal-item">
                    <strong>
                      Q{dq.keep_question_id}: {dq.keep_question_text}
                    </strong>
                    <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>
                      شبيه بـ Q{dq.retire_question_id}: {dq.retire_question_text} ({dq.reason})
                    </div>
                  </div>
                ))}
                {(qualityReport.poor_coverage_questions.items.dead_zero_known || []).slice(0, 8).map((pq) => (
                  <div key={`pq-${pq.question_id}`} className="proposal-item">
                    <strong>Q{pq.question_id}: {pq.text}</strong>
                    <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>{pq.reason}</div>
                  </div>
                ))}
              </div>
            </>
          )}
        </section>
      )}

      {subTab === "history" && (
        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
            <h3 style={{ margin: 0 }}>سجل المراجعات والتعديلات والتراجع</h3>
            <button type="button" className="btn" disabled={busy} onClick={() => void loadHistory()}>
              تحديث السجل
            </button>
          </div>
          {historyItems.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>لا توجد تعديلات مسجلة بعد.</p>
          ) : (
            <div className="table-wrap">
              <table className="lab-table">
                <thead>
                  <tr>
                    <th># / الوقت</th>
                    <th>الشخصية والسؤال</th>
                    <th>السابق ← الجديد</th>
                    <th>المصدر والدليل</th>
                    <th>إجراء</th>
                  </tr>
                </thead>
                <tbody>
                  {historyItems.map((h) => (
                    <tr key={h.id}>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div><strong>#{h.id}</strong> · {h.reviewer_action}</div>
                        <div className="muted" style={{ fontSize: "0.76rem" }}>{h.created_at}</div>
                      </td>
                      <td>
                        <div>{h.target_label}</div>
                        {h.entity_id && h.question_id && (
                          <div className="muted" style={{ fontSize: "0.76rem" }}>
                            entity #{h.entity_id} · Q{h.question_id}
                          </div>
                        )}
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span className="badge">{formatAuditValue(h.old_value)}</span>
                        <span className="muted"> ← </span>
                        <span className="badge badge-ok">{formatAuditValue(h.new_value)}</span>
                      </td>
                      <td>
                        <div style={{ fontSize: "0.8rem" }}>{h.source}</div>
                        {h.evidence && <div className="muted" style={{ fontSize: "0.78rem" }}>{h.evidence}</div>}
                        {h.note && <div className="muted" style={{ fontSize: "0.76rem" }}>ملاحظة: {h.note}</div>}
                        {h.source_urls.length > 0 && (
                          <div className="link-list">
                            {h.source_urls.map((u, i) => (
                              <a key={i} href={u} target="_blank" rel="noopener noreferrer">
                                {u}
                              </a>
                            ))}
                          </div>
                        )}
                      </td>
                      <td>
                        {h.is_rolled_back ? (
                          <span className="badge badge-warn">تم التراجع</span>
                        ) : h.can_rollback ? (
                          confirmRollbackId === h.id ? (
                            <div className="ans-pills">
                              <button
                                type="button"
                                className="btn btn-xs btn-bad"
                                disabled={busy}
                                onClick={() => void handleRollback(h.id)}
                              >
                                تأكيد التراجع
                              </button>
                              <button
                                type="button"
                                className="btn btn-xs"
                                onClick={() => setConfirmRollbackId(null)}
                              >
                                إلغاء
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-xs"
                              disabled={busy}
                              onClick={() => setConfirmRollbackId(h.id)}
                            >
                              <RotateCcw size={13} />
                              تراجع
                            </button>
                          )
                        ) : (
                          <span className="muted" style={{ fontSize: "0.76rem" }}>غير قابل للعكس</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </section>
  );
}

import { FormEvent, useCallback, useEffect, useState } from "react";
import { CheckCircle2, FlaskConical, Lock, LogOut, RefreshCw, Shield, XCircle } from "lucide-react";
import KnowledgeLab from "./KnowledgeLab";
import {
  AdminApiError,
  fetchAdminOverview,
  fetchEntityProposals,
  fetchQuestionProposals,
  fetchWeightProposals,
  getAdminSession,
  loginAdmin,
  logoutAdmin,
  reviewEntityProposal,
  reviewQuestionProposal,
  reviewWeightProposal,
} from "./api";
import type {
  AdminOverview,
  AdminSessionResponse,
  EntityProposalItem,
  QuestionProposalItem,
  WeightProposalItem,
} from "./types";

type AdminSection = "proposals" | "lab";
type AdminTab = "entities" | "questions" | "weights";

export default function App() {
  const [session, setSession] = useState<AdminSessionResponse | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; isError: boolean } | null>(null);
  const [section, setSection] = useState<AdminSection>("proposals");
  const [activeTab, setActiveTab] = useState<AdminTab>("entities");

  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [entityProposals, setEntityProposals] = useState<EntityProposalItem[]>([]);
  const [questionProposals, setQuestionProposals] = useState<QuestionProposalItem[]>([]);
  const [weightProposals, setWeightProposals] = useState<WeightProposalItem[]>([]);
  const [noteByKey, setNoteByKey] = useState<Record<string, string>>({});

  const handleApiError = useCallback((err: unknown) => {
    if (err instanceof AdminApiError) {
      if (err.isUnauthorized) {
        setSession(null);
        setNotice({ text: "انتهت الجلسة أو يلزم تسجيل الدخول مجدداً.", isError: true });
        return;
      }
      setNotice({ text: err.message, isError: true });
      return;
    }
    setNotice({ text: "حدث خطأ غير متوقع.", isError: true });
  }, []);

  const loadDashboardData = useCallback(async () => {
    setBusy(true);
    try {
      const [ov, ents, qs, ws] = await Promise.all([
        fetchAdminOverview(),
        fetchEntityProposals("pending"),
        fetchQuestionProposals("pending"),
        fetchWeightProposals(),
      ]);
      setOverview(ov);
      setEntityProposals(ents.items);
      setQuestionProposals(qs.items);
      setWeightProposals(ws.items);
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  }, [handleApiError]);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const s = await getAdminSession();
        if (!active) return;
        setSession(s);
      } catch {
        if (!active) return;
        setSession(null);
      } finally {
        if (active) setCheckingSession(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (session) {
      void loadDashboardData();
    }
  }, [session, loadDashboardData]);

  // Automatic client-side expiry guard matching server exp
  useEffect(() => {
    if (!session) return;
    const msLeft = session.expires_at * 1000 - Date.now();
    if (msLeft <= 0) {
      setSession(null);
      setNotice({ text: "انتهت صلاحية جلسة الإدارة. سجّل الدخول مجدداً.", isError: true });
      return;
    }
    const timer = window.setTimeout(() => {
      setSession(null);
      setNotice({ text: "انتهت صلاحية جلسة الإدارة. سجّل الدخول مجدداً.", isError: true });
    }, msLeft);
    return () => window.clearTimeout(timer);
  }, [session]);

  async function handleLogin(e: FormEvent) {
    e.preventDefault();
    if (!password || busy) return;
    setNotice(null);
    setBusy(true);
    try {
      const s = await loginAdmin(password);
      setPassword("");
      setSession(s);
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleLogout() {
    setBusy(true);
    try {
      await logoutAdmin();
    } finally {
      setSession(null);
      setOverview(null);
      setNotice({ text: "تم تسجيل الخروج بنجاح.", isError: false });
      setBusy(false);
    }
  }

  async function handleEntityDecision(id: number, decision: "approve" | "reject") {
    setBusy(true);
    setNotice(null);
    try {
      const note = noteByKey[`e:${id}`] || "";
      const res = await reviewEntityProposal(id, { decision, note });
      setNotice({ text: `تم تنفيذ القرار (${res.status}) على مقترح الشخصية #${id}.`, isError: false });
      await loadDashboardData();
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleQuestionDecision(id: number, decision: "approve" | "reject") {
    setBusy(true);
    setNotice(null);
    try {
      const note = noteByKey[`q:${id}`] || "";
      const res = await reviewQuestionProposal(id, { decision, note });
      setNotice({ text: `تم تنفيذ القرار (${res.status}) على مقترح السؤال #${id}.`, isError: false });
      await loadDashboardData();
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleWeightDecision(id: number, decision: "approve" | "reject") {
    setBusy(true);
    setNotice(null);
    try {
      const note = noteByKey[`w:${id}`] || "";
      const res = await reviewWeightProposal(id, { decision, note });
      setNotice({ text: `تم تنفيذ القرار (${res.status}) على مقترح الوزن #${id}.`, isError: false });
      await loadDashboardData();
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  }

  if (checkingSession) {
    return (
      <main className="shell">
        <div className="card login-card">
          <p className="muted" style={{ margin: 0, textAlign: "center" }}>
            جاري التحقق من جلسة الإدارة...
          </p>
        </div>
      </main>
    );
  }

  if (!session) {
    return (
      <main className="shell">
        <section className="card login-card">
          <div className="brand" style={{ marginBottom: 12 }}>
            <Shield size={22} />
            <span>لوحة إدارة المارد الذكي</span>
          </div>
          <p className="muted" style={{ fontSize: "0.9rem", marginBottom: 16 }}>
            وصول مخصص لمالك المشروع فقط لمراجعة المقترحات.
          </p>
          {notice && (
            <div className={`banner ${notice.isError ? "banner-err" : "banner-ok"}`}>
              {notice.text}
            </div>
          )}
          <form onSubmit={(e) => void handleLogin(e)}>
            <div style={{ marginBottom: 12 }}>
              <label htmlFor="admin-pw" style={{ display: "block", marginBottom: 6, fontWeight: 700 }}>
                كلمة مرور المالك
              </label>
              <input
                id="admin-pw"
                className="input"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="أدخل كلمة المرور..."
                required
              />
            </div>
            <button type="submit" className="btn btn-primary" style={{ width: "100%" }} disabled={busy}>
              <Lock size={17} />
              <span>{busy ? "جاري التحقق..." : "تسجيل الدخول"}</span>
            </button>
          </form>
        </section>
      </main>
    );
  }

  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand">
          <Shield size={22} />
          <span>إدارة المارد الذكي (Admin)</span>
        </div>
        <div className="row">
          <span className="muted" style={{ fontSize: "0.84rem" }}>
            تنتهي الجلسة: {new Date(session.expires_at * 1000).toLocaleTimeString()}
          </span>
          <button type="button" className="btn btn-ghost" onClick={() => void loadDashboardData()} disabled={busy}>
            <RefreshCw size={16} />
            <span>تحديث</span>
          </button>
          <button type="button" className="btn btn-bad" onClick={() => void handleLogout()} disabled={busy}>
            <LogOut size={16} />
            <span>خروج</span>
          </button>
        </div>
      </header>

      {notice && (
        <div className={`banner ${notice.isError ? "banner-err" : "banner-ok"}`} role="alert">
          {notice.text}
        </div>
      )}

      {overview && (
        <section className="stats-grid">
          <div className="stat">
            <div className="stat-val">{overview.entities_count}</div>
            <div className="stat-lbl">الشخصيات المعتمدة</div>
          </div>
          <div className="stat">
            <div className="stat-val">{overview.questions_count}</div>
            <div className="stat-lbl">الأسئلة المعتمدة</div>
          </div>
          <div className="stat">
            <div className="stat-val">v{overview.kb_version}</div>
            <div className="stat-lbl">إصدار المعرفة</div>
          </div>
          <div className="stat">
            <div className="stat-val">
              {overview.pending_entity_proposals + overview.pending_question_proposals + overview.pending_weight_proposals}
            </div>
            <div className="stat-lbl">مقترحات بانتظار المراجعة</div>
          </div>
        </section>
      )}

      <div className="mode-switch" role="navigation" aria-label="أقسام الإدارة">
        <button
          type="button"
          className={`tab ${section === "proposals" ? "active" : ""}`}
          onClick={() => setSection("proposals")}
        >
          مراجعة المقترحات ({entityProposals.length + questionProposals.length + weightProposals.length})
        </button>
        <button
          type="button"
          className={`tab ${section === "lab" ? "active" : ""}`}
          onClick={() => setSection("lab")}
        >
          <FlaskConical size={15} style={{ marginLeft: 6, verticalAlign: "middle" }} />
          مختبر المعرفة (Knowledge Lab)
        </button>
      </div>

      {section === "lab" ? (
        <KnowledgeLab
          onError={handleApiError}
          onNotice={(text, isError = false) => setNotice({ text, isError })}
          onKnowledgeChanged={loadDashboardData}
        />
      ) : (
        <>
          <div className="tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "entities"}
          className={`tab ${activeTab === "entities" ? "active" : ""}`}
          onClick={() => setActiveTab("entities")}
        >
          مقترحات الشخصيات ({entityProposals.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "questions"}
          className={`tab ${activeTab === "questions" ? "active" : ""}`}
          onClick={() => setActiveTab("questions")}
        >
          مقترحات الأسئلة ({questionProposals.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "weights"}
          className={`tab ${activeTab === "weights" ? "active" : ""}`}
          onClick={() => setActiveTab("weights")}
        >
          مقترحات الأوزان ({weightProposals.length})
        </button>
      </div>

      {activeTab === "entities" && (
        <section className="card">
          {entityProposals.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>لا توجد مقترحات شخصيات قيد الانتظار.</p>
          ) : (
            entityProposals.map((item) => (
              <div key={item.id} className="proposal-item">
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                  <strong>#{item.id} — {item.name}</strong>
                  <span className="badge">{item.status}</span>
                </div>
                {item.description && <p className="muted" style={{ margin: "0 0 8px" }}>{item.description}</p>}
                <div className="row">
                  <input
                    className="input"
                    style={{ flex: 1, minWidth: 200 }}
                    type="text"
                    placeholder="ملاحظة المراجع (اختياري)"
                    value={noteByKey[`e:${item.id}`] || ""}
                    onChange={(e) => setNoteByKey((prev) => ({ ...prev, [`e:${item.id}`]: e.target.value }))}
                  />
                  <button
                    type="button"
                    className="btn btn-ok"
                    disabled={busy}
                    onClick={() => void handleEntityDecision(item.id, "approve")}
                  >
                    <CheckCircle2 size={16} />
                    <span>اعتماد</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-bad"
                    disabled={busy}
                    onClick={() => void handleEntityDecision(item.id, "reject")}
                  >
                    <XCircle size={16} />
                    <span>رفض</span>
                  </button>
                </div>
              </div>
            ))
          )}
        </section>
      )}

      {activeTab === "questions" && (
        <section className="card">
          {questionProposals.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>لا توجد مقترحات أسئلة قيد الانتظار.</p>
          ) : (
            questionProposals.map((item) => (
              <div key={item.id} className="proposal-item">
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                  <strong>#{item.id} — {item.text}</strong>
                  <span className="badge">{item.status}</span>
                </div>
                <div className="row">
                  <input
                    className="input"
                    style={{ flex: 1, minWidth: 200 }}
                    type="text"
                    placeholder="ملاحظة المراجع (اختياري)"
                    value={noteByKey[`q:${item.id}`] || ""}
                    onChange={(e) => setNoteByKey((prev) => ({ ...prev, [`q:${item.id}`]: e.target.value }))}
                  />
                  <button
                    type="button"
                    className="btn btn-ok"
                    disabled={busy}
                    onClick={() => void handleQuestionDecision(item.id, "approve")}
                  >
                    <CheckCircle2 size={16} />
                    <span>اعتماد</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-bad"
                    disabled={busy}
                    onClick={() => void handleQuestionDecision(item.id, "reject")}
                  >
                    <XCircle size={16} />
                    <span>رفض</span>
                  </button>
                </div>
              </div>
            ))
          )}
        </section>
      )}

      {activeTab === "weights" && (
        <section className="card">
          {weightProposals.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>لا توجد مقترحات أوزان قيد الانتظار.</p>
          ) : (
            weightProposals.map((item) => (
              <div key={item.proposal_id} className="proposal-item">
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                  <strong>#{item.proposal_id} — {item.entity}</strong>
                  <span className="badge">{item.proposed_answer} ({item.proposed_weight})</span>
                </div>
                <p style={{ margin: "0 0 8px" }}>{item.question}</p>
                <div className="row">
                  <input
                    className="input"
                    style={{ flex: 1, minWidth: 200 }}
                    type="text"
                    placeholder="ملاحظة المراجع (اختياري)"
                    value={noteByKey[`w:${item.proposal_id}`] || ""}
                    onChange={(e) => setNoteByKey((prev) => ({ ...prev, [`w:${item.proposal_id}`]: e.target.value }))}
                  />
                  <button
                    type="button"
                    className="btn btn-ok"
                    disabled={busy}
                    onClick={() => void handleWeightDecision(item.proposal_id, "approve")}
                  >
                    <CheckCircle2 size={16} />
                    <span>اعتماد</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-bad"
                    disabled={busy}
                    onClick={() => void handleWeightDecision(item.proposal_id, "reject")}
                  >
                    <XCircle size={16} />
                    <span>رفض</span>
                  </button>
                </div>
              </div>
            ))
          )}
        </section>
      )}
        </>
      )}
    </main>
  );
}

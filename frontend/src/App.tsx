import { FormEvent, useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  HelpCircle,
  Loader2,
  Play,
  RotateCcw,
  Search,
  Sparkles,
  Trophy,
  Undo2,
  XCircle,
} from "lucide-react";
import {
  ApiError,
  abandonSession,
  getSession,
  respondToGuess,
  searchEntities,
  startGame,
  submitAnswer,
  submitFailedGuess,
  undoLastStep,
} from "./api";
import type {
  AnswerValue,
  EntitySearchItem,
  GameStateResponse,
  KnownAnswerValue,
} from "./types";

const SESSION_STORAGE_KEY = "akinator_active_session_id";

const ANSWER_OPTIONS: { value: AnswerValue; label: string; cls: string }[] = [
  { value: 1.0, label: "نعم", cls: "ans-yes" },
  { value: 0.75, label: "ربما / أظن ذلك", cls: "ans-prob-yes" },
  { value: 0.5, label: "لا أعلم", cls: "ans-unknown" },
  { value: 0.25, label: "ربما لا", cls: "ans-prob-no" },
  { value: 0.0, label: "لا", cls: "ans-no" },
];

const KNOWN_ANSWER_CHOICES: { value: KnownAnswerValue; label: string }[] = [
  { value: 1.0, label: "نعم" },
  { value: 0.75, label: "ربما" },
  { value: 0.25, label: "ربما لا" },
  { value: 0.0, label: "لا" },
];

export default function App() {
  const [game, setGame] = useState<GameStateResponse | null>(null);
  const [savedSessionId, setSavedSessionId] = useState<string | null>(() => {
    try {
      return sessionStorage.getItem(SESSION_STORAGE_KEY);
    } catch {
      return null;
    }
  });
  const [phaseLoading, setPhaseLoading] = useState<"starting" | "submitting" | "resuming" | null>(
    null,
  );
  const [wrongGuessNotice, setWrongGuessNotice] = useState(false);
  const [feedbackSubmitted, setFeedbackSubmitted] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [sessionGone, setSessionGone] = useState(false);
  const [lastRetryAction, setLastRetryAction] = useState<(() => Promise<void>) | null>(null);

  // Failed-guess form state
  const [suggestTab, setSuggestTab] = useState<"existing" | "new">("existing");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<EntitySearchItem[]>([]);
  const [searching, setSearching] = useState(false);
  const [selectedExisting, setSelectedExisting] = useState<{ id: number; name: string } | null>(
    null,
  );
  const [proposedName, setProposedName] = useState("");
  const [proposedDesc, setProposedDesc] = useState("");
  const [distinguishingQuestion, setDistinguishingQuestion] = useState("");
  const [targetAnswer, setTargetAnswer] = useState<KnownAnswerValue>(1.0);
  const [wrongAnswer, setWrongAnswer] = useState<KnownAnswerValue>(0.0);

  function persistActiveSession(state: GameStateResponse | null) {
    try {
      if (state && state.status === "in_progress") {
        sessionStorage.setItem(SESSION_STORAGE_KEY, state.session_id);
        setSavedSessionId(state.session_id);
      } else {
        sessionStorage.removeItem(SESSION_STORAGE_KEY);
        setSavedSessionId(null);
      }
    } catch {
      // ignore storage failures
    }
  }

  function resetSuggestionForm() {
    setSuggestTab("existing");
    setSearchQuery("");
    setSearchResults([]);
    setSelectedExisting(null);
    setProposedName("");
    setProposedDesc("");
    setDistinguishingQuestion("");
    setTargetAnswer(1.0);
    setWrongAnswer(0.0);
    setFeedbackSubmitted(false);
  }

  function handleError(err: unknown, retryFn?: () => Promise<void>) {
    if (err instanceof ApiError) {
      setErrorMsg(err.message);
      if (err.status === 404 || err.status === 410) {
        setSessionGone(true);
        persistActiveSession(null);
        setLastRetryAction(null);
        return;
      }
      setLastRetryAction(retryFn ? () => retryFn : null);
      return;
    }
    setErrorMsg("حدث خطأ غير متوقع. حاول مرة أخرى.");
    setLastRetryAction(retryFn ? () => retryFn : null);
  }

  async function handleStartGame() {
    const run = async () => {
      setErrorMsg(null);
      setSessionGone(false);
      setWrongGuessNotice(false);
      resetSuggestionForm();
      setPhaseLoading("starting");
      try {
        const next = await startGame();
        setGame(next);
        persistActiveSession(next);
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  async function handleResumeSaved() {
    if (!savedSessionId) return;
    const sid = savedSessionId;
    const run = async () => {
      setErrorMsg(null);
      setSessionGone(false);
      setWrongGuessNotice(false);
      setPhaseLoading("resuming");
      try {
        const next = await getSession(sid);
        setGame(next);
        persistActiveSession(next);
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  async function handleAnswer(answerValue: AnswerValue) {
    if (!game?.current_question || phaseLoading) return;
    const sid = game.session_id;
    const qid = game.current_question.id;
    const run = async () => {
      setErrorMsg(null);
      setWrongGuessNotice(false);
      setPhaseLoading("submitting");
      try {
        const next = await submitAnswer(sid, qid, answerValue);
        setGame(next);
        persistActiveSession(next);
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  async function handleGuessDecision(isCorrect: boolean, endNowOnWrong = false) {
    if (!game || phaseLoading) return;
    const sid = game.session_id;
    const run = async () => {
      setErrorMsg(null);
      setPhaseLoading("submitting");
      try {
        const next = await respondToGuess(sid, isCorrect, endNowOnWrong);
        setGame(next);
        persistActiveSession(next);
        setWrongGuessNotice(!isCorrect && next.mode === "question");
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  async function handleUndo() {
    if (!game || !game.can_undo || phaseLoading) return;
    const sid = game.session_id;
    const run = async () => {
      setErrorMsg(null);
      setWrongGuessNotice(false);
      setPhaseLoading("submitting");
      try {
        const next = await undoLastStep(sid);
        setGame(next);
        persistActiveSession(next);
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  async function handleAbandon() {
    if (!game || phaseLoading) return;
    const sid = game.session_id;
    setErrorMsg(null);
    setPhaseLoading("submitting");
    try {
      const next = await abandonSession(sid);
      setGame(next);
      persistActiveSession(null);
    } catch (err) {
      handleError(err);
    } finally {
      setPhaseLoading(null);
    }
  }

  // Live entity search on Lost screen
  useEffect(() => {
    if (!game || game.mode !== "lost" || suggestTab !== "existing") return;
    const trimmed = searchQuery.trim();
    if (!trimmed) {
      setSearchResults([]);
      return;
    }
    const timer = window.setTimeout(async () => {
      setSearching(true);
      try {
        const res = await searchEntities(trimmed, 15);
        setSearchResults(res.items);
      } catch {
        setSearchResults([]);
      } finally {
        setSearching(false);
      }
    }, 240);
    return () => window.clearTimeout(timer);
  }, [game, suggestTab, searchQuery]);

  async function handleFailedGuessSubmit(e: FormEvent) {
    e.preventDefault();
    if (!game || phaseLoading) return;

    if (suggestTab === "existing" && !selectedExisting) {
      setErrorMsg("اختر شخصية من القائمة أو بدّل إلى تبويب «شخصية جديدة».");
      return;
    }
    if (suggestTab === "new" && !proposedName.trim()) {
      setErrorMsg("من فضلك اكتب اسم الشخصية التي كنت تفكر فيها.");
      return;
    }

    const sid = game.session_id;
    const dq = distinguishingQuestion.trim();
    const payload =
      suggestTab === "existing"
        ? {
            submission_type: "existing_entity" as const,
            existing_entity_id: selectedExisting!.id,
            ...(dq
              ? {
                  distinguishing_question: dq,
                  target_answer: targetAnswer,
                  wrong_answer: wrongAnswer,
                }
              : {}),
          }
        : {
            submission_type: "new_entity" as const,
            proposed_name: proposedName.trim(),
            proposed_description: proposedDesc.trim(),
            ...(dq
              ? {
                  distinguishing_question: dq,
                  target_answer: targetAnswer,
                  wrong_answer: wrongAnswer,
                }
              : {}),
          };

    const run = async () => {
      setErrorMsg(null);
      setPhaseLoading("submitting");
      try {
        const next = await submitFailedGuess(sid, payload);
        setGame(next);
        persistActiveSession(null);
        setFeedbackSubmitted(true);
        setLastRetryAction(null);
      } catch (err) {
        handleError(err, run);
      } finally {
        setPhaseLoading(null);
      }
    };
    await run();
  }

  function handleBackHome() {
    setErrorMsg(null);
    setSessionGone(false);
    setWrongGuessNotice(false);
    setGame(null);
  }

  const busy = phaseLoading !== null;
  const progressPct = game
    ? Math.min(100, Math.round((game.questions_count / Math.max(1, game.max_questions)) * 100))
    : 0;

  return (
    <div className="app-shell">
      <header className="topbar">
        <button type="button" className="brand" onClick={handleBackHome}>
          <Sparkles size={20} />
          <span>المارد الذكي</span>
        </button>
        {game && (
          <span className="badge">
            {game.status === "in_progress"
              ? `سؤال ${game.questions_count}/${game.max_questions}`
              : "انتهت الجولة"}
          </span>
        )}
      </header>

      <main className="main-container">
        {errorMsg && (
          <div className="banner banner-error" role="alert">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <AlertCircle size={18} />
              <span>{errorMsg}</span>
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              {lastRetryAction && (
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => void lastRetryAction()}
                  disabled={busy}
                >
                  إعادة
                </button>
              )}
              {sessionGone && (
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => void handleStartGame()}
                  disabled={busy}
                >
                  جولة جديدة
                </button>
              )}
            </div>
          </div>
        )}

        {/* Screen 1 & 2: Home & Initial Loading */}
        {!game && (
          <section className="card hero-card">
            <div className={`orb ${phaseLoading ? "pulse" : ""}`}>
              {phaseLoading ? <Loader2 size={34} className="spin" /> : <Sparkles size={34} />}
            </div>
            {phaseLoading === "starting" || phaseLoading === "resuming" ? (
              <>
                <h1>جاري تحضير الجولة...</h1>
                <p className="muted">يرتب المارد أسئلته لقراءة أفكارك.</p>
              </>
            ) : (
              <>
                <h1>فكّر في شخصية وسأخمنها!</h1>
                <p className="muted">
                  اختر شخصية حقيقية أو خيالية في ذهنك، وأجب بصدق على الأسئلة التالية.
                </p>
                <ul className="steps-list">
                  <li>١. فكّر في شخصية مشهورة، رياضية، أو من عالم الأنمي.</li>
                  <li>٢. أجب بنعم أو لا أو ما بينهما حسب معرفتك.</li>
                  <li>٣. إذا لم أعرفها، ساعدني باقتراحها للجولات القادمة!</li>
                </ul>
                <div className="stack">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void handleStartGame()}
                    disabled={busy}
                  >
                    <Play size={18} />
                    <span>ابدأ اللعب</span>
                  </button>
                  {savedSessionId && (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => void handleResumeSaved()}
                      disabled={busy}
                    >
                      <RotateCcw size={17} />
                      <span>متابعة الجولة السابقة</span>
                    </button>
                  )}
                </div>
              </>
            )}
          </section>
        )}

        {/* Screen 3 (+ 6 wrong-guess continuation banner): Question Screen */}
        {game && game.mode === "question" && game.current_question && (
          <>
            {wrongGuessNotice && (
              <div className="banner banner-info">
                <span>تم استبعاد التخمين الخاطئ — لنُكمل الأسئلة!</span>
              </div>
            )}
            <section className="card">
              <div className="row-between">
                <span className="badge">
                  <HelpCircle size={15} />
                  <span>السؤال {game.questions_count + 1}</span>
                </span>
                <span className="muted" style={{ fontSize: "0.85rem" }}>
                  {game.guesses_count > 0
                    ? `محاولات التخمين: ${game.guesses_count}/${game.max_guesses}`
                    : `بحد أقصى ${game.max_questions} سؤالاً`}
                </span>
              </div>
              <div className="progress-track" aria-hidden="true">
                <div className="progress-fill" style={{ width: `${progressPct}%` }} />
              </div>

              <div className="question-text">{game.current_question.text}</div>

              <div className="stack">
                {ANSWER_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    className={`btn btn-ans ${opt.cls}`}
                    onClick={() => void handleAnswer(opt.value)}
                    disabled={busy}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <div className="actions-footer">
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => void handleUndo()}
                  disabled={busy || !game.can_undo}
                >
                  <Undo2 size={16} />
                  <span>تراجع</span>
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => void handleAbandon()}
                  disabled={busy}
                >
                  <XCircle size={16} />
                  <span>إنهاء الجولة</span>
                </button>
              </div>
            </section>
          </>
        )}

        {/* Screen 4: Guess Screen */}
        {game && game.mode === "guess" && game.pending_guess && (
          <section className="card hero-card">
            <div className="orb">
              <Sparkles size={32} />
            </div>
            <span className="badge">
              تخمين #{game.pending_guess.attempt_no} • ثقة{" "}
              {Math.round(game.pending_guess.confidence_score * 100)}%
            </span>
            <h2 style={{ marginTop: 12 }}>أعتقد أنها...</h2>
            <div className="guess-name">{game.pending_guess.entity_name}</div>
            {game.pending_guess.entity_description && (
              <p className="guess-desc">{game.pending_guess.entity_description}</p>
            )}

            <div className="stack">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void handleGuessDecision(true, false)}
                disabled={busy}
              >
                <CheckCircle2 size={18} />
                <span>نعم، إنها شخصيتي!</span>
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => void handleGuessDecision(false, false)}
                disabled={busy}
              >
                <XCircle size={18} />
                <span>
                  {game.guesses_count >= game.max_guesses
                    ? "لا، ليست هي (إنهاء الجولة)"
                    : "لا، ليست هي — أكمل الأسئلة"}
                </span>
              </button>
              {game.guesses_count < game.max_guesses && (
                <button
                  type="button"
                  className="btn-ghost"
                  style={{ margin: "4px auto 0" }}
                  onClick={() => void handleGuessDecision(false, true)}
                  disabled={busy}
                >
                  لا، أريد إدخال الشخصية الآن
                </button>
              )}
            </div>
          </section>
        )}

        {/* Screen 5: Won Confirmation Screen */}
        {game && game.mode === "won" && (
          <section className="card hero-card">
            <div className="orb">
              <Trophy size={34} />
            </div>
            <span className="badge">انتصار المارد!</span>
            <h2 className="guess-name" style={{ marginTop: 14 }}>
              {game.correct_entity_name || game.final_guessed_entity_name}
            </h2>
            <p className="muted">تمكنت من معرفة شخصيتك بنجاح!</p>
            <div className="stats-grid">
              <div className="stat-box">
                <span className="stat-val">{game.questions_count}</span>
                <span className="stat-lbl">عدد الأسئلة</span>
              </div>
              <div className="stat-box">
                <span className="stat-val">{game.guesses_count}</span>
                <span className="stat-lbl">محاولات التخمين</span>
              </div>
            </div>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void handleStartGame()}
              disabled={busy}
            >
              <RotateCcw size={18} />
              <span>العب مرة أخرى</span>
            </button>
          </section>
        )}

        {/* Screen 7: Lost / Failed Guess Suggestion Form */}
        {game && game.mode === "lost" && !feedbackSubmitted && game.submission_mode === "none" && (
          <section className="card">
            <span className="badge">لقد هزمتني هذه المرة!</span>
            <h2 style={{ marginTop: 10 }}>من كانت الشخصية التي تفكر فيها؟</h2>
            <p className="muted" style={{ fontSize: "0.92rem" }}>
              مقترحك يُحفظ للمراجعة ولا يعدّل قاعدة المعرفة تلقائياً.
            </p>

            <div className="tabs">
              <button
                type="button"
                className={`tab-btn ${suggestTab === "existing" ? "active" : ""}`}
                onClick={() => setSuggestTab("existing")}
              >
                شخصية موجودة
              </button>
              <button
                type="button"
                className={`tab-btn ${suggestTab === "new" ? "active" : ""}`}
                onClick={() => setSuggestTab("new")}
              >
                شخصية جديدة
              </button>
            </div>

            <form onSubmit={(e) => void handleFailedGuessSubmit(e)}>
              {suggestTab === "existing" ? (
                <>
                  {game.top_candidates.length > 0 && !searchQuery.trim() && (
                    <div className="field">
                      <label>أقرب المرشحين:</label>
                      <div className="candidate-list">
                        {game.top_candidates.map((cand) => {
                          const isSel = selectedExisting?.id === cand.entity_id;
                          return (
                            <button
                              key={cand.entity_id}
                              type="button"
                              className={`candidate-item ${isSel ? "selected" : ""}`}
                              onClick={() =>
                                setSelectedExisting({ id: cand.entity_id, name: cand.name })
                              }
                            >
                              <strong>{cand.name}</strong>
                              {cand.description ? (
                                <div className="muted" style={{ fontSize: "0.84rem" }}>
                                  {cand.description}
                                </div>
                              ) : null}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  <div className="field">
                    <label htmlFor="entity-search">أو ابحث بالاسم:</label>
                    <div style={{ position: "relative" }}>
                      <input
                        id="entity-search"
                        className="input"
                        type="text"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        placeholder="اكتب اسم الشخصية..."
                        maxLength={120}
                      />
                    </div>
                    {searching && (
                      <span className="muted" style={{ fontSize: "0.85rem" }}>
                        جاري البحث...
                      </span>
                    )}
                    {searchQuery.trim() && searchResults.length > 0 && (
                      <div className="candidate-list">
                        {searchResults.map((item) => {
                          const isSel = selectedExisting?.id === item.id;
                          return (
                            <button
                              key={item.id}
                              type="button"
                              className={`candidate-item ${isSel ? "selected" : ""}`}
                              onClick={() => setSelectedExisting({ id: item.id, name: item.name })}
                            >
                              <strong>{item.name}</strong>
                              {item.description ? (
                                <div className="muted" style={{ fontSize: "0.84rem" }}>
                                  {item.description}
                                </div>
                              ) : null}
                            </button>
                          );
                        })}
                      </div>
                    )}
                    {searchQuery.trim() && !searching && searchResults.length === 0 && (
                      <span className="muted" style={{ fontSize: "0.85rem" }}>
                        <Search size={14} style={{ verticalAlign: "middle" }} /> لم يتم العثور على
                        شخصية مطابقة — يمكنك إضافتها من تبويب «شخصية جديدة».
                      </span>
                    )}
                    {selectedExisting && (
                      <div className="badge" style={{ marginTop: 6 }}>
                        المختارة: {selectedExisting.name}
                      </div>
                    )}
                  </div>
                </>
              ) : (
                <>
                  <div className="field">
                    <label htmlFor="proposed-name">اسم الشخصية *</label>
                    <input
                      id="proposed-name"
                      className="input"
                      type="text"
                      value={proposedName}
                      onChange={(e) => setProposedName(e.target.value)}
                      placeholder="مثال: لوفي / ليونيل ميسي"
                      maxLength={120}
                      required
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="proposed-desc">وصف مختصر (اختياري)</label>
                    <input
                      id="proposed-desc"
                      className="input"
                      type="text"
                      value={proposedDesc}
                      onChange={(e) => setProposedDesc(e.target.value)}
                      placeholder="مثال: بطل أنمي ون بيس"
                      maxLength={300}
                    />
                  </div>
                </>
              )}

              <div className="field">
                <label htmlFor="dist-q">سؤال مميّز يفرّقها (اختياري)</label>
                <input
                  id="dist-q"
                  className="input"
                  type="text"
                  value={distinguishingQuestion}
                  onChange={(e) => setDistinguishingQuestion(e.target.value)}
                  placeholder="مثال: هل ترتدي الشخصية قبعة قش؟"
                  maxLength={240}
                />
              </div>

              {distinguishingQuestion.trim() && (
                <div className="stats-grid" style={{ marginTop: 8 }}>
                  <div className="field" style={{ marginBottom: 0 }}>
                    <label htmlFor="target-ans">إجابة شخصيتك</label>
                    <select
                      id="target-ans"
                      className="select"
                      value={String(targetAnswer)}
                      onChange={(e) => setTargetAnswer(Number(e.target.value) as KnownAnswerValue)}
                    >
                      {KNOWN_ANSWER_CHOICES.map((c) => (
                        <option key={c.value} value={String(c.value)}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field" style={{ marginBottom: 0 }}>
                    <label htmlFor="wrong-ans">
                      إجابة {game.final_guessed_entity_name || "التخمين الخاطئ"}
                    </label>
                    <select
                      id="wrong-ans"
                      className="select"
                      value={String(wrongAnswer)}
                      onChange={(e) => setWrongAnswer(Number(e.target.value) as KnownAnswerValue)}
                    >
                      {KNOWN_ANSWER_CHOICES.map((c) => (
                        <option key={c.value} value={String(c.value)}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              )}

              <div className="stack" style={{ marginTop: 16 }}>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  <CheckCircle2 size={18} />
                  <span>إرسال المقترح للمراجعة</span>
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => void handleStartGame()}
                  disabled={busy}
                >
                  تخطي واللعب مجدداً
                </button>
              </div>
            </form>
          </section>
        )}

        {/* Screen 8: Completion Screen (after failed-guess submitted OR session abandoned) */}
        {game &&
          ((game.mode === "lost" && (feedbackSubmitted || game.submission_mode !== "none")) ||
            game.mode === "abandoned") && (
            <section className="card hero-card">
              <div className="orb">
                <CheckCircle2 size={34} />
              </div>
              {game.mode === "abandoned" ? (
                <>
                  <h2>تم إنهاء الجولة</h2>
                  <p className="muted">يمكنك بدء جولة جديدة في أي وقت.</p>
                </>
              ) : (
                <>
                  <h2>شكراً لمساهمتك!</h2>
                  <p className="muted">
                    تم حفظ الشخصية{" "}
                    <strong>{game.correct_entity_name || proposedName}</strong> في قائمة المراجعة.
                  </p>
                </>
              )}
              <div className="stats-grid">
                <div className="stat-box">
                  <span className="stat-val">{game.questions_count}</span>
                  <span className="stat-lbl">عدد الأسئلة</span>
                </div>
                <div className="stat-box">
                  <span className="stat-val">{game.guesses_count}</span>
                  <span className="stat-lbl">التخمينات</span>
                </div>
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void handleStartGame()}
                disabled={busy}
              >
                <RotateCcw size={18} />
                <span>العب جولة جديدة</span>
              </button>
            </section>
          )}
      </main>
    </div>
  );
}

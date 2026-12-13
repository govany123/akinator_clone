# Akinator Clone — Project Quality Report

> **Scope & Safety:** Generated strictly from read-only inspection of `database.db` (`file:database.db?mode=ro`), local inference benchmarks, and static review of the frontend and engine codebases. Zero production Turso data, protected SQLite databases, or live deployments were modified.

---

## Executive Summary

The web deployment is live and functional, and relational integrity in `database.db` passes cleanly (`PRAGMA integrity_check = ok`, `0` foreign-key violations, `0` orphan weights). However, the data, inference, and UX audits surfaced several high-impact quality bottlenecks:

1. **Knowledge Base Sparsity & Duplication (P0/P1):**
   - Only **13.8%** (`17,653 / 127,286`) of weight rows are `known`; **86.2%** (`109,633`) are `unknown` plus **394** missing pairs.
   - **346 of 420 questions (82.4%)** provide little or no catalog-wide split (`37` have `0` known entities, `289` have only `1` known entity, and `20` have `2–7` known entities with zero variance). Only **74 questions (17.6%)** have both positive (`>= 0.75`) and negative (`<= 0.25`) answers.
   - At least **13–14 duplicate entity pairs** exist (differing only by Romanization or parenthetical aliases), directly causing probability splitting (e.g., `شوتو تودوروكي` splitting ~`50/50` against itself).
   - **656 entity pairs** share `>= 10` known questions with `0–1` strong differences (`>= 0.5`), especially football players, Egyptian actors, Arab singers, and historical scholars.
2. **Inference Engine Bottlenecks (P1):**
   - Clean 150-entity benchmark achieves **97.3% Top-1 / 100.0% Top-3** (`17.61` avg questions), dropping to **94.7% Top-1** under mild player noise (`19.87` avg questions).
   - **Real vs. fictional disparity:** Fictional characters reach **100.0% Top-1 in 13.15 avg questions** (clean), whereas real people take **25.11 avg questions (clean, 92.9% Top-1)** and **28.32 avg questions (noisy, 87.5% Top-1)** — hitting the 35-question cap frequently because few broad real-person distinguishing questions have high coverage.
   - **Noisy unknown-entity likelihood floor & fixed `min_probability = 0.78`:** When `~known` entities inherit the probability-weighted mean likelihood of `known` entities, single-entity questions fail to isolate targets, and real entities with only `13–19` known rows cannot clear the `0.78` / `0.15` margin thresholds quickly.
3. **Frontend User Experience (P1/P2):**
   - **Session lifecycle edge cases:** `sessionStorage` does not persist across mobile tab discards, `handleAbandon` has no confirmation dialog or retry action, and `handleBackHome` leaves an active session orphaned without reminding the player.
   - **Missing accessibility semantics:** Custom `<div className="question-text">` and `<div className="banner-info">` lack `aria-live="polite"`, tabs lack `role="tablist"` / `role="tab"` / `aria-selected`, candidate items lack `aria-pressed`, and loading states do not announce progress.
   - **Keyboard & touch ergonomics:** No keyboard shortcuts for answers (`1–5` / `Backspace`), `<select>` defaults to `"لا"` on wrong-guess comparison (`wrongAnswer=0.0`) without forcing explicit verification, and top-level form validation errors scroll off-screen at the bottom of long mobile forms.

---

## 1. Knowledge Base Quality Analysis

### 1.1 Database Integrity & Coverage Overview

| Metric | Value | Notes |
|---|---:|---|
| `PRAGMA integrity_check` | `ok` | Read-only check on [database.db](file:///d:/coding/akinator_clone/database.db) |
| `PRAGMA foreign_key_check` | `0` violations | Referential integrity clean |
| Orphan rows in `weights` | `0` | All weights reference valid entities & questions |
| Entities count | `304` | Known coverage range: `13` to `77` questions/entity |
| Questions count | `420` | `74` have both pos & neg known weights (`17.6%`) |
| Stored `weights` rows | `127,286` | Out of `127,680` (`304 × 420`) possible pairs |
| Missing `(entity, question)` pairs | `394` | Concentrated in questions `143–148` across `63–71` entities |
| `state = 'known'` rows | `17,653` (`13.87%`) | Sparse matrix limits question informativeness |
| `state = 'unknown'` rows | `109,633` (`86.13%`) | Treated identically to missing pairs (`0.5`) at runtime |

### 1.2 Prioritized Data-Quality Issues

#### Priority 0 — Duplicate Entities (Direct Accuracy & Confidence Damage)
Normalized-name checks found **15** entity pairs with `SequenceMatcher >= 0.82`, of which **13–14 are clear duplicates of the exact same character/person** (typically an older entry with an English alias/slash vs. a newer imported entry):

| Similarity | Entity A (`id`: `name`) | Entity B (`id`: `name`) | Impact |
|---:|---|---|---|
| `1.000` | `203`: `وولفرين (Wolverine / Logan)` | `298`: `وولفرين (Wolverine)` | Splits Marvel/X-Men probability mass |
| `1.000` | `199`: `كاظم الساهر (Kadim Al Saher)` | `280`: `كاظم الساهر (Kadim Al Sahir)` | Splits Arab singer queries (`280` wins ties) |
| `1.000` | `177`: `كابتن أمريكا (Captain America / Steve Rogers)` | `297`: `كابتن أمريكا (Captain America)` | Splits Marvel queries |
| `1.000` | `173`: `سانجي (Vinsmoke Sanji)` | `274`: `سانجي (Sanji)` | Splits One Piece queries |
| `1.000` | `170`: `ماستر تشيف (Master Chief / John-117)` | `268`: `ماستر تشيف (Master Chief)` | Splits gaming queries |
| `1.000` | `54`: `كاتسوكي باكوغو (Katsuki Bakugou)` | `307`: `كاتسوكي باكوغو (Katsuki Bakugo)` | Splits MHA queries |
| `1.000` | `50`: `شوتو تودوروكي (Shouto Todoroki)` | `275`: `شوتو تودوروكي (Shoto Todoroki)` | **Direct benchmark failure** (`0.4993` tie) |
| `1.000` | `45`: `تانجيرو كامادو (Tanjirou Kamado)` | `294`: `تانجيرو كامادو (Tanjiro Kamado)` | Splits Demon Slayer queries |
| `1.000` | `12`: `لايت ياغامي (Light Yagami / Kira)` | `270`: `لايت ياغامي (Light Yagami)` | Splits Death Note queries |
| `1.000` | `7`: `إيرين ييغر` | `306`: `إيرين ييغر (Eren Yeager)` | Splits AoT queries |
| `0.957` | `113`: `روي موستانج (Roy Mustang)` | `260`: `روي موستانغ (Roy Mustang)` | Arabic spelling (`ج` vs `غ`) duplicate |
| `0.944` | `121`: `ديرديفيل (Daredevil)` | `309`: `دارديفيل (Daredevil)` | Arabic spelling duplicate |
| `0.831` | `213`: `ديدبول (Deadpool / Wade Wilson)` | `264`: `ديدبول / ويد ويلسون (Deadpool / Wade Wilson)` | Alias formatting duplicate |

*(False-positive fuzzy matches correctly ignored as distinct: `42: باور` vs `242: باوزر`, and `3: أحمد زويل` vs `229: أحمد زكي`.)*

*Also caught via indistinguishable-pair check:* `233: المرأة القطة (Catwoman / Selina Kyle)` and `265: كات وومن / سيلينا كايل (Catwoman / Selina Kyle)` are another exact duplicate with `62` identical known answers and `0` differences (`0.00` Arabic string similarity due to translation vs. transliteration).

#### Priority 1 — Dead, Single-Entity & Near-Duplicate Questions
- **37 questions (`8.8%`)** have `known = 0` (e.g., `Q321`, `Q338–Q344`, `Q353`, `Q364`), meaning they can never score `known_mass > 1e-8` and are completely unused dead rows.
- **289 questions (`68.8%`)** have `known = 1`, meaning only a single entity has a known answer; for the other 303 entities the cell is `unknown`.
- **20 questions** have `2–7` known entities all sharing the exact same weight (`zero variance`), providing zero binary discrimination inside their `known` slice.
- **265 question pairs** have `SequenceMatcher >= 0.80`, including true semantic duplicates/near-duplicates:
  - `Q5` (`هل الشخصية لاعب كرة قدم؟`, known=300) vs `Q654` (`هل الشخصية لاعبة كرة قدم؟`, known=1)
  - `Q313` (`...أسلحة نارية أو مسدسات؟`) vs `Q342` (`...أسلحة نارية ومسدسات؟`)
  - `Q23` (`هل الشخصية بطل القصة الرئيسي؟`) vs `Q518` (`هل الشخصية هي بطل القصة الرئيسي؟`)
  - `Q29` (`هل ترتدي الشخصية قناعاً لإخفاء هويتها؟`, known=294) vs `Q536` (`...لإخفاء وجهها؟`, known=1) vs `Q609` (`هل الشخصية ترتدي قناعاً لإخفاء هويتها؟`, known=7)
  - `Q588` (`...دي سي كوميكس (DC)؟`) vs `Q602` (`...دي سي كوميكس؟`)
  - `Q349` (`...نظارة طبية بانتظام؟`) vs `Q426` (`...نظارات طبية بانتظام؟`)

#### Priority 1 — Sparse Entity Coverage & Indistinguishable Pairs
- **13 entities have `< 25` known answers** (minimum `13` for `303: دونكي كونغ (Donkey Kong)`, `14` for `299: راغب علامة`, `300: يسرا`, `301: نور ستارز`, `302: إلفن`, `305: نامي`), largely overlapping the duplicate imports (`id >= 288`).
- **40 entities have `25–49` known answers**; **251 entities have `50–77` known answers**; `0` entities have `>= 80`.
- **656 entity pairs** share `>= 10` known questions with `<= 1` strong difference (`>= 0.5`). Highest-overlap twins (`0` differences across `53–64` shared known questions):
  - Footballers: `2: ليونيل ميسي`, `63: كريستيانو رونالدو`, `254: سيرجيو راموس` (`64` shared, `0` diffs); `117: أشرف حكيمي`, `125: رياض محرز`, `134: ياسين بونو` (`56` shared, `0` diffs); `163: كريم بنزيما`, `164: زين الدين زيدان` (`59` shared, `0` diffs)
  - Actors: `181: أحمد السقا` vs `255: أحمد عز` (`63` shared, `0` diffs); `140: عادل إمام` vs `219: محمد هنيدي` (`58` shared, `0` diffs)
  - Musicians: `199: كاظم الساهر` vs `295: حسين الجسمي` (`59` shared, `0` diffs)
  - Scientists: `3: أحمد زويل` vs `107: علي مصطفى مشرفة` (`46` shared, `0` diffs)

#### Priority 2 — Weight Formatting, Missing Rows & Duplicate Descriptions
- **39 known weights** use non-standard decimals (`0.1, 0.2, 0.3, 0.6, 0.6667, 0.675, 0.7, 0.8, 0.875, 0.9`) outside the 5 discrete UI answer options `{0.0, 0.25, 0.5, 0.75, 1.0}`, preventing an exact `1.0` match likelihood (`0.98`) in Bayesian updates.
- **0 weights** are out of `[0, 1]`, **0** `known` rows have `0.5`/`NULL`, and **0** `unknown` rows have non-`0.5` values.
- **394 missing `(entity_id, question_id)` pairs** exist (mostly `Q143–Q148` across `63–71` entities). Safe functionally because [engine.py](file:///d:/coding/akinator_clone/engine.py#L62-L71) treats missing rows identically to `unknown`, but inconsistent for offline tooling/audits.
- **0 empty or short descriptions**, though 1 group of **3 scholars** (`87: أحمد سعفان`, `90: حلمي نصر`, `106: علي حلمي`) shares the exact same generic description `"عالم وباحث أكاديمي مصري"`.

---

## 2. Inference Engine Benchmark

### 2.1 Benchmark Setup
- **Baseline:** `simulate_test.py --trials 50 --seed 42`
- **Extended Read-Only Paired Benchmark:** `150` sampled entities (`random.Random(42)` across `304` entities) using `SessionEvaluator` on read-only [database.db](file:///d:/coding/akinator_clone/database.db), `max_questions=35`, `min_probability=0.78`, `min_margin=0.15`, `min_known_answers=2`:
  - **Clean mode:** Player answers the closest discrete option to the stored known weight (`0.5` if unknown).
  - **Noisy mode:** Simulates realistic human uncertainty on known questions (`8%` chance of `"لا أعلم"` `0.5`, `8%` chance of `±1` adjacent step drift).

### 2.2 Overall Results

| Metric | Baseline (`n=50`, Clean) | Clean (`n=150`) | Noisy (`n=150`) | Delta (Clean → Noisy) |
|---|---:|---:|---:|---|
| Top-1 Accuracy | `96.0%` | `97.3%` (`146/150`) | `94.7%` (`142/150`) | `-2.6 pp` |
| Top-3 Accuracy | `100.0%` | `100.0%` (`150/150`) | `100.0%` (`150/150`) | `0.0 pp` |
| Average Questions | `18.20` | `17.61` | `19.87` | `+2.26` questions |
| Median Questions | `11.0` | `11.0` | `12.0` | `+1.0` question |
| 90th Percentile Questions | — | `35` | `35` | `—` |
| Stops by Confidence Rule (`>=0.78`) | `34` (`68.0%`) | `104` (`69.3%`) | `94` (`62.7%`) | `-6.6 pp` |
| Stops at `max_questions` (`35`) | `16` (`32.0%`) | `46` (`30.7%`) | `56` (`37.3%`) | `+6.6 pp` |
| Early Wrong Confidence Stops | `0` | `0` | `0` | `0` |

### 2.3 Stratified Breakdown

#### By Category (`Q1`: Real vs. Fictional)
| Category | `n` | Clean Top-1 | Clean Avg Q | Noisy Top-1 | Noisy Avg Q |
|---|---:|---:|---:|---:|---:|
| Fictional (`Q1 <= 0.25`) | `94` | **100.0%** | **13.15** | **98.9%** | **14.84** |
| Real (`Q1 >= 0.75`) | `56` | **92.9%** | **25.11** | **87.5%** | **28.32** |

#### By Known-Answer Coverage (`known_n`)
| Known Coverage Tier | `n` | Clean Top-1 | Clean Avg Q | Noisy Top-1 | Noisy Avg Q |
|---|---:|---:|---:|---:|---:|
| `< 40` known answers | `6` | `83.3%` | `26.33` | `83.3%` | `26.33` |
| `40–59` known answers | `72` | `98.6%` | `19.82` | `93.1%` | `21.67` |
| `60–79` known answers | `72` | `97.2%` | `14.68` | `97.2%` | `17.54` |

### 2.4 Representative Struggling & Failure Cases

All `4` clean failures and `8` noisy failures hit the 35-question limit (`top1_prob` between `0.089` and `0.499`), yet **all remained inside Top-3 (`100%` Top-3)**:

| Mode | Target Entity (`known_n`) | Predicted Top-1 (`prob`) | Root Cause |
|---|---|---|---:|
| Clean & Noisy | `181: أحمد السقا` (`63`) | `255: أحمد عز` (`0.371` / `0.321`) | `63` shared known Qs, `0` differences |
| Clean & Noisy | `299: راغب علامة` (`14`) | `280: كاظم الساهر` (`0.3415`) | Ultra-sparse (`14` known) + Arab singer cluster |
| Clean | `63: كريستيانو رونالدو` (`64`) | `254: سيرجيو راموس` (`0.1459`) | `64` shared known Qs, `0` differences |
| Clean | `125: رياض محرز` (`56`) | `117: أشرف حكيمي` (`0.2358`) | `56` shared known Qs, `0` differences |
| Noisy | `50: شوتو تودوروكي (Shouto)` (`61`) | `275: شوتو تودوروكي (Shoto)` (`0.4993`) | Exact duplicate entity splitting 50/50 |
| Noisy | `117: أشرف حكيمي` (`56`) | `134: ياسين بونو` (`0.2315`) | Footballer cluster + 1 noisy answer |
| Noisy | `295: حسين الجسمي` (`59`) | `199: كاظم الساهر` (`0.4043`) | `59` shared known Qs, `0` differences |
| Noisy | `107: علي مصطفى مشرفة` (`46`) | `91: رشاد خليفة` (`0.2703`) | Scholar cluster (`46` shared, `0` diffs) + noise |
| Noisy | `75: جياوتسي` (`45`) | `83: محمد سعيد الضنحاني` (`0.0892`) | Obscure real figure lacking distinguishing Qs |

### 2.5 Weakest Areas of the Inference Algorithm ([engine.py](file:///d:/coding/akinator_clone/engine.py))

1. **Neutralization of Sparse/Single-Entity Questions ([L250-L255](file:///d:/coding/akinator_clone/engine.py#L250-L255), [L361-L366](file:///d:/coding/akinator_clone/engine.py#L361-L366)):**
   `likelihood[~known]` is assigned the probability-weighted mean of `likelihood[known]`. On the `289` questions with `known = 1`, `likelihood[~known]` equals `likelihood[known]` exactly whenever there is only one known entity, yielding nearly zero separation even though those questions were specifically meant to identify one character.
2. **Hard-Coded Fictional-Heavy `BROAD_KEYWORDS` Bias ([L23-L34](file:///d:/coding/akinator_clone/engine.py#L23-L34), [L380-L381](file:///d:/coding/akinator_clone/engine.py#L380-L381)):**
   During the first 5 turns, questions matching `BROAD_KEYWORDS` get a `1.5×` heuristic boost. Those keywords are skewed toward anime, superheroes, video games, and hair color, whereas real-person facets (profession/era/nationality/continent/alive vs. historical) are largely unboosted, contributing to real-person rounds averaging **~2× as many questions (`25.11` vs `13.15`)**.
3. **Pure-Python Question Loop Scaling Overhead ([L352-L382](file:///d:/coding/akinator_clone/engine.py#L352-L382)):**
   `get_best_next_question()` loops in Python over all ~400 unasked questions each turn and runs `5` entropy calls per question (`~2,000` vector operations per turn). On `304 × 420` it takes noticeable time (~242s for 300 simulated games locally) and scales linearly with every added question, including the `37` dead (`known=0`) questions and redundant duplicates. Vectorizing across unasked questions or skipping zero-variance questions would cut CPU time substantially once safe to optimize.
4. **No Tie-Breaker / Cluster-Splitting Strategy at High Question Counts ([L447-L452](file:///d:/coding/akinator_clone/engine.py#L447-L452)):**
   When `2–5` real-world entities (e.g., footballers or actors) tie at `0.15–0.37` each, all `74` broad discriminating questions are exhausted well before turn `35`, leaving `max_questions` to terminate without finding the missing distinguishing attribute.

---

## 3. User Experience Review

Reviewed across [index.html](file:///d:/coding/akinator_clone/frontend/index.html), [App.tsx](file:///d:/coding/akinator_clone/frontend/src/App.tsx), [api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts), [types.ts](file:///d:/coding/akinator_clone/frontend/src/types.ts), and [styles.css](file:///d:/coding/akinator_clone/frontend/src/styles.css). *(Note: Automated Chrome DevTools rendering inspection was blocked on this host because remote debugging was not active; findings below are verified against the live bundle, CSS, and TypeScript source.)*

### 3.1 Confusing Interactions & Flow Friction

1. **Topbar Brand Button Silently Discards Active In-Progress UI ([App.tsx L329-L347](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L329-L347)):**
   Clicking `"المارد الذكي"` calls `handleBackHome()` (`setGame(null)`), returning immediately to the landing screen without asking for confirmation or clearly communicating that the session was paused (though `sessionStorage` still retains the ID for `"متابعة الجولة السابقة"`).
2. **`"إنهاء الجولة"` (Abandon) Has No Confirmation & No Retry on Failure ([App.tsx L232-L246](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L232-L246), [L488-L496](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L488-L496)):**
   Accidental mobile taps on `"إنهاء الجولة"` (next to `"تراجع"`) immediately terminate the round permanently (`status = "abandoned"`). Also unlike every other action (`handleAnswer`, `handleUndo`, `handleGuessDecision`), `handleAbandon()` passes `handleError(err)` with no retry callback.
3. **Resuming After Tab Reload / Mobile Backgrounding Uses `sessionStorage` ([App.tsx L33, L52-L58, L82-L94](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L52-L94)):**
   `sessionStorage` clears if a friend opens the link in a new tab or mobile OS kills the browser tab; switching to `localStorage` (with cleanup on 404/410) preserves active rounds better across mobile tab switches.
4. **Distinguishing Question Wrong-Answer Select Silently Defaults to `"لا"` ([App.tsx L80, L760-L775](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L760-L775)):**
   When a user types an optional distinguishing question on the Lost form, `"إجابة شخصيتك"` defaults to `"نعم"` (`1.0`) and `"إجابة [التخمين الخاطئ]"` defaults to `"لا"` (`0.0`). Because both selects share identical options and have no client-side check preventing identical answers (`1.0` and `1.0`), users can trigger a backend `400/422` validation error after submitting.
5. **Failed-Guess Completion Shows `"تم حفظ الشخصية ..."` Even When User Only Selected Existing ([App.tsx L811-L816](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L811-L816)):**
   Saying `"تم حفظ الشخصية ... في قائمة المراجعة"` slightly blurs existing-character correction vs. new-character proposal; tailoring the copy per `game.submission_mode` (`"selected_existing"` vs. `"suggested_new"`) improves clarity.

### 3.2 Missing Feedback, Loading & Error States

1. **No Visual Loading Indicator During Question/Guess Transitions ([App.tsx L465-L553](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L465-L553)):**
   During `phaseLoading === "submitting"`, all buttons become `disabled` (`opacity: 0.55`), which is helpful against double-clicks, **but there is no spinner or `"جاري التحليل..."` indicator on the question/guess card** — on cold serverless starts (~2s) or slower mobile connections it can look momentarily frozen.
2. **No `fetch` Timeout in `requestJson()` ([api.ts L23-L37](file:///d:/coding/akinator_clone/frontend/src/api.ts#L23-L37)):**
   `fetch()` has no `AbortController` timeout. If mobile cellular connectivity hangs, `phaseLoading` stays `"submitting"` indefinitely with all buttons disabled until the browser times out.
3. **Search Errors Silently Swallowed ([App.tsx L258-L263](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L258-L263)):**
   If `/api/entities/search` fails due to a transient network/429 error, `catch` clears `searchResults` and renders `"لم يتم العثور على شخصية مطابقة"`, misleading the player into thinking the character isn't in the DB.
4. **Validation Errors Appear at Top While Form Submit Button Is at Bottom ([App.tsx L274-L281, L358-L387](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L358-L387)):**
   On a tall mobile Lost form (`~700px+`), clicking `"إرسال المقترح للمراجعة"` without selecting a candidate displays `<div className="banner banner-error">` at the very top of `<main>`, out of the mobile viewport.

### 3.3 Accessibility Issues

1. **Missing `aria-live` Announcements ([App.tsx L439-L517](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L439-L517)):**
   `question-text` and `wrongGuessNotice` (`banner-info`) lack `aria-live="polite"`, so screen readers do not automatically announce each new question or wrong-guess continuation banner.
2. **Incomplete ARIA Widget Roles ([App.tsx L598-L685](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L598-L685)):**
   - Suggest tabs (`"شخصية موجودة"` / `"شخصية جديدة"`) lack `role="tablist"`, `role="tab"`, and `aria-selected`.
   - Candidate buttons lack `aria-pressed={isSel}`.
   - The `badge` in `topbar` (`<span className="badge">`) and progress bar (`aria-hidden="true"`) provide no accessible progress announcement (`aria-valuenow` / `aria-valuemax` could be exposed cleanly).
3. **Focus Management & Keyboard Support:**
   - Moving from Question → Guess → Lost/Won does not shift focus to the new card heading, leaving keyboard/VoiceOver focus on stale DOM positions.
   - Desktop keyboard users have no `1–5` or arrow/Enter shortcuts for the 5 answer buttons.

### 3.4 Mobile Usability & RTL Polish

1. **Progress Bar Fill Direction in RTL ([styles.css L230-L244](file:///d:/coding/akinator_clone/frontend/src/styles.css#L230-L244), [L35-L41](file:///d:/coding/akinator_clone/frontend/src/styles.css#L35-L41)):**
   In `dir="rtl"`, `.progress-track` uses standard flex/block flow so `.progress-fill` naturally grows right-to-left, which is fine, and `.app-shell` nicely handles `100dvh`; however `padding-bottom: 28px` does not include `env(safe-area-inset-bottom)` despite `viewport-fit=cover` in [index.html L5](file:///d:/coding/akinator_clone/frontend/index.html#L5).
2. **Tap Spacing on `.btn-ghost` Footer Controls & Form Inputs ([styles.css L183-L191, L257-L264](file:///d:/coding/akinator_clone/frontend/src/styles.css#L183-L264)):**
   `"تراجع"` and `"إنهاء الجولة"` use `.btn-ghost` (`min-height: 40px`, below the 44–48px touch target of primary buttons); bumping `.btn-ghost` to `min-height: 44px` and adding a subtle danger tint or confirmation on `"إنهاء الجولة"` prevents mis-taps.
3. **No `enterKeyHint="search"` / `autoComplete="off"` on Entity Search ([App.tsx L649-L657](file:///d:/coding/akinator_clone/frontend/src/App.tsx#L649-L657)):**
   Adding `type="search"` or `enterKeyHint="search"` and `autoComplete="off"` prevents unwanted mobile browser autocomplete overlays over the live candidate dropdown.

### 3.5 Concrete Non-Redesign Recommendations

1. Add an `AbortController` timeout (e.g. `15s`) in [api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts) so hung mobile requests always recover cleanly to the retry banner.
2. Show a subtle inline spinner / `"جاري المتابعة..."` indicator while `phaseLoading === "submitting"`, and scroll smoothly to `errorMsg` (or render inline form validation beside the submit button).
3. Add explicit error state for failed `searchEntities()` calls instead of showing `"لم يتم العثور على شخصية مطابقة"`, and validate `targetAnswer !== wrongAnswer` client-side when a distinguishing question is filled.
4. Add ARIA semantics (`role="tablist"`, `role="tab"`, `aria-selected`, `aria-pressed`, `aria-live="polite"` on `.question-text` and `.banner-info`) and `padding-bottom: calc(28px + env(safe-area-inset-bottom))`.
5. Require a two-tap or inline confirm before `"إنهاء الجولة"` and switch `sessionStorage` to `localStorage` for more resilient mobile tab-resume behavior.

---

## 4. Recommended Next Action Plan (Prioritized)

1. **[P0 — Data] Merge the 14 Duplicate Entity Pairs:** Keep the richer/canonical entity ID for each duplicate character, transfer any unique non-conflicting known weights, and retire duplicate IDs via a scripted migration on a test DB first before syncing Turso.
2. **[P1 — Data] Prune/Backfill the 346 Low-Value Questions & Real-Person Attributes:** Retire or backfill the `37` zero-known questions and `289` single-entity questions, merge duplicate phrasings (`Q5`/`Q654`, `Q29`/`Q536`/`Q609`), standardize the `39` non-discrete decimals, and add `10–15` high-coverage questions distinguishing footballers, Arab actors, Arab singers, and historical figures.
3. **[P1 — UX] Harden Frontend Resilience & Accessibility:** Implement `AbortController` fetch timeouts, inline submitting spinner, search-error differentiation, `localStorage` persistence, `aria-live`/`role="tab"`/`aria-pressed` semantics, and form-validation focus/scroll in [api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts), [App.tsx](file:///d:/coding/akinator_clone/frontend/src/App.tsx), and [styles.css](file:///d:/coding/akinator_clone/frontend/src/styles.css).
4. **[P2 — Engine] Improve Real-Person & Noise Robustness (Offline A/B Tested First):** Rebalance `BROAD_KEYWORDS` to include real-person facets (nationality, era, occupation, living status), revisit `~known` likelihood smoothing on sparse questions, and vectorize `get_best_next_question()` against a 304-entity clean+noisy benchmark before touching production.

# Pre-Deployment Audit — Akinator Web MVP

**Audit Date:** 2026-12-13  
**Repository:** `D:\coding\akinator_clone`  
**Branch / HEAD:** `feature/milestone-4-fastapi-backend` @ `44110b07400293eca42175fbadf5d24650184db0`  
**Audit Scope:** Read-only inspection of current repository, working tree, backend/database integration, frontend, security, and deployment configuration.

---

## 1. Executive Verdict

**VERDICT: `READY WITH BLOCKERS`**

The core architecture, inference engine isolation, Hrana v3 HTTP client, FastAPI endpoints, React/Vite mobile frontend, and local QA suite (`128/128` unit/integration tests, baseline simulation parity, clean Vite production build, and offline Desktop Tkinter compatibility) are locally verified and solid. However, **public deployment is blocked** until the three critical blockers below are resolved (staging against a real Turso database, committing/cleaning the working tree, and deploying/verifying live Render + Vercel URLs), plus two minor pre-commit fixes in `api.py` and `frontend/src/api.ts`.

---

## 2. Critical Blockers

1. **Live Turso Cloud behavior is unverified (`TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` unset):**
   - All Hrana v3 tests (`tests/test_hrana_transport.py`, `tests/test_hrana_sql_client.py`, `tests/test_hrana_transactions.py`, `tests/test_turso_backend_integration.py`, `tests/test_turso_bootstrap.py`) ran against in-process loopback `SqliteHranaServer` instances on `127.0.0.1`, not against real Turso Cloud servers.
   - Specific behaviors still requiring real Turso staging verification:
     - Whether Turso Cloud accepts `PRAGMA foreign_keys = ON` and returns `1` per HTTP stream ([hrana_sql_client.py](file:///d:/coding/akinator_clone/hrana_sql_client.py#L232-L278)).
     - Whether Turso Cloud returns a different sticky-routing hostname in `base_url` ([hrana_client.py](file:///d:/coding/akinator_clone/hrana_client.py#L395-L410)): by design, `HranaHttpClient._apply_base_url()` poisons and fails closed if `base_url` returns a host outside `allowed_base_hosts` (which defaults to the initial host only unless `TURSO_ALLOWED_BASE_HOSTS` is configured in [backend.py](file:///d:/coding/akinator_clone/backend.py#L227-L236)).
     - `BEGIN IMMEDIATE` semantics, Turso's 5-second transaction limit during [turso_bootstrap.py](file:///d:/coding/akinator_clone/turso_bootstrap.py#L368-L444) seeding (`127,286` weights across batched transactions), partial unique indexes, and trigger `trg_kp_require_target_insert` ([turso_bootstrap.py](file:///d:/coding/akinator_clone/turso_bootstrap.py#L298-L313)).

2. **No live Render backend or Vercel frontend deployment exists yet:**
   - [render.yaml](file:///d:/coding/akinator_clone/render.yaml), [vercel.json](file:///d:/coding/akinator_clone/frontend/vercel.json), and [DEPLOYMENT.md](file:///d:/coding/akinator_clone/DEPLOYMENT.md) are prepared, but external accounts, environment secrets, and end-to-end HTTPS browser verification on mobile remain unexecuted.

3. **All Web MVP work is currently uncommitted on `feature/milestone-4-fastapi-backend`:**
   - Git `HEAD` is still `44110b0` (Milestone 4 only: no `frontend/`, no `render.yaml`, no Turso adapters).
   - [DEPLOYMENT.md](file:///d:/coding/akinator_clone/DEPLOYMENT.md#L40) instructs pushing the branch to GitHub before deploying Render/Vercel, without a preceding pre-commit cleanup/commit step. Pushing `HEAD` without committing first would deploy Milestone 4 without the MVP.

---

## 3. Important Non-Blocking Issues

1. **CORS headers missing on middleware-rejected `413` / `400` / `429` responses ([api.py](file:///d:/coding/akinator_clone/api.py#L418-L464)):**
   - `CORSMiddleware` is added at lines `418-424` *before* `@app.middleware("http")` (`_guard_api_requests`) at lines `428-464`. In Starlette, middleware added later wraps earlier middleware cleanly on the outside — meaning `_guard_api_requests` short-circuits `413` (`L436`, `L448`), `400` (`L441`), and `429` (`L459`) *outside* `CORSMiddleware`, so those responses will lack `Access-Control-Allow-Origin` headers in cross-origin browsers.
   - **Fix before production (post-audit):** Register `@app.middleware("http")` *before* `app.add_middleware(CORSMiddleware, ...)`.

2. **Silent `null` return when frontend receives non-JSON `200 OK` HTML ([api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts#L39-L55)):**
   - If `VITE_API_BASE_URL` is accidentally omitted on Vercel, [vercel.json](file:///d:/coding/akinator_clone/frontend/vercel.json#L5-L10) rewrites `/api/*` to `/index.html` (`200 OK`). In [api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts#L40-L54), `response.json()` catches `SyntaxError`, sets `data = null`, skips the `!response.ok` check, and returns `null as T` instead of throwing an `ApiError`, which can trigger an opaque TypeError in the UI rather than the localized server/connection error banner.
   - **Fix before production (post-audit):** Throw `ApiError` when JSON parsing fails on a `200` response.

3. **Untracked TypeScript incremental build file (`frontend/tsconfig.tsbuildinfo`):**
   - `npm run build` (`tsc -b && vite build` in [package.json](file:///d:/coding/akinator_clone/frontend/package.json#L7)) generated `frontend/tsconfig.tsbuildinfo`, which is currently untracked and not covered by [.gitignore](file:///d:/coding/akinator_clone/.gitignore#L1-L33).

4. **`DEPLOYMENT.md` CLI example combines `--verify-only` with `--apply-schema --seed-from` ([DEPLOYMENT.md](file:///d:/coding/akinator_clone/DEPLOYMENT.md#L32)):**
   - [turso_bootstrap.py](file:///d:/coding/akinator_clone/turso_bootstrap.py#L514-L538) always runs `verify_remote_database(client)` after `--apply-schema` and `--seed-from`, so adding `--verify-only` in `DEPLOYMENT.md:32` works functionally (`L533`), but `--verify-only` is meant for standalone read/rollback checks and reads confusingly in docs.

5. **Render region pinned without matching Turso region instruction ([render.yaml](file:///d:/coding/akinator_clone/render.yaml#L6), [DEPLOYMENT.md](file:///d:/coding/akinator_clone/DEPLOYMENT.md#L21)):**
   - [render.yaml](file:///d:/coding/akinator_clone/render.yaml#L6) sets `region: frankfurt`, whereas [DEPLOYMENT.md](file:///d:/coding/akinator_clone/DEPLOYMENT.md#L21) runs `turso db create akinator-web` with no `--location` flag. If Turso defaults outside Europe, cross-region latency increases the chance of hitting Turso's 5-second transaction limit.

6. **Minor operational & transport caveats:**
   - **Chunked payload buffering:** Requests without `Content-Length` pass the header check (`api.py:432-444`) and buffer in `await request.body()` (`api.py:445-451`) before triggering `413`.
   - **In-memory rate limiter (`api.py:310-342`):** Resets on Render free-tier spin-down/restart and is per-process. `X-Forwarded-For` uses the rightmost entry (`api.py:453-455`), appropriate for a single Render reverse proxy hop, but would hash an intermediate proxy if another proxy is later placed in front.
   - **DNS lookup timeout caveat (`hrana_client.py:372-393`):** Socket timeouts and total request deadlines bound connect/TLS/read/write cleanly without background threads or global socket mutation, but OS `getaddrinfo()` DNS resolution is not bounded by CPython socket timeouts.
   - **Per-process `KnowledgeBaseCache` on Render:** Works cleanly across warm requests (`backend.py:49-68`); `render.yaml` free tier is single-instance, though if horizontally scaled later, KB bumps on one instance won't immediately invalidate another until version check (`game_service.py:72-80` already checks `kb_meta.version` on `get()`, so even cross-instance staleness self-heals on next read!).
   - **Frontend devDependencies:** `npm install` reported 2 advisories in Vite/esbuild build tooling (not shipped in static `dist/`, which bundles only React + Lucide).

---

## 4. Security Findings

| Area | Status | Evidence & Notes |
|---|---|---|
| **Hardcoded secrets / credentials** | **PASS** | Regex scan across all `.py`, `.ts`, `.tsx`, `.json`, `.yaml`, `.md`, `.example` files found zero JWT tokens, real `.turso.io` URLs, or credentials. `frontend/` contains zero Turso URLs or tokens. |
| **Credential leakage in logs/errors/cache** | **PASS** | `auth_token` scrubbed and capped to 500 chars in [hrana_client.py](file:///d:/coding/akinator_clone/hrana_client.py#L92-L97) and [hrana_sql_client.py](file:///d:/coding/akinator_clone/hrana_sql_client.py#L61-L66); excluded from `cache_key` and `__repr__`. `DatabaseConfigurationError` and `DatabaseError` return generic `500` JSON ([api.py](file:///d:/coding/akinator_clone/api.py#L373-L379)). |
| **Untrusted `base_url` redirect / SSRF** | **PASS** | `http.client` never follows 3xx redirects (`302` → `HranaHttpError` + poison in [hrana_client.py](file:///d:/coding/akinator_clone/hrana_client.py#L510-L514)); foreign `base_url` hosts are rejected before sending the token ([hrana_client.py](file:///d:/coding/akinator_clone/hrana_client.py#L402-L406)). Plaintext `http://` disallowed outside loopback ([hrana_client.py](file:///d:/coding/akinator_clone/hrana_client.py#L120-L123)). |
| **Admin / Layer-3 knowledge exposure** | **PASS** | Inspected live OpenAPI routes from `create_app()`: only `/health`, `/api/entities/search`, `/api/game/start`, `/api/game/{session_id}`, `/answer`, `/guess`, `/undo`, `/failed-guess`, `/abandon` exist (plus FastAPI docs). Zero admin, review, or proposal-approval endpoints exist. |
| **Layer-3 integrity under gameplay** | **PASS** | `POST /api/game/{session_id}/failed-guess` ([api.py](file:///d:/coding/akinator_clone/api.py#L558-L576)) routes through `GameService.submit_failed_guess` into Layer-2 proposals only; verified entities/questions/weights remain immutable during gameplay. |
| **Fail-closed production DB guard** | **PASS** | Production env (`AKINATOR_ENV=production` or `RENDER` or `VERCEL`) refuses SQLite fallback and requires both `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` ([backend.py](file:///d:/coding/akinator_clone/backend.py#L182-L224), [api.py](file:///d:/coding/akinator_clone/api.py#L403-L409)). |
| **CORS configuration** | **PASS (with Finding 3.1)** | Explicit origin list required via `AKINATOR_CORS_ORIGINS` ([api.py](file:///d:/coding/akinator_clone/api.py#L293-L303)); no wildcard `*` in production; `allow_credentials=False`. See Finding 3.1 for middleware order on `413`/`429`. |
| **Read-only local KB seeding** | **PASS** | [turso_bootstrap.py](file:///d:/coding/akinator_clone/turso_bootstrap.py#L303-L308) opens `--seed-from` SQLite path with `?mode=ro` URI mode only. Protected DB SHA-256 hashes remain byte-identical to M0 baseline. |
| **FastAPI `/docs` & `/openapi.json`** | **INFO** | Enabled by default ([api.py](file:///d:/coding/akinator_clone/api.py#L411)). Low risk since all endpoints are public game routes, though optionally disable in production if desired. |

---

## 5. Deployment Configuration Findings

- **[render.yaml](file:///d:/coding/akinator_clone/render.yaml):**
  - `buildCommand: pip install -r requirements.txt` (`L7`), `startCommand: uvicorn api:app --host 0.0.0.0 --port $PORT` (`L8`), `healthCheckPath: /health` (`L9`), `PYTHON_VERSION: 3.11.9` (`L11-L12`), `AKINATOR_ENV=production` (`L13-L14`), `AKINATOR_STORAGE_BACKEND=turso` (`L15-L16`), and `sync: false` for secrets/CORS (`L17-L22`) are all consistent with `api.py` and `backend.py`.
  - Uses `plan: free` (`L5`), which spins down after idle periods (expect ~30–50s cold-start delay on the first game request after inactivity; frontend displays loading/retry states cleanly, though first request may feel slow).
  - Note: `api.py` creates short-lived `HranaUnitOfWork` connections per service operation and has no persistent background sockets requiring an ASGI shutdown hook; in-process `KnowledgeBaseCache` drops cleanly on process exit.
- **[frontend/vercel.json](file:///d:/coding/akinator_clone/frontend/vercel.json):**
  - `framework: "vite"`, `buildCommand: "npm run build"`, `outputDirectory: "dist"`, and catch-all SPA rewrite `/(.*) -> /index.html` (`L2-L10`).
  - Matches Vercel Root Directory = `frontend`.
- **[.env.example](file:///d:/coding/akinator_clone/.env.example) & [frontend/.env.example](file:///d:/coding/akinator_clone/frontend/.env.example):**
  - Variable names match backend (`backend.py:202-238`, `api.py:293-318`) and frontend (`api.ts:8`) code with zero secrets included.
- **[frontend/src/App.tsx](file:///d:/coding/akinator_clone/frontend/src/App.tsx) & [frontend/src/api.ts](file:///d:/coding/akinator_clone/frontend/src/api.ts):**
  - Every UI action maps 1-to-1 to the real FastAPI routes (`/api/game/start`, `/api/game/{id}`, `/answer`, `/guess`, `/undo`, `/failed-guess`, `/abandon`, `/api/entities/search`).
  - Engine answers (`1.0, 0.75, 0.5, 0.25, 0.0` at `App.tsx:35-41`) and distinguishing-question known answers (`1.0, 0.75, 0.25, 0.0` at `App.tsx:43-48`) match `api.py:55-66` and `api.py:98-111`.
  - Mobile RTL layout (`index.html:2`, `styles.css`), `sessionStorage` resume (`App.tsx:33, 86-97`), `404`/`410` recovery, and retry buttons are implemented.

---

## 6. Exact Manual Actions Required From the Owner

1. **Decide fate of legacy prototype files & tidy working tree:**
   - Confirm deleting parked `turso_client.py` and `tests/test_turso_client.py`, delete generated `frontend/tsconfig.tsbuildinfo`, fix Finding 3.1/3.2 if desired, and create a clean commit on `feature/milestone-4-fastapi-backend` before pushing.
2. **Create Turso Cloud database & token** (match location to Render region `frankfurt`, e.g., `--location fra` if available on your Turso plan):
   ```bash
   turso auth login
   turso db create akinator-web --location fra
   turso db show akinator-web --url
   turso db tokens create akinator-web
   ```
3. **Bootstrap & verify Turso Cloud schema and verified KB locally** (read-only from `database.db`):
   ```powershell
   $env:TURSO_DATABASE_URL="libsql://<your-db>.turso.io"
   $env:TURSO_AUTH_TOKEN="<your-token>"
   .\.venv\Scripts\python.exe turso_bootstrap.py --apply-schema --seed-from database.db
   ```
4. **Provision Render backend (`render.yaml`):**
   - Connect your GitHub repo on Render and set secret env vars (`TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `AKINATOR_CORS_ORIGINS`; add `TURSO_ALLOWED_BASE_HOSTS` only if staging shows a redirected Turso `base_url` host).
5. **Provision Vercel frontend (`frontend/`):**
   - Set Vercel **Root Directory** to `frontend` and add `VITE_API_BASE_URL=https://<your-render-service>.onrender.com`.
6. **Verify live phone gameplay & cross-origin headers** after both deploys finish.

---

## 7. Recommended Deployment Sequence

1. **Pre-commit cleanup (local):** Fix CORS middleware order (`api.py:418-464`) and non-JSON response check (`frontend/src/api.ts:40-54`); ignore `*.tsbuildinfo`; remove `frontend/tsconfig.tsbuildinfo`; remove or archive unused `turso_client.py` + `tests/test_turso_client.py`; run `py_compile`, full tests, `npm run build`, and protected DB hash checks; **commit and push branch**.
2. **Turso staging/DB setup:** Create Turso DB in Europe (`fra`), set `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` in shell, run `turso_bootstrap.py --apply-schema --seed-from database.db`, and confirm `Verification OK:` output (record whether any `TURSO_ALLOWED_BASE_HOSTS` is needed).
3. **Deploy Render backend:** Deploy blueprint/web service with `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, and temporary `AKINATOR_CORS_ORIGINS` (or update after Step 4). Confirm `GET https://<render-url>/health` returns `{"status":"ok"}`.
4. **Deploy Vercel frontend:** Import repo with Root Directory `frontend` and `VITE_API_BASE_URL=https://<render-url>`; deploy and capture exact `https://<vercel-app>.vercel.app` origin.
5. **Finalize CORS on Render:** Set `AKINATOR_CORS_ORIGINS=https://<vercel-app>.vercel.app` on Render (triggers redeploy/reload).
6. **Live E2E mobile verification:** Open Vercel URL on a phone browser and play through: Question -> Undo -> Wrong Guess continuation -> Win, and a second round -> Lose -> Failed-guess suggestion -> Completion; confirm session persists in Turso and `database.db` hash remains unchanged.
7. **Desktop verification:** Confirm offline `.\.venv\Scripts\python.exe main.py` continues operating independently against local `database_local_test.db`.

---

## 8. Files to Review or Clean Up Before the First Commit

### Current Git Working Tree (`feature/milestone-4-fastapi-backend` @ `44110b0`, 0 staged)
- **Modified (3):** `.gitignore`, `api.py`, `backend.py`
- **New Backend / Deployment / Docs (11):**
  `hrana_client.py`, `hrana_sql_client.py`, `turso_repositories.py`, `turso_bootstrap.py`, `render.yaml`, `.env.example`, `DEPLOYMENT.md`, `PROJECT_COMPLETION_STATUS.md`, `PRE_DEPLOYMENT_AUDIT.md`, plus 6 new test modules under `tests/` (`test_hrana_transport.py`, `test_hrana_sql_client.py`, `test_hrana_transactions.py`, `test_turso_backend_integration.py`, `test_turso_bootstrap.py`, `test_api_production_readiness.py`).
- **New Frontend Source & Config (12 to commit; `node_modules/` & `dist/` already gitignored):**
  `frontend/.env.example`, `frontend/index.html`, `frontend/package.json`, `frontend/package-lock.json` *(keep for deterministic Vercel builds)*, `frontend/tsconfig.json`, `frontend/vercel.json`, `frontend/vite.config.ts`, `frontend/src/App.tsx`, `frontend/src/api.ts`, `frontend/src/main.tsx`, `frontend/src/styles.css`, `frontend/src/types.ts`, `frontend/src/vite-env.d.ts`.

### Recommended Cleanup Before Committing
1. **`turso_client.py` and `tests/test_turso_client.py` (REMOVE):** Reference scan across all repository files confirms **zero** production or backend modules import `turso_client` or `turso_serverless`; `tests/test_turso_client.py:23` is its only code consumer (besides documentation references in `PROJECT_COMPLETION_STATUS.md`), and `turso-serverless` is not in `requirements.txt`. Leaving unused prototype code in the repo invites confusion after `hrana_client.py` / `hrana_sql_client.py` replaced it.
2. **`frontend/tsconfig.tsbuildinfo` (REMOVE + IGNORE):** Delete generated build-cache artifact and add `*.tsbuildinfo` to `.gitignore`.
3. **Line-ending consistency note:** Git warned on LF→CRLF normalization for `.gitignore`, `api.py`, and `backend.py`; inspect `git diff` once before committing to ensure clean diffs.
4. **Protected databases verified untouched:**
   - `database.db`: `FDF6E298A4D4A8BCBED23763E84DDD429AC50209542CC07B8A4DC4DD9E2E3946`
   - `database_backup.db`: `61D14E2582DAF02C45753AD2482C6F76B0375140D57C8B1BE556E16A5BE00222`
   - `database_before_v2.db`: `6203625338B5343607F3749B1E988CC55D0604AF7E42B0BAFEE142065BA0CF9C`
   - `database_local_test.db`: `8E9A31D9832938A76392B7769A3E00C89D7C701D21D9991EDA42103A7DEE1F64`

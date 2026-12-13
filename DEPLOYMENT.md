# Akinator Web MVP — Deployment Guide

This guide deploys the three components while keeping the offline Desktop Tkinter app and local `database.db` completely isolated:

1. **Database:** Turso Cloud (remote SQLite over Hrana v3 HTTPS)
2. **Backend API:** Render Web Service (`uvicorn api:app`) — supports Python + NumPy cleanly on the free tier and preserves in-process `KnowledgeBaseCache` across requests.
3. **Frontend Web App:** Vercel (`frontend/` React + Vite static SPA) — global CDN + HTTPS mobile delivery.

> Keep your Render backend region close to your Turso database primary region (e.g., Frankfurt / Europe or Virginia / US-East) so each round trip stays well within Turso's 5-second transaction limit.

---

## Step 1: Create & Bootstrap the Turso Cloud Database

1. Install Turso CLI and sign in:
   ```bash
   turso auth login
   ```
2. Create a dedicated production/staging database near your backend region:
   ```bash
   turso db create akinator-web
   turso db show akinator-web --url
   turso db tokens create akinator-web
   ```
3. Set the URL and token in your local shell environment (never commit secrets):
   ```powershell
   $env:TURSO_DATABASE_URL="libsql://your-db-name.turso.io"
   $env:TURSO_AUTH_TOKEN="your-token-here"
   ```
4. Apply the V4 schema, seed the verified Knowledge Base strictly read-only from `database.db`, and run non-destructive remote verification:
   ```powershell
   .\.venv\Scripts\python.exe turso_bootstrap.py --apply-schema --seed-from database.db --verify-only
   ```
   Confirm the output ends with `Verification OK:` showing `foreign_keys_enabled: True`, `foreign_key_violations: 0`, `rollback_verified: True`, and your expected entity/question/weight counts.

---

## Step 2: Deploy the FastAPI Backend on Render

1. Push your branch to GitHub (never commit `.env` files or secrets).
2. In Render Dashboard -> **New +** -> **Blueprint** (or **Web Service**):
   - Uses [render.yaml](render.yaml):
     - Build Command: `pip install -r requirements.txt`
     - Start Command: `uvicorn api:app --host 0.0.0.0 --port $PORT`
     - Health Check Path: `/health`
3. Set the secret environment variables in Render Dashboard:
   - `AKINATOR_ENV=production`
   - `AKINATOR_STORAGE_BACKEND=turso`
   - `TURSO_DATABASE_URL=<your libsql://... URL>`
   - `TURSO_AUTH_TOKEN=<your Turso token>`
   - `AKINATOR_CORS_ORIGINS=https://<your-vercel-domain>.vercel.app` (temporarily leave blank or add Vercel preview URL after Step 3, then redeploy/update)
4. Verify backend health once live:
   ```bash
   curl https://<your-render-service>.onrender.com/health
   # Expected: {"status":"ok"}
   ```

---

## Step 3: Deploy the Mobile Web Frontend on Vercel

1. In Vercel Dashboard -> **Add New Project** -> select your GitHub repository.
2. Set **Root Directory** to `frontend`.
   - Framework Preset: `Vite` (configured in `frontend/vercel.json`)
   - Build Command: `npm run build`
   - Output Directory: `dist`
3. Add Environment Variable in Vercel:
   - `VITE_API_BASE_URL=https://<your-render-service>.onrender.com`
4. Deploy and copy your live Vercel URL (`https://<your-app>.vercel.app`).
5. Return to Render Dashboard and confirm `AKINATOR_CORS_ORIGINS=https://<your-app>.vercel.app` matches your exact Vercel origin (including `https://`, no trailing slash).

---

## Step 4: Local Full-Stack Testing (Offline / Dev)

1. Start FastAPI backend against local test DB (`database_local_test.db` — never `database.db`):
   ```powershell
   .\.venv\Scripts\uvicorn.exe api:app --host 127.0.0.1 --port 8000
   ```
2. In a second terminal, start the Vite dev server (proxies `/api` and `/health` to `127.0.0.1:8000`):
   ```powershell
   cd frontend
   npm run dev
   ```
3. Open `http://127.0.0.1:5173` on desktop or mobile browser.

---

## Desktop Tkinter App (Preserved Offline Tool)

Run locally without Turso or internet connectivity:
```powershell
.\.venv\Scripts\python.exe main.py
```
Desktop gameplay uses `database_local_test.db` isolated from `database.db` and remote Turso.

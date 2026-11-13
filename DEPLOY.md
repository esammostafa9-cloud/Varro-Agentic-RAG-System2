# Deployment Guide

> **Built for your own machine first.** Varro RAG is made to run locally (`python -m app.demo` shows a ready-made team). If you do deploy it, two locks apply:
>
> - **An outer password.** With `ENVIRONMENT=production` the app refuses to start unless `APP_PASSWORD` is set (12 characters or more), and the browser asks for it before showing anything.
> - **Personal accounts.** Set `TEAM_MODE=true` so everyone also signs in as themselves, with a role in each workspace (viewer, member or manager) and private conversations. On first start the server prints a one-time setup code for the first admin. Without team mode, everyone who knows `APP_PASSWORD` is the admin and sees every document.
>
> Also add your domain to `ALLOWED_HOSTS` and `ALLOWED_ORIGINS`, and attach a persistent disk for `DATA_DIR`.

> **Behind a proxy** (Render, nginx, a load balancer), start uvicorn with `--proxy-headers --forwarded-allow-ips <the proxy's address or network>` (render.yaml already does), so sign-in limits count each visitor instead of the proxy. Never use `*`: a visitor could then write any address into `X-Forwarded-For`.

> **Privacy.** With Groq (or any hosted model), the passages a question retrieves and the question itself are sent to that provider; tell your users. Embeddings, search and storage stay on the server. Each person can download their own data from Settings; an admin can export a person's data and erase a deactivated account.

> **English only.** Documents mostly in another language are refused with a reason, and so are questions written mostly in another script (README, "Limitations"). Tell your users before they upload.

> **Back up.** Schedule `python -m app.backup create --out <a folder off this disk> --keep 14` nightly; it is safe while the app runs ([docs/OPERATIONS.md](docs/OPERATIONS.md#backups)). Set `SECRET_KEY` so saved API keys stay readable after a restore on another machine.

Read every step. Don't skip. Total time: ~25 minutes (most of it waiting on Render).

---

## Prerequisites

### 1. Get a Groq API key (2 minutes)

1. Go to https://console.groq.com
2. Sign up with GitHub or email (no credit card)
3. Click **API Keys** in the left sidebar
4. Create new key, name it `varro-rag`
5. **Copy the key immediately** — you can't see it again. The key looks like `gsk_...`.
6. Never paste it into a chat, commit it to GitHub, or share it.

### 2. Install local tools (5 minutes)

- **Python 3.11+** — https://python.org/downloads
- **Git** — https://git-scm.com/downloads
- **GitHub account** — https://github.com/signup
- **A code editor** — https://code.visualstudio.com

Verify:
```bash
python --version
git --version
```

---

## Step 1 — Run locally (10 minutes)

```bash
cd Varro-Agentic-RAG-System2

python -m venv .venv
source .venv/bin/activate                 # macOS/Linux
# .venv\Scripts\Activate.ps1              # Windows PowerShell

pip install --upgrade pip
pip install -r requirements.txt

cp .env.example .env                       # Windows: copy .env.example .env
# Edit .env, paste your Groq key

uvicorn app.main:app --reload
```

First startup downloads the embeddings model (~130MB). Wait until you see `Application startup complete`.

Open http://localhost:8000. Upload a PDF. Ask a question. If it works, move on.

---

## Step 2 — Push to GitHub (5 minutes)

```bash
git init
git add .
git commit -m "Initial commit"
```

**Sanity check — critical:**
```bash
git ls-files | grep .env
```
Must return nothing. If it shows `.env`:
```bash
git rm --cached .env
git commit -m "Remove accidentally tracked .env"
```

Create the repo:
1. https://github.com/new
2. Name: `Varro-Agentic-RAG-System2`
3. Public is fine (no secrets in code)
4. Don't add README/gitignore/license
5. Create

Push:
```bash
git remote add origin https://github.com/YOUR_USERNAME/Varro-Agentic-RAG-System2.git
git branch -M main
git push -u origin main
```

---

## Step 3 — Deploy to Render (10 minutes, mostly waiting)

1. https://render.com → sign up with GitHub
2. **New +** → **Web Service**
3. Connect your `Varro-Agentic-RAG-System2` repo
4. Render reads `render.yaml` and pre-fills settings. Verify plan is **Free**.
5. Scroll to **Environment Variables**. Add:
   - `GROQ_API_KEY` = your `gsk_...` key
   - `APP_PASSWORD` = a long passphrase only you know (12+ characters; the app won't start without it)
   - `TEAM_MODE` = `true`, so everyone signs in as themselves (the first start prints a one-time setup code in the logs: use it to create the admin)
   - `RERANK_MODEL` = `cross-encoder/ms-marco-MiniLM-L6-v2` on the free plan (the default reranker needs about 1.1 GB; see below)
   - `ALLOWED_ORIGINS` = leave blank for now
6. **Create Web Service**
7. First build takes 8-12 minutes. Watch the logs.

When you see `Your service is live`, copy the URL (looks like `https://varro-rag-xxxx.onrender.com`).

### Lock down CORS

1. Render dashboard → your service → **Environment**
2. Set `ALLOWED_ORIGINS` to your live URL (e.g. `https://varro-rag-xxxx.onrender.com`)
3. Save. Render auto-redeploys.

### Test the live site

Open your URL. Upload a PDF. Ask a question. Done.

---

## Notes on the free tier

- **Cold starts:** Render's free plan spins down after ~15 min idle. First request after sleep: 30-60s wake-up.
- **Persistent storage:** Free plan has ephemeral disk — vectors wipe on redeploy. Re-upload demo PDFs after each deploy.
- **Memory:** 512 MB, too little for the default reranker (`BAAI/bge-reranker-base`, about 1.1 GB). Use `RERANK_MODEL=cross-encoder/ms-marco-MiniLM-L6-v2` (about 90 MB, ranks somewhat worse: [docs/EVALUATION.md](docs/EVALUATION.md)), or `RERANK=false`. A paid plan with 2 GB or more runs the default.

$7/mo Starter plan removes cold starts and adds persistent disk if you need it.

---

## Future updates

```bash
git add .
git commit -m "your change"
git push
```
Render auto-deploys on every push to `main`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Build fails "no matching distribution" | Check `render.yaml` build command includes `pip install --upgrade pip` |
| App boots then crashes | Check Render logs. Usually a missing env var. |
| 401 from Groq | Wrong/expired API key. Generate new one, update Render env. |
| 429 rate limit on Groq | Hitting Groq's free tier. Wait a minute. |
| Uploads fail | Check browser console (F12) + Render logs. Usually CORS or rate limit. |
| CORS error in console | `ALLOWED_ORIGINS` doesn't match your URL. Edit, redeploy. |

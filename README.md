# EluInstnt

A desktop app for **lead generation and automated outreach** — scrape prospects, enrich them, research their business, generate on-brand emails/messages with AI, send and track replies, and keep a social feed warm with **AutoPP**. Runs locally as an Electron app backed by a Python API and PostgreSQL.

> AI text generation routes through a shared client with three interchangeable providers — **Ollama** (local, free), **Claude**, and **Gemini** — picked per task, with cost tracking and a monthly budget cap.

---

## Features

- **Leads dashboard** — scrape via Google Maps, import/export XLSX, dedupe, pipeline runs.
- **Enrichment & research** — website/sitemap crawl, email discovery + verification, per-industry research bundles.
- **Mailer** — multi-account SMTP send, open-tracking pixel, IMAP reply tracking, bulk send with throttling.
- **AI writers** — email writer, cover letters, WhatsApp messages, and the **Quirlbot** humanizer, all provider-routed.
- **AutoPP** — a daily client-attracting social-post engine. Generate fresh posts from live research (**auto**) or serve pre-written posts from an uploaded library (**manual**). Per-provider model picker + connection test.
- **FreeZoner** — business/profile analysis workflows.
- **Settings** — credentials, daily limits, AI configuration + usage dashboard, **encrypted API keys**, and full **database backup & restore**.

---

## Tech stack

| Layer       | Tech |
|-------------|------|
| Desktop     | Electron |
| Frontend    | React 18, Vite, React Router, Framer Motion, Recharts, Leaflet, lucide-react |
| Backend     | FastAPI, Uvicorn (Python 3.13) |
| Database    | PostgreSQL (via `asyncpg`) |
| AI          | Ollama (local) · Claude (`anthropic`) · Gemini (REST) |
| Scraping    | Playwright, BeautifulSoup, lxml |
| Email       | aiosmtplib (SMTP), aioimaplib (IMAP) |
| Security    | `cryptography` (Fernet / AES) for secrets at rest |

---

## Architecture

```
┌────────────────────┐     spawns     ┌──────────────────────┐      ┌──────────────┐
│  Electron (desktop)│ ─────────────▶ │  FastAPI backend     │ ───▶ │ PostgreSQL   │
│  React UI (Vite)   │ ◀── HTTP ────▶ │  127.0.0.1:8000      │      │              │
└────────────────────┘                │                      │      └──────────────┘
                                       │  workers/  routers/  │
                                       │     llm_client ──────┼──▶ Ollama / Claude / Gemini
                                       └──────────────────────┘
```

- The frontend talks to the backend over HTTP at `http://127.0.0.1:8000`.
- `workers/llm_client.py` resolves a provider+model **per task** from the `settings` table, calls it, logs cost/usage, and falls back to Ollama on failure.
- Schema is created/upgraded idempotently on startup (`db/schema.sql` + `db/migrations.py`).

---

## Prerequisites

- **Node.js** 18+ and **Yarn** (the repo uses Yarn PnP)
- **Python** 3.13 (a `.venv` is expected at the repo root)
- **PostgreSQL** 14+ running locally
- **Ollama** (optional, for free local generation) — https://ollama.com
- **API keys** (optional) — Claude (`console.anthropic.com`) and/or Gemini (`aistudio.google.com/apikey`), set from the **Settings** UI

---

## Setup

```bash
# 1. Frontend deps
yarn install

# 2. Backend deps (into the repo-root venv)
python3 -m venv .venv
./.venv/bin/python -m pip install -r backend/requirements.txt
./.venv/bin/python -m playwright install chromium   # for scraping

# 3. Database — create it (default name: eluinstnt)
createdb eluinstnt
# schema + migrations apply automatically on first backend start

# 4. (optional) Pull a local model for free generation
ollama pull qwen2.5:7b
```

### Configuration

Backend reads from environment variables (a `.env` in the repo root is loaded automatically).

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | `postgresql://postgres@localhost:5432/eluinstnt` | Postgres connection |
| `ANTHROPIC_API_KEY` | — | Claude key (or set it in Settings, stored encrypted) |
| `GEMINI_API_KEY` | — | Gemini key (or set it in Settings, stored encrypted) |
| `CLAUDE_MONTHLY_CAP_USD` / `GEMINI_MONTHLY_CAP_USD` | `25` | Soft monthly spend cap per provider |
| `ELU_SECRET_KEY` | — | Master encryption key (else a key file is generated, see below) |
| `ELU_SECRET_KEY_FILE` | `backend/.secret.key` | Path to the master key file |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_NAME` | `boltfusion@gmail.com` / `#Bolt1234` / `Bolt Fusion Admin` | Admin account created on first backend start (never overwritten afterwards) |

> **Sign-in**: the app opens on the public Home page (`/`). Every dashboard screen requires signing in at `/login`; the admin account above is seeded automatically on startup.

> **API keys are best set from the app**: Settings (and AutoPP → Settings) → paste the key → it is encrypted before being written to the database.

---

## Running (development)

```bash
yarn dev
```

This launches three processes concurrently: the **backend** (uvicorn `:8000`, auto-reload), the **frontend** (Vite `:5173`), and **Electron** once both are healthy.

Run pieces individually if needed:

```bash
yarn dev:backend     # FastAPI only
yarn dev:frontend    # Vite only
```

Health check: `GET http://127.0.0.1:8000/health`.

### Build a desktop package

```bash
yarn build           # vite build + electron-builder
```

---

## AutoPP — daily social-post engine

Open the **AutoPP** screen → **Settings**:

- **Generation source**
  - `auto` — writes a fresh, on-brand post using the LLM + live research (best-of-N + judge + refine).
  - `manual` — serves a random **un-posted** entry from your uploaded library, then marks it posted so it's never re-sent.
- **Manual library** — upload a JSON array of posts (`[{ "content": "...", "category": "...", "posted": "no" }]`); duplicates are skipped. Counts show Total / Posted / Remaining.
- **Content engine** — choose provider (`ollama` / `claude` / `gemini`) and a model from the dropdown.
- **Claude / Gemini API** — paste a key (stored encrypted), then **Test connection** for a live check.
- **Post mode** — `draft` (reviewable file) or publish via `make` / `ayrshare` / `official` (needs the relevant keys).
- **Schedule** — enable daily auto-posting at a chosen time; the background scheduler self-disables cleanly if disabled or unconfigured.

---

## Security — encrypted secrets at rest

API keys are encrypted with **Fernet (AES-128-CBC + HMAC)** before being stored, so a database dump or backup never exposes them in plaintext.

- The **master key** lives *outside* the database: `ELU_SECRET_KEY` env var, or an auto-generated `backend/.secret.key` (chmod `600`, git-ignored).
- Existing plaintext keys are migrated to ciphertext automatically on startup.
- **Keep the master key safe.** If it's lost, encrypted values can't be recovered — you simply re-enter the API keys. Back it up via **Settings → Backup & Restore → Encryption key → Export**.

> This protects secrets at rest (DB dumps, backups, casual inspection). It is not unbreakable: anyone with both the key file *and* the database on the same machine could decrypt. The protection comes from keeping the key file off any backup you share.

---

## Backup & Restore

**Settings → Backup & Restore** (requires PostgreSQL's `pg_dump` / `pg_restore` on the machine):

- **Export backup** — downloads a full, compressed `.dump` of the entire database (every table, schema + data).
- **Import backup** — restores from a `.dump` (**destructive** — replaces all current data; restart the app afterward).
- **Encryption key** — export/import the master key separately, so you can move backups between machines and still decrypt the stored API keys.

Restoring on a **new machine**: import the database backup **and** import the matching encryption key — then the encrypted API keys decrypt; otherwise just re-enter them.

---

## Project structure

```
.
├── electron/              # Electron main process
├── src/                   # React frontend
│   ├── screens/           # AutoPP, Settings, LeadsDashboard, Mailer, FreeZoner, Quirlbot, …
│   ├── components/        # Shared UI (Sidebar, modals, …)
│   └── api/client.js      # Typed-ish wrappers around the backend API
├── backend/
│   ├── main.py            # FastAPI app + lifespan (startup migrations, schedulers)
│   ├── config.py          # Branding/portfolio + env-derived config
│   ├── security.py        # Fernet encrypt/decrypt + master-key management
│   ├── routers/           # autopp.py, backup.py
│   ├── workers/           # llm_client, claude_client, gemini_client, ollama_client,
│   │   │                  # scraper, enrichers, mailer, pipeline, …
│   │   └── autopp/        # engine, content, research, library, scheduler, posters, images
│   └── db/                # connection.py, schema.sql, migrations.py
└── package.json           # Scripts + frontend deps
```

---

## Troubleshooting

- **Backend won't start** — check `DATABASE_URL` and that Postgres is running (`GET /db-test`).
- **Claude/Gemini "not connected"** — set the key in Settings and hit *Test connection*; check the monthly cap hasn't been hit.
- **AI falls back to Ollama** — a provider was unavailable (no key, over cap, or error). Make sure a local model is pulled (`ollama pull qwen2.5:7b`).
- **Backup buttons disabled** — `pg_dump` / `pg_restore` aren't on `PATH` (install the PostgreSQL client tools).
- **Scraping fails** — run `playwright install chromium`.

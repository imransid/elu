# EluInstnt — Developer Guide

> Quick-reference technical documentation for developers working on the project.

---

## Architecture Overview

```
┌─────────────────────────────────────────────────┐
│  Electron (Desktop Shell)                       │
│  ┌──────────────────────────────────────────┐   │
│  │  React + Vite (Renderer Process)         │   │
│  │  Port 5173 (dev) / file:// (prod)        │   │
│  │                                          │   │
│  │  ┌─────────┐ ┌──────────┐ ┌──────────┐  │   │
│  │  │ Screens │ │Components│ │ API Layer│  │   │
│  │  └─────────┘ └──────────┘ └──────────┘  │   │
│  └──────────────────┬───────────────────────┘   │
│                     │ HTTP (axios)              │
│  ┌──────────────────▼───────────────────────┐   │
│  │  Python FastAPI Backend                  │   │
│  │  Port 8000 (spawned as child process)    │   │
│  │                                          │   │
│  │  ┌─────────┐ ┌──────────┐ ┌──────────┐  │   │
│  │  │ Routes  │ │Scraper   │ │ Mailer   │  │   │
│  │  └─────────┘ └──────────┘ └──────────┘  │   │
│  └──────────────────┬───────────────────────┘   │
│                     │ asyncpg                   │
│  ┌──────────────────▼───────────────────────┐   │
│  │  PostgreSQL Database                     │   │
│  │  5 tables: leads, emails,                │   │
│  │  website_analysis, pipeline_runs,        │   │
│  │  settings                                │   │
│  └──────────────────────────────────────────┘   │
│                                                 │
│  ┌──────────────────────────────────────────┐   │
│  │  Ollama (Local LLM)                      │   │
│  │  Port 11434 — llama3.2:3b                │   │
│  └──────────────────────────────────────────┘   │
└─────────────────────────────────────────────────┘
```

---

## Tech Stack

| Layer | Technology | Version |
|-------|-----------|---------|
| Desktop Shell | Electron | 35.x |
| Frontend | React | 19.x |
| Build Tool | Vite | 7.x |
| CSS | Tailwind CSS v4 + Vanilla CSS | 4.x |
| Animations | Framer Motion | 12.x |
| Icons | Lucide React | — |
| Charts | Recharts | 2.x |
| Maps | Leaflet + React-Leaflet | 1.9 / 5.0 |
| HTTP Client | Axios | 1.7 |
| Routing | React Router DOM | 7.x |
| Backend | Python FastAPI | 0.115 |
| ASGI Server | Uvicorn | 0.30 |
| Database Driver | asyncpg | 0.30 |
| Database | PostgreSQL | 14+ |
| Local AI | Ollama (llama3.2:3b) | latest |
| Scraping | Playwright + BeautifulSoup4 | — |
| Email Send | aiosmtplib | 3.0 |
| Email Track | aioimaplib | 1.1 |

---

## Project Structure

```
elu/
├── .env                    # Environment variables (DB, Gmail, Ollama)
├── package.json            # Node dependencies + Electron builder config
├── vite.config.js          # Vite config (React + Tailwind plugins)
├── index.html              # HTML entry point
│
├── electron/               # Electron main process
│   ├── main.js             # App lifecycle, window creation, Python spawn
│   ├── preload.js          # Context bridge (window.electronAPI)
│   └── ipc-handlers.js     # IPC handlers (app info, file dialog, etc.)
│
├── src/                    # React frontend (renderer process)
│   ├── main.jsx            # React DOM mount point
│   ├── App.jsx             # Root component, router, splash logic
│   ├── api/
│   │   └── client.js       # Axios HTTP client for FastAPI backend
│   ├── components/
│   │   ├── Sidebar.jsx     # Navigation sidebar (Linear-style)
│   │   ├── MapView.jsx     # Leaflet map with dark tiles
│   │   ├── LeadsTable.jsx  # Reusable leads table component
│   │   └── EmailApprovalModal.jsx  # Test email approval gate
│   ├── screens/
│   │   ├── Splash.jsx      # Boot splash screen
│   │   ├── MapPicker.jsx   # Location + business type selector
│   │   ├── PipelineLive.jsx # Real-time pipeline progress
│   │   ├── LeadsDashboard.jsx # Main leads table with stats
│   │   ├── LeadDetail.jsx  # Single lead detail view
│   │   ├── Stats.jsx       # Analytics charts
│   │   └── Settings.jsx    # App configuration
│   └── styles/
│       └── globals.css     # Design system (tokens, components, animations)
│
├── backend/                # Python FastAPI backend
│   ├── main.py             # FastAPI app, all routes
│   ├── requirements.txt    # Python dependencies
│   ├── __init__.py
│   └── db/
│       ├── connection.py   # asyncpg connection pool manager
│       ├── schema.sql      # Full database schema (5 tables)
│       └── __init__.py
│
└── dist/                   # Vite build output (production)
```

---

## Running for Development

```bash
# Terminal 1: Start everything (Vite + Electron + Python backend)
yarn dev

# Terminal 2: Ensure Ollama is running
ollama serve

# Terminal 3: Ensure PostgreSQL is running
brew services start postgresql@15
```

The `yarn dev` command uses `concurrently` to run:
1. `vite` — Frontend dev server on port 5173
2. `wait-on http://localhost:5173 && electron .` — Electron after Vite is ready

Electron's `main.js` then spawns `python3 -m uvicorn main:app` as a child process on port 8000.

---

## Backend API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/` | Welcome / status check |
| `GET` | `/health` | Health check (frontend polls on startup) |
| `GET` | `/db-test` | Test DB connection, list tables, row counts |
| `GET` | `/api/stats` | Dashboard stats (leads, emails, reply rate) |
| `GET` | `/api/leads?page=&per_page=&status=&country=&business_type=&search=` | Paginated leads with filters |
| `GET` | `/api/leads/:id` | Single lead detail + analysis + emails |
| `DELETE` | `/api/leads/:id` | Delete lead (cascades to analysis + emails) |
| `GET` | `/api/pipeline-runs` | All pipeline runs (newest first, limit 50) |
| `GET` | `/api/pipeline-runs/:id` | Single run + its leads |
| `POST` | `/api/pipeline/start` | Start new pipeline `{location, business_type}` |
| `POST` | `/api/pipeline/:id/cancel` | Cancel running pipeline |
| `GET` | `/api/settings` | Get all settings as key-value dict |
| `PUT` | `/api/settings/:key` | Upsert setting `{value: any}` |
| `POST` | `/api/emails/:id/test-send` | Send test email (approval gate) |
| `POST` | `/api/pipeline/:id/approve-send` | Approve bulk send after test |

---

## Database Schema

5 tables, 2 custom enums:

```sql
-- Enums
email_status: draft → sent → opened → replied → bounced → failed
pipeline_status: running → paused → completed → cancelled → failed

-- Tables
leads (id, name, business_name, website, phone, email, address, country, city, business_type, source, pipeline_run_id, created_at, updated_at)
website_analysis (id, lead_id FK, pages_crawled JSONB, problems JSONB, opportunities JSONB, raw_content, analyzed_at)
emails (id, lead_id FK, subject, body, status, message_id, tracking_pixel_id, sent_at, opened_at, replied_at, created_at)
pipeline_runs (id, location, business_type, status, leads_scraped, leads_analyzed, emails_sent, started_at, finished_at)
settings (id, key UNIQUE, value JSONB)
```

All foreign keys use `ON DELETE CASCADE`.

---

## Frontend Routes

| Path | Component | Description |
|------|-----------|-------------|
| `/` | `LeadsDashboard` | Home / leads list |
| `/leads` | `LeadsDashboard` | Same as home |
| `/leads/:id` | `LeadDetail` | Lead detail with tabs |
| `/pipeline/new` | `MapPicker` | Map + business type selector |
| `/pipeline/:id` | `PipelineLive` | Live pipeline progress |
| `/settings` | `Settings` | App configuration |
| `/stats` | `Stats` | Analytics charts |

All screens are **lazy-loaded** via `React.lazy()` for smaller initial bundle.

---

## Electron IPC Bridge

The preload script exposes `window.electronAPI` with:

| Method | Type | Description |
|--------|------|-------------|
| `getAppInfo()` | invoke | Returns `{name, version, platform, arch}` |
| `getBackendStatus()` | invoke | Checks `/health` endpoint |
| `minimizeWindow()` | send | Minimize window |
| `maximizeWindow()` | send | Toggle maximize |
| `closeWindow()` | send | Close window |
| `onShortcut(callback)` | listener | Keyboard shortcut events |
| `openFileDialog(options)` | invoke | Native file picker |
| `showNotification(title, body)` | send | Native OS notification |

---

## Design System

All design tokens live in `src/styles/globals.css` under `@theme`:

- **Brand colors**: Deep purple scale (`#6d28d9` primary)
- **Surface colors**: 8-shade dark scale (`#07070d` → `#3a3a55`)
- **Text colors**: 4-tier hierarchy (primary → muted)
- **CSS classes**: `.glass-card`, `.btn-*`, `.input`, `.select`, `.badge-*`, `.data-table`, `.skeleton`
- **Font**: Inter (loaded from Google Fonts)

---

## Building for Production

```bash
yarn build
```

This runs:
1. `vite build` → outputs optimized frontend to `dist/`
2. `electron-builder` → packages as macOS `.dmg`

Build config is in `package.json` under `"build"`:
- App ID: `com.eluinstnt.app`
- Target: `dmg`
- Bundled directories: `dist/`, `electron/`, `backend/`

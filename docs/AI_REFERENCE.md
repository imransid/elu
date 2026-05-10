# EluInstnt — AI Full Project Reference

> **Purpose:** Complete project specification for AI assistants. Read this doc to understand every detail before making any changes.
> **Last updated:** April 2026 | **Version:** 1.2.0

---

## 1. PROJECT IDENTITY

- **Name:** EluInstnt
- **Tagline:** Local AI-powered lead generation and cold outreach
- **Type:** macOS Desktop Application
- **Target Hardware:** Apple Silicon (M2, 8GB RAM)
- **Cost Model:** Zero-cost, fully local, no cloud APIs

---

## 2. BUSINESS PURPOSE

EluInstnt automates B2B sales prospecting:

1. User picks a **city** + **business type** (e.g., "London" + "Dentist")
2. System **scrapes** Google Maps & Yellow Pages for businesses
3. System **crawls** each business website
4. Local AI (Ollama) **analyzes** the website for problems & opportunities
5. Local AI **writes personalized cold emails** based on analysis
6. System sends a **test email** to user first (approval gate)
7. After approval, system **bulk-sends** emails with randomized delays
8. System **tracks** opens (pixel) and replies (IMAP)
9. User monitors everything via **real-time dashboard**

---

## 3. ARCHITECTURE

```
Electron Main Process (Node.js)
  ├── Spawns Python FastAPI backend (child process, port 8000)
  ├── Creates BrowserWindow (loads Vite dev server or dist/)
  ├── Registers global keyboard shortcuts (⌘N, ⌘K, ⌘,)
  └── IPC handlers (app info, file dialog, notifications)

React Frontend (Renderer Process)
  ├── Vite dev server on port 5173
  ├── Communicates with backend via HTTP (axios → localhost:8000)
  ├── Communicates with Electron via window.electronAPI (IPC bridge)
  └── 7 screens, 4 components, 1 API client module

Python FastAPI Backend (port 8000)
  ├── asyncpg connection pool → PostgreSQL
  ├── workers/scraper.py → httpx → Nominatim + Overpass (✅ real, OSM businesses)
  ├── workers/pipeline.py → asyncio background task per pipeline run
  ├── workers/registry.py → in-process registry for cancellation
  ├── Playwright + BS4 → planned for website-content crawl (❌ TODO)
  ├── httpx → Ollama API on localhost:11434 (❌ TODO)
  ├── aiosmtplib → Gmail SMTP sending (❌ TODO, route is stubbed)
  └── aioimaplib → Gmail IMAP reply tracking (❌ TODO)

PostgreSQL Database
  ├── 5 tables: leads, website_analysis, emails, pipeline_runs, settings
  ├── 2 enums: email_status, pipeline_status
  └── 12 indexes for performance

Ollama (Local LLM)
  └── llama3.2:3b model on port 11434
```

---

## 4. COMPLETE FILE MAP

### Root Files

| File | Purpose |
|------|---------|
| `package.json` | Node deps, scripts (`dev`, `build`), electron-builder config |
| `vite.config.js` | Vite + React + Tailwind v4 plugins, base `./` for Electron file:// |
| `index.html` | HTML entry, loads Google Fonts (Inter), Leaflet CSS |
| `.env` | DATABASE_URL, GMAIL_*, OLLAMA_*, rate limits |
| `.gitignore` | Standard ignores |
| `yarn.lock` | Yarn v4 lockfile |

### `electron/` — Electron Main Process (3 files)

#### `electron/main.js` (234 lines)
- **`startPythonBackend()`** — Spawns `python3 -m uvicorn main:app --host 127.0.0.1 --port 8000` from `backend/` dir. Pipes stdout/stderr to console. In production uses `process.resourcesPath`.
- **`stopPythonBackend()`** — Sends SIGTERM, force SIGKILL after 5s.
- **`createWindow()`** — 1400×900, minSize 1024×700, `titleBarStyle: 'hiddenInset'`, traffic lights at (16,16), bg `#0a0a0f`, preload script, `contextIsolation: true`, `nodeIntegration: false`. Dev mode loads `localhost:5173` + opens DevTools detached. Prod loads `dist/index.html`.
- **`registerShortcuts()`** — `⌘N` → `new-pipeline`, `⌘K` → `search-leads`, `⌘,` → `open-settings`. Sends via `webContents.send('shortcut', action)`.
- **Lifecycle** — `app.whenReady()`: start backend → create window → register shortcuts → setup IPC. `before-quit`: unregister shortcuts + stop backend.

#### `electron/preload.cjs`
- **Filename is `.cjs`** (not `.js`) so CommonJS `require('electron')` works in this `"type":"module"` project. `electron/main.js` references it as `path.join(__dirname, 'preload.cjs')`.
- Uses `contextBridge.exposeInMainWorld('electronAPI', {...})`.
- Exposes: `getAppInfo()`, `getBackendStatus()`, `minimizeWindow()`, `maximizeWindow()`, `closeWindow()`, `onShortcut(callback)`, `openFileDialog(options)`, `showNotification(title, body)`.
- `onShortcut` returns a cleanup function that calls `removeAllListeners`.

#### `scripts/run-electron.mjs` (custom Electron launcher)
- Wraps the `electron` binary with a sanitized environment so Cursor's terminal doesn't crash the app with SIGTRAP / EXC_BREAKPOINT.
- Strips `ELECTRON_RUN_AS_NODE` and any `--inspect*` / `--debug*` flags from `NODE_OPTIONS` before spawning Electron.
- If `.pnp.cjs` exists at the project root, sets `NODE_OPTIONS=-r .pnp.cjs` (CJS hook only — explicitly **does not** forward `--experimental-loader …/.pnp.loader.mjs`, which is incompatible with Electron's embedded Node).
- `package.json` `dev` and `dev:electron` scripts invoke this via `yarn node ./scripts/run-electron.mjs`.

#### `electron/ipc-handlers.js` (91 lines)
- `get-app-info` — Returns `{name, version, platform, arch}`.
- `get-backend-status` — Fetches `http://127.0.0.1:8000/health`, returns `{status: 'running'|'error'|'starting'}`.
- `window-minimize/maximize/close` — Standard window controls.
- `open-file-dialog` — Uses `dialog.showOpenDialog()`.
- `show-notification` — Creates native `Notification`.

### `src/` — React Frontend

#### `src/main.jsx` (18 lines)
- Mounts `<App />` in `<StrictMode>` to `#root`.
- Imports `styles/globals.css`.

#### `src/App.jsx`
- **Lazy loads** all 7 screens via `React.lazy()`.
- **Wrapped in `<ErrorBoundary>`** (top-level) so a render-time exception in any screen shows a recoverable error card with a "Reload App" button instead of white-screening.
- **`AppContent`** component:
  - Polls `/health` every 500ms (max 60 attempts = 30s).
  - Shows `<Splash ready={backendReady} />` until backend responds.
  - After ready: waits 800ms, hides splash, navigates to `/`.
  - Listens for `window.electronAPI.onShortcut()` — handles `new-pipeline`, `search-leads`, `open-settings`.
- **Layout**: `<div class="app-drag-region" />` + `<div class="app-layout">` containing `<Sidebar />` + `<main class="app-main">` with `<AnimatePresence>` wrapped routes.
- **Routes**: `/` and `/leads` → LeadsDashboard, `/leads/:id` → LeadDetail, `/pipeline/new` → MapPicker, `/pipeline/:id` → PipelineLive, `/settings` → Settings, `/stats` → Stats.

#### `src/api/client.js`
- Base URL: `http://127.0.0.1:8000`, timeout: 30s.
- **Exported functions:**
  - `checkHealth()` → `GET /health`
  - `testDatabase()` → `GET /db-test`
  - `getStats()` → `GET /api/stats`
  - `getWeeklyStats()` → `GET /api/stats/weekly` (drives the weekly chart on the Stats screen)
  - `getLeads(params)` → `GET /api/leads` with query params
  - `getLeadDetail(id)` → `GET /api/leads/:id`
  - `deleteLead(id)` → `DELETE /api/leads/:id`
  - `getPipelineRuns()` → `GET /api/pipeline-runs`
  - `getPipelineRun(id)` → `GET /api/pipeline-runs/:id`
  - `startPipeline(location, businessType)` → `POST /api/pipeline/start`
  - `cancelPipeline(id)` → `POST /api/pipeline/:id/cancel`
  - `getSettings()` → `GET /api/settings`
  - `updateSetting(key, value)` → `PUT /api/settings/:key`
  - `sendTestEmail(emailId)` → `POST /api/emails/:id/test-send`  *(stub on backend)*
  - `approveBulkSend(runId)` → `POST /api/pipeline/:id/approve-send`  *(stub on backend)*
- Error interceptor logs `[EluInstnt API] Error: ...` and re-throws.

#### `src/components/Sidebar.jsx`
- **NAV_ITEMS**: Leads (`/leads`), New Pipeline (`/pipeline/new`, `⌘N`), Analytics (`/stats`).
- **BOTTOM_ITEMS**: Settings (`/settings`, `⌘,`).
- Active state: purple indicator bar (3px wide, `layoutId="sidebar-indicator"` for Framer Motion animation).
- "New Pipeline" stays active for **any `/pipeline/*` route** so it remains highlighted while a pipeline (`/pipeline/:id`) is running.
- Brand header: Zap icon + "EluInstnt" + "Lead Engine" subtitle.
- Hover effects via inline `onMouseEnter/Leave` style changes.

#### `src/components/MapView.jsx`
- Leaflet map, center `[40, -20]`, zoom 3, dark tiles from CartoDB (`dark_all`).
- Custom marker: 24px brand-colored circle (`var(--color-brand-500)`) with white border.
- Click handler:
  - **Calls `onLocationSelect` immediately** with `{lat, lng, city: "Locating…", resolving: true}` so the UI never feels frozen.
  - Then runs reverse geocoding via Nominatim with an `AbortController` and 6-second timeout. Updates parent again with `{city, country, state, displayName, resolving: false}` when resolved (or a graceful fallback on timeout/error).
- **`gotoLocation(lat, lng, meta)`** exposed via `useImperativeHandle` so `MapPicker`'s search box can drive the map programmatically without the parent reaching into Leaflet.
- **`ResizeObserver`** on the container calls `map.invalidateSize()` after layout, fixing tile rendering inside flex containers and after sidebar transitions.

#### `src/components/ErrorBoundary.jsx`
- React class `Component` (only place we use a class) with `getDerivedStateFromError` + `componentDidCatch`.
- Renders an error card with the message, a `<pre>` of the error, and a "Reload App" button.
- Logs the error to the console (devtools) so devs can inspect; production builds would forward this to a crash reporter.

#### `src/components/LeadsTable.jsx` (67 lines)
- Reusable table with columns: Business, Contact, Email, Location, Status.
- Skeleton loading state, empty state message, animated row entry.
- Rows navigate to `/leads/:id` on click.

#### `src/components/EmailApprovalModal.jsx` (108 lines)
- Backdrop with blur + centered modal.
- Shows: test email recipient, email subject/body preview, warning message.
- Two actions: "Cancel Pipeline" (btn-danger) and "Continue Sending" (btn-primary).

#### `src/screens/Splash.jsx` (131 lines)
- Centered layout with radial gradient glow (purple).
- Animated Zap icon in gradient box.
- "EluInstnt" title + "AI-Powered Lead Generation" subtitle.
- Status: spinning Loader2 + "Starting backend..." OR green dot + "Ready".

#### `src/screens/MapPicker.jsx`
- Left: Leaflet map (flex: 1) with **floating city-search box** overlaying the top of the map. Right: 320px controls panel.
- **Search**: Nominatim forward geocode; results dropdown lets the user pick a city; selection drives the map via `MapView`'s `gotoLocation` ref.
- Location card shows city, country, coordinates. Shows a `Loader2` spinner + "Locating…" while reverse geocoding is in flight.
- Business type dropdown: 26 options (Dentist through Spa) — **must match the keys in `backend/workers/scraper.py::BUSINESS_TYPE_FILTERS` for OSM tag mapping to work**.
- Start Pipeline button is `disabled` until both location and business type are set; calls `startPipeline(locationStr, businessType)` and navigates to `/pipeline/:run_id`.
- Tips panel at bottom (now mentions search).

#### `src/screens/PipelineLive.jsx`
- Polls `getPipelineRun(id)` every **1.5 seconds** while `status === 'running'`. **Auto-stops the interval** once the run reaches a terminal state (`completed`, `cancelled`, `failed`) — no more wasted requests after the run is over.
- Uses a `fetchIdRef` counter to ignore stale responses from out-of-order requests.
- 4-stage progress bar: Scraping → Analyzing → Writing → Sending.
- Stage icons: Search, Brain, Mail, Send. Active stage shows spinning Loader2.
- Stats cards: Scraped (blue), Analyzed (purple), Sent (green).
- Leads table columns: Business, Email, Phone, Website. Animated row entry (capped delay so a 100-row table doesn't stagger forever).
- Cancel button (red) when status is `running`. Status badges for completed/cancelled/failed.

#### `src/screens/LeadsDashboard.jsx`
- Stats bar: Total Leads, Sent Today, Reply Rate, Active Pipelines. Auto-refreshes every 30s.
- Search input with **300ms debounce**. Filter changes (`debouncedSearch`, `statusFilter`) automatically reset to `page=1` via a dedicated `useEffect`.
- **Stale-response guard** via `fetchIdRef`: a slower previous fetch can't overwrite the latest results. Eliminates the previous double-fetch on mount.
- Status filter dropdown (Draft/Sent/Opened/Replied/Bounced).
- Data table: Business, Contact, Email, Location, Type, Status, Date.
- Pagination: 25 per page with Prev/Next and page counter.
- Skeleton loading (8 rows × 7 cols).

#### `src/screens/LeadDetail.jsx` (145 lines)
- Header: business name, city/country, business type. Buttons: Re-analyze, Delete.
- 3 tabs: Overview, Analysis (with count badge), Emails (with count badge).
- **Overview**: 2×2 grid of Website, Email, Phone, Address cards.
- **Analysis**: Problems list (red left border) + Opportunities list (green left border). Each item has title + description.
- **Emails**: Cards with subject, body, status badge, sent date.

#### `src/screens/Settings.jsx` (139 lines)
- Max width 640px, scrollable.
- 4 sections with icons: Email Configuration (Mail), Sending Limits (Clock), AI Configuration (Brain), Database (Database).
- Fields: gmail_email, gmail_app_password, daily_send_limit, min/max send delay, min/max scrape delay, ollama_model.
- Save iterates all form keys and calls `updateSetting(key, value)` for each (skips gmail fields).
- DB test button: calls `testDatabase()`, shows Connected/Failed status.

#### `src/screens/Stats.jsx`
- Weekly Activity: Recharts BarChart fed by **real `/api/stats/weekly`** data with 4 series (Scraped/Sent/Opened/Replied). Falls back to a 7-day zeroed skeleton if the endpoint hasn't responded yet.
- Email Breakdown: Recharts PieChart (Draft/Sent/Replied) with donut style. "Draft" is computed as `total_leads - total_emails_sent` (clamped ≥ 0).
- Chart colors: `['#6d28d9', '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#06b6d4']`.
- Custom tooltip component matching dark theme.
- Summary stats row at bottom.

#### `src/styles/globals.css` (394 lines)
- **Design Tokens** (`@theme`):
  - Brand: 10-shade purple (`brand-50` through `brand-900`), primary `#6d28d9`
  - Accents: blue `#3b82f6`, green `#10b981`, amber `#f59e0b`, red `#ef4444`, cyan `#06b6d4`
  - Surfaces: 8-shade dark scale `#07070d` → `#3a3a55`
  - Text: primary `#f0f0f5`, secondary `#9d9db5`, tertiary `#6b6b85`, muted `#4a4a62`
  - Font: `'Inter', -apple-system, ...`
  - Radii: sm 6px, md 10px, lg 14px, xl 20px
  - Shadows: sm, md, lg, glow (purple)
- **Base**: box-sizing reset, 14px font-size, antialiased, body bg `surface-50`, overflow hidden
- **Drag region**: `.app-drag-region` 38px fixed top, `-webkit-app-region: drag`
- **Layout**: `.app-layout` flex 100vh, `.app-sidebar` 240px fixed, `.app-main` flex: 1
- **Components**: `.glass-card`, `.btn` (primary/secondary/ghost/danger), `.input`, `.select`, `.badge-*` (8 variants), `.data-table`, `.skeleton`
- **Animations**: `pulse-glow`, `shimmer` (for skeleton loading)
- **Leaflet overrides**: dark bg, brightness/contrast filter on tiles, dark zoom controls

### `backend/` — Python FastAPI Backend

#### `backend/main.py`
- **Lifespan**: `init_db()` on startup; on shutdown `task_registry.cancel_all()` then `close_db()` so no orphan pipeline tasks outlive the DB pool.
- **CORS**: Allow all origins/methods/headers (safe for local app).
- **Helpers**: `serialize_row(dict)` and `serialize_rows(list)` convert datetime→isoformat.
- **Pydantic body models**: `StartPipelineBody { location: str, business_type: str }`.
- **Routes implemented:**
  - `GET /` — Welcome JSON
  - `GET /health` — `{status: "healthy", timestamp}`
  - `GET /db-test` — Tests connectivity, lists tables, counts rows
  - `GET /api/stats` — Total leads, emails today, reply rate, active pipelines, recent runs (limit 10)
  - `GET /api/stats/weekly` — Per-day series for the last 7 days. Uses `generate_series` so days with zero activity still appear. Returns `{series: [{day, label, sent, opened, replied, scraped}]}`.
  - `GET /api/leads` — Paginated (default 25), filters: status, country, business_type, search (ILIKE). Uses LATERAL joins for latest email status and analysis existence.
  - `GET /api/leads/:id` — Lead + analysis (latest) + all emails
  - `DELETE /api/leads/:id` — Cascade delete
  - `GET /api/pipeline-runs` — All runs, newest first, limit 50
  - `GET /api/pipeline-runs/:id` — Single run + its leads
  - `GET /api/settings` — All settings as key→value dict
  - `PUT /api/settings/:key` — Upsert with `ON CONFLICT DO UPDATE`
  - `POST /api/pipeline/start` — Inserts a `pipeline_runs` row in `running` state and calls `pipeline_worker.spawn(run_id, location, business_type)` to kick off the OSM scrape worker. Returns `{run_id, run}`.
  - `POST /api/pipeline/:id/cancel` — Flips `pipeline_runs.status` to `cancelled` (sets `finished_at`) and calls `task_registry.cancel(run_id)` to stop the asyncio task in flight.
- **Routes stubbed** (return 200 with placeholder JSON; no real send happens yet):
  - `POST /api/emails/:id/test-send` — Will use `aiosmtplib` against Gmail SMTP.
  - `POST /api/pipeline/:id/approve-send` — Will trigger bulk send with delays from `settings`.
- **Run**: `uvicorn main:app --host 127.0.0.1 --port 8000 --reload`

#### `backend/workers/` — Background pipeline workers

##### `backend/workers/__init__.py`
- Marker module; exports the `workers` package.

##### `backend/workers/scraper.py`
- **Pure I/O scraper** for OpenStreetMap. No Playwright. No browser. Uses `httpx.AsyncClient`.
- **`resolve_location(query)`** → calls Nominatim `/search`, returns a `ResolvedLocation` (display_name, city, country, bbox).
- **`build_overpass_query(loc, business_type, hard_cap=200)`** → builds Overpass QL `nwr[...]` query against the bbox. Supports OR-ing multiple OSM tag filters per business type.
- **`overpass_fetch(query)`** → POSTs to Overpass with **3 mirror fallbacks**: `overpass-api.de`, `overpass.kumi.systems`, `lz4.overpass-api.de`. Tries each in order on failure.
- **`normalize_element(element, loc)`** → maps an OSM element's `tags` to an `OsmBusiness` dataclass: extracts `name|operator|brand`, `contact:website|website|url`, `contact:phone|phone|contact:mobile`, `contact:email|email`, formatted address from `addr:*` tags. Skips elements without a name.
- **`scrape_businesses(location, business_type, max_results=200)`** → high-level entry point used by the orchestrator. Returns `(ResolvedLocation, list[OsmBusiness])`.
- **`BUSINESS_TYPE_FILTERS`** — dict mapping 25+ supported business types (dentist, plumber, restaurant, electrician, lawyer, accountant, real estate agent, auto repair, gym, hair salon, chiropractor, veterinarian, photographer, landscaper, roofing, hvac, cleaning service, pest control, insurance agent, financial advisor, marketing agency, web design, florist, bakery, coffee shop, spa) to one or more Overpass filter fragments. Unknown types fall back to a name-regex filter.
- **`iter_with_delay(items, min_sec, max_sec)`** — async generator that yields items with randomized `asyncio.sleep` between them, used by the orchestrator to pace inserts (and to make cancellation responsive).

##### `backend/workers/registry.py`
- Process-local registry: `_tasks: Dict[int, asyncio.Task]` keyed by `run_id`.
- **`register(run_id, task)`** — store the task; auto-removed on completion via `add_done_callback`.
- **`cancel(run_id) -> bool`** — calls `task.cancel()` if a task is registered for that run.
- **`cancel_all()`** — best-effort cancellation of every registered task (called on app shutdown so we don't orphan workers past `close_db()`).
- **`active_run_ids()`** — list of currently-running run IDs.
- Single-process design (uvicorn local desktop app). Swap for Redis pub/sub if we ever scale horizontally.

##### `backend/workers/pipeline.py`
- **`run_pipeline(run_id, location, business_type)`** — top-level coroutine:
  1. Calls `scrape_businesses(...)`. If the location can't be resolved, marks the run `failed`. If no businesses match, marks `completed`.
  2. Reads scrape delay bounds from `settings` (clamped to ≤2s for local UX) and iterates results via `iter_with_delay`.
  3. Before every insert, re-reads `pipeline_runs.status`; aborts if it's `cancelled` / `failed` / missing.
  4. `INSERT INTO leads (..., source='openstreetmap', pipeline_run_id=$N)` and `UPDATE pipeline_runs SET leads_scraped = leads_scraped + 1`.
  5. On normal completion sets `status='completed', finished_at=NOW()`.
  6. Catches `asyncio.CancelledError` to write `status='cancelled'` then re-raises.
  7. Catches any other exception to write `status='failed'`.
- **`spawn(run_id, location, business_type)`** — creates the asyncio task and registers it. This is what `POST /api/pipeline/start` calls.

#### `backend/db/connection.py` (149 lines)
- Global `_pool: Optional[asyncpg.Pool]`.
- `init_db()` — Creates pool: `min_size=2, max_size=10, command_timeout=30`. Tests with `SELECT version()`.
- `close_db()` — Closes pool, sets to None.
- `fetch_all(query, *args)` → `list[dict]`
- `fetch_one(query, *args)` → `dict | None`
- `execute(query, *args)` → status string (e.g., `"DELETE 0"`)
- `execute_returning(query, *args)` → `dict | None`
- DB URL from env: `DATABASE_URL` default `postgresql://postgres@localhost:5432/eluinstnt`

#### `backend/db/schema.sql` (153 lines)
- **Enums:**
  - `email_status`: draft, sent, opened, replied, bounced, failed
  - `pipeline_status`: running, paused, completed, cancelled, failed
- **Tables:**
  - `leads`: id SERIAL PK, name, business_name NOT NULL, website, phone, email, address, country, city, business_type, source DEFAULT 'google_maps', pipeline_run_id, created_at, updated_at
  - `website_analysis`: id SERIAL PK, lead_id FK→leads CASCADE, pages_crawled JSONB, problems JSONB, opportunities JSONB, raw_content TEXT, analyzed_at
  - `emails`: id SERIAL PK, lead_id FK→leads CASCADE, subject NOT NULL, body NOT NULL, status email_status DEFAULT 'draft', message_id, tracking_pixel_id, sent_at, opened_at, replied_at, created_at
  - `pipeline_runs`: id SERIAL PK, location NOT NULL, business_type NOT NULL, status pipeline_status DEFAULT 'running', leads_scraped/analyzed/emails_sent DEFAULT 0, started_at, finished_at
  - `settings`: id SERIAL PK, key UNIQUE NOT NULL, value JSONB NOT NULL
- **Indexes** (12): leads(created_at DESC, country, business_type, pipeline_run_id), analysis(lead_id), emails(lead_id, status, created_at DESC, tracking_pixel_id), pipeline_runs(started_at DESC, status)
- **Default settings**: daily_send_limit=100, delays, ollama_model="llama3.2:3b", tracking_enabled=true

#### `backend/requirements.txt` (35 lines)
- fastapi 0.115, uvicorn 0.30, asyncpg 0.30, python-dotenv 1.0.1
- playwright 1.48, beautifulsoup4 4.12.3, lxml 5.3
- httpx 0.27 (for Ollama), aiosmtplib 3.0.1, aioimaplib 1.1.0
- pydantic 2.9, pydantic-settings 2.5

---

## 5. ENVIRONMENT VARIABLES

```env
DATABASE_URL=postgresql://postgres@localhost:5432/eluinstnt
GMAIL_EMAIL=your-email@gmail.com
GMAIL_APP_PASSWORD=your-app-password-here
GMAIL_SMTP_HOST=smtp.gmail.com
GMAIL_SMTP_PORT=587
GMAIL_IMAP_HOST=imap.gmail.com
GMAIL_IMAP_PORT=993
TEST_EMAIL=emailofimran1992@gmail.com
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=llama3.2:3b
DAILY_SEND_LIMIT=100
MIN_SEND_DELAY_SEC=60
MAX_SEND_DELAY_SEC=120
MIN_SCRAPE_DELAY_SEC=2
MAX_SCRAPE_DELAY_SEC=5
```

---

## 6. DATA FLOW DIAGRAMS

### Pipeline Execution Flow
```
User clicks "Start Pipeline"
  → POST /api/pipeline/start {location, business_type}
  → Backend creates pipeline_runs row (status='running')
  → backend/workers/pipeline.spawn() creates an asyncio Task and registers it
    in workers/registry by run_id (so /cancel can stop it)
  → Returns {run_id}
  → Frontend navigates to /pipeline/:run_id
  → Frontend polls GET /api/pipeline-runs/:id every 1.5s while status='running',
    stops polling once status is terminal (completed/cancelled/failed)

Backend pipeline worker (asyncio task) — current implementation:
  1. SCRAPE (✅ implemented):
     a. Nominatim /search → resolve location string to a bounding box.
     b. Build Overpass QL query from business-type → OSM tag mapping
        (e.g. "dentist" → amenity=dentist OR healthcare=dentist).
     c. POST to Overpass mirrors (3 fallbacks) → parse JSON elements.
     d. For each named business: INSERT INTO leads (...) and bump
        pipeline_runs.leads_scraped. Re-checks status before each insert
        so a /cancel mid-flight stops cleanly even if the asyncio.Task
        hasn't been cancelled yet.
  2. ANALYZE (❌ TODO): website crawl + Ollama analysis → website_analysis.
  3. WRITE   (❌ TODO): Ollama drafts email → emails (status='draft').
  4. TEST    (🟡 stub): /api/emails/:id/test-send currently returns OK without sending.
  5. SEND    (🟡 stub): /api/pipeline/:id/approve-send currently returns OK without sending.
  6. TRACK   (❌ TODO): IMAP scan for replies → emails.status='replied'.
  7. UPDATE pipeline_runs SET status='completed', finished_at=NOW()
     (or 'cancelled' / 'failed' depending on outcome).

Cancellation:
  POST /api/pipeline/:id/cancel
    1. UPDATE pipeline_runs SET status='cancelled', finished_at=NOW()
    2. workers.registry.cancel(run_id) → asyncio.Task.cancel()
    3. The worker's inner loop also re-reads status from DB before each
       insert as a defense-in-depth check, in case the task was detached.
```

### Frontend → Backend Communication
```
React Component → src/api/client.js → axios HTTP → localhost:8000 → FastAPI route → asyncpg → PostgreSQL
React Component → window.electronAPI → IPC → electron/ipc-handlers.js → Response
```

---

## 7. WHAT'S IMPLEMENTED vs. TODO

### ✅ Implemented
- Full Electron shell with Python child process management
- All 7 frontend screens with animations and dark theme
- Database schema with all 5 tables and indexes
- Backend CRUD: leads (list/detail/delete), pipeline runs (list/detail), settings (get/update)
- Health check and DB test endpoints
- Stats dashboard endpoint + **real per-day weekly stats endpoint** (`/api/stats/weekly`) wired into the chart
- API client with all functions
- Complete CSS design system
- Keyboard shortcuts (⌘N, ⌘K, ⌘,)
- IPC bridge (app info, backend status, window controls, file dialog, notifications)
- **Real pipeline scraping worker** — `POST /api/pipeline/start` spawns an `asyncio` background task that scrapes businesses from **OpenStreetMap (Nominatim + Overpass API)** into the `leads` table, updating `leads_scraped` live for the UI. No browser, no API key, no rate-limit bans.
- **Real cancellation** — `POST /api/pipeline/:id/cancel` flips the DB status **and** cancels the in-process `asyncio.Task` via `workers/registry.py` so work actually stops.
- **Custom Electron launcher** (`scripts/run-electron.mjs`) sanitizes `NODE_OPTIONS` / `ELECTRON_RUN_AS_NODE` so Cursor's terminal env doesn't crash Electron with SIGTRAP.
- **MapPicker UX**: Leaflet click gives instant feedback (lat/lng shown immediately, geocoding resolves async with timeout + abort), city-name search box (Nominatim forward geocode), `gotoLocation` imperative handle on `MapView`, `ResizeObserver` to fix tile sizing in flex layouts.
- **LeadsDashboard fixes**: debounced search + page reset on filter change + stale-response guard (no more double-fetch on mount).
- **PipelineLive polling**: 1.5s while `running`, auto-stops on terminal status (`completed`/`cancelled`/`failed`) so the DB isn't hammered after the run is over.
- **Renderer error boundary** (`src/components/ErrorBoundary.jsx`) catches render-time exceptions so one screen crashing no longer white-screens the whole app.
- **Sidebar** highlights "New Pipeline" for any `/pipeline/*` route (including `/pipeline/:id`).

- **Website crawling + analysis worker** (`backend/workers/analyzer.py`) — fetches the lead's homepage with `httpx` plus up to 2 linked About/Services/Contact pages, extracts visible text with BeautifulSoup (no headless browser), and produces a structured `{problems, opportunities}` audit. Writes into `website_analysis` and bumps `pipeline_runs.leads_analyzed` live.
- **Ollama integration** (`backend/workers/ollama_client.py`) — async wrapper around Ollama's `/api/generate` with a cached 1.5-second availability probe. Used by the analyzer for JSON-mode structured output and by the writer for email drafting.
- **Deterministic fallbacks** — when Ollama is not running, the analyzer switches to a heuristic rule-set (thin copy, no phone, no CTA, no HTTPS, no social, unreachable site…) and the writer emits a template-based draft that references the top problem. The pipeline still completes and produces useful output on machines without a local LLM.
- **Email writer worker** (`backend/workers/writer.py`) — turns each analysis into a short 3-paragraph personalized email and inserts a `draft` row into `emails` for every analyzed lead.
- **Chained pipeline** (`backend/workers/pipeline.py`) — SCRAPE → ANALYZE → WRITE runs in sequence for a single pipeline run. Cancellation is checked between every lead in every stage.
- **Real SMTP send** (`backend/workers/sender.py` + `backend/workers/bulk_sender.py`) — uses `aiosmtplib` over Gmail STARTTLS.
  - `POST /api/emails/:id/test-send` really sends the draft to `TEST_EMAIL`.
  - `POST /api/pipeline/:id/approve-send` spawns a background bulk-send worker that iterates every `draft` row for the run with randomized delays (`min_send_delay_sec`/`max_send_delay_sec` from `settings`), respects `daily_send_limit`, and updates each email's `status='sent'` / `sent_at` / `message_id` / `tracking_pixel_id`. Registered in the task registry so `/cancel` also stops in-flight sending.
  - When Gmail credentials are missing, both endpoints return a clean `400` with setup instructions (no 500 stack trace).
- **Email open tracking** — `GET /t/{pixel_id}.gif` serves a 44-byte transparent GIF and atomically flips the matching email to `status='opened'`, `opened_at=NOW()` (never clobbering a later `replied` state). The pixel URL is injected as an invisible `<img>` at the bottom of the HTML alt-body of every real send.
- **Reply detection** (`backend/workers/tracker.py`) — `aioimaplib`-based IMAP poller started on FastAPI lifespan startup. Every 60 seconds it fetches `In-Reply-To`/`References` headers from recent INBOX messages, matches against our stored `emails.message_id` values, and bulk-updates matched rows to `status='replied'`. Also exposed manually via `POST /api/emails/scan-replies`. Self-disables with a single log line when Gmail credentials aren't set.
- **JSONB pool codec** — `backend/db/connection.py` registers `json.loads`/`dumps` codecs on every new asyncpg connection so `website_analysis.problems`, `.opportunities`, `.pages_crawled`, and `settings.value` round-trip as real Python objects instead of raw JSON strings.
- **Non-cartesian weekly-stats query** — `/api/stats/weekly` was rewritten to use per-day CTEs (`scraped_by_day`, `sent_by_day`, `opened_by_day`, `replied_by_day`) joined against a `generate_series` date spine, avoiding the N×M blowup the original `LEFT JOIN emails ON TRUE` would cause as `emails` grows.

### 🟡 Partially implemented / requires user configuration
- **Gmail SMTP + IMAP** — code is complete, but the user must add a real `GMAIL_EMAIL` + `GMAIL_APP_PASSWORD` (App Password, not account password) to `.env` before test-send, bulk-send, or reply-tracking actually move bytes. Without those env vars, the send endpoints return 400 and the tracker self-disables.
- **Ollama local LLM** — only used if `OLLAMA_BASE_URL` is reachable (default `http://localhost:11434`). If not, the pipeline falls back to heuristic analysis + templated drafts so nothing is blocked.

### ❌ Not Yet Implemented
_Everything on the original roadmap is now in place. Future enhancements (out of current scope) include: multi-account SMTP rotation, bounce/complaint handling via SES or SPF-aware headers, Playwright fallback for JavaScript-only sites, and a scheduler UI for drip campaigns._

---

## 8. CONVENTIONS & PATTERNS

### Code Style
- **Frontend**: Functional React components, hooks only, no classes
- **Backend**: Async/await everywhere, no sync DB calls
- **Naming**: camelCase (JS), snake_case (Python/SQL)
- **Inline styles**: Screens use inline `style={{}}` objects (not Tailwind utility classes)
- **CSS classes**: Only used for reusable design system components (`.glass-card`, `.btn-*`, `.input`, `.badge-*`, `.data-table`)

### Error Handling
- Frontend: `try/catch` with `/* ignore */` in most catch blocks (silent fail)
- Backend: FastAPI `HTTPException` with status codes and detail messages
- API client: Global axios interceptor logs errors and re-throws

### State Management
- Local React state only (`useState`). No Redux, no Zustand, no Context.
- Each screen fetches its own data on mount.
- PipelineLive and LeadsDashboard poll with `setInterval`.

### Animation
- All screen transitions: Framer Motion `<AnimatePresence mode="wait">` with fade in/out
- Sidebar active indicator: `layoutId="sidebar-indicator"` for spring animation
- Table rows: staggered fade-in with `delay: idx * 0.02`
- Buttons: `whileTap={{ scale: 0.98 }}`

### Database Queries
- Use asyncpg `$1, $2` parameterized queries (prevents SQL injection)
- Dynamic query building with manual `param_idx` counter
- All datetime values serialized via `serialize_row()` helper

---

## 9. HOW TO MAKE CHANGES

### Adding a New Screen
1. Create `src/screens/NewScreen.jsx` (export default function)
2. Add lazy import in `App.jsx`: `const NewScreen = lazy(() => import('./screens/NewScreen.jsx'))`
3. Add `<Route path="/new-path" element={<NewScreen />} />` inside `<Routes>`
4. Add nav item to `Sidebar.jsx` NAV_ITEMS or BOTTOM_ITEMS array
5. Wrap screen content in `<motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }}>`

### Adding a New API Endpoint
1. Add the FastAPI route in `backend/main.py` with proper docstring
2. Add the client function in `src/api/client.js`
3. Call the function from the relevant screen/component

### Adding a New Database Table
1. Add `CREATE TABLE` to `backend/db/schema.sql`
2. Add indexes for frequently queried columns
3. Run `psql -d eluinstnt -f backend/db/schema.sql` (or add migration)

### Adding a New Setting
1. Add default `INSERT INTO settings` in `schema.sql`
2. Add form field in `src/screens/Settings.jsx` (use `Field` component)
3. Read it in backend via `fetch_one("SELECT value FROM settings WHERE key = $1", key)`

### Modifying the Design System
1. Edit `src/styles/globals.css`
2. Add new tokens inside `@theme { }` block
3. Add new component classes below the tokens
4. Reference via `var(--token-name)` in inline styles or CSS

### Adding a New Component
1. Create in `src/components/ComponentName.jsx`
2. Import and use in the relevant screen
3. Follow pattern: functional component, props destructuring, inline styles + CSS classes for reusable parts

---

## 10. DEPENDENCY VERSIONS (CRITICAL)

```json
// Frontend (package.json)
"react": "^19.1.0",
"react-dom": "^19.1.0",
"react-router-dom": "^7.5.0",
"framer-motion": "^12.6.0",
"axios": "^1.7.9",
"leaflet": "^1.9.4",
"react-leaflet": "^5.0.0",
"recharts": "^2.15.0",
"lucide-react": "^0.475.0",
"electron": "^35.1.2",
"vite": "^7.0.4",
"tailwindcss": "^4.1.4",
"@tailwindcss/vite": "^4.1.4"

// Backend (requirements.txt)
fastapi==0.115.0
uvicorn[standard]==0.30.0
asyncpg==0.30.0
python-dotenv==1.0.1
playwright==1.48.0
beautifulsoup4==4.12.3
httpx==0.27.0
aiosmtplib==3.0.1
aioimaplib==1.1.0
pydantic==2.9.0
```

---

## 11. PORTS & SERVICES

| Service | Port | Protocol |
|---------|------|----------|
| Vite Dev Server | 5173 | HTTP |
| FastAPI Backend | 8000 | HTTP |
| PostgreSQL | 5432 | TCP |
| Ollama | 11434 | HTTP |
| Gmail SMTP | 587 | TLS |
| Gmail IMAP | 993 | SSL |

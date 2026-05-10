# EluInstnt — User Manual

> **Version 1.0.0** | Last updated: April 2026

---

## 📖 What is EluInstnt?

**EluInstnt** is a **local, AI-powered lead generation and cold outreach desktop application** for macOS.

It helps you:
- 🔍 **Find businesses** in any city by scraping Google Maps & Yellow Pages
- 🤖 **Analyze their websites** using local AI (Ollama) to identify problems & opportunities
- ✉️ **Generate personalized cold emails** based on the analysis
- 📬 **Send & track emails** with open tracking, reply detection, and daily limits
- 📊 **Monitor performance** through real-time dashboards and analytics

**Zero cost. Fully local. Your data never leaves your machine.**

---

## 🏢 The Business Flow

EluInstnt automates the entire B2B lead generation pipeline:

```mermaid
flowchart TD
    A["🗺️ Pick Location + Business Type"] --> B["🔍 Scrape Google Maps / Yellow Pages"]
    B --> C["📋 Extract Business Data\n(name, phone, email, website, address)"]
    C --> D["🤖 AI Analyzes Each Website\n(finds problems & opportunities)"]
    D --> E["✉️ AI Writes Personalized Emails\n(based on analysis results)"]
    E --> F["📧 Test Email Sent to YOU First\n(approval gate)"]
    F -->|"✅ You Approve"| G["📬 Bulk Send with Smart Delays\n(60-120 sec between sends)"]
    F -->|"❌ You Cancel"| H["🛑 Pipeline Stops"]
    G --> I["📊 Track Opens & Replies\n(via pixel tracking + IMAP)"]
    I --> J["📈 Dashboard Shows Performance\n(reply rate, sent today, etc.)"]
```

### How It Works Step-by-Step

| Step | What Happens | Where You See It |
|------|-------------|------------------|
| 1 | You click a city on the world map and choose a business type (e.g., "Dentist") | **New Pipeline** screen |
| 2 | The scraper finds businesses in that area with their contact info | **Pipeline Live** screen (real-time) |
| 3 | AI reads each business's website and identifies weak points | **Lead Detail → Analysis** tab |
| 4 | AI writes a personalized email for each lead mentioning their specific problems | **Lead Detail → Emails** tab |
| 5 | A test email goes to YOUR inbox first so you can review quality | **Email Approval Modal** |
| 6 | After approval, emails are sent with randomized delays to avoid spam filters | **Pipeline Live** screen |
| 7 | Open tracking pixels and IMAP scanning detect opens & replies | **Leads Dashboard** & **Stats** screen |

---

## ⚙️ Prerequisites

Before running EluInstnt, make sure you have these installed:

| Software | Version | Purpose | Install |
|----------|---------|---------|---------|
| **Node.js** | v18+ | Frontend & Electron | [nodejs.org](https://nodejs.org) |
| **Yarn** | v4+ | Package manager | Comes with project |
| **Python** | v3.10+ | Backend API | [python.org](https://python.org) |
| **PostgreSQL** | v14+ | Database | `brew install postgresql@15` |
| **Ollama** | Latest | Local AI model | [ollama.com](https://ollama.com) |

---

## 🚀 How to Run

### Step 1: Clone & Install Frontend Dependencies

```bash
cd /Users/rafa/Documents/business/elu
yarn install
```

### Step 2: Install Python Backend Dependencies

```bash
cd backend
pip install -r requirements.txt
cd ..
```

### Step 3: Start PostgreSQL & Create Database

```bash
# Start PostgreSQL (if not running)
brew services start postgresql@15

# Create the database
createdb eluinstnt

# Run the schema setup
psql -d eluinstnt -f backend/db/schema.sql
```

### Step 4: Start Ollama & Pull the AI Model

```bash
# Start Ollama server
ollama serve

# Pull the baseline model (fits easily on 8GB RAM)
ollama pull llama3.2:3b

# RECOMMENDED — pull the better writer model. The smart writer
# automatically upgrades to this when it's present; no code or
# config changes needed. Still fits in ~8GB RAM.
ollama pull qwen2.5:7b
```

> **Why `qwen2.5:7b`?** It's a dramatically better writer than
> `llama3.2:3b` while being only ~2× larger. EluInstnt's smart writer
> will detect it automatically and use it for email generation
> (falling back to `llama3.2:3b` if it isn't pulled). You can change
> the preferred model at any time in **Settings → AI Configuration**.

### Step 5: Configure Environment

Edit the `.env` file in the project root:

```env
# Required — your Gmail credentials for sending emails
GMAIL_EMAIL=your-email@gmail.com
GMAIL_APP_PASSWORD=your-app-password-here

# Required — where test emails go for approval
TEST_EMAIL=your-test-email@gmail.com

# Optional — adjust sending limits
DAILY_SEND_LIMIT=100
MIN_SEND_DELAY_SEC=60
MAX_SEND_DELAY_SEC=120
```

> **💡 Gmail App Password:** Go to Google Account → Security → 2-Step Verification → App passwords → Generate one for "Mail".

### Step 6: Launch the App

```bash
yarn dev
```

This starts both the **Vite dev server** (frontend) and the **Electron app** (desktop shell).  
The Electron app automatically starts the **Python FastAPI backend** on port 8000.

You'll see the **splash screen** while the backend boots, then the main dashboard.

---

## 🖥️ Screens Guide

### 1. Splash Screen
- Shows while the Python backend is starting up
- Polls `http://127.0.0.1:8000/health` every 500ms
- Automatically transitions to the Dashboard when ready

### 2. Leads Dashboard (`/leads`)
- **Stats Bar** — Total leads, emails sent today, reply rate, active pipelines
- **Search** — Filter leads by name, email, or business name (`⌘K`)
- **Filters** — Filter by email status (Draft, Sent, Opened, Replied, Bounced)
- **Table** — Paginated list (25 per page), click any row to see full details
- **Refresh** — Pull latest data from the backend

### 3. New Pipeline (`/pipeline/new`, shortcut: `⌘N`)
- **World Map** — Click anywhere to select a city (uses Leaflet + dark tiles)
- **Business Type** — Choose from 26 preset types (Dentist, Plumber, Restaurant, etc.)
- **Start Pipeline** — Begins the scraping → analysis → email pipeline
- **Tips Panel** — Supported regions and delay info

### 4. Pipeline Live View (`/pipeline/:id`)
- **Stage Progress** — Visual indicator: Scraping → Analyzing → Writing → Sending
- **Live Counts** — Scraped, Analyzed, Sent (updates every 2 seconds)
- **Leads Table** — Shows businesses as they're found in real-time
- **Cancel Button** — Stop the pipeline at any stage

### 5. Lead Detail (`/leads/:id`)
- **Overview Tab** — Website, email, phone, address
- **Analysis Tab** — AI-detected problems and opportunities in their website
- **Emails Tab** — All email drafts/sent history with status badges
- **Actions** — Re-analyze, Delete (with cascade)

### 6. Analytics (`/stats`)
- **Weekly Activity Chart** — Bar chart of sent/opened/replied by day
- **Email Breakdown** — Donut chart of email statuses
- **Summary Stats** — Total leads, emails sent, reply rate, active pipelines

### 7. Settings (`/settings`, shortcut: `⌘,`)
- **Email Configuration** — Gmail address and app password
- **Sending Limits** — Daily limit, min/max delay between sends
- **Scraping Delays** — Min/max delay between scrapes
- **AI Configuration** — Ollama model name
- **Database** — Test connection button

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| `⌘N` | Open New Pipeline |
| `⌘K` | Focus search on Leads Dashboard |
| `⌘,` | Open Settings |

---

## 🔧 Troubleshooting

| Problem | Solution |
|---------|----------|
| Splash screen stuck on "Starting backend..." | Check that PostgreSQL is running: `brew services list` |
| "Database connection failed" | Run `createdb eluinstnt` then `psql -d eluinstnt -f backend/db/schema.sql` |
| "Backend failed to start after 30s" | Check Python deps: `cd backend && pip install -r requirements.txt` |
| Emails not sending | Verify Gmail App Password in Settings, not your main password |
| AI analysis empty | Make sure Ollama is running: `ollama serve` |
| Map not loading | Check internet connection (map tiles load from CartoDB CDN) |

---

## 📁 Where is My Data?

| Data | Location |
|------|----------|
| Business leads | PostgreSQL `eluinstnt` database → `leads` table |
| AI analysis results | PostgreSQL → `website_analysis` table |
| Email history | PostgreSQL → `emails` table |
| Pipeline run logs | PostgreSQL → `pipeline_runs` table |
| App settings | PostgreSQL → `settings` table |
| Environment config | `.env` file in project root |

All data stays **100% on your local machine**. Nothing is sent to any cloud service.

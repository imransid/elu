-- ==============================================
-- EluInstnt — PostgreSQL Database Schema
-- ==============================================
-- Run this file to set up all tables, indexes,
-- and enum types for the EluInstnt application.
-- ==============================================

-- Create custom enum for email status tracking
-- Tracks the lifecycle: draft → sent → opened → replied → bounced
CREATE TYPE email_status AS ENUM (
    'draft',
    'sent',
    'opened',
    'replied',
    'bounced',
    'failed'
);

-- Create custom enum for pipeline run status
-- Tracks pipeline lifecycle: running → completed / cancelled / failed
CREATE TYPE pipeline_status AS ENUM (
    'running',
    'paused',
    'completed',
    'cancelled',
    'failed'
);

-- ==============================================
-- LEADS TABLE
-- ==============================================
-- Stores all scraped business leads with contact
-- info, location, and business classification.
CREATE TABLE leads (
    id              SERIAL PRIMARY KEY,
    name            VARCHAR(255),                          -- Contact person name (if found)
    business_name   VARCHAR(255) NOT NULL,                 -- Business / company name
    website         VARCHAR(500),                          -- Business website URL
    phone           VARCHAR(50),                           -- Phone number
    email           VARCHAR(255),                          -- Contact email
    address         TEXT,                                  -- Full street address
    country         VARCHAR(100),                          -- Country (e.g., "United Kingdom")
    city            VARCHAR(100),                          -- City (e.g., "London")
    business_type   VARCHAR(100),                          -- Type (e.g., "Plumber", "Restaurant")
    source          VARCHAR(100) DEFAULT 'google_maps',    -- Where we scraped from
    pipeline_run_id INTEGER,                               -- Which pipeline run found this lead
    -- Audit trail from workers/email_enricher.py — explains *why* a
    -- given email was chosen for the lead (location-block match vs
    -- domain hint vs generic fallback) and at what confidence.
    -- Shape: { source, matched_location, confidence, reasoning }.
    email_metadata  JSONB,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- WEBSITE ANALYSIS TABLE
-- ==============================================
-- Stores AI analysis results from crawling each
-- lead's website. Ollama identifies problems and
-- opportunities in their online presence.
CREATE TABLE website_analysis (
    id              SERIAL PRIMARY KEY,
    lead_id         INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    pages_crawled   JSONB DEFAULT '[]'::jsonb,             -- List of URLs crawled
    problems        JSONB DEFAULT '[]'::jsonb,             -- [{title, description, ...}, ...]
    opportunities   JSONB DEFAULT '[]'::jsonb,             -- [{title, description, ...}, ...]
    -- Strategic synthesis (senior-BA style): exec summary, positioning, ICP, hook
    analyst_brief   JSONB,                                 -- see analyzer.py / migrations
    raw_content     TEXT,                                  -- Raw text extracted from pages
    analyzed_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- EMAILS TABLE
-- ==============================================
-- Stores generated email drafts and tracks their
-- send status, open tracking, and reply detection.
CREATE TABLE emails (
    id                  SERIAL PRIMARY KEY,
    lead_id             INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    subject             VARCHAR(500) NOT NULL,              -- Email subject line
    body                TEXT NOT NULL,                      -- Full email body (HTML or plain)
    status              email_status DEFAULT 'draft',       -- Current status in lifecycle
    message_id          VARCHAR(255),                       -- Gmail message ID after sending
    tracking_pixel_id   VARCHAR(100),                       -- Unique ID for open tracking pixel
    sent_at             TIMESTAMP,                          -- When email was actually sent
    opened_at           TIMESTAMP,                          -- First open detected via pixel
    replied_at          TIMESTAMP,                          -- Reply detected via IMAP
    -- Stores the two variants NOT chosen by the writer's scorer, so we
    -- can audit how the scorer is performing and (later) train better
    -- selection heuristics without rebuilding the draft from scratch.
    rejected_variants   JSONB DEFAULT '[]'::jsonb,
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- RESEARCH BUNDLES TABLE
-- ==============================================
-- Per-lead research produced by `backend/workers/researcher.py`.
-- Holds all the structured signal we pulled from the prospect's site
-- (recent projects, design style, tech mentions, values, team size,
-- most recent blog post) so the writer can reference it without
-- re-crawling. One bundle per lead — we upsert on (lead_id).
CREATE TABLE research_bundles (
    id              SERIAL PRIMARY KEY,
    lead_id         INTEGER NOT NULL UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
    bundle          JSONB NOT NULL DEFAULT '{}'::jsonb,
    pages_crawled   JSONB NOT NULL DEFAULT '[]'::jsonb,
    source          VARCHAR(32) DEFAULT 'hybrid',   -- 'heuristic' | 'llm' | 'hybrid' | 'empty'
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- WINNING EXAMPLES TABLE
-- ==============================================
-- Memory of outbound emails that received a reply. Populated by
-- `backend/workers/tracker.py` whenever an outbound email transitions
-- to `status='replied'`. The writer reads the most recent N examples
-- matching the current business_type and inserts them into the LLM
-- system prompt as few-shot reference — this is the system's feedback
-- loop / RAG-style "what's been working".
CREATE TABLE winning_examples (
    id              SERIAL PRIMARY KEY,
    email_id        INTEGER REFERENCES emails(id) ON DELETE SET NULL,
    business_type   TEXT NOT NULL,
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,
    reply_received  BOOLEAN DEFAULT TRUE,
    reply_sentiment TEXT,                               -- 'positive' | 'neutral' | 'negative' | NULL
    stored_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- PIPELINE RUNS TABLE
-- ==============================================
-- Tracks each pipeline execution from start to
-- finish. Stores progress counts and allows
-- cancellation by checking status each loop.
CREATE TABLE pipeline_runs (
    id              SERIAL PRIMARY KEY,
    location        VARCHAR(255) NOT NULL,                 -- Search location (e.g., "London, UK")
    business_type   VARCHAR(100) NOT NULL,                 -- Business type searched for
    status          pipeline_status DEFAULT 'running',     -- Current pipeline status
    leads_scraped   INTEGER DEFAULT 0,                     -- Count of leads kept after auto-prune
    leads_analyzed  INTEGER DEFAULT 0,                     -- Count of leads analyzed
    emails_sent     INTEGER DEFAULT 0,                     -- Count of emails sent
    -- Leads removed by the post-scrape contactless filter
    -- (workers/pipeline.py :: _drop_contactless_leads). Tracked
    -- separately so the live UI can surface "Pruned: N" without
    -- conflating it with the survivor count.
    leads_dropped   INTEGER DEFAULT 0,
    error_message   TEXT,                                  -- Human-readable failure reason
    started_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    finished_at     TIMESTAMP                              -- Set when pipeline completes/cancels
);

-- ==============================================
-- SETTINGS TABLE
-- ==============================================
-- Key-value store for app settings. Values are
-- JSONB so they can hold strings, numbers, objects.
CREATE TABLE settings (
    id      SERIAL PRIMARY KEY,
    key     VARCHAR(100) UNIQUE NOT NULL,                  -- Setting name (e.g., "daily_limit")
    value   JSONB NOT NULL                                 -- Setting value as JSON
);

-- ==============================================
-- INDEXES
-- ==============================================
-- Speed up common queries: sorting by date,
-- filtering by status, joining on lead_id.

-- Leads: sort by newest first, filter by country/type
CREATE INDEX idx_leads_created_at ON leads(created_at DESC);
CREATE INDEX idx_leads_country ON leads(country);
CREATE INDEX idx_leads_business_type ON leads(business_type);
CREATE INDEX idx_leads_pipeline_run_id ON leads(pipeline_run_id);

-- Website Analysis: lookup by lead
CREATE INDEX idx_analysis_lead_id ON website_analysis(lead_id);

-- Emails: lookup by lead, filter by status, sort by date
CREATE INDEX idx_emails_lead_id ON emails(lead_id);
CREATE INDEX idx_emails_status ON emails(status);
CREATE INDEX idx_emails_created_at ON emails(created_at DESC);
CREATE INDEX idx_emails_tracking_pixel ON emails(tracking_pixel_id);

-- Pipeline Runs: sort by most recent
CREATE INDEX idx_pipeline_runs_started_at ON pipeline_runs(started_at DESC);
CREATE INDEX idx_pipeline_runs_status ON pipeline_runs(status);

-- Research bundles: lookup by lead
CREATE INDEX idx_research_bundles_lead_id ON research_bundles(lead_id);

-- Winning examples: fetch most recent winners by business_type
CREATE INDEX idx_winning_examples_business_type ON winning_examples(business_type);
CREATE INDEX idx_winning_examples_stored_at ON winning_examples(stored_at DESC);

-- ==============================================
-- DEFAULT SETTINGS
-- ==============================================
-- Insert sensible defaults for the app.
INSERT INTO settings (key, value) VALUES
    ('daily_send_limit', '100'::jsonb),
    ('min_send_delay_sec', '60'::jsonb),
    ('max_send_delay_sec', '120'::jsonb),
    ('min_scrape_delay_sec', '2'::jsonb),
    ('max_scrape_delay_sec', '5'::jsonb),
    ('ollama_model', '"llama3.2:latest"'::jsonb),
    ('ollama_model_fallback', '"llama3.2:latest"'::jsonb),
    -- The writer will try to use `ollama_preferred_model` first and fall
    -- back to `ollama_model_fallback` if it isn't pulled. qwen2.5:7b is
    -- the recommended upgrade — substantially better at writing than
    -- llama3.2:3b while still fitting in ~8GB RAM.
    ('ollama_preferred_model', '"qwen2.5:7b"'::jsonb),
    ('referral_commission_rate', '15'::jsonb),
    ('tracking_enabled', 'true'::jsonb)
ON CONFLICT (key) DO NOTHING;

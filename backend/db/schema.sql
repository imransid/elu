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
    is_software_lead BOOLEAN NOT NULL DEFAULT FALSE,        -- scraped via "Software / App-Dev Companies"
    application_sent_at TIMESTAMP,                          -- when a CV+cover-letter application was sent
    source          VARCHAR(100) DEFAULT 'google_maps',    -- Where we scraped from
    pipeline_run_id INTEGER,                               -- Which pipeline run found this lead
    -- Audit trail from workers/email_enricher.py — explains *why* a
    -- given email was chosen for the lead (location-block match vs
    -- domain hint vs generic fallback) and at what confidence.
    -- Shape: { source, matched_location, confidence, reasoning }.
    email_metadata  JSONB,
    -- Extra fields mirrored from the Bolt Fusion CRM sheet so a sync loses
    -- nothing. Social profiles are auto-extracted from the website during
    -- analysis; entity_type records how the lead was sourced.
    job_title        VARCHAR(255),
    company_linkedin VARCHAR(500),
    facebook_url     VARCHAR(500),
    twitter_url      VARCHAR(500),
    entity_type      VARCHAR(100),
    -- Intent / buying signals (workers/signals.py): detection blob
    -- {hiring, tech, news, top, score, detected_at} + a denormalized
    -- 0-100 score so the dashboard can filter/sort "hot" leads cheaply.
    signals          JSONB DEFAULT '{}'::jsonb,
    signal_score     INTEGER NOT NULL DEFAULT 0,
    -- Decided outreach strategy (workers/strategist.py): the email type +
    -- angle + hook + offer + proof + tone + confidence the writer renders.
    outreach_strategy JSONB DEFAULT '{}'::jsonb,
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
    -- Multi-touch follow-up sequence metadata. sequence_step = 1 for the
    -- initial cold email, 2+ for auto-sent follow-ups. parent_email_id
    -- links a follow-up back to the initial email (the thread root).
    sequence_step       INTEGER NOT NULL DEFAULT 1,
    parent_email_id     INTEGER REFERENCES emails(id) ON DELETE SET NULL,
    -- Inbound reply capture (populated by tracker.py when a reply is detected).
    -- reply_sentiment in {positive,neutral,negative}; reply_intent in
    -- {interested,question,objection,referral,not_now,unsubscribe,auto_reply,out_of_office}.
    reply_body          TEXT,                               -- the recipient's reply text (quoted trailer stripped)
    reply_from          TEXT,                               -- who replied (From header)
    reply_intent        TEXT,                               -- classified reply intent
    reply_sentiment     TEXT,                               -- classified sentiment
    suggested_reply     TEXT,                               -- AI-drafted response for the operator to review/send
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
-- EMAIL SEQUENCES TABLE
-- ==============================================
-- Drives automated multi-touch follow-ups. Every lead that receives an
-- initial cold email is enrolled here; the sequence scheduler
-- (workers/sequences.py) sends follow-ups on the configured cadence and
-- auto-stops the moment the lead replies or an email bounces. See
-- db/migrations.py :: "email_sequences" for column docs.
CREATE TABLE email_sequences (
    id              SERIAL PRIMARY KEY,
    lead_id         INTEGER NOT NULL UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
    status          TEXT NOT NULL DEFAULT 'active',  -- active | replied | completed | stopped
    current_step    INTEGER NOT NULL DEFAULT 1,      -- touches sent so far (1 = initial)
    max_steps       INTEGER NOT NULL DEFAULT 4,      -- total touches incl. initial
    next_run_at     TIMESTAMP,                       -- when the next follow-up is due
    last_sent_at    TIMESTAMP,                       -- when the most recent touch went out
    stop_reason     TEXT,                            -- lead_replied | bounced | max_reached | manual
    from_name       TEXT,                            -- sender display name carried across touches
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_email_sequences_due ON email_sequences(next_run_at) WHERE status = 'active';

-- ==============================================
-- PRONUNCIATION ATTEMPTS TABLE
-- ==============================================
-- One row per recorded pronunciation attempt in the Pronunciation Coach.
-- Lets the UI show progress over time and per-word best scores.
CREATE TABLE pronunciation_attempts (
    id          SERIAL PRIMARY KEY,
    target      TEXT    NOT NULL,        -- word/phrase practiced
    accent      TEXT,                    -- 'American' | 'British'
    score       INTEGER NOT NULL DEFAULT 0,
    is_correct  BOOLEAN NOT NULL DEFAULT FALSE,
    heard       TEXT,                    -- phonetic of what was said
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_pron_attempts_created ON pronunciation_attempts(created_at DESC);

-- ==============================================
-- SUPPRESSED RECIPIENTS TABLE
-- ==============================================
-- Deliverability suppression list: hard-bounced or opted-out addresses we
-- must never email again. The senders filter against this; the reply tracker
-- adds hard bounces here automatically. Protects sender reputation.
CREATE TABLE suppressed_recipients (
    id          SERIAL PRIMARY KEY,
    email       TEXT NOT NULL UNIQUE,
    reason      TEXT,                            -- 'bounce' | 'opt_out' | 'manual'
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
-- USERS + SESSIONS (sign-in, routers/auth.py)
-- ==============================================
-- The admin account is seeded on backend startup (ADMIN_EMAIL /
-- ADMIN_PASSWORD). Sessions store only the SHA-256 of the bearer token.
CREATE TABLE IF NOT EXISTS users (
    id             SERIAL PRIMARY KEY,
    email          VARCHAR(255) UNIQUE NOT NULL,           -- Stored lowercased
    password_hash  TEXT NOT NULL,                          -- pbkdf2_sha256$iter$salt$hash
    name           VARCHAR(120),
    role           VARCHAR(20) NOT NULL DEFAULT 'user',    -- 'admin' | 'user'
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login_at  TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_sessions (
    id            SERIAL PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash    CHAR(64) UNIQUE NOT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at    TIMESTAMP NOT NULL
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
-- EMAIL ACCOUNTS TABLE
-- ==============================================
-- Extra sending/reading accounts the user adds via the Mailer screen.
-- The original single account stays in .env and shows in the UI as the
-- read-only "Default" account (id 0); this table only holds the extras.
-- Passwords are plaintext, same as the .env credentials (local single-user app).
CREATE TABLE email_accounts (
    id          SERIAL PRIMARY KEY,
    label       TEXT,
    email       TEXT NOT NULL,
    password    TEXT NOT NULL,
    smtp_host   TEXT NOT NULL,
    smtp_port   INTEGER NOT NULL DEFAULT 587,
    imap_host   TEXT NOT NULL,
    imap_port   INTEGER NOT NULL DEFAULT 993,
    use_ssl     BOOLEAN NOT NULL DEFAULT FALSE,
    -- "Personal" (job-search) account: can hold a CV used by the job
    -- application / cover-letter feature. cv_text feeds the LLM; cv_file is
    -- the original document bytes for attaching. Never returned to the UI.
    is_personal BOOLEAN NOT NULL DEFAULT FALSE,
    cv_filename TEXT,
    cv_text     TEXT,
    cv_file     BYTEA,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- SIGNATURE TEMPLATES TABLE
-- ==============================================
-- Named signatures the user can pick from on Compose. The legacy single
-- signature (settings.mailer_signature) still works as the implicit
-- "Default"; these are extra, reusable templates. The per-account default
-- choice lives in settings.account_signature_defaults ({account_id: sig_id}).
CREATE TABLE signature_templates (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- MESSAGE TEMPLATES TABLE
-- ==============================================
-- Reusable outreach emails for the Send Mail screen. Subject and body may
-- use {placeholders} (e.g. {business_name}, {city}) filled per lead at send
-- time — see routers/send_mail.py render_for_lead().
CREATE TABLE message_templates (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ==============================================
-- INDEXES
-- ==============================================
-- Speed up common queries: sorting by date,
-- filtering by status, joining on lead_id.

-- Leads: sort by newest first, filter by country/type. The
-- (pipeline_run_id, created_at DESC) compound serves the per-run leads
-- list (… WHERE pipeline_run_id = $1 ORDER BY created_at DESC) in one
-- index walk and supersedes a plain pipeline_run_id index.
CREATE INDEX idx_leads_created_at ON leads(created_at DESC);
CREATE INDEX idx_leads_country ON leads(country);
CREATE INDEX idx_leads_business_type ON leads(business_type);
CREATE INDEX idx_leads_pipeline_run_created ON leads(pipeline_run_id, created_at DESC);
CREATE INDEX idx_leads_signal_score ON leads(signal_score DESC);

-- Website Analysis: lookup by lead, newest analysis first. Compound
-- (lead_id, analyzed_at DESC) serves "latest analysis for this lead"
-- without a sort step.
CREATE INDEX idx_analysis_lead_analyzed ON website_analysis(lead_id, analyzed_at DESC);

-- Emails: the (lead_id, created_at DESC) compound serves the hot
-- "newest email per lead" LATERAL joins (leads list, lead detail, bulk
-- senders) directly; status/created_at/tracking_pixel cover the rest.
CREATE INDEX idx_emails_lead_created ON emails(lead_id, created_at DESC);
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
-- AUTOPP — daily social-post engine
-- ==============================================
-- Mirrors db/migrations.py :: "autopp_posts". status ∈ {sent,failed,draft};
-- mode ∈ {draft,make,ayrshare,official}; engine = provider/model (audit).
CREATE TABLE IF NOT EXISTS autopp_posts (
    id          SERIAL PRIMARY KEY,
    topic       TEXT,
    body        TEXT        NOT NULL,
    image_path  TEXT,
    mode        TEXT,
    status      TEXT        NOT NULL,
    engine      TEXT,
    error       TEXT,
    created_at  TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_autopp_posts_created_at ON autopp_posts(created_at DESC);

-- Pre-written post library for AutoPP manual mode (e.g. the BoltFusion 100
-- posts JSON). In manual mode the engine picks a random row where posted =
-- FALSE, publishes it, then flips posted = TRUE so it is never re-sent.
CREATE TABLE IF NOT EXISTS autopp_library (
    id          SERIAL PRIMARY KEY,
    ext_id      INTEGER,
    content     TEXT        NOT NULL,
    category    TEXT,
    format      TEXT        DEFAULT 'text',
    posted      BOOLEAN     NOT NULL DEFAULT FALSE,
    posted_at   TIMESTAMP,
    created_at  TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_autopp_library_posted ON autopp_library(posted);

-- ==============================================
-- ==============================================
-- FIMA — AI UI/UX design assistant
-- ==============================================
-- A "run" bundles uploaded inputs (screenshots on disk, HTML/CSS/other files
-- with extracted text) + free-text notes, and (from Phase 2) versioned AI
-- outputs. Mirrored in db/migrations.py.
CREATE TABLE IF NOT EXISTS fima_runs (
    id            SERIAL PRIMARY KEY,
    title         TEXT NOT NULL DEFAULT 'Untitled',
    output_mode   TEXT NOT NULL DEFAULT 'html',     -- 'html' | 'prompt' | 'nextjs'
    notes         TEXT,
    status        TEXT NOT NULL DEFAULT 'idle',      -- 'idle' | 'running' (live chat turn)
    status_detail TEXT,                              -- short label for the current agent step
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fima_inputs (
    id          SERIAL PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,                     -- 'image' | 'text' | 'file'
    filename    TEXT,
    file_path   TEXT NOT NULL,                     -- relative path under the fima data dir
    content     TEXT,                              -- decoded text for text inputs
    mime        TEXT,
    byte_size   INTEGER,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_fima_inputs_run ON fima_inputs(run_id);

-- FIMA generated outputs, versioned per run (HTML in Phase 2; prompt / Next.js
-- later). feedback/base_version record the refine that produced a version.
CREATE TABLE IF NOT EXISTS fima_outputs (
    id           SERIAL PRIMARY KEY,
    run_id       INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
    version      INTEGER NOT NULL,
    mode         TEXT NOT NULL DEFAULT 'html',
    content      TEXT NOT NULL,
    feedback     TEXT,
    base_version INTEGER,
    engine       TEXT,
    model        TEXT,
    plan         JSONB,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_fima_outputs_run ON fima_outputs(run_id, version);

-- Conversational FIMA: per-run chat thread + agent step events. The chat panel
-- renders these in order. role is 'user' | 'assistant' | 'step'; for steps,
-- kind is plan/edit/screenshot/critique/fix/final/error. output_id links a turn
-- to the fima_outputs version it produced; shot_path is a self-screenshot the
-- agent took of its own render (relative to the fima data root).
CREATE TABLE IF NOT EXISTS fima_messages (
    id          SERIAL PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    kind        TEXT,
    content     TEXT,
    output_id   INTEGER,
    shot_path   TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_fima_messages_run ON fima_messages(run_id, id);

-- FIMA OUTPUT: a real, runnable project scaffolded from a finished design in a
-- chosen format (html / nextjs / pro_nest / pro_django / figma), optionally
-- committed + pushed to GitHub. path is relative to the projects root; summary
-- is the post-export report; repo_url/branch/last_commit track the GitHub push.
CREATE TABLE IF NOT EXISTS fima_projects (
    id            SERIAL PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
    source_output INTEGER,
    format        TEXT NOT NULL,
    path          TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    detail        TEXT,
    repo_url      TEXT,
    branch        TEXT,
    last_commit   TEXT,
    summary       JSONB,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_fima_projects_run ON fima_projects(run_id, id);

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
    -- Skip scraped businesses already present in the DB (cross-run dedup).
    -- Set false to force a fresh re-scrape of an area. See pipeline._insert_lead.
    ('dedupe_across_runs', 'true'::jsonb),
    -- Per-lead LIVE web research for the outreach strategist (Claude Code,
    -- WebSearch/WebFetch). Off by default — slower per lead. See strategist.py.
    ('outreach_deep_research', 'false'::jsonb),
    ('ollama_model', '"llama3.2:latest"'::jsonb),
    ('ollama_model_fallback', '"llama3.2:latest"'::jsonb),
    -- The writer will try to use `ollama_preferred_model` first and fall
    -- back to `ollama_model_fallback` if it isn't pulled. qwen2.5:7b is
    -- the recommended upgrade — substantially better at writing than
    -- llama3.2:3b while still fitting in ~8GB RAM.
    ('ollama_preferred_model', '"qwen2.5:7b"'::jsonb),
    ('referral_commission_rate', '15'::jsonb),
    ('tracking_enabled', 'true'::jsonb),
    -- Automated follow-up sequences (multi-touch outreach). Gaps array is
    -- indexed by (step-1): gap before touch N = followup_gap_days[N-2].
    ('followups_enabled', 'true'::jsonb),
    ('followup_max_steps', '4'::jsonb),
    ('followup_gap_days', '[3, 4, 7]'::jsonb),
    ('followup_window_start_hour', '9'::jsonb),
    ('followup_window_end_hour', '12'::jsonb),
    -- AutoPP runtime knobs
    ('autopp_enabled', 'false'::jsonb),
    ('autopp_post_time', '"09:00"'::jsonb),
    ('autopp_post_mode', '"draft"'::jsonb),
    ('autopp_content_mode', '"trending"'::jsonb),
    ('autopp_gen_mode', '"auto"'::jsonb),
    ('autopp_make_webhook_url', '""'::jsonb)
ON CONFLICT (key) DO NOTHING;

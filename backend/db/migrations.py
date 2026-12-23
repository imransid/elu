"""
EluInstnt — Startup migrations
================================
Small, idempotent DDL runner called once at app startup.

Why not manage migrations with alembic? We're a local desktop app that
gets distributed as an Electron binary — the user doesn't run
``alembic upgrade``. We need the DB to self-heal on every launch.

Each migration is written so running it twice is a no-op (IF NOT EXISTS
/ ON CONFLICT / ADD COLUMN IF NOT EXISTS). New schema features should
be added here AND to ``schema.sql`` so fresh installs and existing
installs both end up in the same state.
"""

from __future__ import annotations

import logging

from db.connection import execute

log = logging.getLogger("eluinstnt.migrations")


_MIGRATIONS: list[tuple[str, str]] = [
    # (name, sql) — name is just for logging.
    (
        "emails.rejected_variants",
        """
        ALTER TABLE emails
        ADD COLUMN IF NOT EXISTS rejected_variants JSONB DEFAULT '[]'::jsonb
        """,
    ),
    (
        "emails.reply_capture",
        """
        ALTER TABLE emails
            ADD COLUMN IF NOT EXISTS reply_body      TEXT,
            ADD COLUMN IF NOT EXISTS reply_from      TEXT,
            ADD COLUMN IF NOT EXISTS reply_intent    TEXT,
            ADD COLUMN IF NOT EXISTS reply_sentiment TEXT,
            ADD COLUMN IF NOT EXISTS suggested_reply TEXT
        """,
    ),
    (
        "research_bundles",
        """
        CREATE TABLE IF NOT EXISTS research_bundles (
            id              SERIAL PRIMARY KEY,
            lead_id         INTEGER NOT NULL UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
            bundle          JSONB NOT NULL DEFAULT '{}'::jsonb,
            pages_crawled   JSONB NOT NULL DEFAULT '[]'::jsonb,
            source          VARCHAR(32) DEFAULT 'hybrid',
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_research_bundles_lead_id",
        """
        CREATE INDEX IF NOT EXISTS idx_research_bundles_lead_id
        ON research_bundles(lead_id)
        """,
    ),
    (
        "winning_examples",
        """
        CREATE TABLE IF NOT EXISTS winning_examples (
            id              SERIAL PRIMARY KEY,
            email_id        INTEGER REFERENCES emails(id) ON DELETE SET NULL,
            business_type   TEXT NOT NULL,
            subject         TEXT NOT NULL,
            body            TEXT NOT NULL,
            reply_received  BOOLEAN DEFAULT TRUE,
            reply_sentiment TEXT,
            stored_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_winning_examples_business_type",
        """
        CREATE INDEX IF NOT EXISTS idx_winning_examples_business_type
        ON winning_examples(business_type)
        """,
    ),
    (
        "idx_winning_examples_stored_at",
        """
        CREATE INDEX IF NOT EXISTS idx_winning_examples_stored_at
        ON winning_examples(stored_at DESC)
        """,
    ),
    # The original defaults used "llama3.2:3b" and "qwen2.5:7b" which are
    # not the tags Ollama actually uses for those models.  Ollama tags them
    # as "llama3.2:latest" (without the explicit "3b" size suffix) unless
    # the user explicitly pulled a quantised variant.  Update to the correct
    # tag only when the value is still the old mis-matched default so we
    # don't clobber user-configured values.
    (
        "settings.ollama_model_fix_tag",
        """
        UPDATE settings SET value = '"llama3.2:latest"'::jsonb
         WHERE key = 'ollama_model'
           AND value = '"llama3.2:3b"'::jsonb
        """,
    ),
    (
        "settings.ollama_model_fallback_fix_tag",
        """
        UPDATE settings SET value = '"llama3.2:latest"'::jsonb
         WHERE key = 'ollama_model_fallback'
           AND value = '"llama3.2:3b"'::jsonb
        """,
    ),
    (
        "pipeline_runs.error_message",
        """
        ALTER TABLE pipeline_runs
        ADD COLUMN IF NOT EXISTS error_message TEXT
        """,
    ),
    # Per-lead audit trail for the post-scrape email enrichment step
    # (see workers/email_enricher.py). Holds the JSON shape from
    # EnrichmentResult.to_metadata() so the UI can later surface why a
    # particular address was chosen and at what confidence.
    (
        "leads.email_metadata",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS email_metadata JSONB
        """,
    ),

    # Per-lead personalized compliment / icebreaker — the writer generates
    # a 1-line opener like "I came across your work and loved..." that
    # makes the cold email feel hand-written. Surfaced as a Leads table
    # column so users can audit the personalization quality before sending.
    (
        "leads.compliment",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS compliment TEXT
        """,
    ),
    # Number of leads pruned by the post-scrape contactless filter
    # (workers/pipeline.py :: _drop_contactless_leads). Default 0 so
    # historic rows look correct — they pre-date the filter and saw
    # zero drops.
    (
        "pipeline_runs.leads_dropped",
        """
        ALTER TABLE pipeline_runs
        ADD COLUMN IF NOT EXISTS leads_dropped INTEGER DEFAULT 0
        """,
    ),
    (
        "website_analysis.analyst_brief",
        """
        ALTER TABLE website_analysis
        ADD COLUMN IF NOT EXISTS analyst_brief JSONB
        """,
    ),
    # Seed the new settings rows if they don't already exist. Using an
    # explicit list matches the style of schema.sql's DEFAULT SETTINGS.
    (
        "settings.ollama_preferred_model",
        """
        INSERT INTO settings (key, value) VALUES ('ollama_preferred_model', '"qwen2.5:7b"'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    (
        "settings.ollama_model_fallback",
        """
        INSERT INTO settings (key, value) VALUES ('ollama_model_fallback', '"llama3.2:3b"'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    (
        "settings.referral_commission_rate",
        """
        INSERT INTO settings (key, value) VALUES ('referral_commission_rate', '15'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),

    (
        "settings.auto_send_enabled",
        """
        INSERT INTO settings (key, value) VALUES ('auto_send_enabled', 'false'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),

    # ===================================================================== #
    # Phase 1: AI provider routing & cost tracking
    # ===================================================================== #
    # Per-task provider config. One row per LLM-using task (analyzer,
    # researcher, email_writer, quirlbot_humanizer, quirlbot_research,
    # reply_classifier). Settings UI writes here; llm_client reads here
    # (cached for 30s in-process so we don't hit the DB per email).
    (
        "ai_task_config",
        """
        CREATE TABLE IF NOT EXISTS ai_task_config (
            task_name    TEXT PRIMARY KEY,
            provider     TEXT NOT NULL DEFAULT 'ollama',
            model        TEXT NOT NULL,
            temperature  NUMERIC(3,2) DEFAULT 0.7,
            max_tokens   INTEGER DEFAULT 1024,
            enabled      BOOLEAN DEFAULT TRUE,
            updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),

    # Seed defaults — Smart Mix preset:
    #   email_writer        → Claude Sonnet 4.6
    #   reply_classifier    → Ollama llama3.2:3b (cheap classification)
    #   everything else     → Ollama qwen2.5:7b
    # ON CONFLICT DO NOTHING so a user's tweaks survive across restarts.
    (
        "ai_task_config.seed_analyzer",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('analyzer', 'ollama', 'qwen2.5:7b', 0.30, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_researcher",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('researcher', 'ollama', 'qwen2.5:7b', 0.30, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_email_writer",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('email_writer', 'claude', 'claude-sonnet-4-6', 0.70, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_outreach_strategist",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('outreach_strategist', 'ollama', 'qwen2.5:7b', 0.35, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "settings.seed_outreach_deep_research",
        """
        INSERT INTO settings (key, value) VALUES ('outreach_deep_research', 'false'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_quirlbot_humanizer",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('quirlbot_humanizer', 'ollama', 'qwen2.5:7b', 0.70, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_quirlbot_research",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('quirlbot_research', 'ollama', 'qwen2.5:7b', 0.40, 2048)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    (
        "ai_task_config.seed_reply_classifier",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('reply_classifier', 'ollama', 'llama3.2:3b', 0.00, 256)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),

    # AI call audit log. Every llm_client.generate() writes a row here so
    # the Stats screen can show "spent $4.20 / $25 this month" and a debug
    # panel can answer "which lead cost the most?". Indexed on created_at
    # because every spend query filters by the current calendar month.
    (
        "ai_calls",
        """
        CREATE TABLE IF NOT EXISTS ai_calls (
            id                   SERIAL PRIMARY KEY,
            created_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            task_name            TEXT NOT NULL,
            provider             TEXT NOT NULL,
            model                TEXT NOT NULL,
            lead_id              INTEGER REFERENCES leads(id) ON DELETE SET NULL,
            pipeline_run_id      INTEGER REFERENCES pipeline_runs(id) ON DELETE SET NULL,
            input_tokens         INTEGER DEFAULT 0,
            cached_input_tokens  INTEGER DEFAULT 0,
            output_tokens        INTEGER DEFAULT 0,
            cost_usd             NUMERIC(12, 6) DEFAULT 0,
            duration_ms          INTEGER DEFAULT 0,
            success              BOOLEAN DEFAULT TRUE,
            error_message        TEXT
        )
        """,
    ),
    (
        "idx_ai_calls_created_at",
        """
        CREATE INDEX IF NOT EXISTS idx_ai_calls_created_at
        ON ai_calls(created_at DESC)
        """,
    ),
    (
        "idx_ai_calls_provider_created_at",
        """
        CREATE INDEX IF NOT EXISTS idx_ai_calls_provider_created_at
        ON ai_calls(provider, created_at DESC)
        """,
    ),
    # Compound index for the AI Usage dashboard's per-task GROUP BY query.
    # Without this, "show me email_writer's calls this month" does a
    # sequential scan once ai_calls grows past ~10k rows. With it, the
    # planner can use an index-only scan.
    (
        "idx_ai_calls_task_created_at",
        """
        CREATE INDEX IF NOT EXISTS idx_ai_calls_task_created_at
        ON ai_calls(task_name, created_at DESC)
        """,
    ),

    # Budget settings — read by cost_tracker on every Claude call.
    # `monthly_budget_usd` = hard cap (USD). 0 means "no limit".
    # `budget_action`      = what to do when the cap is hit:
    #                          "fallback" → use Ollama for the rest of the month
    #                          "stop"     → return a failure (pipeline pauses)
    #                          "warn"     → keep going, just flag it red in the UI
    (
        "settings.monthly_budget_usd",
        """
        INSERT INTO settings (key, value) VALUES ('monthly_budget_usd', '25'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    (
        "settings.budget_action",
        """
        INSERT INTO settings (key, value) VALUES ('budget_action', '"fallback"'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),

    # ===================================================================== #
    # Option A: Smart enrichment — WhatsApp + sitemap + verifier
    # ===================================================================== #

    # WhatsApp number column. We keep it separate from `phone` because:
    # * One phone number may not be on WhatsApp (esp. landlines).
    # * BD scraping sometimes finds a wa.me link with a different number
    #   than the regular phone (e.g. founder's mobile vs office).
    # * UI wants to show a green WhatsApp icon ONLY when this is set.
    (
        "leads.whatsapp",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS whatsapp VARCHAR(50)
        """,
    ),

    # LinkedIn URL column — captured during scraping for multi-channel
    # outreach. Multi-channel sequences (email + LinkedIn + phone) get
    # 6-10× the response of email-only, per 2026 industry benchmarks.
    (
        "leads.linkedin_url",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS linkedin_url VARCHAR(500)
        """,
    ),

    # Verification status from email_verifier.py. Used by the writer to
    # decide whether to send (status='valid'/'risky') or skip
    # (status='invalid'). Kept as a free-text column rather than an
    # ENUM so adding a new status (e.g. 'pending') doesn't need DDL.
    (
        "leads.email_verification_status",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS email_verification_status VARCHAR(20)
        """,
    ),
    (
        "leads.email_verification_confidence",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS email_verification_confidence INTEGER
        """,
    ),

    # Composite "is this a REAL business, not fake/parked" score (0-100) + the factor
    # breakdown, so the user can trust and filter leads. Populated in the pipeline.
    (
        "leads.realness_score",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS realness_score INTEGER
        """,
    ),
    (
        "leads.realness_factors",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS realness_factors JSONB
        """,
    ),

    # Per-day send counter for a RACE-FREE daily_send_limit: senders reserve a slot
    # with one atomic conditional UPDATE (see bulk_sender._reserve_send_slot) instead
    # of the old read-count-then-send pattern that 3 concurrent senders could overshoot.
    (
        "send_counters",
        """
        CREATE TABLE IF NOT EXISTS send_counters (
            day  DATE PRIMARY KEY,
            sent INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),

    # Cached generated WhatsApp messages — saved when the user clicks
    # the "Generate WhatsApp" button so re-clicking doesn't burn another
    # LLM call. The actual wa.me URL is built fresh from this on demand.
    (
        "leads.whatsapp_message",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS whatsapp_message TEXT
        """,
    ),

    (
        "industry_research",
        """
        CREATE TABLE IF NOT EXISTS industry_research (
            business_type   TEXT PRIMARY KEY,
            brief           JSONB NOT NULL,
            researched_at   TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """,
    ),

    # FreeZoner — Upwork-job analyzer + proposal writer.
    (
        "freezoner_profiles",
        """
        CREATE TABLE IF NOT EXISTS freezoner_profiles (
            id            SERIAL PRIMARY KEY,
            name          VARCHAR(120) NOT NULL,
            upwork_url    TEXT,
            cv_filename   VARCHAR(255),
            cv_text       TEXT,
            notes         TEXT,
            is_default    BOOLEAN DEFAULT false,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # CV extraction metadata: when it was uploaded, and whether text extraction
    # succeeded. cv_extract_ok=false means "we have a file but couldn't read it"
    # so the UI can say so instead of pretending the CV is usable.
    (
        "freezoner_profiles.cv_uploaded_at",
        "ALTER TABLE freezoner_profiles ADD COLUMN IF NOT EXISTS cv_uploaded_at TIMESTAMP",
    ),
    (
        "freezoner_profiles.cv_extract_ok",
        "ALTER TABLE freezoner_profiles ADD COLUMN IF NOT EXISTS cv_extract_ok BOOLEAN",
    ),
    # Proof bank: a structured, domain-mapped list of the freelancer's shipped work
    # with hard metrics. This is what lets the strategist pick the single most
    # relevant, concrete proof per job instead of dumping the whole CV — the
    # difference between a specific proposal and a generic one.
    (
        "freezoner_profiles.proof_bank",
        "ALTER TABLE freezoner_profiles ADD COLUMN IF NOT EXISTS proof_bank TEXT",
    ),

    # FreeZoner — every drag-and-drop analysis is logged so the user
    # can browse history (and so we never lose a generated proposal
    # they liked). Image bytes themselves aren't stored — too heavy.
    (
        "freezoner_analyses",
        """
        CREATE TABLE IF NOT EXISTS freezoner_analyses (
            id              SERIAL PRIMARY KEY,
            profile_id      INTEGER REFERENCES freezoner_profiles(id) ON DELETE SET NULL,
            match_score     INTEGER,
            verdict         VARCHAR(20),
            analysis        JSONB NOT NULL,
            proposal        TEXT,
            model_used      VARCHAR(80),
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # Milestone plan (phased deliverables + payment splits) generated for a job.
    (
        "freezoner_analyses.milestones",
        """
        ALTER TABLE freezoner_analyses
        ADD COLUMN IF NOT EXISTS milestones JSONB
        """,
    ),
    # Outcome tracking — mark whether a sent proposal got a reply / interview / hire.
    # This turns win_probability from a guess into a measured number over time and
    # builds a dataset of winning proposals to few-shot from later.
    (
        "freezoner_analyses.outcomes",
        """
        ALTER TABLE freezoner_analyses
        ADD COLUMN IF NOT EXISTS applied BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS got_reply BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS got_interview BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS got_hire BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS predicted_win_prob NUMERIC,
        ADD COLUMN IF NOT EXISTS outcome_updated_at TIMESTAMP
        """,
    ),
    # Partial index for the Winning-Exemplar Retriever: fast lookup of a profile's
    # WON proposals (the few-shot exemplar source). parsed_job lives in the analysis
    # JSONB, so no new column is needed.
    (
        "freezoner_analyses.idx_wins",
        """
        CREATE INDEX IF NOT EXISTS idx_fz_wins
        ON freezoner_analyses(profile_id)
        WHERE got_hire OR got_interview
        """,
    ),

    # ===================================================================== #
    # Performance: core query indexes
    # ===================================================================== #
    # These indexes are defined in schema.sql, but schema.sql only runs when
    # a database is first created by hand — it is NOT applied at startup
    # (main.py calls init_db() + migrations.run(), never schema.sql). So any
    # database that drifted, was restored from a dump, or was built from an
    # older schema.sql ends up missing them and silently degrades to
    # sequential scans. Mirroring them here (CREATE INDEX IF NOT EXISTS) lets
    # the self-healing migration runner guarantee every install converges.
    #
    # The three compound indexes below additionally supersede the single-
    # column lead_id indexes for the "newest row per lead" access pattern
    # used by the leads-list / lead-detail / bulk-sender LATERAL joins
    # (… WHERE lead_id = $1 ORDER BY created_at DESC LIMIT 1). With only a
    # single-column lead_id index the planner still has to sort matched rows;
    # the compound (lead_id, ts DESC) index lets it walk straight to the
    # newest row. We drop the redundant single-column indexes afterwards so
    # bulk inserts (hundreds of leads/emails per scrape) don't pay to
    # maintain two overlapping indexes.
    (
        "idx_leads_created_at",
        "CREATE INDEX IF NOT EXISTS idx_leads_created_at ON leads(created_at DESC)",
    ),
    (
        "idx_leads_country",
        "CREATE INDEX IF NOT EXISTS idx_leads_country ON leads(country)",
    ),
    (
        "idx_leads_business_type",
        "CREATE INDEX IF NOT EXISTS idx_leads_business_type ON leads(business_type)",
    ),
    (
        "idx_leads_pipeline_run_created",
        """
        CREATE INDEX IF NOT EXISTS idx_leads_pipeline_run_created
        ON leads(pipeline_run_id, created_at DESC)
        """,
    ),
    (
        "drop_idx_leads_pipeline_run_id",
        "DROP INDEX IF EXISTS idx_leads_pipeline_run_id",
    ),
    (
        "idx_emails_lead_created",
        """
        CREATE INDEX IF NOT EXISTS idx_emails_lead_created
        ON emails(lead_id, created_at DESC)
        """,
    ),
    (
        "drop_idx_emails_lead_id",
        "DROP INDEX IF EXISTS idx_emails_lead_id",
    ),
    (
        "idx_emails_status",
        "CREATE INDEX IF NOT EXISTS idx_emails_status ON emails(status)",
    ),
    (
        "idx_emails_created_at",
        "CREATE INDEX IF NOT EXISTS idx_emails_created_at ON emails(created_at DESC)",
    ),
    (
        "idx_emails_tracking_pixel",
        "CREATE INDEX IF NOT EXISTS idx_emails_tracking_pixel ON emails(tracking_pixel_id)",
    ),
    (
        "idx_analysis_lead_analyzed",
        """
        CREATE INDEX IF NOT EXISTS idx_analysis_lead_analyzed
        ON website_analysis(lead_id, analyzed_at DESC)
        """,
    ),
    (
        "drop_idx_analysis_lead_id",
        "DROP INDEX IF EXISTS idx_analysis_lead_id",
    ),

    # ===================================================================== #
    # Multi-account mailer
    # ===================================================================== #
    # User-added sending/reading accounts for the Mailer screen. The
    # original single account still lives in .env and is surfaced in the UI
    # as a read-only "Default" account (id 0), so this table only holds the
    # EXTRA accounts the user adds. Passwords are stored in plaintext, same
    # as the existing .env credentials — this is a local, single-user
    # desktop app, so there's no secret store to lean on and obfuscation
    # would only give a false sense of security.
    (
        "email_accounts",
        """
        CREATE TABLE IF NOT EXISTS email_accounts (
            id          SERIAL PRIMARY KEY,
            label       TEXT,
            email       TEXT NOT NULL,
            password    TEXT NOT NULL,
            smtp_host   TEXT NOT NULL,
            smtp_port   INTEGER NOT NULL DEFAULT 587,
            imap_host   TEXT NOT NULL,
            imap_port   INTEGER NOT NULL DEFAULT 993,
            use_ssl     BOOLEAN NOT NULL DEFAULT FALSE,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # Remembers which account the Mailer picker is set to across restarts.
    # 0 (or absent) means the .env "Default" account.
    (
        "settings.active_email_account_id",
        """
        INSERT INTO settings (key, value) VALUES ('active_email_account_id', '0'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),

    # ===================================================================== #
    # Signature templates
    # ===================================================================== #
    # Named signatures the user can pick from on the Compose tab. The legacy
    # single signature (settings.mailer_signature) still works as the implicit
    # "Default" option; these are extra, reusable templates.
    (
        "signature_templates",
        """
        CREATE TABLE IF NOT EXISTS signature_templates (
            id          SERIAL PRIMARY KEY,
            name        TEXT NOT NULL,
            body        TEXT NOT NULL DEFAULT '',
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # Per-account default signature: a JSON map of {account_id: signature_id},
    # where account_id "0" is the .env Default account and signature_id 0 means
    # "the Default/global signature". Drives which signature pre-selects when
    # you pick an account on Compose.
    (
        "settings.account_signature_defaults",
        """
        INSERT INTO settings (key, value) VALUES ('account_signature_defaults', '{}'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    # Seed a starter template (idempotent by name) so there's an example to
    # pick immediately. Dollar-quoted so newlines/quotes pass through cleanly.
    (
        "signature_templates.seed_jumatechs",
        """
        INSERT INTO signature_templates (name, body)
        SELECT 'Jumatechs - Imran', $sig$Thanks & Regards
Imran Khan
Lead Software Engineer

P: +8801340966449
E: imran.rafa@jumatechs.com
W: https://jumatechs.com/$sig$
        WHERE NOT EXISTS (
            SELECT 1 FROM signature_templates WHERE name = 'Jumatechs - Imran'
        )
        """,
    ),

    # Flag marking leads scraped via the "Software / App-Dev Companies"
    # pipeline option, so they can be separated from regular leads at a glance
    # (and filtered in the dashboard) regardless of how business_type reads.
    (
        "leads.is_software_lead",
        """
        ALTER TABLE leads
        ADD COLUMN IF NOT EXISTS is_software_lead BOOLEAN NOT NULL DEFAULT FALSE
        """,
    ),

    # ===================================================================== #
    # Job applications: CV + AI cover letters for software/app-dev leads
    # ===================================================================== #
    # A "personal" email account (e.g. a job-search inbox) can hold a CV. The
    # cover-letter feature sends from such an account and attaches the CV.
    # cv_text feeds the LLM; cv_file keeps the original bytes so we can attach
    # the real document. Neither is ever returned to the UI.
    (
        "email_accounts.is_personal",
        "ALTER TABLE email_accounts ADD COLUMN IF NOT EXISTS is_personal BOOLEAN NOT NULL DEFAULT FALSE",
    ),
    (
        "email_accounts.cv_filename",
        "ALTER TABLE email_accounts ADD COLUMN IF NOT EXISTS cv_filename TEXT",
    ),
    (
        "email_accounts.cv_text",
        "ALTER TABLE email_accounts ADD COLUMN IF NOT EXISTS cv_text TEXT",
    ),
    (
        "email_accounts.cv_file",
        "ALTER TABLE email_accounts ADD COLUMN IF NOT EXISTS cv_file BYTEA",
    ),
    # Stamped when a job-application cover letter is sent to a lead (per-lead
    # or bulk). Drives the "Applied ✓" state and lets bulk skip already-applied
    # leads so re-runs don't double-send.
    (
        "leads.application_sent_at",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS application_sent_at TIMESTAMP",
    ),

    # ===================================================================== #
    # AutoPP — daily client-attracting social-post engine
    # ===================================================================== #
    # Every post AutoPP produces/sends. `autopp_` prefix avoids colliding with
    # any existing posts/settings semantics. status ∈ {sent, failed, draft};
    # mode ∈ {draft, make, ayrshare, official}; engine = provider/model (audit).
    (
        "autopp_posts",
        """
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
        )
        """,
    ),
    (
        "idx_autopp_posts_created_at",
        """
        CREATE INDEX IF NOT EXISTS idx_autopp_posts_created_at
        ON autopp_posts(created_at DESC)
        """,
    ),
    # Runtime knobs stored in the shared settings table (JSONB values). Seeded
    # ON CONFLICT DO NOTHING so a user's tweaks survive across restarts.
    (
        "settings.autopp_enabled",
        "INSERT INTO settings (key, value) VALUES ('autopp_enabled', 'false'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    (
        "settings.autopp_post_time",
        "INSERT INTO settings (key, value) VALUES ('autopp_post_time', '\"09:00\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    (
        "settings.autopp_post_mode",
        "INSERT INTO settings (key, value) VALUES ('autopp_post_mode', '\"draft\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    (
        "settings.autopp_content_mode",
        "INSERT INTO settings (key, value) VALUES ('autopp_content_mode', '\"trending\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    # Generation source: 'auto' generates from live research/pillars via the LLM;
    # 'manual' pulls a random not-yet-posted entry from the autopp_library.
    (
        "settings.autopp_gen_mode",
        "INSERT INTO settings (key, value) VALUES ('autopp_gen_mode', '\"auto\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    # Make.com webhook URL for post_mode='make' (user-editable in AutoPP settings,
    # falls back to the MAKE_WEBHOOK_URL env var when empty).
    (
        "settings.autopp_make_webhook_url",
        "INSERT INTO settings (key, value) VALUES ('autopp_make_webhook_url', '\"\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    # Pre-written post library (e.g. the BoltFusion 100 posts JSON). In manual
    # mode the engine picks a random row where posted = FALSE, publishes it, and
    # flips posted = TRUE so it is never re-sent.
    (
        "autopp_library",
        """
        CREATE TABLE IF NOT EXISTS autopp_library (
            id          SERIAL PRIMARY KEY,
            ext_id      INTEGER,
            content     TEXT        NOT NULL,
            category    TEXT,
            format      TEXT        DEFAULT 'text',
            posted      BOOLEAN     NOT NULL DEFAULT FALSE,
            posted_at   TIMESTAMP,
            created_at  TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_autopp_library_posted",
        """
        CREATE INDEX IF NOT EXISTS idx_autopp_library_posted
        ON autopp_library(posted)
        """,
    ),
    # Register AutoPP's writer as an LLM task so it routes through llm_client +
    # cost_tracker (and shows up on the AI-usage dashboard).
    (
        "ai_task_config.seed_autopp_writer",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('autopp_writer', 'ollama', 'qwen2.5:7b', 0.70, 1024)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    # CRM Sheet Sync — the LLM that maps leads into the Google Sheet's columns.
    (
        "ai_task_config.seed_sheet_mapper",
        """
        INSERT INTO ai_task_config (task_name, provider, model, temperature, max_tokens)
        VALUES ('sheet_mapper', 'ollama', 'qwen2.5:7b', 0.20, 700)
        ON CONFLICT (task_name) DO NOTHING
        """,
    ),
    # CRM Sheet Sync settings (the service-account JSON is encrypted at rest by
    # security.py; only the sheet URL / tab are stored in the clear).
    (
        "settings.crm_sheet_url",
        "INSERT INTO settings (key, value) VALUES ('crm_sheet_url', '\"\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    (
        "settings.crm_sheet_tab",
        "INSERT INTO settings (key, value) VALUES ('crm_sheet_tab', '\"Leads\"'::jsonb) "
        "ON CONFLICT (key) DO NOTHING",
    ),
    # ----------------------------------------------------------------- #
    # Automated follow-up sequences (multi-touch outreach).
    # 2026 cold-email data: the first email earns ~58% of replies, the
    # remaining ~42% come from follow-ups. We enroll every lead that
    # receives an initial cold email into a sequence and auto-send
    # follow-ups (a new angle each touch) until they reply, bounce, or
    # we exhaust the configured number of touches.
    # ----------------------------------------------------------------- #
    (
        "emails.sequence_step",
        """
        ALTER TABLE emails
        ADD COLUMN IF NOT EXISTS sequence_step INTEGER NOT NULL DEFAULT 1
        """,
    ),
    (
        "emails.parent_email_id",
        """
        ALTER TABLE emails
        ADD COLUMN IF NOT EXISTS parent_email_id INTEGER
            REFERENCES emails(id) ON DELETE SET NULL
        """,
    ),
    (
        "email_sequences",
        """
        CREATE TABLE IF NOT EXISTS email_sequences (
            id              SERIAL PRIMARY KEY,
            lead_id         INTEGER NOT NULL UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
            -- 'active'    : still sending follow-ups
            -- 'replied'   : lead replied — stop (the win condition)
            -- 'completed' : sent all configured touches, no reply
            -- 'stopped'   : bounced / manually halted
            status          TEXT NOT NULL DEFAULT 'active',
            current_step    INTEGER NOT NULL DEFAULT 1,  -- touches sent so far (1 = initial)
            max_steps       INTEGER NOT NULL DEFAULT 4,  -- total touches incl. initial
            next_run_at     TIMESTAMP,                   -- when the next follow-up is due
            last_sent_at    TIMESTAMP,                   -- when the most recent touch went out
            stop_reason     TEXT,                        -- lead_replied | bounced | max_reached | manual
            from_name       TEXT,                        -- preserve sender display name across touches
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_email_sequences_due",
        # Hot query: "active sequences whose next touch is due". A partial
        # index on (status, next_run_at) keeps the scheduler tick O(due-rows).
        """
        CREATE INDEX IF NOT EXISTS idx_email_sequences_due
        ON email_sequences(next_run_at)
        WHERE status = 'active'
        """,
    ),
    (
        "settings.followups",
        # Cadence defaults align with 2026 best practice: 4 touches total,
        # spaced 3 / 4 / 7 days, sent in the recipient-friendly mid-morning
        # window (server local time). Gaps array is indexed by (step-1):
        # gap before touch N = followup_gap_days[N-2].
        """
        INSERT INTO settings (key, value) VALUES
            ('followups_enabled',         'true'::jsonb),
            ('followup_max_steps',        '4'::jsonb),
            ('followup_gap_days',         '[3, 4, 7]'::jsonb),
            ('followup_window_start_hour','9'::jsonb),
            ('followup_window_end_hour',  '12'::jsonb)
        ON CONFLICT (key) DO NOTHING
        """,
    ),
    # ----------------------------------------------------------------- #
    # Pronunciation coach — per-attempt history so the learner can see
    # their score improve over time (and we can show per-word bests).
    # ----------------------------------------------------------------- #
    (
        "pronunciation_attempts",
        """
        CREATE TABLE IF NOT EXISTS pronunciation_attempts (
            id          SERIAL PRIMARY KEY,
            target      TEXT    NOT NULL,        -- word/phrase practiced
            accent      TEXT,                    -- 'American' | 'British'
            score       INTEGER NOT NULL DEFAULT 0,
            is_correct  BOOLEAN NOT NULL DEFAULT FALSE,
            heard       TEXT,                    -- phonetic of what was said
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_pron_attempts_created",
        """
        CREATE INDEX IF NOT EXISTS idx_pron_attempts_created
        ON pronunciation_attempts(created_at DESC)
        """,
    ),
    # ----------------------------------------------------------------- #
    # Deliverability — suppression list. Hard-bounced or opted-out
    # addresses we must never email again (2026 rule: suppress hard
    # bounces same-day, never retry — protects sender reputation).
    # ----------------------------------------------------------------- #
    (
        "suppressed_recipients",
        """
        CREATE TABLE IF NOT EXISTS suppressed_recipients (
            id          SERIAL PRIMARY KEY,
            email       TEXT NOT NULL UNIQUE,
            reason      TEXT,                    -- 'bounce' | 'opt_out' | 'manual'
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # ----------------------------------------------------------------- #
    # Extra lead fields to match the Bolt Fusion CRM sheet's columns so
    # nothing the sheet tracks is lost on sync. job_title = the contact's
    # role; company_linkedin/facebook_url/twitter_url = the business's
    # social profiles (auto-extracted from the website during analysis);
    # entity_type = how the lead was sourced (Manual / Google Maps / …).
    # (Company City already maps to the existing leads.city column.)
    # ----------------------------------------------------------------- #
    (
        "leads.job_title",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS job_title VARCHAR(255)",
    ),
    (
        "leads.company_linkedin",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS company_linkedin VARCHAR(500)",
    ),
    (
        "leads.facebook_url",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS facebook_url VARCHAR(500)",
    ),
    (
        "leads.twitter_url",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS twitter_url VARCHAR(500)",
    ),
    (
        "leads.entity_type",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS entity_type VARCHAR(100)",
    ),
    # ----------------------------------------------------------------- #
    # Intent / buying signals (workers/signals.py). `signals` holds the
    # detection blob {hiring, tech, news, top, score, detected_at};
    # `signal_score` is denormalized 0-100 for cheap filter/sort of
    # "hot" leads in the dashboard without unpacking the JSONB.
    # ----------------------------------------------------------------- #
    (
        "leads.signals",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS signals JSONB DEFAULT '{}'::jsonb",
    ),
    (
        "leads.signal_score",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS signal_score INTEGER NOT NULL DEFAULT 0",
    ),
    (
        "idx_leads_signal_score",
        "CREATE INDEX IF NOT EXISTS idx_leads_signal_score ON leads(signal_score DESC)",
    ),
    # Outreach strategy (workers/strategist.py): the decided email type +
    # angle + hook + offer + proof + tone + confidence the writer renders.
    (
        "leads.outreach_strategy",
        "ALTER TABLE leads ADD COLUMN IF NOT EXISTS outreach_strategy JSONB DEFAULT '{}'::jsonb",
    ),
    # ----------------------------------------------------------------- #
    # FIMA — AI UI/UX design assistant. A "run" bundles uploaded inputs
    # (screenshots on disk, HTML/CSS/other files with extracted text) plus
    # free-text notes, and (from Phase 2) versioned AI outputs. Inputs live
    # on disk under the fima data dir, referenced by path.
    # ----------------------------------------------------------------- #
    (
        "fima_runs",
        """
        CREATE TABLE IF NOT EXISTS fima_runs (
            id           SERIAL PRIMARY KEY,
            title        TEXT NOT NULL DEFAULT 'Untitled',
            output_mode  TEXT NOT NULL DEFAULT 'html',  -- 'html' | 'prompt' | 'nextjs'
            notes        TEXT,
            created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "fima_inputs",
        """
        CREATE TABLE IF NOT EXISTS fima_inputs (
            id          SERIAL PRIMARY KEY,
            run_id      INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
            kind        TEXT NOT NULL,                 -- 'image' | 'text' | 'file'
            filename    TEXT,
            file_path   TEXT NOT NULL,                 -- relative path under the fima data dir
            content     TEXT,                          -- decoded text for text inputs
            mime        TEXT,
            byte_size   INTEGER,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_fima_inputs_run",
        "CREATE INDEX IF NOT EXISTS idx_fima_inputs_run ON fima_inputs(run_id)",
    ),
    # FIMA generated outputs, versioned per run. Phase 2 stores HTML; the same
    # table carries prompt / Next.js output later. feedback/base_version record
    # the Phase 3 refine that produced a version.
    (
        "fima_outputs",
        """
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
            created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_fima_outputs_run",
        "CREATE INDEX IF NOT EXISTS idx_fima_outputs_run ON fima_outputs(run_id, version)",
    ),
    # Plan-then-design: the structured design brief FIMA wrote before building
    # this version (shown in the UI). Null for refine/update versions.
    (
        "fima_outputs.plan",
        "ALTER TABLE fima_outputs ADD COLUMN IF NOT EXISTS plan JSONB",
    ),
    # Conversational FIMA: a per-run thread of chat turns + agent step events
    # (plan / edit / screenshot / critique / fix / final / error). This is what
    # the chat panel renders. `output_id` links an assistant/step row to the
    # fima_outputs version it produced; `shot_path` is a self-screenshot the
    # agent took of its own render (relative to the fima data root).
    (
        "fima_messages",
        """
        CREATE TABLE IF NOT EXISTS fima_messages (
            id          SERIAL PRIMARY KEY,
            run_id      INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
            role        TEXT NOT NULL,                 -- 'user' | 'assistant' | 'step'
            kind        TEXT,                          -- step kind (plan/edit/screenshot/critique/fix/final/error)
            content     TEXT,
            output_id   INTEGER,
            shot_path   TEXT,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_fima_messages_run",
        "CREATE INDEX IF NOT EXISTS idx_fima_messages_run ON fima_messages(run_id, id)",
    ),
    # Live turn state for the chat: 'idle' when nothing is running, 'running'
    # while the agent is building / self-correcting (the UI polls on this).
    # `status_detail` is a short human label for the current step.
    (
        "fima_runs.status",
        "ALTER TABLE fima_runs ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'idle'",
    ),
    (
        "fima_runs.status_detail",
        "ALTER TABLE fima_runs ADD COLUMN IF NOT EXISTS status_detail TEXT",
    ),
    # FIMA OUTPUT: a real, runnable project scaffolded from a finished design in a
    # chosen format (html / nextjs / pro_nest / pro_django / figma), optionally
    # committed + pushed to GitHub. `path` is relative to the projects root;
    # `summary` is the post-export report shown to the user (run cmd, admin URL,
    # API docs URL, etc.); repo_url/branch/last_commit track the GitHub push.
    (
        "fima_projects",
        """
        CREATE TABLE IF NOT EXISTS fima_projects (
            id            SERIAL PRIMARY KEY,
            run_id        INTEGER NOT NULL REFERENCES fima_runs(id) ON DELETE CASCADE,
            source_output INTEGER,
            format        TEXT NOT NULL,
            path          TEXT,
            status        TEXT NOT NULL DEFAULT 'pending',  -- pending|generating|ready|error|pushing
            detail        TEXT,
            repo_url      TEXT,
            branch        TEXT,
            last_commit   TEXT,
            summary       JSONB,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "idx_fima_projects_run",
        "CREATE INDEX IF NOT EXISTS idx_fima_projects_run ON fima_projects(run_id, id)",
    ),
    # AI usage dashboard: real status (ok / error / skipped), the error class,
    # billing class (free tier / paid API / subscription / local), thinking
    # tokens, and whether cost_usd is an estimate. Additive only.
    (
        "ai_calls.usage_detail",
        """
        ALTER TABLE ai_calls
            ADD COLUMN IF NOT EXISTS status           TEXT,
            ADD COLUMN IF NOT EXISTS error_kind       TEXT,
            ADD COLUMN IF NOT EXISTS billing          TEXT,
            ADD COLUMN IF NOT EXISTS thinking_tokens  INTEGER DEFAULT 0,
            ADD COLUMN IF NOT EXISTS cost_is_estimate BOOLEAN DEFAULT TRUE
        """,
    ),
    (
        "ai_calls.usage_detail_backfill",
        """
        UPDATE ai_calls SET
            status  = CASE WHEN success THEN 'ok' ELSE 'error' END,
            billing = COALESCE(billing, CASE provider
                        WHEN 'claude_code' THEN 'subscription'
                        WHEN 'ollama'      THEN 'local'
                        WHEN 'claude'      THEN 'paid_api'
                        ELSE 'unknown' END),
            error_kind = COALESCE(error_kind, CASE WHEN success THEN NULL ELSE 'unknown' END),
            error_message = COALESCE(error_message, CASE WHEN success THEN NULL
                        ELSE 'No error detail was recorded for this older call.' END)
        WHERE status IS NULL
        """,
    ),
    (
        "idx_ai_calls_provider_model",
        "CREATE INDEX IF NOT EXISTS idx_ai_calls_provider_model ON ai_calls(provider, model, created_at DESC)",
    ),
    # Send Mail: reusable message templates with {placeholders}.
    (
        "message_templates",
        """
        CREATE TABLE IF NOT EXISTS message_templates (
            id          SERIAL PRIMARY KEY,
            name        TEXT NOT NULL,
            subject     TEXT NOT NULL,
            body        TEXT NOT NULL,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    # --- Sign-in (routers/auth.py). The admin account is seeded on startup. ---
    (
        "users",
        """
        CREATE TABLE IF NOT EXISTS users (
            id             SERIAL PRIMARY KEY,
            email          VARCHAR(255) UNIQUE NOT NULL,
            password_hash  TEXT NOT NULL,
            name           VARCHAR(120),
            role           VARCHAR(20) NOT NULL DEFAULT 'user',
            is_active      BOOLEAN NOT NULL DEFAULT TRUE,
            created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login_at  TIMESTAMP
        )
        """,
    ),
    (
        "user_sessions",
        """
        CREATE TABLE IF NOT EXISTS user_sessions (
            id            SERIAL PRIMARY KEY,
            user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash    CHAR(64) UNIQUE NOT NULL,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at    TIMESTAMP NOT NULL
        )
        """,
    ),
]


async def run() -> None:
    """Apply all pending migrations. Safe to call on every startup."""
    applied: list[str] = []
    for name, sql in _MIGRATIONS:
        try:
            await execute(sql)
            applied.append(name)
        except Exception as e:  # noqa: BLE001
            # A single failing migration should not prevent the app from
            # booting — log and continue. (In practice these DDLs are
            # either no-ops or they succeed.)
            log.warning("[migrations] %s failed: %s", name, e)
    if applied:
        log.info("[migrations] applied %d steps: %s", len(applied), ", ".join(applied))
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
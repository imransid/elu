"""
EluInstnt — FastAPI Backend
============================
Main entry point for the Python backend.
Electron spawns this as a child process on app launch.

Run manually for development:
    cd backend && uvicorn main:app --reload --port 8000

Endpoints (Module 1):
    GET  /              → Welcome message
    GET  /health        → Health check (frontend polls this on startup)
    GET  /db-test       → Test database connection
    GET  /api/stats     → Dashboard stats (leads, emails, etc.)
"""

from __future__ import annotations

import os
import re
import json
import logging
from datetime import datetime, date, timedelta
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Body, UploadFile, File, Form, Request
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# Import our database module
from db.connection import init_db, close_db, fetch_all, fetch_one, execute, get_pool
from db import migrations as db_migrations

# Background workers (real pipeline implementation)
from workers import pipeline as pipeline_worker
from workers import bulk_sender as bulk_sender_worker
from workers import bulk_status_sender
from workers import freezoner as freezoner_worker
from workers import registry as task_registry
from workers import sender as sender_worker
from workers import tracker as reply_tracker
from workers import sequences as followup_sequences
from workers import tracking_diagnostic
from workers import ollama_client as ollama_client
from workers import llm_client, claude_client
from workers import leads_io
from workers.lead_filters import lead_filter_clause
from workers import whatsapp_writer
from workers import mailer
from workers import email_accounts
from workers import signatures
from workers import cover_letter
from workers.autopp import scheduler as autopp_scheduler
from routers import autopp as autopp_router
from routers import autopp_connect as autopp_connect_router
from routers import backup as backup_router
from routers import crm as crm_router
from routers import pronunciation as pronunciation_router
from routers import deliverability as deliverability_router
from routers import fima as fima_router
from routers import send_mail as send_mail_router
from routers import ai_settings as ai_settings_router
from routers import auth as auth_router
from workers import ai_core
from workers.ai_core import AIError
import security  # noqa: E402 — secret masking/encryption for settings

_ai_log = logging.getLogger("eluinstnt.ai")
from workers.quirlbot_prompt import (
    DEFAULT_PLAYBOOK,
    HUMANFORGE_SYSTEM,
    build_rewrite_prompt,
    build_research_prompt,
    now_iso,
    stamp_defaults,
)
import copy as _copy


# Load .env file (looks in parent directory since we run from backend/)
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '..', '.env'))


# ==============================================
# APP LIFECYCLE
# ==============================================
# The lifespan context manager runs code on
# startup (before the yield) and shutdown (after).

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs on app startup and shutdown.
    - Startup: connect to database
    - Shutdown: close database pool

    ELU_TEST_INSTANCE=1 starts a request-only copy (for testing next to the
    real app on another port): it applies migrations but leaves running
    pipelines alone and doesn't start the schedulers, which would otherwise
    double-send follow-ups and posts.
    """
    print("[EluInstnt] 🚀 Starting backend...")
    test_instance = os.getenv("ELU_TEST_INSTANCE") == "1"
    schedulers_started = False

    # --- STARTUP ---
    try:
        await init_db()
        # Apply any pending idempotent schema migrations so new tables /
        # columns added in later versions are always present, even on
        # installs that were initialized before those features existed.
        await db_migrations.run()
        # Pipelines run as in-process tasks, so a run still marked 'running'
        # at startup was killed by a restart/crash. Close it out — otherwise
        # the UI shows it as live forever.
        if not test_instance:
            try:
                await execute(
                    """
                    UPDATE pipeline_runs
                    SET status = 'failed', finished_at = NOW(),
                        error_message = COALESCE(error_message,
                            'Interrupted: the app was closed or restarted while this pipeline was running.')
                    WHERE status = 'running'
                    """
                )
            except Exception as e:  # noqa: BLE001
                print(f"[EluInstnt] Could not close interrupted pipelines: {e}")
        # Sign-in: create the admin account on first run (never overwrites it).
        await auth_router.seed_admin()
        # Encrypt any API keys still stored as plaintext (one-time, idempotent).
        import security
        await security.migrate_plaintext_secrets()
        if test_instance:
            print("[EluInstnt] Test instance: schedulers and pipeline cleanup are OFF.")
        else:
            # Start the IMAP reply-tracker loop. It self-disables cleanly if
            # SMTP/IMAP credentials are missing, so this is always safe.
            reply_tracker.start()
            # Follow-up sequence scheduler. Sends multi-touch follow-ups on a
            # cadence and auto-stops when a lead replies. Self-disables cleanly
            # when followups_enabled=false or SMTP isn't configured.
            followup_sequences.start()
            # AutoPP daily post scheduler. Self-disables cleanly when
            # autopp_enabled=false or required keys are missing, so always safe.
            autopp_scheduler.start()
            schedulers_started = True
        print("[EluInstnt] ✓ Backend ready on http://localhost:8000")
    except Exception as e:
        print(f"[EluInstnt] ✗ Startup failed: {e}")
        raise

    yield  # App runs here, handling requests

    # --- SHUTDOWN ---
    print("[EluInstnt] Shutting down...")
    if schedulers_started:
        reply_tracker.stop()
        followup_sequences.stop()
        autopp_scheduler.stop()
    # Cancel any pipeline workers that are still in-flight so their
    # asyncio tasks exit cleanly before we close the DB pool.
    task_registry.cancel_all()
    await close_db()
    print("[EluInstnt] ✓ Goodbye!")


# ==============================================
# CREATE THE FASTAPI APP
# ==============================================
app = FastAPI(
    title="EluInstnt API",
    description="Local AI-powered lead generation and cold outreach backend",
    version="1.0.0",
    lifespan=lifespan,
)

# Allow the Electron frontend (and dev server) to make requests
# During dev, Vite runs on localhost:5173 and Electron loads from there
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],           # Allow all origins (safe for local app)
    allow_credentials=True,
    allow_methods=["*"],           # Allow all HTTP methods
    allow_headers=["*"],           # Allow all headers
    # Let the UI read download filenames (exports are cross-origin: Vite/file:// → :8000).
    expose_headers=["Content-Disposition"],
)

# Tag AI calls with the module that made them (FreeZoner, FIMA, Pronunciation…)
# so the AI Usage dashboard can break usage down per module. Pure ASGI so the
# context variable reaches the endpoint and any task it spawns.
_AI_MODULE_PREFIXES = (
    ("/api/freezoner", "freezoner"),
    ("/api/fima", "fima"),
    ("/api/pronunciation", "pronunciation"),
    ("/api/autopp", "autopp_writer"),
    ("/api/quirlbot", "quirlbot"),
    ("/api/crm", "sheet_mapper"),
)


class _AIModuleContext:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path") or ""
            for prefix, name in _AI_MODULE_PREFIXES:
                if path.startswith(prefix):
                    token = ai_core.current_module.set(name)
                    try:
                        return await self.app(scope, receive, send)
                    finally:
                        ai_core.current_module.reset(token)
        return await self.app(scope, receive, send)


app.add_middleware(_AIModuleContext)


@app.exception_handler(AIError)
async def _ai_error_handler(request: Request, exc: AIError):
    """Every classified AI failure reaches the UI with a message that says what
    to do, plus a machine-readable code (and retry time when there is one)."""
    _ai_log.warning("[ai] %s %s -> %s", request.method, request.url.path, exc.log_line())
    headers = {"Retry-After": str(int(exc.retry_after))} if exc.retry_after else None
    return JSONResponse(status_code=exc.http_status, content={"detail": exc.message, **exc.to_dict()},
                        headers=headers)


# Feature routers — kept out of this (~2,500-line) module. AutoPP owns
# everything under /api/autopp.
app.include_router(autopp_router.router)
app.include_router(autopp_connect_router.router)
app.include_router(backup_router.router)
app.include_router(crm_router.router)
app.include_router(pronunciation_router.router)
app.include_router(deliverability_router.router)
app.include_router(fima_router.router)
app.include_router(send_mail_router.router)
app.include_router(ai_settings_router.router)
app.include_router(auth_router.router)


# ==============================================
# LEADS IMPORT / EXPORT
# ==============================================

@app.get("/api/leads/export")
async def export_leads(
    pipeline_run_id: int | None = None,
    status: str | None = None,
    format: str = "xlsx",
    columns: str | None = None,
):
    """Stream an .xlsx (default) or .csv download of all (or filtered) leads.

    Query params:
        pipeline_run_id: Limit to one pipeline run.
        status:          Limit to leads whose latest email has this status.
        format:          "xlsx" or "csv".
        columns:         Comma-separated lead-table column ids (the UI's
                         shared Columns choice); omitted = full column set.
    """
    if format not in ("xlsx", "csv"):
        raise HTTPException(status_code=400, detail="format must be 'xlsx' or 'csv'")
    exporter = leads_io.export_leads_to_csv if format == "csv" else leads_io.export_leads_to_xlsx
    column_ids = [c.strip() for c in (columns or "").split(",") if c.strip()] or None
    try:
        blob = await exporter(
            pipeline_run_id=pipeline_run_id,
            status_filter=status,
            columns=column_ids,
        )
    except RuntimeError as e:
        # openpyxl missing — surface a usable error to the UI.
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Export failed: {e}")

    # Filename includes today's date so users can keep multiple snapshots;
    # a single list is named after its search ("bakery_bangladesh_…").
    stem = "eluinstnt_leads"
    if pipeline_run_id is not None:
        run = await fetch_one(
            "SELECT business_type, location FROM pipeline_runs WHERE id = $1",
            pipeline_run_id,
        )
        if run:
            slug = re.sub(
                r"[^a-z0-9]+", "-", f"{run['business_type']} {run['location']}".lower()
            ).strip("-")
            stem = slug or f"list_{pipeline_run_id}"
    filename = f"{stem}_{date.today().isoformat()}.{format}"

    return Response(
        content=blob,
        media_type=(
            "text/csv; charset=utf-8"
            if format == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # Tells browsers/Electron not to cache stale exports.
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/leads/import")
async def import_leads(file: UploadFile = File(...)):
    """Upload an .xlsx or .csv file of leads.

    Returns:
        ``ImportSummary`` as a dict — see workers.leads_io for shape.
        Top-line numbers (inserted/updated/unchanged/skipped/errors)
        plus per-row outcomes for the UI to surface.
    """
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="No file uploaded.")

    # We rely on extension rather than MIME type because Electron's file
    # picker hands us inconsistent MIME types depending on the host OS.
    name_lower = file.filename.lower()
    file_bytes = await file.read()

    # Bound the file size so a malicious / accidental 1GB upload doesn't
    # OOM the backend. 25MB covers ~50k-row spreadsheets — plenty for
    # any reasonable workflow.
    if len(file_bytes) > 25 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=f"File is {len(file_bytes) / 1024 / 1024:.1f}MB. Max is 25MB.",
        )

    try:
        if name_lower.endswith((".xlsx", ".xlsm")):
            summary = await leads_io.import_leads_from_xlsx(file_bytes, file.filename)
        elif name_lower.endswith(".csv"):
            summary = await leads_io.import_leads_from_csv(file_bytes, file.filename)
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type {file.filename!r}. Use .xlsx or .csv.",
            )
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Import failed: {e}")

    return summary.to_dict()


# ==============================================
# CUSTOM JSON SERIALIZER
# ==============================================
# asyncpg returns datetime objects that need to be
# converted to strings for JSON responses.

def serialize_row(row: dict) -> dict:
    """Convert a database row dict to JSON-safe format."""
    if row is None:
        return None
    result = {}
    for key, value in row.items():
        if isinstance(value, (datetime, date)):
            result[key] = value.isoformat()
        else:
            result[key] = value
    return result


def serialize_rows(rows: list) -> list:
    """Convert a list of database row dicts to JSON-safe format."""
    return [serialize_row(row) for row in rows]


# ==============================================
# ROUTES — Module 1: Health & DB Test
# ==============================================

@app.get("/")
async def root():
    """
    Welcome endpoint. Just confirms the API is running.
    """
    return {
        "app": "EluInstnt",
        "status": "running",
        "message": "Local AI-powered lead generation backend",
        "version": "1.0.0"
    }


@app.get("/health")
async def health_check():
    """
    Health check endpoint.
    The Tauri frontend polls this on startup to know
    when the backend is ready. Returns 200 = ready.
    """
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat()
    }


@app.get("/db-test")
async def db_test():
    """
    Test the database connection.
    Runs a simple query to verify Postgres is reachable
    and the schema is set up correctly.
    """
    try:
        # Test 1: Basic connectivity
        result = await fetch_one("SELECT NOW() as current_time, version() as pg_version")

        # Test 2: Check tables exist
        tables = await fetch_all(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
            ORDER BY table_name
            """
        )
        table_names = [t["table_name"] for t in tables]

        # Test 3: Count rows in each table
        counts = {}
        for table in table_names:
            # Safe because table_names come from information_schema, not user input
            count_result = await fetch_one(f"SELECT COUNT(*) as count FROM {table}")
            counts[table] = count_result["count"]

        return {
            "status": "connected",
            "database_time": result["current_time"].isoformat(),
            "postgres_version": result["pg_version"][:60],
            "tables": table_names,
            "row_counts": counts,
            "message": "All systems operational ✓"
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Database connection failed: {str(e)}"
        )


@app.get("/api/stats/weekly")
async def get_weekly_stats():
    """
    Per-day counts for the last 7 days (oldest first). Drives the
    Recharts bar chart on the Stats screen. All values are integers.
    """
    try:
        # generate_series builds the 7 day slots even when there are no
        # matching emails, so the chart never has gaps.
        rows = await fetch_all(
            """
            WITH days AS (
                SELECT generate_series(
                    (CURRENT_DATE - INTERVAL '6 days')::date,
                    CURRENT_DATE::date,
                    INTERVAL '1 day'
                )::date AS day
            ),
            scraped_by_day AS (
                SELECT created_at::date AS day, COUNT(*)::int AS n
                FROM leads
                WHERE created_at >= CURRENT_DATE - INTERVAL '6 days'
                GROUP BY 1
            ),
            sent_by_day AS (
                SELECT sent_at::date AS day, COUNT(*)::int AS n
                FROM emails
                WHERE status IN ('sent','opened','replied','bounced')
                  AND sent_at IS NOT NULL
                  AND sent_at >= CURRENT_DATE - INTERVAL '6 days'
                GROUP BY 1
            ),
            opened_by_day AS (
                SELECT opened_at::date AS day, COUNT(*)::int AS n
                FROM emails
                WHERE status IN ('opened','replied')
                  AND opened_at IS NOT NULL
                  AND opened_at >= CURRENT_DATE - INTERVAL '6 days'
                GROUP BY 1
            ),
            replied_by_day AS (
                SELECT replied_at::date AS day, COUNT(*)::int AS n
                FROM emails
                WHERE status = 'replied'
                  AND replied_at IS NOT NULL
                  AND replied_at >= CURRENT_DATE - INTERVAL '6 days'
                GROUP BY 1
            )
            SELECT
                d.day,
                COALESCE(sc.n, 0) AS scraped,
                COALESCE(s.n, 0)  AS sent,
                COALESCE(o.n, 0)  AS opened,
                COALESCE(r.n, 0)  AS replied
            FROM days d
            LEFT JOIN scraped_by_day sc ON sc.day = d.day
            LEFT JOIN sent_by_day    s  ON s.day  = d.day
            LEFT JOIN opened_by_day  o  ON o.day  = d.day
            LEFT JOIN replied_by_day r  ON r.day  = d.day
            ORDER BY d.day ASC
            """
        )
        series = [
            {
                "day": row["day"].isoformat() if row.get("day") else None,
                "label": row["day"].strftime("%a") if row.get("day") else "",
                "sent": int(row["sent"] or 0),
                "opened": int(row["opened"] or 0),
                "replied": int(row["replied"] or 0),
                "scraped": int(row["scraped"] or 0),
            }
            for row in rows
        ]
        return {"series": series}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch weekly stats: {str(e)}")


@app.get("/api/stats/overview")
async def get_stats_overview(days: int = 14):
    """Everything the Analytics screen draws, in one round-trip.

    * totals   — lead-level counts. Funnel stages (emailed / opened / replied)
                 count LEADS, not email rows, so each stage is a subset of the
                 one before it.
    * daily    — leads found + emails sent per day for the last ``days`` days.
    * searches — per pipeline run: how many leads have an email, only a
                 phone/WhatsApp, or neither.
    * sources  — leads found by each source (a lead merged from two sources,
                 e.g. "google_maps+overture", counts for both).
    * quality  — leads per realness band.
    """
    days = max(7, min(int(days), 90))
    has = lambda col: f"COALESCE(TRIM(l.{col}), '') <> ''"  # noqa: E731
    stage = lambda statuses: (  # noqa: E731
        "EXISTS (SELECT 1 FROM emails e WHERE e.lead_id = l.id "
        f"AND e.status IN ({statuses}))"
    )
    try:
        totals = await fetch_one(
            f"""
            SELECT
                COUNT(*)::int AS leads,
                COUNT(*) FILTER (
                    WHERE l.created_at >= CURRENT_DATE - ($1::int - 1)
                )::int AS leads_in_range,
                COUNT(*) FILTER (WHERE {has('email')})::int AS with_email,
                COUNT(*) FILTER (WHERE {has('phone')})::int AS with_phone,
                COUNT(*) FILTER (WHERE {has('website')})::int AS with_website,
                COUNT(*) FILTER (WHERE {has('whatsapp')})::int AS with_whatsapp,
                COUNT(*) FILTER (
                    WHERE {has('email')} OR {has('phone')} OR {has('whatsapp')}
                )::int AS reachable,
                COUNT(*) FILTER (
                    WHERE {has('email')} AND {stage("'draft'")}
                )::int AS drafts_ready,
                COUNT(*) FILTER (
                    WHERE {stage("'sent','opened','replied','bounced'")}
                )::int AS emailed,
                COUNT(*) FILTER (WHERE {stage("'opened','replied'")})::int AS opened,
                COUNT(*) FILTER (WHERE {stage("'replied'")})::int AS replied
            FROM leads l
            """,
            days,
        )
        sent_today = await fetch_one(
            "SELECT COUNT(*)::int AS n FROM emails "
            "WHERE sent_at::date = CURRENT_DATE "
            "AND status IN ('sent','opened','replied','bounced')"
        )
        daily = await fetch_all(
            """
            SELECT d.day,
                   (SELECT COUNT(*) FROM leads
                     WHERE created_at::date = d.day)::int AS leads,
                   (SELECT COUNT(*) FROM emails
                     WHERE sent_at::date = d.day
                       AND status IN ('sent','opened','replied','bounced'))::int AS sent
            FROM (
                SELECT generate_series(
                    CURRENT_DATE - ($1::int - 1), CURRENT_DATE, INTERVAL '1 day'
                )::date AS day
            ) d
            ORDER BY d.day
            """,
            days,
        )
        searches = await fetch_all(
            f"""
            SELECT r.id, r.business_type, r.location, r.status, r.started_at,
                   COUNT(l.id)::int AS leads,
                   COUNT(l.id) FILTER (WHERE {has('email')})::int AS with_email,
                   COUNT(l.id) FILTER (
                       WHERE NOT {has('email')} AND ({has('phone')} OR {has('whatsapp')})
                   )::int AS phone_only,
                   COUNT(l.id) FILTER (
                       WHERE NOT {has('email')} AND NOT {has('phone')} AND NOT {has('whatsapp')}
                   )::int AS no_contact
            FROM pipeline_runs r
            LEFT JOIN leads l ON l.pipeline_run_id = r.id
            GROUP BY r.id
            ORDER BY r.started_at DESC
            LIMIT 12
            """
        )
        sources = await fetch_all(
            """
            SELECT src AS source, COUNT(*)::int AS leads
            FROM leads l,
                 unnest(string_to_array(COALESCE(NULLIF(l.source, ''), 'unknown'), '+')) AS src
            GROUP BY src
            ORDER BY leads DESC
            """
        )
        quality = await fetch_all(
            """
            SELECT CASE
                     WHEN realness_score IS NULL THEN 'unscored'
                     WHEN realness_score >= 70 THEN 'strong'
                     WHEN realness_score >= 45 THEN 'likely'
                     WHEN realness_score >= 25 THEN 'weak'
                     ELSE 'suspect'
                   END AS band,
                   COUNT(*)::int AS leads
            FROM leads
            GROUP BY 1
            """
        )
        return {
            "days": days,
            "totals": {**totals, "sent_today": sent_today["n"]},
            "daily": [
                {"day": r["day"].isoformat(), "leads": r["leads"], "sent": r["sent"]}
                for r in daily
            ],
            "searches": [
                {**r, "started_at": r["started_at"].isoformat() if r["started_at"] else None}
                for r in searches
            ],
            "sources": sources,
            "quality": quality,
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Failed to build analytics: {e}")


@app.get("/api/stats")
async def get_stats():
    """
    Dashboard statistics endpoint.
    Returns counts for the top stats bar:
    - Total leads
    - Emails sent today
    - Reply rate
    - Active pipelines
    """
    try:
        # Total leads
        total_leads = await fetch_one("SELECT COUNT(*) as count FROM leads")

        # Emails sent today
        emails_today = await fetch_one(
            "SELECT COUNT(*) as count FROM emails WHERE status != 'draft' AND sent_at::date = $1",
            date.today()
        )

        # Total emails sent (ever)
        total_sent = await fetch_one(
            "SELECT COUNT(*) as count FROM emails WHERE status != 'draft'"
        )

        # Total replies
        total_replies = await fetch_one(
            "SELECT COUNT(*) as count FROM emails WHERE status = 'replied'"
        )

        # Calculate reply rate (avoid division by zero)
        sent_count = total_sent["count"] if total_sent else 0
        reply_count = total_replies["count"] if total_replies else 0
        reply_rate = round((reply_count / sent_count * 100), 1) if sent_count > 0 else 0

        # Active pipeline runs
        active_pipelines = await fetch_one(
            "SELECT COUNT(*) as count FROM pipeline_runs WHERE status = 'running'"
        )

        # Recent pipeline runs (last 10)
        recent_runs = await fetch_all(
            """
            SELECT id, location, business_type, status,
                   leads_scraped, leads_analyzed, emails_sent,
                   started_at, finished_at
            FROM pipeline_runs
            ORDER BY started_at DESC
            LIMIT 10
            """
        )

        return {
            "total_leads": total_leads["count"],
            "emails_sent_today": emails_today["count"],
            "total_emails_sent": sent_count,
            "total_replies": reply_count,
            "reply_rate": reply_rate,
            "active_pipelines": active_pipelines["count"],
            "recent_runs": serialize_rows(recent_runs)
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch stats: {str(e)}"
        )


# ==============================================
# LEADS CRUD ENDPOINTS
# ==============================================

@app.get("/api/leads")
async def get_leads(
    page: int = 1,
    per_page: int = 25,
    status: str = None,
    country: str = None,
    business_type: str = None,
    search: str = None,
    is_software: bool = None,
    has_signal: bool = None,
    signal_type: str = None,
    min_signal: int = None,
    min_realness: int = None,
    sort: str = "recent",
):
    """
    Get paginated leads list, sorted by created_at DESC (newest first).

    Filters (shared with the bulk "Send Mail" via workers/lead_filters.py):
    ``search``, ``status`` (latest email's status, or "new" = no email yet),
    ``business_type``, ``country``, ``is_software``; ``has_signal`` (any
    intent signal), ``signal_type`` (hiring / funding / tech), ``min_signal``
    (score floor — 35+ means a hiring or news trigger); ``min_realness``.
    ``sort=signal`` / ``sort=realness`` order by those scores.
    """
    try:
        where, params = lead_filter_clause(
            status=status, country=country, business_type=business_type,
            search=search, is_software=is_software, has_signal=has_signal,
            signal_type=signal_type, min_signal=min_signal,
            min_realness=min_realness,
        )
        where_clause = f"WHERE {where}" if where else ""
        param_idx = len(params) + 1

        # Count with the same latest-email join as the rows below, so the
        # total and the pages agree (a status filter used to count leads with
        # ANY email of that status but list only those whose LATEST matches).
        count_query = f"""
            SELECT COUNT(*) as count
            FROM leads l
            LEFT JOIN LATERAL (
                SELECT status FROM emails WHERE lead_id = l.id ORDER BY created_at DESC LIMIT 1
            ) e ON true
            {where_clause}
        """
        total = await fetch_one(count_query, *params)

        # Fetch paginated leads with latest email status
        offset = (page - 1) * per_page

        query = f"""
            SELECT l.*,
                   e.status as email_status,
                   e.sent_at as email_sent_at,
                   e.subject as draft_subject,
                   wa.id as has_analysis
            FROM leads l
            LEFT JOIN LATERAL (
                SELECT status, sent_at, subject FROM emails WHERE lead_id = l.id ORDER BY created_at DESC LIMIT 1
            ) e ON true
            LEFT JOIN LATERAL (
                SELECT id FROM website_analysis WHERE lead_id = l.id LIMIT 1
            ) wa ON true
            {where_clause}
            ORDER BY {"l.signal_score DESC, " if sort == "signal" else ("l.realness_score DESC NULLS LAST, " if sort == "realness" else "")}l.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
        params.extend([per_page, offset])

        leads = await fetch_all(query, *params)

        return {
            "leads": serialize_rows(leads),
            "total": total["count"],
            "page": page,
            "per_page": per_page,
            "total_pages": max(1, -(-total["count"] // per_page)),  # Ceiling division
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch leads: {str(e)}")


# Declared before /api/leads/{lead_id} so "types" isn't parsed as an id.
@app.get("/api/leads/types")
async def get_lead_types():
    """Business types present in the leads table, most common first — the
    options of the Leads screen's Type filter."""
    rows = await fetch_all(
        """
        SELECT LOWER(TRIM(business_type)) AS value, COUNT(*)::int AS count
        FROM leads
        WHERE COALESCE(TRIM(business_type), '') <> ''
        GROUP BY 1
        ORDER BY count DESC, value
        """
    )
    return {"types": serialize_rows(rows)}


@app.get("/api/leads/{lead_id}")
async def get_lead_detail(lead_id: int):
    """
    Get full detail for a single lead, including
    analysis results and email history.
    """
    try:
        # Get the lead
        lead = await fetch_one("SELECT * FROM leads WHERE id = $1", lead_id)
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        # Get website analysis (if exists)
        analysis = await fetch_one(
            "SELECT * FROM website_analysis WHERE lead_id = $1 ORDER BY analyzed_at DESC LIMIT 1",
            lead_id
        )

        # Get all emails for this lead. Ordered by sequence_step so the
        # initial cold email and its follow-up touches read as a thread.
        emails = await fetch_all(
            "SELECT * FROM emails WHERE lead_id = $1 ORDER BY sequence_step ASC, created_at ASC",
            lead_id
        )

        # Follow-up sequence state (None if the lead was never enrolled).
        sequence = await followup_sequences.sequence_for_lead(lead_id)

        return {
            "lead": serialize_row(lead),
            "analysis": serialize_row(analysis),
            "emails": serialize_rows(emails),
            "sequence": serialize_row(sequence) if sequence else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch lead: {str(e)}")


# ==============================================
# FOLLOW-UP SEQUENCES
# ==============================================

@app.post("/api/sequences/{lead_id}/stop")
async def stop_followup_sequence(lead_id: int):
    """Manually halt a lead's follow-up sequence (e.g. you replied by hand)."""
    try:
        stopped = await followup_sequences.stop_sequence(lead_id, reason="manual")
        return {"stopped": stopped}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Failed to stop sequence: {e}")


@app.get("/api/sequences/stats")
async def followup_sequence_stats():
    """Aggregate sequence health for the dashboard.

    active    — sequences still sending follow-ups
    replied   — sequences that ended because the lead replied (the win)
    completed — ran every touch, no reply
    stopped   — bounced / manually halted
    due_soon  — active sequences whose next touch is within 24h
    """
    try:
        rows = await fetch_all(
            "SELECT status, COUNT(*)::int AS n FROM email_sequences GROUP BY status"
        )
        by_status = {r["status"]: r["n"] for r in rows}
        due = await fetch_one(
            """
            SELECT COUNT(*)::int AS n FROM email_sequences
            WHERE status='active' AND next_run_at IS NOT NULL
              AND next_run_at <= NOW() + INTERVAL '1 day'
            """
        )
        return {
            "active": by_status.get("active", 0),
            "replied": by_status.get("replied", 0),
            "completed": by_status.get("completed", 0),
            "stopped": by_status.get("stopped", 0),
            "due_soon": int(due["n"]) if due else 0,
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Failed to fetch sequence stats: {e}")


@app.post("/api/leads/{lead_id}/refresh-signals")
async def refresh_lead_signals(lead_id: int):
    """Re-detect intent signals (hiring / tech / funding-news) for one lead.

    On-demand version of the pipeline's Stage 2.6 — lets the user refresh a
    lead whose signal is stale (e.g. they just started hiring) without
    re-running the whole pipeline. Best-effort; detect_signals never raises.
    """
    from workers.signals import detect_signals

    lead = await fetch_one(
        "SELECT business_name, website FROM leads WHERE id = $1", lead_id
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    signals = await detect_signals(lead["business_name"], lead.get("website"))
    await execute(
        "UPDATE leads SET signals = $2, signal_score = $3 WHERE id = $1",
        lead_id, signals, int(signals.get("score") or 0),
    )
    return {"lead_id": lead_id, "signals": signals, "signal_score": signals.get("score", 0)}


@app.post("/api/leads/{lead_id}/refresh-strategy")
async def refresh_lead_strategy(lead_id: int, deep: bool = False):
    """Re-decide the outreach strategy (what email this lead needs) on demand.

    Pulls the lead's existing analysis + research bundle + signals and runs
    the strategist. ``deep=true`` does live web research (Claude Code). On-
    demand twin of the pipeline's Stage 2.7.
    """
    from workers.strategist import decide_strategy
    from workers.pipeline import _is_software_business_type
    from workers.analyzer import Analysis
    from workers.researcher import ResearchBundle

    lead = await fetch_one("SELECT * FROM leads WHERE id = $1", lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    # Reconstruct just enough analysis/bundle context from stored rows.
    arow = await fetch_one(
        "SELECT problems, opportunities, analyst_brief, raw_content "
        "FROM website_analysis WHERE lead_id = $1 ORDER BY analyzed_at DESC LIMIT 1",
        lead_id,
    )
    analysis = None
    if arow:
        analysis = Analysis(
            pages_crawled=[], problems=arow.get("problems") or [],
            opportunities=arow.get("opportunities") or [],
            raw_content=arow.get("raw_content") or "",
            source="ollama",
            analyst_brief=arow.get("analyst_brief"),
        )
    brow = await fetch_one("SELECT bundle FROM research_bundles WHERE lead_id = $1", lead_id)
    bundle = None
    if brow and isinstance(brow.get("bundle"), dict):
        b = brow["bundle"]
        bundle = ResearchBundle(
            recent_projects=b.get("recent_projects") or [],
            tech_mentions=b.get("tech_mentions") or [],
            values=b.get("values") or [],
            recent_post_title=b.get("recent_post_title"),
            team_size_signal=b.get("team_size_signal") or "unknown",
        )

    strategy = await decide_strategy(
        business_name=lead["business_name"],
        business_type=lead.get("business_type") or "",
        city=lead.get("city"), website=lead.get("website"),
        analysis=analysis, bundle=bundle, signals=lead.get("signals") or {},
        is_software_lead=bool(lead.get("is_software_lead"))
        or _is_software_business_type(lead.get("business_type") or ""),
        deep_web=bool(deep),
    )
    await execute(
        "UPDATE leads SET outreach_strategy = $2 WHERE id = $1", lead_id, strategy,
    )
    return {"lead_id": lead_id, "outreach_strategy": strategy}


@app.delete("/api/leads/{lead_id}")
async def delete_lead(lead_id: int):
    """
    Delete a lead and all associated data (cascading).
    The ON DELETE CASCADE in schema handles analysis + emails.
    """
    try:
        result = await execute("DELETE FROM leads WHERE id = $1", lead_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Lead not found")
        return {"status": "deleted", "lead_id": lead_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete lead: {str(e)}")


@app.post("/api/leads/cleanup-empty")
async def cleanup_empty_leads():
    """
    Delete every lead with no way to reach it: `website`, `email`, `phone`
    and `whatsapp` all NULL/blank. A phone-only lead is kept — the same
    rule the pipeline's own contactless prune uses.

    Background:
        After we added a post-scrape filter to the pipeline (workers/
        pipeline.py :: _drop_contactless_leads) freshly-scraped runs
        no longer leave dead-end rows in the table. This endpoint
        exposes the same operation as a one-shot for users who already
        have a backlog of contactless leads collected before the
        filter existed. Cascading FKs handle website_analysis,
        emails, and research_bundles automatically.

    We also subtract the number of pruned leads from each pipeline
    run's `leads_scraped` counter so the historic pipeline detail
    pages reflect the surviving lead count.
    """
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                # Snapshot which runs each victim belonged to so we can
                # decrement counters after the delete completes.
                victims = await conn.fetch(
                    """
                    SELECT id, pipeline_run_id
                      FROM leads
                     WHERE (website  IS NULL OR TRIM(website)  = '')
                       AND (email    IS NULL OR TRIM(email)    = '')
                       AND (phone    IS NULL OR TRIM(phone)    = '')
                       AND (whatsapp IS NULL OR TRIM(whatsapp) = '')
                    """
                )
                if not victims:
                    return {"status": "noop", "deleted": 0}

                ids = [int(v["id"]) for v in victims]
                await conn.execute("DELETE FROM leads WHERE id = ANY($1::int[])", ids)

                # Tally per-run drop counts and adjust pipeline_runs.
                tally: dict[int, int] = {}
                for v in victims:
                    rid = v["pipeline_run_id"]
                    if rid is None:
                        continue
                    tally[int(rid)] = tally.get(int(rid), 0) + 1
                for rid, n in tally.items():
                    await conn.execute(
                        """
                        UPDATE pipeline_runs
                           SET leads_scraped = GREATEST(0, leads_scraped - $2),
                               leads_dropped = COALESCE(leads_dropped, 0) + $2
                         WHERE id = $1
                        """,
                        rid, n,
                    )
        return {"status": "cleaned", "deleted": len(ids)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Failed to clean empty leads: {str(e)}")


@app.post("/api/leads/clear-all")
async def clear_all_leads_data():
    """
    Remove all leads (cascades website_analysis, emails, research_bundles),
    all pipeline run records, and all winning_examples rows.
    Settings and Quirlbot playbook / logs are not touched.
    """
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                n_winners = await conn.fetchval("SELECT COUNT(*)::bigint FROM winning_examples")
                n_leads = await conn.fetchval("SELECT COUNT(*)::bigint FROM leads")
                n_runs = await conn.fetchval("SELECT COUNT(*)::bigint FROM pipeline_runs")
                await conn.execute("DELETE FROM winning_examples")
                await conn.execute("DELETE FROM leads")
                await conn.execute("DELETE FROM pipeline_runs")
        return {
            "status": "cleared",
            "deleted_leads": int(n_leads),
            "deleted_pipeline_runs": int(n_runs),
            "deleted_winning_examples": int(n_winners),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear data: {str(e)}")


# ==============================================
# PIPELINE RUNS ENDPOINTS
# ==============================================

@app.get("/api/pipeline-runs")
async def get_pipeline_runs():
    """Get all pipeline runs, newest first."""
    try:
        runs = await fetch_all(
            "SELECT * FROM pipeline_runs ORDER BY started_at DESC LIMIT 50"
        )
        return {"runs": serialize_rows(runs)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/pipeline-runs/{run_id}")
async def get_pipeline_run(run_id: int):
    """Get a single pipeline run with its leads."""
    try:
        run = await fetch_one("SELECT * FROM pipeline_runs WHERE id = $1", run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Pipeline run not found")

        # Latest email status/subject too, so the live view can show the
        # same columns as the Leads screen (Status, Email subject).
        leads = await fetch_all(
            """
            SELECT l.*, e.status AS email_status, e.subject AS draft_subject
            FROM leads l
            LEFT JOIN LATERAL (
                SELECT status, subject FROM emails
                WHERE lead_id = l.id ORDER BY created_at DESC LIMIT 1
            ) e ON true
            WHERE l.pipeline_run_id = $1
            ORDER BY l.created_at DESC
            """,
            run_id
        )

        return {
            "run": serialize_row(run),
            "leads": serialize_rows(leads),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ==============================================
# PIPELINE CONTROL ENDPOINTS
# ==============================================

class StartPipelineBody(BaseModel):
    location: str = Field(..., min_length=1, max_length=200)
    business_type: str = Field(..., min_length=1, max_length=100)


@app.post("/api/pipeline/start")
async def start_pipeline(body: StartPipelineBody):
    """
    Create a pipeline_runs row and immediately spawn a background worker
    that scrapes real businesses from OpenStreetMap into the `leads` table
    and updates progress counters. The UI just polls /api/pipeline-runs/:id.
    """
    try:
        row = await fetch_one(
            """
            INSERT INTO pipeline_runs (location, business_type, status)
            VALUES ($1, $2, 'running')
            RETURNING id, location, business_type, status,
                      leads_scraped, leads_analyzed, emails_sent,
                      started_at, finished_at
            """,
            body.location.strip(),
            body.business_type.strip(),
        )
        if not row:
            raise HTTPException(status_code=500, detail="Failed to create pipeline run")

        # Kick off the real pipeline worker (non-blocking).
        pipeline_worker.spawn(
            run_id=row["id"],
            location=body.location.strip(),
            business_type=body.business_type.strip(),
        )

        return {"run_id": row["id"], "run": serialize_row(row)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to start pipeline: {str(e)}")


@app.post("/api/pipeline/{run_id}/cancel")
async def cancel_pipeline(run_id: int):
    """
    Mark a running pipeline as cancelled and actually stop the background
    worker (if one is running in this process).
    """
    try:
        run = await fetch_one("SELECT status FROM pipeline_runs WHERE id = $1", run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Pipeline run not found")
        if run["status"] in ("completed", "cancelled", "failed"):
            return {"status": run["status"], "run_id": run_id, "unchanged": True}

        # Flip DB status first so any pipeline loop polling status bails
        # out immediately even if cancelling the task races with its next
        # iteration.
        await execute(
            """
            UPDATE pipeline_runs
            SET status = 'cancelled', finished_at = NOW()
            WHERE id = $1
            """,
            run_id,
        )
        task_registry.cancel(run_id)

        return {"status": "cancelled", "run_id": run_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to cancel pipeline: {str(e)}")


@app.post("/api/emails/{email_id}/test-send")
async def test_send_email(email_id: int):
    """
    Send the draft to the configured TEST_EMAIL so the user can review it
    in their own inbox before approving bulk send. Does not mark the
    `emails` row as 'sent' — test sends are ephemeral by design.
    """
    email_row = await fetch_one(
        "SELECT id, subject, body, status FROM emails WHERE id = $1",
        email_id,
    )
    if not email_row:
        raise HTTPException(status_code=404, detail="Email not found")

    if not sender_worker.is_configured():
        raise HTTPException(
            status_code=400,
            detail=(
                "SMTP credentials not configured. Set SMTP_EMAIL and "
                "SMTP_PASSWORD in .env (for Gmail use an App Password "
                "from https://myaccount.google.com/apppasswords)."
            ),
        )

    try:
        result = await sender_worker.send_email(
            to=sender_worker.test_recipient(),
            subject=f"[TEST] {email_row['subject']}",
            body=email_row["body"],
            from_name="Alex (EluInstnt test)",
        )
    except sender_worker.SenderNotConfigured as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"SMTP send failed: {e}")

    return {
        "status": "sent",
        "email_id": email_id,
        "to": sender_worker.test_recipient(),
        "message_id": result.message_id,
        "tracking_pixel_id": result.tracking_pixel_id,
    }


@app.post("/api/emails/{email_id}/send-reply")
async def send_reply(email_id: int, body: dict):
    """Send the operator-approved response to a lead's inbound reply, threaded to the
    original email (In-Reply-To/References). Body: {"body": "..."} — the edited
    ``suggested_reply``. Records the sent reply as a threaded row and clears the
    suggestion so it doesn't re-surface."""
    import re as _re
    import config as _config

    text = ((body or {}).get("body") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Reply body is empty.")

    row = await fetch_one(
        """
        SELECT e.id, e.subject, e.message_id, e.reply_from, e.lead_id,
               l.email AS lead_email
        FROM emails e JOIN leads l ON l.id = e.lead_id
        WHERE e.id = $1
        """,
        email_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Email not found")
    if not sender_worker.is_configured():
        raise HTTPException(status_code=400, detail="SMTP credentials not configured.")

    # Reply to whoever actually replied; fall back to the lead's stored address.
    m = _re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", row.get("reply_from") or "")
    to_addr = (m.group(0) if m else "") or (row.get("lead_email") or "")
    if not to_addr or "@" not in to_addr:
        raise HTTPException(status_code=400, detail="No recipient address for this reply.")

    subj = (row.get("subject") or "").strip()
    if not _re.match(r"(?i)^\s*re\s*:", subj):
        subj = f"Re: {subj}" if subj else "Re:"

    try:
        result = await sender_worker.send_email(
            to=to_addr,
            subject=subj,
            body=text,
            from_name=_config.COMPANY_SENDER_NAME or "Alex",
            in_reply_to=row.get("message_id"),
            references=row.get("message_id"),
            track_open=False,   # a 1:1 conversation reply, not a tracked cold blast
        )
    except sender_worker.SenderNotConfigured as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"SMTP send failed: {e}")

    await execute(
        """
        INSERT INTO emails (lead_id, subject, body, status, message_id, sent_at, parent_email_id)
        VALUES ($1, $2, $3, 'sent', $4, NOW(), $5)
        """,
        row["lead_id"], subj, text, result.message_id, email_id,
    )
    await execute("UPDATE emails SET suggested_reply = NULL WHERE id = $1", email_id)
    return {"ok": True, "to": to_addr, "message_id": result.message_id}


@app.post("/api/pipeline/{run_id}/approve-send")
async def approve_bulk_send(run_id: int):
    """
    Approve the drafts for a pipeline run and spawn a background bulk-send
    worker that pushes every draft through SMTP with randomized delays.
    """
    run = await fetch_one("SELECT id, status FROM pipeline_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")

    if not sender_worker.is_configured():
        raise HTTPException(
            status_code=400,
            detail=(
                "SMTP credentials not configured. Set SMTP_EMAIL and "
                "SMTP_PASSWORD in .env to enable bulk send."
            ),
        )

    # If the run is already being driven by another task (scrape still
    # running, or a previous bulk-send in flight), refuse.
    existing = task_registry.get(run_id)
    if existing and not existing.done():
        raise HTTPException(
            status_code=409,
            detail="A worker is already running for this pipeline. Cancel it first.",
        )

    drafts = await fetch_one(
        """
        SELECT COUNT(*)::int AS n FROM emails e
        JOIN leads l ON l.id = e.lead_id
        WHERE l.pipeline_run_id = $1 AND e.status = 'draft'
          AND l.email IS NOT NULL AND l.email <> ''
        """,
        run_id,
    )
    pending = int(drafts["n"]) if drafts else 0
    if pending == 0:
        raise HTTPException(status_code=400, detail="No sendable drafts for this run.")

    bulk_sender_worker.spawn(run_id)

    return {"status": "approved", "run_id": run_id, "pending": pending}


# ==============================================
# EMAIL OPEN TRACKING PIXEL
# ==============================================
# Served as a raw 1x1 transparent GIF so email clients render it. We use a
# short path (`/t/{id}.gif`) to keep signatures tidy in the HTML body.

_TRANSPARENT_GIF = bytes.fromhex(
    "47494638396101000100800000ffffff00000021f90401000000002c00000000"
    "01000100000202044401003b"
)


@app.get("/t/{pixel_id}.gif")
async def tracking_pixel(pixel_id: str):
    """
    Mark an email as 'opened' the first time this pixel is fetched,
    then always respond with the transparent GIF (no caching).
    """
    try:
        # Only transition draft/sent → opened; never clobber 'replied'.
        await execute(
            """
            UPDATE emails
            SET status = 'opened', opened_at = COALESCE(opened_at, NOW())
            WHERE tracking_pixel_id = $1
              AND status IN ('sent', 'draft')
            """,
            pixel_id,
        )
    except Exception:
        # Tracking must never fail the image fetch.
        pass

    return Response(
        content=_TRANSPARENT_GIF,
        media_type="image/gif",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# ==============================================
# ONE-CLICK UNSUBSCRIBE  (RFC 8058)
# ==============================================
# Served at /u?t=<token>. The token is a signed+encrypted copy of the
# recipient address (security.make_unsub_token), so we recover the email
# with no DB lookup and can't be enumerated. Mailbox providers POST here
# for true one-click; a human clicking the link issues a GET. Both add the
# address to suppressed_recipients (the senders already skip that list) and
# stop any active follow-up sequence for that contact.

async def _suppress_email(addr: str) -> None:
    norm = (addr or "").strip().lower()
    if not norm:
        return
    await execute(
        """
        INSERT INTO suppressed_recipients (email, reason)
        VALUES ($1, 'opt_out')
        ON CONFLICT (email) DO NOTHING
        """,
        norm,
    )
    # Stop nudging anyone who opted out.
    await execute(
        """
        UPDATE email_sequences
           SET status = 'stopped', stop_reason = 'unsubscribed', updated_at = NOW()
         WHERE status = 'active'
           AND lead_id IN (SELECT id FROM leads WHERE lower(email) = $1)
        """,
        norm,
    )


@app.api_route("/u", methods=["GET", "POST"])
async def unsubscribe(t: str = ""):
    """Honor an unsubscribe (one-click POST or human GET)."""
    from security import read_unsub_token

    email = read_unsub_token(t)
    if email:
        try:
            await _suppress_email(email)
        except Exception:  # noqa: BLE001 — never 500 a provider's one-click POST
            pass

    page = (
        "<!doctype html><meta charset='utf-8'>"
        "<title>Unsubscribed</title>"
        "<div style=\"font:16px/1.6 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
        "max-width:480px;margin:14vh auto;padding:0 24px;color:#222;text-align:center\">"
        "<h2 style='margin:0 0 8px'>You're unsubscribed</h2>"
        "<p style='color:#666;margin:0'>You won't get any more emails from us. "
        "Sorry for the interruption.</p></div>"
    )
    return Response(content=page, media_type="text/html")


@app.post("/api/emails/scan-replies")
async def scan_replies_now():
    """Manually trigger the IMAP reply scan (normally runs every 60s)."""
    n = await reply_tracker.scan_once()
    return {"marked_replied": n}


# =============================================================================
# BULK SEND BY STATUS  +  TRACKING DIAGNOSTIC
# =============================================================================
# Powers the "Send Mail" button on the Leads dashboard. Unlike the existing
# /api/pipeline/{run_id}/approve-send (keyed by pipeline_run_id), this set of
# endpoints lets the user fire bulk sends against any subset of the leads
# table — picked by the same filters as the dashboard.

class BulkSendFilter(BaseModel):
    # Every Leads-screen filter must be listed here: pydantic drops unknown
    # fields, and a dropped filter would widen the send to more leads than
    # the list shows. Applied by workers/lead_filters.py.
    status: Optional[str] = None
    country: Optional[str] = None
    business_type: Optional[str] = None
    search: Optional[str] = None
    is_software: Optional[bool] = None
    has_signal: Optional[bool] = None
    signal_type: Optional[str] = None
    min_signal: Optional[int] = None
    min_realness: Optional[int] = None
    pipeline_run_id: Optional[int] = None   # one saved search list (Send Mail screen)
    lead_ids: Optional[list[int]] = None    # an explicit selection of leads
    template_id: Optional[int] = None       # send this saved template instead of each lead's draft


class BulkSendStartBody(BaseModel):
    filter: BulkSendFilter = Field(default_factory=BulkSendFilter)
    rate_per_min: int = 30
    daily_cap: Optional[int] = None
    track_open: bool = True
    track_reply: bool = True
    from_name: Optional[str] = None  # None -> config.COMPANY_SENDER_NAME (matches the signature)
    account_id: int = 0              # 0 -> .env Default, else email_accounts.id


@app.post("/api/bulk-send/preview")
async def bulk_send_preview(body: BulkSendFilter):
    """Audience breakdown for the Bulk Send modal."""
    return await bulk_status_sender.build_audience_preview(**body.model_dump())


class BulkSendSampleBody(BaseModel):
    filter: BulkSendFilter = Field(default_factory=BulkSendFilter)
    index: int = 0
    account_id: int = 0


@app.post("/api/bulk-send/sample")
async def bulk_send_sample(body: BulkSendSampleBody):
    """One message as it will go out, plus the sending address, so the modal
    can preview the email (From / To / Subject / body) before Start."""
    sample = await bulk_status_sender.build_send_sample(body.filter.model_dump(), body.index)
    try:
        from_email = (await email_accounts.resolve_smtp_cfg(body.account_id))["email"]
    except (sender_worker.SenderNotConfigured, ValueError):
        from_email = ""
    return {**sample, "from_email": from_email}


@app.post("/api/bulk-send/start")
async def bulk_send_start(body: BulkSendStartBody):
    """Spawn a status-aware bulk send. Returns the job_id immediately."""
    try:
        await email_accounts.resolve_smtp_cfg(body.account_id)
    except sender_worker.SenderNotConfigured:
        raise HTTPException(
            status_code=400,
            detail=(
                "SMTP credentials not configured. Set GMAIL_EMAIL and "
                "GMAIL_APP_PASSWORD in .env, or add an SMTP account, to enable bulk send."
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    preview = await bulk_status_sender.build_audience_preview(**body.filter.model_dump())
    if preview["drafts_ready"] == 0:
        raise HTTPException(
            status_code=400,
            detail=(
                "Nothing to send. The current filter has no draft emails "
                "with valid recipient addresses."
                if not body.filter.template_id
                else "Nothing to send. No lead in this selection has a valid "
                "address and hasn't been emailed yet."
            ),
        )
    job = bulk_status_sender.spawn_bulk_status_send(
        filter_=body.filter.model_dump(),
        rate_per_min=body.rate_per_min,
        daily_cap=body.daily_cap,
        track_open=body.track_open,
        track_reply=body.track_reply,
        from_name=body.from_name,
        account_id=body.account_id,
    )
    return {"job_id": job.id, "preview": preview}


@app.get("/api/bulk-send/{job_id}/progress")
async def bulk_send_progress(job_id: str, since_seq: int = 0):
    """Polled by the modal every ~700ms."""
    job = bulk_status_sender.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired")
    return job.snapshot(since_seq=since_seq)


@app.post("/api/bulk-send/{job_id}/cancel")
async def bulk_send_cancel(job_id: str):
    """Cooperative cancel — worst case wait = 1 SMTP round-trip."""
    cancelled = bulk_status_sender.cancel_job(job_id)
    if not cancelled:
        raise HTTPException(
            status_code=404,
            detail="Job not found or already finished",
        )
    return {"status": "cancelling", "job_id": job_id}


@app.get("/api/tracking/diagnostic")
async def get_tracking_diagnostic(account_id: int = 0):
    """Probe SMTP / pixel / IMAP in parallel for a sending account (0 = .env)."""
    return await tracking_diagnostic.run_full_diagnostic(account_id)


@app.post("/api/tracking/repair")
async def repair_tracking():
    """Restart the IMAP poller. Idempotent."""
    return tracking_diagnostic.repair()


# ==============================================
# WINNING EXAMPLES — reply-driven few-shot memory
# ==============================================

@app.get("/api/winning-examples")
async def list_winning_examples(
    business_type: Optional[str] = None,
    limit: int = 25,
):
    """Return recent winning outreach emails (emails that got a reply)."""
    limit = max(1, min(int(limit), 100))
    try:
        if business_type:
            rows = await fetch_all(
                """
                SELECT id, email_id, business_type, subject, body,
                       reply_received, reply_sentiment, stored_at
                  FROM winning_examples
                 WHERE LOWER(business_type) = LOWER($1)
                 ORDER BY stored_at DESC
                 LIMIT $2
                """,
                business_type, limit,
            )
        else:
            rows = await fetch_all(
                """
                SELECT id, email_id, business_type, subject, body,
                       reply_received, reply_sentiment, stored_at
                  FROM winning_examples
                 ORDER BY stored_at DESC
                 LIMIT $1
                """,
                limit,
            )
        return {"winning_examples": serialize_rows(rows), "count": len(rows)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/winning-examples/{example_id}")
async def delete_winning_example(example_id: int):
    """Remove an entry from the few-shot memory (e.g. a bad reply)."""
    try:
        result = await execute(
            "DELETE FROM winning_examples WHERE id = $1",
            example_id,
        )
        try:
            deleted = int(result.rsplit(" ", 1)[-1])
        except Exception:  # noqa: BLE001
            deleted = 0
        if deleted == 0:
            raise HTTPException(status_code=404, detail="Winning example not found")
        return {"deleted": deleted, "id": example_id}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))


# ==============================================
# SETTINGS ENDPOINTS
# ==============================================

@app.get("/api/settings")
async def get_settings():
    """Get all app settings."""
    try:
        rows = await fetch_all("SELECT key, value FROM settings ORDER BY key")
        # Convert to a simple key-value dict. Secrets (API keys, tokens) are
        # never sent to the UI — only a masked hint so it can show "saved".
        settings = {}
        secrets_masked = {}
        for row in rows:
            if row["key"] in security.SECRET_SETTING_KEYS:
                plain = security.decrypt_secret(row["value"]) if row["value"] else None
                secrets_masked[row["key"]] = ai_core.mask_key(plain) if plain else None
                settings[row["key"]] = ""
            else:
                settings[row["key"]] = row["value"]
        return {"settings": settings, "secrets_masked": secrets_masked}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ==============================================
# QUIRLBOT / HUMANFORGE
# ==============================================

_QUIRLBOT_TONES = frozenset({"Formal", "Neutral", "Casual"})
_QUIRLBOT_INTENSITIES = frozenset({"Light", "Medium", "Heavy"})
_PLAYBOOK_KEY = "quirlbot_playbook"
_LOGS_KEY = "quirlbot_research_logs"
_LOG_MAX = 50

_VALID_CATEGORIES = {
    "banned_words",
    "banned_phrases",
    "banned_transitions",
    "ai_tells",
    "techniques",
    "deprecated",
}


async def _load_setting_json(key: str, default):
    row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    if not row:
        return _copy.deepcopy(default)
    val = row["value"]
    return val if val is not None else _copy.deepcopy(default)


async def _save_setting_json(key: str, value) -> None:
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        key,
        value,
    )


async def _load_playbook() -> dict:
    pb = await _load_setting_json(_PLAYBOOK_KEY, DEFAULT_PLAYBOOK)
    if not isinstance(pb, dict):
        pb = _copy.deepcopy(DEFAULT_PLAYBOOK)
    # Backfill any missing keys so old saves keep working.
    for k, v in DEFAULT_PLAYBOOK.items():
        pb.setdefault(k, _copy.deepcopy(v))
    stamp_defaults(pb)
    return pb


async def _load_research_logs() -> list:
    logs = await _load_setting_json(_LOGS_KEY, [])
    return logs if isinstance(logs, list) else []


async def _read_ollama_model() -> str:
    """Return the best locally-available Ollama model."""
    async def _setting(key: str) -> str | None:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
        raw = row["value"] if row else None
        if isinstance(raw, str):
            return raw.strip() or None
        if raw is not None:
            return str(raw).strip() or None
        return None

    preferred = await _setting("ollama_preferred_model")
    fallback = await _setting("ollama_model_fallback") or await _setting("ollama_model")
    return await ollama_client.resolve_model(preferred=preferred, fallback=fallback or "llama3.2:3b")


# ---------- REWRITE ----------

class QuirlbotRewriteBody(BaseModel):
    """Request body for QUIRLBOT human-style rewrite (local Ollama)."""

    language: str = Field(default="English", min_length=1, max_length=80)
    tone: str = Field(..., min_length=1, max_length=40)
    intensity: str = Field(..., min_length=1, max_length=20)
    text: str = Field(..., min_length=1, max_length=100_000)


async def _raise_quirlbot_error(task: str) -> None:
    """When Quirlbot runs on a cloud provider, surface that provider's real
    error. (Ollama keeps its detailed pulled-models diagnosis below.)"""
    cfg = await llm_client.get_task_config(task)
    err = llm_client.last_error()
    if cfg["provider"] != "ollama" and err is not None:
        raise err


@app.post("/api/quirlbot/rewrite")
async def quirlbot_rewrite(body: QuirlbotRewriteBody):
    """Rewrite draft text using the current playbook and local Ollama."""
    tone = body.tone.strip()
    intensity = body.intensity.strip()
    if tone not in _QUIRLBOT_TONES:
        raise HTTPException(status_code=400, detail="tone must be one of: Formal, Neutral, Casual")
    if intensity not in _QUIRLBOT_INTENSITIES:
        raise HTTPException(status_code=400, detail="intensity must be one of: Light, Medium, Heavy")

    playbook = await _load_playbook()

    prompt = build_rewrite_prompt(body.language, tone, intensity, body.text, playbook)
    result = await llm_client.generate(
        "quirlbot_humanizer",
        prompt,
        system=HUMANFORGE_SYSTEM,
        temperature=0.62,
        timeout=120.0,
    )
    if not result:
        await _raise_quirlbot_error("quirlbot_humanizer")
        pulled = await ollama_client.list_models(force=True)
        ollama_model = await _read_ollama_model()
        if not await ollama_client.is_available(force=True):
            detail = "Ollama is not running. Start it with `ollama serve` and try again."
        elif not pulled:
            detail = "Ollama is running but no models are pulled. Run `ollama pull llama3.2` and try again."
        else:
            detail = (
                f"Ollama returned no text for model {ollama_model!r}. "
                f"Pulled models on this machine: {', '.join(pulled)}. "
                "Update the model name in Settings to one of those, or pull the model shown."
            )
        raise HTTPException(status_code=503, detail=detail)
    return {"text": result, "playbook_version": playbook.get("version", 1)}


# ---------- PLAYBOOK ----------

@app.get("/api/quirlbot/playbook")
async def get_playbook():
    return {"playbook": await _load_playbook()}


class PlaybookEntryBody(BaseModel):
    category: str = Field(..., min_length=1, max_length=40)
    value: Any = Field(..., description="String for word/phrase lists; object for techniques/tells/deprecated")


@app.post("/api/quirlbot/playbook/entry")
async def add_playbook_entry(body: PlaybookEntryBody):
    """Add one entry to a playbook category. Idempotent for strings."""
    cat = body.category.strip()
    if cat not in _VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"category must be one of: {sorted(_VALID_CATEGORIES)}")

    pb = await _load_playbook()
    bucket = pb.setdefault(cat, [])
    if not isinstance(bucket, list):
        raise HTTPException(status_code=500, detail=f"playbook category '{cat}' is not a list")

    stamp = now_iso()

    if cat in {"banned_words", "banned_phrases", "banned_transitions"}:
        if not isinstance(body.value, str) or not body.value.strip():
            raise HTTPException(status_code=400, detail="value must be a non-empty string for this category")
        entry = body.value.strip().lower()
        if entry in {str(x).strip().lower() for x in bucket}:
            return {"playbook": pb, "unchanged": True}
        bucket.append(entry)
    else:
        if isinstance(body.value, str):
            obj = {"name": body.value.strip(), "summary": "", "date_added": stamp}
        elif isinstance(body.value, dict):
            obj = dict(body.value)
            obj.setdefault("date_added", stamp)
        else:
            raise HTTPException(status_code=400, detail="value must be a string or object")
        if not (obj.get("name") or obj.get("signal")):
            raise HTTPException(status_code=400, detail="entry must have 'name' or 'signal'")
        bucket.append(obj)

    pb["updated_at"] = stamp
    pb["version"] = int(pb.get("version", 1)) + 1
    await _save_setting_json(_PLAYBOOK_KEY, pb)
    return {"playbook": pb}


class PlaybookRemoveBody(BaseModel):
    category: str = Field(..., min_length=1, max_length=40)
    index: int = Field(..., ge=0)


@app.post("/api/quirlbot/playbook/remove")
async def remove_playbook_entry(body: PlaybookRemoveBody):
    cat = body.category.strip()
    if cat not in _VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"category must be one of: {sorted(_VALID_CATEGORIES)}")

    pb = await _load_playbook()
    bucket = pb.get(cat, [])
    if not isinstance(bucket, list) or body.index >= len(bucket):
        raise HTTPException(status_code=404, detail="entry not found")

    removed = bucket.pop(body.index)

    # If removing from active techniques/tells, also record it in `deprecated`
    # so the agent stops relying on it but we keep the audit trail.
    if cat in {"techniques", "ai_tells"} and isinstance(removed, dict):
        dep = pb.setdefault("deprecated", [])
        dep.append({
            "name": removed.get("name") or removed.get("signal") or "",
            "retired_at": now_iso(),
            "reason": "manually removed from active list",
            "from_category": cat,
        })

    pb["updated_at"] = now_iso()
    pb["version"] = int(pb.get("version", 1)) + 1
    await _save_setting_json(_PLAYBOOK_KEY, pb)
    return {"playbook": pb, "removed": removed}


@app.post("/api/quirlbot/playbook/reset")
async def reset_playbook():
    pb = _copy.deepcopy(DEFAULT_PLAYBOOK)
    stamp_defaults(pb)
    pb["version"] = 1
    await _save_setting_json(_PLAYBOOK_KEY, pb)
    return {"playbook": pb}


# ---------- RESEARCH / R&D LOOP ----------

@app.get("/api/quirlbot/research-logs")
async def get_research_logs():
    logs = await _load_research_logs()
    return {"logs": logs[:_LOG_MAX]}


class ResearchCycleBody(BaseModel):
    has_web_access: bool = Field(default=False)


@app.post("/api/quirlbot/research")
async def run_research_cycle(body: ResearchCycleBody):
    """
    Run one R&D cycle. This process has no live web right now, so the
    prompt is honest about operating on the cached playbook only.
    """
    playbook = await _load_playbook()
    logs = await _load_research_logs()
    ollama_model = await _read_ollama_model()

    prompt = build_research_prompt(
        playbook=playbook,
        has_web=bool(body.has_web_access),
        recent_logs=logs,
        model=ollama_model,
    )

    text = await llm_client.generate(
        "quirlbot_research",
        prompt,
        system=HUMANFORGE_SYSTEM,
        temperature=0.5,
        timeout=180.0,
    )
    if not text:
        await _raise_quirlbot_error("quirlbot_research")
        pulled = await ollama_client.list_models(force=True)
        if not await ollama_client.is_available(force=True):
            detail = "Ollama is not running. Start it with `ollama serve` and try again."
        elif not pulled:
            detail = "Ollama is running but no models are pulled. Run `ollama pull llama3.2` and try again."
        else:
            detail = (
                f"Ollama returned no text for model {ollama_model!r}. "
                f"Pulled models on this machine: {', '.join(pulled)}. "
                "Update the model name in Settings to one of those, or pull the model shown."
            )
        raise HTTPException(status_code=503, detail=detail)

    first_line = ""
    for line in text.splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            first_line = s
            break

    entry = {
        "date": now_iso(),
        "model": ollama_model,
        "has_web_access": bool(body.has_web_access),
        "summary": first_line[:240],
        "body": text,
        "playbook_version": playbook.get("version", 1),
    }
    logs.insert(0, entry)
    del logs[_LOG_MAX:]
    await _save_setting_json(_LOGS_KEY, logs)

    return {"log": entry, "total": len(logs)}


@app.put("/api/settings/{key}")
async def update_setting(key: str, body: dict):
    """
    Update a single setting.
    Body should be: {"value": <any JSON value>}
    """
    try:
        value = body.get("value")
        if value is None:
            raise HTTPException(status_code=400, detail="Missing 'value' in request body")
        if len(key) > 120 or not re.match(r"^[A-Za-z0-9_.\-]+$", key):
            raise HTTPException(status_code=400, detail="Invalid setting key.")
        if key in security.SECRET_SETTING_KEYS:
            # Secrets are always stored encrypted, whatever endpoint writes them.
            if not isinstance(value, str):
                raise HTTPException(status_code=400, detail="Secret values must be text.")
            value = security.encrypt_secret(value.strip()) if value.strip() else ""

        # Upsert: insert if not exists, update if exists
        # The jsonb codec on the pool handles encoding `value` directly.
        await execute(
            """
            INSERT INTO settings (key, value) VALUES ($1, $2)
            ON CONFLICT (key) DO UPDATE SET value = $2
            """,
            key,
            value,
        )

        if key in security.SECRET_SETTING_KEYS:
            return {"status": "updated", "key": key, "value": "", "masked": ai_core.mask_key(body.get("value")) or None}
        return {"status": "updated", "key": key, "value": value}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# AI Task Config (Phase 1)
# =============================================================================

VALID_AI_TASKS = {
    "analyzer", "researcher", "email_writer", "outreach_strategist",
    "quirlbot_humanizer", "quirlbot_research", "reply_classifier",
    "autopp_writer", "sheet_mapper",
}


@app.get("/api/ai-config/{task_name}")
async def get_ai_task_config(task_name: str):
    """Return one task's provider/model row from ai_task_config."""
    if task_name not in VALID_AI_TASKS:
        raise HTTPException(status_code=400, detail=f"unknown task: {task_name}")
    row = await fetch_one(
        "SELECT task_name, provider, model, temperature, max_tokens, enabled "
        "FROM ai_task_config WHERE task_name = $1",
        task_name,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"no config for task: {task_name}")
    # NUMERIC → str via asyncpg; coerce for the frontend.
    row["temperature"] = float(row["temperature"]) if row.get("temperature") is not None else None
    return row


@app.put("/api/ai-config/{task_name}")
async def update_ai_task_config(task_name: str, body: dict = Body(...)):
    """
    Patch one or more fields on a task's config row.
    """
    if task_name not in VALID_AI_TASKS:
        raise HTTPException(status_code=400, detail=f"unknown task: {task_name}")

    allowed = {"provider", "model", "temperature", "max_tokens", "enabled"}
    patch = {k: v for k, v in body.items() if k in allowed}
    if not patch:
        raise HTTPException(status_code=400, detail="no valid fields to update")

    if "provider" in patch and patch["provider"] not in ("ollama", "claude", "gemini", "claude_code"):
        raise HTTPException(
            status_code=400,
            detail=(
                "provider must be 'ollama', 'claude', 'gemini', or 'claude_code', "
                f"got {patch['provider']!r}"
            ),
        )

    set_clauses = []
    params = []
    for i, (k, v) in enumerate(patch.items(), start=1):
        set_clauses.append(f"{k} = ${i}")
        params.append(v)
    set_clauses.append(f"updated_at = CURRENT_TIMESTAMP")
    params.append(task_name)

    await execute(
        f"UPDATE ai_task_config SET {', '.join(set_clauses)} WHERE task_name = ${len(params)}",
        *params,
    )

    # Mirror provider/model into the per-task settings keys that
    # llm_client._resolve_task_config actually reads — otherwise the picker
    # updates only the displayed row and routing never changes.
    async def _upsert_setting(key: str, value):
        await execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2) "
            "ON CONFLICT (key) DO UPDATE SET value = $2",
            key, value,
        )

    eff_provider = patch.get("provider")
    if eff_provider is None:
        cur = await fetch_one("SELECT provider FROM ai_task_config WHERE task_name = $1", task_name)
        eff_provider = (cur or {}).get("provider") or "ollama"
    if "provider" in patch:
        await _upsert_setting(f"{task_name}_provider", patch["provider"])
    if "model" in patch:
        model_key = {
            "claude": f"{task_name}_claude_model",
            "gemini": f"{task_name}_gemini_model",
            "ollama": f"{task_name}_ollama_model",
            "claude_code": f"{task_name}_claude_code_model",
        }.get(eff_provider, f"{task_name}_ollama_model")
        await _upsert_setting(model_key, patch["model"])

    # Drop llm_client's 30s cache so the change takes effect immediately.
    try:
        llm_client.invalidate_config_cache(task_name)
    except Exception:  # noqa: BLE001
        pass

    return await get_ai_task_config(task_name)


@app.get("/api/ai-config/providers/status")
async def ai_provider_status():
    """Tell the UI which providers are reachable and what models they offer."""
    return await llm_client.provider_status()


# ==============================================
# WHATSAPP OUTREACH
# ==============================================

async def _read_setting_str(key: str, default: str = "") -> str:
    """Read a settings.value as a string. Empty/null → default."""
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001
        return default
    if not row:
        return default
    val = row.get("value")
    if val is None:
        return default
    if isinstance(val, str):
        return val
    return str(val)


@app.post("/api/leads/{lead_id}/generate-whatsapp")
async def generate_whatsapp_for_lead(lead_id: int):
    """Generate (or regenerate) a WhatsApp outreach message for one lead."""
    lead = await fetch_one(
        """
        SELECT l.id, l.business_name, l.business_type, l.city, l.country,
               l.website, l.phone, l.whatsapp,
               wa.summary AS analysis_summary
          FROM leads l
     LEFT JOIN website_analysis wa ON wa.lead_id = l.id
         WHERE l.id = $1
        """,
        lead_id,
    )
    if not lead:
        raise HTTPException(status_code=404, detail=f"lead {lead_id} not found")

    target_number = lead.get("whatsapp") or lead.get("phone")
    if not target_number:
        raise HTTPException(
            status_code=400,
            detail="Lead has no phone or WhatsApp number on file.",
        )

    sender_name = await _read_setting_str("sender_name", default="")
    sender_pitch = await _read_setting_str("agency_pitch", default="")

    location = (
        f"{lead.get('city', '')}, {lead.get('country', '')}".strip(", ")
        if lead.get("city") or lead.get("country") else None
    )

    result = await whatsapp_writer.generate_whatsapp_message(
        business_name=lead["business_name"],
        phone=target_number,
        business_type=lead.get("business_type"),
        location=location or None,
        website=lead.get("website"),
        analysis_summary=lead.get("analysis_summary"),
        sender_name=sender_name or None,
        sender_pitch=sender_pitch or None,
        lead_id=lead_id,
    )

    if result["ok"]:
        await execute(
            "UPDATE leads SET whatsapp_message = $1 WHERE id = $2",
            result["text"], lead_id,
        )

    return result


@app.get("/api/leads/{lead_id}/whatsapp-link")
async def get_whatsapp_link(lead_id: int):
    """Return a ready-to-open wa.me link for the lead."""
    lead = await fetch_one(
        "SELECT phone, whatsapp, whatsapp_message FROM leads WHERE id = $1",
        lead_id,
    )
    if not lead:
        raise HTTPException(status_code=404, detail=f"lead {lead_id} not found")

    raw = lead.get("whatsapp") or lead.get("phone")
    if not raw:
        raise HTTPException(status_code=400, detail="Lead has no phone number.")

    phone_clean = whatsapp_writer.clean_phone_for_whatsapp(raw)
    if not phone_clean:
        raise HTTPException(status_code=400, detail="Phone number could not be parsed.")

    message = lead.get("whatsapp_message") or ""
    from urllib.parse import quote
    url = f"https://wa.me/{phone_clean}"
    if message:
        url += f"?text={quote(message, safe='')}"

    return {
        "wa_url": url,
        "phone_clean": phone_clean,
        "has_cached_message": bool(message),
    }


# ==============================================
# MAILER (manual email + inbox)
# ==============================================

@app.get("/api/mailer/status")
async def mailer_status(account_id: int = 0):
    """Check SMTP and IMAP login health concurrently.

    The Mailer screen polls this every 60 seconds so the connection
    indicator stays accurate without the user having to refresh.
    ``account_id`` 0 means the .env Default account.
    """
    status = await mailer.check_connection(account_id=account_id)
    return status.to_dict()


@app.get("/api/mailer/inbox")
async def mailer_inbox(limit: int = 50, account_id: int = 0, unread_only: bool = False):
    """List recent messages from the selected account's INBOX, newest-first,
    each flagged ``unread`` from the server; ``unread_only`` keeps just those.

    Returns at most ``limit`` messages (capped at 200 internally to
    protect the IMAP server from us). Listing doesn't mark anything read —
    opening a message (GET /api/mailer/inbox/{uid}) does.
    """
    messages = await mailer.list_inbox(
        limit=limit, account_id=account_id, unread_only=unread_only,
    )
    return {
        "count": len(messages),
        "unread": sum(1 for m in messages if m.unread),
        "messages": [m.to_dict() for m in messages],
    }


@app.get("/api/mailer/sent")
async def mailer_sent(limit: int = 50, account_id: int = 0):
    """List recently sent messages from the selected account's Sent folder.

    Reads the real mailbox Sent folder over IMAP (like Gmail's Sent view),
    newest-first. The folder is located via the IMAP special-use flag with
    fallbacks to common names, so it works across providers.
    """
    messages = await mailer.list_sent(limit=limit, account_id=account_id)
    return {
        "count": len(messages),
        "messages": [m.to_dict() for m in messages],
    }


@app.get("/api/mailer/inbox/{uid}")
async def mailer_message(uid: str, account_id: int = 0, folder: str = "inbox"):
    """Fetch the full body of one message by UID from "inbox" or "sent"."""
    if not uid or not uid.isdigit():
        raise HTTPException(status_code=400, detail="UID must be a digit string.")
    if folder not in ("inbox", "sent"):
        raise HTTPException(status_code=400, detail="folder must be 'inbox' or 'sent'.")
    msg = await mailer.get_message(uid, account_id=account_id, folder=folder)
    if not msg:
        raise HTTPException(
            status_code=404,
            detail=f"Message {uid!r} not found (it may have been moved or deleted).",
        )
    return msg.to_dict()


@app.post("/api/mailer/send")
async def mailer_send(
    to: str = Form(...),
    subject: str = Form(...),
    body: str = Form(...),
    from_name: str | None = Form(None),
    use_signature: bool = Form(True),
    signature_override: str | None = Form(None),
    account_id: int = Form(0),
    files: list[UploadFile] = File(default=[]),
):
    """Send a one-off email with optional attachments.

    Form fields:
      * ``to`` / ``subject`` / ``body`` — required.
      * ``from_name`` — optional display name.
      * ``use_signature`` — set false to NEVER append a signature, even
        if the user has one saved. Defaults true.
      * ``signature_override`` — pass a non-empty string to use a
        one-off signature for this send only (the saved one stays put).
        Pass empty/None to use the saved one (subject to ``use_signature``).
      * ``files`` — zero or more file uploads. Total payload capped at
        ~15MB by the worker; we also reject the request here when total
        upload size exceeds 25MB so a 1GB upload doesn't even buffer.

    Returns 200 with ``{ok, error, message_id, attached_count}`` regardless
    of send outcome — the UI inspects ``ok`` rather than HTTP status to
    decide whether to show success or failure.
    """
    # Read every uploaded file into memory. For a 15MB total cap that's
    # fine; if we ever raise the cap we should switch to streaming.
    attachments: list[mailer.Attachment] = []
    total_bytes = 0
    HARD_HTTP_CAP = 25 * 1024 * 1024     # request-level guard, > worker cap
    for f in files or []:
        if not f or not f.filename:
            continue
        data = await f.read()
        total_bytes += len(data)
        if total_bytes > HARD_HTTP_CAP:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Upload exceeds {HARD_HTTP_CAP // (1024 * 1024)}MB. "
                    "Compress or split the files."
                ),
            )
        attachments.append(mailer.Attachment(
            filename=f.filename,
            content=data,
            content_type=f.content_type,
        ))

    result = await mailer.send_manual_email(
        to=to.strip(),
        subject=subject.strip(),
        body=body,
        from_name=(from_name or "").strip() or None,
        attachments=attachments,
        signature=(signature_override or None),
        use_signature=use_signature,
        account_id=account_id,
    )
    return {
        "ok": result.ok,
        "message_id": result.message_id,
        "error": result.error,
        "attached_count": result.attached_count,
        "attached_bytes": result.attached_bytes,
    }


class SignatureUpdate(BaseModel):
    """Body for PUT /api/mailer/signature.

    ``text`` is the new signature. Empty string clears the override and
    falls back to the default config signature on the next read.
    """
    text: str


@app.get("/api/mailer/signature")
async def mailer_get_signature():
    """Return the user's saved (or default) signature.

    Always returns 200 with the resolved signature string — even on
    a fresh DB the default config signature is non-empty, so the UI
    can show it as a starting point.
    """
    sig = await mailer.get_signature()
    return {"signature": sig}


@app.put("/api/mailer/signature")
async def mailer_set_signature(payload: SignatureUpdate):
    """Save a custom signature (or clear it with empty string)."""
    await mailer.set_signature(payload.text)
    # Read back so the UI gets exactly what was persisted (with default
    # fallback applied if they cleared it).
    return {"signature": await mailer.get_signature()}


# --------------------------------------------------------------------------- #
# Signature templates (named signatures + per-account default)
# --------------------------------------------------------------------------- #
class SignatureTemplateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    body: str = Field("", max_length=4000)


class AccountSignatureBody(BaseModel):
    # 0 means "use the Default/global signature".
    signature_id: int = Field(..., ge=0)


@app.get("/api/mailer/signatures")
async def mailer_list_signatures():
    """All signature templates, the per-account default map, and the Default
    (global) signature text the id-0 option resolves to."""
    return {
        "templates": await signatures.list_templates(),
        "account_defaults": await signatures.get_account_defaults(),
        "default_signature": await mailer.get_signature(),
    }


@app.post("/api/mailer/signatures")
async def mailer_create_signature(payload: SignatureTemplateBody):
    try:
        return {"template": await signatures.create_template(payload.name, payload.body)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/mailer/signatures/{template_id}")
async def mailer_update_signature(template_id: int, payload: SignatureTemplateBody):
    try:
        row = await signatures.update_template(template_id, payload.name, payload.body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not row:
        raise HTTPException(status_code=404, detail=f"Template {template_id} not found.")
    return {"template": row}


@app.delete("/api/mailer/signatures/{template_id}")
async def mailer_delete_signature(template_id: int):
    deleted = await signatures.delete_template(template_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Template {template_id} not found.")
    return {"ok": True}


@app.put("/api/mailer/accounts/{account_id}/signature")
async def mailer_set_account_signature(account_id: int, payload: AccountSignatureBody):
    """Set the default signature for an account (0 = Default/global)."""
    mapping = await signatures.set_account_default(account_id, payload.signature_id)
    return {"account_defaults": mapping}


# --------------------------------------------------------------------------- #
# Mailer — multiple sending/reading accounts
# --------------------------------------------------------------------------- #
class EmailAccountCreate(BaseModel):
    """Body for POST /api/mailer/accounts.

    Only ``email`` and ``password`` are required — SMTP/IMAP host+port are
    auto-detected from the email's provider when omitted. The Advanced
    fields let custom domains override the guess.
    """
    email: str = Field(..., min_length=3, max_length=320)
    password: str = Field(..., min_length=1, max_length=512)
    label: str | None = Field(None, max_length=120)
    smtp_host: str | None = Field(None, max_length=255)
    smtp_port: int | None = Field(None, ge=1, le=65535)
    imap_host: str | None = Field(None, max_length=255)
    imap_port: int | None = Field(None, ge=1, le=65535)
    use_ssl: bool | None = None


class ActiveAccountBody(BaseModel):
    account_id: int = Field(..., ge=0)


@app.get("/api/mailer/accounts")
async def mailer_list_accounts():
    """List selectable accounts (the .env Default + user-added) and which is active.

    Never returns passwords.
    """
    return await email_accounts.list_accounts_for_ui()


@app.post("/api/mailer/accounts/test")
async def mailer_test_account(payload: EmailAccountCreate):
    """Verify SMTP+IMAP login for the given credentials WITHOUT saving.

    Lets the UI confirm a new mailbox actually connects before committing it.
    Returns the same shape as /api/mailer/status (smtp_ok, imap_ok, errors…).
    """
    try:
        return await email_accounts.verify_account_input(
            email=payload.email,
            password=payload.password,
            label=payload.label,
            smtp_host=payload.smtp_host,
            smtp_port=payload.smtp_port,
            imap_host=payload.imap_host,
            imap_port=payload.imap_port,
            use_ssl=payload.use_ssl,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/mailer/accounts")
async def mailer_add_account(payload: EmailAccountCreate):
    """Add a new account (auto-detecting mail servers) and return it (no password)."""
    try:
        row = await email_accounts.create_account(
            email=payload.email,
            password=payload.password,
            label=payload.label,
            smtp_host=payload.smtp_host,
            smtp_port=payload.smtp_port,
            imap_host=payload.imap_host,
            imap_port=payload.imap_port,
            use_ssl=payload.use_ssl,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"account": row}


@app.delete("/api/mailer/accounts/{account_id}")
async def mailer_delete_account(account_id: int):
    """Delete a user-added account (the Default account can't be deleted)."""
    try:
        deleted = await email_accounts.delete_account(account_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found.")
    return {"ok": True}


@app.post("/api/mailer/accounts/active")
async def mailer_set_active_account(payload: ActiveAccountBody):
    """Remember which account the Mailer picker is set to (persists across restarts)."""
    await email_accounts.set_active_account_id(payload.account_id)
    return {"active_id": await email_accounts.get_active_account_id()}


# --------------------------------------------------------------------------- #
# Personal accounts + CV (job-application feature)
# --------------------------------------------------------------------------- #
class PersonalToggleBody(BaseModel):
    is_personal: bool


@app.put("/api/mailer/accounts/{account_id}/personal")
async def mailer_set_account_personal(account_id: int, payload: PersonalToggleBody):
    """Mark a user-added account as a personal (job-search) account."""
    try:
        await email_accounts.set_personal(account_id, payload.is_personal)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@app.post("/api/mailer/accounts/{account_id}/cv")
async def mailer_upload_cv(account_id: int, file: UploadFile = File(...)):
    """Upload a CV (PDF/DOCX/TXT) for a personal account. Extracts text and
    stores the original bytes so it can be attached to applications."""
    if not account_id:
        raise HTTPException(status_code=400, detail="The Default account can't hold a CV.")
    blob = await file.read()
    if len(blob) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CV exceeds 10MB.")
    text = freezoner_worker.parse_cv_bytes(blob, file.filename or "")
    if not text.strip():
        raise HTTPException(
            status_code=400,
            detail="Couldn't read any text from that file. Use a PDF, DOCX, or TXT.",
        )
    await email_accounts.store_cv(account_id, file.filename or "cv", text, blob)
    return {"ok": True, "cv_filename": file.filename, "cv_chars": len(text)}


# --------------------------------------------------------------------------- #
# Job applications — AI cover letter + CV for software/app-dev leads
# --------------------------------------------------------------------------- #
class CoverLetterGenBody(BaseModel):
    account_id: int = Field(..., ge=1)  # must be a personal (DB) account


class SendApplicationBody(BaseModel):
    account_id: int = Field(..., ge=1)
    subject: str = Field(..., min_length=1, max_length=500)
    body: str = Field(..., min_length=1)


class BulkApplyStartBody(BaseModel):
    account_id: int = Field(..., ge=1)
    rate_per_min: int = Field(20, ge=1, le=120)


async def _require_software_lead(lead_id: int) -> dict:
    lead = await fetch_one("SELECT * FROM leads WHERE id = $1", lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found.")
    if not lead.get("is_software_lead"):
        raise HTTPException(
            status_code=400,
            detail="Job applications are only for Software / App-Dev leads.",
        )
    return lead


@app.post("/api/leads/{lead_id}/cover-letter")
async def generate_cover_letter(lead_id: int, payload: CoverLetterGenBody):
    """Generate a tailored cover letter for a software lead (preview, not sent)."""
    lead = await _require_software_lead(lead_id)
    cv = await email_accounts.get_cv(payload.account_id)
    if not await email_accounts.is_personal_with_cv(payload.account_id) or not cv:
        raise HTTPException(
            status_code=400,
            detail="Pick a personal account that has a CV uploaded.",
        )
    analysis = await cover_letter._latest_analysis(lead_id)
    letter = await cover_letter.draft_cover_letter(lead, analysis, cv["text"])
    return letter


@app.post("/api/leads/{lead_id}/send-application")
async def send_lead_application(lead_id: int, payload: SendApplicationBody):
    """Send the cover letter + CV to a software lead from a personal account."""
    lead = await _require_software_lead(lead_id)
    if not (lead.get("email") or "").strip():
        raise HTTPException(status_code=400, detail="This lead has no email address.")
    cv = await email_accounts.get_cv(payload.account_id)
    if not await email_accounts.is_personal_with_cv(payload.account_id) or not cv:
        raise HTTPException(
            status_code=400,
            detail="Pick a personal account that has a CV uploaded.",
        )
    signature = await signatures.resolve_for_account(payload.account_id)
    result = await cover_letter.send_application(
        lead=lead, account_id=payload.account_id,
        subject=payload.subject.strip(), body=payload.body,
        cv=cv, signature=signature,
    )
    return {
        "ok": result.ok,
        "error": result.error,
        "message_id": result.message_id,
        "attached_count": result.attached_count,
    }


class TestApplicationBody(BaseModel):
    account_id: int = Field(..., ge=1)
    to_email: str | None = Field(None, max_length=320)


@app.post("/api/applications/test")
async def applications_test(payload: TestApplicationBody):
    """Generate + send a sample cover letter (CV attached) to the user's own
    inbox so they can see how the writer reads. Returns the generated text too."""
    try:
        return await cover_letter.send_test_application(
            payload.account_id, payload.to_email
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/applications/preview")
async def applications_preview():
    """How many software leads are eligible for a bulk apply (have an email,
    not already applied)."""
    return {"eligible": await cover_letter.count_eligible()}


@app.post("/api/applications/bulk/start")
async def applications_bulk_start(payload: BulkApplyStartBody):
    if not await email_accounts.is_personal_with_cv(payload.account_id):
        raise HTTPException(
            status_code=400,
            detail="Pick a personal account that has a CV uploaded.",
        )
    job = cover_letter.spawn_bulk_apply(payload.account_id, payload.rate_per_min)
    return {"job_id": job.id, "job": job.to_dict()}


@app.get("/api/applications/bulk/{job_id}")
async def applications_bulk_progress(job_id: str, since_seq: int = 0):
    job = cover_letter.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job.to_dict(since_seq=since_seq)


@app.post("/api/applications/bulk/{job_id}/cancel")
async def applications_bulk_cancel(job_id: str):
    ok = cover_letter.cancel_job(job_id)
    return {"ok": ok}


@app.get("/api/ai-usage")
async def ai_usage_summary():
    """Snapshot of AI spend, calls, per-task breakdown, and recent activity.
 
    Returns:
        {
            "month_to_date_usd":    float,    # sum of cost_usd for current month
            "month_to_date_calls":  int,      # count of calls this month
            "cap_usd":              float,    # the budget cap from settings/env
            "claude_available":     bool,     # API key set + under budget?
            "by_task": [
                {
                    "task_name": "email_writer",
                    "calls":      123,
                    "total_usd":  4.23,
                    "last_call_at": "2026-05-10T10:30:00Z",
                    "providers":  {"claude": 100, "ollama": 23}
                },
                ...
            ],
            "recent": [
                {
                    "id":         42,
                    "task_name":  "email_writer",
                    "provider":   "claude",
                    "model":      "claude-sonnet-4-6",
                    "cost_usd":   0.011,
                    "success":    true,
                    "duration_ms": 2400,
                    "created_at": "2026-05-10T10:30:00Z",
                    "error_message": null
                },
                ...
            ]
        }
 
    The "current month" is calendar-month UTC, matching how
    claude_client tracks the budget cap.
    """
    try:
        # Headline numbers — single aggregate query is fast even on
        # 100k-row ai_calls tables thanks to the created_at index.
        # date_trunc('month', NOW()) picks the start of the current
        # month in the server's timezone, which we set to UTC at
        # connection time so it matches claude_client's bucketing.
        totals = await fetch_one(
            """
            SELECT
                COALESCE(SUM(cost_usd), 0)::float AS month_to_date_usd,
                COALESCE(COUNT(*), 0)::int        AS month_to_date_calls
            FROM ai_calls
            WHERE created_at >= date_trunc('month', NOW())
            """
        )
 
        # Per-task breakdown.
        by_task_rows = await fetch_all(
            """
            SELECT
                task_name,
                COUNT(*)::int                        AS calls,
                COALESCE(SUM(cost_usd), 0)::float    AS total_usd,
                MAX(created_at)                      AS last_call_at,
                SUM(CASE WHEN provider = 'claude' THEN 1 ELSE 0 END)::int AS claude_calls,
                SUM(CASE WHEN provider = 'ollama' THEN 1 ELSE 0 END)::int AS ollama_calls
            FROM ai_calls
            WHERE created_at >= date_trunc('month', NOW())
            GROUP BY task_name
            ORDER BY total_usd DESC, calls DESC
            """
        )
 
        # Recent activity log — last 20 calls regardless of month.
        recent_rows = await fetch_all(
            """
            SELECT id, task_name, provider, model, cost_usd::float, success,
                   duration_ms, created_at, error_message
            FROM ai_calls
            ORDER BY id DESC
            LIMIT 20
            """
        )
 
        # Pull cap from claude_client (it already reads settings + env).
        cap = await claude_client._monthly_cap_usd()
        claude_ok = await claude_client.is_available()
 
        return {
            "month_to_date_usd":   float(totals["month_to_date_usd"] or 0),
            "month_to_date_calls": int(totals["month_to_date_calls"] or 0),
            "cap_usd":             float(cap),
            "claude_available":    bool(claude_ok),
            "by_task": [
                {
                    "task_name":     r["task_name"],
                    "calls":         int(r["calls"]),
                    "total_usd":     float(r["total_usd"]),
                    "last_call_at":  r["last_call_at"].isoformat() if r["last_call_at"] else None,
                    "providers": {
                        "claude": int(r["claude_calls"] or 0),
                        "ollama": int(r["ollama_calls"] or 0),
                    },
                }
                for r in by_task_rows
            ],
            "recent": [
                {
                    "id":            int(r["id"]),
                    "task_name":     r["task_name"],
                    "provider":      r["provider"],
                    "model":         r["model"],
                    "cost_usd":      float(r["cost_usd"] or 0),
                    "success":       bool(r["success"]),
                    "duration_ms":   int(r["duration_ms"] or 0),
                    "created_at":    r["created_at"].isoformat() if r["created_at"] else None,
                    "error_message": r["error_message"],
                }
                for r in recent_rows
            ],
        }
    except Exception as e:  # noqa: BLE001
        # Most likely cause: ai_calls table doesn't exist yet (migration
        # not applied). Return zeros instead of 500 so the dashboard
        # renders an empty state rather than a red error banner.
        if "ai_calls" in str(e).lower():
            return {
                "month_to_date_usd":   0.0,
                "month_to_date_calls": 0,
                "cap_usd":             25.0,
                "claude_available":    False,
                "by_task":             [],
                "recent":              [],
                "warning": (
                    "ai_calls table not found — apply the migration to "
                    "start tracking AI usage. See the AI Usage section of "
                    "the changelog."
                ),
            }
        raise HTTPException(status_code=500, detail=str(e))
 
 
# --------------------------------------------------------------------------- #
# ADD — POST /api/ai-usage/reset
# --------------------------------------------------------------------------- #
# Clears the in-memory + persisted spend counter. Useful for testing
# (so you can rerun a pipeline without hitting the cap) and for the
# manual "I paid my Anthropic bill, start fresh" workflow.
#
# Note: this does NOT delete the ai_calls log rows — those are
# historical and shouldn't be touched. It only resets the budget
# counter so claude_client.is_available() returns true again.
 
@app.post("/api/ai-usage/reset")
async def ai_usage_reset():
    """Reset the current month's spend counter to zero.
 
    Doesn't touch the ai_calls log table. Just clears the budget cap
    counter so Claude becomes available again if it was over budget.
    """
    await claude_client.reset_monthly_spend()
    return {"status": "reset", "month_to_date_usd": 0.0}



# ==============================================
# RUN THE SERVER
# ==============================================
# This block runs when you execute: python main.py
# In production, Electron spawns: uvicorn main:app --host 127.0.0.1 --port 8000

# =============================================================================
# FREEZONER — Upwork job analyzer + proposal writer
# =============================================================================

class FreeZonerProfileBody(BaseModel):
    name: str
    upwork_url: Optional[str] = None
    notes: Optional[str] = None
    proof_bank: Optional[str] = None   # structured shipped-work list with metrics
    is_default: Optional[bool] = False


class FreeZonerProposalBody(BaseModel):
    profile_id: int
    parsed_job: dict
    fit_reasons: list[str] = []
    # Strategy + phrases the analysis already worked out, so the proposal writer
    # leads with the right proof and mirrors the client's own words. Optional, the
    # writer falls back to deriving them itself when absent.
    strategy: Optional[dict] = None
    mirror_phrases: list[str] = []
    # The analysis's bid_recommendation, so the writer can name the suggested number.
    bid_recommendation: Optional[dict] = None
    tone: str = "warm-direct"          # warm-direct | casual | confident-pro
    length: str = "auto"               # auto (by job category) | short | medium | long
    save_analysis_id: Optional[int] = None


def _serialize_profile(row: dict) -> dict:
    if not row:
        return None
    extract_ok = bool(row.get("cv_extract_ok"))
    return {
        "id": row["id"],
        "name": row["name"],
        "upwork_url": row.get("upwork_url"),
        "cv_filename": row.get("cv_filename"),
        # has_cv means "usable CV" — a file we read successfully. A file we
        # couldn't read has cv_filename set but cv_extract_ok false.
        "has_cv": bool(row.get("cv_text")) and extract_ok,
        "cv_extract_ok": extract_ok,
        "cv_chars": len(row.get("cv_text") or ""),
        "cv_uploaded_at": row.get("cv_uploaded_at").isoformat() if row.get("cv_uploaded_at") else None,
        "notes": row.get("notes"),
        "proof_bank": row.get("proof_bank") or "",
        "has_proof_bank": bool((row.get("proof_bank") or "").strip()),
        "is_default": bool(row.get("is_default")),
        "created_at": row.get("created_at").isoformat() if row.get("created_at") else None,
    }


def _effective_cv_text(profile: dict) -> str:
    """CV text only when extraction succeeded; otherwise '' so the prompt stays on
    the no-CV (weaker) path exactly as before. This is the single gate that keeps
    unreadable CVs out of the proposal/analysis prompts."""
    if profile.get("cv_extract_ok") and (profile.get("cv_text") or "").strip():
        return profile["cv_text"]
    return ""


@app.get("/api/freezoner/profiles")
async def freezoner_list_profiles():
    rows = await fetch_all(
        """
        SELECT id, name, upwork_url, cv_filename, cv_text, cv_extract_ok,
               cv_uploaded_at, notes, proof_bank, is_default, created_at, updated_at
        FROM freezoner_profiles
        ORDER BY is_default DESC, created_at DESC
        """
    )
    return {"profiles": [_serialize_profile(dict(r)) for r in rows]}


@app.post("/api/freezoner/profiles")
async def freezoner_create_profile(body: FreeZonerProfileBody):
    row = await fetch_one(
        """
        INSERT INTO freezoner_profiles (name, upwork_url, notes, proof_bank, is_default)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING id, name, upwork_url, cv_filename, cv_text, cv_extract_ok,
                  cv_uploaded_at, notes, proof_bank, is_default, created_at, updated_at
        """,
        body.name.strip(),
        (body.upwork_url or "").strip() or None,
        (body.notes or "").strip() or None,
        (body.proof_bank or "").strip() or None,
        bool(body.is_default),
    )
    if body.is_default:
        await execute(
            "UPDATE freezoner_profiles SET is_default=false WHERE id <> $1",
            row["id"],
        )
    return _serialize_profile(dict(row))


@app.put("/api/freezoner/profiles/{profile_id}")
async def freezoner_update_profile(profile_id: int, body: FreeZonerProfileBody):
    row = await fetch_one(
        """
        UPDATE freezoner_profiles
        SET name=$2, upwork_url=$3, notes=$4, proof_bank=$5, is_default=$6,
            updated_at=NOW()
        WHERE id=$1
        RETURNING id, name, upwork_url, cv_filename, cv_text, cv_extract_ok,
                  cv_uploaded_at, notes, proof_bank, is_default, created_at, updated_at
        """,
        profile_id,
        body.name.strip(),
        (body.upwork_url or "").strip() or None,
        (body.notes or "").strip() or None,
        (body.proof_bank or "").strip() or None,
        bool(body.is_default),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Profile not found")
    if body.is_default:
        await execute(
            "UPDATE freezoner_profiles SET is_default=false WHERE id <> $1",
            profile_id,
        )
    return _serialize_profile(dict(row))


@app.delete("/api/freezoner/profiles/{profile_id}")
async def freezoner_delete_profile(profile_id: int):
    result = await execute(
        "DELETE FROM freezoner_profiles WHERE id=$1", profile_id,
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Profile not found")
    return {"status": "deleted", "id": profile_id}


@app.post("/api/freezoner/profiles/{profile_id}/cv")
async def freezoner_upload_cv(profile_id: int, file: UploadFile = File(...)):
    """Upload a CV (.pdf/.docx/.txt and friends). Extracts text (layout-aware PDF,
    OCR fallback for scans), stores the original file + extracted text, and
    records whether extraction succeeded. Returns 200 with the profile either way:
    on a bad/garbled file cv_extract_ok is false and ``extract_error`` is set, so
    the UI can say "couldn't read this CV" instead of pretending it worked."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file uploaded")
    blob = await file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(blob) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CV file too large (max 10MB)")

    res = freezoner_worker.extract_cv(blob, file.filename)
    ok = bool(res.get("ok"))
    cv_text = res.get("text") or ""
    # Keep the original file (best-effort) even when extraction is weak, so it can
    # be re-read later; the DB text is the source of truth for prompts.
    freezoner_worker.save_cv_file(profile_id, blob, file.filename)

    row = await fetch_one(
        """
        UPDATE freezoner_profiles
        SET cv_filename=$2, cv_text=$3, cv_extract_ok=$4, cv_uploaded_at=NOW(),
            updated_at=NOW()
        WHERE id=$1
        RETURNING id, name, upwork_url, cv_filename, cv_text, cv_extract_ok,
                  cv_uploaded_at, notes, proof_bank, is_default, created_at, updated_at
        """,
        profile_id, file.filename, cv_text, ok,
    )
    if not row:
        freezoner_worker.delete_cv_file(profile_id)  # nothing persisted
        raise HTTPException(status_code=404, detail="Profile not found")

    out = _serialize_profile(dict(row))
    if not ok:
        out["extract_error"] = (
            "Couldn't read this CV. Try a different file — a text-based PDF "
            "(not a scan), a .docx, or a .txt."
        )
    return out


@app.delete("/api/freezoner/profiles/{profile_id}/cv")
async def freezoner_delete_cv(profile_id: int):
    """Remove the CV from a profile (clears the stored text + original file)."""
    row = await fetch_one(
        """
        UPDATE freezoner_profiles
        SET cv_filename=NULL, cv_text=NULL, cv_extract_ok=NULL, cv_uploaded_at=NULL,
            updated_at=NOW()
        WHERE id=$1
        RETURNING id, name, upwork_url, cv_filename, cv_text, cv_extract_ok,
                  cv_uploaded_at, notes, proof_bank, is_default, created_at, updated_at
        """,
        profile_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Profile not found")
    freezoner_worker.delete_cv_file(profile_id)
    return _serialize_profile(dict(row))


@app.post("/api/freezoner/analyze")
async def freezoner_analyze(
    profile_id: int = Form(...),
    images: list[UploadFile] = File(...),
):
    # One job can span several screenshots (the post + its application form with
    # all the screening questions). Read them all, guarding size and count.
    img_list: list[bytes] = []
    for up in images:
        if not up or not up.filename:
            continue
        b = await up.read()
        if len(b) > 8 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Each image must be under 8MB.")
        img_list.append(b)
    if not img_list:
        raise HTTPException(status_code=400, detail="No image uploaded")
    if len(img_list) > 8:
        raise HTTPException(status_code=413, detail="Too many images (max 8).")
    profile_row = await fetch_one(
        "SELECT * FROM freezoner_profiles WHERE id=$1", profile_id,
    )
    if not profile_row:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile = dict(profile_row)
    result = await freezoner_worker.analyze_screenshot(
        images=img_list,
        profile=profile,
        cv_text=_effective_cv_text(profile),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("error") or "Analysis failed")
    # Pull the predicted win % (e.g. "60%") out as a number so we can later compare
    # it to the real reply rate and calibrate.
    win_pct = None
    try:
        m = re.search(r"\d{1,3}", str(result.get("win_probability", "")))
        if m:
            win_pct = max(0, min(100, int(m.group())))
    except Exception:  # noqa: BLE001
        win_pct = None
    saved = await fetch_one(
        """
        INSERT INTO freezoner_analyses
            (profile_id, match_score, verdict, analysis, model_used, predicted_win_prob)
        VALUES ($1, $2, $3, $4::jsonb, $5, $6)
        RETURNING id, created_at
        """,
        profile_id,
        int(result.get("match_score", 0)),
        result.get("verdict", "weak"),
        json.dumps(result),
        result.get("model_used") or freezoner_worker.DEFAULT_VISION_MODEL,
        win_pct,
    )
    result["analysis_id"] = saved["id"]
    return result


@app.post("/api/freezoner/proposal")
async def freezoner_proposal(body: FreeZonerProposalBody):
    profile_row = await fetch_one(
        "SELECT * FROM freezoner_profiles WHERE id=$1", body.profile_id,
    )
    if not profile_row:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile = dict(profile_row)
    out = await freezoner_worker.generate_proposal(
        profile=profile,
        cv_text=_effective_cv_text(profile),
        parsed_job=body.parsed_job or {},
        fit_reasons=body.fit_reasons or [],
        strategy=body.strategy or {},
        mirror_phrases=body.mirror_phrases or [],
        bid_recommendation=body.bid_recommendation or {},
        tone=body.tone,
        length=body.length,
    )
    if not out.get("ok"):
        raise HTTPException(status_code=502, detail=out.get("error") or "Proposal failed")
    if body.save_analysis_id:
        try:
            await execute(
                "UPDATE freezoner_analyses SET proposal=$2 WHERE id=$1",
                int(body.save_analysis_id), out["proposal"],
            )
        except Exception:  # noqa: BLE001
            pass
    return out


class FreeZonerMilestonesBody(BaseModel):
    profile_id: int
    parsed_job: dict
    fit_reasons: list[str] = []
    proposal: Optional[str] = ""
    save_analysis_id: Optional[int] = None


@app.post("/api/freezoner/milestones")
async def freezoner_milestones(body: FreeZonerMilestonesBody):
    profile_row = await fetch_one(
        "SELECT * FROM freezoner_profiles WHERE id=$1", body.profile_id,
    )
    if not profile_row:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile = dict(profile_row)
    out = await freezoner_worker.generate_milestones(
        profile=profile,
        cv_text=_effective_cv_text(profile),
        parsed_job=body.parsed_job or {},
        fit_reasons=body.fit_reasons or [],
        proposal=body.proposal or "",
    )
    if not out.get("ok"):
        raise HTTPException(status_code=502, detail=out.get("error") or "Milestone planning failed")
    if body.save_analysis_id:
        try:
            await execute(
                "UPDATE freezoner_analyses SET milestones=$2::jsonb WHERE id=$1",
                int(body.save_analysis_id), json.dumps(out),
            )
        except Exception:  # noqa: BLE001
            pass
    return out


class FreeZonerOutcomeBody(BaseModel):
    applied: Optional[bool] = None
    got_reply: Optional[bool] = None
    got_interview: Optional[bool] = None
    got_hire: Optional[bool] = None


@app.patch("/api/freezoner/analyses/{analysis_id}/outcome")
async def freezoner_set_outcome(analysis_id: int, body: FreeZonerOutcomeBody):
    """Mark whether a sent proposal got a reply / interview / hire. Only the fields
    provided are updated, so the UI can toggle one at a time. A hire implies a reply
    and an interview; an interview implies a reply, so we coalesce upward to keep the
    funnel consistent for later win-rate analysis."""
    fields: dict[str, bool] = {}
    for k in ("applied", "got_reply", "got_interview", "got_hire"):
        v = getattr(body, k)
        if v is not None:
            fields[k] = bool(v)
    if not fields:
        raise HTTPException(status_code=400, detail="No outcome fields provided")
    # Funnel coalescing: a later stage being true implies the earlier ones.
    if fields.get("got_hire"):
        fields.update({"got_interview": True, "got_reply": True, "applied": True})
    elif fields.get("got_interview"):
        fields.update({"got_reply": True, "applied": True})
    elif fields.get("got_reply"):
        fields["applied"] = True

    cols = list(fields.keys())
    set_sql = ", ".join(f"{c} = ${i + 2}" for i, c in enumerate(cols))
    row = await fetch_one(
        f"""
        UPDATE freezoner_analyses
        SET {set_sql}, outcome_updated_at = NOW()
        WHERE id = $1
        RETURNING id, applied, got_reply, got_interview, got_hire, outcome_updated_at
        """,
        analysis_id, *[fields[c] for c in cols],
    )
    if not row:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return dict(row)


@app.get("/api/freezoner/history")
async def freezoner_history(profile_id: Optional[int] = None, limit: int = 30):
    limit = max(1, min(int(limit), 100))
    if profile_id:
        rows = await fetch_all(
            """
            SELECT a.id, a.profile_id, a.match_score, a.verdict,
                   a.analysis, a.proposal, a.model_used, a.created_at,
                   p.name AS profile_name
            FROM freezoner_analyses a
            LEFT JOIN freezoner_profiles p ON p.id = a.profile_id
            WHERE a.profile_id = $1
            ORDER BY a.created_at DESC
            LIMIT $2
            """,
            profile_id, limit,
        )
    else:
        rows = await fetch_all(
            """
            SELECT a.id, a.profile_id, a.match_score, a.verdict,
                   a.analysis, a.proposal, a.model_used, a.created_at,
                   p.name AS profile_name
            FROM freezoner_analyses a
            LEFT JOIN freezoner_profiles p ON p.id = a.profile_id
            ORDER BY a.created_at DESC
            LIMIT $1
            """,
            limit,
        )
    return {"history": serialize_rows(rows)}


@app.get("/api/freezoner/diagnose")
async def freezoner_diagnose():
    """End-to-end Claude reachability check for the FreeZoner debug
    button. Returns a list of named checks with pass/fail + message
    so the UI can show exactly which step is broken."""
    return await freezoner_worker.diagnose()


class FreeZonerEngineBody(BaseModel):
    engine: str  # "api" | "claude_code"


@app.get("/api/freezoner/engine")
async def freezoner_get_engine():
    """Which engine FreeZoner uses + whether each option is usable, so the
    Settings toggle can show availability."""
    from workers import freezoner_cc
    engine = await freezoner_worker.get_engine()
    try:
        api_key_set = await claude_client.has_api_key()
    except Exception:  # noqa: BLE001
        api_key_set = False
    return {
        "engine": engine,
        "claude_code_available": freezoner_cc.is_available(),
        "api_key_set": bool(api_key_set),
        "options": list(freezoner_worker.VALID_ENGINES),
    }


@app.put("/api/freezoner/engine")
async def freezoner_set_engine(body: FreeZonerEngineBody):
    engine = (body.engine or "").strip()
    if engine not in freezoner_worker.VALID_ENGINES:
        raise HTTPException(
            status_code=400,
            detail=f"engine must be one of {list(freezoner_worker.VALID_ENGINES)}",
        )
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ('freezoner_engine', $1)
        ON CONFLICT (key) DO UPDATE SET value = $1
        """,
        engine,
    )
    return await freezoner_get_engine()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="127.0.0.1",  # Only accessible locally (security)
        port=8000,
        reload=True,        # Auto-reload on file changes (dev only)
        log_level="info"
    )
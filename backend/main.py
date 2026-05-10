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
import json
import logging
from datetime import datetime, date, timedelta
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Body, UploadFile, File, Form
from fastapi.responses import Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# Import our database module
from db.connection import init_db, close_db, fetch_all, fetch_one, execute, get_pool
from db import migrations as db_migrations

# Background workers (real pipeline implementation)
from workers import pipeline as pipeline_worker
from workers import bulk_sender as bulk_sender_worker
from workers import registry as task_registry
from workers import sender as sender_worker
from workers import tracker as reply_tracker
from workers import ollama_client as ollama_client
from workers import llm_client, claude_client
from workers import leads_io
from workers import whatsapp_writer
from workers import mailer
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
    """
    print("[EluInstnt] 🚀 Starting backend...")

    # --- STARTUP ---
    try:
        await init_db()
        # Apply any pending idempotent schema migrations so new tables /
        # columns added in later versions are always present, even on
        # installs that were initialized before those features existed.
        await db_migrations.run()
        # Start the IMAP reply-tracker loop. It self-disables cleanly if
        # SMTP/IMAP credentials are missing, so this is always safe.
        reply_tracker.start()
        print("[EluInstnt] ✓ Backend ready on http://localhost:8000")
    except Exception as e:
        print(f"[EluInstnt] ✗ Startup failed: {e}")
        raise

    yield  # App runs here, handling requests

    # --- SHUTDOWN ---
    print("[EluInstnt] Shutting down...")
    reply_tracker.stop()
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
)


# ==============================================
# LEADS IMPORT / EXPORT
# ==============================================

@app.get("/api/leads/export")
async def export_leads(
    pipeline_run_id: int | None = None,
    status: str | None = None,
):
    """Stream an .xlsx download of all (or filtered) leads.

    Query params:
        pipeline_run_id: Limit to one pipeline run.
        status:          Limit to leads whose latest email has this status.
    """
    try:
        blob = await leads_io.export_leads_to_xlsx(
            pipeline_run_id=pipeline_run_id,
            status_filter=status,
        )
    except RuntimeError as e:
        # openpyxl missing — surface a usable error to the UI.
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Export failed: {e}")

    # Filename includes today's date so users can keep multiple snapshots.
    filename = f"eluinstnt_leads_{date.today().isoformat()}.xlsx"

    return Response(
        content=blob,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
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
):
    """
    Get paginated leads list, sorted by created_at DESC (newest first).
    Supports filtering by status, country, business_type, and search.
    """
    try:
        # Build dynamic query with filters
        conditions = []
        params = []
        param_idx = 1  # asyncpg uses $1, $2, etc.

        if country:
            conditions.append(f"l.country = ${param_idx}")
            params.append(country)
            param_idx += 1

        if business_type:
            conditions.append(f"l.business_type = ${param_idx}")
            params.append(business_type)
            param_idx += 1

        if search:
            conditions.append(
                f"(l.business_name ILIKE ${param_idx} OR l.email ILIKE ${param_idx} OR l.name ILIKE ${param_idx})"
            )
            params.append(f"%{search}%")
            param_idx += 1

        if status:
            # Filter by email status — join with emails table
            conditions.append(f"e.status = ${param_idx}")
            params.append(status)
            param_idx += 1

        where_clause = " AND ".join(conditions)
        if where_clause:
            where_clause = "WHERE " + where_clause

        # Count total for pagination
        count_query = f"""
            SELECT COUNT(DISTINCT l.id) as count
            FROM leads l
            LEFT JOIN emails e ON e.lead_id = l.id
            {where_clause}
        """
        total = await fetch_one(count_query, *params)

        # Fetch paginated leads with latest email status
        offset = (page - 1) * per_page

        query = f"""
            SELECT l.*,
                   e.status as email_status,
                   e.sent_at as email_sent_at,
                   wa.id as has_analysis
            FROM leads l
            LEFT JOIN LATERAL (
                SELECT status, sent_at FROM emails WHERE lead_id = l.id ORDER BY created_at DESC LIMIT 1
            ) e ON true
            LEFT JOIN LATERAL (
                SELECT id FROM website_analysis WHERE lead_id = l.id LIMIT 1
            ) wa ON true
            {where_clause}
            ORDER BY l.created_at DESC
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

        # Get all emails for this lead
        emails = await fetch_all(
            "SELECT * FROM emails WHERE lead_id = $1 ORDER BY created_at DESC",
            lead_id
        )

        return {
            "lead": serialize_row(lead),
            "analysis": serialize_row(analysis),
            "emails": serialize_rows(emails),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch lead: {str(e)}")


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
    Delete every lead whose `website` AND `email` are both NULL/blank.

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
                     WHERE (website IS NULL OR TRIM(website) = '')
                       AND (email   IS NULL OR TRIM(email)   = '')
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

        leads = await fetch_all(
            "SELECT * FROM leads WHERE pipeline_run_id = $1 ORDER BY created_at DESC",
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


@app.post("/api/emails/scan-replies")
async def scan_replies_now():
    """Manually trigger the IMAP reply scan (normally runs every 60s)."""
    n = await reply_tracker.scan_once()
    return {"marked_replied": n}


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
        # Convert to a simple key-value dict
        settings = {row["key"]: row["value"] for row in rows}
        return {"settings": settings}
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
    ollama_model = await _read_ollama_model()

    prompt = build_rewrite_prompt(body.language, tone, intensity, body.text, playbook)
    result = await ollama_client.generate(
        prompt,
        system=HUMANFORGE_SYSTEM,
        model=ollama_model,
        temperature=0.62,
        timeout=120.0,
    )
    if not result:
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

    text = await ollama_client.generate(
        prompt,
        system=HUMANFORGE_SYSTEM,
        model=ollama_model,
        temperature=0.5,
        timeout=180.0,
    )
    if not text:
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

        return {"status": "updated", "key": key, "value": value}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# AI Task Config (Phase 1)
# =============================================================================

VALID_AI_TASKS = {
    "analyzer", "researcher", "email_writer",
    "quirlbot_humanizer", "quirlbot_research", "reply_classifier",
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

    if "provider" in patch and patch["provider"] not in ("ollama", "claude"):
        raise HTTPException(
            status_code=400,
            detail=f"provider must be 'ollama' or 'claude', got {patch['provider']!r}",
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
async def mailer_status():
    """Check SMTP and IMAP login health concurrently.

    The Mailer screen polls this every 60 seconds so the connection
    indicator stays accurate without the user having to refresh.
    """
    status = await mailer.check_connection()
    return status.to_dict()


@app.get("/api/mailer/inbox")
async def mailer_inbox(limit: int = 50):
    """List unread messages from the user's INBOX, newest-first.

    Returns at most ``limit`` messages (capped at 200 internally to
    protect the IMAP server from us). Messages are NOT marked as read
    by this call — users have to explicitly open one for that.
    """
    messages = await mailer.list_unread(limit=limit)
    return {
        "count": len(messages),
        "messages": [m.to_dict() for m in messages],
    }


@app.get("/api/mailer/inbox/{uid}")
async def mailer_message(uid: str):
    """Fetch the full body of one inbox message by UID."""
    if not uid or not uid.isdigit():
        raise HTTPException(status_code=400, detail="UID must be a digit string.")
    msg = await mailer.get_message(uid)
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

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="127.0.0.1",  # Only accessible locally (security)
        port=8000,
        reload=True,        # Auto-reload on file changes (dev only)
        log_level="info"
    )
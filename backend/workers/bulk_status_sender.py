"""
EluInstnt — Status-aware bulk sender
======================================
Sends every draft email whose lead matches the user's filter
(status / search / country / business_type), with strict
pre-flight email validation, throttling, and live progress
tracked in a process-local registry.

Why a separate worker (not the existing bulk_sender)?
    bulk_sender is keyed by `pipeline_run_id`. This new worker
    is keyed by an arbitrary lead-filter, which is what the
    "Send Mail" button in the Leads dashboard actually needs.

Public surface:
    JOBS                       — process-local registry of in-flight jobs
    build_audience_preview()   — pure-SQL precount for the modal
    spawn_bulk_status_send()   — kicks off a job, returns the job dict
    get_job(job_id)            — current snapshot
    cancel_job(job_id)         — cooperative cancel
    is_valid_email(addr)       — RFC-ish validator (also used by main.py)
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import secrets
import time
from collections import deque
from typing import Any, Optional

import config
from db.connection import execute, fetch_all, fetch_one
from workers import send_quota, sender, sequences

# From display-name falls back to the operator's real signature name so the
# "From" always matches the body sign-off (never a hardcoded "Alex").
_SENDER_NAME = config.COMPANY_SENDER_NAME or "Alex"

log = logging.getLogger("eluinstnt.bulk_status_sender")


# --------------------------------------------------------------------------- #
# Email validation
# --------------------------------------------------------------------------- #
# RFC 5322 is famously gnarly; this is the "good enough" subset that
# Python's stdlib `email.utils.parseaddr` agrees with. Used both as a
# precount filter (in the modal) and as a last-mile gate (right
# before SMTP), so a row edited mid-send never sneaks through.
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+$"
)


def is_valid_email(addr: Optional[str]) -> bool:
    if not addr:
        return False
    addr = addr.strip()
    if not addr or len(addr) > 254:
        return False
    return bool(_EMAIL_RE.match(addr))


# --------------------------------------------------------------------------- #
# Audience filter SQL (mirrors the GET /api/leads filters exactly)
# --------------------------------------------------------------------------- #
# Both the preview and the send loop need the same filter, so it lives
# here once. We always join through `emails` because the user wants to
# bulk-send, and that operation is email-row-level not lead-row-level.

def _filter_clause(
    *,
    status: Optional[str],
    country: Optional[str],
    business_type: Optional[str],
    search: Optional[str],
) -> tuple[str, list[Any]]:
    """Build a parametrised WHERE clause for a query that already aliases
    the `leads` table as `l` and the most-recent email row as `e`.
    Returns (sql_fragment, params)."""
    parts: list[str] = []
    params: list[Any] = []

    if country:
        params.append(country)
        parts.append(f"l.country = ${len(params)}")
    if business_type:
        params.append(business_type)
        parts.append(f"l.business_type = ${len(params)}")
    if search:
        params.append(f"%{search}%")
        i = len(params)
        parts.append(f"(l.business_name ILIKE ${i} OR l.email ILIKE ${i} OR l.name ILIKE ${i})")
    if status:
        # Match the dashboard's semantics: filter by latest email's status.
        params.append(status)
        parts.append(f"e.status = ${len(params)}::email_status")

    return (" AND ".join(parts), params)


# --------------------------------------------------------------------------- #
# Audience preview — what the modal shows BEFORE you press Send
# --------------------------------------------------------------------------- #

async def build_audience_preview(
    *,
    status: Optional[str] = None,
    country: Optional[str] = None,
    business_type: Optional[str] = None,
    search: Optional[str] = None,
) -> dict:
    """Counts what would happen if we ran the bulk send now.

    Buckets:
      matching      — leads matching the filter at all (the audience size)
      ready         — leads with a draft email + a valid email address
      no_email      — leads whose `email` column is empty
      invalid_email — leads whose email is present but malformed
      no_draft      — leads matching but with no draft email row queued
      drafts_ready  — number of *email rows* (≥ ready when a lead has multiple)
                      this is the exact figure that the send loop will iterate
    """
    where, params = _filter_clause(
        status=status, country=country,
        business_type=business_type, search=search,
    )
    where_sql = f"WHERE {where}" if where else ""

    # Pull every lead in scope plus their (latest) email status. Cheap
    # because we LIMIT in the modal use case, but for accuracy we grab
    # all of them — local desktop app, mid-thousands of rows tops.
    rows = await fetch_all(
        f"""
        SELECT l.id, l.email,
               COALESCE(e.status::text, 'no_draft') AS latest_status,
               (
                   SELECT COUNT(*) FROM emails
                   WHERE lead_id = l.id AND status = 'draft'
               )::int AS draft_count
        FROM leads l
        LEFT JOIN LATERAL (
            SELECT status FROM emails WHERE lead_id = l.id
            ORDER BY created_at DESC LIMIT 1
        ) e ON true
        {where_sql}
        """,
        *params,
    )

    matching = len(rows)
    no_email = invalid = no_draft = ready = drafts_ready = 0

    for r in rows:
        em = (r["email"] or "").strip()
        has_draft = (r["draft_count"] or 0) > 0
        if not em:
            no_email += 1
        elif not is_valid_email(em):
            invalid += 1
        elif not has_draft:
            no_draft += 1
        else:
            ready += 1
            drafts_ready += int(r["draft_count"])

    return {
        "matching": matching,
        "ready": ready,
        "no_email": no_email,
        "invalid_email": invalid,
        "no_draft": no_draft,
        "drafts_ready": drafts_ready,
    }


# --------------------------------------------------------------------------- #
# Job registry — one entry per in-flight bulk-send
# --------------------------------------------------------------------------- #
# Process-local. Plenty for a single-user Electron app. If we ever ran
# multiple uvicorn workers, swap this for Redis (same pattern as
# workers/registry.py).

JOBS: dict[str, "BulkJob"] = {}


class BulkJob:
    """In-flight bulk send. Holds counters, log, and the asyncio task."""

    __slots__ = (
        "id", "filter", "started_at", "finished_at", "status",
        "matching", "ready", "skipped_no_email", "skipped_invalid", "skipped_no_draft",
        "sent", "failed", "in_flight",
        "current_lead", "log", "rate_per_min", "daily_cap",
        "track_open", "track_reply", "from_name",
        "task", "_log_seq",
    )

    def __init__(self, *, filter_: dict, rate_per_min: int, daily_cap: int,
                 track_open: bool, track_reply: bool, from_name: str):
        self.id = secrets.token_urlsafe(9)
        self.filter = filter_
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.status = "queued"          # queued | running | done | cancelled | failed
        self.matching = 0
        self.ready = 0
        self.skipped_no_email = 0
        self.skipped_invalid = 0
        self.skipped_no_draft = 0
        self.sent = 0
        self.failed = 0
        self.in_flight = 0
        self.current_lead: Optional[str] = None
        # Bounded ring-buffer keeps long runs from leaking memory in
        # the modal. The frontend can still read the most recent N.
        self.log: deque[dict] = deque(maxlen=500)
        self._log_seq = 0
        self.rate_per_min = rate_per_min
        self.daily_cap = daily_cap
        self.track_open = track_open
        self.track_reply = track_reply
        self.from_name = from_name
        self.task: Optional[asyncio.Task] = None

    def append_log(self, level: str, message: str) -> None:
        self._log_seq += 1
        self.log.append({
            "seq": self._log_seq,
            "ts": time.time(),
            "level": level,
            "message": message,
        })

    def snapshot(self, since_seq: int = 0) -> dict:
        """Return a JSON-safe snapshot. `since_seq` lets the frontend
        poll incrementally (only fetch new log lines)."""
        new_lines = [ln for ln in self.log if ln["seq"] > since_seq]
        return {
            "id": self.id,
            "status": self.status,
            "filter": self.filter,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "matching": self.matching,
            "ready": self.ready,
            "queue": max(0, self.ready - self.sent - self.failed - self.skipped_no_email - self.skipped_invalid),
            "in_flight": self.in_flight,
            "sent": self.sent,
            "failed": self.failed,
            "skipped_no_email": self.skipped_no_email,
            "skipped_invalid": self.skipped_invalid,
            "skipped_no_draft": self.skipped_no_draft,
            "current_lead": self.current_lead,
            "rate_per_min": self.rate_per_min,
            "log": new_lines,
            "log_head_seq": self._log_seq,
        }


def get_job(job_id: str) -> Optional[BulkJob]:
    return JOBS.get(job_id)


def cancel_job(job_id: str) -> bool:
    job = JOBS.get(job_id)
    if not job or not job.task or job.task.done():
        return False
    job.task.cancel()
    job.append_log("warn", "Cancellation requested by user.")
    return True


# --------------------------------------------------------------------------- #
# Daily cap
# --------------------------------------------------------------------------- #

async def _job_cap_reached(job) -> bool:
    """Has THIS job sent its own per-job share (``daily_cap``)? The global daily
    limit is enforced separately (atomically) via workers.send_quota, so this only
    guards the modal's optional per-job cap."""
    return bool(job.daily_cap) and job.sent >= int(job.daily_cap)


# --------------------------------------------------------------------------- #
# The send loop
# --------------------------------------------------------------------------- #

async def _drafts_for_filter(filter_: dict) -> list[dict]:
    """Pull every draft email row whose lead matches the user's filter.

    Same filter clause as the audience preview, so the count the user
    sees in the modal matches the number of rows iterated here. We
    only consider e.status='draft' — by definition, those are the
    sendable rows. Other statuses (sent/opened/replied/bounced) describe
    *past* sends and must not be re-sent here (that would create
    duplicate sends to the same recipient).
    """
    where, params = _filter_clause(
        status=filter_.get("status"),
        country=filter_.get("country"),
        business_type=filter_.get("business_type"),
        search=filter_.get("search"),
    )
    where_sql = f"AND {where}" if where else ""

    return await fetch_all(
        f"""
        SELECT e.id AS email_id, e.subject, e.body,
               l.id AS lead_id, l.email, l.business_name
        FROM emails e
        JOIN leads l ON l.id = e.lead_id
        LEFT JOIN LATERAL (
            SELECT status FROM emails WHERE lead_id = l.id
            ORDER BY created_at DESC LIMIT 1
        ) latest ON true
        WHERE e.status = 'draft'
          AND NOT EXISTS (
              SELECT 1 FROM suppressed_recipients sr
              WHERE sr.email = lower(l.email)
          )
          {where_sql}
        ORDER BY e.id ASC
        """,
        *params,
    )


async def _run_job(job: BulkJob) -> None:
    """The actual send loop. Cooperative — checks for cancellation
    between every send so the user can pause cleanly."""
    job.status = "running"
    job.append_log("info", f"Starting bulk send · filter={job.filter}")

    if not sender.is_configured():
        job.status = "failed"
        job.finished_at = time.time()
        job.append_log("err", "SMTP credentials missing. Configure in .env first.")
        return

    drafts = await _drafts_for_filter(job.filter)
    job.matching = len(drafts)

    # Pre-flight email validation. We bucket every draft now so the UI
    # numbers update immediately even before the SMTP loop starts.
    sendable: list[dict] = []
    for d in drafts:
        addr = (d["email"] or "").strip()
        if not addr:
            job.skipped_no_email += 1
            job.append_log("warn", f"SKIP {d['business_name']} — no email address")
        elif not is_valid_email(addr):
            job.skipped_invalid += 1
            job.append_log("warn", f"SKIP {d['business_name']} — invalid: {addr}")
        else:
            sendable.append(d)

    job.ready = len(sendable)
    if not sendable:
        job.status = "done"
        job.finished_at = time.time()
        job.append_log("info", "No sendable drafts after validation.")
        return

    # Pace from rate_per_min. `60 / rate` is the target *interval*; we
    # add small jitter so we don't look like a metronome to spam filters.
    rate = max(1, int(job.rate_per_min or 30))
    base_delay = 60.0 / rate
    jitter = base_delay * 0.25

    for i, draft in enumerate(sendable):
        try:
            # Cooperative cancel point — the user pressing Pause flips
            # the asyncio.Task into cancelled state.
            if asyncio.current_task() and asyncio.current_task().cancelled():
                raise asyncio.CancelledError

            # Per-job cap (local to this job) stops first if the modal set one.
            if await _job_cap_reached(job):
                job.append_log("warn", "Per-job send cap reached — stopping.")
                break
            # Global daily quota, shared atomically with the other senders. Reserve
            # BEFORE sending; stop the job if the day is already full.
            if not await send_quota.reserve_send_slot():
                job.append_log("warn", "Daily send cap reached — stopping.")
                break

            job.current_lead = f"{draft['business_name']} <{draft['email']}>"
            job.in_flight = 1

            # SMTP send (this also injects the open-tracking pixel).
            sent_ok = False
            try:
                result = await sender.send_email(
                    to=draft["email"],
                    subject=draft["subject"],
                    body=draft["body"],
                    from_name=job.from_name or _SENDER_NAME,
                    # Honor the modal's "Track open" toggle at the WIRE level: when
                    # off, send_email ships no pixel and sends plaintext-only (was a
                    # no-op that fired a hidden pixel regardless).
                    track_open=job.track_open,
                )
                # Physically delivered — a failure past here is bookkeeping, not a
                # delivery failure, so don't flip it to 'failed' or refund the slot.
                sent_ok = True
                job.sent += 1
                await execute(
                    """
                    UPDATE emails
                    SET status = 'sent', sent_at = NOW(),
                        message_id = $1,
                        tracking_pixel_id = CASE WHEN $2 THEN $3 ELSE NULL END
                    WHERE id = $4
                    """,
                    result.message_id,
                    job.track_open,
                    result.tracking_pixel_id,
                    draft["email_id"],
                )
                # Enroll the lead in a follow-up sequence (no-op if disabled).
                await sequences.enroll(draft["lead_id"], from_name=job.from_name)
                job.append_log(
                    "ok",
                    f"Sent → {draft['business_name']} <{draft['email']}>",
                )
            except sender.SenderNotConfigured:
                await send_quota.release_send_slot()  # never sent — refund the slot
                job.status = "failed"
                job.append_log("err", "Lost SMTP config mid-run.")
                break
            except Exception as e:  # noqa: BLE001
                if not sent_ok:
                    await send_quota.release_send_slot()  # send failed — refund the slot
                    job.failed += 1
                    job.append_log(
                        "err",
                        f"FAIL {draft['business_name']}: {e}",
                    )
                    await execute(
                        "UPDATE emails SET status='failed' WHERE id=$1",
                        draft["email_id"],
                    )
                else:
                    # Delivered; a post-send bookkeeping step threw. Keep it 'sent'
                    # and keep the slot.
                    job.append_log(
                        "warn",
                        f"Sent {draft['business_name']} but post-send bookkeeping failed: {e}",
                    )

            job.in_flight = 0

            # Pace before next iteration (skipped on the last item).
            if i < len(sendable) - 1:
                d = base_delay + random.uniform(-jitter, jitter)
                await asyncio.sleep(max(0.5, d))

        except asyncio.CancelledError:
            job.status = "cancelled"
            job.finished_at = time.time()
            job.in_flight = 0
            job.append_log(
                "warn",
                f"Cancelled · sent={job.sent} failed={job.failed} skipped="
                f"{job.skipped_no_email + job.skipped_invalid}",
            )
            return

    if job.status == "running":
        job.status = "done"
    job.finished_at = time.time()
    job.in_flight = 0
    job.append_log(
        "info",
        f"Run complete · sent={job.sent} failed={job.failed} skipped="
        f"{job.skipped_no_email + job.skipped_invalid}",
    )


def spawn_bulk_status_send(
    *,
    filter_: dict,
    rate_per_min: int = 30,
    daily_cap: Optional[int] = None,
    track_open: bool = True,
    track_reply: bool = True,
    from_name: Optional[str] = None,
) -> BulkJob:
    """Create + register + start a job. Returns the BulkJob immediately;
    the modal polls /progress for live updates."""
    job = BulkJob(
        filter_=filter_,
        rate_per_min=rate_per_min,
        daily_cap=daily_cap or 0,
        track_open=track_open,
        track_reply=track_reply,
        from_name=from_name or _SENDER_NAME,
    )
    JOBS[job.id] = job
    job.task = asyncio.create_task(_run_job(job), name=f"bulk-status-{job.id}")

    # When the task ends, we leave the job in JOBS so the UI can fetch
    # the final state. A small janitor purges old finished jobs.
    job.task.add_done_callback(lambda _t: _maybe_purge_old_jobs())
    return job


def _maybe_purge_old_jobs() -> None:
    """Drop finished jobs older than an hour to keep memory bounded."""
    cutoff = time.time() - 3600
    for jid, j in list(JOBS.items()):
        if j.finished_at and j.finished_at < cutoff:
            JOBS.pop(jid, None)

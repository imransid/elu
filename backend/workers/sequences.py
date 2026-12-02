"""
EluInstnt — Automated follow-up sequences
==========================================
Cold-email reality (2026 benchmark data): the first email earns ~58% of
replies, the remaining ~42% come from follow-ups. Sending one email and
stopping leaves nearly half the pipeline's potential replies on the table.

This worker closes that gap. Every lead that receives an initial cold email
is *enrolled* in a sequence (``enroll``). A single long-lived asyncio task
(modeled on ``workers/tracker.py`` and ``workers/autopp/scheduler.py``) then:

  1. STOPS any sequence whose lead has replied or bounced (the win/lose
     conditions) — replies are detected by ``workers/tracker.py``.
  2. SENDS the next follow-up for any sequence that is due, on the configured
     cadence and inside the configured mid-morning send window, threading each
     touch into the original mail thread (Re: + In-Reply-To/References).
  3. ADVANCES the sequence to the next step, or COMPLETES it once all touches
     are exhausted.

Everything is settings-driven and self-disabling: if ``followups_enabled`` is
false, SMTP isn't configured, or we're outside the send window, the loop just
idles. Follow-ups share the global ``daily_send_limit`` and per-send delays so
this never becomes a blast.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import random
from typing import Optional

import config
from db.connection import execute, execute_returning, fetch_all, fetch_one
from workers import send_quota, sender, writer
from workers.analyzer import Analysis

log = logging.getLogger("eluinstnt.sequences")

TICK_SEC = 60  # how often to reconcile stops + check for due follow-ups


# --------------------------------------------------------------------------- #
# Settings helpers
# --------------------------------------------------------------------------- #
async def _setting(key: str, default):
    row = await fetch_one("SELECT value FROM settings WHERE key=$1", key)
    if not row or row["value"] is None:
        return default
    return row["value"]


async def _enabled() -> bool:
    return bool(await _setting("followups_enabled", True))


async def _max_steps() -> int:
    try:
        return max(1, int(await _setting("followup_max_steps", 4)))
    except (TypeError, ValueError):
        return 4


async def _gap_days() -> list[int]:
    raw = await _setting("followup_gap_days", [3, 4, 7])
    if isinstance(raw, str):
        # Defensive: a setting stored as a JSON string rather than array.
        import json
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001
            raw = [3, 4, 7]
    gaps = [int(x) for x in (raw or []) if str(x).strip().lstrip("-").isdigit()]
    return gaps or [3, 4, 7]


def _gap_for_step(gaps: list[int], step_just_sent: int) -> int:
    """Days to wait before the touch that follows ``step_just_sent``.

    gap before touch N = gaps[N-2]; the touch after step S is touch S+1, so the
    index is (S+1)-2 = S-1. Clamp to the last gap for steps beyond the array.
    """
    idx = max(0, step_just_sent - 1)
    if idx >= len(gaps):
        idx = len(gaps) - 1
    return max(1, gaps[idx])


async def _in_send_window() -> bool:
    """True if the current local hour is inside [start, end)."""
    try:
        start = int(await _setting("followup_window_start_hour", 9))
        end = int(await _setting("followup_window_end_hour", 12))
    except (TypeError, ValueError):
        start, end = 9, 12
    hour = datetime.datetime.now().hour
    if end <= start:  # misconfigured window → treat as always open
        return True
    return start <= hour < end


async def _send_delay_bounds() -> tuple[float, float]:
    mn = await _setting("min_send_delay_sec", 60)
    mx = await _setting("max_send_delay_sec", 120)
    try:
        min_s = float(mn)
        max_s = float(mx)
    except (TypeError, ValueError):
        min_s, max_s = 60.0, 120.0
    return max(1.0, min_s), max(min_s, max_s)


async def _daily_remaining() -> int:
    """Remaining sends in the shared daily quota. Follow-ups draw from the SAME
    ``send_counters`` pool as the bulk senders (workers.send_quota) so the three
    senders together can't exceed ``daily_send_limit``."""
    return await send_quota.remaining()


# --------------------------------------------------------------------------- #
# Enrollment (called by the senders right after an initial email goes out)
# --------------------------------------------------------------------------- #
async def enroll(lead_id: int, from_name: Optional[str] = None) -> None:
    """Enroll a lead in a follow-up sequence after its initial email is sent.

    Idempotent: if the lead already has a sequence row we leave it alone (a
    re-send shouldn't reset progress). No-op when follow-ups are disabled or
    only one touch is configured. Never raises — enrollment must never break
    the send loop that calls it.
    """
    try:
        if not await _enabled():
            return
        max_steps = await _max_steps()
        if max_steps <= 1:
            return
        gaps = await _gap_days()
        gap0 = _gap_for_step(gaps, 1)  # days until touch #2
        await execute(
            """
            INSERT INTO email_sequences
                (lead_id, status, current_step, max_steps,
                 next_run_at, last_sent_at, from_name)
            VALUES ($1, 'active', 1, $2,
                    NOW() + ($3 * INTERVAL '1 day'), NOW(), $4)
            ON CONFLICT (lead_id) DO NOTHING
            """,
            lead_id, max_steps, gap0,
            (from_name or config.COMPANY_SENDER_NAME or "Alex"),
        )
        log.info("[sequences] enrolled lead %s (max_steps=%s, next in %sd)",
                 lead_id, max_steps, gap0)
    except Exception as e:  # noqa: BLE001
        log.warning("[sequences] enroll failed for lead %s: %s", lead_id, e)


# --------------------------------------------------------------------------- #
# Public status / control (used by the API)
# --------------------------------------------------------------------------- #
async def sequence_for_lead(lead_id: int) -> Optional[dict]:
    row = await fetch_one(
        """
        SELECT id, lead_id, status, current_step, max_steps,
               next_run_at, last_sent_at, stop_reason, from_name,
               created_at, updated_at
        FROM email_sequences WHERE lead_id=$1
        """,
        lead_id,
    )
    return dict(row) if row else None


async def stop_sequence(lead_id: int, reason: str = "manual") -> bool:
    """Manually halt a sequence (e.g. the user took over the conversation)."""
    row = await execute_returning(
        """
        UPDATE email_sequences
        SET status='stopped', stop_reason=$2, next_run_at=NULL, updated_at=NOW()
        WHERE lead_id=$1 AND status='active'
        RETURNING id
        """,
        lead_id, reason,
    )
    return bool(row)


# --------------------------------------------------------------------------- #
# Reconcile: stop sequences whose lead replied or bounced
# --------------------------------------------------------------------------- #
async def _reconcile_stops() -> int:
    """Flip active sequences to terminal states based on email outcomes.

    A reply is the win condition (status 'replied'); a bounce means the
    address is dead ('stopped'). Both halt future touches immediately.
    """
    stopped = 0
    rows = await fetch_all(
        """
        UPDATE email_sequences s
        SET status='replied', stop_reason='lead_replied',
            next_run_at=NULL, updated_at=NOW()
        WHERE s.status='active'
          AND EXISTS (
              SELECT 1 FROM emails e
              WHERE e.lead_id = s.lead_id AND e.status = 'replied'
          )
        RETURNING s.id
        """
    )
    stopped += len(rows)
    rows = await fetch_all(
        """
        UPDATE email_sequences s
        SET status='stopped', stop_reason='bounced',
            next_run_at=NULL, updated_at=NOW()
        WHERE s.status='active'
          AND EXISTS (
              SELECT 1 FROM emails e
              WHERE e.lead_id = s.lead_id AND e.status = 'bounced'
          )
        RETURNING s.id
        """
    )
    stopped += len(rows)
    return stopped


# --------------------------------------------------------------------------- #
# Send the next follow-up for the due sequences
# --------------------------------------------------------------------------- #
async def _due_sequences(limit: int) -> list[dict]:
    return await fetch_all(
        """
        SELECT s.id AS seq_id, s.lead_id, s.current_step, s.max_steps,
               s.from_name,
               l.business_name, l.business_type, l.city, l.email
        FROM email_sequences s
        JOIN leads l ON l.id = s.lead_id
        WHERE s.status = 'active'
          AND s.current_step < s.max_steps
          AND s.next_run_at IS NOT NULL
          AND s.next_run_at <= NOW()
          AND l.email IS NOT NULL AND l.email <> ''
          AND NOT EXISTS (
              SELECT 1 FROM suppressed_recipients sr
              WHERE sr.email = lower(l.email)
          )
        ORDER BY s.next_run_at ASC
        LIMIT $1
        """,
        limit,
    )


async def _thread_anchor(lead_id: int) -> dict:
    """Subject/message-id anchors for threading a follow-up.

    Returns the root (initial) email — for the threaded subject and
    parent_email_id — plus the most recent sent message_id to point
    In-Reply-To at. Missing pieces just mean fewer threading headers.
    """
    root = await fetch_one(
        """
        SELECT id, subject, message_id
        FROM emails
        WHERE lead_id=$1 AND sequence_step=1
        ORDER BY created_at ASC
        LIMIT 1
        """,
        lead_id,
    )
    latest = await fetch_one(
        """
        SELECT message_id
        FROM emails
        WHERE lead_id=$1 AND message_id IS NOT NULL AND status <> 'draft'
        ORDER BY sent_at DESC NULLS LAST, id DESC
        LIMIT 1
        """,
        lead_id,
    )
    return {
        "root_id": root["id"] if root else None,
        "root_subject": (root["subject"] if root else None) or "Following up",
        "root_message_id": root["message_id"] if root else None,
        "latest_message_id": (latest["message_id"] if latest else None),
    }


def _re_subject(subject: str) -> str:
    s = (subject or "").strip()
    return s if s.lower().startswith("re:") else f"Re: {s}"


async def _load_analysis(lead_id: int) -> Analysis:
    """Rebuild an Analysis from the persisted website_analysis row.

    Follow-ups still read well without analysis (the templates and the
    LLM prompt both degrade gracefully), so an empty Analysis is fine.
    """
    row = await fetch_one(
        """
        SELECT pages_crawled, problems, opportunities, analyst_brief, raw_content
        FROM website_analysis
        WHERE lead_id=$1
        ORDER BY analyzed_at DESC
        LIMIT 1
        """,
        lead_id,
    )
    if not row:
        return Analysis(
            pages_crawled=[], problems=[], opportunities=[],
            raw_content="", source="empty",
        )
    return Analysis(
        pages_crawled=list(row["pages_crawled"] or []),
        problems=list(row["problems"] or []),
        opportunities=list(row["opportunities"] or []),
        raw_content=row["raw_content"] or "",
        source="db",
        analyst_brief=row["analyst_brief"] if isinstance(row["analyst_brief"], dict) else None,
    )


async def _replied_already(lead_id: int) -> bool:
    row = await fetch_one(
        "SELECT 1 FROM emails WHERE lead_id=$1 AND status IN ('replied','bounced') LIMIT 1",
        lead_id,
    )
    return bool(row)


async def _send_one_followup(seq: dict, gaps: list[int]) -> bool:
    """Generate, send, persist, and advance a single follow-up. Returns True
    if a touch was actually sent."""
    lead_id = seq["lead_id"]
    next_step = int(seq["current_step"]) + 1

    # Defensive: the reply could have arrived between reconcile and now.
    if await _replied_already(lead_id):
        await execute(
            """
            UPDATE email_sequences
            SET status='replied', stop_reason='lead_replied',
                next_run_at=NULL, updated_at=NOW()
            WHERE id=$1
            """,
            seq["seq_id"],
        )
        return False

    # Claim a slot from the shared daily quota BEFORE generating/sending, so a
    # follow-up can't push the day past the limit another sender is also drawing
    # from. False => the day filled up; skip (caller stops the tick).
    if not await send_quota.reserve_send_slot():
        log.info("[sequences] daily send limit reached — skipping lead %s", lead_id)
        return False

    try:
        analysis = await _load_analysis(lead_id)
        body = await writer.draft_followup(
            business_name=seq["business_name"] or "there",
            business_type=seq["business_type"] or "business",
            city=seq.get("city"),
            analysis=analysis,
            step=next_step,
        )

        anchor = await _thread_anchor(lead_id)
        subject = _re_subject(anchor["root_subject"])
        from_name = seq.get("from_name") or config.COMPANY_SENDER_NAME or "Alex"

        result = await sender.send_email(
            to=seq["email"],
            subject=subject,
            body=body,
            from_name=from_name,
            in_reply_to=anchor["latest_message_id"] or anchor["root_message_id"],
            references=anchor["root_message_id"],
        )
    except Exception:
        # Nothing was delivered — hand the reserved slot back to the pool.
        await send_quota.release_send_slot()
        raise

    # Persist the touch as its own email row, threaded to the root.
    await execute(
        """
        INSERT INTO emails
            (lead_id, subject, body, status, message_id, tracking_pixel_id,
             sent_at, sequence_step, parent_email_id)
        VALUES ($1, $2, $3, 'sent', $4, $5, NOW(), $6, $7)
        """,
        lead_id, subject, body, result.message_id, result.tracking_pixel_id,
        next_step, anchor["root_id"],
    )

    # Advance the sequence: complete it if that was the last touch, else
    # schedule the following one.
    if next_step >= int(seq["max_steps"]):
        await execute(
            """
            UPDATE email_sequences
            SET current_step=$2, last_sent_at=NOW(), status='completed',
                stop_reason='max_reached', next_run_at=NULL, updated_at=NOW()
            WHERE id=$1
            """,
            seq["seq_id"], next_step,
        )
    else:
        gap = _gap_for_step(gaps, next_step)
        await execute(
            """
            UPDATE email_sequences
            SET current_step=$2, last_sent_at=NOW(),
                next_run_at=NOW() + ($3 * INTERVAL '1 day'), updated_at=NOW()
            WHERE id=$1
            """,
            seq["seq_id"], next_step, gap,
        )
    log.info("[sequences] sent follow-up #%s to lead %s (%s)",
             next_step, lead_id, seq["email"])
    return True


# --------------------------------------------------------------------------- #
# One scheduler tick
# --------------------------------------------------------------------------- #
async def run_once() -> dict:
    """Reconcile stops, then send any due follow-ups. Returns a small summary."""
    stopped = await _reconcile_stops()

    if not await _enabled():
        return {"stopped": stopped, "sent": 0, "skipped": "disabled"}
    if not sender.is_configured():
        return {"stopped": stopped, "sent": 0, "skipped": "smtp_unconfigured"}
    if not await _in_send_window():
        return {"stopped": stopped, "sent": 0, "skipped": "outside_window"}

    remaining = await _daily_remaining()
    if remaining <= 0:
        return {"stopped": stopped, "sent": 0, "skipped": "daily_limit"}

    due = await _due_sequences(remaining)
    if not due:
        return {"stopped": stopped, "sent": 0, "skipped": "none_due"}

    gaps = await _gap_days()
    min_s, max_s = await _send_delay_bounds()
    sent = 0
    for i, seq in enumerate(due):
        try:
            if await _send_one_followup(seq, gaps):
                sent += 1
        except sender.SenderNotConfigured:
            log.warning("[sequences] SMTP lost mid-run — stopping tick")
            break
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[sequences] follow-up failed for lead %s: %s",
                        seq.get("lead_id"), e)
        # Pace between sends, but don't sleep after the last one.
        if i < len(due) - 1:
            await asyncio.sleep(random.uniform(min_s, max_s))

    return {"stopped": stopped, "sent": sent}


# --------------------------------------------------------------------------- #
# Lifespan-managed background loop
# --------------------------------------------------------------------------- #
_task: Optional[asyncio.Task] = None


async def _loop() -> None:
    log.info("[sequences] follow-up scheduler started (tick=%ss)", TICK_SEC)
    while True:
        try:
            summary = await run_once()
            if summary.get("sent") or summary.get("stopped"):
                log.info("[sequences] tick: sent=%s stopped=%s",
                         summary.get("sent"), summary.get("stopped"))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[sequences] tick failed: %s", e)
        try:
            await asyncio.sleep(TICK_SEC)
        except asyncio.CancelledError:
            raise


def start() -> None:
    """Start the background loop. Safe to call multiple times."""
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_loop(), name="followup-sequencer")


def stop() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
    _task = None

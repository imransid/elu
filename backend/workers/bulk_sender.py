"""
EluInstnt — Bulk sender worker
================================
Runs after the user clicks "Approve & Send". Iterates every draft email
for a pipeline run and sends it via Gmail SMTP with randomized delays
(respecting min/max from `settings`).

- Registered under the same run_id as the scrape worker, so /cancel
  also stops bulk sending.
- Honors the DAILY_SEND_LIMIT setting: if today's sent count + pending
  > limit, we stop early and mark the run 'paused'.
- Respects per-lead status: if an email is already 'sent' we skip it.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Optional

import config
from db.connection import execute, fetch_all, fetch_one
from workers import registry, send_quota, sender, sequences

# The From display-name MUST match the body sign-off / signature, or the email
# reads as spoofed (From "Alex", signed with the operator's real name) — a classic
# mass-mail tell that depresses replies. Single source of truth: config.
_SENDER_NAME = config.COMPANY_SENDER_NAME or "Alex"

log = logging.getLogger("eluinstnt.bulk_sender")


async def _mark_status(run_id: int, status: str, *, finish: bool = False) -> None:
    if finish:
        await execute(
            "UPDATE pipeline_runs SET status=$1::pipeline_status, finished_at=NOW() WHERE id=$2",
            status, run_id,
        )
    else:
        await execute(
            "UPDATE pipeline_runs SET status=$1::pipeline_status WHERE id=$2",
            status, run_id,
        )


async def _current_status(run_id: int) -> Optional[str]:
    row = await fetch_one("SELECT status FROM pipeline_runs WHERE id=$1", run_id)
    return row["status"] if row else None


async def _drafts_for_run(run_id: int) -> list[dict]:
    return await fetch_all(
        """
        SELECT e.id, e.subject, e.body, l.id AS lead_id, l.email, l.business_name
        FROM emails e
        JOIN leads l ON l.id = e.lead_id
        WHERE l.pipeline_run_id = $1
          AND e.status = 'draft'
          AND l.email IS NOT NULL
          AND l.email <> ''
          AND NOT EXISTS (
              SELECT 1 FROM suppressed_recipients s
              WHERE s.email = lower(l.email)
          )
        ORDER BY e.id ASC
        """,
        run_id,
    )


async def _send_delay_bounds() -> tuple[float, float]:
    mn = await fetch_one("SELECT value FROM settings WHERE key='min_send_delay_sec'")
    mx = await fetch_one("SELECT value FROM settings WHERE key='max_send_delay_sec'")
    min_s = float(mn["value"]) if mn else 60.0
    max_s = float(mx["value"]) if mx else 120.0
    return max(1.0, min_s), max(min_s, max_s)


async def run_bulk_send(run_id: int) -> None:
    log.info("[bulk %s] starting", run_id)
    try:
        # Sanity: must be configured, else the API shouldn't have let us in.
        if not sender.is_configured():
            await _mark_status(run_id, "failed", finish=True)
            log.warning("[bulk %s] SMTP not configured", run_id)
            return

        # Move the run into 'running' (it may have been 'paused' after scrape).
        await _mark_status(run_id, "running", finish=False)

        drafts = await _drafts_for_run(run_id)
        if not drafts:
            log.info("[bulk %s] no drafts to send", run_id)
            await _mark_status(run_id, "completed", finish=True)
            return

        min_s, max_s = await _send_delay_bounds()
        sent_count = 0

        for draft in drafts:
            if await _current_status(run_id) in (None, "cancelled", "failed"):
                log.info("[bulk %s] cancelled mid-send (%d sent)", run_id, sent_count)
                return

            # Reserve a slot BEFORE sending (race-free, shared across all senders);
            # pause if the day is full.
            if not await send_quota.reserve_send_slot():
                log.info("[bulk %s] daily send limit reached — pausing", run_id)
                await _mark_status(run_id, "paused", finish=False)
                return

            sent_ok = False
            try:
                result = await sender.send_email(
                    to=draft["email"],
                    subject=draft["subject"],
                    body=draft["body"],
                    from_name=_SENDER_NAME,
                )
                # The email is physically out now — from here on a failure is a
                # bookkeeping error, NOT a delivery failure. Don't flip it to
                # 'failed' or refund the slot for that.
                sent_ok = True
                sent_count += 1
                await execute(
                    """
                    UPDATE emails
                    SET status = 'sent', sent_at = NOW(),
                        message_id = $1, tracking_pixel_id = $2
                    WHERE id = $3
                    """,
                    result.message_id, result.tracking_pixel_id, draft["id"],
                )
                await execute(
                    "UPDATE pipeline_runs SET emails_sent = emails_sent + 1 WHERE id = $1",
                    run_id,
                )
                # Enroll the lead in a follow-up sequence so the scheduler
                # keeps nudging until they reply. No-op if follow-ups are off.
                await sequences.enroll(draft["lead_id"], from_name=_SENDER_NAME)
            except sender.SenderNotConfigured:
                await send_quota.release_send_slot()  # never sent — give the slot back
                await _mark_status(run_id, "failed", finish=True)
                log.warning("[bulk %s] lost SMTP config mid-run", run_id)
                return
            except Exception as e:  # noqa: BLE001
                if not sent_ok:
                    await send_quota.release_send_slot()  # send failed — don't waste the quota
                    log.warning(
                        "[bulk %s] send failed for draft %s → %s: %s",
                        run_id, draft["id"], draft["email"], e,
                    )
                    await execute(
                        "UPDATE emails SET status='failed' WHERE id=$1",
                        draft["id"],
                    )
                else:
                    # Delivered, but a follow-up bookkeeping step threw. Keep it
                    # 'sent' and keep the slot; just log the bookkeeping error.
                    log.warning(
                        "[bulk %s] post-send bookkeeping failed for draft %s (email WAS sent): %s",
                        run_id, draft["id"], e,
                    )

            # Pace between sends.
            try:
                await asyncio.sleep(random.uniform(min_s, max_s))
            except asyncio.CancelledError:
                raise

        # All drafts processed (sent, failed, or skipped).
        if await _current_status(run_id) == "running":
            await _mark_status(run_id, "completed", finish=True)
        log.info("[bulk %s] done — %d sent", run_id, sent_count)

    except asyncio.CancelledError:
        log.info("[bulk %s] cancelled", run_id)
        try:
            await _mark_status(run_id, "cancelled", finish=True)
        finally:
            raise
    except Exception as e:  # noqa: BLE001
        log.exception("[bulk %s] crashed: %s", run_id, e)
        try:
            await _mark_status(run_id, "failed", finish=True)
        except Exception:  # noqa: BLE001
            pass


def spawn(run_id: int) -> asyncio.Task:
    task = asyncio.create_task(run_bulk_send(run_id), name=f"bulk-send-{run_id}")
    registry.register(run_id, task)
    return task

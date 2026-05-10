"""
EluInstnt — IMAP reply tracker
================================
Polls the INBOX over IMAP (Gmail) every POLL_INTERVAL seconds and marks
any emails we sent as `replied` when we detect an inbound message whose
In-Reply-To or References header matches a Message-ID we stored in the
`emails` table.

If Gmail credentials are not configured, the poller logs a single line
and does nothing — the pipeline still works, just without reply detection.

All work happens in a long-lived asyncio task started on FastAPI lifespan.
"""

from __future__ import annotations

import asyncio
import email
import logging
import os
import re
from email import policy
from typing import Iterable, Optional

import aioimaplib

from db.connection import execute, fetch_all, fetch_one

log = logging.getLogger("eluinstnt.tracker")

POLL_INTERVAL_SEC = 60
_LOOKBACK_DAYS = 14  # only scan messages from the last N days
_MSGID_RE = re.compile(r"<[^>\s]+>")


def _imap_config() -> Optional[dict]:
    email_addr = os.getenv("GMAIL_EMAIL", "").strip()
    pw = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    host = os.getenv("GMAIL_IMAP_HOST", "imap.gmail.com").strip()
    port = int(os.getenv("GMAIL_IMAP_PORT", "993"))
    if not email_addr or not pw or pw in {"your-app-password-here"}:
        return None
    return {"email": email_addr, "password": pw, "host": host, "port": port}


def _extract_message_id_refs(raw_headers: bytes) -> set[str]:
    try:
        msg = email.message_from_bytes(raw_headers, policy=policy.default)
    except Exception:  # noqa: BLE001
        return set()
    refs: list[str] = []
    for header in ("In-Reply-To", "References"):
        v = msg.get(header)
        if v:
            refs.extend(_MSGID_RE.findall(v))
    return {r.strip() for r in refs if r.strip()}


async def _mark_replied(our_message_ids: Iterable[str]) -> int:
    """Bulk-update emails whose message_id matches any of the supplied refs.

    For every email we flip to ``replied`` we also copy its subject+body
    into ``winning_examples`` so the writer can use them as few-shot
    examples on the next run (live feedback loop).
    """
    ids = list({m for m in our_message_ids if m})
    if not ids:
        return 0
    rows = await fetch_all(
        """
        UPDATE emails
        SET status = 'replied', replied_at = NOW()
        WHERE message_id = ANY($1::text[])
          AND status != 'replied'
        RETURNING id
        """,
        ids,
    )
    flipped_ids = [r["id"] for r in rows if r.get("id") is not None]
    if flipped_ids:
        await _store_as_winners(flipped_ids)
    return len(flipped_ids)


async def _store_as_winners(email_ids: list[int]) -> None:
    """Copy replied emails into `winning_examples` (idempotent per email).

    We skip inserts where a winning example for this email already
    exists so re-detecting the same reply doesn't duplicate rows.
    """
    if not email_ids:
        return
    try:
        for email_id in email_ids:
            row = await fetch_one(
                """
                SELECT e.id           AS email_id,
                       e.subject      AS subject,
                       e.body         AS body,
                       l.business_type AS business_type
                  FROM emails e
                  JOIN leads  l ON l.id = e.lead_id
                 WHERE e.id = $1
                """,
                email_id,
            )
            if not row:
                continue
            await execute(
                """
                INSERT INTO winning_examples
                    (email_id, business_type, subject, body, reply_received)
                SELECT $1, $2, $3, $4, TRUE
                WHERE NOT EXISTS (
                    SELECT 1 FROM winning_examples WHERE email_id = $1
                )
                """,
                row["email_id"],
                (row.get("business_type") or "unknown").strip() or "unknown",
                row.get("subject") or "",
                row.get("body") or "",
            )
            log.info(
                "[feedback] winning email stored for %r (email_id=%s)",
                row.get("business_type") or "unknown", row["email_id"],
            )
    except Exception as e:  # noqa: BLE001
        log.warning("[tracker] failed to store winning examples: %s", e)


async def _our_message_ids() -> list[str]:
    """The set of Message-IDs we care about — i.e. ones we've sent."""
    rows = await fetch_all(
        """
        SELECT message_id FROM emails
        WHERE status IN ('sent', 'opened')
          AND message_id IS NOT NULL
          AND sent_at >= NOW() - ($1 * INTERVAL '1 day')
        """,
        _LOOKBACK_DAYS,
    )
    return [row["message_id"] for row in rows if row.get("message_id")]


async def scan_once() -> int:
    """
    Do one full scan. Returns the number of emails marked replied.
    Returns 0 (and logs) if credentials are missing.
    """
    cfg = _imap_config()
    if not cfg:
        return 0

    our_ids = await _our_message_ids()
    if not our_ids:
        return 0  # nothing to look for

    client = aioimaplib.IMAP4_SSL(host=cfg["host"], port=cfg["port"], timeout=20)
    try:
        await client.wait_hello_from_server()
        await client.login(cfg["email"], cfg["password"])
        await client.select("INBOX")

        # Recent messages only (keeps this fast on large mailboxes).
        search_crit = f"(SINCE {_imap_since()} NOT DELETED)"
        code, data = await client.search(search_crit)
        if code != "OK" or not data:
            return 0
        ids = (data[0].decode() if isinstance(data[0], bytes) else str(data[0])).split()
        if not ids:
            return 0

        # Only fetch the headers we need.
        matched: list[str] = []
        for uid in ids[-200:]:  # last 200 recent messages is plenty
            code, raw = await client.fetch(
                uid, "(BODY.PEEK[HEADER.FIELDS (IN-REPLY-TO REFERENCES)])"
            )
            if code != "OK" or not raw:
                continue
            for chunk in raw:
                if not isinstance(chunk, (bytes, bytearray)):
                    continue
                refs = _extract_message_id_refs(bytes(chunk))
                matched.extend(our_ids_that_hit(our_ids, refs))

        return await _mark_replied(matched)
    finally:
        try:
            await client.logout()
        except Exception:  # noqa: BLE001
            pass


def our_ids_that_hit(our_ids: list[str], refs: set[str]) -> list[str]:
    """Return the subset of our_ids referenced by `refs`."""
    if not refs:
        return []
    our_set = set(our_ids)
    return [mid for mid in our_set if mid in refs]


def _imap_since() -> str:
    # IMAP SINCE wants dd-Mon-YYYY
    import datetime as dt
    d = dt.date.today() - dt.timedelta(days=_LOOKBACK_DAYS)
    return d.strftime("%d-%b-%Y")


# --------------------------------------------------------------------------- #
# Lifespan-managed background loop
# --------------------------------------------------------------------------- #
_task: Optional[asyncio.Task] = None


async def _loop() -> None:
    cfg = _imap_config()
    if not cfg:
        log.info("[tracker] IMAP credentials not configured — reply tracking disabled.")
        return

    log.info("[tracker] starting IMAP poller (every %ss)", POLL_INTERVAL_SEC)
    while True:
        try:
            n = await scan_once()
            if n:
                log.info("[tracker] marked %d email(s) replied", n)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[tracker] scan failed: %s", e)
        try:
            await asyncio.sleep(POLL_INTERVAL_SEC)
        except asyncio.CancelledError:
            raise


def start() -> None:
    """Start the background loop. Safe to call multiple times."""
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_loop(), name="imap-reply-tracker")


def stop() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
    _task = None

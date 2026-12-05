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
from workers import deliverability

log = logging.getLogger("eluinstnt.tracker")

POLL_INTERVAL_SEC = 60
_LOOKBACK_DAYS = 14  # only scan messages from the last N days
_MSGID_RE = re.compile(r"<[^>\s]+>")

# Bounce detection. A delivery-failure notice comes from the postmaster/mailer
# daemon; the dead address shows up as a DSN "Final-Recipient" line.
_BOUNCE_FROM = ("mailer-daemon", "postmaster", "mail delivery sub")
_BOUNCE_SUBJECT_RE = re.compile(
    r"(undeliverable|undelivered|delivery status notification|mail delivery "
    r"(failed|failure)|returned to sender|failure notice|delivery has failed)",
    re.I,
)
_FAILED_RECIPIENT_RE = re.compile(
    r"(?:Final-Recipient|Original-Recipient)\s*:\s*rfc822;\s*<?([^\s<>]+@[^\s<>]+?)>?\s",
    re.I,
)
_ADDR_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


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


# --------------------------------------------------------------------------- #
# Reply body extraction + sentiment/intent classification
# --------------------------------------------------------------------------- #
# The reply BODY is the fuel for the whole learning loop: it lets us tell a real
# "yes, interested" from "stop emailing me". Before this the body was discarded and
# every reply became a positive "winner" the writer imitated — including opt-outs.
_QUOTE_DIVIDER_RE = re.compile(
    r"(?im)^\s*(on .+wrote:|-{3,}\s*original message\s*-{3,}|from:\s.+|_{5,}|sent from my )"
)
_POS_KW = (
    "interested", "sounds good", "let's", "lets ", " yes", "yes,", "yes.", "sure",
    "happy to", "keen", "pricing", "quote", " call", "book a", "available", "tell me more",
    "how much", "when can", "makes sense", "let me know more", "would love",
)
_NEG_KW = (
    "unsubscribe", "stop emailing", "remove me", "not interested", "no thanks",
    "no thank you", "take me off", "leave me alone", "do not contact", "don't contact",
    "please stop", "stop contacting", "reported as spam",
)


def _strip_html(h: str) -> str:
    import html as _htmlmod
    h = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", h or "")
    h = re.sub(r"(?is)<br\s*/?>", "\n", h)
    h = re.sub(r"(?is)</p>", "\n\n", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return _htmlmod.unescape(re.sub(r"[ \t]+", " ", h)).strip()


def _strip_quoted(text: str) -> str:
    """Drop the quoted original (everything from 'On <date> ... wrote:' / '> ' lines
    down) so we classify only what THEY actually typed."""
    if not text:
        return ""
    out: list[str] = []
    for ln in text.splitlines():
        if _QUOTE_DIVIDER_RE.match(ln):
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append(ln)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return cleaned[:4000]


def _extract_reply_text(raw: bytes) -> str:
    """Best-effort plain-text of an inbound reply (prefers text/plain, falls back to
    stripped HTML), with the quoted trailer removed. Never raises."""
    try:
        msg = email.message_from_bytes(raw, policy=policy.default)
    except Exception:  # noqa: BLE001
        return ""
    plain, html_text = "", ""
    for part in msg.walk():
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001
            continue
        if part.get_content_type() == "text/plain" and not plain:
            plain = content
        elif part.get_content_type() == "text/html" and not html_text:
            html_text = content
    return _strip_quoted(plain or _strip_html(html_text))


def _addr_only(from_hdr: str) -> str:
    m = _ADDR_RE.search(from_hdr or "")
    return m.group(0).lower() if m else ""


def _keyword_sentiment(text: str) -> dict:
    """Deterministic fallback classifier — covers the reputation-critical cases when
    no LLM is reachable (opt-out MUST be caught even offline)."""
    t = (text or "").lower()
    if any(k in t for k in _NEG_KW):
        intent = "unsubscribe" if any(
            k in t for k in ("unsubscribe", "remove", "stop", "take me off", "do not contact", "don't contact")
        ) else "objection"
        return {"sentiment": "negative", "intent": intent, "summary": ""}
    if any(k in t for k in _POS_KW):
        return {"sentiment": "positive", "intent": "interested", "summary": ""}
    return {"sentiment": "neutral", "intent": "question", "summary": ""}


_CLASSIFY_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "sentiment": {"type": "string", "enum": ["positive", "neutral", "negative"]},
        "intent": {"type": "string", "enum": [
            "interested", "question", "objection", "referral", "not_now",
            "unsubscribe", "auto_reply", "out_of_office",
        ]},
        "summary": {"type": "string"},
    },
    "required": ["sentiment", "intent", "summary"],
    "additionalProperties": False,
}


async def classify_reply(text: str) -> dict:
    """Classify an inbound reply → {sentiment, intent, summary}. Uses the
    ``reply_classifier`` LLM task (point it at Claude Code in Settings for a $0
    Opus classifier); falls back to keywords when no LLM is reachable."""
    text = (text or "").strip()
    if not text:
        return {"sentiment": "neutral", "intent": "question", "summary": ""}
    try:
        from workers import llm_client
        data = await llm_client.generate_json(
            "reply_classifier",
            "Classify this reply to a cold outreach email. Return sentiment "
            "(positive/neutral/negative), intent (interested/question/objection/referral/"
            "not_now/unsubscribe/auto_reply/out_of_office), and a one-line summary.\n\n"
            "REPLY:\n\"\"\"" + text[:2000] + "\"\"\"",
            system=("You classify inbound replies to cold outreach. Be strict: "
                    "'stop/unsubscribe/remove me/not interested' is negative + unsubscribe; "
                    "a delivery bounce or vacation auto-responder is neutral + "
                    "auto_reply/out_of_office. Return only the JSON."),
            temperature=0.0, timeout=45.0, max_tokens=200, schema=_CLASSIFY_SCHEMA,
        )
        if data and data.get("sentiment"):
            return {
                "sentiment": data["sentiment"],
                "intent": data.get("intent") or "question",
                "summary": data.get("summary") or "",
            }
    except Exception as e:  # noqa: BLE001
        log.debug("[tracker] reply classify LLM failed: %s", e)
    return _keyword_sentiment(text)


async def _proof_metrics_setting() -> Optional[list]:
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key='proof_metrics'")
        v = row["value"] if row else None
        if isinstance(v, str):
            import json
            v = json.loads(v)
        return v if isinstance(v, list) else None
    except Exception:  # noqa: BLE001
        return None


async def _mark_replied(matched) -> int:
    """Flip matched sent emails to ``replied``, persist the captured reply + its
    classification, and drive the side effects: positive → store as a winner + draft
    a suggested response; negative/opt-out → suppress + stop the sequence.

    ``matched`` is {our_message_id: {reply_body, reply_from}} (new) or a plain
    iterable of message-ids (back-compat — treated as unreadable replies)."""
    if isinstance(matched, dict):
        items = {m: (info or {}) for m, info in matched.items() if m}
    else:
        items = {m: {} for m in matched if m}
    if not items:
        return 0

    flipped = 0
    cache: dict[str, dict] = {}
    for mid, info in items.items():
        reply_body = (info.get("reply_body") or "").strip()
        reply_from = (info.get("reply_from") or "").strip()
        if reply_body:
            cls = cache.get(reply_body) or await classify_reply(reply_body)
            cache[reply_body] = cls
        else:
            # Couldn't read the body — mark replied but stay neutral (don't guess a
            # winner or an opt-out from nothing).
            cls = {"sentiment": "neutral", "intent": "question", "summary": ""}
        rows = await fetch_all(
            """
            UPDATE emails
            SET status='replied', replied_at=NOW(),
                reply_body=$2, reply_from=$3, reply_intent=$4, reply_sentiment=$5
            WHERE message_id=$1 AND status <> 'replied'
            RETURNING id, lead_id, subject, body
            """,
            mid, reply_body or None, reply_from or None, cls["intent"], cls["sentiment"],
        )
        for r in rows:
            flipped += 1
            try:
                await _on_reply(r, cls, reply_body, reply_from)
            except Exception as e:  # noqa: BLE001
                log.warning("[tracker] reply side-effects failed for email %s: %s",
                            r.get("id"), e)
    return flipped


async def _on_reply(email_row: dict, cls: dict, reply_body: str, reply_from: str) -> None:
    """React to one classified reply: opt-out → suppress + stop; positive → winner +
    suggested reply; actionable → suggested reply."""
    sentiment = cls.get("sentiment")
    intent = cls.get("intent")
    lead_id = email_row.get("lead_id")

    # Negative / opt-out: STOP nudging them and suppress so they're never re-hit.
    if sentiment == "negative" or intent == "unsubscribe":
        if lead_id:
            try:
                from workers import sequences
                await sequences.stop_sequence(lead_id, reason="opted_out")
            except Exception as e:  # noqa: BLE001
                log.debug("[tracker] stop_sequence failed: %s", e)
        for addr in {_addr_only(reply_from)}:
            if addr:
                await deliverability.suppress(addr, reason="opt_out")
        if lead_id:
            lead = await fetch_one("SELECT email FROM leads WHERE id=$1", lead_id)
            if lead and lead.get("email"):
                await deliverability.suppress(lead["email"], reason="opt_out")
        log.info("[tracker] opt-out reply → suppressed + stopped sequence (lead=%s)", lead_id)
        return

    # Positive: this email earned a reply worth learning from.
    if sentiment == "positive":
        await _store_as_winners([email_row["id"]], sentiment="positive")

    # Draft a suggested response for genuinely actionable inbound (never for
    # auto-replies, OOO, or negatives).
    if intent in ("interested", "question", "referral") and reply_body:
        await _draft_and_store_reply(email_row, reply_body, intent)


async def _draft_and_store_reply(email_row: dict, reply_body: str, intent: str) -> None:
    """Pre-write a suggested response for the operator to review + one-click send."""
    try:
        lead = await fetch_one(
            "SELECT business_name, business_type FROM leads WHERE id=$1",
            email_row.get("lead_id"),
        )
        from workers import writer
        suggested = await writer.draft_reply(
            business_name=(lead or {}).get("business_name") or "there",
            business_type=(lead or {}).get("business_type"),
            our_subject=email_row.get("subject") or "",
            our_body=_as_text(email_row.get("body")),
            reply_text=reply_body,
            reply_intent=intent,
            proof_metrics=await _proof_metrics_setting(),
        )
        if suggested:
            await execute(
                "UPDATE emails SET suggested_reply=$2 WHERE id=$1",
                email_row["id"], suggested,
            )
            log.info("[tracker] drafted suggested reply for email_id=%s", email_row["id"])
    except Exception as e:  # noqa: BLE001
        log.warning("[tracker] draft suggested reply failed: %s", e)


def _as_text(body: Optional[str]) -> str:
    """Sent bodies can be rich-template HTML; the AI writer (reply drafts,
    winning few-shot examples) should only ever see plain text."""
    from workers import email_html
    body = body or ""
    return email_html.to_plaintext(email_html.sanitize(body)) if email_html.looks_like_html(body) else body


async def _store_as_winners(email_ids: list[int], sentiment: str = "positive") -> None:
    """Copy POSITIVE-reply emails into `winning_examples` (idempotent per email) so the
    writer learns from what actually works. Negatives are never stored (they used to
    poison the few-shot). ``reply_sentiment`` is stamped so get_recent_winners' filter
    is finally live."""
    if not email_ids or sentiment == "negative":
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
                    (email_id, business_type, subject, body, reply_received, reply_sentiment)
                SELECT $1, $2, $3, $4, TRUE, $5
                WHERE NOT EXISTS (
                    SELECT 1 FROM winning_examples WHERE email_id = $1
                )
                """,
                row["email_id"],
                (row.get("business_type") or "unknown").strip() or "unknown",
                row.get("subject") or "",
                _as_text(row.get("body")),
                sentiment,
            )
            log.info(
                "[feedback] winning email stored for %r (email_id=%s, %s)",
                row.get("business_type") or "unknown", row["email_id"], sentiment,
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

        # For each recent inbound: read the threading headers + From, and if it
        # references one of OUR sends, pull the reply body once so we can classify it.
        matched: dict[str, dict] = {}
        for uid in ids[-200:]:  # last 200 recent messages is plenty
            code, raw = await client.fetch(
                uid, "(BODY.PEEK[HEADER.FIELDS (IN-REPLY-TO REFERENCES FROM)])"
            )
            if code != "OK" or not raw:
                continue
            header_bytes = b"".join(c for c in raw if isinstance(c, (bytes, bytearray)))
            refs = _extract_message_id_refs(header_bytes)
            hits = our_ids_that_hit(our_ids, refs)
            if not hits:
                continue
            try:
                hmsg = email.message_from_bytes(header_bytes, policy=policy.default)
                reply_from = str(hmsg.get("From") or "").strip()
            except Exception:  # noqa: BLE001
                reply_from = ""
            reply_body = ""
            try:
                bcode, bdata = await client.fetch(uid, "(BODY.PEEK[])")
                if bcode == "OK" and bdata:
                    reply_body = _extract_reply_text(
                        b"".join(c for c in bdata if isinstance(c, (bytes, bytearray)))
                    )
            except Exception:  # noqa: BLE001
                reply_body = ""
            for mid in hits:
                # Keep the first reply we see for a given sent email.
                matched.setdefault(mid, {"reply_body": reply_body, "reply_from": reply_from})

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
# Bounce detection → suppression
# --------------------------------------------------------------------------- #
def _looks_like_bounce(from_hdr: str, subject: str) -> bool:
    f = (from_hdr or "").lower()
    if any(tok in f for tok in _BOUNCE_FROM):
        return True
    return bool(_BOUNCE_SUBJECT_RE.search(subject or ""))


def _extract_failed_recipients(raw: str) -> set[str]:
    """Pull dead addresses out of a DSN body (best-effort)."""
    hits = set(m.lower() for m in _FAILED_RECIPIENT_RE.findall(raw or ""))
    if hits:
        return hits
    # Fallback: addresses appearing near a 5xx failure code.
    out: set[str] = set()
    for m in re.finditer(r"(5\d\d[^\n]{0,80})", raw or ""):
        for addr in _ADDR_RE.findall(m.group(1)):
            out.add(addr.lower())
    return out


async def _handle_bounced_address(addr: str) -> bool:
    """Mark our latest send to this address as bounced + suppress it.

    Only acts on addresses that match a lead we've emailed, so an unrelated
    bounce in the inbox never pollutes the suppression list.
    """
    addr = (addr or "").strip().lower()
    if not addr or "@" not in addr:
        return False
    lead = await fetch_one("SELECT 1 FROM leads WHERE lower(email)=$1 LIMIT 1", addr)
    if not lead:
        return False
    await execute(
        """
        UPDATE emails SET status='bounced'
        WHERE id = (
            SELECT e.id FROM emails e
            JOIN leads l ON l.id = e.lead_id
            WHERE lower(l.email) = $1 AND e.status IN ('sent','opened')
            ORDER BY e.sent_at DESC NULLS LAST, e.id DESC
            LIMIT 1
        )
        """,
        addr,
    )
    await deliverability.suppress(addr, reason="bounce")
    return True


async def scan_bounces_once() -> int:
    """Scan recent inbox messages for delivery failures. Returns # suppressed."""
    cfg = _imap_config()
    if not cfg:
        return 0
    client = aioimaplib.IMAP4_SSL(host=cfg["host"], port=cfg["port"], timeout=20)
    suppressed = 0
    try:
        await client.wait_hello_from_server()
        await client.login(cfg["email"], cfg["password"])
        await client.select("INBOX")
        code, data = await client.search(f"(SINCE {_imap_since()} NOT DELETED)")
        if code != "OK" or not data:
            return 0
        ids = (data[0].decode() if isinstance(data[0], bytes) else str(data[0])).split()
        seen: set[str] = set()
        for uid in ids[-150:]:
            code, raw = await client.fetch(
                uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])"
            )
            if code != "OK" or not raw:
                continue
            hdr = b"".join(c for c in raw if isinstance(c, (bytes, bytearray)))
            try:
                msg = email.message_from_bytes(hdr, policy=policy.default)
                from_hdr = str(msg.get("From") or "")
                subject = str(msg.get("Subject") or "")
            except Exception:  # noqa: BLE001
                continue
            if not _looks_like_bounce(from_hdr, subject):
                continue
            # Confirmed-looking bounce → pull the body and extract addresses.
            code, body = await client.fetch(uid, "(BODY.PEEK[])")
            if code != "OK" or not body:
                continue
            text = b"".join(c for c in body if isinstance(c, (bytes, bytearray))).decode(
                "utf-8", errors="ignore"
            )
            for addr in _extract_failed_recipients(text):
                if addr in seen:
                    continue
                seen.add(addr)
                if await _handle_bounced_address(addr):
                    suppressed += 1
        return suppressed
    except Exception as e:  # noqa: BLE001
        log.debug("[tracker] bounce scan failed: %s", e)
        return suppressed
    finally:
        try:
            await client.logout()
        except Exception:  # noqa: BLE001
            pass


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
        # Bounce sweep — mark dead addresses bounced + suppress them so we
        # stop emailing them (protects sender reputation).
        try:
            b = await scan_bounces_once()
            if b:
                log.info("[tracker] suppressed %d bounced address(es)", b)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[tracker] bounce scan failed: %s", e)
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

"""
EluInstnt — Mailer worker
==========================
Standalone email functionality for the Mailer screen:

* **Connection check** — verifies SMTP login works AND IMAP login works,
  with separate green/red flags for each so the UI can tell the user
  exactly which one is broken.
* **Unread inbox** — reads the IMAP INBOX folder for unread messages,
  returning them as a flat list (no threading) sorted newest-first.
  Handles 100s of messages without blocking by capping at the most
  recent N envelopes — full bodies are fetched lazily by ID.
* **Send manual email** — sends a one-off email through the same SMTP
  config the cold-outreach pipeline uses, but without the tracking
  pixel (this is for personal correspondence, not outreach). Supports
  attachments and an auto-appended signature.

SSL handling
------------
We auto-detect implicit SSL (port 465) vs STARTTLS (port 587) so the
mailer works whether the user is on Hostinger, Gmail, or any other
provider. The detection is cfg-aware (uses ``use_ssl`` if present) and
falls back to port-number convention. Override via ``SMTP_USE_SSL`` env.

Public surface
--------------
``check_connection() -> ConnectionStatus``
``list_inbox(limit=50, unread_only=False) -> list[InboxMessage]``
``list_sent(limit=50) -> list[InboxMessage]``
``get_message(uid) -> Optional[InboxMessage]``  # full body; marks inbox mail read
``send_manual_email(to, subject, body, *, from_name, attachments,
                    signature) -> ManualSendResult``
``get_signature() -> str``
``set_signature(text) -> None``
"""

from __future__ import annotations

import asyncio
import email as stdlib_email
import html
import imaplib
import logging
import mimetypes
import os
import re
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, parseaddr, parsedate_to_datetime
from typing import Optional

import aiosmtplib

import config
from db.connection import execute, fetch_one
from workers import email_accounts
from workers.sender import (
    SenderNotConfigured,
    _cfg as _smtp_cfg,
)
from workers.tracker import _imap_config

log = logging.getLogger("eluinstnt.mailer")


# Settings table key for the user's saved signature. We keep a single
# row rather than per-channel rows because most users want one signature
# everywhere; the cold-outreach pipeline ignores this and uses
# ``config.email_signature()`` for backwards compatibility.
_SIGNATURE_SETTING_KEY = "mailer_signature"

# Hard cap to keep the SMTP server happy and the UI snappy. Hostinger,
# Gmail, and Office 365 all reject messages over ~25MB; we cap below
# that to leave headroom for MIME encoding overhead (~33% expansion
# from base64).
_MAX_TOTAL_ATTACHMENT_BYTES = 15 * 1024 * 1024
_MAX_ATTACHMENT_COUNT = 10


# --------------------------------------------------------------------------- #
# SSL mode detection — works with old AND new sender.py
# --------------------------------------------------------------------------- #
def _resolve_use_ssl(cfg: dict) -> bool:
    """Decide whether to use implicit SSL or STARTTLS for an SMTP connection.

    Resolution order (first hit wins):

      1. ``SMTP_USE_SSL`` environment variable. Set this when you
         absolutely need to override the auto-detection.
      2. The ``use_ssl`` key on the cfg dict, if present (the new
         multi-provider ``sender._cfg`` returns this).
      3. Auto-detect from port number: 465 → True, anything else → False.

    Why not just trust ``cfg['use_ssl']``? Because the original
    ``sender._cfg`` (Gmail-only) doesn't include that key, and the older
    cold-outreach setups out there are still using it. Reading that key
    unconditionally would crash with ``KeyError`` on those installs.
    """
    raw = os.getenv("SMTP_USE_SSL", "").strip().lower()
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False

    if "use_ssl" in cfg:
        return bool(cfg["use_ssl"])

    return cfg.get("port") == 465


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class ConnectionStatus:
    """Per-protocol connection health."""
    smtp_ok: bool
    smtp_error: Optional[str] = None
    imap_ok: bool = False
    imap_error: Optional[str] = None
    smtp_email: Optional[str] = None
    smtp_host: Optional[str] = None
    imap_host: Optional[str] = None

    @property
    def fully_connected(self) -> bool:
        return self.smtp_ok and self.imap_ok

    def to_dict(self) -> dict:
        return {
            "smtp_ok": self.smtp_ok,
            "smtp_error": self.smtp_error,
            "imap_ok": self.imap_ok,
            "imap_error": self.imap_error,
            "smtp_email": self.smtp_email,
            "smtp_host": self.smtp_host,
            "imap_host": self.imap_host,
            "fully_connected": self.fully_connected,
        }


@dataclass(slots=True)
class InboxMessage:
    uid: str
    from_name: str
    from_email: str
    subject: str
    date: Optional[datetime]
    preview: str
    unread: bool
    body: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "from_name": self.from_name,
            "from_email": self.from_email,
            "subject": self.subject,
            "date": self.date.isoformat() if self.date else None,
            "preview": self.preview,
            "unread": self.unread,
            "body": self.body,
        }


@dataclass(slots=True)
class ManualSendResult:
    ok: bool
    message_id: Optional[str] = None
    error: Optional[str] = None
    attached_count: int = 0
    attached_bytes: int = 0


@dataclass(slots=True)
class Attachment:
    """One MIME attachment to be added to a manual email.

    ``content`` is raw bytes (not base64) — the email library handles
    encoding. ``content_type`` defaults to ``application/octet-stream``
    when we can't sniff it from the filename.
    """
    filename: str
    content: bytes
    content_type: Optional[str] = None


# --------------------------------------------------------------------------- #
# Connection check
# --------------------------------------------------------------------------- #
async def _check_smtp(cfg: Optional[dict] = None) -> tuple[bool, Optional[str], Optional[str], Optional[str]]:
    if cfg is None:
        try:
            cfg = _smtp_cfg()
        except SenderNotConfigured as e:
            return False, str(e), None, None

    use_ssl = _resolve_use_ssl(cfg)
    client = aiosmtplib.SMTP(
        hostname=cfg["host"],
        port=cfg["port"],
        use_tls=use_ssl,
        start_tls=not use_ssl,
        timeout=10.0,
    )
    try:
        await client.connect()
        await client.login(cfg["email"], cfg["password"])
        await client.quit()
        return True, None, cfg["email"], cfg["host"]
    except Exception as e:  # noqa: BLE001
        log.warning("[mailer] SMTP check failed: %s", e)
        try:
            await client.quit()
        except Exception:  # noqa: BLE001
            pass
        return False, _short_err(e), cfg["email"], cfg["host"]


def _short_err(e: Exception) -> str:
    msg = str(e)
    for prefix in ("Connection lost: ", "SMTP error: ", "IMAP error: "):
        if msg.startswith(prefix):
            msg = msg[len(prefix):]
    return msg[:200]


def _check_imap_sync(cfg: Optional[dict] = None) -> tuple[bool, Optional[str], Optional[str]]:
    if cfg is None:
        cfg = _imap_config()
    if not cfg:
        return False, "IMAP credentials not configured", None
    try:
        ctx = ssl.create_default_context()
        client = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=ctx, timeout=10)
        client.login(cfg["email"], cfg["password"])
        client.logout()
        return True, None, cfg["host"]
    except Exception as e:  # noqa: BLE001
        log.warning("[mailer] IMAP check failed: %s", e)
        return False, _short_err(e), cfg["host"]


async def check_connection_cfg(
    smtp_cfg: Optional[dict], imap_cfg: Optional[dict]
) -> ConnectionStatus:
    """Run SMTP + IMAP login checks against already-resolved config dicts.

    Shared by ``check_connection`` (resolves cfgs from an account id) and the
    "test before saving" flow (builds cfgs straight from the add-account form),
    so a brand-new account is verified the exact same way a saved one is.
    """
    smtp_task = asyncio.create_task(_check_smtp(smtp_cfg))
    imap_task = asyncio.to_thread(_check_imap_sync, imap_cfg)
    smtp_ok, smtp_err, smtp_email, smtp_host = await smtp_task
    imap_ok, imap_err, imap_host = await imap_task
    return ConnectionStatus(
        smtp_ok=smtp_ok, smtp_error=smtp_err,
        imap_ok=imap_ok, imap_error=imap_err,
        smtp_email=smtp_email, smtp_host=smtp_host, imap_host=imap_host,
    )


async def check_connection(account_id: Optional[int] = None) -> ConnectionStatus:
    """Check SMTP+IMAP health for one account. ``account_id`` 0/None = .env Default."""
    try:
        smtp_cfg = await email_accounts.resolve_smtp_cfg(account_id)
    except SenderNotConfigured:
        smtp_cfg = None       # _check_smtp re-reports the "not configured" error
    except ValueError as e:   # unknown DB account id
        return ConnectionStatus(
            smtp_ok=False, smtp_error=str(e),
            imap_ok=False, imap_error=str(e),
        )
    try:
        imap_cfg = await email_accounts.resolve_imap_cfg(account_id)
    except ValueError:
        imap_cfg = None

    return await check_connection_cfg(smtp_cfg, imap_cfg)


# --------------------------------------------------------------------------- #
# Inbox listing
# --------------------------------------------------------------------------- #
def _decode_header_value(raw: Optional[str]) -> str:
    if not raw:
        return ""
    try:
        from email.header import decode_header
        parts = decode_header(raw)
        out: list[str] = []
        for chunk, charset in parts:
            if isinstance(chunk, bytes):
                out.append(chunk.decode(charset or "utf-8", errors="replace"))
            else:
                out.append(chunk)
        return "".join(out).strip()
    except Exception:  # noqa: BLE001
        return raw.strip()


# HTML-only mail: <head>/<style>/<script> contents and comments are dropped
# whole (their CSS used to leak into previews as "#outlook a { padding:0 }"),
# and block ends become line breaks so the reader keeps the paragraphs.
_HTML_DROP_RE = re.compile(r"<(head|style|script|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_HTML_BREAK_RE = re.compile(r"<br\s*/?>|</(?:p|div|tr|li|h[1-6]|table|blockquote)\s*>", re.I)
# Zero-width / invisible padding that marketing mail stuffs into previews.
_INVISIBLE_RE = re.compile(r"[​-‏͏⁠﻿­]")


def _html_to_text(html_body: str) -> str:
    text = _HTML_DROP_RE.sub(" ", html_body)
    text = _HTML_BREAK_RE.sub("\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(text)


def _extract_text_body(msg: EmailMessage, max_len: int = 200) -> str:
    """Plain-text body (HTML converted when there's no text part).

    ``max_len`` > 0 gives a one-line preview of at most that length; 0 gives
    the full body with its line breaks kept for the reading pane.
    """
    plain: Optional[str] = None
    html_body: Optional[str] = None
    for part in msg.walk():
        ctype = part.get_content_type()
        cd = part.get("Content-Disposition", "")
        if "attachment" in (cd or "").lower():
            continue
        if ctype == "text/plain" and plain is None:
            try:
                plain = part.get_content()
            except Exception:  # noqa: BLE001
                pass
        elif ctype == "text/html" and html_body is None:
            try:
                html_body = part.get_content()
            except Exception:  # noqa: BLE001
                pass

    body = plain or (_html_to_text(html_body) if html_body else "")
    body = _INVISIBLE_RE.sub("", body)
    if max_len:
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) > max_len:
            body = body[: max_len - 1] + "…"
        return body
    # Full body: tidy each line, keep paragraphs (at most one blank line).
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in body.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _full_text_body(msg: EmailMessage) -> str:
    return _extract_text_body(msg, max_len=0)


# Common Sent-folder names, tried in order when the server doesn't advertise
# the RFC 6154 ``\Sent`` special-use flag via LIST.
_SENT_FALLBACKS = (
    "[Gmail]/Sent Mail", "[Google Mail]/Sent Mail",
    "Sent", "Sent Items", "Sent Messages", "INBOX.Sent",
)


def _quote_mailbox(name: str) -> str:
    """Quote a mailbox name for SELECT — Gmail folders contain spaces."""
    return '"' + name.replace('"', '\\"') + '"'


def _parse_date(parsed) -> Optional[datetime]:
    if not parsed.get("Date"):
        return None
    try:
        d = parsedate_to_datetime(parsed["Date"])
        if d is None:
            return None
        # A "-0000" zone ("unknown", RFC 5322) parses as a naive datetime;
        # treat it as UTC so sorting never mixes naive and aware values.
        if d.tzinfo is None:
            return d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


# Previews only need the headers and the start of the body. Fetching the
# first 32KB of each message as ONE literal gives exactly one FETCH part per
# message and keeps a 50-message listing light (attachments aren't pulled).
_PREVIEW_FETCH_ITEMS = "(BODY.PEEK[]<0.32768>)"


def _fetch_parts(data) -> list[tuple[str, bytes]]:
    """``(uid, literal)`` for each message in an imaplib UID FETCH response.

    imaplib returns each message as a ``(prefix, literal)`` tuple followed by
    a closing bytes chunk; depending on the server, ``UID n`` sits in either.
    """
    parts: list[tuple[str, bytes]] = []
    for i, item in enumerate(data or []):
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        if not isinstance(item[1], (bytes, bytearray)):
            continue
        m = re.search(rb"UID (\d+)", item[0] or b"")
        if not m and i + 1 < len(data) and isinstance(data[i + 1], (bytes, bytearray)):
            m = re.search(rb"UID (\d+)", data[i + 1])
        parts.append((m.group(1).decode() if m else "", bytes(item[1])))
    return parts


def _summary_from_message(
    uid_str: str, body_bytes: bytes, address_header: str, *, unread: bool
) -> Optional[InboxMessage]:
    """Build a message preview from one fetched message.

    ``address_header`` is the header whose address becomes the row's person:
    "From" for the inbox, "To" for Sent (Gmail shows the recipient on sent
    mail). Returns None for messages that can't be parsed.
    """
    try:
        parsed = stdlib_email.message_from_bytes(body_bytes, policy=policy.default)
    except Exception:  # noqa: BLE001
        return None
    addr_name, addr_email = parseaddr(parsed.get(address_header, ""))
    return InboxMessage(
        uid=uid_str,
        from_name=_decode_header_value(addr_name) or addr_email,
        from_email=addr_email,
        subject=_decode_header_value(parsed.get("Subject", "")) or "(no subject)",
        date=_parse_date(parsed),
        preview=_extract_text_body(parsed, max_len=200),
        unread=unread,
    )


def _find_sent_mailbox(client) -> Optional[str]:
    """Locate the account's Sent folder, provider-agnostically.

    Prefers the RFC 6154 ``\\Sent`` special-use flag advertised in LIST,
    then falls back to common folder names (verified by selecting each).
    """
    try:
        typ, data = client.list()
        if typ == "OK":
            for raw in data or []:
                line = (
                    raw.decode(errors="replace")
                    if isinstance(raw, (bytes, bytearray))
                    else str(raw)
                )
                if "\\Sent" in line:
                    mm = re.search(r'\([^)]*\)\s+(?:"[^"]*"|NIL)\s+(.+)$', line.strip())
                    if mm:
                        name = mm.group(1).strip()
                        if name.startswith('"') and name.endswith('"'):
                            name = name[1:-1]
                        if name:
                            return name
    except Exception:  # noqa: BLE001
        pass
    for cand in _SENT_FALLBACKS:
        try:
            typ, _ = client.select(_quote_mailbox(cand), readonly=True)
            if typ == "OK":
                return cand
        except Exception:  # noqa: BLE001
            continue
    return None


def _list_messages_sync(
    limit: int, cfg: Optional[dict], *, folder: str, unread_only: bool = False,
) -> list[InboxMessage]:
    """List previews from INBOX or the Sent folder, newest first.

    ``folder`` is "inbox" or "sent". The inbox lists recent mail read or not
    (each row's ``unread`` comes from the server's \\Seen flag) unless
    ``unread_only``. It used to list UNSEEN only, so anything already read —
    here or in Gmail — vanished and a busy mailbox showed as empty. One code
    path for both folders so the fetch/parse stays identical.
    """
    if cfg is None:
        cfg = _imap_config()
    if not cfg:
        return []
    is_sent = folder == "sent"
    address_header = "To" if is_sent else "From"
    msgs: list[InboxMessage] = []
    try:
        ctx = ssl.create_default_context()
        client = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=ctx, timeout=15)
        client.login(cfg["email"], cfg["password"])
        try:
            if is_sent:
                mailbox = _find_sent_mailbox(client)
                if not mailbox:
                    log.warning("[mailer] no Sent folder found for %s", cfg["email"])
                    return []
                client.select(_quote_mailbox(mailbox), readonly=True)
                criteria = "ALL"
            else:
                client.select("INBOX", readonly=True)
                criteria = "UNSEEN" if unread_only else "ALL"
            status, data = client.uid("SEARCH", None, criteria)
            if status != "OK":
                return []
            uids = (data[0] or b"").split()
            unseen: set[str] = set()
            if not is_sent:
                if unread_only:
                    unseen = {u.decode() for u in uids}
                else:
                    st, ud = client.uid("SEARCH", None, "UNSEEN")
                    if st == "OK":
                        unseen = {u.decode() for u in (ud[0] or b"").split()}
            uids = list(reversed(uids))[:limit]
            if not uids:
                return []
            uid_set = b",".join(uids)
            status, data = client.uid("FETCH", uid_set, _PREVIEW_FETCH_ITEMS)
            if status != "OK":
                return []
            for uid_str, body_bytes in _fetch_parts(data):
                if not uid_str:
                    continue  # a row that can't be opened is no use
                summary = _summary_from_message(
                    uid_str, body_bytes, address_header, unread=uid_str in unseen
                )
                if summary:
                    msgs.append(summary)
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        log.warning("[mailer] list_messages(%s) failed: %s", folder, e)
        return []
    msgs.sort(
        key=lambda m: m.date or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return msgs


async def list_inbox(
    limit: int = 50, account_id: Optional[int] = None, *, unread_only: bool = False,
) -> list[InboxMessage]:
    """Recent INBOX messages (read and unread), or only unread ones."""
    try:
        cfg = await email_accounts.resolve_imap_cfg(account_id)
    except ValueError:
        cfg = None
    return await asyncio.to_thread(
        _list_messages_sync, max(1, min(limit, 200)), cfg,
        folder="inbox", unread_only=unread_only,
    )



async def list_sent(limit: int = 50, account_id: Optional[int] = None) -> list[InboxMessage]:
    """List recently sent messages from the account's Sent folder (Gmail-style)."""
    try:
        cfg = await email_accounts.resolve_imap_cfg(account_id)
    except ValueError:
        cfg = None
    return await asyncio.to_thread(
        _list_messages_sync, max(1, min(limit, 200)), cfg, folder="sent"
    )


def _get_message_sync(
    uid: str, cfg: Optional[dict] = None, *, folder: str = "inbox"
) -> Optional[InboxMessage]:
    if cfg is None:
        cfg = _imap_config()
    if not cfg:
        return None
    is_sent = folder == "sent"
    address_header = "To" if is_sent else "From"
    try:
        ctx = ssl.create_default_context()
        client = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=ctx, timeout=15)
        client.login(cfg["email"], cfg["password"])
        try:
            if is_sent:
                mailbox = _find_sent_mailbox(client)
                if not mailbox:
                    return None
                client.select(_quote_mailbox(mailbox), readonly=True)
            else:
                # Read-write: opening a message marks it read, like any mail app.
                client.select("INBOX")
            status, data = client.uid("FETCH", uid.encode(), "(BODY.PEEK[])")
            if status != "OK" or not data or not data[0]:
                return None
            body_bytes = data[0][1]
            if not isinstance(body_bytes, (bytes, bytearray)):
                return None
            if not is_sent:
                try:
                    client.uid("STORE", uid.encode(), "+FLAGS", "(\\Seen)")
                except Exception as e:  # noqa: BLE001 — reading still works
                    log.info("[mailer] could not mark %s read: %s", uid, e)
            parsed = stdlib_email.message_from_bytes(body_bytes, policy=policy.default)
            addr_name, addr_email = parseaddr(parsed.get(address_header, ""))
            full_body = _full_text_body(parsed)
            return InboxMessage(
                uid=uid,
                from_name=_decode_header_value(addr_name) or addr_email,
                from_email=addr_email,
                subject=_decode_header_value(parsed.get("Subject", "")) or "(no subject)",
                date=_parse_date(parsed),
                preview=(full_body[:200] + "…") if len(full_body) > 200 else full_body,
                unread=False,
                body=full_body,
            )
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        log.warning("[mailer] get_message %s failed: %s", uid, e)
        return None


async def get_message(
    uid: str, account_id: Optional[int] = None, folder: str = "inbox"
) -> Optional[InboxMessage]:
    try:
        cfg = await email_accounts.resolve_imap_cfg(account_id)
    except ValueError:
        cfg = None
    return await asyncio.to_thread(_get_message_sync, uid, cfg, folder=folder)


# --------------------------------------------------------------------------- #
# Signature persistence
# --------------------------------------------------------------------------- #
async def get_signature() -> str:
    """Return the user's saved signature text, or the default config one.

    Falls back to ``config.email_signature()`` (the same signature the
    cold-outreach pipeline uses) when the user hasn't customised one
    via the Mailer. That way every email — manual or pipeline — speaks
    in the same voice by default, and the user only has to override
    if they specifically want a different signature for manual sends.
    """
    try:
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1",
            _SIGNATURE_SETTING_KEY,
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[mailer] signature lookup failed: %s", e)
        row = None

    if row and row.get("value") is not None:
        val = row["value"]
        # JSONB stores anything; we only accept strings here. Bool/int/list
        # would be a misuse from another tool — fall back to default.
        if isinstance(val, str) and val.strip():
            return val

    return config.email_signature()


async def set_signature(text: str) -> None:
    """Persist a custom signature. Pass empty string to clear (revert to default).

    Stored in the same ``settings`` table as everything else; the existing
    ``PUT /api/settings/{key}`` endpoint also writes to this row, so the
    settings UI can edit it directly without needing a dedicated endpoint.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        # Clearing → delete the row entirely so ``get_signature`` falls
        # back to the config default. Storing an empty string would leave
        # us in a weird middle state where the row exists but is blank.
        await execute(
            "DELETE FROM settings WHERE key = $1",
            _SIGNATURE_SETTING_KEY,
        )
        return

    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        _SIGNATURE_SETTING_KEY, cleaned,
    )


# --------------------------------------------------------------------------- #
# Manual send (now with attachments + signature)
# --------------------------------------------------------------------------- #
def _guess_content_type(filename: str, fallback: Optional[str] = None) -> tuple[str, str]:
    """Return ``(maintype, subtype)`` for an attachment filename.

    Uses the stdlib ``mimetypes`` module's guess. ``application/octet-stream``
    is the safe fallback for anything we can't identify — most mail clients
    will still let the recipient download it, they just won't preview it.
    """
    if fallback and "/" in fallback:
        main, _, sub = fallback.partition("/")
        if main and sub:
            return main, sub

    guessed, _enc = mimetypes.guess_type(filename or "")
    if guessed and "/" in guessed:
        main, _, sub = guessed.partition("/")
        return main, sub
    return "application", "octet-stream"


def _attach_files(msg: EmailMessage, attachments: list[Attachment]) -> tuple[int, int]:
    """Add attachments to ``msg``. Returns ``(count, total_bytes)``.

    Caller is responsible for size validation BEFORE building the message
    (we do that check at the API layer so the user gets a clean error
    instead of an SMTP-level rejection mid-send).
    """
    count = 0
    total = 0
    for att in attachments:
        if not att.content:
            continue
        maintype, subtype = _guess_content_type(att.filename, att.content_type)
        msg.add_attachment(
            att.content,
            maintype=maintype,
            subtype=subtype,
            filename=att.filename or "attachment.bin",
        )
        count += 1
        total += len(att.content)
    return count, total


def _validate_attachments(attachments: list[Attachment]) -> Optional[str]:
    """Return an error string if attachments violate caps; None if OK."""
    if not attachments:
        return None
    if len(attachments) > _MAX_ATTACHMENT_COUNT:
        return (
            f"Too many attachments ({len(attachments)}). "
            f"Max is {_MAX_ATTACHMENT_COUNT}."
        )
    total = sum(len(a.content or b"") for a in attachments)
    if total > _MAX_TOTAL_ATTACHMENT_BYTES:
        mb = total / (1024 * 1024)
        cap_mb = _MAX_TOTAL_ATTACHMENT_BYTES / (1024 * 1024)
        return f"Attachments total {mb:.1f}MB; max is {cap_mb:.0f}MB."
    return None


def _apply_signature(body: str, signature: Optional[str]) -> str:
    """Append the signature to the body with sane spacing.

    If the user already typed something that looks like a sign-off
    (line starts with ``—``, ``--``, ``Best,``, ``Thanks,``) we don't
    add ours on top — that would produce two signatures and look spammy.
    Detection is intentionally simple: we just check the last few
    non-empty lines of the body for a matching prefix.
    """
    if not signature:
        return body

    body_clean = (body or "").rstrip()

    # Look at the last ~5 non-empty lines for a sign-off marker.
    tail_lines = [
        line.strip()
        for line in body_clean.splitlines()[-6:]
        if line.strip()
    ]
    signoff_starts = ("—", "--", "best,", "thanks,", "cheers,", "regards,",
                      "warmly,", "sincerely,")
    for line in tail_lines:
        if line.lower().startswith(signoff_starts):
            # User has their own signoff already — leave it alone.
            return body_clean

    # Two newlines between body and signature so it visually separates.
    return f"{body_clean}\n\n{signature.rstrip()}"


async def send_manual_email(
    *,
    to: str,
    subject: str,
    body: str,
    from_name: Optional[str] = None,
    attachments: Optional[list[Attachment]] = None,
    signature: Optional[str] = None,
    use_signature: bool = True,
    account_id: Optional[int] = None,
) -> ManualSendResult:
    """Send a one-off email through the configured SMTP server.

    Args:
        to: Single recipient address.
        subject: Subject line (must be non-empty).
        body: Plain-text body. The signature will be appended unless
            ``use_signature=False`` or the body already contains a sign-off.
        from_name: Display name shown in the From header.
        attachments: Optional list of files to attach. Total size ≤ 15MB.
        signature: Override the saved/default signature for this send.
            Pass None (default) to use the saved one. Pass "" to send
            without any signature regardless of ``use_signature``.
        use_signature: If False, never append a signature even if one
            exists. Useful for testing or for one-off "no sig please"
            sends without losing the saved sig.

    Differences from ``sender.send_one``:
      * No tracking pixel injected.
      * Not logged in the ``emails`` table (it's not cold outreach).
      * Returns a clean ``ManualSendResult`` with a UI-friendly error
        rather than raising.

    Never raises — UI calls this from a button click and shouldn't
    have to wrap it in error handling.
    """
    if not to or "@" not in to:
        return ManualSendResult(ok=False, error="Recipient email looks invalid.")
    if not subject.strip():
        return ManualSendResult(ok=False, error="Subject is required.")
    if not body.strip():
        return ManualSendResult(ok=False, error="Body is required.")

    attachments = attachments or []
    err = _validate_attachments(attachments)
    if err:
        return ManualSendResult(ok=False, error=err)

    try:
        cfg = await email_accounts.resolve_smtp_cfg(account_id)
    except SenderNotConfigured as e:
        return ManualSendResult(ok=False, error=str(e))
    except ValueError as e:   # unknown DB account id
        return ManualSendResult(ok=False, error=str(e))

    use_ssl = _resolve_use_ssl(cfg)

    # Determine which signature to apply, if any. The override semantics
    # let the UI offer a per-send "Include signature" checkbox.
    final_signature: Optional[str] = None
    if use_signature:
        if signature is not None:
            # Caller explicitly passed a signature (could be empty string
            # to mean "no sig for this one send"). Use exactly what they gave.
            final_signature = signature.strip() or None
        else:
            final_signature = (await get_signature()).strip() or None

    final_body = _apply_signature(body, final_signature)

    domain = cfg["email"].split("@", 1)[-1] or "eluinstnt.local"
    message_id = f"<{uuid.uuid4()}@{domain}>"
    from_header = f"{from_name} <{cfg['email']}>" if from_name else cfg["email"]

    msg = EmailMessage()
    msg["From"] = from_header
    msg["To"] = to
    msg["Subject"] = subject
    msg["Reply-To"] = cfg["email"]
    msg["Message-ID"] = message_id
    msg["Date"] = formatdate(localtime=True)  # required by RFC 5322; spam filters check it
    msg.set_content(final_body)

    attached_count, attached_bytes = _attach_files(msg, attachments)

    try:
        if use_ssl:
            await aiosmtplib.send(
                msg,
                hostname=cfg["host"], port=cfg["port"],
                use_tls=True, start_tls=False,
                username=cfg["email"], password=cfg["password"],
                timeout=60.0,         # bumped from 30s — uploads with attachments
            )
        else:
            await aiosmtplib.send(
                msg,
                hostname=cfg["host"], port=cfg["port"],
                start_tls=True,
                username=cfg["email"], password=cfg["password"],
                timeout=60.0,
            )
    except Exception as e:  # noqa: BLE001
        log.warning("[mailer] manual send failed: %s", e)
        return ManualSendResult(ok=False, error=_short_err(e))

    log.info(
        "[mailer] manual email sent to %s (mid=%s, attached=%d, %d bytes)",
        to, message_id, attached_count, attached_bytes,
    )
    return ManualSendResult(
        ok=True, message_id=message_id,
        attached_count=attached_count, attached_bytes=attached_bytes,
    )
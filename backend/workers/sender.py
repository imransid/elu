"""
EluInstnt — SMTP sender (Gmail)
=================================
Stage 5 of the pipeline. Sends email drafts via Gmail SMTP using
aiosmtplib. Injects a 1×1 tracking pixel into the HTML body so the
/t/{pixel_id}.gif endpoint can mark opens.

Env required for real sending:
    GMAIL_EMAIL
    GMAIL_APP_PASSWORD          (Google App Password, NOT your real password)
    GMAIL_SMTP_HOST             (default smtp.gmail.com)
    GMAIL_SMTP_PORT             (default 587, STARTTLS)
    TEST_EMAIL                  (where test sends go)
    PUBLIC_TRACKING_BASE_URL    (where the pixel is served; default http://127.0.0.1:8000)

Without those, send functions raise a clean ``SenderNotConfigured`` that the
API layer translates into a 400 with a friendly message (no stack trace).
"""

from __future__ import annotations

import html
import logging
import os
import secrets
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate
from typing import Optional
from urllib.parse import urlparse

import aiosmtplib

from workers import email_html

log = logging.getLogger("eluinstnt.sender")


class SenderNotConfigured(RuntimeError):
    """Raised when Gmail credentials are missing from the environment."""


@dataclass
class SendResult:
    message_id: str
    tracking_pixel_id: str


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def _cfg() -> dict:
    email = os.getenv("GMAIL_EMAIL", "").strip()
    pw = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    host = os.getenv("GMAIL_SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.getenv("GMAIL_SMTP_PORT", "587"))
    test_to = os.getenv("TEST_EMAIL", "").strip()
    tracking_base = os.getenv("PUBLIC_TRACKING_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

    if not email or not pw or pw in {"your-app-password-here"} or email.endswith("your-email@gmail.com"):
        raise SenderNotConfigured(
            "Gmail credentials not configured. "
            "Set GMAIL_EMAIL and GMAIL_APP_PASSWORD in .env "
            "(create an App Password at https://myaccount.google.com/apppasswords)."
        )

    return {
        "email": email, "password": pw,
        "host": host, "port": port,
        "test_to": test_to or email,
        "tracking_base": tracking_base,
    }


def is_configured() -> bool:
    try:
        _cfg()
        return True
    except SenderNotConfigured:
        return False


def _public_base_ok(base: str) -> bool:
    """True only when the tracking/unsubscribe base is a real, reachable-from-the-
    internet https host. RFC 8058 one-click unsubscribe REQUIRES https, and an
    http/localhost pixel just ships a broken-image tell to the recipient. The default
    base (http://127.0.0.1:8000) is a dev placeholder, so we must not emit the pixel
    or the one-click header until the operator points PUBLIC_TRACKING_BASE_URL at a
    real https endpoint."""
    b = (base or "").strip().lower()
    if not b.startswith("https://"):
        return False
    host = urlparse(b).hostname or ""
    if host in ("127.0.0.1", "localhost", "0.0.0.0", "::1", ""):
        return False
    return not host.endswith(".local")


# --------------------------------------------------------------------------- #
# Body rendering
# --------------------------------------------------------------------------- #
def _plaintext_to_html(body: str) -> str:
    escaped = html.escape(body)
    paragraphs = [p.strip() for p in escaped.split("\n\n") if p.strip()]
    html_body = "".join(
        "<p style='margin:0 0 14px;font:14px/1.55 -apple-system,BlinkMacSystemFont,Helvetica,Arial,sans-serif;color:#222'>"
        + p.replace("\n", "<br>")
        + "</p>"
        for p in paragraphs
    )
    return html_body


def _with_tracking_pixel(html_body: str, pixel_url: str) -> str:
    return (
        html_body
        + f"<img src='{pixel_url}' alt='' width='1' height='1' "
        "style='display:none;width:1px;height:1px;border:0' />"
    )


def build_message(
    *,
    sender: str,
    to: str,
    subject: str,
    plaintext: str,
    tracking_pixel_url: Optional[str],
    reply_to: Optional[str] = None,
    message_id: Optional[str] = None,
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
    list_unsubscribe: Optional[str] = None,
    one_click_unsubscribe: bool = False,
    plaintext_only: bool = False,
    html_body: Optional[str] = None,
) -> EmailMessage:
    """``html_body`` — a formatted (rich-editor) body, already email-ready.
    When given, the email always carries it as the HTML part (with
    ``plaintext`` as the text fallback): the formatting IS the message, so
    ``plaintext_only`` never drops it."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)  # required by RFC 5322; spam filters check it
    if reply_to:
        msg["Reply-To"] = reply_to
    if message_id:
        msg["Message-ID"] = message_id
    # One-click unsubscribe (RFC 8058) — required by Gmail/Yahoo/Microsoft
    # for any sizeable sender and a strong deliverability signal even at
    # low volume. List-Unsubscribe carries an https endpoint (and a mailto
    # fallback); List-Unsubscribe-Post lets the mailbox provider POST the
    # opt-out for the user without leaving their inbox.
    if list_unsubscribe:
        msg["List-Unsubscribe"] = list_unsubscribe
        if one_click_unsubscribe:
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    # Threading headers — set on follow-up touches so mail clients group
    # them under the original cold email instead of showing N separate
    # messages. References should list the whole chain; In-Reply-To points
    # at the immediately-preceding message.
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references

    msg.set_content(plaintext)
    # Plaintext-only cold sends: skip the HTML alternative entirely. A single-part
    # text/plain email reads as a real person's note (not a multipart/HTML blast) and
    # can't carry a pixel — the right shape when open-tracking is off / not possible.
    if plaintext_only and not html_body:
        return msg
    if not html_body:
        html_body = _plaintext_to_html(plaintext)
    if tracking_pixel_url:
        html_body = _with_tracking_pixel(html_body, tracking_pixel_url)
    msg.add_alternative(html_body, subtype="html")
    return msg


# --------------------------------------------------------------------------- #
# Send
# --------------------------------------------------------------------------- #
async def send_email(
    *,
    to: str,
    subject: str,
    body: str,
    from_name: Optional[str] = None,
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
    track_open: bool = True,
    plaintext_only: Optional[bool] = None,
    cfg: Optional[dict] = None,
) -> SendResult:
    """
    Send a single email via Gmail SMTP. Returns the Message-ID used and, when open
    tracking actually shipped, the tracking pixel ID (empty string otherwise).
    Raises ``SenderNotConfigured`` or aiosmtplib.SMTPException on failure.

    ``in_reply_to`` / ``references`` are the threading headers used by the
    follow-up scheduler so subsequent touches land in the same mail thread
    as the original cold email. Both are full Message-IDs (``<...>``).

    ``track_open`` — when False, NO pixel is generated or shipped (the "Track open"
    toggle now takes effect on the wire, not just in the DB). Open tracking is also
    force-disabled when the tracking base isn't a public https host, since a
    localhost pixel is a broken-image deliverability tell.

    ``plaintext_only`` — send a single-part text/plain email (no HTML). Defaults to
    "on whenever we aren't shipping a pixel", so a non-tracked cold email goes out as
    a clean plaintext note instead of a multipart/HTML blast. Pass True/False to force.

    ``cfg`` — SMTP settings for a specific account (from
    ``email_accounts.resolve_smtp_cfg``). Defaults to the .env account.
    """
    cfg = cfg or _cfg()

    # Only track opens / emit one-click unsubscribe when the base is a real https
    # endpoint. Otherwise a hidden pixel + an invalid (http) List-Unsubscribe-Post
    # header both quietly hurt deliverability for zero benefit.
    base_ok = _public_base_ok(cfg["tracking_base"])
    if track_open and not base_ok:
        log.warning(
            "[sender] PUBLIC_TRACKING_BASE_URL=%r is not a public https URL — "
            "sending WITHOUT the open-tracking pixel (set a real https endpoint to "
            "enable open tracking + one-click unsubscribe).",
            cfg["tracking_base"],
        )
    effective_track = bool(track_open and base_ok)

    # Default: send plaintext-only whenever we aren't shipping a tracking pixel.
    if plaintext_only is None:
        plaintext_only = not effective_track

    pixel_id = secrets.token_urlsafe(16) if effective_track else ""
    pixel_url = f"{cfg['tracking_base']}/t/{pixel_id}.gif" if effective_track else None

    # Gmail uses its own Message-ID on delivery, but we set one so our
    # DB has something to match replies against via In-Reply-To / References.
    domain = cfg["email"].split("@", 1)[-1] or "eluinstnt.local"
    message_id = f"<{uuid.uuid4()}@{domain}>"

    from_header = f"{from_name} <{cfg['email']}>" if from_name else cfg["email"]

    # Unsubscribe headers. Always offer a mailto opt-out (valid everywhere). Add
    # the RFC 8058 https one-click variant ONLY when the base is a real https host —
    # a signed token so /u can suppress the recipient with no DB lookup. Best-effort:
    # if the secret layer isn't importable we fall back to mailto-only.
    mailto = f"mailto:{cfg['email']}?subject=unsubscribe"
    list_unsubscribe = f"<{mailto}>"
    one_click = False
    if base_ok:
        try:
            from security import make_unsub_token

            token = make_unsub_token(to)
            if token:
                unsub_url = f"{cfg['tracking_base']}/u?t={token}"
                list_unsubscribe = f"<{unsub_url}>, <{mailto}>"
                one_click = True
        except Exception:  # noqa: BLE001
            list_unsubscribe = f"<{mailto}>"

    # Rich-editor templates are HTML: send that formatting (sanitized, inline
    # styles) with a readable text fallback. Plain drafts are unchanged.
    rich_html = None
    plaintext = body
    if email_html.looks_like_html(body):
        rich_html = email_html.to_email_html(body)
        plaintext = email_html.to_plaintext(email_html.sanitize(body))

    msg = build_message(
        sender=from_header,
        to=to,
        subject=subject,
        plaintext=plaintext,
        html_body=rich_html,
        tracking_pixel_url=pixel_url,
        reply_to=cfg["email"],
        message_id=message_id,
        in_reply_to=in_reply_to,
        references=references,
        list_unsubscribe=list_unsubscribe,
        one_click_unsubscribe=one_click,
        plaintext_only=plaintext_only,
    )

    # Implicit TLS (port 465) accounts connect encrypted; everything else STARTTLS.
    use_ssl = bool(cfg.get("use_ssl"))
    await aiosmtplib.send(
        msg,
        hostname=cfg["host"],
        port=cfg["port"],
        use_tls=use_ssl,
        start_tls=not use_ssl,
        username=cfg["email"],
        password=cfg["password"],
        timeout=30.0,
    )

    return SendResult(message_id=message_id, tracking_pixel_id=pixel_id)


def test_recipient() -> str:
    """Convenience for /test-send: where to send test emails."""
    return _cfg()["test_to"]

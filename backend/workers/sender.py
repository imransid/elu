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
import os
import secrets
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Optional

import aiosmtplib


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
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    if message_id:
        msg["Message-ID"] = message_id

    msg.set_content(plaintext)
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
) -> SendResult:
    """
    Send a single email via Gmail SMTP. Returns the Message-ID used and
    the tracking pixel ID inserted into the HTML alt-body.
    Raises ``SenderNotConfigured`` or aiosmtplib.SMTPException on failure.
    """
    cfg = _cfg()

    pixel_id = secrets.token_urlsafe(16)
    pixel_url = f"{cfg['tracking_base']}/t/{pixel_id}.gif"

    # Gmail uses its own Message-ID on delivery, but we set one so our
    # DB has something to match replies against via In-Reply-To / References.
    domain = cfg["email"].split("@", 1)[-1] or "eluinstnt.local"
    message_id = f"<{uuid.uuid4()}@{domain}>"

    from_header = f"{from_name} <{cfg['email']}>" if from_name else cfg["email"]

    msg = build_message(
        sender=from_header,
        to=to,
        subject=subject,
        plaintext=body,
        tracking_pixel_url=pixel_url,
        reply_to=cfg["email"],
        message_id=message_id,
    )

    await aiosmtplib.send(
        msg,
        hostname=cfg["host"],
        port=cfg["port"],
        start_tls=True,
        username=cfg["email"],
        password=cfg["password"],
        timeout=30.0,
    )

    return SendResult(message_id=message_id, tracking_pixel_id=pixel_id)


def test_recipient() -> str:
    """Convenience for /test-send: where to send test emails."""
    return _cfg()["test_to"]

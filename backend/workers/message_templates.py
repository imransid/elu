"""
EluInstnt — Message templates
===============================
Reusable outreach emails (``message_templates`` table) whose subject and body
may contain {placeholders} that are filled per lead at send time. Bodies from
the rich editor are HTML (see workers/email_html.py); older ones plain text.

Public surface:
    PLACEHOLDERS        — the supported {keys}, with a short description each
    render(text, lead)  — fill the placeholders for one lead
    get(template_id)    — fetch one template row (or None)
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

import config
from db.connection import fetch_one
from workers import email_html

PLACEHOLDERS: list[dict[str, str]] = [
    {"key": "business_name", "description": "Business name"},
    {"key": "name", "description": "Contact name (\"there\" when unknown)"},
    {"key": "city", "description": "City"},
    {"key": "country", "description": "Country"},
    {"key": "business_type", "description": "Business type searched for"},
    {"key": "website", "description": "Their website"},
    {"key": "email", "description": "Their email address"},
    {"key": "sender_name", "description": "Your name (COMPANY_SENDER_NAME)"},
    {"key": "company_name", "description": "Your company (COMPANY_NAME)"},
    {"key": "company_website", "description": "Your website (COMPANY_WEBSITE)"},
]

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _values(lead: Mapping[str, Any]) -> dict[str, str]:
    def field(key: str) -> str:
        return str(lead.get(key) or "").strip()

    return {
        "business_name": field("business_name"),
        "name": field("name") or "there",
        "city": field("city"),
        "country": field("country"),
        "business_type": field("business_type"),
        "website": field("website"),
        "email": field("email"),
        "sender_name": config.COMPANY_SENDER_NAME,
        "company_name": config.COMPANY_NAME,
        "company_website": config.COMPANY_WEBSITE,
    }


def render(text: str, lead: Mapping[str, Any], *, as_html: Optional[bool] = None) -> str:
    """Fill {placeholders} for one lead. Unknown {keys} are left as typed so a
    typo shows up in the preview instead of silently vanishing.

    Rich-editor bodies are HTML (auto-detected unless ``as_html`` is given):
    there the values are HTML-escaped, so "A & B Bakery" can't break markup.
    Subjects are always plain text.
    """
    values = _values(dict(lead))
    if as_html is None:
        as_html = email_html.looks_like_html(text)
    if as_html:
        values = {k: email_html.escape_value(v) for k, v in values.items()}
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), text or "")


async def get(template_id: int) -> Optional[dict]:
    row = await fetch_one("SELECT * FROM message_templates WHERE id = $1", template_id)
    return dict(row) if row else None

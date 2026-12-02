"""
Deliverability / Inbox Health — API router (prefix ``/api/deliverability``).

Surfaces the three tools in ``workers/deliverability.py`` to the Settings UI:
domain authentication check (SPF/DKIM/DMARC), the inbox-friendliness scorer for
a draft, and the suppression list + bounce stats. Also returns a safe daily
volume recommendation derived from the configured send limit.
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db.connection import fetch_one
from workers import deliverability

log = logging.getLogger("eluinstnt.routers.deliverability")

router = APIRouter(prefix="/api/deliverability", tags=["deliverability"])


def _default_sender() -> str:
    return (os.getenv("GMAIL_EMAIL", "") or "").strip()


@router.get("/domain-auth")
async def domain_auth(email: str | None = None) -> dict:
    """Check SPF/DKIM/DMARC for the sending domain (defaults to GMAIL_EMAIL)."""
    target = (email or _default_sender()).strip()
    if not target:
        raise HTTPException(
            status_code=400,
            detail="No sending email configured. Pass ?email= or set GMAIL_EMAIL.",
        )
    report = await deliverability.check_domain_auth(target)
    report["checked"] = target
    return report


class SpamCheckRequest(BaseModel):
    subject: str = ""
    body: str = ""


@router.post("/spam-check")
async def spam_check(req: SpamCheckRequest) -> dict:
    """Score a draft's inbox-friendliness (0-100, higher is better)."""
    return deliverability.score_email(req.subject, req.body)


@router.get("/suppressions")
async def suppressions(limit: int = 200) -> dict:
    rows = await deliverability.list_suppressions(limit=limit)
    return {"suppressions": rows}


class SuppressRequest(BaseModel):
    email: str
    reason: str = "manual"


@router.post("/suppressions")
async def add_suppression(req: SuppressRequest) -> dict:
    ok = await deliverability.suppress(req.email, reason=req.reason or "manual")
    if not ok:
        raise HTTPException(status_code=400, detail="Not a valid email address.")
    return {"ok": True}


@router.delete("/suppressions/{email}")
async def remove_suppression(email: str) -> dict:
    removed = await deliverability.unsuppress(email)
    return {"removed": removed}


@router.get("/health")
async def health() -> dict:
    """Bounce stats + suppression count + safe-volume advice for the UI."""
    stats = await deliverability.bounce_stats()

    row = await fetch_one("SELECT value FROM settings WHERE key='daily_send_limit'")
    try:
        daily_limit = int(row["value"]) if row else 100
    except (TypeError, ValueError):
        daily_limit = 100

    # 2026 norm: ~30-50 cold emails per inbox per day. Flag if over.
    safe_per_inbox = 50
    over_volume = daily_limit > safe_per_inbox

    return {
        **stats,
        "daily_send_limit": daily_limit,
        "safe_per_inbox": safe_per_inbox,
        "over_volume": over_volume,
        "volume_advice": (
            f"You're set to {daily_limit}/day from one inbox. In 2026 the safe "
            f"limit is ~{safe_per_inbox}/inbox/day — above that, Gmail/Outlook "
            "start throttling. Lower the Daily Send Limit or add more sending "
            "accounts."
            if over_volume else
            f"Your {daily_limit}/day is within the safe ~{safe_per_inbox}/inbox/day range."
        ),
    }

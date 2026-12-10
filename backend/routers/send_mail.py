"""
EluInstnt — Send Mail screen API
==================================
Every pipeline run (one search = location + business type) is a saved lead
list. These endpoints list those searches with send-readiness counts, return
one list's leads with their latest draft, and send a single lead's email
through a chosen SMTP account.

Bulk sends from this screen reuse /api/bulk-send/* with a ``pipeline_run_id``
or ``lead_ids`` filter plus an ``account_id``.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import config
from db.connection import execute, fetch_all, fetch_one, get_pool
from workers import email_accounts, email_html, message_templates, send_quota, sender, sequences
from workers.bulk_status_sender import is_valid_email

log = logging.getLogger("eluinstnt.send_mail")

router = APIRouter(prefix="/api/send-mail", tags=["send-mail"])


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


@router.get("/lists")
async def list_search_lists():
    """Every saved search with how many of its leads can be emailed."""
    runs = await fetch_all(
        "SELECT id, location, business_type, status, started_at, finished_at "
        "FROM pipeline_runs ORDER BY started_at DESC"
    )
    # One row per lead; bucketed in Python so "ready" uses the same email
    # validator as the bulk sender (counts here match the send modal).
    leads = await fetch_all(
        """
        SELECT l.pipeline_run_id AS run_id, l.email,
               EXISTS (SELECT 1 FROM emails e
                       WHERE e.lead_id = l.id AND e.status = 'draft') AS has_draft,
               EXISTS (SELECT 1 FROM emails e
                       WHERE e.lead_id = l.id
                         AND e.status IN ('sent', 'opened', 'replied')) AS contacted
        FROM leads l
        WHERE l.pipeline_run_id IS NOT NULL
        """
    )
    counts: dict[int, dict] = {}
    for row in leads:
        c = counts.setdefault(
            row["run_id"], {"leads": 0, "with_email": 0, "ready": 0, "contacted": 0}
        )
        c["leads"] += 1
        valid = is_valid_email((row["email"] or "").strip())
        c["with_email"] += valid
        c["ready"] += valid and row["has_draft"]
        c["contacted"] += row["contacted"]

    empty = {"leads": 0, "with_email": 0, "ready": 0, "contacted": 0}
    return {
        "lists": [
            {
                "id": r["id"],
                "location": r["location"],
                "business_type": r["business_type"],
                "status": r["status"],
                "started_at": _iso(r["started_at"]),
                "finished_at": _iso(r["finished_at"]),
                **counts.get(r["id"], empty),
            }
            for r in runs
        ]
    }


@router.delete("/lists/{run_id}")
async def delete_search_list(run_id: int):
    """Delete a saved search and every lead it found. Their drafts, sent
    history, analyses and follow-up sequences cascade with them; unsubscribes
    are kept (they're keyed by address, not by lead). A running search must
    be cancelled first."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            run = await conn.fetchrow(
                "SELECT status::text AS status FROM pipeline_runs WHERE id = $1 FOR UPDATE",
                run_id,
            )
            if not run:
                raise HTTPException(status_code=404, detail="Search list not found")
            if run["status"] == "running":
                raise HTTPException(
                    status_code=409,
                    detail="This search is still running. Cancel it first, then delete it.",
                )
            deleted = await conn.execute("DELETE FROM leads WHERE pipeline_run_id = $1", run_id)
            await conn.execute("DELETE FROM pipeline_runs WHERE id = $1", run_id)
    return {"ok": True, "deleted_leads": int(deleted.split()[-1])}


@router.get("/lists/{run_id}/leads")
async def list_leads(run_id: int):
    """A saved search's leads, each with its latest draft and email status.

    The "draft" may be one whose send failed (draft_status 'failed'): Send
    reopens it for a retry, but bulk sends only pick real drafts.
    send_state is 'sent' once any email reached the lead, else 'failed' if
    a send failed or bounced, else 'not_sent' — Send Mail colours rows by it.

    Carries every field the shared lead columns can show (Leads screen's
    Columns choice — src/lib/leadColumns.jsx), not just the send ones.
    """
    run = await fetch_one("SELECT id FROM pipeline_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Search list not found")
    rows = await fetch_all(
        """
        SELECT l.id, l.business_name, l.name, l.email, l.phone, l.city, l.website,
               l.country, l.business_type, l.whatsapp, l.compliment, l.signals,
               l.signal_score, l.realness_score, l.realness_factors, l.created_at,
               d.id AS draft_id, d.subject AS draft_subject,
               d.status::text AS draft_status,
               latest.status::text AS status, latest.sent_at,
               (sr.email IS NOT NULL) AS suppressed,
               EXISTS (SELECT 1 FROM emails e WHERE e.lead_id = l.id
                         AND e.status IN ('sent', 'opened', 'replied')) AS was_sent,
               EXISTS (SELECT 1 FROM emails e WHERE e.lead_id = l.id
                         AND e.status IN ('failed', 'bounced')) AS send_failed
        FROM leads l
        LEFT JOIN LATERAL (
            SELECT id, subject, status FROM emails
            WHERE lead_id = l.id AND status IN ('draft', 'failed')
            ORDER BY created_at DESC LIMIT 1
        ) d ON true
        LEFT JOIN LATERAL (
            SELECT status, sent_at FROM emails
            WHERE lead_id = l.id
            ORDER BY created_at DESC LIMIT 1
        ) latest ON true
        LEFT JOIN suppressed_recipients sr ON sr.email = lower(l.email)
        WHERE l.pipeline_run_id = $1
        ORDER BY l.business_name
        """,
        run_id,
    )
    return {
        "leads": [
            {
                **{k: r[k] for k in (
                    "id", "business_name", "name", "email", "phone", "city", "website",
                    "country", "business_type", "whatsapp", "compliment", "signals",
                    "signal_score", "realness_score", "realness_factors",
                    "draft_id", "draft_subject", "draft_status", "status", "suppressed",
                )},
                "email_status": r["status"],
                "send_state": (
                    "sent" if r["was_sent"] else "failed" if r["send_failed"] else "not_sent"
                ),
                "created_at": _iso(r["created_at"]),
                "sent_at": _iso(r["sent_at"]),
                "valid_email": is_valid_email((r["email"] or "").strip()),
            }
            for r in rows
        ]
    }


class SendOneBody(BaseModel):
    lead_id: int
    subject: str = Field(..., min_length=1, max_length=500)
    body: str = Field(..., min_length=1)
    account_id: int = 0                 # 0 = .env Default, else email_accounts.id
    email_id: Optional[int] = None      # the draft being sent; None = a new email
    from_name: Optional[str] = None


@router.post("/send-one")
async def send_one(body: SendOneBody):
    """Send one lead's email (its edited draft, or a fresh message) now."""
    lead = await fetch_one(
        "SELECT id, email, business_name FROM leads WHERE id = $1", body.lead_id
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    to = (lead["email"] or "").strip()
    if not is_valid_email(to):
        raise HTTPException(status_code=400, detail="This lead has no valid email address.")
    if await fetch_one(
        "SELECT 1 FROM suppressed_recipients WHERE email = lower($1)", to
    ):
        raise HTTPException(status_code=400, detail=f"{to} has unsubscribed.")
    if body.email_id is not None:
        draft = await fetch_one(
            "SELECT status::text AS status FROM emails WHERE id = $1 AND lead_id = $2",
            body.email_id, body.lead_id,
        )
        if not draft:
            raise HTTPException(status_code=404, detail="Draft not found for this lead.")
        # A draft whose earlier send failed can be retried.
        if draft["status"] not in ("draft", "failed"):
            raise HTTPException(status_code=409, detail="That draft was already sent.")

    try:
        cfg = await email_accounts.resolve_smtp_cfg(body.account_id)
    except sender.SenderNotConfigured:
        raise HTTPException(
            status_code=400,
            detail="No SMTP account configured. Add one under SMTP Settings.",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not await send_quota.reserve_send_slot():
        raise HTTPException(status_code=429, detail="Daily send cap reached.")

    from_name = (body.from_name or "").strip() or config.COMPANY_SENDER_NAME
    try:
        result = await sender.send_email(
            to=to, subject=body.subject.strip(), body=body.body,
            from_name=from_name, cfg=cfg,
        )
    except Exception as e:  # noqa: BLE001
        await send_quota.release_send_slot()  # never delivered — refund the slot
        await _record_failed_send(body)
        raise HTTPException(status_code=502, detail=f"Send failed: {e}")

    # Delivered. A bookkeeping failure past here must not report the send as failed.
    try:
        if body.email_id is not None:
            await execute(
                """
                UPDATE emails
                SET subject = $1, body = $2, status = 'sent', sent_at = NOW(),
                    message_id = $3, tracking_pixel_id = NULLIF($4, '')
                WHERE id = $5
                """,
                body.subject.strip(), body.body, result.message_id,
                result.tracking_pixel_id, body.email_id,
            )
        else:
            await execute(
                """
                INSERT INTO emails
                    (lead_id, subject, body, status, sent_at, message_id, tracking_pixel_id)
                VALUES ($1, $2, $3, 'sent', NOW(), $4, NULLIF($5, ''))
                """,
                body.lead_id, body.subject.strip(), body.body,
                result.message_id, result.tracking_pixel_id,
            )
        # Follow-ups send from the .env Default only (see bulk_status_sender).
        if not body.account_id:
            await sequences.enroll(body.lead_id, from_name=from_name)
    except Exception as e:  # noqa: BLE001
        log.warning("[send-mail] sent to %s but bookkeeping failed: %s", to, e)
        return {"ok": True, "to": to, "warning": f"Sent, but not recorded: {e}"}

    return {"ok": True, "to": to, "message_id": result.message_id}


async def _record_failed_send(body: SendOneBody) -> None:
    """Mark a failed single send as 'failed', as bulk sends do, keeping the
    edited text so a retry from Send reopens what the user wrote."""
    try:
        if body.email_id is not None:
            await execute(
                "UPDATE emails SET subject = $1, body = $2, status = 'failed' WHERE id = $3",
                body.subject.strip(), body.body, body.email_id,
            )
        else:
            await execute(
                "INSERT INTO emails (lead_id, subject, body, status) VALUES ($1, $2, $3, 'failed')",
                body.lead_id, body.subject.strip(), body.body,
            )
    except Exception as e:  # noqa: BLE001
        log.warning("[send-mail] could not record failed send for lead %s: %s", body.lead_id, e)


# --------------------------------------------------------------------------- #
# Message templates
# --------------------------------------------------------------------------- #

class TemplateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    subject: str = Field(..., min_length=1, max_length=500)
    body: str = Field(..., min_length=1)


def _clean_body(body: str) -> str:
    """Rich-editor (HTML) bodies are stored sanitized; plain text as typed."""
    return email_html.sanitize(body) if email_html.looks_like_html(body) else body


def _template_out(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "subject": row["subject"],
        "body": row["body"],
        "updated_at": _iso(row["updated_at"]),
    }


@router.get("/templates")
async def list_templates():
    rows = await fetch_all("SELECT * FROM message_templates ORDER BY name")
    return {
        "templates": [_template_out(r) for r in rows],
        "placeholders": message_templates.PLACEHOLDERS,
    }


@router.post("/templates")
async def create_template(body: TemplateBody):
    row = await fetch_one(
        """
        INSERT INTO message_templates (name, subject, body)
        VALUES ($1, $2, $3) RETURNING *
        """,
        body.name.strip(), body.subject.strip(), _clean_body(body.body),
    )
    return {"template": _template_out(row)}


@router.put("/templates/{template_id}")
async def update_template(template_id: int, body: TemplateBody):
    row = await fetch_one(
        """
        UPDATE message_templates
        SET name = $1, subject = $2, body = $3, updated_at = NOW()
        WHERE id = $4 RETURNING *
        """,
        body.name.strip(), body.subject.strip(), _clean_body(body.body), template_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")
    return {"template": _template_out(row)}


@router.delete("/templates/{template_id}")
async def delete_template(template_id: int):
    status = await execute("DELETE FROM message_templates WHERE id = $1", template_id)
    if not status.endswith("1"):
        raise HTTPException(status_code=404, detail="Template not found")
    return {"ok": True}


class RenderBody(BaseModel):
    subject: str = ""
    body: str = ""
    lead_id: Optional[int] = None   # None = preview with a recent lead


@router.post("/templates/render")
async def render_template(body: RenderBody):
    """Fill a (possibly unsaved) template for one lead — used for the editor
    preview and to prefill the single-send dialog."""
    if body.lead_id is not None:
        lead = await fetch_one("SELECT * FROM leads WHERE id = $1", body.lead_id)
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
    else:
        lead = await fetch_one(
            "SELECT * FROM leads WHERE COALESCE(email, '') <> '' "
            "ORDER BY created_at DESC LIMIT 1"
        )
    lead = dict(lead) if lead else {
        "id": None, "business_name": "Sunrise Bakery", "name": None,
        "city": "Dhaka", "country": "Bangladesh", "business_type": "bakery",
        "website": "sunrisebakery.com", "email": "hello@sunrisebakery.com",
    }
    return {
        "subject": message_templates.render(body.subject, lead),
        "body": message_templates.render(body.body, lead),
        "lead": {"id": lead["id"], "business_name": lead["business_name"]},
    }

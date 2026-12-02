"""
EluInstnt — Job-application cover letters
==========================================
For leads flagged ``is_software_lead`` the user (a software engineer) can send
a tailored job/contract application: a short cover letter written for THAT
company, with their CV attached, from a "personal" email account.

Two entry points:
  * ``draft_cover_letter(lead, analysis, cv_text)`` — generate one letter
    (used by the per-lead review flow and by the bulk loop).
  * ``spawn_bulk_apply(account_id, rate_per_min)`` + ``get_job`` / ``cancel_job``
    — background job that applies to every eligible software lead, mirroring
    the registry/pacing shape of ``bulk_status_sender``.

Sending goes through ``mailer.send_manual_email`` (per-account, with the CV as
an Attachment) — NOT the cold-outreach ``sender`` — so there are no tracking
pixels and nothing lands in the ``emails`` table for the cold bulk sender to
pick up. Successful sends stamp ``leads.application_sent_at``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from typing import Optional

from db.connection import execute, fetch_all, fetch_one
from workers import email_accounts, mailer, signatures
from workers import llm_client
from workers.writer import humanize_text

log = logging.getLogger("eluinstnt.cover_letter")


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #
_SYSTEM = (
    "You are a brilliant, experienced cover-letter writer, writing in the "
    "FIRST PERSON as a senior software engineer applying to a software / "
    "app-development company. The one goal: make the hiring manager want to "
    "interview this person. The candidate is abroad and happy to relocate, so "
    "the letter must make relocation feel easy, not risky.\n\n"
    "WRITE LIKE A REAL HUMAN — THIS MATTERS MOST:\n"
    "- Sound like a sharp person who sat down and wrote THIS specific email by "
    "hand. If the letter could be sent to any other company unchanged, it is "
    "wrong. Never sound like a template or an AI.\n"
    "- Short, natural sentences with varied length and rhythm. Use "
    "contractions. Plain, confident, warm. No corporate voice, no filler, no "
    "hype, no flattery.\n"
    "- EVERY letter must be UNIQUE. Vary the opening line, the phrasing, and "
    "the order of ideas every time. Never reuse a stock first sentence (e.g. "
    "'I came across', \"I've been following\", 'Hi <Company> team'); find a "
    "fresh, specific way in, anchored to something real about THIS company.\n\n"
    "WEAVE THESE IN NATURALLY (do not fill a rigid form; vary the order):\n"
    "- A specific, accurate hook about THIS company (a product, their stack, "
    "their space, a real challenge) tied to what the candidate can do for "
    "them.\n"
    "- The 2-3 strongest, most relevant achievements from the CV, with the "
    "real numbers when the CV gives them (performance, users, uptime, scale, "
    "team led). Don't restate the whole CV; pick what matters to THIS role.\n"
    "- Why this company specifically, plus a confident line that the candidate "
    "is ready to relocate to the company's city/country (named in the prompt) "
    "and open to visa sponsorship. Name the place. Frame it as an asset, never "
    "a hurdle, and NEVER ask for relocation money or assistance.\n"
    "- A warm, low-friction close (a short call; CV attached).\n"
    "Aim for 150 to 220 words. Every claim must come from the CV (invent "
    "nothing).\n\n"
    "PUNCTUATION (non-negotiable): never use an em dash or en dash (the '—' or "
    "'–' characters); use a comma, a period, or two sentences. Straight quotes "
    "only.\n"
    "BANNED phrases (instant AI tells): 'I am writing to', 'I am excited', 'I "
    "am thrilled', 'passionate', 'leverage', 'synergy', 'fast-paced', "
    "'cutting-edge', 'dynamic', 'team player', 'hit the ground running', "
    "'wealth of experience', 'proven track record'.\n"
    "Do NOT include a signature or sign-off; it is appended automatically.\n"
    "Return ONLY JSON: {\"subject\": \"...\", \"body\": \"...\"}. "
    "Subject: fresh and specific to this company, <= 9 words, no emoji, "
    "no 'Application for'."
)


def _analysis_context(analysis: Optional[dict]) -> str:
    """Compact, factual context about the company from the website analysis."""
    if not analysis:
        return ""
    bits: list[str] = []
    brief = analysis.get("analyst_brief")
    if isinstance(brief, dict):
        for key in ("executive_summary", "situation", "positioning_read"):
            v = brief.get(key)
            if v:
                bits.append(f"- {key}: {v}")
    for label, key in (("Strengths", "opportunities"), ("Gaps", "problems")):
        items = analysis.get(key)
        if isinstance(items, list) and items:
            titles = [str(i.get("title", "")).strip() for i in items[:3] if i.get("title")]
            if titles:
                bits.append(f"- {label}: {', '.join(titles)}")
    return "\n".join(bits)


def _user_prompt(lead: dict, analysis: Optional[dict], cv_text: str) -> str:
    company = lead.get("business_name") or "this company"
    site = lead.get("website") or "unknown"
    loc = ", ".join(
        p for p in (lead.get("city"), lead.get("country")) if p
    ) or "their location"
    ctx = _analysis_context(analysis)
    cv = (cv_text or "").strip()[:5000] or "(no CV text extracted)"
    return (
        f"COMPANY YOU ARE APPLYING TO\n"
        f"- Name: {company}\n"
        f"- Website: {site}\n"
        f"- Location (the candidate would relocate here): {loc}\n"
        f"{('- What we know about them:' + chr(10) + ctx) if ctx else ''}\n\n"
        f"YOUR CV — the candidate's real background. Pull the 2-3 strongest, "
        f"most relevant achievements (with their real numbers) from this; do "
        f"not invent anything not present here:\n"
        f'"""{cv}"""\n\n'
        f"Write the job-application email to {company}. Reference {loc} by name "
        f"when you mention relocating. Return ONLY the JSON object "
        f'{{"subject": "...", "body": "..."}}.'
    )


def _template_letter(lead: dict) -> dict:
    """Deterministic fallback so generation never hard-fails — used ONLY when
    no LLM provider is reachable. It rotates wording by company so different
    leads don't get byte-identical letters, but real uniqueness comes from the
    LLM; this is just a safety net.
    """
    company = lead.get("business_name") or "your team"
    loc = ", ".join(p for p in (lead.get("city"), lead.get("country")) if p)
    relocate = (
        f"I'm ready to relocate to {loc} and I'm open to visa sponsorship, so "
        f"location won't be a blocker."
        if loc
        else "I'm ready to relocate and I'm open to visa sponsorship."
    )
    # Stable per-company index so the same company is consistent on retry but
    # different companies read differently.
    i = sum(ord(ch) for ch in company)
    openers = [
        f"Hi {company} team,\n\nYour engineering work is the kind I want to be part of.",
        f"Hello {company},\n\nI'll keep this short. I think I could do strong work with your team.",
        f"Hi there,\n\n{company} looks like exactly the place I'd want to do my best engineering.",
    ]
    proofs = [
        "I'm a senior software engineer who ships web and mobile apps end to "
        "end, from architecture to production. I've taken products from zero to "
        "launch and owned performance and reliability along the way.",
        "As a senior engineer I build web and mobile products end to end, lead "
        "small teams, and stay hands-on with clean, reliable delivery.",
        "I've spent years shipping real products across web and mobile, "
        "tightening performance, and mentoring the engineers around me.",
    ]
    closers = [
        "Would you be open to a short call to see if I'd be a fit?",
        "If it sounds worth exploring, I'd love a quick chat this week.",
        "Happy to share more. Would a brief call make sense?",
    ]
    subjects = [
        f"senior engineer keen on {company}",
        f"senior dev who'd love to build with {company}",
        f"senior engineer interested in {company}",
    ]
    body = (
        f"{openers[i % 3]}\n\n"
        f"{proofs[i % 3]} My CV is attached with the details.\n\n"
        f"{relocate}\n\n"
        f"{closers[i % 3]}"
    )
    return {"subject": subjects[i % 3].lower()[:80], "body": body}


async def draft_cover_letter(
    lead: dict, analysis: Optional[dict], cv_text: str
) -> dict:
    """Generate {subject, body} for one lead. Never raises; falls back to a
    template if the LLM is unavailable or returns nothing."""
    try:
        data = await llm_client.generate_json(
            "cover_letter",
            _user_prompt(lead, analysis, cv_text),
            system=_SYSTEM,
            temperature=0.9,  # higher → each letter reads differently
            timeout=90.0,
            max_tokens=1100,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[cover_letter] generation failed for lead %s: %s", lead.get("id"), e)
        data = None

    subject = (data or {}).get("subject") if isinstance(data, dict) else None
    body = (data or {}).get("body") if isinstance(data, dict) else None
    if not subject or not body:
        tpl = _template_letter(lead)
        subject, body = tpl["subject"], tpl["body"]

    # Strip the AI tells (em dashes, curly quotes) the same way cold emails do.
    return {
        "subject": humanize_text(str(subject)).strip()[:500],
        "body": humanize_text(str(body)).strip(),
    }


# --------------------------------------------------------------------------- #
# Shared helpers: who's eligible + sending one application
# --------------------------------------------------------------------------- #
_ELIGIBLE_WHERE = (
    "is_software_lead = TRUE "
    "AND email IS NOT NULL AND TRIM(email) <> '' "
    "AND application_sent_at IS NULL"
)


async def count_eligible() -> int:
    row = await fetch_one(f"SELECT COUNT(*)::int AS n FROM leads WHERE {_ELIGIBLE_WHERE}")
    return int(row["n"]) if row else 0


async def _latest_analysis(lead_id: int) -> Optional[dict]:
    return await fetch_one(
        "SELECT analyst_brief, problems, opportunities "
        "FROM website_analysis WHERE lead_id = $1 ORDER BY analyzed_at DESC LIMIT 1",
        lead_id,
    )


async def send_application(
    *,
    lead: dict,
    account_id: int,
    subject: str,
    body: str,
    cv: dict,
    signature: str,
) -> mailer.ManualSendResult:
    """Send one application email (CV attached) and stamp application_sent_at."""
    attachment = mailer.Attachment(filename=cv["filename"], content=cv["file"])
    result = await mailer.send_manual_email(
        to=lead["email"].strip(),
        subject=subject,
        body=body,
        attachments=[attachment],
        signature=signature,
        use_signature=True,
        account_id=account_id,
    )
    if result.ok:
        await execute(
            "UPDATE leads SET application_sent_at = NOW() WHERE id = $1", lead["id"]
        )
    return result


# --------------------------------------------------------------------------- #
# Test send — preview the writer against a realistic sample company
# --------------------------------------------------------------------------- #
_SAMPLE_LEAD = {
    "id": 0,
    "business_name": "Northwind Apps",
    "website": "https://northwindapps.example",
    "business_type": "software company",
    "city": "Berlin",
    "country": "Germany",
}
_SAMPLE_ANALYSIS = {
    "analyst_brief": {
        "executive_summary": (
            "Northwind Apps is a product studio building React Native mobile "
            "apps and web dashboards for European startups in fintech and health."
        ),
        "positioning_read": "Design-led engineering with fast, reliable delivery.",
    },
    "opportunities": [
        {"title": "Scaling the mobile platform"},
        {"title": "Improving release reliability"},
    ],
    "problems": [{"title": "Limited senior backend capacity"}],
}


async def send_test_application(account_id: int, to_email: Optional[str] = None) -> dict:
    """Generate a cover letter for a sample software company and email it
    (CV attached) to ``to_email`` — defaulting to the account's own inbox — so
    the user can see exactly how the writer reads. Stamps nothing. Returns the
    generated subject/body even if the SMTP send fails, so it's always visible.
    """
    cv = await email_accounts.get_cv(account_id)
    if not await email_accounts.is_personal_with_cv(account_id) or not cv:
        raise ValueError("Pick a personal account that has a CV uploaded.")

    to = (to_email or "").strip()
    if not to:
        smtp = await email_accounts.resolve_smtp_cfg(account_id)
        to = smtp["email"]

    letter = await draft_cover_letter(_SAMPLE_LEAD, _SAMPLE_ANALYSIS, cv["text"])
    signature = await signatures.resolve_for_account(account_id)
    attachment = mailer.Attachment(filename=cv["filename"], content=cv["file"])
    result = await mailer.send_manual_email(
        to=to,
        subject=f"[TEST] {letter['subject']}",
        body=letter["body"],
        attachments=[attachment],
        signature=signature,
        use_signature=True,
        account_id=account_id,
    )
    return {
        "ok": result.ok,
        "error": result.error,
        "to": to,
        "subject": letter["subject"],
        "body": letter["body"],
    }


# --------------------------------------------------------------------------- #
# Bulk apply job (in-memory registry, mirrors bulk_status_sender)
# --------------------------------------------------------------------------- #
JOBS: dict[str, "BulkApplyJob"] = {}


class BulkApplyJob:
    def __init__(self, account_id: int, rate_per_min: int):
        self.id = secrets.token_urlsafe(9)
        self.account_id = account_id
        self.rate_per_min = max(1, int(rate_per_min or 20))
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.status = "queued"  # queued | running | done | cancelled | failed
        self.matching = 0
        self.sent = 0
        self.failed = 0
        self.current_lead: Optional[str] = None
        self.log: deque[dict] = deque(maxlen=300)
        self._seq = 0
        self.task: Optional[asyncio.Task] = None

    def append_log(self, level: str, msg: str) -> None:
        self._seq += 1
        self.log.append({"seq": self._seq, "level": level, "msg": msg})

    def to_dict(self, since_seq: int = 0) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "matching": self.matching,
            "sent": self.sent,
            "failed": self.failed,
            "current_lead": self.current_lead,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "log": [ln for ln in self.log if ln["seq"] > since_seq],
            "log_head_seq": self._seq,
        }


def get_job(job_id: str) -> Optional[BulkApplyJob]:
    return JOBS.get(job_id)


def cancel_job(job_id: str) -> bool:
    job = JOBS.get(job_id)
    if not job or not job.task or job.task.done():
        return False
    job.task.cancel()
    job.append_log("warn", "Cancellation requested.")
    return True


async def _run_bulk(job: BulkApplyJob) -> None:
    job.status = "running"
    cv = await email_accounts.get_cv(job.account_id)
    if not await email_accounts.is_personal_with_cv(job.account_id) or not cv:
        job.status = "failed"
        job.finished_at = time.time()
        job.append_log("err", "Account is not a personal account with a CV.")
        return

    signature = await signatures.resolve_for_account(job.account_id)
    leads = await fetch_all(
        f"SELECT id, business_name, website, business_type, city, email "
        f"FROM leads WHERE {_ELIGIBLE_WHERE} ORDER BY id ASC"
    )
    job.matching = len(leads)
    if not leads:
        job.status = "done"
        job.finished_at = time.time()
        job.append_log("info", "No eligible software leads to apply to.")
        return

    base_delay = 60.0 / job.rate_per_min
    for lead in leads:
        if job.task and job.task.cancelled():
            break
        job.current_lead = lead["business_name"]
        try:
            analysis = await _latest_analysis(lead["id"])
            letter = await draft_cover_letter(lead, analysis, cv["text"])
            result = await send_application(
                lead=lead, account_id=job.account_id,
                subject=letter["subject"], body=letter["body"],
                cv=cv, signature=signature,
            )
            if result.ok:
                job.sent += 1
                job.append_log("info", f"Applied to {lead['business_name']}")
            else:
                job.failed += 1
                job.append_log("err", f"{lead['business_name']}: {result.error}")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            job.failed += 1
            job.append_log("err", f"{lead['business_name']}: {e}")
        await asyncio.sleep(base_delay)

    job.status = "cancelled" if (job.task and job.task.cancelled()) else "done"
    job.finished_at = time.time()
    job.current_lead = None
    job.append_log("info", f"Finished: {job.sent} applied, {job.failed} failed.")


def spawn_bulk_apply(account_id: int, rate_per_min: int = 20) -> BulkApplyJob:
    job = BulkApplyJob(account_id=account_id, rate_per_min=rate_per_min)
    JOBS[job.id] = job
    job.task = asyncio.create_task(_run_bulk(job))
    return job

"""
EluInstnt — Deliverability / Inbox Health
==========================================
The single biggest lever on cold-outreach results in 2026 is whether the email
lands in the inbox at all. Industry data: fixing *infrastructure* (auth + list
hygiene) moves deliverability +30-50 points; tweaking copy moves it 0-5. This
module gives the app three concrete, no-extra-dependency deliverability tools:

1. ``check_domain_auth(domain)``  — verifies SPF, DKIM and DMARC are present and
   sane, via DNS-over-HTTPS (Google's resolver over httpx — no system resolver
   or dnspython needed). Microsoft now *rejects* mail failing these; Google and
   Yahoo throttle it. This tells the user exactly what to fix.

2. ``score_email(subject, body)`` — a deterministic "inbox-friendliness" score
   (0-100, higher is better) based on the structural patterns spam filters
   actually weigh in 2026 (all-caps, !!!, link count, fake Re:, missing
   opt-out, length), with a specific fix for every issue found.

3. Suppression list — hard-bounced / opted-out addresses we must never email
   again (protecting sender reputation). Helpers here; the senders enforce it.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import httpx

from db.connection import execute, execute_returning, fetch_all, fetch_one

log = logging.getLogger("eluinstnt.deliverability")

_DOH_URL = "https://dns.google/resolve"

# DKIM selectors vary per provider; we can't know which one the user set, so we
# probe the common ones. A hit on any confirms DKIM is published.
_COMMON_DKIM_SELECTORS = [
    "google", "default", "selector1", "selector2", "k1", "k2",
    "dkim", "mail", "s1", "s2", "smtp", "mandrill", "mxvault",
]


# --------------------------------------------------------------------------- #
# DNS-over-HTTPS helpers
# --------------------------------------------------------------------------- #
async def _txt_records(name: str) -> list[str]:
    """Return all TXT records for ``name`` (joined + unquoted). [] on failure."""
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                _DOH_URL,
                params={"name": name, "type": "TXT"},
                headers={"accept": "application/dns-json"},
            )
        if r.status_code != 200:
            return []
        data = r.json()
    except Exception as e:  # noqa: BLE001
        log.debug("[deliverability] DoH lookup failed for %s: %s", name, e)
        return []

    out: list[str] = []
    for ans in data.get("Answer", []) or []:
        raw = str(ans.get("data", "")).strip()
        # TXT answers come quoted, and long ones arrive as "part1" "part2".
        parts = re.findall(r'"([^"]*)"', raw)
        joined = "".join(parts) if parts else raw.strip('"')
        if joined:
            out.append(joined)
    return out


def _status(state: str, title: str, detail: str, fix: str = "") -> dict:
    """state ∈ {'pass','warn','fail'}."""
    return {"state": state, "title": title, "detail": detail, "fix": fix}


async def _check_spf(domain: str) -> dict:
    records = await _txt_records(domain)
    spf = [r for r in records if r.lower().startswith("v=spf1")]
    if not spf:
        return _status(
            "fail", "SPF", "No SPF record found.",
            "Add a DNS TXT record at your domain like: "
            "v=spf1 include:_spf.google.com ~all (for Gmail/Workspace).",
        )
    if len(spf) > 1:
        return _status(
            "fail", "SPF", "Multiple SPF records found — only one is allowed.",
            "Merge them into a single v=spf1 record. Two SPF records make SPF "
            "fail entirely.",
        )
    rec = spf[0]
    if "+all" in rec.replace(" ", ""):
        return _status(
            "warn", "SPF", "SPF ends with +all, which authorizes anyone to send.",
            "Change +all to ~all (softfail) or -all (hardfail).",
        )
    return _status("pass", "SPF", "SPF record present and well-formed.")


async def _check_dmarc(domain: str) -> dict:
    records = await _txt_records(f"_dmarc.{domain}")
    dmarc = [r for r in records if r.lower().startswith("v=dmarc1")]
    if not dmarc:
        return _status(
            "fail", "DMARC", "No DMARC record found.",
            "Add a TXT record at _dmarc.%s like: "
            "v=DMARC1; p=quarantine; rua=mailto:you@%s (start with p=quarantine, "
            "move to p=reject once confident)." % (domain, domain),
        )
    rec = dmarc[0]
    m = re.search(r"\bp\s*=\s*(none|quarantine|reject)", rec, re.I)
    policy = (m.group(1).lower() if m else "none")
    if policy == "none":
        return _status(
            "warn", "DMARC",
            "DMARC exists but policy is p=none (monitor only) — providers treat "
            "this as a weak signal.",
            "Once your SPF/DKIM pass, upgrade to p=quarantine, then p=reject.",
        )
    return _status("pass", "DMARC", f"DMARC present with enforcing policy (p={policy}).")


async def _check_dkim(domain: str) -> dict:
    for sel in _COMMON_DKIM_SELECTORS:
        records = await _txt_records(f"{sel}._domainkey.{domain}")
        for r in records:
            low = r.lower()
            if "v=dkim1" in low or "k=rsa" in low or "p=" in low:
                return _status(
                    "pass", "DKIM",
                    f"DKIM key found (selector '{sel}').",
                )
    return _status(
        "warn", "DKIM",
        "Could not find a DKIM key on the common selectors. It may use a custom "
        "selector, or DKIM isn't set up.",
        "In Gmail/Workspace: Admin → Apps → Gmail → Authenticate email → turn on "
        "DKIM and publish the TXT record it gives you.",
    )


def _overall(checks: list[dict]) -> str:
    states = {c["state"] for c in checks}
    if "fail" in states:
        return "fail"
    if "warn" in states:
        return "warn"
    return "pass"


async def check_domain_auth(domain: str) -> dict:
    """Run SPF/DKIM/DMARC checks for a sending domain. Never raises."""
    domain = (domain or "").strip().lower()
    # Accept a full email and extract the domain.
    if "@" in domain:
        domain = domain.split("@", 1)[1]
    domain = domain.strip(". ")
    if not domain or "." not in domain:
        return {"domain": domain, "overall": "fail",
                "checks": [_status("fail", "Domain", "Not a valid domain.", "")]}

    spf = await _check_spf(domain)
    dkim = await _check_dkim(domain)
    dmarc = await _check_dmarc(domain)
    checks = [spf, dkim, dmarc]
    return {"domain": domain, "overall": _overall(checks), "checks": checks}


# --------------------------------------------------------------------------- #
# Inbox-friendliness scorer (structural, per 2026 spam-filter behavior)
# --------------------------------------------------------------------------- #
_URL_RE = re.compile(r"https?://", re.I)
_CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
# A small, high-signal set. Modern filters weigh patterns far more than words,
# so these carry only light penalties.
_SPAMMY_WORDS = {
    "free", "guarantee", "guaranteed", "100%", "risk-free", "act now",
    "limited time", "buy now", "cash", "winner", "congratulations",
    "click here", "order now", "cheap", "discount", "earn money",
}
_OPTOUT_HINTS = ("unsubscribe", "opt out", "opt-out", "reply stop",
                 "no longer wish", "let me know if you'd rather not",
                 "not interested, just reply")


def score_email(subject: str, body: str) -> dict:
    """Return {score, rating, issues:[{severity,title,fix}]}.

    Score is 0-100 where HIGHER = more likely to reach the inbox. Penalties are
    weighted by how much 2026 spam filters actually care (structure >> words).
    """
    subject = subject or ""
    body = body or ""
    issues: list[dict] = []
    score = 100

    def penalize(points: int, severity: str, title: str, fix: str) -> None:
        nonlocal score
        score -= points
        issues.append({"severity": severity, "title": title, "fix": fix})

    # ---- Subject line ----
    s = subject.strip()
    if not s:
        penalize(25, "high", "Empty subject line",
                 "Add a short, specific 3-7 word subject.")
    else:
        if len(s) > 60:
            penalize(6, "low", "Subject is long (>60 chars)",
                     "Trim to 3-7 words / under ~50 characters — short subjects open better.")
        if _CAPS_WORD_RE.search(s):
            penalize(12, "high", "ALL-CAPS word in subject",
                     "Avoid shouting words like FREE/URGENT — a top spam signal.")
        if s.count("!") >= 1:
            penalize(10, "high", "Exclamation mark in subject",
                     "Remove '!' from the subject; it strongly correlates with spam.")
        if re.match(r"\s*(re|fwd)\s*:", s, re.I):
            penalize(14, "high", "Fake 'Re:'/'Fwd:' in subject",
                     "Don't fake a reply prefix on a first-touch email — filters and "
                     "people both penalize it.")

    # ---- Body ----
    b = body.strip()
    words = re.findall(r"\S+", b)
    wc = len(words)
    links = len(_URL_RE.findall(b))

    if wc == 0:
        penalize(30, "high", "Empty body", "Write a short, personal message.")
    elif wc > 200:
        penalize(6, "low", f"Body is long ({wc} words)",
                 "Cold emails under ~80 words get more replies and look less like a blast.")
    elif wc < 12:
        penalize(4, "low", "Body is very short",
                 "Give one clear sentence of value and one ask.")

    if links >= 3:
        penalize(16, "high", f"{links} links in the body",
                 "Use 0-1 links in a cold email. 3+ links is a strong spam trigger.")
    elif links == 2:
        penalize(6, "med", "2 links in the body",
                 "Cut to a single link if you can.")

    caps_words = _CAPS_WORD_RE.findall(b)
    if len(caps_words) >= 2:
        penalize(8, "med", "Multiple ALL-CAPS words in body",
                 "Write normally; avoid all-caps emphasis.")
    if "!!" in b or b.count("!") >= 3:
        penalize(8, "med", "Excessive exclamation marks",
                 "Use at most one '!' in the whole email.")

    low_body = (subject + " " + body).lower()
    hits = sorted({w for w in _SPAMMY_WORDS if w in low_body})
    if hits:
        penalize(min(10, 2 * len(hits)), "low",
                 f"Spammy phrases: {', '.join(hits[:5])}",
                 "Rephrase these in plain, specific language.")

    if not any(h in body.lower() for h in _OPTOUT_HINTS):
        penalize(8, "med", "No opt-out line",
                 "Add a soft opt-out, e.g. 'If this isn't relevant, just reply and "
                 "I'll leave you alone.' — expected by 2026 sender rules.")

    score = max(0, min(100, score))
    rating = "great" if score >= 85 else "ok" if score >= 65 else "risky"
    # Sort issues high → low severity for display.
    order = {"high": 0, "med": 1, "low": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return {"score": score, "rating": rating, "issues": issues}


# --------------------------------------------------------------------------- #
# Suppression list (hard bounces + opt-outs — never email again)
# --------------------------------------------------------------------------- #
def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


async def is_suppressed(email: str) -> bool:
    e = _norm_email(email)
    if not e:
        return False
    row = await fetch_one("SELECT 1 FROM suppressed_recipients WHERE email=$1", e)
    return bool(row)


async def suppress(email: str, reason: str = "bounce") -> bool:
    """Add an address to the permanent suppression list (idempotent)."""
    e = _norm_email(email)
    if not e or "@" not in e:
        return False
    await execute(
        """
        INSERT INTO suppressed_recipients (email, reason)
        VALUES ($1, $2)
        ON CONFLICT (email) DO NOTHING
        """,
        e, reason,
    )
    log.info("[deliverability] suppressed %s (%s)", e, reason)
    return True


async def unsuppress(email: str) -> bool:
    row = await execute_returning(
        "DELETE FROM suppressed_recipients WHERE email=$1 RETURNING email",
        _norm_email(email),
    )
    return bool(row)


async def list_suppressions(limit: int = 200) -> list[dict]:
    rows = await fetch_all(
        """
        SELECT email, reason, created_at
        FROM suppressed_recipients
        ORDER BY created_at DESC
        LIMIT $1
        """,
        limit,
    )
    out = []
    for r in rows:
        d = dict(r)
        if d.get("created_at") is not None:
            d["created_at"] = d["created_at"].isoformat()
        out.append(d)
    return out


async def bounce_stats() -> dict:
    """Suppression count + recent bounce rate (last 30 days of sends)."""
    sup = await fetch_one("SELECT COUNT(*)::int AS n FROM suppressed_recipients")
    sent = await fetch_one(
        """
        SELECT
            COUNT(*) FILTER (WHERE status IN ('sent','opened','replied','bounced'))::int AS sent,
            COUNT(*) FILTER (WHERE status = 'bounced')::int AS bounced
        FROM emails
        WHERE sent_at >= NOW() - INTERVAL '30 days'
        """
    )
    sent_n = int((sent or {}).get("sent", 0) or 0)
    bounced_n = int((sent or {}).get("bounced", 0) or 0)
    rate = round(100 * bounced_n / sent_n, 2) if sent_n else 0.0
    return {
        "suppressed": int((sup or {}).get("n", 0) or 0),
        "sent_30d": sent_n,
        "bounced_30d": bounced_n,
        "bounce_rate_pct": rate,
        # Google starts suppressing inbox placement above ~2%.
        "danger": rate >= 2.0,
        "warn": 1.0 <= rate < 2.0,
    }

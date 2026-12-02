"""
EluInstnt — Website crawler + analyzer
========================================
Stage 2 of the pipeline. For each lead with a website:

1.  Fetch the homepage + up to 4 high-value internal pages (contact, pricing,
    case studies, about, services — prioritized by URL/topic, not just order).
2.  Extract visible text with BeautifulSoup (no JS execution — httpx, not Playwright).
    Playwright is overkill for 95% of small-business sites and would cost us the
    RAM budget on an 8GB M2.
3.  Run structured analysis (senior business analyst grade when Ollama is up):
    - JSON: analyst_brief (executive summary, positioning, ICP, hook) plus
      problems/opportunities with category, impact, and on-site evidence.
    - If Ollama is down, a heuristic rule-set + thin brief stub.
4.  INSERT INTO website_analysis and bump pipeline_runs.leads_analyzed.

All network I/O is bounded by strict timeouts so one slow site cannot stall
the whole run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from workers import ollama_client

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Apple Silicon Mac OS X 14_0) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
# Browser-like headers: many WAFs block bare User-Agent; no ``br`` (httpx
# 0.27 decodes gzip/deflate only).
_FETCH_HEADERS: dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "DNT": "1",
}
FETCH_TIMEOUT = httpx.Timeout(12.0, connect=5.0)
# Homepage + up to N-1 internal links (sorted by business value).
MAX_PAGES = 5
MAX_BYTES = 500_000     # 500 KB per page
# Enough context for a serious BA read (multi-page, still bounded).
MAX_CONTENT_CHARS = 14_000

INTERESTING_LINK_HINTS = re.compile(
    r"(about|our story|mission|team|who we|"
    r"services?|solutions?|what we do|industries?|"
    r"contact|get in touch|locations?|"
    r"pricing|quote|"
    r"work|portfolio|case stud|project|"
    r"testimonial|review|client|"
    r"book|appointments?|schedule|"
    r"blog|news|"
    r"faq|process|how we)",
    re.IGNORECASE,
)

# Score follow links so we hit contact and proof pages before random blog.
_LINK_SCORES: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"contact|get-in|book|schedul|appoint", re.I), 14),
    (re.compile(r"pricing|quote|fee", re.I), 13),
    (re.compile(r"testimonial|review|case[-_ ]?stud|client|success", re.I), 12),
    (re.compile(r"portfolio|our[-_ ]?work|projects?", re.I), 11),
    (re.compile(r"about|our[-_ ]?story|mission|team|who[-_ ]?we|leadership", re.I), 9),
    (re.compile(r"service|solutions?|industries?|offering", re.I), 8),
    (re.compile(r"faq|process|method", re.I), 5),
    (re.compile(r"blog|news|article|insight", re.I), 2),
]


def _link_fetch_priority(url: str) -> int:
    s = 0
    u = (url or "").lower()
    for pat, w in _LINK_SCORES:
        if pat.search(u):
            s = max(s, w)
    return s


# --------------------------------------------------------------------------- #
# Data shape
# --------------------------------------------------------------------------- #
@dataclass
class Analysis:
    pages_crawled: list[str]
    problems: list[dict]        # [{title, description, ... optional keys}]
    opportunities: list[dict]  # [{title, description, ... optional keys}]
    raw_content: str
    source: str                 # 'ollama' | 'heuristic' | 'empty'
    # Executive-level synthesis (Ollama) or a thin heuristic stub.
    analyst_brief: Optional[dict] = None
    # Contact info scraped from the crawled pages. Used by the pipeline
    # to backfill lead records when OSM didn't carry a phone/email tag.
    extracted_emails: list[str] = field(default_factory=list)
    extracted_phones: list[str] = field(default_factory=list)
    # Social profile URLs found on the site (keys: company_linkedin,
    # linkedin_url, facebook_url, twitter_url). Used to fill CRM columns.
    extracted_socials: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Crawl
# --------------------------------------------------------------------------- #
def _same_origin(a: str, b: str) -> bool:
    try:
        return urlparse(a).netloc.lower() == urlparse(b).netloc.lower()
    except Exception:  # noqa: BLE001
        return False


def _extract_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    text = soup.get_text(separator=" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text


def _pick_internal_links(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    picks: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(base_url, href)
        if not _same_origin(base_url, absolute):
            continue
        if absolute in seen:
            continue
        label = (a.get_text() or "") + " " + absolute
        if INTERESTING_LINK_HINTS.search(label):
            seen.add(absolute)
            picks.append(absolute)
        if len(picks) >= 24:
            break
    return picks


async def _fetch(client: httpx.AsyncClient, url: str) -> Optional[str]:
    try:
        resp = await client.get(url)
        if resp.status_code >= 400:
            return None
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "text" not in ctype:
            return None
        text = resp.text
        if len(text) > MAX_BYTES:
            text = text[:MAX_BYTES]
        return text
    except Exception:  # noqa: BLE001
        return None


_HTML_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Match reasonably-formatted phone numbers with optional country code.
# Must contain 7+ digits total to avoid picking up postal codes or IDs.
_HTML_PHONE_RE = re.compile(r"\+?\d[\d\s().\-/]{6,}\d")


def _extract_contacts_from_html(html: str) -> tuple[list[str], list[str]]:
    """Pull mailto: / tel: anchors AND free-text regex matches from a page.

    Anchor-derived values are strongly preferred (they're explicitly marked
    by the site as a contact), so we return them first.
    """
    emails: list[str] = []
    phones: list[str] = []
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        soup = None

    if soup is not None:
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href.lower().startswith("mailto:"):
                addr = href[7:].split("?", 1)[0].strip()
                if addr and addr.lower() not in seen_emails:
                    seen_emails.add(addr.lower())
                    emails.append(addr)
            elif href.lower().startswith("tel:"):
                num = href[4:].strip()
                norm = re.sub(r"\s+", " ", num)
                if norm and norm not in seen_phones:
                    seen_phones.add(norm)
                    phones.append(norm)

    # Fall back to free-text regex over the full HTML so we also catch
    # "Call us at 555-123-4567" type patterns rendered as plain text.
    for m in _HTML_EMAIL_RE.findall(html):
        key = m.lower()
        if key in seen_emails:
            continue
        # Skip obvious asset filenames / tracking pixels.
        if m.endswith((".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp")):
            continue
        seen_emails.add(key)
        emails.append(m)

    for m in _HTML_PHONE_RE.findall(html):
        norm = re.sub(r"\s+", " ", m.strip())
        digits = re.sub(r"\D", "", norm)
        if len(digits) < 7 or len(digits) > 15:
            continue
        if norm in seen_phones:
            continue
        seen_phones.add(norm)
        phones.append(norm)

    return emails[:5], phones[:5]


# Social profile links live in nearly every site's header/footer. We grab the
# first good match per network so leads sync to the CRM's social columns.
_SOCIAL_PATTERNS: dict[str, re.Pattern[str]] = {
    "company_linkedin": re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/(company|school)/[^\s\"'<>]+", re.I),
    "linkedin_url":     re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/in/[^\s\"'<>]+", re.I),
    "facebook_url":     re.compile(r"https?://([a-z]{2,3}\.)?facebook\.com/[^\s\"'<>]+", re.I),
    "twitter_url":      re.compile(r"https?://(twitter\.com|x\.com)/[^\s\"'<>]+", re.I),
}
# Generic share/intent/login URLs that aren't the business's own profile.
_SOCIAL_NOISE = re.compile(
    r"/(sharer|share|intent|dialog|plugins|login|signup|home|tr\?|help|policies|"
    r"privacy|hashtag)\b|/(profile\.php\?id=0)\b", re.I,
)


def _extract_socials_from_html(html: str) -> dict[str, str]:
    """Best-effort: pull the business's social profile URLs from a page."""
    out: dict[str, str] = {}
    if not html:
        return out
    for key, pat in _SOCIAL_PATTERNS.items():
        for m in pat.finditer(html):
            url = m.group(0).rstrip('".,)\'')
            if _SOCIAL_NOISE.search(url):
                continue
            out[key] = url
            break
    return out


async def crawl_site(
    url: str,
) -> tuple[list[str], str, list[str], list[str], dict[str, str]]:
    """Crawl a small handful of pages.

    Returns ``(urls_fetched, combined_text, emails, phones, socials)``. The
    contact + social extractions are best-effort, used to backfill leads that
    lacked OSM tags and to fill the CRM's social columns.
    """
    if not url:
        return [], "", [], [], {}
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    pages_fetched: list[str] = []
    parts: list[str] = []
    emails: list[str] = []
    phones: list[str] = []
    socials: dict[str, str] = {}
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()

    def _merge_contacts(found_emails: list[str], found_phones: list[str]) -> None:
        for e in found_emails:
            k = e.lower()
            if k not in seen_emails:
                seen_emails.add(k)
                emails.append(e)
        for p in found_phones:
            if p not in seen_phones:
                seen_phones.add(p)
                phones.append(p)

    def _merge_socials(found: dict[str, str]) -> None:
        for k, v in found.items():
            socials.setdefault(k, v)  # first match per network wins

    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT,
        follow_redirects=True,
        headers=_FETCH_HEADERS,
    ) as client:
        homepage_html = await _fetch(client, url)
        if not homepage_html:
            return [], "", [], [], {}
        pages_fetched.append(url)
        parts.append(_extract_text(homepage_html))
        _merge_contacts(*_extract_contacts_from_html(homepage_html))
        _merge_socials(_extract_socials_from_html(homepage_html))

        candidates = _pick_internal_links(homepage_html, url)
        # Contact / pricing / proof pages first (WAF-friendly fetch order).
        candidates.sort(key=_link_fetch_priority, reverse=True)
        for candidate in candidates:
            if len(pages_fetched) >= MAX_PAGES:
                break
            html = await _fetch(client, candidate)
            if not html:
                continue
            pages_fetched.append(candidate)
            parts.append(_extract_text(html))
            _merge_contacts(*_extract_contacts_from_html(html))
            _merge_socials(_extract_socials_from_html(html))

    combined = "\n\n".join(p for p in parts if p).strip()
    if len(combined) > MAX_CONTENT_CHARS:
        combined = combined[:MAX_CONTENT_CHARS]
    return pages_fetched, combined, emails, phones, socials


# --------------------------------------------------------------------------- #
# Analysis strategies
# --------------------------------------------------------------------------- #
_ANALYZE_SYSTEM = (
    "You are a senior business analyst and digital strategist (ex-consulting "
    "+ growth operator). You run websites like a diligence memo: implied ICP, "
    "funnel, differentiation, unit economics of attention (clarity, trust, "
    "conversion), and operational red flags. You think in "
    "hypothesis → on-page evidence → business implication. Prefer fewer, "
    "sharper points over generic laundry lists. "
    "You write in crisp business English; no marketing fluff, no fake metrics, "
    "no claims you cannot ground in the provided text. You return only valid "
    "JSON with the exact schema. When data is missing, state "
    "'not visible in provided copy' in that field — never fabricate case "
    "studies, revenue, or client names."
)


def _analyze_prompt(business_name: str, business_type: str, content: str) -> str:
    return (
        f'Context\n'
        f'- Business name: {business_name}\n'
        f'- Stated / inferred vertical: {business_type}\n'
        f'- Source: text from crawled public HTML (multiple pages, may be truncated).\n\n'
        f"SITE COPY\n---\n{content}\n---\n\n"
        "Return ONLY JSON (no markdown fences) with this exact structure:\n"
        "{\n"
        '  "analyst_brief": {\n'
        '    "executive_summary": "2-4 sentences: bottom-line read — what they are building online, the largest revenue or trust leak, the single most leveraged fix.",\n'
        '    "situation": "1-3 sentences: maturity pattern (e.g. product-led vs brochure site, local vs national, lead-gen vs e-com).",\n'
        '    "strengths": "1-2 things that are genuinely working, with evidence; if none, say so.",\n'
        '    "positioning_read": "Intended brand vs. what a skeptical buyer can verify; generic substitutes buyers might choose instead.",\n'
        '    "differentiation_clarity": "Is the wedge obvious in 5 seconds? Claim vs. proof. Name competitors only if the site does.",\n'
        '    "icp_signal": "Who the site is for; unknown if not inferable.",\n'
        '    "trust_and_conversion": "One paragraph: trust stack (logos, reviews, team, address, security, policies) and where the funnel or next step is weak.",\n'
        '    "key_gaps": "2-5 gap clauses separated by — (messaging, proof, CTA, speed, content depth, etc.).",\n'
        '    "next_best_action": "One specific next move that maximizes business outcome (not generic ‘improve SEO’).",\n'
        '    "risk_notes": "Compliance, privacy, or credibility risks suggested by the copy; or state none visible if not.",\n'
        '    "recommended_outreach_angle": "A peer-credible first line a human could only write after actually reading; zero flattery."\n'
        "  },\n"
        '  "problems": [ exactly 4 objects, worst first — each object:\n'
        "    {\n"
        '      "title", "description", "category" (positioning|trust|content|conversion|technical|operations|other), '
        '      "impact" (high|medium|low), "severity" (integer 1-5, 5 = most damaging, align with list order), '
        '      "evidence" (quote or not visible in provided copy)\n'
        "    }\n"
        "  ],\n"
        f'  "opportunities": [ exactly 4 objects, best leverage first for a {business_type} operator — each object:\n'
        "    {\n"
        '      "title", "description", "category", "time_horizon" (quick_win|medium_term|strategic), "evidence"\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "Rubric: steel-man once (what a smart team might have been optimizing for), "
        "then diagnose. A partner-level memo is right, not just a bug list. "
        "If the site is strong, your problems should be 'next horizon' (scale, CRO, "
        "experiment velocity), not contrived.\n"
    )


async def analyze_with_ollama(
    business_name: str, business_type: str, content: str
) -> Optional[tuple[list[dict], list[dict], Optional[dict]]]:
    if not content.strip():
        return None
    data = await ollama_client.generate_json(
        _analyze_prompt(business_name, business_type, content),
        system=_ANALYZE_SYSTEM,
        temperature=0.32,
        timeout=150.0,
    )
    if not data:
        return None
    problems = _sort_problems(_coerce_items(data.get("problems"), max_n=4))
    opportunities = _sort_opportunities(
        _coerce_items(data.get("opportunities"), max_n=4)
    )
    brief = _coerce_brief(data.get("analyst_brief"))
    if not problems and not opportunities:
        return None
    return problems, opportunities, brief


def _coerce_brief(raw) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    keys = (
        "executive_summary",
        "situation",
        "strengths",
        "positioning_read",
        "differentiation_clarity",
        "icp_signal",
        "trust_and_conversion",
        "key_gaps",
        "next_best_action",
        "risk_notes",
        "recommended_outreach_angle",
    )
    out: dict[str, str] = {}
    for k in keys:
        v = raw.get(k)
        if v is not None and str(v).strip():
            out[k] = str(v).strip()[:2000]
    return out or None


_IMPACT_RANK = {"high": 3, "medium": 2, "low": 1, "": 0}
_HORIZON_RANK = {"quick_win": 3, "medium_term": 2, "strategic": 1, "": 0}


def _sort_problems(items: list[dict]) -> list[dict]:
    def key(p: dict) -> tuple[int, int]:
        im = _IMPACT_RANK.get(str(p.get("impact", "")).lower().strip(), 0)
        try:
            sev = int(p.get("severity", 0) or 0)
        except (TypeError, ValueError):
            sev = 0
        sev = max(0, min(5, sev))
        return (im, sev)

    return sorted(items, key=key, reverse=True)


def _sort_opportunities(items: list[dict]) -> list[dict]:
    def key(o: dict) -> int:
        return _HORIZON_RANK.get(str(o.get("time_horizon", "")).lower().strip(), 0)

    return sorted(items, key=key, reverse=True)


def _coerce_items(raw, *, max_n: int = 4) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if isinstance(item, dict):
            t = str(item.get("title") or "").strip()
            d = str(item.get("description") or "").strip()
            if t or d:
                row: dict = {"title": t[:120], "description": d[:1200]}
                for opt in ("category", "impact", "time_horizon", "evidence"):
                    v = item.get(opt)
                    if v is not None and str(v).strip():
                        row[opt] = str(v).strip()[:500]
                sv = item.get("severity")
                if sv is not None and str(sv).strip():
                    try:
                        row["severity"] = max(1, min(5, int(sv)))
                    except (TypeError, ValueError):
                        pass
                out.append(row)
        elif isinstance(item, str):
            out.append({"title": item[:120], "description": ""})
    return out[:max_n]


# --------------------------------------------------------------------------- #
# Heuristic fallback (runs when Ollama is unavailable OR content is empty)
# --------------------------------------------------------------------------- #
_CONTACT_RE = re.compile(r"(contact|email|phone|call|book)", re.IGNORECASE)
_SOCIAL_RE = re.compile(r"(facebook\.com|instagram\.com|linkedin\.com|twitter\.com|x\.com)", re.IGNORECASE)
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_CTA_RE = re.compile(r"(free quote|get a quote|book now|schedule|call today|request)", re.IGNORECASE)


def _heuristic_brief(
    business_name: str,
    business_type: str,
    *,
    site_ok: bool,
    word_count: int,
) -> dict:
    """Stub analyst brief when the LLM is unavailable (still useful in UI + writer)."""
    if not site_ok:
        return {
            "executive_summary": (
                f"We could not load a public page for {business_name}. Any strategic read "
                "is suspended until the site is reachable — treat this as a delivery risk."
            ),
            "situation": "No crawlable copy; positioning and ICP cannot be assessed.",
            "strengths": "Not assessable without pages.",
            "positioning_read": "Unknown — no content.",
            "differentiation_clarity": "Unknown.",
            "icp_signal": "Unknown",
            "trust_and_conversion": "Unknown.",
            "key_gaps": "No live site to evaluate —",
            "next_best_action": "Restore a reachable, HTTPS website before investing in CRO or ads.",
            "risk_notes": "Unknown — no live copy to review.",
            "recommended_outreach_angle": (
                f"Mention the unreachable or missing site and offer a quick technical "
                f"or positioning review once {business_name} is back online."
            ),
        }
    return {
        "executive_summary": (
            f"Heuristic pass on {business_name} ({business_type}): ~{word_count} words on-page. "
            f"Enabling the full LLM adds diligence-grade positioning, funnel, and proof analysis."
        ),
        "situation": "Rule-based only — no narrative business model; see flags below.",
        "strengths": "Not fully assessed without the strategic model; word count and structure looked at only.",
        "positioning_read": "Not inferred (LLM off). Scan problem/opportunity titles for pattern signals.",
        "differentiation_clarity": "Not inferable in detail without LLM; expect generic if copy is thin.",
        "icp_signal": "not visible in provided copy" if word_count < 200 else "Unclear from thin signals alone.",
        "trust_and_conversion": "Heuristic: contact clarity, CTA, social links, and phone/email presence only.",
        "key_gaps": "Trust, contact clarity, and primary CTA — see listed items —",
        "next_best_action": "If word count is low, expand service-specific landing copy before paid traffic.",
        "risk_notes": "Heuristic: cannot spot legal or compliance copy gaps reliably without LLM.",
        "recommended_outreach_angle": (
            f"Open with a concrete on-page fact, then one measurable improvement a {business_type} owner would track."
        ),
    }


def heuristic_analysis(
    business_name: str,
    business_type: str,
    pages: list[str],
    content: str,
) -> tuple[list[dict], list[dict], dict]:
    lower = content.lower()
    problems: list[dict] = []
    opportunities: list[dict] = []

    if not pages:
        problems.append({
            "title": "Website unreachable",
            "description": "We could not load the business website — it may be down, blocking crawlers, or using a very slow host. Visitors likely hit the same friction.",
        })
        opportunities.append({
            "title": "Reliable hosting & basic SEO",
            "description": f"A fast, always-on site would let {business_name} capture the searches it's currently losing.",
        })
        b = _heuristic_brief(business_name, business_type, site_ok=False, word_count=0)
        return problems, opportunities, b

    word_count = len(content.split())

    if word_count < 250:
        problems.append({
            "title": "Thin site content",
            "description": f"Only ~{word_count} words of visible copy across the pages we crawled. Search engines and buyers both need more context than that.",
        })
    elif word_count > 6000:
        opportunities.append({
            "title": "Consolidate dense copy",
            "description": "The site has a lot of text but no obvious hierarchy. Tighter messaging would improve conversion.",
        })

    if not _CONTACT_RE.search(lower):
        problems.append({
            "title": "No clear contact path",
            "description": "The homepage doesn't surface an obvious way to get in touch — no visible contact link, phone, or booking CTA.",
        })
    if not _PHONE_RE.search(content):
        problems.append({
            "title": "No phone number on site",
            "description": "Phone-first businesses (home services, healthcare, legal) lose local leads without a click-to-call number above the fold.",
        })
    if not _EMAIL_RE.search(content):
        opportunities.append({
            "title": "Add a direct email or form",
            "description": "Prospects who prefer writing over calling currently have no way to reach you.",
        })
    if not _SOCIAL_RE.search(content):
        opportunities.append({
            "title": "Link social proof",
            "description": "Reviews, Google Business profile, and at least one social platform signal trust. We don't see any of those.",
        })
    if not _CTA_RE.search(lower):
        opportunities.append({
            "title": "Strong primary CTA",
            "description": f"A 'Book a {business_type or 'consultation'}' or 'Get a free quote' CTA would convert existing traffic better.",
        })
    if "https://" not in " ".join(pages):
        problems.append({
            "title": "No HTTPS",
            "description": "The site appears to be served over plain HTTP, which browsers now flag as 'Not secure'.",
        })

    if not re.search(
        r"privacy|terms of service|terms and conditions|cookie policy",
        lower,
    ):
        problems.append({
            "title": "No visible policy or trust footer",
            "description": (
                "We did not see privacy, terms, or cookie language in the crawled text. "
                "Many B2B and paid-media programs expect that baseline for trust and compliance."
            ),
        })
    if not re.search(
        r"testimonial|case stud|success stor|our clients|our customers",
        lower,
    ) and not _SOCIAL_RE.search(content):
        opportunities.append({
            "title": "Add proof: cases or reviews",
            "description": (
                "No case studies, testimonial block, or social proof surfaced in the crawl. "
                "B2B conversion often hinges on one named example or a reviews widget."
            ),
        })

    # Pad to at least 3 of each, cap at 4.
    while len(problems) < 3:
        problems.append({
            "title": "Generic messaging",
            "description": f"Nothing on the site clearly communicates what makes this {business_type or 'business'} different from its competitors.",
        })
    while len(opportunities) < 3:
        opportunities.append({
            "title": "Local SEO sweep",
            "description": f"Even small content and schema tweaks could push {business_name} higher on local '{business_type}' searches.",
        })

    b = _heuristic_brief(
        business_name, business_type, site_ok=True, word_count=word_count,
    )
    return problems[:4], opportunities[:4], b


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def analyze_lead(
    business_name: str,
    business_type: str,
    website: Optional[str],
) -> Analysis:
    """Crawl + analyze a lead. Always returns an Analysis (never raises)."""
    pages: list[str] = []
    content = ""
    emails: list[str] = []
    phones: list[str] = []
    socials: dict[str, str] = {}
    if website:
        try:
            pages, content, emails, phones, socials = await crawl_site(website)
        except Exception:  # noqa: BLE001
            pages, content, emails, phones, socials = [], "", [], [], {}

    via_ollama = await analyze_with_ollama(business_name, business_type, content) if content else None
    brief: Optional[dict] = None
    if via_ollama is not None:
        problems, opportunities, brief = via_ollama
        source = "ollama"
    else:
        problems, opportunities, brief = heuristic_analysis(
            business_name, business_type, pages, content
        )
        source = "heuristic" if pages else "empty"

    return Analysis(
        pages_crawled=pages,
        problems=problems,
        opportunities=opportunities,
        raw_content=content,
        source=source,
        analyst_brief=brief,
        extracted_emails=emails,
        extracted_phones=phones,
        extracted_socials=socials,
    )


def analysis_to_jsonb_args(a: Analysis) -> tuple[list, list, list, str, Optional[dict]]:
    """
    Return the positional arguments for inserting an Analysis row.
    The first three fields are JSONB columns — asyncpg's codec
    (registered in db/connection.py) handles encoding Python objects
    directly, so we pass lists, not pre-serialized JSON strings.
    """
    return (
        a.pages_crawled,
        a.problems,
        a.opportunities,
        a.raw_content or "",
        a.analyst_brief,
    )


def top_problem(a: Analysis) -> Optional[dict]:
    return a.problems[0] if a.problems else None

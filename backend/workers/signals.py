"""
EluInstnt — Intent / buying-signal detection
=============================================
The single biggest reply-rate lever after deliverability is *timing*:
reaching out with a reason you're emailing *now*. Signal-based outreach
reports far higher reply rates than untriggered cold (job-change-style
triggers ~3-5x; "we're hiring" / "just raised" openers consistently beat
generic), and the underlying data for the strongest signals is FREE.

This module detects three free, self-hostable signals per lead, all from
public sources, no API key, no paid data:

  1. HIRING   — the lead's own careers/jobs page (active roles = budget + pain,
                and for the job-search use case, a relevant open role is the
                single best moment to reach out).
  2. TECH     — the technologies their site runs (Wappalyzer-lite: framework,
                CMS, ecommerce, marketing/analytics tools) from HTML + headers.
  3. FUNDING/NEWS — recent funding / launch / expansion mentions via Google
                News RSS (no key).

Everything here is best-effort: every detector is wrapped so a fetch
failure / timeout / parse error yields no signal rather than raising. The
result is a small JSON blob stored on the lead, a 0-100 ``score`` for
ranking "hot" leads, and a ``top`` hook the email writer opens on.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Optional
from xml.etree import ElementTree as ET

import httpx

log = logging.getLogger("eluinstnt.signals")

_UA = "EluInstnt/1.0 (+local-lead-tool)"

# Careers/jobs page path hints, in priority order.
_CAREERS_PATHS = (
    "/careers", "/career", "/jobs", "/join", "/join-us", "/work-with-us",
    "/we-are-hiring", "/hiring", "/vacancies", "/opportunities", "/team/careers",
)
# Link text / href fragments that point at a careers page.
_CAREERS_LINK_RE = re.compile(
    r"career|jobs?|join[\s\-]?us|hiring|vacanc|we['’]?re hiring|open roles?|"
    r"open positions?|work with us", re.I
)
# Phrases that confirm a page is actually advertising open roles.
_HIRING_PROOF_RE = re.compile(
    r"we['’]?re hiring|now hiring|open (?:roles?|positions?)|join our team|"
    r"current openings?|view (?:all )?jobs|apply now|see open roles", re.I
)
# Job-title-ish keywords used to pull a few concrete role names out of a
# careers page so the email can name them.
_ROLE_RE = re.compile(
    r"\b("
    r"(?:senior |junior |lead |staff |principal |head of |vp of )?"
    r"(?:software |full[\s\-]?stack |front[\s\-]?end |back[\s\-]?end |mobile |ios |android |"
    r"react|node|python|data|ml|ai|devops|cloud|qa|security |product |project |"
    r"ux |ui |graphic |brand |marketing |growth |sales |account |customer )?"
    r"(?:engineer|developer|designer|manager|architect|scientist|analyst|"
    r"specialist|consultant|lead|director|recruiter|representative)"
    r")\b",
    re.I,
)

# Tech-stack signatures: display name -> substrings searched (lowercased) in
# the homepage HTML. A Wappalyzer-lite curated for B2B-relevant signals
# (what they build on + what they sell with).
_TECH_SIGNATURES: dict[str, tuple[str, ...]] = {
    "Shopify": ("cdn.shopify.com", "shopify.theme", "x-shopify"),
    "WooCommerce": ("woocommerce", "wp-content/plugins/woocommerce"),
    "WordPress": ("wp-content", "wp-includes", "/wp-json"),
    "Wix": ("static.wixstatic.com", "wix.com", "_wixcssimports"),
    "Squarespace": ("squarespace.com", "static1.squarespace"),
    "Webflow": ("assets.website-files.com", "webflow.js", "wf-domain"),
    "Framer": ("framerusercontent.com", "framer.com"),
    "Next.js": ("/_next/static", "__next_data__", "next/dist"),
    "React": ("react-dom", "data-reactroot", "/static/js/main."),
    "Vue.js": ("vue.runtime", "data-v-", "__vue__"),
    "Angular": ("ng-version", "angular.io", "zone.js"),
    "Gatsby": ("gatsby-", "___gatsby"),
    "HubSpot": ("js.hs-scripts.com", "hs-analytics", "hubspot"),
    "Mailchimp": ("chimpstatic.com", "mailchimp.com", "mc.us"),
    "Intercom": ("intercom.io", "intercomcdn", "widget.intercom"),
    "Drift": ("js.driftt.com", "drift.com"),
    "Calendly": ("calendly.com",),
    "Stripe": ("js.stripe.com", "checkout.stripe"),
    "Google Analytics": ("google-analytics.com", "gtag/js", "googletagmanager.com"),
    "Typeform": ("typeform.com",),
    "Zendesk": ("zendesk.com", "zdassets.com"),
}
# Header-based tech hints: header name -> {substring: display name}.
_HEADER_SIGNATURES: dict[str, dict[str, str]] = {
    "server": {"cloudflare": "Cloudflare", "vercel": "Vercel", "netlify": "Netlify",
               "nginx": "Nginx", "apache": "Apache"},
    "x-powered-by": {"php": "PHP", "express": "Express", "asp.net": "ASP.NET",
                     "next.js": "Next.js"},
    "x-shopify-stage": {"": "Shopify"},
}

# Google News RSS search for recency-bearing buying signals.
_NEWS_RSS = "https://news.google.com/rss/search"
_NEWS_TERMS = "(funding OR raises OR raised OR launches OR expansion OR acquires OR \"new office\")"
# Words in a headline that confirm it's a real buying signal (not just any mention).
_NEWS_SIGNAL_RE = re.compile(
    r"raise|raised|funding|seed|series [a-e]|investment|acquir|launch|expand|"
    r"new office|opens? (?:a )?(?:new )?(?:office|location)|partnership|milestone",
    re.I,
)


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=6.0),
        headers={"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"},
        follow_redirects=True,
    )


def _base_url(website: str) -> Optional[str]:
    w = (website or "").strip()
    if not w:
        return None
    if not (w.startswith("http://") or w.startswith("https://")):
        w = f"https://{w}"
    return w.rstrip("/")


# --------------------------------------------------------------------------- #
# Detector: hiring
# --------------------------------------------------------------------------- #
def _find_careers_links(home_html: str, base: str) -> list[str]:
    """Return candidate careers-page URLs found in the homepage HTML."""
    urls: list[str] = []
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(home_html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            text = a.get_text(" ", strip=True)
            if _CAREERS_LINK_RE.search(href) or _CAREERS_LINK_RE.search(text):
                if href.startswith("http"):
                    urls.append(href)
                elif href.startswith("/"):
                    urls.append(base + href)
    except Exception:  # noqa: BLE001
        pass
    # De-dupe, keep order.
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:3]


def _extract_roles(text: str) -> list[str]:
    roles: list[str] = []
    seen = set()
    for m in _ROLE_RE.finditer(text):
        role = re.sub(r"\s+", " ", m.group(1)).strip().title()
        key = role.lower()
        if 4 <= len(role) <= 48 and key not in seen:
            seen.add(key)
            roles.append(role)
        if len(roles) >= 5:
            break
    return roles


async def _detect_hiring(client: httpx.AsyncClient, base: str, home_html: str) -> Optional[dict]:
    """Detect active hiring from the careers page. Best-effort."""
    candidates = _find_careers_links(home_html, base)
    # Always probe the common conventional paths too.
    for p in _CAREERS_PATHS:
        candidates.append(base + p)

    tried: set[str] = set()
    for url in candidates:
        if url in tried:
            continue
        tried.add(url)
        try:
            r = await client.get(url)
        except Exception:  # noqa: BLE001
            continue
        if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
            continue
        html = r.text
        if not _HIRING_PROOF_RE.search(html):
            continue
        # Looks like a real careers page advertising roles.
        try:
            from bs4 import BeautifulSoup

            text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
        except Exception:  # noqa: BLE001
            text = re.sub(r"<[^>]+>", " ", html)
        roles = _extract_roles(text)
        return {"found": True, "url": url, "roles": roles}
    return None


# --------------------------------------------------------------------------- #
# Detector: tech stack
# --------------------------------------------------------------------------- #
def _detect_tech(home_html: str, headers: httpx.Headers) -> list[str]:
    found: list[str] = []
    low = home_html.lower()
    for name, needles in _TECH_SIGNATURES.items():
        if any(n in low for n in needles):
            found.append(name)
    for hname, mapping in _HEADER_SIGNATURES.items():
        hval = (headers.get(hname) or "").lower()
        if not hval and "" not in mapping:
            continue
        for needle, disp in mapping.items():
            if needle == "" and hname in headers:
                found.append(disp)
            elif needle and needle in hval:
                found.append(disp)
    # De-dupe preserving order.
    seen, out = set(), []
    for t in found:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:10]


# --------------------------------------------------------------------------- #
# Detector: funding / news
# --------------------------------------------------------------------------- #
async def _detect_news(client: httpx.AsyncClient, business_name: str) -> list[dict]:
    name = (business_name or "").strip()
    if len(name) < 3:
        return []
    params = {"q": f'"{name}" {_NEWS_TERMS}', "hl": "en-US", "gl": "US", "ceid": "US:en"}
    try:
        r = await client.get(_NEWS_RSS, params=params)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.text)
    except Exception:  # noqa: BLE001
        return []

    items: list[dict] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title or not _NEWS_SIGNAL_RE.search(title):
            continue
        # The business name must actually appear (Google News fuzzes queries).
        if name.lower() not in title.lower():
            continue
        items.append({"title": title[:200], "url": link, "date": pub})
        if len(items) >= 3:
            break
    return items


# --------------------------------------------------------------------------- #
# Scoring + writer hook
# --------------------------------------------------------------------------- #
_SOFTWARE_ROLE_RE = re.compile(
    r"engineer|developer|software|full[\s\-]?stack|react|node|python|mobile|ios|"
    r"android|devops|data|ml|ai|cloud|qa", re.I
)


def _score_and_top(hiring: Optional[dict], tech: list[str], news: list[dict]) -> tuple[int, Optional[dict]]:
    """Compute a 0-100 signal score and pick the single strongest hook.

    Priority for the opener hook: hiring > funding/news > tech. Hiring and
    funding are time-sensitive "why now" triggers (highest reply lift); tech
    is a relevance/personalization signal (weaker, but free and always on).
    """
    score = 0
    top: Optional[dict] = None

    if hiring and hiring.get("found"):
        roles = hiring.get("roles") or []
        relevant = [r for r in roles if _SOFTWARE_ROLE_RE.search(r)]
        score += 45 if relevant else 35
        if roles:
            named = ", ".join(roles[:3])
            text = f"they're hiring ({named})"
        else:
            text = "they're actively hiring right now"
        top = {"type": "hiring", "text": text, "roles": roles, "url": hiring.get("url")}

    if news:
        score += 35
        head = news[0]["title"]
        if top is None:
            top = {"type": "funding", "text": f"recent news: {head}", "url": news[0].get("url")}

    if tech:
        score += min(15, 5 * len(tech))
        if top is None:
            top = {"type": "tech", "text": f"their site runs {', '.join(tech[:2])}"}

    return min(score, 100), top


def signal_writer_hook(signals: Optional[dict]) -> str:
    """Build the directive the email writer opens on, or '' if no signal.

    Lives here (not in writer.py) so the phrasing of a signal stays with the
    signal logic; the writer just appends the returned string to its prompt.
    """
    if not signals:
        return ""
    top = signals.get("top")
    if not top or not top.get("text"):
        return ""
    return (
        "TIMING SIGNAL (this is WHY you're emailing them now — your first line "
        "must reference it naturally, like a human who just noticed it; do not "
        "quote it verbatim or sound like a database): "
        f"{top['text']}."
    )


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #
async def detect_signals(
    business_name: str,
    website: Optional[str],
    *,
    timeout: float = 12.0,
) -> dict:
    """Detect free intent signals for a lead. Never raises; returns a dict.

    Shape: {hiring, tech, news, top, score, detected_at}. With no website we
    can still try the news signal from the business name alone.
    """
    result: dict = {
        "hiring": None, "tech": [], "news": [],
        "top": None, "score": 0,
        "detected_at": datetime.now(timezone.utc).isoformat(),
    }
    base = _base_url(website) if website else None

    async with _client(timeout) as client:
        home_html, home_headers = "", httpx.Headers()
        if base:
            try:
                r = await client.get(base)
                if r.status_code == 200:
                    home_html, home_headers = r.text, r.headers
            except Exception:  # noqa: BLE001
                pass

        # Run the three detectors concurrently; isolate each.
        async def _safe_hiring():
            if not base or not home_html:
                return None
            try:
                return await _detect_hiring(client, base, home_html)
            except Exception:  # noqa: BLE001
                return None

        async def _safe_news():
            try:
                return await _detect_news(client, business_name)
            except Exception:  # noqa: BLE001
                return []

        hiring, news = await asyncio.gather(_safe_hiring(), _safe_news())
        tech = _detect_tech(home_html, home_headers) if home_html else []

    result["hiring"] = hiring
    result["tech"] = tech
    result["news"] = news
    result["score"], result["top"] = _score_and_top(hiring, tech, news)
    return result

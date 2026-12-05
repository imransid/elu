"""
EluInstnt — Brave Search lead source (free tier: 2,000 queries/month)
=====================================================================
The map sources (OSM / Google Maps / Overture) under-cover software / app-dev shops,
which are often remote-first with no walk-in location. This fills that gap CLEANLY:
Brave runs its own licensed web index (no scraping-Google ToS gray area), and its
free tier covers meaningful discovery volume. We query it for the category + location,
harvest each firm's OWN domain from the results (skipping directories/social/big
platforms), and hand those back as leads — the existing website crawler then finds
the emails and the realness score verifies them.

Requires a free Brave Search API key in Settings (``settings.brave_api_key``). With no
key it is a no-op — the pipeline just uses the other sources. Best-effort: never raises.
"""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlparse

import httpx

from db.connection import fetch_one

log = logging.getLogger("eluinstnt.brave_source")

_BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"

# Hosts that are directories / aggregators / social / platforms — NOT a firm's own
# site. We want the dev shop's real domain (to crawl for an email), not a profile page.
_SKIP_HOSTS = (
    "clutch.co", "goodfirms.co", "designrush.com", "sortlist.", "themanifest.com",
    "yelp.", "yellowpages.", "yell.com", "bark.com", "trustpilot.", "g2.com",
    "facebook.", "instagram.", "linkedin.", "twitter.", "x.com", "youtube.", "tiktok.",
    "wikipedia.", "crunchbase.", "glassdoor.", "indeed.", "upwork.", "fiverr.",
    "medium.", "reddit.", "quora.", "pinterest.", "google.", "bing.", "duckduckgo.",
    "github.com", "gitlab.com", "amazon.", "apps.apple.com", "play.google.com",
    # Listicle / lead-database sites that rank for "<category> in <city>".
    "edvido.com", "techbehemoths.com", "ensun.io", "aeroleads.com", "wellfound.com",
    "topsoftwarecompanies.co", "topmobileappdevelopmentcompany.com", "dexigner.com",
    "topdevelopers.co", "softwareworld.co", "selectedfirms.co", "agencyspotter.com",
    "expertise.com", "zoominfo.com", "rocketreach.co", "apollo.io", "dnb.com",
)

# The biggest directories, excluded inside the query itself so the result slots
# go to real firms (measured: with these excluded, app-dev queries for Oslo
# returned firm sites instead of 6 Clutch/GoodFirms/Sortlist pages).
_QUERY_EXCLUDES = (
    "clutch.co", "goodfirms.co", "sortlist.com", "themanifest.com",
    "techbehemoths.com", "designrush.com",
)

# Brave's `country` parameter only accepts these; anything else must be omitted.
_BRAVE_COUNTRIES = frozenset({
    "AR", "AU", "AT", "BE", "BR", "CA", "CL", "DK", "FI", "FR", "DE", "HK", "IN",
    "ID", "IT", "JP", "KR", "MY", "MX", "NL", "NZ", "NO", "CN", "PL", "PT", "PH",
    "RU", "SA", "ZA", "ES", "SE", "CH", "TW", "TR", "GB", "US",
})

# Walk-in local verticals (the New Pipeline "Local businesses" list minus the
# agencies). The map sources cover these well, and web results for them are
# mostly listicles and chains, so Brave only runs for web-first verticals
# (software, tech niches, agencies, custom types).
_LOCAL_TYPES = frozenset({
    "dentist", "plumber", "restaurant", "electrician", "lawyer", "accountant",
    "real estate agent", "auto repair", "gym", "hair salon", "chiropractor",
    "veterinarian", "photographer", "landscaper", "roofing", "hvac",
    "cleaning service", "pest control", "insurance agent", "financial advisor",
    "florist", "bakery", "coffee shop", "spa",
    "real estate", "property management", "hospital", "immigration consultant",
    "tourism",
})

# SERP titles of directory listicles ("Top 20+ IT Companies in Oslo", "The 10
# Best Design Agencies in Norway", "... Rankings | Clutch") and offshore SEO
# landing pages ("Top App Development Company in Oslo").
_LISTICLE_TITLE = re.compile(
    r"^\s*(the\s+)?top\b|\btop\s*\d+|\d+\+?\s*(best|top)\b"
    r"|\bbest\b.*\b(companies|agencies|developers|firms|studios|startups)\b"
    r"|\b(companies|agencies|developers|firms|consultants|designers|studios)\s+(in|near)\b"
    r"|\brankings?\b|\breviews\b|\bdirectory\b|\blist of\b",
    re.I,
)
# URL paths of list / blog / search pages rather than a firm's own site.
_LISTICLE_PATH = re.compile(
    r"/(top-|best-|list/|lists/|directory|companies|search/|blog/|news/|articles?/)", re.I,
)


async def _api_key() -> str:
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key='brave_api_key'")
    except Exception:  # noqa: BLE001
        return ""
    from security import decrypt_secret
    raw = row.get("value") if row else None
    return (decrypt_secret(str(raw)) or "").strip() if raw else ""


async def is_configured() -> bool:
    return bool(await _api_key())


def suits(business_type: str) -> bool:
    """Whether web search adds real firms for this vertical (see _LOCAL_TYPES)."""
    return (business_type or "").strip().lower() not in _LOCAL_TYPES


def _queries(category: str, location: str) -> list[str]:
    # Phrased the way firms describe themselves ("design agency in Oslo"
    # surfaced mostly agency homepages); the old "<c> companies in <loc>" /
    # "best <c> company" phrasing pulled almost only listicles.
    c, loc = (category or "").strip(), (location or "").strip()
    if not (c and loc):
        return []
    excludes = " ".join(f"-site:{h}" for h in _QUERY_EXCLUDES)
    return [
        f"{c} in {loc} {excludes}",
        f"{c} based in {loc} {excludes}",
        f"{c} {loc} contact us {excludes}",
    ]


def _location_tokens(location: str) -> list[str]:
    return [w for w in re.split(r"[^a-z]+", (location or "").lower()) if len(w) >= 4]


def _is_listing(title: str, url: str) -> bool:
    path = urlparse(url).path or "/"
    return bool(_LISTICLE_TITLE.search(title or "") or _LISTICLE_PATH.search(path))


def _is_outside_landing_page(url: str, host: str, country_code: str, tokens: list[str]) -> bool:
    """A non-local firm's page targeting this city ("/custom-software-oslo").

    Firms in the country usually sit on its ccTLD (.no, .de, ...); a foreign
    domain whose URL path names the searched place is an SEO landing page,
    and those firms are neither local leads nor reachable as such.
    """
    cc = (country_code or "").lower()
    if cc and host.endswith("." + ("uk" if cc == "gb" else cc)):
        return False
    path = (urlparse(url).path or "").lower()
    return any(t in path for t in tokens)


def _domain(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""
    return host[4:] if host.startswith("www.") else host


def _skip(host: str) -> bool:
    return (not host) or any(s in host for s in _SKIP_HOSTS)


_TITLE_SPLIT = re.compile(r"\s+[-–—•·:│]\s+|\s*[|│]\s*|:\s+")
# Page names that are not the firm's name (contact/about/home pages, in a few
# languages). The old "first title segment" rule named leads "Contact us".
_GENERIC_TITLES = frozenset({
    "contact", "contact us", "kontakt", "kontakt oss", "kontakt os", "kontakta oss",
    "about", "about us", "om oss", "om os", "home", "homepage", "hjem", "forside",
    "startseite", "accueil", "inicio", "welcome", "velkommen",
})


def _host_label(host: str) -> str:
    """The brand part of a host: "en.mission.no" → "mission", "ms3technology.com.bd" → "ms3technology"."""
    labels = host.split(".")
    if len(labels) >= 3 and labels[-2] in {"com", "co", "org", "net", "ac", "gov", "edu"}:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else labels[0]


def _clean_title(title: str, host: str) -> str:
    """Firm name from a SERP title like "Tagline | Brand" or "Contact us – Brand".

    Prefer the segment that matches the domain's brand, then a short
    non-generic segment; descriptive taglines ("A leading IT company in
    Bangladesh") fall back to the domain's brand. The name ends up in emails.
    """
    label = _host_label(host)
    parts = []
    for seg in _TITLE_SPLIT.split(title or ""):
        seg = seg.strip(" ©®™")
        if seg.lower() in _GENERIC_TITLES:
            continue
        # "Contact LANARS" → "LANARS"
        seg = re.sub(r"^(contact|about)(\s+us)?\s+", "", seg, flags=re.I).strip()
        if seg:
            parts.append(seg)
    for seg in parts:
        norm = re.sub(r"[^a-z0-9]", "", seg.lower())
        if label and (label in norm or (len(norm) >= 4 and norm in label)):
            return seg[:120]
    first = parts[0] if parts else ""
    if first and len(first.split()) <= 4 and " in " not in f" {first.lower()} ":
        return first[:120]
    return (label[:1].upper() + label[1:]) if label else host


async def search(
    category: str, location: str, *, max_results: int = 40, country_code: str = "",
) -> list:
    """Return up to ``max_results`` firm-domain leads (OsmBusiness) from Brave, or []
    when no key is set / on any error. Deduped by domain; directories, listicles,
    social and out-of-country landing pages skipped."""
    key = await _api_key()
    if not key:
        return []
    from workers.scraper import OsmBusiness

    headers = {"X-Subscription-Token": key, "Accept": "application/json"}
    params_base: dict = {"count": 20, "result_filter": "web"}
    cc = (country_code or "").upper()
    if cc in _BRAVE_COUNTRIES:
        params_base["country"] = cc
    tokens = _location_tokens(location)
    seen: set[str] = set()
    out: list = []
    skipped = 0
    for i, q in enumerate(_queries(category, location)):
        if len(out) >= max_results:
            break
        if i:
            await asyncio.sleep(1.1)  # free plan allows 1 request/second
        try:
            async with httpx.AsyncClient(timeout=20.0) as c:
                r = await c.get(_BRAVE_URL, params={"q": q, **params_base}, headers=headers)
            if not r.is_success:
                log.info("[brave] query %r -> HTTP %s", q, r.status_code)
                continue
            results = ((r.json().get("web") or {}).get("results") or [])
        except Exception as e:  # noqa: BLE001 — never break the pipeline over one query
            log.info("[brave] query %r failed: %s", q, e)
            continue
        for res in results:
            url = res.get("url") or ""
            host = _domain(url)
            if _skip(host) or host in seen:
                continue
            seen.add(host)
            if _is_listing(res.get("title") or "", url) or \
                    _is_outside_landing_page(url, host, cc, tokens):
                skipped += 1
                continue
            out.append(OsmBusiness(
                name=_clean_title(res.get("title") or "", host),
                osm_type="brave", osm_id=0, lat=0.0, lon=0.0,
                website=f"https://{host}", source="brave_search",
            ))
            if len(out) >= max_results:
                break
    log.info("[brave] %d firm domains for '%s' in %s (%d listicle/out-of-area results skipped)",
             len(out), category, location, skipped)
    return out

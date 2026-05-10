"""
EluInstnt — Sitemap-based contact page discovery (Layer 3)
===========================================================
When the standard contact-path probe (``/contact``, ``/about``, etc.)
fails, many sites still expose contact info on a non-standard URL
listed in their ``sitemap.xml``. Examples we've hit in practice:

* ``/our-team``                    (UK creative agency)
* ``/team-members/founder``        (BD digital agency)
* ``/imprint``                     (German law required field)
* ``/legal/contact-information``   (large enterprise)

This module reads sitemap.xml (and follows sitemap-index files), filters
URLs whose path mentions contact-ish keywords, and returns the top N
candidates ranked by likelihood. The classic enricher then crawls those
URLs the same way it crawls ``_CONTACT_PATHS``, so we get email
extraction "for free" by reusing existing logic.

Why XML over HTML link-walking?
* ``sitemap.xml`` is the canonical list the site itself published.
  Walking ``<a>`` tags off the homepage misses pages that are
  navigation-hidden (footer-only) or behind hover menus.
* Sitemaps are explicitly designed for bots. No User-Agent games.
* Costs one HTTP request to discover dozens of candidate URLs.

Public surface
--------------
``find_contact_urls(base_url, *, limit=8) -> list[str]``
    Returns up to ``limit`` URLs from the site's sitemap whose path
    looks like a contact / about / team page. Empty list on any
    failure (malformed sitemap, network error, no sitemap, etc.).
"""

from __future__ import annotations

import logging
import re
from typing import Optional
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET

import httpx

log = logging.getLogger("eluinstnt.sitemap_crawler")

# Mirror the enricher's headers for consistency. Sitemaps are usually
# served as ``application/xml`` but some misconfigured servers return
# them as ``text/html`` and need a real-browser UA to do so.
_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/xml,text/xml,text/html;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate",
}

_TIMEOUT = httpx.Timeout(6.0, connect=3.0)
_MAX_BYTES = 1_000_000          # 1MB cap — sitemap.xml is rarely larger
_MAX_INDEX_FOLLOWS = 3          # follow at most 3 child sitemaps from an index

# Keywords ranked by "contact-page likelihood". URLs whose PATH (not
# query string) matches any of these are kept. Order matters — the
# first match wins for ranking, so list strongest signals first.
_CONTACT_KEYWORDS: tuple[str, ...] = (
    "contact",            # /contact, /contact-us, /contacts
    "get-in-touch",
    "reach-us",
    "reach-out",
    "connect-with-us",
    "hire",               # /hire, /hire-us
    "work-with-us",
    "team",               # /team, /our-team, /meet-the-team
    "about",              # /about, /about-us
    "imprint",            # German "Impressum", legally required → contact info
    "legal",              # /legal/contact-information
    "press",              # press pages often have a media contact
)

# Hard skip patterns — these are common false positives that match
# "contact" loosely (e.g. blog post URLs, marketing landing pages).
_SKIP_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"/blog/", re.IGNORECASE),
    re.compile(r"/news/", re.IGNORECASE),
    re.compile(r"/post/", re.IGNORECASE),
    re.compile(r"/article/", re.IGNORECASE),
    re.compile(r"/category/", re.IGNORECASE),
    re.compile(r"/tag/", re.IGNORECASE),
    re.compile(r"\.(jpg|jpeg|png|gif|webp|pdf|mp4|mp3|css|js)(\?|$)", re.IGNORECASE),
)


# --------------------------------------------------------------------------- #
# XML parsing helpers
# --------------------------------------------------------------------------- #
# Sitemap protocol uses a single namespace. ElementTree forces us to
# use it in every find/iter call, so we centralise.
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def _parse_sitemap_xml(content: bytes) -> tuple[list[str], list[str]]:
    """Parse one sitemap document.

    Returns ``(page_urls, child_sitemaps)``.

    * If the document is a ``<urlset>``, ``page_urls`` is populated and
      ``child_sitemaps`` is empty.
    * If the document is a ``<sitemapindex>``, the inverse is true.
    * On any parse error, both lists are empty and we log and move on.
    """
    try:
        # ElementTree is happy parsing bytes directly. We don't trust
        # the encoding declaration enough to use ``content.decode()``
        # first — some BD sites mis-declare it.
        root = ET.fromstring(content)
    except ET.ParseError as e:
        log.debug("[sitemap] parse error: %s", e)
        return [], []

    tag_local = root.tag.replace(_SITEMAP_NS, "")

    if tag_local == "urlset":
        urls: list[str] = []
        for url_el in root.findall(f"{_SITEMAP_NS}url"):
            loc = url_el.find(f"{_SITEMAP_NS}loc")
            if loc is not None and loc.text:
                urls.append(loc.text.strip())
        return urls, []

    if tag_local == "sitemapindex":
        children: list[str] = []
        for sm_el in root.findall(f"{_SITEMAP_NS}sitemap"):
            loc = sm_el.find(f"{_SITEMAP_NS}loc")
            if loc is not None and loc.text:
                children.append(loc.text.strip())
        return [], children

    # Unknown root element — some sites serve plain HTML at /sitemap.xml.
    return [], []


# --------------------------------------------------------------------------- #
# Filtering & ranking
# --------------------------------------------------------------------------- #
def _is_likely_contact_url(url: str) -> Optional[int]:
    """Return a rank (lower = better) if ``url`` looks like a contact page.

    Returns None for URLs that should be skipped entirely.
    """
    try:
        path = urlparse(url).path.lower()
    except Exception:  # noqa: BLE001
        return None

    if not path or path == "/":
        return None

    # Hard skips — known false-positive patterns first.
    for pattern in _SKIP_PATTERNS:
        if pattern.search(path):
            return None

    # Match against ranked keyword list.
    for rank, keyword in enumerate(_CONTACT_KEYWORDS):
        # We test against the full path so that ``/our-team`` matches
        # ``team`` and ``/legal/contact-information`` matches ``contact``.
        if keyword in path:
            return rank

    return None


# --------------------------------------------------------------------------- #
# HTTP fetching
# --------------------------------------------------------------------------- #
async def _fetch_bytes(client: httpx.AsyncClient, url: str) -> Optional[bytes]:
    """Fetch ``url`` returning at most ``_MAX_BYTES`` of body, or None."""
    try:
        r = await client.get(url, follow_redirects=True)
    except httpx.HTTPError as e:
        log.debug("[sitemap] fetch error %s: %s", url, e)
        return None

    if r.status_code != 200:
        log.debug("[sitemap] %s returned %d", url, r.status_code)
        return None

    body = r.content[:_MAX_BYTES]
    if not body:
        return None
    return body


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def find_contact_urls(
    base_url: str,
    *,
    limit: int = 8,
) -> list[str]:
    """Discover contact-ish URLs from the site's sitemap.

    Args:
        base_url: ``scheme://host`` of the target site (no path).
        limit: Maximum number of URLs to return.

    Returns:
        Up to ``limit`` URLs ranked by likelihood. Empty list if the
        site has no sitemap, the sitemap is malformed, or no URLs in
        it look like contact pages.
    """
    if not base_url:
        return []

    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.netloc:
        return []

    base = f"{parsed.scheme}://{parsed.netloc}"

    # Where to look for sitemaps. Order matters — try the conventional
    # path first; only fall back to robots.txt parsing if it 404s,
    # because robots.txt parsing adds a second round-trip.
    candidate_sitemap_urls = [
        urljoin(base + "/", "sitemap.xml"),
        urljoin(base + "/", "sitemap_index.xml"),
        urljoin(base + "/", "sitemap-index.xml"),
    ]

    discovered: dict[str, int] = {}  # url → rank, dedup as we go

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS) as client:
            # Try each well-known sitemap location until one returns 200.
            sitemap_body: Optional[bytes] = None
            sitemap_url_used: Optional[str] = None
            for sm_url in candidate_sitemap_urls:
                body = await _fetch_bytes(client, sm_url)
                if body:
                    sitemap_body = body
                    sitemap_url_used = sm_url
                    break

            # If none of the conventional paths worked, ask robots.txt
            # — many CMS-generated sites only declare the sitemap there.
            if sitemap_body is None:
                robots_body = await _fetch_bytes(client, urljoin(base + "/", "robots.txt"))
                if robots_body:
                    for line in robots_body.decode("utf-8", errors="replace").splitlines():
                        if line.lower().startswith("sitemap:"):
                            declared = line.split(":", 1)[1].strip()
                            body = await _fetch_bytes(client, declared)
                            if body:
                                sitemap_body = body
                                sitemap_url_used = declared
                                break

            if sitemap_body is None:
                log.debug("[sitemap] no sitemap found for %s", base)
                return []

            log.info("[sitemap] reading %s", sitemap_url_used)

            # First-level parse. May yield URLs OR child sitemaps.
            page_urls, child_sitemaps = _parse_sitemap_xml(sitemap_body)

            # Bound how many child sitemaps we'll follow — some sites
            # have one sitemap per blog month (60+) and we'd hammer them.
            for child_url in child_sitemaps[:_MAX_INDEX_FOLLOWS]:
                child_body = await _fetch_bytes(client, child_url)
                if not child_body:
                    continue
                child_pages, _ = _parse_sitemap_xml(child_body)
                page_urls.extend(child_pages)

            # Filter & rank.
            for url in page_urls:
                rank = _is_likely_contact_url(url)
                if rank is None:
                    continue
                # Dedup keeping the best (lowest) rank.
                prev = discovered.get(url)
                if prev is None or rank < prev:
                    discovered[url] = rank
    except Exception as e:  # noqa: BLE001
        log.warning("[sitemap] unexpected error for %s: %s", base, e)
        return []

    # Sort by rank (best signal first), tie-break by shorter path
    # (shorter paths are usually canonical e.g. /contact > /contact/abc).
    sorted_urls = sorted(
        discovered.items(),
        key=lambda kv: (kv[1], len(urlparse(kv[0]).path)),
    )

    result = [url for url, _rank in sorted_urls[:limit]]
    if result:
        log.info("[sitemap] %s: discovered %d contact-ish URLs", base, len(result))
    return result
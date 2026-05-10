"""
EluInstnt — Post-scrape email enrichment
==========================================
Stage 1.5 of the pipeline. Runs immediately after the Google Maps / OSM
scrape produces a lead, but only when the scrape itself failed to find
an email (Google Maps almost never exposes one — see ``gmaps_scraper``).

Why a dedicated step (instead of letting the analyzer handle it)?

    The analyzer's contact extractor is location-blind: on a multi-office
    agency site like ``thecharlesgrp.com`` (NY / Chicago / London blocks
    sharing the page) it will return whatever email appears first in
    the DOM. That's wrong when the user searched for a specific city —
    we should pick the email under the matching location heading.

    This module is location-aware. It parses the contact page into
    location blocks (h1–h6 headings → following content), assigns each
    discovered email to its parent block, and picks the best email
    using a 3-tier priority:

        1. Block heading matches the searched location           → high
        2. Email's local-part or domain contains a location code → medium
        3. Generic info@ / hello@ / contact@ from main section   → low

    Role-based addresses (``careers@``, ``support@``, etc.) are skipped
    unless nothing else is available. Obvious placeholders
    (``name@domain.com``, ``you@example.com``) are ignored entirely.

Failure modes are non-fatal:
    * ``email = None, source = "form_only"``   — page only has a form.
    * ``email = None, source = "unreachable"`` — site never responded.

The pipeline persists the full :class:`EnrichmentResult` (sans ``email``)
on ``leads.email_metadata`` so the UI / future analytics can surface
*why* a particular address was chosen.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag

log = logging.getLogger("eluinstnt.email_enricher")

# --------------------------------------------------------------------------- #
# Tuning
# --------------------------------------------------------------------------- #
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Apple Silicon Mac OS X 14_0) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
# A bare ``User-Agent`` header is enough for most small-business sites
# but managed hosts like WPEngine route requests through aggressive WAFs
# (``wpewaf.com``) that 403 anything not sending the full Chrome/Safari
# header set. Mirroring a real navigation request gets us past those
# walls without resorting to Playwright. We pass these on every fetch.
_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    # ``br`` is intentionally absent — httpx ≤0.27 only decodes gzip /
    # deflate natively. Asking for brotli yields binary blobs we can't
    # parse without an extra runtime dep.
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "DNT": "1",
}
FETCH_TIMEOUT = httpx.Timeout(8.0, connect=4.0)
MAX_BYTES = 600_000

# Paths probed in order; first one that returns HTML containing at least
# one email address (or that obviously looks like a contact section)
# wins. ``/about`` is last because some sites only put the email in
# their bio block when no /contact page exists.
_CONTACT_PATHS: tuple[str, ...] = (
    "/contact",
    "/contact-us",
    "/contacts",
    "/get-in-touch",
    "/reach-us",
    "/about",
)

# Headings considered "location labels" when assigning an email to a
# block. We deliberately keep this conservative — ``<p>`` and ``<div>``
# are not included because they generate huge numbers of false-positive
# "blocks" on text-heavy pages.
_HEADING_TAGS: tuple[str, ...] = ("h1", "h2", "h3", "h4", "h5", "h6")

# Email regex from the spec.
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

# Role-based prefixes we skip unless they're the only thing on the page.
_SKIP_PREFIXES: tuple[str, ...] = (
    "careers@", "career@", "jobs@", "job@", "hr@", "recruiting@",
    "press@", "media@", "pr@",
    "support@", "help@", "billing@", "invoice@", "accounts@",
    "legal@", "compliance@", "privacy@", "abuse@",
    "no-reply@", "noreply@", "donotreply@", "do-not-reply@",
    "newsletter@", "marketing@", "subscribe@", "unsubscribe@",
)

# Generic primary inboxes preferred for the Priority-3 fallback.
_GENERIC_PREFIXES: tuple[str, ...] = ("info@", "hello@", "contact@", "office@", "enquiries@", "enquiry@", "inquiries@")

# Obvious placeholders to ignore entirely.
_PLACEHOLDER_PATTERNS: tuple[str, ...] = (
    "example@",
    "test@test",
    "name@domain",
    "you@example", "your@example", "yourname@example",
    "@example.com", "@example.org", "@example.net",
    "@yourdomain", "@domain.com", "@domain.tld",
    "user@email", "email@email",
    "firstname.lastname@",
)

# --------------------------------------------------------------------------- #
# City alias map. Keys are the canonical full-name; values are the short
# codes / nicknames a site might use either as a heading ("LA Office")
# or in an email local-part / domain ("la@", "@somethingnyc.com").
# Keep this list small and safe — false positives here turn priority-1
# matches into wrong-location confidently-labeled emails, which is a
# strictly worse failure than a low-confidence fallback.
# --------------------------------------------------------------------------- #
_CITY_ALIASES: dict[str, tuple[str, ...]] = {
    "new york":      ("nyc", "ny", "new york city", "manhattan", "newyork"),
    "los angeles":   ("la", "losangeles"),
    "san francisco": ("sf", "sfo", "sanfrancisco", "bay area"),
    "chicago":       ("chi", "chic"),
    "washington":    ("dc", "wash", "washington dc"),
    "boston":        ("bos", "bostonma"),
    "miami":         ("mia",),
    "seattle":       ("sea", "sea-wa"),
    "austin":        ("atx",),
    "atlanta":       ("atl",),
    "philadelphia":  ("philly", "phl"),
    "houston":       ("hou", "hsx"),
    "dallas":        ("dfw", "dal"),
    "phoenix":       ("phx",),
    "denver":        ("den",),
    "london":        ("lon", "ldn", "ldnuk"),
    "manchester":    ("mcr",),
    "edinburgh":     ("edi",),
    "paris":         ("par",),
    "berlin":        ("ber",),
    "amsterdam":     ("ams",),
    "dublin":        ("dub",),
    "toronto":       ("tor", "yyz", "to"),
    "vancouver":     ("yvr",),
    "sydney":        ("syd",),
    "melbourne":     ("mel",),
    "singapore":     ("sg", "sgp"),
    "hong kong":     ("hk", "hkg"),
    "tokyo":         ("tyo", "tky"),
    "dhaka":         ("dac", "dhk"),
    "mumbai":        ("bom", "mum"),
    "delhi":         ("del", "ndl"),
    "bangalore":     ("blr", "bengaluru"),
    "dubai":         ("dxb",),
}


# --------------------------------------------------------------------------- #
# Output shape
# --------------------------------------------------------------------------- #
@dataclass
class EnrichmentResult:
    """Full enrichment output. ``email`` is None on failure / form-only."""

    email: Optional[str]
    source: str                     # google_maps | website_contact_page | website_footer | form_only | unreachable
    matched_location: Optional[str] # heading text we matched, or None
    confidence: str                 # high | medium | low
    reasoning: str                  # one sentence — why this email won

    def to_metadata(self) -> dict:
        """Return the JSON shape persisted on ``leads.email_metadata``."""
        return asdict(self)


# Sentinel used by callers when the lead already had an email from the
# scraper (Google Maps / OSM). Centralised here so the metadata shape
# stays in one place.
def from_scraper(email: str, scraper_source: str = "google_maps") -> EnrichmentResult:
    return EnrichmentResult(
        email=email,
        source=scraper_source,
        matched_location=None,
        confidence="high",
        reasoning=f"Email returned directly by the {scraper_source.replace('_', ' ')} scrape; enrichment skipped.",
    )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def enrich_email(
    business_name: str,
    website_url: Optional[str],
    searched_location: str,
) -> EnrichmentResult:
    """Pick the best location-matched email for a lead.

    Always returns an :class:`EnrichmentResult` (never raises). Callers
    should check ``result.email`` for ``None`` and persist the metadata
    regardless so we have an audit trail of *why* a lead has no address.
    """
    if not website_url:
        return EnrichmentResult(None, "unreachable", None, "low", "No website URL was provided to enrich from.")

    base = _normalize_base(website_url)
    if not base:
        return EnrichmentResult(None, "unreachable", None, "low", "Website URL was malformed and could not be parsed.")

    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            headers=_BROWSER_HEADERS,
            follow_redirects=True,
        ) as client:
            # Step 1: try each contact path in order.
            for path in _CONTACT_PATHS:
                url = urljoin(base + "/", path.lstrip("/"))
                html = await _fetch(client, url)
                if html is None:
                    continue
                # Only treat the page as a real "contact" page if it
                # actually contains at least one address (plain text OR
                # Cloudflare-obfuscated) OR a contact form. Some CMSs
                # return 200 OK with a soft-404 marketing page for
                # unknown paths; those bodies have none of the above.
                if not (
                    _EMAIL_RE.search(html)
                    or "data-cfemail" in html
                    or "/cdn-cgi/l/email-protection" in html
                    or _has_form(html)
                ):
                    continue

                result = _pick_email_from_html(
                    html,
                    searched_location=searched_location,
                    source="website_contact_page",
                )
                if result.email:
                    return result
                if result.source == "form_only":
                    return result
                # Page existed but had no useful emails — keep trying
                # the remaining contact paths before falling back.

            # Step 2: footer fallback on the homepage.
            home_html = await _fetch(client, base)
            if not home_html:
                return EnrichmentResult(
                    None, "unreachable", None, "low",
                    "Homepage and all contact paths failed to load.",
                )

            footer_html = _isolate_footer(home_html) or home_html
            footer_result = _pick_email_from_html(
                footer_html,
                searched_location=searched_location,
                source="website_footer",
            )
            if footer_result.email:
                return footer_result

            # Last resort: scan the whole homepage as if it were a footer.
            full_result = _pick_email_from_html(
                home_html,
                searched_location=searched_location,
                source="website_footer",
            )
            if full_result.email:
                return full_result

            if _has_form(home_html):
                return EnrichmentResult(
                    None, "form_only", None, "low",
                    "Homepage exposes a contact form but no plain-text email.",
                )
            return EnrichmentResult(
                None, "unreachable", None, "low",
                "No email could be extracted from any contact page or the homepage.",
            )
    except httpx.HTTPError as exc:
        log.info("[enricher] %s for %s: %s", type(exc).__name__, business_name, exc)
        return EnrichmentResult(None, "unreachable", None, "low", f"Website fetch failed: {type(exc).__name__}.")
    except Exception as exc:  # noqa: BLE001
        log.warning("[enricher] unexpected error for %s: %s", business_name, exc)
        return EnrichmentResult(None, "unreachable", None, "low", f"Unexpected enrichment error: {type(exc).__name__}.")


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #
def _normalize_base(url: str) -> Optional[str]:
    """Return ``scheme://host`` (no path/query) or None if unusable."""
    raw = url.strip()
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    try:
        parts = urlparse(raw)
    except Exception:  # noqa: BLE001
        return None
    if not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


async def _fetch(client: httpx.AsyncClient, url: str) -> Optional[str]:
    try:
        resp = await client.get(url)
    except httpx.HTTPError:
        return None
    if resp.status_code >= 400:
        return None
    ctype = resp.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype:
        return None
    text = resp.text or ""
    if len(text) > MAX_BYTES:
        text = text[:MAX_BYTES]
    return text


# --------------------------------------------------------------------------- #
# Page parsing
# --------------------------------------------------------------------------- #
def _make_soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    # Strip out elements whose text content would otherwise pollute the
    # email regex (script/style) or confuse heading detection (svg/iframe).
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        tag.decompose()
    return soup


def _has_form(html: str) -> bool:
    if "<form" not in html.lower():
        return False
    try:
        soup = _make_soup(html)
    except Exception:  # noqa: BLE001
        return True  # if it parses badly, assume the <form> tag we saw is real
    for form in soup.find_all("form"):
        # Skip search forms — they don't count as "contact via form".
        role = (form.get("role") or "").lower()
        action = (form.get("action") or "").lower()
        cls = " ".join(form.get("class") or []).lower()
        idv = (form.get("id") or "").lower()
        if role == "search" or "search" in cls or "search" in idv or "search" in action:
            continue
        return True
    return False


def _isolate_footer(html: str) -> Optional[str]:
    """Return just the footer fragment of a page, or None if absent."""
    soup = _make_soup(html)
    candidate = soup.find("footer")
    if not candidate:
        candidate = soup.find(attrs={"id": re.compile(r"footer", re.I)})
    if not candidate:
        candidate = soup.find(attrs={"class": re.compile(r"\bfooter\b", re.I)})
    return str(candidate) if candidate else None


# --------------------------------------------------------------------------- #
# Email collection — keeps document order and links each address to the
# nearest *preceding* heading element so we can map it onto a location
# block.
# --------------------------------------------------------------------------- #
@dataclass
class _DiscoveredEmail:
    address: str
    heading: Optional[str]   # text content of nearest preceding heading
    raw_local: str           # part before @
    raw_domain: str          # part after @


def _collect_emails(soup: BeautifulSoup) -> list[_DiscoveredEmail]:
    """Walk the document, collect every email + its nearest heading.

    Three sources are honored:
      * ``mailto:`` anchors (the gold standard — explicit semantic intent),
      * free-text matches via the spec's regex (covers footer "Email us at…"),
      * Cloudflare email-protection blobs (``[data-cfemail]`` attributes
        that the browser would normally hydrate at runtime). Many
        WordPress + Cloudflare sites — ``thecharlesgrp.com`` is one — hide
        every plaintext address behind these, so without decoding them
        we'd fail Priority 1 even on perfectly-structured contact pages.

    Dedup policy: we keep every ``(address, heading)`` pair, even when
    the same address appears under multiple headings. This matters for
    multi-office agencies that share a single inbox across NY / Chicago
    / London blocks — Priority 1 has to be able to match each search
    location to the right block independently. We dedupe only on the
    composite ``(address, heading)`` key, so duplicate plain mailto:
    anchors directly next to a CF blob don't double-count.
    """
    out: list[_DiscoveredEmail] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _record(addr: str, heading: Optional[str]) -> None:
        if _is_placeholder(addr):
            return
        if addr.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")):
            return
        key = (addr.lower(), (heading or "").lower())
        if key in seen_pairs:
            return
        seen_pairs.add(key)
        local, _, domain = addr.partition("@")
        out.append(_DiscoveredEmail(
            address=addr,
            heading=heading,
            raw_local=local.lower(),
            raw_domain=domain.lower(),
        ))

    for el in soup.find_all(True):
        if not isinstance(el, Tag):
            continue

        # 1. Cloudflare-obfuscated emails. We check this BEFORE the
        # mailto/text branches because a CF-protected anchor still
        # carries a `mailto:[email protected]` placeholder href and
        # `[email protected]` body text — neither of which would parse.
        cf_blob = el.get("data-cfemail")
        if cf_blob:
            decoded = _decode_cf_email(cf_blob)
            if decoded and _EMAIL_RE.fullmatch(decoded):
                _record(decoded, _heading_for(el))
                continue

        if el.name == "a":
            href = (el.get("href") or "").strip()
            # Cloudflare also rewrites bare ``mailto:foo@bar.com`` anchors
            # to ``/cdn-cgi/l/email-protection#<hex>``. Catch that shape.
            if "/cdn-cgi/l/email-protection" in href:
                _, _, frag = href.partition("#")
                decoded = _decode_cf_email(frag)
                if decoded and _EMAIL_RE.fullmatch(decoded):
                    _record(decoded, _heading_for(el))
                    continue
            if href.lower().startswith("mailto:"):
                addr = href[7:].split("?", 1)[0].strip()
                if addr and _EMAIL_RE.fullmatch(addr):
                    _record(addr, _heading_for(el))
                    continue

        # Free text inside this element. We deliberately use ``string`` (not
        # ``get_text``) so we don't double-count emails inside child tags
        # — those will be picked up when we visit the child directly.
        if el.string:
            for m in _EMAIL_RE.findall(el.string):
                _record(m, _heading_for(el))

    return out


def _decode_cf_email(hex_blob: str) -> Optional[str]:
    """Decode a Cloudflare email-protection hex blob.

    The format is well-documented and stable: the first byte is the XOR
    key, every following byte is XOR'd against it to recover the
    original character. Invalid/short blobs return None so the caller
    can simply skip them.
    """
    if not hex_blob:
        return None
    blob = hex_blob.strip().lower()
    # Tolerate inputs like ``#abcd1234`` or full URLs containing the
    # hex blob as their fragment — keep only the trailing hex run.
    blob = re.sub(r"^[^0-9a-f]*", "", blob)
    if len(blob) < 4 or len(blob) % 2 != 0:
        return None
    try:
        raw = bytes.fromhex(blob)
    except ValueError:
        return None
    key = raw[0]
    chars = [chr(b ^ key) for b in raw[1:]]
    text = "".join(chars)
    # Reject any decode that produced non-printable noise — that's a
    # signal the blob wasn't actually a CF email payload.
    if not text or not all(0x20 <= ord(c) < 0x7F for c in text):
        return None
    return text


def _heading_for(element: Tag) -> Optional[str]:
    """Walk backwards in document order to the nearest h1–h6 element.

    BeautifulSoup's ``find_previous`` already does this in document
    order (depth-first, ascending), so the first hit is always the
    closest-preceding heading regardless of nesting depth.
    """
    prev = element.find_previous(_HEADING_TAGS)
    if not prev:
        return None
    text = prev.get_text(" ", strip=True)
    # Collapse internal whitespace; very long headings are almost
    # certainly false-positives (e.g. a hero paragraph mis-tagged as h1).
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > 80:
        return None
    return text


def _is_placeholder(email: str) -> bool:
    e = email.lower()
    return any(pat in e for pat in _PLACEHOLDER_PATTERNS)


# --------------------------------------------------------------------------- #
# Priority resolution
# --------------------------------------------------------------------------- #
def _pick_email_from_html(
    html: str,
    *,
    searched_location: str,
    source: str,
) -> EnrichmentResult:
    soup = _make_soup(html)
    emails = _collect_emails(soup)
    if not emails:
        # If the page is purely a contact form (no addresses anywhere
        # — not even Cloudflare-protected ones), surface that explicitly
        # per the spec's RULES section.
        no_obfuscated = (
            "data-cfemail" not in html
            and "/cdn-cgi/l/email-protection" not in html
        )
        if _has_form(html) and no_obfuscated:
            return EnrichmentResult(
                None, "form_only", None, "low",
                "Page only exposes a contact form, no plaintext email is present.",
            )
        return EnrichmentResult(
            None, source, None, "low",
            "Page was reachable but contained no extractable email addresses.",
        )

    primary = [e for e in emails if not _is_role_skip(e.address)]
    if not primary:
        # Every email is role-based (careers@, etc.). Take the first as
        # an absolute last resort; the spec allows this.
        chosen = emails[0]
        return EnrichmentResult(
            chosen.address, source, None, "low",
            "Only role-based addresses were available; using the first as a last resort.",
        )

    # PRIORITY 1 — Exact location block match. We scan every
    # (address, heading) pair, not just the deduped-by-address list,
    # so a shared inbox that appears under New York / Chicago / London
    # headings can still match each searched_location independently.
    for cand in primary:
        if cand.heading and _location_match(cand.heading, searched_location):
            return EnrichmentResult(
                cand.address, source, cand.heading, "high",
                f"Email found under '{cand.heading}' heading matching searched_location.",
            )

    # For Priorities 2 & 3 the heading is irrelevant — collapse the
    # (address, heading) pairs back down to one representative entry per
    # address so role-de-duplication and "first match" semantics behave
    # the way a human reader expects.
    by_address: dict[str, _DiscoveredEmail] = {}
    for cand in primary:
        by_address.setdefault(cand.address.lower(), cand)
    unique_primary = list(by_address.values())

    # PRIORITY 2 — Domain / local-part hint.
    hints = _location_hints(searched_location)
    for cand in unique_primary:
        hit = _domain_hint_match(cand, hints)
        if hit:
            return EnrichmentResult(
                cand.address, source, None, "medium",
                f"No matching location block; email contains location hint '{hit}'.",
            )

    # PRIORITY 3 — Generic primary inbox.
    for prefix in _GENERIC_PREFIXES:
        for cand in unique_primary:
            if cand.address.lower().startswith(prefix):
                return EnrichmentResult(
                    cand.address, source, None, "low",
                    f"No location signal anywhere on the page; falling back to generic '{prefix.rstrip('@')}' inbox.",
                )

    # Otherwise: just take the first non-skip email.
    chosen = unique_primary[0]
    return EnrichmentResult(
        chosen.address, source, None, "low",
        "Single email present with no clear location signal; chosen as default.",
    )


def _is_role_skip(email: str) -> bool:
    return email.lower().startswith(_SKIP_PREFIXES)


# --------------------------------------------------------------------------- #
# Location matching
# --------------------------------------------------------------------------- #
_PUNCT_RE = re.compile(r"[^\w\s]+")


def _normalize_location(text: str) -> str:
    if not text:
        return ""
    cleaned = _PUNCT_RE.sub(" ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _location_aliases(name: str) -> set[str]:
    """All accepted spellings/codes for a location string.

    Combines:
      * the input itself (normalized + each whitespace token),
      * any canonical city it expands to via :data:`_CITY_ALIASES`,
      * the aliases of that canonical city.
    """
    out: set[str] = set()
    norm = _normalize_location(name)
    if not norm:
        return out
    out.add(norm)
    out.update(t for t in norm.split() if len(t) >= 2)

    for canon, aliases in _CITY_ALIASES.items():
        if canon == norm or canon in norm.split() or canon in out:
            out.add(canon)
            out.update(aliases)
            continue
        for alias in aliases:
            if alias == norm or alias in norm.split():
                out.add(canon)
                out.update(aliases)
                break
    return out


def _location_match(heading: str, searched_location: str) -> bool:
    """True if ``heading`` is plausibly the same place as ``searched_location``.

    The spec is generous: ``"NYC"`` should match ``"New York"``,
    ``"LA"`` should match ``"Los Angeles"``. We resolve both sides to
    a set of accepted spellings and check for any overlap. We also
    accept a direct substring match in either direction (covers cases
    like searched_location = "Brooklyn, NY" / heading = "Brooklyn").
    """
    h_set = _location_aliases(heading)
    s_set = _location_aliases(searched_location)
    if not h_set or not s_set:
        return False
    if h_set & s_set:
        return True
    h_norm = _normalize_location(heading)
    s_norm = _normalize_location(searched_location)
    if not h_norm or not s_norm:
        return False
    if h_norm in s_norm or s_norm in h_norm:
        return True
    return False


def _location_hints(searched_location: str) -> list[str]:
    """Hints we look for inside an email's local-part / domain."""
    hints: set[str] = set()
    for token in _location_aliases(searched_location):
        token = token.strip()
        if not token or len(token) < 2:
            continue
        hints.add(token)
        compact = token.replace(" ", "")
        if compact != token:
            hints.add(compact)
    # Longer hints first so "newyork" gets matched before "ny" in the
    # local-part / domain — that matters for confidence narrative.
    return sorted(hints, key=len, reverse=True)


def _domain_hint_match(cand: _DiscoveredEmail, hints: Iterable[str]) -> Optional[str]:
    """Return the first hint that fires inside the email, or None."""
    haystacks = (cand.raw_local, cand.raw_domain)
    for hint in hints:
        h = hint.lower()
        if len(h) >= 3:
            if any(h in hay for hay in haystacks):
                return hint
        else:
            # 2-char codes (ny, la, sf, hk…) are too noisy as raw
            # substrings — they'd hit "company", "anywhere", etc. Require
            # a token boundary.
            pat = re.compile(rf"(?:^|[^a-z0-9]){re.escape(h)}(?:[^a-z0-9]|$)")
            if any(pat.search(hay) for hay in haystacks):
                return hint
    return None

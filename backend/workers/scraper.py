"""
EluInstnt — OpenStreetMap business scraper
===========================================
We scrape businesses from OpenStreetMap via the public Overpass API.

Why OSM instead of Google Maps?
- Free, no API key, legal to scrape (open data license).
- No headless browser — faster, lower RAM (matters on an 8GB M2).
- Not rate-limited into oblivion like Google Maps scraping.
- Returns structured data with names, phones, websites, addresses.

Pipeline:
    1. Nominatim /search  → resolve user-provided location to a bbox.
    2. Overpass /interpreter → query businesses matching the business_type
       OSM tag filter within that bbox.
    3. Normalize each OSM element into a Lead record.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import random
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import AsyncIterator, Iterable, Optional

import httpx

log = logging.getLogger("eluinstnt.scraper")

# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Independent public Overpass instances, healthiest first. lz4/z.overpass-api.de
# were dropped: they're backends of overpass-api.de (same failure domain).
# overpass.osm.jp is gone; kumi.systems is kept last because it often stalls.
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
# Nominatim/OSM policy requires a UA that HONESTLY identifies the app + a REACHABLE
# contact (stock/library/placeholder UAs are an express violation and get blocked).
# The old "@eluinstnt.local" was a non-reachable placeholder; use a real contact.
USER_AGENT = os.getenv(
    "OSM_USER_AGENT",
    "EluInstnt/1.0 (lead-research desktop app; entitytch@gmail.com)",
)

# --------------------------------------------------------------------------- #
# Business type → OSM tag filter
# --------------------------------------------------------------------------- #
# Each entry is a list of Overpass filter fragments. We OR them together so
# a "dentist" query pulls both amenity=dentist and healthcare=dentist, etc.
# Values are raw Overpass QL fragments intentionally (not Python strings to
# interpolate further) so that adding a new type is a 1-liner.
BUSINESS_TYPE_FILTERS: dict[str, list[str]] = {
    "dentist":              ['["amenity"="dentist"]', '["healthcare"="dentist"]'],
    "plumber":              ['["craft"="plumber"]', '["shop"="plumber"]', '["trade"="plumber"]'],
    "restaurant":           ['["amenity"="restaurant"]'],
    "electrician":          ['["craft"="electrician"]', '["trade"="electrician"]'],
    "lawyer":               ['["office"="lawyer"]'],
    "accountant":           ['["office"="accountant"]'],
    "real estate agent":    ['["office"="estate_agent"]'],
    # Developers and real-estate companies rarely carry a specific tag, so
    # offices are also matched by name (stripped for very large bboxes).
    "real estate":          [
        '["office"="estate_agent"]',
        '["office"="property_management"]',
        '["office"]["name"~"real estate|realty|realtor|properties|housing|builders",i]',
    ],
    "property management":  [
        '["office"="property_management"]',
        '["office"]["name"~"property management|facility management|facilities management|lettings",i]',
    ],
    "hospital":             ['["amenity"="hospital"]', '["healthcare"="hospital"]'],
    "immigration consultant": [
        '["office"]["name"~"immigration|visa|migration|citizenship",i]',
    ],
    "tourism":              [
        '["shop"="travel_agency"]',
        '["office"="travel_agent"]',
        '["office"]["name"~"tours|travels|tourism",i]',
    ],
    "auto repair":          ['["shop"="car_repair"]'],
    "gym":                  ['["leisure"="fitness_centre"]', '["leisure"="sports_centre"]'],
    "hair salon":           ['["shop"="hairdresser"]'],
    "chiropractor":         ['["healthcare"="chiropractor"]'],
    "veterinarian":         ['["amenity"="veterinary"]'],
    "photographer":         ['["craft"="photographer"]', '["shop"="photo"]'],
    "landscaper":           ['["craft"="gardener"]', '["shop"="garden_centre"]'],
    "roofing":              ['["craft"="roofer"]'],
    "hvac":                 ['["craft"="hvac"]'],
    "cleaning service":     ['["office"="cleaning"]', '["shop"="dry_cleaning"]'],
    "pest control":         ['["office"="pest_control"]'],
    "insurance agent":      ['["office"="insurance"]'],
    "financial advisor":    ['["office"="financial"]', '["office"="financial_advisor"]'],
    "marketing agency":     ['["office"="advertising_agency"]', '["office"="marketing"]'],
    "web design":           ['["office"="it"]', '["office"="company"]'],
    # Software / app-dev companies (mobile + web app development houses).
    # OSM tagging for software firms is sparse — office=it is the only
    # well-adopted tag — so we OR in the generic office tags plus a broad
    # name regex covering the words these firms actually put in their names
    # (software / app / web / mobile / tech / digital / systems / solutions).
    # Like the design-agency regex, this name fragment is BROAD and gets
    # stripped for very large bboxes — see build_overpass_query. On Google
    # Maps the same key becomes the free-text query "software company in
    # <location>", which naturally surfaces mobile- and web-app dev shops.
    "software company":     [
        '["office"="it"]',
        '["office"="software"]',
        '["office"="company"]',
        # Dropped the broadest terms ("digital"/"solutions") that mostly matched
        # non-software local businesses ("Cleaning Solutions", "Digital Prints"); the
        # Brave source now carries dev-shop recall, so favour precision here.
        '["name"~"software|webdev|app dev|mobile app|it services|systems",i]',
    ],
    # Design agencies are poorly tagged in OSM — most don't declare an
    # office=graphic_design tag. We cast a wide net across the handful of
    # relevant tags AND fall back to a case-insensitive name regex
    # (design / agency / studio / creative). The name-regex fragment is
    # BROAD and gets stripped for very large bboxes — see
    # build_overpass_query / _MAX_BROAD_BBOX_DEG2.
    "design agency":        [
        '["office"="graphic_design"]',
        '["office"="web_design"]',
        '["office"="advertising_agency"]',
        '["office"="it"]',
        '["craft"="designer"]',
        '["shop"="graphic_design"]',
        '["name"~"design|agency|studio|creative",i]',
    ],
    # B2B software niches. Like "software company", these verticals are barely
    # tagged in OSM, so we OR broad office tags with a name regex and lean on
    # the Google Maps free-text query ("<niche> company in <location>"). The
    # name-regex fragment is stripped for very large bboxes (build_overpass_query).
    "ai company":           [
        '["office"="it"]',
        '["office"="software"]',
        '["office"="company"]',
        '["name"~"artificial intelligence|machine learning|deep learning|generative|neural network",i]',
    ],
    "generative ai company": [
        '["office"="it"]',
        '["office"="software"]',
        '["office"="company"]',
        '["name"~"generative|genai|llm|diffusion|foundation model|prompt",i]',
    ],
    "robotics company":     [
        '["office"="it"]',
        '["office"="company"]',
        '["industrial"]',
        '["name"~"robot|robotics|automation|drone|autonomous|mechatronic",i]',
    ],
    "defense company":      [
        '["office"="company"]',
        '["office"="it"]',
        '["name"~"defense|defence|aerospace|military|tactical|munitions",i]',
    ],
    "fintech company":      [
        '["office"="financial"]',
        '["office"="it"]',
        '["office"="company"]',
        '["name"~"fintech|payment|payments|banking|wallet|finance|neobank",i]',
    ],
    "proptech company":     [
        '["office"="estate_agent"]',
        '["office"="it"]',
        '["office"="company"]',
        '["name"~"proptech|property|realty|housing|lettings|real estate",i]',
    ],
    "healthtech company":   [
        '["office"="it"]',
        '["office"="company"]',
        '["name"~"healthtech|medtech|health|medical|telehealth|clinic|patient",i]',
    ],
    "florist":              ['["shop"="florist"]'],
    "bakery":               ['["shop"="bakery"]'],
    "coffee shop":          ['["amenity"="cafe"]'],
    "spa":                  ['["leisure"="spa"]', '["shop"="massage"]'],
}

# Countries where this app focuses (used only as a hint if geocoding is
# ambiguous; we do not hard-filter).
SUPPORTED_COUNTRIES = {
    "United States", "United Kingdom", "Canada",
    "Australia", "Ireland", "Germany", "France",
    "Netherlands", "Spain", "Italy", "Sweden", "Norway",
}

# --------------------------------------------------------------------------- #
# Scraper-level error type (carries a short user-facing message)
# --------------------------------------------------------------------------- #
class ScraperError(RuntimeError):
    """Raised when the scraper cannot complete.  `message` is user-facing."""
    def __init__(self, message: str, cause: Optional[Exception] = None):
        super().__init__(message)
        self.message = message
        self.__cause__ = cause


# Overpass bboxes larger than this (lat° × lon°) likely timeout or 429 when
# a broad name-regex filter is included.  Above this threshold we drop the
# name-regex fragments so only explicit tag filters survive.
_MAX_BROAD_BBOX_DEG2 = 0.5   # ≈ ~0.7°×0.7° (~75km²) — anything bigger drops name-regex
# Overpass server-side timeouts. Country-sized area queries measured 40-100s
# on the public instances, so big regions get a longer budget.
_OVERPASS_TIMEOUT_SEC = 90
_OVERPASS_TIMEOUT_LARGE_SEC = 180
_LARGE_REGION_DEG2 = 25.0
# Hedged requests: if a mirror hasn't answered after this long, race the next
# one alongside it (first good answer wins, the rest are cancelled).
_OVERPASS_HEDGE_SEC = 25.0
# A Nominatim MultiPolygon part counts toward the "core" bbox when its area
# is at least this share of the largest part. Drops far-flung territories
# (Norway's Bouvet Island sits at -54° and blew its bbox up to 6000°²).
_CORE_PART_MIN_SHARE = 0.15


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass
class ResolvedLocation:
    """A location resolved from a free-text query into something queryable."""
    display_name: str
    city: str
    country: str
    south: float
    west: float
    north: float
    east: float
    country_code: str = ""   # ISO-3166 alpha-2 (e.g. "GB"), for phone-region validation
    osm_type: str = ""       # Nominatim's "relation" / "way" / "node"
    osm_id: int = 0
    # Per-source result counts / errors from scrape_all_sources, so a run
    # that ends with zero leads can say why.
    source_summary: str = ""

    @property
    def bbox_overpass(self) -> str:
        """Overpass expects south,west,north,east."""
        return f"{self.south},{self.west},{self.north},{self.east}"

    @property
    def bbox_area_deg2(self) -> float:
        return abs((self.north - self.south) * (self.east - self.west))

    @property
    def overpass_area_id(self) -> Optional[int]:
        """Overpass area id for the exact boundary (None for point results)."""
        if not self.osm_id:
            return None
        if self.osm_type == "relation":
            return 3_600_000_000 + self.osm_id
        if self.osm_type == "way":
            return 2_400_000_000 + self.osm_id
        return None


@dataclass
class OsmBusiness:
    """Normalized business record from any map source.

    Despite the legacy ``Osm`` name (kept for import compatibility) this is
    also what the Google Maps scraper returns — ``source`` carries the
    provenance so the pipeline can persist it on the `leads.source` column.
    """
    osm_type: str
    osm_id: int
    lat: Optional[float]
    lon: Optional[float]
    name: str
    website: Optional[str] = None
    phone: Optional[str] = None
    whatsapp: Optional[str] = None
    linkedin: Optional[str] = None
    facebook: Optional[str] = None
    twitter: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    raw_tags: dict = field(default_factory=dict)
    source: str = "openstreetmap"  # "openstreetmap" | "google_maps" | "overture"


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #
def _http_client(timeout: float = 30.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=10.0),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        follow_redirects=True,
    )


async def resolve_location(query: str) -> ResolvedLocation:
    """Turn a free-text location string into a bbox using Nominatim.

    Raises `ScraperError` if the location cannot be geocoded.
    """
    try:
        async with _http_client(timeout=15.0) as client:
            resp = await client.get(
                NOMINATIM_URL,
                params={
                    "q": query,
                    "format": "json",
                    "addressdetails": "1",
                    "limit": "1",
                    # Simplified outline (a few KB even for a country) so we
                    # can trim far-flung territories off the bbox.
                    "polygon_geojson": "1",
                    "polygon_threshold": "0.05",
                },
            )
            resp.raise_for_status()
            rows = resp.json()
    except httpx.HTTPError as exc:
        raise ScraperError(
            f"Nominatim unreachable: {type(exc).__name__}: {exc}", cause=exc
        ) from exc

    if not rows:
        raise ScraperError(
            f'Location not recognised: "{query}". '
            'Try a more specific place name, e.g. "Sylhet, Bangladesh".'
        )

    row = rows[0]
    bbox = row.get("boundingbox") or []
    if len(bbox) != 4:
        raise ScraperError(
            f'Nominatim returned no bounding box for "{query}".'
        )
    # Nominatim bbox order is [south, north, west, east] as strings.
    south, north, west, east = (float(x) for x in bbox)
    core = _core_bbox(row.get("geojson"))
    if core:
        south, west, north, east = core
    a = row.get("address") or {}
    try:
        osm_id = int(row.get("osm_id") or 0)
    except (TypeError, ValueError):
        osm_id = 0
    return ResolvedLocation(
        display_name=row.get("display_name", query),
        city=(
            a.get("city") or a.get("town") or a.get("village")
            or a.get("hamlet") or a.get("county") or query
        ),
        country=a.get("country") or "",
        country_code=(a.get("country_code") or "").upper(),  # Nominatim addressdetails
        south=south, west=west, north=north, east=east,
        osm_type=str(row.get("osm_type") or ""),
        osm_id=osm_id,
    )


def _core_bbox(geojson: Optional[dict]) -> Optional[tuple[float, float, float, float]]:
    """(south, west, north, east) around the main parts of a MultiPolygon.

    Nominatim's bbox covers every part of a boundary, so remote islands and
    territories inflate it massively (Norway → Bouvet Island to the Arctic,
    spanning most of Western Europe). Area-only sources (Overture, the OSM
    bbox fallback) then scan huge swathes of other countries. We keep parts
    whose true area is at least _CORE_PART_MIN_SHARE of the largest part.
    """
    if not geojson or geojson.get("type") != "MultiPolygon":
        return None
    parts: list[tuple[float, float, float, float, float]] = []
    for poly in geojson.get("coordinates") or []:
        ring = poly[0] if poly else []
        if len(ring) < 3:
            continue
        lons = [p[0] for p in ring]
        lats = [p[1] for p in ring]
        twice_area = sum(
            x1 * y2 - x2 * y1
            for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1])
        )
        # Planar degrees² shrink toward the poles; scale back to true area.
        area = abs(twice_area) / 2 * math.cos(math.radians(sum(lats) / len(lats)))
        parts.append((area, min(lats), min(lons), max(lats), max(lons)))
    if not parts:
        return None
    biggest = max(p[0] for p in parts)
    keep = [p for p in parts if p[0] >= biggest * _CORE_PART_MIN_SHARE]
    return (
        min(p[1] for p in keep), min(p[2] for p in keep),
        max(p[3] for p in keep), max(p[4] for p in keep),
    )


def normalize_business_type(raw: str) -> str:
    return (raw or "").strip().lower()


def _is_broad_regex(fragment: str) -> bool:
    """Return True if a filter fragment is an unanchored name regex."""
    return '"name"~' in fragment


def build_overpass_query(
    loc: ResolvedLocation,
    business_type: str,
    hard_cap: int = 200,
    *,
    use_area: bool = True,
) -> str:
    """Build an Overpass QL query for a business type within the location.

    When Nominatim resolved a boundary (relation/way) we search inside its
    exact outline via an Overpass ``area``; otherwise we fall back to the
    bbox. For very large regions (Division / State level) we strip name-regex
    fragments so we only keep explicit structural tags.  Name-regex on a
    giant area causes 504 timeouts or 429 rate-limits on public Overpass.
    """
    key = normalize_business_type(business_type)
    # Free-text types are user input: escape so they can't break out of the QL string.
    safe_key = key.replace("\\", "\\\\").replace('"', '\\"')
    filters = list(BUSINESS_TYPE_FILTERS.get(key) or [f'["name"~"{safe_key}",i]'])

    bbox_area_deg2 = loc.bbox_area_deg2
    is_large_bbox = bbox_area_deg2 > _MAX_BROAD_BBOX_DEG2

    if is_large_bbox:
        safe_filters = [f for f in filters if not _is_broad_regex(f)]
        if safe_filters:
            log.info(
                "bbox area %.2f°² > %.1f°² — dropping %d name-regex fragment(s) "
                "to avoid Overpass timeout",
                bbox_area_deg2, _MAX_BROAD_BBOX_DEG2, len(filters) - len(safe_filters),
            )
            filters = safe_filters
        else:
            log.warning(
                "bbox area %.2f°² is very large and all filters are name-regex — "
                "query will be slow", bbox_area_deg2,
            )

    area_id = loc.overpass_area_id if use_area else None
    if area_id:
        prelude = f"area(id:{area_id})->.searchArea;\n"
        scope = "(area.searchArea)"
    else:
        prelude = ""
        scope = f"({loc.bbox_overpass})"
    # nwr = nodes + ways + relations. "out center tags" gives us a single
    # representative lat/lon per way/relation plus all tags.
    union = "\n  ".join(f"nwr{f}{scope};" for f in filters)
    timeout = (
        _OVERPASS_TIMEOUT_LARGE_SEC if bbox_area_deg2 > _LARGE_REGION_DEG2
        else _OVERPASS_TIMEOUT_SEC
    )
    # Explicit [maxsize] (64 MB) instead of the 512 MB default keeps a runaway
    # query from consuming a giant Overpass slot (OSM etiquette).
    return f"""
[out:json][timeout:{timeout}][maxsize:67108864];
{prelude}(
  {union}
);
out center tags {hard_cap};
""".strip()


class _MirrorError(Exception):
    pass


async def _overpass_post(endpoint: str, query: str, client_timeout: float) -> list[dict]:
    """One POST to one mirror. Raises _MirrorError with a short reason."""
    mirror_short = endpoint.split("/")[2]
    try:
        async with _http_client(timeout=client_timeout) as client:
            resp = await client.post(endpoint, data={"data": query})
    except httpx.HTTPError as exc:
        log.warning("overpass %s → %s: %s", mirror_short, type(exc).__name__, exc)
        raise _MirrorError(f"{mirror_short}: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        log.warning("overpass %s → HTTP %d", mirror_short, resp.status_code)
        raise _MirrorError(f"{mirror_short}: HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise _MirrorError(f"{mirror_short}: invalid JSON") from exc
    # Overpass reports server-side timeouts/OOM inside a 200 body as "remark".
    remark = str(payload.get("remark") or "")
    if "runtime error" in remark.lower():
        log.warning("overpass %s → %s", mirror_short, remark[:200])
        raise _MirrorError(f"{mirror_short}: {remark[:80]}")
    elements = payload.get("elements", []) or []
    log.info("overpass %s → 200 (%d elements)", mirror_short, len(elements))
    return elements


async def overpass_fetch(query: str, *, client_timeout: float = 110.0) -> list[dict]:
    """POST a query to Overpass using hedged requests across mirrors.

    Starts with the first mirror. If it fails, the next mirror starts
    immediately; if it's merely slow (no answer after _OVERPASS_HEDGE_SEC),
    the next mirror is raced alongside it. The first good answer wins and
    the rest are cancelled. Country-sized queries routinely take 40-100s
    and single mirrors 502 under load, so racing beats sequential retries.

    Raises `ScraperError` (with a human-readable message) if every mirror fails.
    """
    mirrors = iter(OVERPASS_MIRRORS)
    pending: set[asyncio.Task] = set()
    errors: list[str] = []

    def _launch_next() -> bool:
        endpoint = next(mirrors, None)
        if endpoint is None:
            return False
        pending.add(asyncio.create_task(_overpass_post(endpoint, query, client_timeout)))
        return True

    _launch_next()
    try:
        while pending:
            done, _ = await asyncio.wait(
                pending, timeout=_OVERPASS_HEDGE_SEC, return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                _launch_next()  # slow, not failed: hedge with another mirror
                continue
            for task in done:
                pending.discard(task)
                exc = task.exception()
                if exc is None:
                    return task.result()
                errors.append(str(exc))
                _launch_next()
    finally:
        for task in pending:
            task.cancel()

    summary = "; ".join(errors) if errors else "all mirrors failed"
    raise ScraperError(
        f"Overpass API unavailable — {summary}. "
        "The public Overpass servers may be busy. Try again in a minute.",
    )


def _first(tags: dict, *keys: str) -> Optional[str]:
    for k in keys:
        v = tags.get(k)
        if v:
            return v.strip()
    return None


def _format_address(tags: dict) -> Optional[str]:
    parts: list[str] = []
    hn = tags.get("addr:housenumber")
    street = tags.get("addr:street")
    if street:
        parts.append(f"{hn} {street}".strip() if hn else street)
    city = tags.get("addr:city")
    if city:
        parts.append(city)
    pc = tags.get("addr:postcode")
    if pc:
        parts.append(pc)
    country = tags.get("addr:country")
    if country:
        parts.append(country)
    return ", ".join(parts) if parts else None


def _normalize_website(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    if not url:
        return None
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return f"https://{url}"


# Matches a phone number inside a wa.me / api.whatsapp.com click-to-chat link.
_WA_NUMBER_RE = re.compile(
    r"(?:wa\.me|api\.whatsapp\.com/send\?phone=)/?\+?(\d{8,15})", re.I
)


def _extract_whatsapp(tags: dict) -> Optional[str]:
    """Pull a WhatsApp number from OSM contact tags.

    OSM tags WhatsApp inconsistently: ``contact:whatsapp`` (most common),
    a bare ``whatsapp`` tag, or sometimes only a wa.me link tucked into a
    URL field. The value may be a raw number ("+8801…") or a wa.me URL.
    We return a number-ish string; final formatting for the click-to-chat
    link is done later by ``whatsapp_writer.clean_phone_for_whatsapp``.
    """
    raw = _first(tags, "contact:whatsapp", "whatsapp")
    if not raw:
        # No explicit tag — scan URL-ish fields for an embedded wa.me link.
        for key in ("contact:website", "website", "url"):
            v = (tags.get(key) or "").lower()
            if "wa.me" in v or "whatsapp.com" in v:
                raw = tags.get(key)
                break
    if not raw:
        return None

    m = _WA_NUMBER_RE.search(raw)
    if m:
        return m.group(1)

    # Not a URL — treat as a number/handle if it carries enough digits.
    digits = "".join(ch for ch in raw if ch.isdigit())
    return raw.strip()[:50] if len(digits) >= 8 else None


def _extract_linkedin(tags: dict) -> Optional[str]:
    """Pull a LinkedIn profile/company URL from OSM contact tags."""
    raw = _first(tags, "contact:linkedin", "linkedin")
    if not raw:
        return None
    url = _normalize_website(raw)
    return url[:500] if url else None


def _extract_social(tags: dict, *keys: str, host: str) -> Optional[str]:
    """Pull a social profile URL from OSM contact tags.

    OSM tags socials under both the bare key (``facebook``) and the
    ``contact:`` scheme (``contact:facebook``); the value can be a full URL
    or a bare handle. We normalize handles into a URL on ``host`` so the
    lead row stores something clickable. Previously facebook/twitter tags
    were dropped at scrape time and only recovered later by the website
    analyzer — capturing them here means more reach channels per lead.
    """
    raw = _first(tags, *keys)
    if not raw:
        return None
    raw = raw.strip()
    low = raw.lower()
    if low.startswith("http://") or low.startswith("https://"):
        return raw[:500]
    if host in low:
        return _normalize_website(raw)[:500]
    handle = raw.lstrip("@").strip("/")
    if not handle:
        return None
    return f"https://{host}/{handle}"[:500]


def normalize_element(element: dict, loc: ResolvedLocation) -> Optional[OsmBusiness]:
    tags = element.get("tags") or {}
    name = _first(tags, "name", "operator", "brand")
    if not name:
        return None  # unnamed POI — useless for outreach

    lat = element.get("lat")
    lon = element.get("lon")
    if lat is None or lon is None:
        center = element.get("center") or {}
        lat = center.get("lat")
        lon = center.get("lon")

    return OsmBusiness(
        osm_type=element.get("type", "node"),
        osm_id=int(element.get("id", 0)),
        lat=lat,
        lon=lon,
        name=name[:255],
        website=_normalize_website(
            _first(tags, "website", "contact:website", "url")
        ),
        phone=_first(tags, "contact:phone", "phone", "contact:mobile", "mobile"),
        whatsapp=_extract_whatsapp(tags),
        linkedin=_extract_linkedin(tags),
        facebook=_extract_social(tags, "contact:facebook", "facebook", host="facebook.com"),
        twitter=_extract_social(tags, "contact:twitter", "twitter", "contact:x", host="twitter.com"),
        email=_first(tags, "contact:email", "email"),
        address=_format_address(tags),
        city=tags.get("addr:city") or loc.city or None,
        country=tags.get("addr:country") or loc.country or None,
        raw_tags=tags,
    )


def _contact_rank(b: OsmBusiness) -> int:
    """How reachable a business is: email > website > phone."""
    return (3 if b.email else 0) + (2 if b.website else 0) + (1 if (b.phone or b.whatsapp) else 0)


async def scrape_businesses(
    location_query: str,
    business_type: str,
    *,
    max_results: int = 200,
    loc: Optional[ResolvedLocation] = None,
) -> tuple[ResolvedLocation, list[OsmBusiness]]:
    """High-level entry used by the pipeline worker.

    Pass ``loc`` to reuse an already-resolved location (skips Nominatim).
    Raises `ScraperError` on geocoding failure or Overpass unavailability.
    Returns (loc, []) when the query succeeded but matched nothing.
    """
    if loc is None:
        loc = await resolve_location(location_query)
    # Overpass returns elements in id order, not by usefulness, so fetch a
    # bigger pool and keep the ones we can actually contact.
    fetch_cap = min(max_results * 4, 2000)
    large = loc.bbox_area_deg2 > _LARGE_REGION_DEG2
    client_timeout = (_OVERPASS_TIMEOUT_LARGE_SEC if large else _OVERPASS_TIMEOUT_SEC) + 20
    query = build_overpass_query(loc, business_type, hard_cap=fetch_cap)
    elements = await overpass_fetch(query, client_timeout=client_timeout)
    if not elements and loc.overpass_area_id and not large:
        # Not every boundary has a precomputed Overpass area; an empty area
        # result can mean "area missing", so retry once on the bbox.
        query = build_overpass_query(loc, business_type, hard_cap=fetch_cap, use_area=False)
        elements = await overpass_fetch(query, client_timeout=client_timeout)

    out: list[OsmBusiness] = []
    seen: set[tuple[str, int]] = set()
    for el in elements:
        key = (el.get("type", "node"), int(el.get("id", 0)))
        if key in seen:
            continue
        seen.add(key)
        biz = normalize_element(el, loc)
        if biz is not None:
            out.append(biz)
    # Shuffle a bit so repeated runs don't feel identical, then float the
    # contactable ones to the top (sort is stable, so ties stay shuffled).
    random.shuffle(out)
    out.sort(key=_contact_rank, reverse=True)
    return loc, out[:max_results]


async def iter_with_delay(items: Iterable, min_sec: float, max_sec: float) -> AsyncIterator:
    """Yield items one by one with a small randomized delay between them."""
    min_sec = max(0.0, float(min_sec))
    max_sec = max(min_sec, float(max_sec))
    first = True
    for it in items:
        if not first and max_sec > 0:
            await asyncio.sleep(random.uniform(min_sec, max_sec))
        first = False
        yield it


# --------------------------------------------------------------------------- #
# Hybrid scraper (Google Maps primary + OSM augmentation)
# --------------------------------------------------------------------------- #
# Hosts shared by many unrelated businesses (social pages, link-in-bio,
# Google Sites/short links). Keying dedupe on them would collapse every
# Facebook-only business into a single lead. Subdomains match too.
_SHARED_HOSTS = frozenset({
    "facebook.com", "fb.com", "instagram.com", "instagr.am", "linkedin.com",
    "twitter.com", "x.com", "tiktok.com", "youtube.com", "youtu.be",
    "wa.me", "whatsapp.com", "t.me", "telegram.me",
    "linktr.ee", "beacons.ai", "lnk.bio",
    "google.com", "goo.gl", "g.page",
})


def website_dedupe_host(url: Optional[str]) -> str:
    """Website host usable as a business identity ("" if absent or shared)."""
    if not url:
        return ""
    try:
        host = (urllib.parse.urlparse(url if "//" in url else f"//{url}").hostname or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if not host or any(host == h or host.endswith("." + h) for h in _SHARED_HOSTS):
        return ""
    return host


def _dedupe_keys(b: OsmBusiness) -> list[tuple]:
    """Every identity key for a business; two rows sharing ANY key are one.

    A single "strongest" key never matched across sources: a Google row was
    keyed by place_id while the same business from OSM was keyed by website,
    so the two never met. Keys:
      1. Google place_id (present only on gmaps rows).
      2. Normalized website host (kills scheme/www/path noise).
      3. Normalized phone digits.
      4. Lowercased name + rounded lat/lon (~100m grid).
    """
    keys: list[tuple] = []
    pid = (b.raw_tags or {}).get("gmaps_place_id")
    if pid:
        keys.append(("pid", pid))
    host = website_dedupe_host(b.website)
    if host:
        keys.append(("web", host))
    if b.phone:
        digits = "".join(ch for ch in b.phone if ch.isdigit())
        if len(digits) >= 8:
            # Last 8 absorbs country-code drift ("+47 22203496" vs "22203496");
            # 9 broke for 8-digit national numbers (Norway, Denmark, …).
            keys.append(("tel", digits[-8:]))
    lat = round(b.lat, 3) if isinstance(b.lat, (int, float)) else None
    lon = round(b.lon, 3) if isinstance(b.lon, (int, float)) else None
    if (lat is not None and lon is not None) or not keys:
        keys.append(("name", b.name.lower().strip(), lat, lon))
    return keys


def _merge_sources(
    primary: list[OsmBusiness],
    secondary: list[OsmBusiness],
) -> list[OsmBusiness]:
    """Merge two source lists, keeping ``primary`` order and only pulling
    in secondary rows that share no dedupe key with a row we've seen.  When
    a secondary row collides we still enrich the existing row with missing
    fields (website / phone / address) so cross-source data is additive.
    """
    by_key: dict[tuple, OsmBusiness] = {}
    out: list[OsmBusiness] = []
    for b in primary:
        for k in _dedupe_keys(b):
            by_key.setdefault(k, b)
        out.append(b)
    for b in secondary:
        keys = _dedupe_keys(b)
        existing = next((by_key[k] for k in keys if k in by_key), None)
        if existing is not None:
            # Record that a 2nd source corroborated this business (e.g. "google_maps+osm")
            # — the realness score credits multi-source leads.
            srcs = {s for s in (str(existing.source or "").split("+") + [str(b.source or "")]) if s}
            if srcs:
                existing.source = "+".join(sorted(srcs))
            existing.website = existing.website or b.website
            existing.phone = existing.phone or b.phone
            existing.whatsapp = existing.whatsapp or b.whatsapp
            existing.linkedin = existing.linkedin or b.linkedin
            existing.facebook = existing.facebook or b.facebook
            existing.twitter = existing.twitter or b.twitter
            existing.email = existing.email or b.email
            existing.address = existing.address or b.address
            existing.city = existing.city or b.city
            existing.country = existing.country or b.country
            # The merged row now answers to this row's keys too.
            for k in keys:
                by_key.setdefault(k, existing)
            continue
        for k in keys:
            by_key.setdefault(k, b)
        out.append(b)
    return out


async def scrape_all_sources(
    location_query: str,
    business_type: str,
    *,
    max_results: int = 300,
) -> tuple[ResolvedLocation, list[OsmBusiness]]:
    """Scrape Google Maps, OpenStreetMap and Overture in parallel, merge + dedupe.

    Google Maps is the primary source (far more businesses for the
    typical outreach use-case, especially outside Europe/NA). OSM and
    Overture are queried concurrently and used to:
      - fill the gap when GMaps returns fewer than ``max_results``,
      - back us up if Playwright/Chromium is unavailable,
      - contribute unique businesses GMaps happened to miss,
      - add contacts GMaps lacks (Overture often carries emails).

    Any source failing is non-fatal as long as another produces results.
    We only raise ``ScraperError`` when nothing at all came back and the
    location or OSM failed hard.
    """
    # Import here (not at module top) so this file stays importable in
    # environments where playwright isn't installed yet — the gmaps
    # module itself is a pure-python file, but this makes the
    # relationship explicit and keeps circular-import risk at zero.
    from workers.gmaps_scraper import scrape_gmaps
    from workers.overture_scraper import scrape_overture

    # Resolve once up front (sub-second) so OSM and Overture can run in
    # parallel with Google Maps instead of Overture waiting for both.
    loc_err: Optional[ScraperError] = None
    try:
        loc = await resolve_location(location_query)
    except ScraperError as e:
        loc_err = e
        # Synthesize a stub so Google Maps (free-text query) can still run.
        loc = ResolvedLocation(
            display_name=location_query,
            city=location_query,
            country="",
            south=0.0, west=0.0, north=0.0, east=0.0,
        )

    async def _safe_osm() -> tuple[list[OsmBusiness], Optional[ScraperError]]:
        if loc_err is not None:
            return [], loc_err
        try:
            _, businesses = await scrape_businesses(
                location_query=location_query,
                business_type=business_type,
                max_results=max_results,
                loc=loc,
            )
            return businesses, None
        except ScraperError as e:
            return [], e
        except Exception as e:  # noqa: BLE001
            return [], ScraperError(f"OSM scrape crashed: {e}", cause=e)

    async def _safe_gmaps() -> list[OsmBusiness]:
        try:
            return await scrape_gmaps(
                location_query=location_query,
                business_type=business_type,
                max_results=max_results,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("gmaps scrape crashed: %s", e)
            return []

    async def _safe_overture() -> list[OsmBusiness]:
        # Best-effort and fully isolated: scrape_overture never raises, so a
        # missing duckdb dep or S3 hiccup can't break the run. It needs a
        # real bbox, which the Nominatim-failure stub doesn't have.
        if loc_err is not None:
            return []
        try:
            return await scrape_overture(business_type, loc, max_results=max_results)
        except Exception as e:  # noqa: BLE001 (never let Overture break the run)
            log.warning("[scrape_all_sources] overture source crashed: %s", e)
            return []

    gmaps_results, (osm_results, osm_err), overture_results = await asyncio.gather(
        _safe_gmaps(), _safe_osm(), _safe_overture(),
    )

    # Backfill city/country on gmaps rows from the resolved location so
    # downstream code (email writer, UI) doesn't show empty cells.
    for b in gmaps_results:
        if not b.city:
            b.city = loc.city or None
        if not b.country:
            b.country = loc.country or None

    merged = _merge_sources(gmaps_results, osm_results)
    # Fold Overture's unique rows in and let it enrich existing ones
    # (website / phone / email / socials) via the same dedupe merge.
    if overture_results:
        merged = _merge_sources(merged, overture_results)

    # Source D — Brave Search directories (free tier, opt-in via a Settings key).
    # Fills the software/app-dev-shop gap the map sources under-cover: harvests firm
    # domains from web results so the website crawler can then find their emails.
    # No-op with no key; never breaks the run.
    brave_results: list[OsmBusiness] = []
    try:
        from workers import brave_source
        if brave_source.suits(business_type) and await brave_source.is_configured():
            # Short place name ("Oslo") reads like a real query; Nominatim's
            # display_name ("Oslo, Norge") is long and localized.
            brave_results = await brave_source.search(
                business_type, loc.city or loc.display_name or location_query,
                max_results=max_results, country_code=loc.country_code,
            )
            for b in brave_results:
                b.city = b.city or loc.city or None
                b.country = b.country or loc.country or None
    except Exception as e:  # noqa: BLE001 — never let Brave break the run
        log.warning("[scrape_all_sources] brave source crashed: %s", e)
        brave_results = []

    if brave_results:
        merged = _merge_sources(merged, brave_results)

    # Drop places that aren't the searched type (pharmacies in a hospital
    # search, interior designers in a design-agency search) by category.
    from workers.business_types import filter_relevant
    merged, off_type = filter_relevant(business_type, merged)

    log.info(
        "[scrape_all_sources] %s / %s → gmaps=%d osm=%d overture=%d brave=%d merged=%d off_type=%d",
        location_query, business_type,
        len(gmaps_results), len(osm_results), len(overture_results), len(brave_results), len(merged),
        off_type,
    )
    osm_part = f"OpenStreetMap {len(osm_results)}"
    if osm_err is not None and loc_err is None:
        osm_part += " (Overpass servers unavailable)"
    loc.source_summary = ", ".join(
        [f"Google Maps {len(gmaps_results)}", osm_part, f"Overture {len(overture_results)}"]
        + ([f"Brave {len(brave_results)}"] if brave_results else [])
        + ([f"{off_type} removed as not {business_type}"] if off_type else [])
    )

    # Only fail when nothing came back AND the location/OSM raised; that's
    # the signal that we truly cannot reach any data source.
    if not merged:
        if osm_err and not gmaps_results:
            raise osm_err
        # Genuine zero-result query. Return ([], loc) so the pipeline
        # completes cleanly rather than failing.
        return loc, []

    # Shuffle so repeated runs don't feel identical, then put reachable
    # businesses first so the cap never trims them in favour of dead ends.
    random.shuffle(merged)
    merged.sort(key=_contact_rank, reverse=True)
    return loc, merged[:max_results]

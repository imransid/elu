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
import random
from dataclasses import dataclass, field
from typing import AsyncIterator, Iterable, Optional

import httpx

log = logging.getLogger("eluinstnt.scraper")

# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Multiple Overpass mirrors — we try them in order if one is slow/down.
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
)
USER_AGENT = "EluInstnt/1.0 (local-lead-tool; contact@eluinstnt.local)"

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
# Overpass retry policy
_OVERPASS_MAX_TRIES_PER_MIRROR = 2
_OVERPASS_RETRY_BACKOFF = (4.0, 10.0)  # seconds (1st retry, 2nd retry)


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

    @property
    def bbox_overpass(self) -> str:
        """Overpass expects south,west,north,east."""
        return f"{self.south},{self.west},{self.north},{self.east}"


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
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    raw_tags: dict = field(default_factory=dict)
    source: str = "openstreetmap"  # "openstreetmap" | "google_maps"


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
    a = row.get("address") or {}
    return ResolvedLocation(
        display_name=row.get("display_name", query),
        city=(
            a.get("city") or a.get("town") or a.get("village")
            or a.get("hamlet") or a.get("county") or query
        ),
        country=a.get("country") or "",
        south=south, west=west, north=north, east=east,
    )


def normalize_business_type(raw: str) -> str:
    return (raw or "").strip().lower()


def _is_broad_regex(fragment: str) -> bool:
    """Return True if a filter fragment is an unanchored name regex."""
    return '"name"~' in fragment


def build_overpass_query(loc: ResolvedLocation, business_type: str, hard_cap: int = 200) -> str:
    """Build an Overpass QL query for a business type within a bbox.

    For very large bboxes (Division / State level) we strip name-regex
    fragments so we only keep explicit structural tags.  Name-regex on a
    giant area causes 504 timeouts or 429 rate-limits on public Overpass.
    """
    key = normalize_business_type(business_type)
    filters = list(BUSINESS_TYPE_FILTERS.get(key) or [f'["name"~"{key}",i]'])

    bbox_area_deg2 = (loc.north - loc.south) * (loc.east - loc.west)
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

    bbox = loc.bbox_overpass
    # nwr = nodes + ways + relations. "out center tags" gives us a single
    # representative lat/lon per way/relation plus all tags.
    union = "\n  ".join(f"nwr{f}({bbox});" for f in filters)
    return f"""
[out:json][timeout:60];
(
  {union}
);
out center tags {hard_cap};
""".strip()


async def overpass_fetch(query: str) -> list[dict]:
    """POST a query to Overpass, trying mirrors with retries + backoff.

    Strategy per mirror:
      - Up to _OVERPASS_MAX_TRIES_PER_MIRROR attempts.
      - Retryable: 429, 502, 503, 504, ReadTimeout, ConnectError.
      - Non-retryable: 400 (bad QL) → fail fast to that mirror's next.
      - Exponential backoff from _OVERPASS_RETRY_BACKOFF between retries.

    Raises `ScraperError` (with a human-readable message) if all mirrors
    are exhausted.
    """
    retryable_status = {429, 502, 503, 504}
    retryable_exc = (httpx.TimeoutException, httpx.ConnectError)

    mirror_errors: list[str] = []

    for endpoint in OVERPASS_MIRRORS:
        mirror_short = endpoint.split("/")[2]  # e.g. "overpass-api.de"
        for attempt in range(1, _OVERPASS_MAX_TRIES_PER_MIRROR + 1):
            try:
                async with _http_client(timeout=65.0) as client:
                    resp = await client.post(endpoint, data={"data": query})

                if resp.status_code == 200:
                    payload = resp.json()
                    elements = payload.get("elements", []) or []
                    log.info(
                        "overpass %s attempt %d/%d → 200 (%d elements)",
                        mirror_short, attempt, _OVERPASS_MAX_TRIES_PER_MIRROR, len(elements),
                    )
                    return elements

                log.warning(
                    "overpass %s attempt %d/%d → HTTP %d",
                    mirror_short, attempt, _OVERPASS_MAX_TRIES_PER_MIRROR, resp.status_code,
                )
                if resp.status_code not in retryable_status:
                    # Bad QL or auth — no point retrying this mirror
                    mirror_errors.append(f"{mirror_short}: HTTP {resp.status_code}")
                    break
                err_str = f"{mirror_short}: HTTP {resp.status_code}"

            except retryable_exc as exc:
                log.warning(
                    "overpass %s attempt %d/%d → %s: %s",
                    mirror_short, attempt, _OVERPASS_MAX_TRIES_PER_MIRROR,
                    type(exc).__name__, exc,
                )
                err_str = f"{mirror_short}: {type(exc).__name__}"

            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "overpass %s attempt %d/%d → unexpected %s: %s",
                    mirror_short, attempt, _OVERPASS_MAX_TRIES_PER_MIRROR,
                    type(exc).__name__, exc,
                )
                mirror_errors.append(f"{mirror_short}: {type(exc).__name__}: {exc}")
                break  # non-retryable

            # Wait before retry (not after the last attempt)
            if attempt < _OVERPASS_MAX_TRIES_PER_MIRROR:
                backoff = _OVERPASS_RETRY_BACKOFF[min(attempt - 1, len(_OVERPASS_RETRY_BACKOFF) - 1)]
                log.info("overpass %s — waiting %.1fs before retry", mirror_short, backoff)
                await asyncio.sleep(backoff)
            else:
                mirror_errors.append(err_str)

    summary = "; ".join(mirror_errors) if mirror_errors else "all mirrors failed"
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
        phone=_first(tags, "contact:phone", "phone", "contact:mobile"),
        email=_first(tags, "contact:email", "email"),
        address=_format_address(tags),
        city=tags.get("addr:city") or loc.city or None,
        country=tags.get("addr:country") or loc.country or None,
        raw_tags=tags,
    )


async def scrape_businesses(
    location_query: str,
    business_type: str,
    *,
    max_results: int = 200,
) -> tuple[ResolvedLocation, list[OsmBusiness]]:
    """High-level entry used by the pipeline worker.

    Raises `ScraperError` on geocoding failure or Overpass unavailability.
    Returns (loc, []) when the query succeeded but matched nothing.
    """
    loc = await resolve_location(location_query)
    query = build_overpass_query(loc, business_type, hard_cap=max_results)
    elements = await overpass_fetch(query)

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
    # Shuffle a bit so repeated runs don't feel identical.
    random.shuffle(out)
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
def _dedupe_key(b: OsmBusiness) -> tuple:
    """Key used to dedupe businesses across sources.

    We rank matches by signals in this order (strongest first):
      1. Google place_id (present only on gmaps rows).
      2. Normalized website host (kills scheme/www/path noise).
      3. Normalized phone digits.
      4. Lowercased name + rounded lat/lon (~100m grid).
    """
    pid = (b.raw_tags or {}).get("gmaps_place_id")
    if pid:
        return ("pid", pid)
    host = None
    if b.website:
        try:
            import urllib.parse as _u
            host = (_u.urlparse(b.website).hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
        except Exception:  # noqa: BLE001
            host = None
    if host:
        return ("web", host)
    if b.phone:
        digits = "".join(ch for ch in b.phone if ch.isdigit())
        if len(digits) >= 7:
            return ("tel", digits[-9:])  # last 9 handles country code drift
    lat = round(b.lat, 3) if isinstance(b.lat, (int, float)) else None
    lon = round(b.lon, 3) if isinstance(b.lon, (int, float)) else None
    return ("name", b.name.lower().strip(), lat, lon)


def _merge_sources(
    primary: list[OsmBusiness],
    secondary: list[OsmBusiness],
) -> list[OsmBusiness]:
    """Merge two source lists, keeping ``primary`` order and only pulling
    in secondary rows whose dedupe key we haven't seen.  When a secondary
    row collides we still enrich the primary row with missing fields
    (website / phone / address) so cross-source data is additive.
    """
    by_key: dict[tuple, OsmBusiness] = {}
    out: list[OsmBusiness] = []
    for b in primary:
        k = _dedupe_key(b)
        by_key[k] = b
        out.append(b)
    for b in secondary:
        k = _dedupe_key(b)
        if k in by_key:
            existing = by_key[k]
            existing.website = existing.website or b.website
            existing.phone = existing.phone or b.phone
            existing.email = existing.email or b.email
            existing.address = existing.address or b.address
            existing.city = existing.city or b.city
            existing.country = existing.country or b.country
            continue
        by_key[k] = b
        out.append(b)
    return out


async def scrape_all_sources(
    location_query: str,
    business_type: str,
    *,
    max_results: int = 300,
) -> tuple[ResolvedLocation, list[OsmBusiness]]:
    """Scrape Google Maps **and** OpenStreetMap in parallel, merge + dedupe.

    Google Maps is the primary source (far more businesses for the
    typical outreach use-case, especially outside Europe/NA). OSM is
    queried concurrently and used to:
      - fill the gap when GMaps returns fewer than ``max_results``,
      - back us up if Playwright/Chromium is unavailable,
      - contribute unique businesses GMaps happened to miss.

    Either source failing is non-fatal as long as the other produces
    results. We only raise ``ScraperError`` when BOTH sources fail hard.
    """
    # Import here (not at module top) so this file stays importable in
    # environments where playwright isn't installed yet — the gmaps
    # module itself is a pure-python file, but this makes the
    # relationship explicit and keeps circular-import risk at zero.
    from workers.gmaps_scraper import scrape_gmaps

    async def _safe_osm() -> tuple[Optional[ResolvedLocation], list[OsmBusiness], Optional[ScraperError]]:
        try:
            loc, businesses = await scrape_businesses(
                location_query=location_query,
                business_type=business_type,
                max_results=max_results,
            )
            return loc, businesses, None
        except ScraperError as e:
            return None, [], e
        except Exception as e:  # noqa: BLE001
            return None, [], ScraperError(f"OSM scrape crashed: {e}", cause=e)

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

    gmaps_task = asyncio.create_task(_safe_gmaps())
    osm_task = asyncio.create_task(_safe_osm())
    gmaps_results, (osm_loc, osm_results, osm_err) = await asyncio.gather(gmaps_task, osm_task)

    # Resolve the canonical location — prefer Nominatim's (more reliable
    # for city/country fields) but synthesize a stub if Nominatim failed.
    loc = osm_loc or ResolvedLocation(
        display_name=location_query,
        city=location_query,
        country="",
        south=0.0, west=0.0, north=0.0, east=0.0,
    )

    # Backfill city/country on gmaps rows from the resolved location so
    # downstream code (email writer, UI) doesn't show empty cells.
    for b in gmaps_results:
        if not b.city:
            b.city = loc.city or None
        if not b.country:
            b.country = loc.country or None

    merged = _merge_sources(gmaps_results, osm_results)

    log.info(
        "[scrape_all_sources] %s / %s → gmaps=%d osm=%d merged=%d",
        location_query, business_type,
        len(gmaps_results), len(osm_results), len(merged),
    )

    # Only fail if BOTH sources came back empty AND OSM raised — that's
    # the signal that we truly cannot reach any data source.
    if not merged:
        if osm_err and not gmaps_results:
            raise osm_err
        # Genuine zero-result query. Return ([], loc) so the pipeline
        # completes cleanly rather than failing.
        return loc, []

    random.shuffle(merged)
    return loc, merged[:max_results]

"""
EluInstnt — Overture Maps Places scraper
=========================================
A third lead source alongside Google Maps and OpenStreetMap.

Overture Maps Places (https://overturemaps.org) is a free, open global POI
dataset (75M+ places) published monthly as cloud-native GeoParquet on S3.
It folds in Foursquare, Meta, and Microsoft data and, unlike the paid
map APIs, carries dedicated ``websites`` / ``phones`` / ``emails`` /
``socials`` columns with no API key, no login, and no storage/ToS trap.

We query it with DuckDB straight over S3 (``httpfs``). Overture's STAC
index tells us which of the ~16 parquet files cover the search bbox, so only
those are opened (measured 98s → 35s for a city on a slow link), and the
category / contact / country filters run inside the scan. Rows stream back
under a time budget, so a country-sized query returns what it found so far
instead of timing out empty.

Everything here is best-effort: if ``duckdb`` isn't installed, S3 is
unreachable, or the release 404s, we log and return ``[]`` so the
pipeline keeps running on the other sources. This module never raises.

The release is discovered from the STAC catalog (Overture deletes old
releases after a few months, so a pinned one silently goes dark). Set the
``OVERTURE_RELEASE`` env var to force a specific one.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Optional

import httpx

from workers.scraper import OsmBusiness, ResolvedLocation, normalize_business_type

log = logging.getLogger("eluinstnt.overture")

# Fallback release when the STAC catalog is unreachable (YYYY-MM-DD.N).
# See https://docs.overturemaps.org/release-calendar/
_DEFAULT_RELEASE = "2026-10-21.0"
_STAC_ROOT = "https://stac.overturemaps.org"
_STAC_CACHE_SEC = 6 * 3600
_S3_REGION = "us-west-2"
_PLACES_GLOB = (
    "s3://overturemaps-{region}/release/{release}"
    "/theme=places/type=place/*"
)

# Confidence floor (0..1) — Overture's existence-confidence score. 0.5 drops
# the long tail of low-quality/auto-generated records.
_MIN_CONFIDENCE = 0.50
# Stop collecting rows after this long and keep what we have; the scan keeps
# trickling in on slow links (Norway: 300 rows at 48s, 600 at 116s).
_QUERY_BUDGET_SEC = 150.0
# Grace on top of the budget before we interrupt a fetch that is blocked
# waiting on S3.
_QUERY_GRACE_SEC = 30.0

# Cached STAC lookups: latest release name, and per-release file bboxes.
_latest_release: tuple[float, str] | None = None
_release_files: dict[str, list[tuple[tuple[float, float, float, float], str]]] = {}


# --------------------------------------------------------------------------- #
# business_type -> match substrings (checked against category + name)
# --------------------------------------------------------------------------- #
# Overture's category slugs look like "dentist", "plumber", "software_company",
# "marketing_agency", etc. We match loosely (substring, case-insensitive)
# against the primary category, the alternate categories, AND the business
# name, which mirrors the OSM name-regex approach for verticals that are
# thinly categorised. Unknown types fall back to the words in the type string.
_KEYWORDS: dict[str, list[str]] = {
    "dentist":            ["dentist", "dental"],
    "plumber":            ["plumber", "plumbing"],
    "restaurant":         ["restaurant", "dining"],
    "electrician":        ["electrician", "electrical"],
    "lawyer":             ["lawyer", "law", "attorney", "legal", "solicitor"],
    "accountant":         ["accountant", "accounting", "bookkeep", "cpa"],
    "real estate agent":  ["real_estate", "realtor", "estate_agent", "realty"],
    "real estate":        ["real_estate", "realtor", "estate_agent", "realty",
                           "property", "properties", "builder"],
    "property management": ["property_management", "property management",
                            "facility_management", "facilities management",
                            "lettings"],
    "hospital":           ["hospital", "medical_center", "medical center"],
    "immigration consultant": ["immigration", "visa", "migration", "citizenship"],
    "tourism":            ["travel", "tours", "tour_operator", "tourism",
                           "sightseeing", "safari"],
    "auto repair":        ["auto_repair", "car_repair", "mechanic", "automotive"],
    "gym":                ["gym", "fitness"],
    "hair salon":         ["hair", "salon", "barber"],
    "chiropractor":       ["chiropractor", "chiropractic"],
    "veterinarian":       ["veterinar", "vet", "animal"],
    "photographer":       ["photograph", "photo"],
    "landscaper":         ["landscap", "garden", "lawn"],
    "roofing":            ["roof"],
    "hvac":               ["hvac", "heating", "air_condition"],
    "cleaning service":   ["cleaning", "janitor", "maid"],
    "pest control":       ["pest"],
    "insurance agent":    ["insurance"],
    "financial advisor":  ["financial", "advisor", "wealth"],
    "marketing agency":   ["marketing", "advertis", "agency"],
    "web design":         ["web_design", "web design", "design", "it_service", "software"],
    "software company":   ["software", "app", "web", "mobile", "tech", "digital",
                            "systems", "solutions", "it_service", "saas"],
    "design agency":      ["design", "agency", "studio", "creative", "graphic"],
    "ai company":         ["artificial_intelligence", "machine_learning",
                           "software", "ai", "data"],
    "generative ai company": ["generative", "ai", "software", "data"],
    "robotics company":   ["robot", "automation", "drone", "autonomous"],
    "defense company":    ["defense", "defence", "aerospace", "military"],
    "fintech company":    ["fintech", "payment", "banking", "finance"],
    "proptech company":   ["proptech", "property", "realty", "real_estate"],
    "healthtech company": ["healthtech", "medtech", "health", "medical"],
    "florist":            ["florist", "flower"],
    "bakery":             ["bakery", "baker"],
    "coffee shop":        ["cafe", "coffee"],
    "spa":                ["spa", "massage", "wellness"],
}


def _keywords_for(business_type: str) -> list[str]:
    key = normalize_business_type(business_type)
    if key in _KEYWORDS:
        return _KEYWORDS[key]
    # Fall back to the meaningful words in the type string.
    return [w for w in key.replace("_", " ").split() if len(w) > 2] or [key]


def _keyword_regex(keywords: list[str]) -> str:
    """RE2 pattern matching any keyword in "category name" text.

    Short keywords ("ai", "app", "vet") must stand alone, otherwise "ai"
    matches every "Thai restaurant" and "hair salon". Longer ones stay
    substrings so stems like "veterinar" / "photograph" keep working.
    """
    parts = []
    for kw in keywords:
        esc = re.escape(kw.lower())
        parts.append(f"(^|[^a-z]){esc}([^a-z]|$)" if len(kw) <= 3 else esc)
    return "|".join(parts)


def _has_real_bbox(loc: ResolvedLocation) -> bool:
    try:
        area = abs((loc.north - loc.south) * (loc.east - loc.west))
    except Exception:  # noqa: BLE001
        return False
    return area > 0.0 and not (loc.south == 0 and loc.north == 0)


# --------------------------------------------------------------------------- #
# Field mapping
# --------------------------------------------------------------------------- #
def _first_str(val) -> Optional[str]:
    """First non-empty entry of a (possibly None) DuckDB list/scalar."""
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        for v in val:
            if v:
                return str(v).strip()
        return None
    s = str(val).strip()
    return s or None


def _classify_socials(socials) -> dict:
    """Bucket Overture's ``socials`` URL list into known platforms."""
    out: dict[str, Optional[str]] = {
        "facebook": None, "twitter": None, "linkedin": None,
    }
    if not socials:
        return out
    for raw in socials:
        if not raw:
            continue
        u = str(raw).strip()
        low = u.lower()
        if "facebook.com" in low and not out["facebook"]:
            out["facebook"] = u[:500]
        elif ("twitter.com" in low or "x.com" in low) and not out["twitter"]:
            out["twitter"] = u[:500]
        elif "linkedin.com" in low and not out["linkedin"]:
            out["linkedin"] = u[:500]
    return out


def _row_to_business(row: dict, loc: ResolvedLocation) -> Optional[OsmBusiness]:
    name = (row.get("name") or "").strip()
    if not name:
        return None
    socials = _classify_socials(row.get("socials"))
    website = _first_str(row.get("websites"))
    if website and not (website.startswith("http://") or website.startswith("https://")):
        website = f"https://{website}"
    return OsmBusiness(
        osm_type="overture",
        osm_id=0,
        lat=row.get("ymin"),
        lon=row.get("xmin"),
        name=name[:255],
        website=website,
        phone=_first_str(row.get("phones")),
        email=_first_str(row.get("emails")),
        linkedin=socials["linkedin"],
        facebook=socials["facebook"],
        twitter=socials["twitter"],
        address=_first_str(row.get("addr")),
        city=(row.get("city") or loc.city or None),
        country=(row.get("country") or loc.country or None),
        raw_tags={
            "overture_id": row.get("id"),
            "overture_category": row.get("category"),
            "overture_confidence": row.get("confidence"),
        },
        source="overture",
    )


# --------------------------------------------------------------------------- #
# Release + file discovery (STAC)
# --------------------------------------------------------------------------- #
async def _resolve_release(client: httpx.AsyncClient) -> str:
    """Env override, else STAC's latest release (cached), else the fallback."""
    global _latest_release
    forced = (os.getenv("OVERTURE_RELEASE") or "").strip()
    if forced:
        return forced
    now = time.monotonic()
    if _latest_release and now - _latest_release[0] < _STAC_CACHE_SEC:
        return _latest_release[1]
    try:
        resp = await client.get(f"{_STAC_ROOT}/catalog.json")
        resp.raise_for_status()
        latest = str(resp.json().get("latest") or "").strip()
    except Exception as e:  # noqa: BLE001
        log.info("[overture] STAC catalog unreachable (%s), using %s", e, _DEFAULT_RELEASE)
        return _DEFAULT_RELEASE
    if not latest:
        return _DEFAULT_RELEASE
    _latest_release = (now, latest)
    return latest


async def _place_files(
    client: httpx.AsyncClient, release: str,
) -> list[tuple[tuple[float, float, float, float], str]]:
    """[(xmin, ymin, xmax, ymax), s3_url] for each places file in a release."""
    if release in _release_files:
        return _release_files[release]
    resp = await client.get(f"{_STAC_ROOT}/{release}/places/place/collection.json")
    resp.raise_for_status()
    item_urls = [
        link["href"] for link in resp.json().get("links") or []
        if link.get("rel") == "item" and link.get("href")
    ]

    async def _item(url: str):
        r = await client.get(url)
        r.raise_for_status()
        item = r.json()
        aws = (item.get("assets") or {}).get("aws") or {}
        href = ((aws.get("alternate") or {}).get("s3") or {}).get("href") or aws.get("href")
        bbox = item.get("bbox") or []
        if not href or len(bbox) != 4:
            return None
        return (tuple(float(v) for v in bbox), href)

    items = await asyncio.gather(*(_item(u) for u in item_urls))
    files = [it for it in items if it]
    if files:
        _release_files[release] = files
    return files


def _files_for_bbox(
    files: list[tuple[tuple[float, float, float, float], str]], loc: ResolvedLocation,
) -> list[str]:
    return [
        url for (xmin, ymin, xmax, ymax), url in files
        if xmin <= loc.east and xmax >= loc.west and ymin <= loc.north and ymax >= loc.south
    ]


# --------------------------------------------------------------------------- #
# DuckDB query (runs in a worker thread — blocking)
# --------------------------------------------------------------------------- #
class _QueryState:
    """Shared between the worker thread and the event loop so rows found
    before a timeout are kept and the query can be interrupted."""

    def __init__(self) -> None:
        self.con = None
        self.rows: list[dict] = []


def _query_overture_blocking(
    state: _QueryState,
    loc: ResolvedLocation,
    sources: str,
    keyword_re: str,
    cap: int,
    deadline: float,
) -> None:
    import duckdb  # optional dependency — ImportError handled by the caller

    con = duckdb.connect()
    state.con = con
    try:
        con.execute("INSTALL httpfs; LOAD httpfs;")
        con.execute(f"SET s3_region='{_S3_REGION}';")
        # Let finished row groups stream out as they complete instead of
        # being held back to preserve file order (that's what makes the
        # time budget yield partial results).
        con.execute("SET preserve_insertion_order=false;")

        # bbox.* gives DuckDB a cheap predicate to prune row-groups so only
        # the search area is read off S3. Floats come from our own resolved
        # location and file URLs from Overture's STAC, so f-string
        # interpolation is safe; the user-derived regex and country are
        # bound parameters. Overture renamed `categories` to `taxonomy` +
        # `basic_category` in 2026. We match the specific taxonomy.primary
        # only: basic_category is a coarse group, so "fitness" pulled in
        # snooker halls and bowling alleys as "gyms".
        params: list = [keyword_re]
        country_sql = ""
        if loc.country_code:
            # Big bboxes spill into neighbouring countries; keep rows whose
            # address is in the searched one (or has no country at all).
            country_sql = "AND coalesce(addresses[1].country, ?) = ?"
            params += [loc.country_code, loc.country_code]
        sql = f"""
            SELECT
                id,
                names.primary                        AS name,
                taxonomy.primary                     AS category,
                confidence                           AS confidence,
                websites                             AS websites,
                socials                              AS socials,
                phones                               AS phones,
                emails                               AS emails,
                addresses[1].freeform                AS addr,
                addresses[1].locality                AS city,
                addresses[1].country                 AS country,
                bbox.xmin                            AS xmin,
                bbox.ymin                            AS ymin
            FROM read_parquet({sources})
            WHERE bbox.xmin BETWEEN {loc.west} AND {loc.east}
              AND bbox.ymin BETWEEN {loc.south} AND {loc.north}
              AND confidence >= {_MIN_CONFIDENCE}
              AND coalesce(operating_status, '') <> 'permanently_closed'
              AND (websites IS NOT NULL OR phones IS NOT NULL OR emails IS NOT NULL)
              AND regexp_matches(
                    lower(coalesce(taxonomy.primary, '') || ' ' ||
                          coalesce(names.primary, '')),
                    ?)
              {country_sql}
        """
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        while len(state.rows) < cap and time.monotonic() < deadline:
            batch = cur.fetchmany(100)
            if not batch:
                break
            state.rows.extend(dict(zip(cols, r)) for r in batch)
    except Exception as e:  # noqa: BLE001
        if not state.rows:
            raise
        # Interrupted (or S3 hiccup) after rows arrived: keep the partial set.
        log.info("[overture] scan stopped early (%s), keeping %d rows",
                 type(e).__name__, len(state.rows))
    finally:
        state.con = None
        # Stop any scan still streaming (we hit the cap or the deadline);
        # otherwise close() waits for the whole remaining scan to finish.
        try:
            con.interrupt()
        except Exception:  # noqa: BLE001
            pass
        con.close()


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #
async def scrape_overture(
    business_type: str,
    loc: ResolvedLocation,
    *,
    max_results: int = 300,
) -> list[OsmBusiness]:
    """Query Overture Places for a business type within ``loc``'s bbox.

    Returns a (possibly empty) list of ``OsmBusiness`` with source="overture".
    Never raises — any problem (no duckdb, S3 down, bad release, timeout)
    logs and yields ``[]`` so the hybrid scraper degrades cleanly.
    """
    if not _has_real_bbox(loc):
        log.info("[overture] no usable bbox for %s, skipping", loc.display_name)
        return []
    try:
        import duckdb  # noqa: F401 (optional dependency)
    except ImportError:
        log.warning("[overture] duckdb not installed, skipping (pip install -r requirements.txt)")
        return []

    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
        release = await _resolve_release(client)
        try:
            files = _files_for_bbox(await _place_files(client, release), loc)
        except Exception as e:  # noqa: BLE001 (fall back to scanning every file)
            log.info("[overture] STAC file index unavailable (%s), scanning all files", e)
            files = []
    if files:
        sources = "[" + ", ".join(f"'{u}'" for u in files) + "]"
    else:
        sources = "'" + _PLACES_GLOB.format(region=_S3_REGION, release=release) + "'"

    keyword_re = _keyword_regex(_keywords_for(business_type))
    state = _QueryState()
    started = time.monotonic()
    task = asyncio.create_task(asyncio.to_thread(
        _query_overture_blocking, state, loc, sources, keyword_re,
        max_results, started + _QUERY_BUDGET_SEC,
    ))
    try:
        await asyncio.wait_for(
            asyncio.shield(task), timeout=_QUERY_BUDGET_SEC + _QUERY_GRACE_SEC,
        )
    except asyncio.TimeoutError:
        # A fetch is stuck on S3: stop the scan, keep what already arrived.
        con = state.con
        if con is not None:
            try:
                con.interrupt()
            except Exception:  # noqa: BLE001
                pass
        log.warning("[overture] scan interrupted after %.0fs with %d rows",
                    time.monotonic() - started, len(state.rows))
    except Exception as e:  # noqa: BLE001
        log.warning("[overture] query failed (%s), skipping: %s", type(e).__name__, e)
        return []

    out = [b for b in (_row_to_business(r, loc) for r in list(state.rows)) if b is not None]
    log.info(
        "[overture] %s / %s → %d places from %s file(s) in %.0fs (release %s)",
        loc.display_name, business_type, len(out), len(files) or "all",
        time.monotonic() - started, release,
    )
    return out[:max_results]

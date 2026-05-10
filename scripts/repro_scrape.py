"""
Standalone repro for the OSM scraper.

Runs the same code the pipeline runs — resolve_location() then
overpass_fetch() — but prints everything at each step so we can see
whether a 0-result outcome is:
  (a) a Nominatim miss (location didn't resolve),
  (b) an Overpass error (5xx / 429 / timeout), or
  (c) a successful query that legitimately returned 0 elements.

Usage:
    python scripts/repro_scrape.py "Sylhet, Bangladesh" "design agency"
    python scripts/repro_scrape.py "Sylhet Division, Bangladesh" "design agency"
"""
from __future__ import annotations

import asyncio
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402

from workers.scraper import (  # noqa: E402
    OVERPASS_MIRRORS,
    build_overpass_query,
    normalize_element,
    resolve_location,
    _http_client,
)


async def try_each_mirror(query: str) -> None:
    """Hit every mirror individually so we see per-mirror failure modes."""
    for endpoint in OVERPASS_MIRRORS:
        print(f"\n--- POST {endpoint}")
        t0 = time.monotonic()
        try:
            async with _http_client(timeout=60.0) as client:
                resp = await client.post(endpoint, data={"data": query})
                elapsed = time.monotonic() - t0
                print(f"    status = {resp.status_code}  ({elapsed:.2f}s)")
                if resp.status_code != 200:
                    body = resp.text[:400].replace("\n", " ")
                    print(f"    body[:400] = {body!r}")
                    continue
                payload = resp.json()
                elements = payload.get("elements", []) or []
                print(f"    elements returned = {len(elements)}")
                if elements:
                    sample = elements[0]
                    print(f"    first = type={sample.get('type')} "
                          f"id={sample.get('id')} "
                          f"tags={dict(list((sample.get('tags') or {}).items())[:6])}")
                return
        except httpx.HTTPError as e:
            elapsed = time.monotonic() - t0
            print(f"    httpx error after {elapsed:.2f}s: {type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            print(f"    unexpected {type(e).__name__}: {e}")


async def main(location: str, business_type: str) -> int:
    print(f"[repro] location      = {location!r}")
    print(f"[repro] business_type = {business_type!r}")

    print("\n[1/3] resolve_location(...) via Nominatim")
    loc = await resolve_location(location)
    if not loc:
        print("    -> Nominatim returned no match. Pipeline would mark FAILED here.")
        return 2
    print(f"    display_name = {loc.display_name}")
    print(f"    city/country = {loc.city!r} / {loc.country!r}")
    print(f"    bbox (S,W,N,E) = {loc.south}, {loc.west}, {loc.north}, {loc.east}")
    # Rough area sanity check
    dlat = loc.north - loc.south
    dlon = loc.east - loc.west
    area = dlat * dlon
    print(f"    bbox span     = {dlat:.2f}° lat × {dlon:.2f}° lon  (area={area:.2f}°²)"
          f"  {'⚠ name-regex will be stripped (>0.5°²)' if area > 0.5 else '✓ small enough for name-regex'}")

    print("\n[2/3] build_overpass_query(...)")
    query = build_overpass_query(loc, business_type, hard_cap=200)
    print(query)

    print("\n[3/3] overpass_fetch(...) — trying every mirror explicitly")
    await try_each_mirror(query)
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    try:
        sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])) or 0)
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)

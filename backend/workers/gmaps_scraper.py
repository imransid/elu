"""
EluInstnt — Google Maps business scraper
==========================================
Playwright-driven scraper for Google Maps. Complements the OSM/Overpass
scraper in ``workers.scraper`` because Google Maps has dramatically
better business coverage in regions where OSM tagging is sparse (most
of Asia, South America, Africa — anywhere OSM's volunteer mapping
community is thin).

Why headless browser (not HTTP)?
- The Google Maps ``/maps/search`` page is fully client-rendered.
  There's no stable public JSON endpoint we can reach with plain
  ``httpx`` and survive a Google UI refactor.
- Playwright is already a project dependency (``requirements.txt``) and
  Chromium ships installed in the dev environment, so the incremental
  cost is zero.

Strategy:
    1. Build a free-text query: ``"<business_type> in <location>"``.
    2. Navigate Chromium to ``https://www.google.com/maps/search/<q>``.
    3. Dismiss the EU consent banner if it shows up.
    4. Scroll the results feed until no new cards load (or we hit the
       "You've reached the end" sentinel, or our ``max_results`` cap).
    5. Extract name / website / phone / address / rating / lat+lon from
       every card in one ``page.evaluate`` call (fast, no per-card nav).
    6. Return ``OsmBusiness`` records with ``source="google_maps"`` so
       the rest of the pipeline is unchanged.

Failure mode:
    All exceptions are converted into a ``ScraperError`` OR the caller
    receives an empty list — up to the call site. Google Maps breaking
    must never take down the pipeline; OSM is always available as a
    fallback.
"""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import Optional

from workers.scraper import OsmBusiness, ScraperError

log = logging.getLogger("eluinstnt.gmaps")

# --------------------------------------------------------------------------- #
# Tuning
# --------------------------------------------------------------------------- #
_NAV_TIMEOUT_MS = 45_000
_FEED_SELECTOR = 'div[role="feed"]'
_SCROLL_PAUSE_SEC = 1.4
_SCROLL_MAX_STALE_ROUNDS = 4     # stop if the card count stays flat this many scrolls
_SCROLL_MAX_ROUNDS = 80          # hard ceiling so a runaway loop can't hang
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/123.0.0.0 Safari/537.36"
)

# JavaScript blob that runs in the page context and returns every card
# currently rendered in the feed. Kept deliberately defensive — Google
# re-names CSS classes often, so we rely on stable ARIA roles and
# semantic attributes (``data-value="Website"``, ``href`` shapes, etc).
_EXTRACT_JS = r"""
(() => {
  const feed = document.querySelector('div[role="feed"]');
  if (!feed) return [];

  // Each result card is an <a href="/maps/place/..."> wrapped inside a
  // parent div that also hosts the website/directions buttons. Use the
  // anchor as our anchor (pun intended) so we never miss a card because
  // a class name changed.
  const anchors = Array.from(feed.querySelectorAll('a[href*="/maps/place/"]'));
  const seen = new Set();
  const out = [];

  const phoneRe = /(\+?\d[\d\s().\-]{6,}\d)/;
  const latlonRe = /@(-?\d+\.\d+),(-?\d+\.\d+)/;
  const placeIdRe = /!1s(0x[0-9a-fA-F]+:[0-9a-fA-FxX]+)/;
  const hoursRe  = /\b(Open|Closed|Closes|Opens|Permanently|Temporarily|24 hours)\b/i;
  const addrHint = /\b(Rd|Road|St|Street|Ave|Avenue|Blvd|Boulevard|Lane|Ln|Drive|Dr|Highway|Hwy|Floor|Fl|Tower|Building|Bldg|Block|Suite|Ste|Plaza|Market|Square|Sector)\b/i;
  const ratingRe = /^\s*\d(\.\d)?\s*$/;   // bare rating text (e.g. "4.8")

  for (const a of anchors) {
    const href = a.href || null;
    // The "card" is the nearest ancestor that also holds the buttons row
    // and the textual details. role="article" isn't always set, so walk
    // up until we find the container that hosts BOTH the anchor and the
    // action buttons.
    let card = a.closest('[role="article"]');
    if (!card) {
      card = a;
      for (let i = 0; i < 4 && card.parentElement; i++) {
        card = card.parentElement;
        if (card.querySelector('a[data-value="Website"]') ||
            card.querySelector('button[data-value="Directions"]')) break;
      }
    }
    if (seen.has(card)) continue;
    seen.add(card);

    const ariaName = a.getAttribute('aria-label') || '';
    const headline = card.querySelector(
      '[role="heading"], .qBF1Pd, .fontHeadlineSmall, .NrDZNb'
    );
    const name = (headline?.textContent || ariaName || '').trim();
    if (!name) continue;

    // Website link (if the business has one listed directly in GMaps).
    let website = null;
    const websiteLink =
      card.querySelector('a[data-value="Website"]') ||
      card.querySelector('a[aria-label^="Website"]') ||
      card.querySelector('a[aria-label*="website" i]');
    if (websiteLink) website = websiteLink.href || null;

    // Phone: prefer aria-label of an explicit phone button if present.
    let phone = null;
    const phoneBtn = card.querySelector(
      'button[data-item-id^="phone"], button[aria-label*="hone" i], span[aria-label*="hone" i]'
    );
    if (phoneBtn) {
      const lbl = phoneBtn.getAttribute('aria-label') || phoneBtn.textContent || '';
      const m = lbl.match(phoneRe);
      if (m) phone = m[1].replace(/\s+/g, ' ').trim();
    }
    if (!phone) {
      const txt = card.innerText || '';
      const m = txt.match(phoneRe);
      if (m) phone = m[1].replace(/\s+/g, ' ').trim();
    }

    // Rating & review count
    let rating = null, reviews = null;
    const ratingImg = card.querySelector('[role="img"][aria-label*="star" i]');
    if (ratingImg) {
      const lbl = ratingImg.getAttribute('aria-label') || '';
      const rm = lbl.match(/([0-9]+(?:\.[0-9]+)?)\s*stars?/i);
      const rv = lbl.match(/([0-9][0-9,]*)\s*review/i);
      if (rm) rating = parseFloat(rm[1]);
      if (rv) reviews = parseInt(rv[1].replace(/,/g, ''), 10);
    }

    // Address heuristic: only the narrow ``.W4Efsd`` detail rows — NOT the
    // outer card container — because the outer container's innerText
    // bleeds in the headline + rating + category and poisons the match.
    // Skip segments that are clearly the business name, hours, ratings,
    // categories, or phones.
    let address = null;
    const nameLower = name.toLowerCase();
    const rows = card.querySelectorAll('.W4Efsd');
    for (const r of rows) {
      // Skip rows whose only purpose is to host rating widgets.
      if (r.querySelector('[role="img"][aria-label*="star" i]')) continue;
      const txt = (r.innerText || '').replace(/\s+/g, ' ').trim();
      if (!txt) continue;
      const parts = txt.split('·').map(s => s.trim()).filter(Boolean);
      for (const p of parts) {
        if (hoursRe.test(p)) continue;
        if (ratingRe.test(p)) continue;
        if (phoneRe.test(p) && p.replace(/\D/g, '').length >= 7) continue;
        if (p.length < 6 || p.length > 200) continue;
        if (p.toLowerCase().startsWith(nameLower.slice(0, Math.min(12, nameLower.length)))) continue;
        if (/\d/.test(p) || addrHint.test(p)) { address = p; break; }
      }
      if (address) break;
    }

    let lat = null, lon = null;
    if (href) {
      const m = href.match(latlonRe);
      if (m) { lat = parseFloat(m[1]); lon = parseFloat(m[2]); }
    }

    let placeId = null;
    if (href) {
      const m = href.match(placeIdRe);
      if (m) placeId = m[1];
    }

    out.push({ name, href, website, phone, address, rating, reviews, lat, lon, placeId });
  }
  return out;
})()
"""

_END_MARKER_SNIPPET = "You've reached the end"


# --------------------------------------------------------------------------- #
# Query assembly
# --------------------------------------------------------------------------- #
def _build_query_string(business_type: str, location: str) -> str:
    """Combine into the phrase that works best in the Google Maps search bar."""
    bt = (business_type or "").strip()
    loc = (location or "").strip()
    if bt and loc:
        return f"{bt} in {loc}"
    return bt or loc


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def scrape_gmaps(
    location_query: str,
    business_type: str,
    *,
    max_results: int = 300,
    headless: bool = True,
) -> list[OsmBusiness]:
    """Scrape businesses from Google Maps for ``<business_type> in <location>``.

    Returns an empty list if Playwright / Chromium is unavailable — the
    caller is expected to fall back to the OSM scraper in that case.
    Raises ``ScraperError`` only for hard failures after Playwright has
    successfully launched (e.g. Google returned an unexpected page shape
    we cannot recover from).
    """
    try:
        from playwright.async_api import (
            Error as PWError,
            TimeoutError as PWTimeout,
            async_playwright,
        )
    except ImportError as exc:
        log.warning("playwright not installed: %s — skipping Google Maps", exc)
        return []

    query = _build_query_string(business_type, location_query)
    if not query:
        return []

    url = (
        "https://www.google.com/maps/search/"
        + urllib.parse.quote(query, safe="")
        + "?hl=en&gl=US"
    )
    log.info("[gmaps] navigating to %s", url)

    try:
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(
                    headless=headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                )
            except PWError as exc:
                # Chromium not installed — degrade gracefully so the pipeline
                # can still fall back to OSM without crashing.
                log.warning(
                    "[gmaps] chromium launch failed (%s) — falling back to OSM. "
                    "Run `python -m playwright install chromium` to enable.",
                    exc,
                )
                return []

            context = await browser.new_context(
                user_agent=_USER_AGENT,
                locale="en-US",
                viewport={"width": 1400, "height": 900},
                timezone_id="America/New_York",
            )
            # Skip heavy media to keep RAM + time low on the user's M2/8GB.
            await context.route(
                "**/*",
                lambda route: (
                    asyncio.ensure_future(route.abort())
                    if route.request.resource_type in ("image", "font", "media")
                    else asyncio.ensure_future(route.continue_())
                ),
            )
            page = await context.new_page()

            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=_NAV_TIMEOUT_MS)
            except PWTimeout as exc:
                log.warning("[gmaps] nav timeout: %s", exc)
                await browser.close()
                return []

            # Dismiss the EU consent banner if Google served it.
            await _dismiss_consent(page)

            # Wait for the results feed. Google sometimes bounces us straight
            # to a single place page (zero-text query, exact match, etc.); in
            # that case we extract nothing and let OSM handle fallback.
            try:
                await page.wait_for_selector(_FEED_SELECTOR, timeout=15_000)
            except PWTimeout:
                log.info("[gmaps] no results feed for %r — letting OSM fallback try", query)
                await browser.close()
                return []

            # Scroll until the feed stops producing new cards.
            await _scroll_feed_fully(page, max_results=max_results)

            # One-shot extraction of every card now rendered.
            raw = await page.evaluate(_EXTRACT_JS)
            await browser.close()

    except Exception as exc:  # noqa: BLE001
        log.warning("[gmaps] unexpected failure for %r: %s", query, exc)
        return []

    log.info("[gmaps] extracted %d raw cards for %r", len(raw or []), query)
    return _normalize(raw or [], location=location_query)[:max_results]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
async def _dismiss_consent(page) -> None:
    """Best-effort click on whichever of Google's many consent buttons shows."""
    from playwright.async_api import TimeoutError as PWTimeout  # local import

    selectors = [
        'button[aria-label*="Accept all" i]',
        'button[aria-label*="Reject all" i]',
        'button:has-text("Accept all")',
        'button:has-text("I agree")',
        'button:has-text("Reject all")',
        'form[action*="consent"] button',
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            await btn.click(timeout=1500)
            log.debug("[gmaps] consent dismissed via %s", sel)
            return
        except PWTimeout:
            continue
        except Exception:  # noqa: BLE001
            continue


async def _scroll_feed_fully(page, *, max_results: int) -> None:
    """Scroll the results sidebar until no new cards appear."""
    feed_handle = await page.query_selector(_FEED_SELECTOR)
    if not feed_handle:
        return

    prev = -1
    stale = 0
    for round_ix in range(_SCROLL_MAX_ROUNDS):
        count = await page.evaluate(
            """el => el.querySelectorAll('a[href*="/maps/place/"]').length""",
            feed_handle,
        )
        if count >= max_results:
            log.info("[gmaps] hit cap (%d cards >= %d)", count, max_results)
            break

        # End-of-results sentinel
        body_txt = await page.evaluate("() => document.body?.innerText || ''")
        if _END_MARKER_SNIPPET.lower() in (body_txt or "").lower():
            log.info("[gmaps] reached end sentinel after %d cards", count)
            break

        if count == prev:
            stale += 1
            if stale >= _SCROLL_MAX_STALE_ROUNDS:
                log.info("[gmaps] feed stopped growing at %d cards (round %d)", count, round_ix)
                break
        else:
            stale = 0
        prev = count

        await page.evaluate(
            "el => { el.scrollTop = el.scrollHeight; }", feed_handle
        )
        await asyncio.sleep(_SCROLL_PAUSE_SEC)


def _clean_phone(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = re.sub(r"[^\d+]", "", raw)
    # Must contain at least 7 digits to be plausible
    digits = re.sub(r"\D", "", s)
    if len(digits) < 7:
        return None
    # Keep the + prefix if present
    return ("+" + digits) if raw.strip().startswith("+") else digits


def _clean_website(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    url = raw.strip()
    if not url or "google.com" in url:
        # Google sometimes fills the website slot with a GMB redirector URL
        # pointing back to google.com — that's useless to the analyzer.
        return None
    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url
    return url


def _normalize(raw_cards: list[dict], *, location: str) -> list[OsmBusiness]:
    out: list[OsmBusiness] = []
    seen_place_ids: set[str] = set()
    for i, c in enumerate(raw_cards):
        name = (c.get("name") or "").strip()
        if not name:
            continue

        place_id = c.get("placeId") or ""
        if place_id and place_id in seen_place_ids:
            continue
        if place_id:
            seen_place_ids.add(place_id)

        # Synthesize a stable pseudo-OSM id so dedup works later even if
        # Google doesn't give us a place_id. Hash of name+lat+lon is fine.
        synthetic_id = abs(hash((name.lower(), c.get("lat"), c.get("lon")))) % (10**15)

        out.append(
            OsmBusiness(
                osm_type="gmaps",
                osm_id=int(synthetic_id),
                lat=c.get("lat"),
                lon=c.get("lon"),
                name=name[:255],
                website=_clean_website(c.get("website")),
                phone=_clean_phone(c.get("phone")),
                email=None,
                address=c.get("address"),
                city=None,
                country=None,
                raw_tags={
                    "gmaps_place_id": place_id,
                    "gmaps_href": c.get("href"),
                    "rating": c.get("rating"),
                    "reviews": c.get("reviews"),
                    "scrape_location_query": location,
                },
                source="google_maps",
            )
        )
    return out

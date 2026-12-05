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
    5. Extract name / address / rating / lat+lon / place href from every
       card in one ``page.evaluate`` call.
    6. Open each place page in a small tab pool (time-boxed) for website,
       phone, full address and category. Google's list cards stopped
       carrying website/phone, so without this step every lead was
       contactless and got pruned.
    7. Return ``OsmBusiness`` records with ``source="google_maps"`` so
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

from workers.business_types import maps_query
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
  // Current place hrefs carry coordinates as "!3d<lat>!4d<lon>" (no "@").
  const latlonDataRe = /!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)/;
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
      const m = href.match(latlonDataRe) || href.match(latlonRe);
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

# Scrolls the feed by bringing its last card into view (setting scrollTop on
# the feed alone stopped triggering Google's lazy loader, capping runs at ~20
# cards) and reports the card count + whether the end-of-list marker showed.
_SCROLL_JS = r"""
(() => {
  const feed = document.querySelector('div[role="feed"]');
  if (!feed) return { count: 0, end: true };
  const cards = feed.querySelectorAll('a[href*="/maps/place/"]');
  if (cards.length) cards[cards.length - 1].scrollIntoView({ block: 'end' });
  feed.scrollTop = feed.scrollHeight;
  const end = (feed.innerText || '').toLowerCase().includes("you've reached the end");
  return { count: cards.length, end };
})()
"""

# Runs on a single place page. Google's list cards no longer carry website or
# phone, so these come from the place panel's stable data-item-id attributes.
_DETAIL_JS = r"""
(() => {
  const q = (s) => document.querySelector(s);
  const h1 = q('h1');
  const site = q('a[data-item-id="authority"]');
  const phone = q('button[data-item-id^="phone:tel:"]');
  const addr = q('button[data-item-id="address"]');
  const cat = q('button[jsaction*="category"]');
  const closed = Array.from(document.querySelectorAll('span'))
    .some((s) => (s.textContent || '').trim() === 'Permanently closed');
  return {
    name: h1 ? h1.innerText.trim() : null,
    website: site ? site.href : null,
    phone: phone ? (phone.getAttribute('data-item-id') || '').replace(/^phone:tel:/, '') : null,
    address: addr ? (addr.getAttribute('aria-label') || '').replace(/^\s*Address:\s*/i, '').trim() : null,
    category: cat ? cat.innerText.trim() : null,
    closed,
  };
})()
"""
_DETAIL_READY_SELECTOR = (
    'a[data-item-id="authority"], button[data-item-id^="phone:tel:"], '
    'button[data-item-id="address"]'
)
_DETAIL_CONCURRENCY = 4          # parallel place tabs (light: images/fonts blocked)
_DETAIL_BUDGET_SEC = 210.0       # whole detail phase; unvisited cards keep list data
_DETAIL_NAV_TIMEOUT_MS = 25_000


class _GoogleBlocked(Exception):
    """Google served its /sorry/ "unusual traffic" interstitial."""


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

    # Some types search better under another phrase ("tourism" → "travel agency").
    query = _build_query_string(maps_query(business_type), location_query)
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
            # Skip heavy media to keep RAM + time low on the user's M2/8GB. Use an
            # async handler that AWAITS abort/continue — the old lambda fired them as
            # floating tasks (unawaited), which races the page load and warns.
            async def _route(route):
                if route.request.resource_type in ("image", "font", "media"):
                    await route.abort()
                else:
                    await route.continue_()
            await context.route("**/*", _route)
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
            # to a single place page (exact-match query); read that one place.
            try:
                await page.wait_for_selector(_FEED_SELECTOR, timeout=15_000)
            except PWTimeout:
                raw = await _single_place_card(page)
                if not raw:
                    log.info("[gmaps] no results feed for %r, letting OSM fallback try", query)
                await browser.close()
                return _normalize(raw, location=location_query)

            # Scroll until the feed stops producing new cards.
            await _scroll_feed_fully(page, max_results=max_results)

            # One-shot extraction of every card now rendered.
            raw = (await page.evaluate(_EXTRACT_JS) or [])[:max_results]
            await page.close()

            # List cards carry no website/phone any more, so open each place.
            # A failure here must not throw away the cards we already have.
            try:
                await _enrich_from_place_pages(context, raw)
            except Exception as exc:  # noqa: BLE001
                log.warning("[gmaps] detail phase failed (%s), keeping list data", exc)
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
    prev = -1
    stale = 0
    for round_ix in range(_SCROLL_MAX_ROUNDS):
        state = await page.evaluate(_SCROLL_JS) or {}
        count = int(state.get("count") or 0)
        if count >= max_results:
            log.info("[gmaps] hit cap (%d cards >= %d)", count, max_results)
            break

        if state.get("end"):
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

        await asyncio.sleep(_SCROLL_PAUSE_SEC)


def _with_english(href: str) -> str:
    """Force hl=en so the detail panel's aria labels ("Address: …") are stable."""
    parts = urllib.parse.urlsplit(href)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "hl"]
    query.append(("hl", "en"))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


async def _read_place_page(page, href: str) -> Optional[dict]:
    """Open one place page and pull website / phone / address / category."""
    from playwright.async_api import TimeoutError as PWTimeout  # local import

    await page.goto(_with_english(href), wait_until="domcontentloaded",
                    timeout=_DETAIL_NAV_TIMEOUT_MS)
    if "/sorry/" in page.url:
        raise _GoogleBlocked()
    try:
        await page.wait_for_selector("h1", timeout=10_000)
    except PWTimeout:
        return None
    try:
        await page.wait_for_selector(_DETAIL_READY_SELECTOR, timeout=4_000)
    except PWTimeout:
        pass  # place with no contact rows at all; still read what's there
    return await page.evaluate(_DETAIL_JS)


async def _enrich_from_place_pages(context, cards: list[dict]) -> None:
    """Fill each card in place from its detail page, using a small tab pool.

    Bounded by _DETAIL_BUDGET_SEC so a huge result set can't stall the run;
    cards not reached keep their list-view data. Stops early if Google starts
    serving its rate-limit interstitial.
    """
    todo = [c for c in cards if c.get("href")]
    if not todo:
        return
    queue: asyncio.Queue = asyncio.Queue()
    for c in todo:
        queue.put_nowait(c)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _DETAIL_BUDGET_SEC
    blocked = asyncio.Event()
    done = 0

    async def _worker() -> None:
        nonlocal done
        page = await context.new_page()
        try:
            while not queue.empty() and not blocked.is_set() and loop.time() < deadline:
                card = queue.get_nowait()
                try:
                    detail = await _read_place_page(page, card["href"])
                except _GoogleBlocked:
                    blocked.set()
                    break
                except Exception as exc:  # noqa: BLE001 (one bad place never sinks the batch)
                    log.debug("[gmaps] detail page failed for %s: %s", card.get("name"), exc)
                    continue
                if not detail:
                    continue
                done += 1
                for key in ("website", "phone", "address", "category"):
                    if detail.get(key):
                        card[key] = detail[key]
                card["closed"] = bool(detail.get("closed"))
        finally:
            await page.close()

    await asyncio.gather(*(_worker() for _ in range(min(_DETAIL_CONCURRENCY, len(todo)))))
    if blocked.is_set():
        log.warning("[gmaps] Google rate-limited detail pages after %d/%d places", done, len(todo))
    log.info(
        "[gmaps] detail pages read for %d/%d places (%d with website, %d with phone)",
        done, len(todo),
        sum(1 for c in todo if c.get("website")), sum(1 for c in todo if c.get("phone")),
    )


async def _single_place_card(page) -> list[dict]:
    """When search jumps straight to one place, read it as a one-card result."""
    if "/maps/place/" not in page.url:
        return []
    try:
        await page.wait_for_selector("h1", timeout=5_000)
        detail = await page.evaluate(_DETAIL_JS)
    except Exception:  # noqa: BLE001
        return []
    if not detail or not detail.get("name"):
        return []
    detail["href"] = page.url
    m = re.search(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", page.url) or \
        re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", page.url)
    if m:
        detail["lat"], detail["lon"] = float(m.group(1)), float(m.group(2))
    pid = re.search(r"!1s(0x[0-9a-fA-F]+:[0-9a-fA-FxX]+)", page.url)
    detail["placeId"] = pid.group(1) if pid else None
    return [detail]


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
    if not url:
        return None
    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if host == "google.com" or host.endswith(".google.com"):
        # Google sometimes wraps the real site in a /url?q=<target> redirect.
        if parts.path.startswith("/url"):
            params = urllib.parse.parse_qs(parts.query)
            target = (params.get("q") or params.get("url") or [None])[0]
            return _clean_website(target) if target else None
        # Google Sites pages are real business sites; anything else on
        # google.com (Maps, GMB redirectors) is useless to the analyzer.
        return url if host == "sites.google.com" else None
    return url


def _normalize(raw_cards: list[dict], *, location: str) -> list[OsmBusiness]:
    out: list[OsmBusiness] = []
    seen_place_ids: set[str] = set()
    for i, c in enumerate(raw_cards):
        name = (c.get("name") or "").strip()
        if not name or c.get("closed"):
            continue  # permanently closed businesses are dead leads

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
                    "gmaps_category": c.get("category"),
                    "rating": c.get("rating"),
                    "reviews": c.get("reviews"),
                    "scrape_location_query": location,
                },
                source="google_maps",
            )
        )
    return out

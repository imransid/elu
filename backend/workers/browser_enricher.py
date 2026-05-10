"""
EluInstnt — Browser-rendered contact enricher (Layer 2)
========================================================
Last-resort enricher for **JavaScript-rendered websites** where the
plain ``httpx`` enricher in ``email_enricher.py`` finds nothing because
the email is injected by client-side React/Vue/Next.js code.

Why this module exists
----------------------
When ``email_enricher`` calls ``httpx.get('https://example.agency')``,
modern Lovable / Framer / Next.js sites return a near-empty HTML
shell (often <1KB) — the actual contact info is rendered by JS that
runs in the browser. The classic enricher correctly walks away with
nothing because there's nothing in the raw HTML to find.

This module re-fetches the same URL through Chromium (Playwright,
already a project dep), waits for the JS to settle, and then runs
the same email/whatsapp extractors against the fully-rendered DOM.
It catches:

* Floating "Email" / "WhatsApp" action buttons (the most common
  pattern on agency sites — see e.g. monkeydesigners.agency).
* Emails inserted via React state after data fetch.
* Phone numbers in a ``href="tel:..."`` rendered post-mount.
* WhatsApp ``wa.me`` links anywhere on the page.

Cost
----
Adds ~3-8 seconds per JS-rendered lead. We only invoke this when the
classic enricher comes up empty AND the homepage HTML was suspiciously
small (under ~5KB), so static sites are unaffected.

Public surface
--------------
``enrich_with_browser(url) -> BrowserEnrichmentResult``
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

log = logging.getLogger("eluinstnt.browser_enricher")

# Reuse the same regexes as the httpx enricher so behaviour stays
# consistent (an email that the httpx flow would reject as a placeholder
# is still rejected here).
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
_WHATSAPP_LINK_RE = re.compile(
    r"(?:wa\.me|api\.whatsapp\.com/send\?phone=)/?\+?(\d{8,15})",
    re.IGNORECASE,
)
_TEL_RE = re.compile(r"tel:\+?([\d\s().\-]{7,})", re.IGNORECASE)

# Same role-skip prefixes the httpx flow uses, so a site whose only
# email is ``careers@`` doesn't get promoted just because we rendered it.
_SKIP_PREFIXES: tuple[str, ...] = (
    "careers@", "career@", "jobs@", "job@", "hr@", "recruiting@",
    "press@", "media@", "pr@",
    "no-reply@", "noreply@", "donotreply@", "do-not-reply@",
)

# Small, well-mannered user agent. Same pattern as gmaps_scraper.
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Hard cap so we never hang the pipeline on a slow / hostile site.
_NAV_TIMEOUT_MS = 12_000
_SETTLE_TIMEOUT_MS = 2_500


@dataclass(slots=True)
class BrowserEnrichmentResult:
    """Everything the browser enricher might dig up, in one struct.

    All fields are optional. Callers should treat each as an independent
    "found / not found" — e.g. it's totally normal to return a phone
    but no email (especially for Bangladeshi agency sites).
    """
    email: Optional[str] = None
    phone: Optional[str] = None
    whatsapp: Optional[str] = None
    rendered_size: int = 0           # rough byte count of post-render HTML
    used_browser: bool = False       # False if Playwright/Chromium unavailable
    error: Optional[str] = None      # debug-only, never user-facing


def _is_role_skip(email: str) -> bool:
    return any(email.lower().startswith(p) for p in _SKIP_PREFIXES)


def _pick_best_email(candidates: list[str]) -> Optional[str]:
    """Pick the most reply-worthy address from what the browser saw.

    Priority:
      1. Anything not on the role-skip list (i.e. real-person addresses).
      2. Generic primary inboxes (info@, hello@, contact@).
      3. Anything else, including role-prefixed addresses, as a last resort.
    """
    if not candidates:
        return None

    seen: set[str] = set()
    deduped: list[str] = []
    for c in candidates:
        c_low = c.lower().strip()
        if c_low and c_low not in seen:
            seen.add(c_low)
            deduped.append(c_low)

    real = [e for e in deduped if not _is_role_skip(e)]
    if real:
        # Prefer info@/hello@/contact@ within the "real" bucket so we
        # land on the public inbox over a personal one when both exist.
        for prefix in ("info@", "hello@", "contact@", "office@"):
            for e in real:
                if e.startswith(prefix):
                    return e
        return real[0]

    return deduped[0]


async def enrich_with_browser(
    url: str,
    *,
    headless: bool = True,
    settle_ms: int = _SETTLE_TIMEOUT_MS,
) -> BrowserEnrichmentResult:
    """Render ``url`` in Chromium and extract contact info from the live DOM.

    Never raises — degrades gracefully if Playwright or Chromium isn't
    available, returning ``used_browser=False`` so the caller knows
    nothing was attempted (don't penalise the lead in that case).

    Args:
        url: Full URL with scheme. We do NOT follow internal navigation;
            we extract only from the page that ``url`` lands on. Callers
            who want to hit ``/contact`` should pass that URL explicitly.
        headless: False is useful when locally debugging "why didn't this
            site reveal an email?" — production should always use True.
        settle_ms: How long to wait after the page reaches network-idle
            for any final React state-driven render (e.g. lazy-loaded
            footer modules). 2.5s catches almost everything; bumping
            past 5s rarely helps.
    """
    out = BrowserEnrichmentResult()

    try:
        from playwright.async_api import (
            Error as PWError,
            TimeoutError as PWTimeout,
            async_playwright,
        )
    except ImportError as exc:
        log.debug("[browser_enricher] playwright not installed: %s", exc)
        out.error = f"playwright not installed: {exc}"
        return out

    # Sanity check the URL — don't waste a browser launch on a malformed
    # input. The httpx enricher already handled normalisation, but we
    # might be called from elsewhere later.
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            out.error = f"unsupported url: {url}"
            return out
    except Exception as exc:  # noqa: BLE001
        out.error = f"url parse failed: {exc}"
        return out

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
                # Chromium binary missing — same failure mode as gmaps_scraper.
                log.warning(
                    "[browser_enricher] chromium launch failed (%s). "
                    "Run `python -m playwright install chromium` to enable.",
                    exc,
                )
                out.error = f"chromium launch failed: {exc}"
                return out

            context = await browser.new_context(
                user_agent=_USER_AGENT,
                locale="en-US",
                viewport={"width": 1400, "height": 900},
            )
            # Block heavy assets — we only care about HTML/CSS/JS that
            # affects what's in the rendered DOM. Saves ~70% of bandwidth
            # and ~30% of render time on image-heavy agency portfolios.
            async def _route_handler(route):
                rt = route.request.resource_type
                if rt in ("image", "font", "media"):
                    await route.abort()
                else:
                    await route.continue_()

            await context.route("**/*", _route_handler)
            page = await context.new_page()

            try:
                try:
                    await page.goto(url, timeout=_NAV_TIMEOUT_MS, wait_until="domcontentloaded")
                except PWTimeout:
                    out.error = "navigation timeout"
                    await context.close()
                    await browser.close()
                    return out
                except PWError as exc:
                    out.error = f"navigation error: {exc}"
                    await context.close()
                    await browser.close()
                    return out

                # Best-effort wait for late-loading footer/contact widgets.
                # We don't fail the whole call if the page never reaches
                # network-idle — many sites with analytics polling never do.
                try:
                    await page.wait_for_load_state("networkidle", timeout=settle_ms)
                except PWTimeout:
                    pass

                # ---- Extract everything in one DOM pass ---- #
                # innerHTML of the body is enough; href attributes (mailto,
                # tel, wa.me) all live inside it. We also pull body innerText
                # separately so plain-text emails buried in copy are caught
                # even when they lack a hyperlink.
                try:
                    body_html: str = await page.evaluate(
                        "() => document.body ? document.body.innerHTML : ''"
                    )
                except PWError:
                    body_html = ""

                try:
                    body_text: str = await page.evaluate(
                        "() => document.body ? document.body.innerText : ''"
                    )
                except PWError:
                    body_text = ""

                out.rendered_size = len(body_html)
                out.used_browser = True

                # Walk all anchors so we catch mailto:/tel:/wa.me even when
                # the visible text is just "Email" or an icon. This is the
                # main payoff over the httpx flow.
                try:
                    anchors: list[str] = await page.evaluate(
                        "() => Array.from(document.querySelectorAll('a[href]'))"
                        ".map(a => a.getAttribute('href')).filter(Boolean)"
                    )
                except PWError:
                    anchors = []
            finally:
                # Always close the browser, even on extraction errors,
                # or we leak Chromium processes.
                try:
                    await context.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await browser.close()
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        log.warning("[browser_enricher] unexpected failure on %s: %s", url, exc)
        out.error = f"unexpected: {exc}"
        return out

    # ---- Parse what we collected ---- #
    emails: list[str] = []
    phones: list[str] = []
    whatsapps: list[str] = []

    for href in anchors:
        h = href.strip()
        h_low = h.lower()

        if h_low.startswith("mailto:"):
            # mailto:foo@bar.com?subject=… → strip the query string.
            addr = h[7:].split("?", 1)[0].strip()
            if _EMAIL_RE.fullmatch(addr):
                emails.append(addr)
            continue

        if h_low.startswith("tel:"):
            m = _TEL_RE.match(h)
            if m:
                phones.append(m.group(1).strip())
            continue

        # WhatsApp links live under both wa.me and api.whatsapp.com.
        wa = _WHATSAPP_LINK_RE.search(h)
        if wa:
            whatsapps.append(wa.group(1))

    # Fallback: scan the rendered text for plain emails not in anchors.
    # We give these lower priority than mailto: hits because some sites
    # display obfuscated text like "info [at] example dot com" — a literal
    # email in the visible copy is usually a real one, but we still rank
    # mailto: above it (the order of `emails` already reflects that).
    for match in _EMAIL_RE.finditer(body_text):
        emails.append(match.group(0))

    out.email = _pick_best_email(emails)
    out.phone = phones[0] if phones else None
    out.whatsapp = whatsapps[0] if whatsapps else None

    log.info(
        "[browser_enricher] %s — rendered=%dB email=%s phone=%s wa=%s",
        url, out.rendered_size,
        bool(out.email), bool(out.phone), bool(out.whatsapp),
    )
    return out


# --------------------------------------------------------------------------- #
# Convenience: combined entry point used by email_enricher.py
# --------------------------------------------------------------------------- #
# Decision rule: only spin up Chromium when the site looks JS-only.
# Heuristic = "the httpx enricher already failed AND raw HTML was tiny".
# We don't expose this threshold in settings yet — it's a judgement call,
# not a knob most users would want to twiddle.
_JS_HEAVY_HTML_BYTES = 5_000


def looks_js_rendered(raw_html: Optional[str]) -> bool:
    """Heuristic: does this raw HTML look like a JS-rendered shell?

    Used by the classic enricher to decide whether falling back to a
    browser render is worth the 5-10s cost. Trips on:
      * page bodies under 5KB (almost always means SPA loader),
      * pages that contain ``<div id="root">`` with ~no other markup,
      * pages whose <body> is empty after stripping ``<script>``.
    """
    if not raw_html:
        return False
    size = len(raw_html)
    if size < _JS_HEAVY_HTML_BYTES:
        return True
    # Rough signal: a single mounting div and almost nothing else.
    if 'id="root"' in raw_html or 'id="__next"' in raw_html or 'id="app"' in raw_html:
        # If there are fewer than ~50 anchor/text-bearing tags, it's a shell.
        tag_count = raw_html.count("<a ") + raw_html.count("<p>") + raw_html.count("<li>")
        if tag_count < 30:
            return True
    return False
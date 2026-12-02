"""
EluInstnt — Smart enrichment orchestrator
==========================================
Coordinates the multi-layer email-finding pipeline:

    L1 (httpx + contact paths) ─┐
                                ├─→ if no email → L2 (browser render)
    Existing email_enricher.py ─┘
                                                ↓
                                if still none → L3 (sitemap.xml crawl)
                                                ↓
                                if still none → L3 results re-fed into L1
                                                ↓
                                Optional verification of whatever was found

Why an orchestrator instead of inlining all this in
``email_enricher.enrich_email``?

* **Separation of concerns.** The classic enricher (``email_enricher.py``)
  is a generic "extract emails from HTML" worker. Stuffing browser
  rendering and sitemap discovery into it would balloon it past 1000
  lines and tangle the layers. Each layer file stays focused.

* **Testability.** With the orchestrator as the seam, tests can mock
  any single layer and check the fall-through logic in isolation.

* **Future-proof.** Adding a Layer 4 (e.g. social profile scraping) or
  swapping the verifier later only touches this file.

Public surface
--------------
``smart_enrich(business_name, website_url, searched_location, *, ...) ->
EnrichmentResult``
    Drop-in replacement for ``email_enricher.enrich_email``. Same
    return type, just smarter about not giving up.
"""

from __future__ import annotations

import logging
from typing import Optional

import httpx

from workers.email_enricher import (
    EnrichmentResult,
    FETCH_TIMEOUT,
    _BROWSER_HEADERS,
    _fetch as enricher_fetch,
    _has_form,
    _normalize_base,
    _pick_email_from_html,
    enrich_email,            # the existing L1 entry point
)

log = logging.getLogger("eluinstnt.smart_enricher")

# Lazy imports for the optional layers — the orchestrator should still
# function (just more limited) if browser_enricher or sitemap_crawler
# fail to import for any reason.
try:
    from workers.browser_enricher import enrich_with_browser, looks_js_rendered
    _BROWSER_AVAILABLE = True
except ImportError as e:
    log.warning("[smart_enricher] browser_enricher unavailable: %s", e)
    _BROWSER_AVAILABLE = False

try:
    from workers.sitemap_crawler import find_contact_urls
    _SITEMAP_AVAILABLE = True
except ImportError as e:
    log.warning("[smart_enricher] sitemap_crawler unavailable: %s", e)
    _SITEMAP_AVAILABLE = False

try:
    from workers.email_verifier import verify_email
    _VERIFIER_AVAILABLE = True
except ImportError as e:
    log.warning("[smart_enricher] email_verifier unavailable: %s", e)
    _VERIFIER_AVAILABLE = False


# --------------------------------------------------------------------------- #
# Layer 3: re-feed sitemap-discovered URLs through the L1 extractor
# --------------------------------------------------------------------------- #
async def _try_sitemap_layer(
    base: str,
    searched_location: str,
) -> Optional[EnrichmentResult]:
    """Discover candidate contact URLs via sitemap.xml and crawl them.

    Reuses ``email_enricher``'s internal HTML extractor so the
    extraction logic stays in one place. Returns the first hit, or
    None if nothing was found.
    """
    if not _SITEMAP_AVAILABLE:
        return None

    candidate_urls = await find_contact_urls(base, limit=8)
    if not candidate_urls:
        return None

    log.info("[smart_enricher] L3 sitemap: trying %d candidate URLs from %s",
             len(candidate_urls), base)

    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            headers=_BROWSER_HEADERS,
            follow_redirects=True,
        ) as client:
            for url in candidate_urls:
                html = await enricher_fetch(client, url)
                if not html:
                    continue
                result = _pick_email_from_html(
                    html,
                    searched_location=searched_location,
                    source="website_sitemap_discovery",
                )
                if result.email:
                    log.info("[smart_enricher] L3 hit: found %s on %s",
                             result.email, url)
                    return result
                if result.source == "form_only":
                    # Hold on to a form-only flag but keep scanning — a
                    # later URL might have an actual address.
                    pass
    except httpx.HTTPError as e:
        log.debug("[smart_enricher] L3 fetch error: %s", e)

    return None


# --------------------------------------------------------------------------- #
# Layer 2: browser render
# --------------------------------------------------------------------------- #
async def _try_browser_layer(
    base: str,
    business_name: str,
) -> Optional[EnrichmentResult]:
    """Re-fetch the homepage in Chromium and re-extract emails.

    Triggers only when we have a reasonable expectation that the site
    is JS-rendered (most agency / Lovable / Framer / Next.js sites in
    Bangladesh fall into this bucket). Skipping the browser pass on
    static sites saves us 5-10 seconds per lead.
    """
    if not _BROWSER_AVAILABLE:
        return None

    # Cheap probe: fetch the homepage with httpx and only escalate to
    # Chromium if the body looks like a JS shell. This is the same
    # heuristic ``looks_js_rendered`` uses; we just need to grab the
    # raw HTML once to feed it.
    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            headers=_BROWSER_HEADERS,
            follow_redirects=True,
        ) as client:
            r = await client.get(base)
            home_html = r.text if r.status_code == 200 else ""
    except httpx.HTTPError:
        home_html = ""

    if not looks_js_rendered(home_html):
        # Static site — L1 already had every chance to find the email.
        # Calling Chromium here would be expensive and unhelpful.
        return None

    log.info("[smart_enricher] L2 browser: %s looks JS-rendered, escalating",
             business_name)
    browser_result = await enrich_with_browser(base)

    if not browser_result.used_browser:
        log.debug("[smart_enricher] L2 browser unavailable: %s",
                  browser_result.error)
        return None

    if browser_result.email:
        return EnrichmentResult(
            email=browser_result.email,
            source="website_js_rendered",
            matched_location=None,
            confidence="medium",
            reasoning=(
                f"Email recovered via browser render of {base} "
                f"(rendered {browser_result.rendered_size}B)."
                + (f" WhatsApp also detected: {browser_result.whatsapp}." if browser_result.whatsapp else "")
            ),
        )

    # Browser ran but found nothing. Keep going to L3.
    return None


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def smart_enrich(
    business_name: str,
    website_url: Optional[str],
    searched_location: str,
    *,
    verify: bool = True,
) -> EnrichmentResult:
    """Find an email for one lead by running the full L1 → L2 → L3 cascade.

    Drop-in replacement for ``email_enricher.enrich_email`` — same
    signature, same return type, more thorough.

    Args:
        business_name: Used in log messages and (later) for verification.
        website_url: The lead's website. None / empty → returns "unreachable".
        searched_location: City/region the lead was scraped for; used
            by the email picker to prefer location-matched addresses
            on multi-office sites.
        verify: If True, run the recovered email through ``email_verifier``
            and downgrade the confidence (or invalidate it) based on the
            result. Adds ~50ms per lead. Defaults True.
    """
    # ---- L1: existing httpx-based enricher ------------------------------- #
    # We ALWAYS run L1 first — it's cheap, handles 30-40% of sites, and
    # surfaces information the later layers can use (form-only flag, etc.)
    l1_result = await enrich_email(business_name, website_url, searched_location)
    if l1_result.email:
        return await _maybe_verify(l1_result, verify=verify)

    # If L1 said the URL was unreachable / malformed, no point trying
    # browser or sitemap — they'd fail the same way.
    if l1_result.source == "unreachable" and not website_url:
        return l1_result
    if not website_url:
        return l1_result

    base = _normalize_base(website_url)
    if not base:
        return l1_result

    # Hold on to L1's result so we can return its "form_only" flag if
    # nothing better turns up later. Without this we'd lose useful info.
    best_so_far = l1_result

    # ---- L2: browser render --------------------------------------------- #
    l2_result = await _try_browser_layer(base, business_name)
    if l2_result and l2_result.email:
        return await _maybe_verify(l2_result, verify=verify)

    # ---- L3: sitemap-discovered URLs ------------------------------------ #
    l3_result = await _try_sitemap_layer(base, searched_location)
    if l3_result and l3_result.email:
        return await _maybe_verify(l3_result, verify=verify)

    # All layers exhausted. Return whatever L1 originally said — that
    # may have a form_only flag or a useful "no email could be extracted"
    # reason that the UI surfaces.
    return best_so_far


# --------------------------------------------------------------------------- #
# Verification wrapper
# --------------------------------------------------------------------------- #
async def _maybe_verify(result: EnrichmentResult, *, verify: bool) -> EnrichmentResult:
    """Run the safe verifier and adjust the result based on what comes back.

    Behaviour:
      * verify=False    → result returned unchanged (caller opted out)
      * status='valid'  → result unchanged
      * status='risky'  → confidence stepped down one level
      * status='invalid'→ result blanked out and source replaced with
                          'verifier_rejected' so the writer doesn't try
                          to send to a known-bad address
      * status='unknown'→ result unchanged (give it the benefit of the
                          doubt — DNS hiccups shouldn't kill a lead)
    """
    if not verify:
        return result
    return await _verify_and_downgrade(result)


async def _verify_and_downgrade(result: EnrichmentResult) -> EnrichmentResult:
    """Run verification on a successful enrichment result and adjust.

    Behaviour:
      * status='valid'  → result unchanged
      * status='risky'  → confidence stepped down one level
      * status='invalid' → result blanked out and source replaced with
                           'verifier_rejected' so the writer doesn't try
                           to send to a known-bad address
      * status='unknown' → result unchanged (give it the benefit of the
                           doubt — DNS hiccups shouldn't kill a lead)
    """
    if not _VERIFIER_AVAILABLE or not result.email:
        return result

    try:
        v = await verify_email(result.email)
    except Exception as e:  # noqa: BLE001
        log.debug("[smart_enricher] verifier failed for %s: %s", result.email, e)
        return result

    if v.status == "invalid":
        return EnrichmentResult(
            email=None,
            source="verifier_rejected",
            matched_location=result.matched_location,
            confidence="low",
            reasoning=(
                f"Found {result.email!r} via {result.source} but verifier "
                f"flagged it as invalid: {v.reason}"
            ),
        )

    if v.status == "risky":
        # Step confidence down: high → medium → low → low.
        downgrade_map = {"high": "medium", "medium": "low", "low": "low"}
        new_conf = downgrade_map.get(result.confidence or "low", "low")
        return EnrichmentResult(
            email=result.email,
            source=result.source,
            matched_location=result.matched_location,
            confidence=new_conf,
            reasoning=(result.reasoning or "") + f" Verifier flagged risky: {v.reason}",
        )

    # valid or unknown → keep as-is.
    return result
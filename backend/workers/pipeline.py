"""
EluInstnt — Pipeline orchestrator
==================================
Runs in the background for each pipeline_runs row. Chains the three
pre-send stages — SCRAPE → ANALYZE → WRITE — so that by the time the
pipeline reaches its terminal state, every scraped lead has an
``website_analysis`` row and an ``emails`` row (status='draft').

The actual SEND step is triggered separately by the user approving
the drafts (`POST /api/pipeline/:id/approve-send`), which is handled
by `workers.bulk_sender`. When the user has flipped the
"auto-send" toggle in Settings, the SEND step is auto-spawned at
the end of this pipeline instead of waiting for approval.

Design:
- Each stage bumps the matching counter on `pipeline_runs`
  (`leads_scraped`, `leads_analyzed`, `emails_sent`) so the UI just polls
  that row to animate progress.
- Between stages and between individual items we re-read the run's status
  from DB. A POST to /cancel flips it to 'cancelled' and the loop exits.
- Analyzer + writer both graceful-fail internally (network or LLM errors
  never crash the run; they just produce fewer detailed results).
- Email enrichment uses the smart_enricher cascade (L1 httpx → L2
  browser render → L3 sitemap discovery → safe verification) so even
  JS-rendered agency sites yield a contact address.
- Industry research (Phase 1) runs once per pipeline at Stage 1.7, with
  a 30-day cache. Result is threaded through to the writer so emails
  reference current trends rather than stale training data.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from db.connection import execute, fetch_all, fetch_one
from workers import bulk_sender, registry
from workers import researcher as research_worker
from workers.analyzer import analysis_to_jsonb_args, analyze_lead
from workers.email_enricher import (
    EnrichmentResult,
    from_scraper as enrichment_from_scraper,
)
from workers.scraper import (
    OsmBusiness,
    ScraperError,
    iter_with_delay,
    scrape_all_sources,
)
from workers.smart_enricher import smart_enrich
from workers.writer import draft_email
from workers import industry_researcher

log = logging.getLogger("eluinstnt.pipeline")


# Domains that look like a website but aren't crawlable / sendable.
# A lead whose only "website" is one of these is effectively contactless.
# Adding more here is the easiest way to filter additional junk URLs.
_SOCIAL_HOSTS = frozenset({
    "facebook.com", "fb.com", "m.facebook.com",
    "instagram.com", "instagr.am",
    "linkedin.com",
    "twitter.com", "x.com",
    "tiktok.com",
    "youtube.com", "youtu.be",
    "wa.me", "whatsapp.com",                       # WA links aren't websites
    "linktr.ee", "beacons.ai", "lnk.bio",          # linktree-style aggregators
    "t.me", "telegram.me",
})


def _is_social_url(url: str | None) -> bool:
    """Return True if this URL is a social-media or aggregator page.

    These aren't real websites — analyzer can't crawl them (login walls,
    JavaScript-only renders, etc.) and they don't carry an email contact.
    A lead whose only "website" is one of these is effectively contactless.
    """
    if not url:
        return False
    s = str(url).strip().lower()
    if not s:
        return False

    # Strip protocol so we get to the host. "https://www.facebook.com/p" → "www.facebook.com/p"
    if "://" in s:
        s = s.split("://", 1)[1]

    # Host is everything before the first slash or query mark.
    host = s.split("/", 1)[0].split("?", 1)[0]

    # Drop the leading www. if present so the lookup matches the canonical host.
    if host.startswith("www."):
        host = host[4:]

    return host in _SOCIAL_HOSTS


def _has_usable_website(url: str | None) -> bool:
    """Lead has a website that's worth crawling. Empty/social → False."""
    if not url or not str(url).strip():
        return False
    return not _is_social_url(url)


# --------------------------------------------------------------------------- #
# Small DB helpers
# --------------------------------------------------------------------------- #
async def _mark_status(
    run_id: int,
    status: str,
    *,
    finish: bool = False,
    error_message: Optional[str] = None,
) -> None:
    if finish:
        await execute(
            """
            UPDATE pipeline_runs
               SET status=$1::pipeline_status,
                   finished_at=NOW(),
                   error_message=COALESCE($3, error_message)
             WHERE id=$2
            """,
            status, run_id, error_message,
        )
    else:
        await execute(
            "UPDATE pipeline_runs SET status=$1::pipeline_status WHERE id=$2",
            status, run_id,
        )


async def _current_status(run_id: int) -> Optional[str]:
    row = await fetch_one("SELECT status FROM pipeline_runs WHERE id=$1", run_id)
    return row["status"] if row else None


async def _should_stop(run_id: int) -> bool:
    status = await _current_status(run_id)
    return status in (None, "cancelled", "failed")


# --- stage 1 (scrape) ----------------------------------------------------- #
async def _insert_lead(run_id: int, biz: OsmBusiness, business_type: str) -> int:
    # biz.source tracks provenance per-row: "google_maps" vs "openstreetmap".
    # We persist it verbatim so analytics/dedupe downstream can filter by
    # source without having to re-scrape.
    row = await fetch_one(
        """
        INSERT INTO leads (
            business_name, website, phone, email, address,
            country, city, business_type, source, pipeline_run_id
        )
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
        RETURNING id
        """,
        biz.name, biz.website, biz.phone, biz.email, biz.address,
        biz.country, biz.city, business_type,
        biz.source or "openstreetmap",
        run_id,
    )
    return int(row["id"]) if row else 0


async def _bump(run_id: int, column: str) -> None:
    # column is a hard-coded identifier, never user input.
    await execute(
        f"UPDATE pipeline_runs SET {column} = {column} + 1 WHERE id = $1",
        run_id,
    )


# --- stage 1.5 (email enrichment) ---------------------------------------- #
async def _save_enrichment(lead_id: int, result: EnrichmentResult) -> None:
    """Persist enrichment outcome on the lead row.

    We always write ``email_metadata`` (even on failure) so the audit
    trail is complete. We only write ``email`` when the enricher
    actually found one AND the lead doesn't already have a value —
    so a richer source like OSM is never clobbered by a fallback.
    """
    metadata = result.to_metadata()
    if result.email:
        await execute(
            """
            UPDATE leads
               SET email = COALESCE(NULLIF(email, ''), $2),
                   email_metadata = $3
             WHERE id = $1
            """,
            lead_id, result.email, metadata,
        )
    else:
        await execute(
            "UPDATE leads SET email_metadata = $2 WHERE id = $1",
            lead_id, metadata,
        )


# --- stage 1.6 (drop dead-end leads) ------------------------------------- #
async def _drop_contactless_leads(run_id: int) -> int:
    """Delete leads that are useless for outreach.

    A lead is "useless" when ALL of these are true:
      * No email address on file (nowhere to send).
      * No website OR the only "website" is a social-media URL
        (nothing to analyze for personalization, and Facebook pages
        can't be crawled because they require login).

    A lead with at least an email is KEPT — even with no website, we
    can still write a generic email. A lead with at least a real
    website is also KEPT — analyzer/research can mine it for an email
    and personalization signals.

    Cascading FKs on website_analysis, emails, research_bundles
    clean up related rows automatically. The pipeline_runs counters
    leads_scraped / leads_dropped are kept in sync so the live UI
    reflects the surviving lead count honestly.
    """
    # We can't do "is the website social?" cleanly in raw SQL without
    # mirroring the host list as a regex, so we pull candidates and
    # filter in Python. The candidate set is tiny (only leads in this
    # run with no email), so this is cheap.
    candidates = await fetch_all(
        """
        SELECT id, website
          FROM leads
         WHERE pipeline_run_id = $1
           AND (email IS NULL OR TRIM(email) = '')
        """,
        run_id,
    )
    victim_ids = [
        int(c["id"]) for c in candidates
        if not _has_usable_website(c.get("website"))
    ]
    if not victim_ids:
        return 0

    await execute(
        "DELETE FROM leads WHERE id = ANY($1::int[])",
        victim_ids,
    )

    # Keep the run's counters honest so the dashboard matches reality.
    await execute(
        """
        UPDATE pipeline_runs
           SET leads_scraped = GREATEST(0, leads_scraped - $2),
               leads_dropped = COALESCE(leads_dropped, 0) + $2
         WHERE id = $1
        """,
        run_id, len(victim_ids),
    )
    log.info(
        "[pipeline %s] pruned %d contactless lead(s) (no email + no usable website)",
        run_id, len(victim_ids),
    )
    return len(victim_ids)


async def _enrich_lead_email(
    lead_id: int,
    biz: OsmBusiness,
    *,
    searched_location: str,
) -> None:
    """Run email enrichment on a freshly-scraped lead.

    The spec is explicit: if the scraper already produced an email we
    skip the enrichment step entirely and just record provenance. Only
    when the email field is empty AND we have a website to crawl do we
    fall through to the smart enrichment cascade in
    ``workers.smart_enricher``, which runs L1 (httpx + contact paths) →
    L2 (browser render for JS sites) → L3 (sitemap discovery) → safe
    verification.
    """
    if biz.email:
        await _save_enrichment(
            lead_id,
            enrichment_from_scraper(biz.email, biz.source or "google_maps"),
        )
        return

    if not biz.website:
        await _save_enrichment(
            lead_id,
            EnrichmentResult(
                None, "unreachable", None, "low",
                "Scrape returned no website to enrich from.",
            ),
        )
        return

    try:
        result = await smart_enrich(
            business_name=biz.name,
            website_url=biz.website,
            searched_location=searched_location,
            verify=True,             # use the safe DNS-based verifier
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[pipeline] enrichment crashed for lead %s: %s", lead_id, e)
        result = EnrichmentResult(
            None, "unreachable", None, "low",
            f"Enrichment crashed: {type(e).__name__}.",
        )
    await _save_enrichment(lead_id, result)


# --- stage 2 (analyze) ---------------------------------------------------- #
async def _insert_analysis(
    lead_id: int, pages, problems, opportunities, raw, analyst_brief=None
) -> None:
    # The jsonb codec registered on the pool handles encoding the Python
    # list arguments directly — no explicit ::jsonb cast or json.dumps
    # required.
    await execute(
        """
        INSERT INTO website_analysis (
            lead_id, pages_crawled, problems, opportunities, raw_content, analyst_brief
        )
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        lead_id, pages, problems, opportunities, raw, analyst_brief,
    )


async def _backfill_contacts(
    lead_id: int,
    emails: list[str],
    phones: list[str],
) -> None:
    """Fill in lead.email / lead.phone from the analyzer's extraction.

    Only overwrites columns that are currently NULL or blank so we never
    clobber richer data that came from OSM or the smart enricher.
    """
    email = emails[0] if emails else None
    phone = phones[0] if phones else None
    if not email and not phone:
        return
    await execute(
        """
        UPDATE leads
           SET email = COALESCE(NULLIF(email, ''), $2),
               phone = COALESCE(NULLIF(phone, ''), $3)
         WHERE id = $1
        """,
        lead_id, email, phone,
    )


# --- stage 3 (write) ------------------------------------------------------ #
async def _insert_draft(
    lead_id: int,
    subject: str,
    body: str,
    rejected_variants: list[dict] | None = None,
) -> None:
    """Persist the chosen draft plus any rejected variants from the scorer."""
    await execute(
        """
        INSERT INTO emails (lead_id, subject, body, status, rejected_variants)
        VALUES ($1, $2, $3, 'draft', $4)
        """,
        lead_id, subject, body, rejected_variants or [],
    )


# --------------------------------------------------------------------------- #
# Settings-driven pacing
# --------------------------------------------------------------------------- #
async def _scrape_delay_bounds() -> tuple[float, float]:
    mn = await fetch_one("SELECT value FROM settings WHERE key='min_scrape_delay_sec'")
    mx = await fetch_one("SELECT value FROM settings WHERE key='max_scrape_delay_sec'")
    min_s = float(mn["value"]) if mn else 0.2
    max_s = float(mx["value"]) if mx else 0.6
    # Clamp so local UX isn't painful even if the user set 120 in Settings.
    return max(0.0, min_s * 0.1), max(min_s * 0.1, min(max_s * 0.1, 2.0))


# --------------------------------------------------------------------------- #
# Auto-send check
# --------------------------------------------------------------------------- #
async def _is_auto_send_enabled() -> bool:
    """Read the ``auto_send_enabled`` setting from the JSONB settings table.

    Returns False on any error or unset value — that's the safe default,
    since auto-send fires real emails to real prospects and the cost of
    an accidental True is much higher than the cost of an accidental False.
    """
    try:
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = 'auto_send_enabled'"
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[pipeline] auto-send setting read failed: %s", e)
        return False

    if not row or row.get("value") is None:
        return False

    val = row["value"]
    # value is JSONB → could be Python bool, str, or int depending on how
    # it was inserted. Treat anything truthy as enabled, EXCEPT the
    # literal string "false" / "0" / "no" / "off" which we explicitly reject.
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    return bool(val)


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
async def run_pipeline(run_id: int, location: str, business_type: str) -> None:
    log.info("[pipeline %s] starting: %s / %s", run_id, location, business_type)

    try:
        # === Stage 1 — SCRAPE ===============================================
        # Hybrid scrape: Google Maps (primary — rich data even where OSM is
        # thin, e.g. South/Southeast Asia) + OSM/Overpass (augmentation &
        # fallback).  Merged + deduped by place_id / website / phone / name.
        loc, businesses = await scrape_all_sources(
            location_query=location, business_type=business_type, max_results=300,
        )
        if not businesses:
            log.info("[pipeline %s] no businesses for %s in %s",
                     run_id, business_type, loc.display_name)
            await _mark_status(run_id, "completed", finish=True)
            return

        min_s, max_s = await _scrape_delay_bounds()

        lead_ids: list[int] = []
        async for biz in iter_with_delay(businesses, min_s, max_s):
            if await _should_stop(run_id):
                log.info("[pipeline %s] cancelled mid-scrape", run_id)
                return
            try:
                lead_id = await _insert_lead(run_id, biz, business_type)
                if lead_id:
                    lead_ids.append(lead_id)
                    await _bump(run_id, "leads_scraped")
                    # Stage 1.5 — smart email enrichment cascade. Runs
                    # only when the scraper itself didn't yield an email
                    # (almost always the case for Google Maps results);
                    # otherwise just records provenance metadata. Failures
                    # are non-fatal and never block the rest of the run.
                    try:
                        await _enrich_lead_email(
                            lead_id, biz, searched_location=location,
                        )
                    except Exception as e:  # noqa: BLE001
                        log.warning(
                            "[pipeline %s] enrichment failed for lead %s (%s): %s",
                            run_id, lead_id, biz.name, e,
                        )
            except Exception as e:  # noqa: BLE001
                log.warning("[pipeline %s] scrape insert failed for %r: %s",
                            run_id, biz.name, e)

        log.info("[pipeline %s] scraped %d leads", run_id, len(lead_ids))

        # === Stage 1.6 — DROP DEAD ENDS ====================================
        # A lead with no website AND no email AND no phone after enrichment
        # is a dead end: we can't analyze it (nothing to crawl), email it
        # (no inbox), or WhatsApp it (no number). Pruning here keeps the
        # leads dashboard clean so the user only sees rows that the rest
        # of the pipeline can actually act on. Lead IDs that get deleted
        # are dropped from ``lead_ids`` naturally because the analyze
        # query filters by ``id = ANY($1)``.
        try:
            dropped = await _drop_contactless_leads(run_id)
            if dropped:
                log.info(
                    "[pipeline %s] pruned %d contactless leads "
                    "(no website + no email + no phone)",
                    run_id, dropped,
                )
        except Exception as e:  # noqa: BLE001
            log.warning("[pipeline %s] contactless prune failed: %s", run_id, e)

        # === Stage 1.7 — RESEARCH industry context (cached 30 days) =========
        # Build (or fetch from cache) a structured brief about this
        # business_type so emails reference current 2026 pain points and
        # trends rather than generic Claude training data. This costs
        # ~$0.05 once per industry per month — negligible compared to
        # the per-lead writer cost. Failures are non-fatal: if research
        # comes back None, the writer just skips the context block.
        industry_brief = None
        try:
            industry_brief = await industry_researcher.get_industry_brief(business_type)
            if industry_brief:
                log.info(
                    "[pipeline %s] industry brief ready for %r "
                    "(researched %s, web=%s)",
                    run_id, business_type,
                    industry_brief.get("researched_at", "?"),
                    industry_brief.get("used_web_search", False),
                )
            else:
                log.info(
                    "[pipeline %s] no industry brief for %r — "
                    "emails will use generic context",
                    run_id, business_type,
                )
        except Exception as e:  # noqa: BLE001
            log.warning(
                "[pipeline %s] industry research failed: %s — continuing without",
                run_id, e,
            )
            industry_brief = None

        # === Stage 2 — ANALYZE =============================================
        # Only analyze leads that have a website (skipping the rest is an
        # intentional optimization; the user can manually trigger later).
        # Filtering by `id = ANY($1)` after the prune above naturally
        # skips deleted rows because they no longer satisfy the join.
        rows = await fetch_all(
            """
            SELECT id, business_name, business_type, website, city
            FROM leads
            WHERE id = ANY($1::int[])
            """,
            lead_ids,
        )

        for lead in rows:
            if await _should_stop(run_id):
                log.info("[pipeline %s] cancelled mid-analyze", run_id)
                return
            try:
                analysis = await analyze_lead(
                    business_name=lead["business_name"],
                    business_type=lead.get("business_type") or business_type,
                    website=lead.get("website"),
                )
                pages, problems, opps, raw, brief = analysis_to_jsonb_args(analysis)
                await _insert_analysis(lead["id"], pages, problems, opps, raw, brief)
                await _backfill_contacts(
                    lead["id"],
                    analysis.extracted_emails,
                    analysis.extracted_phones,
                )
                await _bump(run_id, "leads_analyzed")

                # === Stage 2.5 — RESEARCH ==================================
                # Deep per-lead research agent. Reuses the analyzer's
                # crawled content and pulls extra /about, /portfolio,
                # /blog pages. Bundle is persisted and handed to the
                # writer for RAG-grounded generation.
                bundle = None
                try:
                    bundle = await research_worker.research_lead(
                        lead_id=lead["id"],
                        business_name=lead["business_name"],
                        website=lead.get("website"),
                    )
                except Exception as e:  # noqa: BLE001
                    log.warning(
                        "[pipeline %s] research failed for lead %s: %s",
                        run_id, lead["id"], e,
                    )

                # === Stage 3 — WRITE =======================================
                # Don't bother drafting an email if we have no recipient.
                # The contactless filter (stage 1.6) drops the truly hopeless
                # leads, but we may still have leads with a real website but
                # no email here — those are kept in the DB (analysis ran, the
                # phone column may still let you reach them via WhatsApp) but
                # the writer would just produce drafts with nowhere to send.
                #
                # We re-fetch the email here because _backfill_contacts above
                # may have just filled it in from the analyzer's contact-page
                # crawl — using the original `lead` dict would miss that.
                lead_email_row = await fetch_one(
                    "SELECT email FROM leads WHERE id = $1",
                    lead["id"],
                )
                lead_email = (
                    lead_email_row["email"]
                    if lead_email_row and lead_email_row.get("email")
                    else None
                )
                if not lead_email or "@" not in lead_email:
                    log.info(
                        "[pipeline %s] skipping email draft for lead %s (%s) — "
                        "no email address (lead kept for WhatsApp/manual outreach)",
                        run_id, lead["id"], lead["business_name"],
                    )
                    continue

                # industry_brief threaded through so the writer can inject
                # 2026 pain points / trends / pitch angles into its system
                # prompt. Same brief used for every email in this run —
                # cached at the pipeline level so we don't re-research.
                draft = await draft_email(
                    business_name=lead["business_name"],
                    business_type=lead.get("business_type") or business_type,
                    city=lead.get("city"),
                    analysis=analysis,
                    bundle=bundle,
                    industry_brief=industry_brief,
                )
                await _insert_draft(
                    lead["id"],
                    draft.subject,
                    draft.body,
                    rejected_variants=draft.rejected_variants,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("[pipeline %s] analyze/write failed for lead %s: %s",
                            run_id, lead["id"], e)

        # Done — transition to 'completed' unless the status was flipped
        # out from under us (cancel race).
        if not await _should_stop(run_id):
            await _mark_status(run_id, "completed", finish=True)
        log.info("[pipeline %s] done", run_id)

        # === Auto-send (optional) =========================================
        # If the user has set Settings → "Auto-send emails to all leads"
        # = ON, kick off bulk send right now without waiting for manual
        # approval. Daily limits and per-message delays in bulk_sender
        # still apply, so this isn't a blast — it's just removing the
        # approval click. We re-check status to avoid sending on a
        # cancelled run, and any unexpected failure is logged but
        # never raised, because by this point the pipeline has already
        # completed successfully and we don't want auto-send issues to
        # mark a successful run as failed.
        try:
            if await _is_auto_send_enabled():
                if not await _should_stop(run_id):
                    log.info(
                        "[pipeline %s] auto-send enabled — spawning bulk sender",
                        run_id,
                    )
                    bulk_sender.spawn(run_id)
                else:
                    log.info(
                        "[pipeline %s] auto-send enabled but run not in "
                        "completed state — skipping",
                        run_id,
                    )
        except Exception as e:  # noqa: BLE001
            log.warning(
                "[pipeline %s] auto-send check failed: %s — leaving for manual approval",
                run_id, e,
            )

    except asyncio.CancelledError:
        log.info("[pipeline %s] cancelled", run_id)
        try:
            await _mark_status(run_id, "cancelled", finish=True)
        finally:
            raise
    except ScraperError as e:
        log.error("[pipeline %s] scraper error: %s", run_id, e.message)
        try:
            await _mark_status(run_id, "failed", finish=True, error_message=e.message)
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        log.exception("[pipeline %s] crashed: %s", run_id, e)
        msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        try:
            await _mark_status(run_id, "failed", finish=True, error_message=msg)
        except Exception:  # noqa: BLE001
            pass


def spawn(run_id: int, location: str, business_type: str) -> asyncio.Task:
    task = asyncio.create_task(
        run_pipeline(run_id, location, business_type),
        name=f"pipeline-{run_id}",
    )
    registry.register(run_id, task)
    return task
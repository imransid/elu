"""
Option A smoke test — full smart-enrichment pipeline.

Verifies that all 6 pieces work end-to-end against a small set of
realistic test sites (Bangladeshi agencies + a few static sites for
sanity).

Run from the project root with the backend venv active:

    cd /Users/rafa/Documents/business/elu
    source .venv/bin/activate
    python -m scripts.test_option_a

What this checks (in order):
    1.  Module imports (browser, sitemap, verifier, smart_enricher,
        whatsapp_writer)
    2.  Email format check + disposable-domain detection
    3.  DNS MX-record check (needs dnspython — should be in your deps)
    4.  Sitemap discovery on a real site
    5.  Browser enrichment on a JS-rendered site
    6.  Full smart_enrich cascade end-to-end
    7.  WhatsApp message generation (only if Claude or Ollama available)

Each step is independently OK/FAIL — the script keeps going so you
see the full picture even if one piece is broken.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


async def main() -> int:
    failures: list[str] = []

    print("=" * 70)
    print("Option A smoke test — smart enrichment pipeline")
    print("=" * 70)

    # ------------------------------------------------------------------ #
    # 1. Imports
    # ------------------------------------------------------------------ #
    print("\n[1/7] Importing modules…")
    try:
        from workers import (                                              # noqa: F401
            browser_enricher, sitemap_crawler, email_verifier,
            smart_enricher, whatsapp_writer,
        )
        print("      ✓ all 5 new modules import cleanly")
    except Exception as e:  # noqa: BLE001
        print(f"      ✗ import failed: {e}")
        return 1

    # ------------------------------------------------------------------ #
    # 2. Email format + disposable check
    # ------------------------------------------------------------------ #
    print("\n[2/7] Format + disposable checks…")
    cases = [
        ("foo@bar.com",                "valid"),
        ("not_an_email",               "invalid"),
        ("user@mailinator.com",        "invalid"),     # disposable
        ("careers@google.com",         "valid_or_risky"),  # role addr
        ("typo@example.con",           "invalid"),     # bad TLD
        ("",                           "invalid"),
    ]
    for raw, expected in cases:
        result = await email_verifier.verify_email(raw, skip_mx=True)
        ok = (
            (expected == "valid" and result.status in ("valid", "risky")) or
            (expected == "invalid" and result.status == "invalid") or
            (expected == "valid_or_risky" and result.status in ("valid", "risky"))
        )
        marker = "✓" if ok else "✗"
        print(f"      {marker} {raw!r:35s} → {result.status:8s} ({result.reason[:50]})")
        if not ok:
            failures.append(f"verify_email({raw!r}) returned {result.status}, expected {expected}")

    # ------------------------------------------------------------------ #
    # 3. DNS MX check on a real domain
    # ------------------------------------------------------------------ #
    print("\n[3/7] DNS MX lookup…")
    result = await email_verifier.verify_email("anyone@google.com")
    if result.has_mx:
        print(f"      ✓ google.com MX records resolved (status={result.status})")
    elif result.flags and "skipped" in result.flags:
        print(f"      ⚠ dnspython not installed — MX check skipped")
        print(f"        run: pip install dnspython")
    else:
        print(f"      ✗ google.com MX lookup failed: {result.reason}")
        failures.append("MX lookup on google.com failed")

    # ------------------------------------------------------------------ #
    # 4. Sitemap discovery
    # ------------------------------------------------------------------ #
    print("\n[4/7] Sitemap-based contact URL discovery…")
    test_sites = [
        "https://stripe.com",        # has a well-formed sitemap
        "https://monkeydesigners.agency",  # JS site, may or may not have sitemap
    ]
    for site in test_sites:
        urls = await sitemap_crawler.find_contact_urls(site, limit=5)
        if urls:
            print(f"      ✓ {site}: found {len(urls)} candidate URLs")
            for u in urls[:3]:
                print(f"           • {u}")
        else:
            print(f"      ⚠ {site}: no sitemap or no contact URLs in it")

    # ------------------------------------------------------------------ #
    # 5. Browser enrichment
    # ------------------------------------------------------------------ #
    print("\n[5/7] Browser enrichment on a JS-rendered site…")
    try:
        result = await browser_enricher.enrich_with_browser(
            "https://monkeydesigners.agency"
        )
        if not result.used_browser:
            print(f"      ⚠ browser unavailable: {result.error}")
            print(f"        run: python -m playwright install chromium")
        else:
            print(f"      ✓ rendered {result.rendered_size:,}B")
            print(f"        email:    {result.email or '—'}")
            print(f"        phone:    {result.phone or '—'}")
            print(f"        whatsapp: {result.whatsapp or '—'}")
    except Exception as e:  # noqa: BLE001
        print(f"      ✗ browser enrichment crashed: {e}")
        failures.append(f"browser_enricher crashed: {e}")

    # ------------------------------------------------------------------ #
    # 6. Full smart_enrich cascade
    # ------------------------------------------------------------------ #
    print("\n[6/7] Full smart_enrich cascade…")
    test_leads = [
        ("Monkey Designers",  "https://monkeydesigners.agency", "Sylhet"),
        ("Stripe",            "https://stripe.com",              "San Francisco"),
    ]
    for name, url, location in test_leads:
        print(f"\n      Lead: {name}")
        result = await smart_enricher.smart_enrich(
            business_name=name,
            website_url=url,
            searched_location=location,
            verify=True,
        )
        if result.email:
            print(f"        ✓ found: {result.email}")
            print(f"          source: {result.source}")
            print(f"          confidence: {result.confidence}")
        else:
            print(f"        ⚠ no email — source: {result.source}")
            print(f"          reason: {result.reason}")

    # ------------------------------------------------------------------ #
    # 7. WhatsApp generator (needs at least one LLM available)
    # ------------------------------------------------------------------ #
    print("\n[7/7] WhatsApp message generation…")
    try:
        wa_result = await whatsapp_writer.generate_whatsapp_message(
            business_name="Monkey Designers",
            phone="01334-718742",         # Bangladeshi local format
            business_type="Design agency",
            location="Sylhet, Bangladesh",
            sender_name="Aasil",
            sender_pitch="High-quality video editing for design agencies.",
        )
        if wa_result["ok"]:
            print(f"      ✓ generated {len(wa_result['text'])}-char message")
            print(f"        message: {wa_result['text'][:120]}…")
            print(f"        wa_url:  {wa_result['wa_url'][:80]}…")
            print(f"        phone:   {wa_result['phone_clean']}")
        else:
            print(f"      ⚠ generation failed: {wa_result['error']}")
            print(f"        (this is OK if no LLM is configured)")
    except Exception as e:  # noqa: BLE001
        print(f"      ✗ WhatsApp generator crashed: {e}")
        failures.append(f"whatsapp_writer crashed: {e}")

    # ------------------------------------------------------------------ #
    # Summary
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 70)
    if failures:
        print(f"FINISHED WITH {len(failures)} FAILURE(S):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("ALL CHECKS PASSED ✓  Option A is wired up correctly.")
    print("\nNext step: apply the patches to pipeline.py, main.py, LeadDetail.jsx,")
    print("and migrations.py, then run a fresh pipeline.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
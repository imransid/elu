"""
Standalone repro for the post-scrape email enricher.

Calls ``workers.email_enricher.enrich_email`` against a real website
and prints the full ``EnrichmentResult`` so we can verify the
priority-1 / priority-2 / priority-3 logic on live HTML without
needing to spin up the full pipeline.

Usage:
    python scripts/repro_email_enrichment.py "The Charles Group NYC" "thecharlesgrp.com" "New York"
    python scripts/repro_email_enrichment.py "The Charles Group" "thecharlesgrp.com" "London"
    python scripts/repro_email_enrichment.py "The Charles Group" "thecharlesgrp.com" "Chicago"

Exit code is 0 on success (an email was extracted) and 1 otherwise,
so this script can also be wired into a smoke-test in CI.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from workers.email_enricher import enrich_email  # noqa: E402


async def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2

    business_name = sys.argv[1]
    website_url = sys.argv[2]
    searched_location = sys.argv[3]

    print("[repro] enriching:")
    print(f"  business_name     = {business_name!r}")
    print(f"  website_url       = {website_url!r}")
    print(f"  searched_location = {searched_location!r}\n")

    result = await enrich_email(
        business_name=business_name,
        website_url=website_url,
        searched_location=searched_location,
    )

    print("[repro] result:")
    print(json.dumps(asdict(result), indent=2))
    return 0 if result.email else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""
AutoPP — live topic research (ported from autoPP/research.py).

Finds trending System Design / AI content on Hacker News (Algolia API — free,
no key) so each post rides a topic a technical audience is actually discussing.
Falls back to the static CONTENT_PILLARS if the internet is unavailable.

Uses the repo's async HTTP stack (httpx) so it never blocks the event loop.
"""

from __future__ import annotations

import logging
import time

import httpx

from workers.autopp import profile

log = logging.getLogger("eluinstnt.autopp.research")

HN_API = "https://hn.algolia.com/api/v1/search"

# Words that signal a genuinely relevant tech topic (filters out noise like
# "GameStop Rage..." matching "RAG").
_RELEVANT = (
    "system", "design", "architect", "scal", "distributed", "microservice",
    "api", "database", "infra", "devops", "cloud", "kubernetes", "backend",
    "latency", "performance", "engineering", "software", "pipeline", "code",
    "ai", "llm", "rag", "model", "agent", "ml", "data", "vector", "neural",
    "gpt", "machine learning", "inference", "embedding",
    "python", "rust", "golang", "typescript", "automation", "script",
    "robot", "drone", "iot", "embedded", "raspberry", "sensor", "hardware",
    "firmware", "edge",
    "fintech", "trading", "payment", "blockchain", "crypto", "bank",
    "finance", "market", "commerce", "stripe",
    "app", "mobile", "ios", "android", "startup", "saas", "product", "build",
)


def _is_relevant(title: str) -> bool:
    t = title.lower()
    return any(w in t for w in _RELEVANT)


async def fetch_topics(limit: int = 12) -> list[dict]:
    """Return trending tech topics: [{title, points, url, query}], best first."""
    cutoff = int(time.time()) - 365 * 24 * 3600   # within the last year = current
    seen: set[str] = set()
    topics: list[dict] = []
    async with httpx.AsyncClient(timeout=20) as client:
        for q in profile.RESEARCH_QUERIES:
            try:
                r = await client.get(HN_API, params={
                    "query": q, "tags": "story",
                    "numericFilters": f"points>120,created_at_i>{cutoff}",
                    "hitsPerPage": 5,
                })
                r.raise_for_status()
                for h in r.json().get("hits", []):
                    title = (h.get("title") or "").strip()
                    key = title.lower()
                    if not title or key in seen or not _is_relevant(title):
                        continue
                    seen.add(key)
                    topics.append({
                        "title": title,
                        "points": h.get("points", 0),
                        "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                        "query": q,
                    })
            except Exception as e:  # noqa: BLE001
                log.debug("[autopp.research] '%s' failed: %s", q, e)
    topics.sort(key=lambda x: x["points"], reverse=True)
    return topics[:limit]


async def pick_topic(day_index: int) -> dict | None:
    """Pick one trending topic to base today's post on (rotates day to day)."""
    topics = await fetch_topics()
    if not topics:
        log.info("[autopp.research] no internet topics found; falling back to pillars.")
        return None
    return topics[day_index % len(topics)]

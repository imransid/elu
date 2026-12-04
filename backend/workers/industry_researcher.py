"""
EluInstnt — Industry researcher
=================================
Phase 1 of the "research-and-train" upgrade. Before a pipeline runs,
we research the target industry ONCE per month and cache a structured
brief in the database. The writer reads this brief when generating
cold emails so they reference current pain points and trends, not
generic 2024 advice from Claude's training data.

Cache strategy
--------------
Keyed by ``business_type`` (lowercased). TTL is 30 days. A cache miss
triggers one Claude API call (~$0.05 with web search) which builds a
JSON brief like::

    {
      "pain_points":           ["...", "..."],
      "trends_2026":           ["...", "..."],
      "winning_pitch_angles":  ["...", "..."],
      "things_to_avoid":       ["...", "..."],
      "industry_jargon":       ["...", "..."],
      "researched_at":         "2026-05-10T08:00:00Z",
      "model":                 "claude-sonnet-4-6",
      "used_web_search":       true
    }

Public surface
--------------
``get_industry_brief(business_type) -> dict``
    Returns the cached brief, building it if missing or stale.
``refresh_industry_brief(business_type) -> dict``
    Forces a re-research even if cache is fresh.
``brief_to_writer_context(brief) -> str``
    Renders the brief as a short text block ready to inject into the
    writer's system prompt.

Why a separate file from llm_client?
* This is a long, one-shot research call (60s+) — different timeout/retry
  profile than per-email writes.
* Uses Claude's web_search tool which most other tasks don't.
* Result is a structured artefact stored with its own TTL — not a
  per-call transient.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger("eluinstnt.industry_researcher")


# Cache TTL — researching once a month is enough; industries don't shift
# weekly. 30 days also keeps the cost predictable: ~12 researches/year/industry.
_CACHE_TTL_DAYS = 30

# Bound how many briefs we ever store. If a user runs pipelines for 50
# different business_types we don't want the table to grow unbounded —
# old briefs stay queryable but we GC the very oldest if we exceed this.
_MAX_BRIEFS = 200


# --------------------------------------------------------------------------- #
# Cache get / set
# --------------------------------------------------------------------------- #
async def _get_cached(business_type: str) -> Optional[dict]:
    """Return cached brief if fresh (within TTL), else None."""
    from db.connection import fetch_one
    try:
        row = await fetch_one(
            """
            SELECT brief, researched_at
              FROM industry_research
             WHERE business_type = $1
            """,
            business_type.strip().lower(),
        )
    except Exception as e:  # noqa: BLE001
        # Most likely cause: table doesn't exist yet (migration not applied).
        # Treat as cache miss so the caller still gets a fresh brief, just
        # without persistence.
        log.debug("[industry] cache read failed: %s", e)
        return None

    if not row:
        return None

    researched_at = row["researched_at"]
    if researched_at and researched_at.tzinfo is None:
        # Postgres returns naive UTC timestamps — make tz-aware for the math.
        researched_at = researched_at.replace(tzinfo=timezone.utc)

    age = datetime.now(timezone.utc) - researched_at
    if age > timedelta(days=_CACHE_TTL_DAYS):
        log.info(
            "[industry] cache stale for %r (age=%d days); will re-research",
            business_type, age.days,
        )
        return None

    brief = row["brief"]
    if isinstance(brief, str):
        # Some asyncpg setups return JSONB as raw string. Parse defensively.
        try:
            brief = json.loads(brief)
        except json.JSONDecodeError:
            return None
    return brief


async def _save(business_type: str, brief: dict) -> None:
    """Persist a brief, replacing any older entry for the same industry."""
    from db.connection import execute
    try:
        await execute(
            """
            INSERT INTO industry_research (business_type, brief, researched_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (business_type)
            DO UPDATE SET brief = EXCLUDED.brief,
                          researched_at = EXCLUDED.researched_at
            """,
            business_type.strip().lower(),
            brief,
        )
        # Bound the table size — drop oldest if we're past the cap.
        await execute(
            """
            DELETE FROM industry_research
             WHERE business_type IN (
                 SELECT business_type FROM industry_research
                  ORDER BY researched_at DESC
                  OFFSET $1
             )
            """,
            _MAX_BRIEFS,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[industry] save failed for %r: %s", business_type, e)


# --------------------------------------------------------------------------- #
# Build a brief by calling Claude (with web search if available)
# --------------------------------------------------------------------------- #
def _research_prompt(business_type: str) -> str:
    """Return the prompt we send to Claude.

    Phrased to elicit specifics — vague answers ("they want growth")
    are useless for cold email personalization. We explicitly ask for
    industry jargon to mirror in emails (so the prospect feels we're
    insiders, not outsiders).
    """
    return f"""You are researching the **{business_type}** industry to help
write better cold outreach emails to people in this industry.

Use web search to find current (2026) information. Then return a single
JSON object with this exact shape:

{{
  "pain_points": [
    "specific operational/business problem #1 they face right now",
    "specific operational/business problem #2"
  ],
  "trends_2026": [
    "concrete trend or technology shift happening this year",
    "..."
  ],
  "winning_pitch_angles": [
    "specific angle/framing that resonates with this audience",
    "..."
  ],
  "things_to_avoid": [
    "phrase, claim, or pitch style that immediately turns them off",
    "..."
  ],
  "industry_jargon": [
    "term insiders use that outsiders don't (helps you sound credible)",
    "..."
  ]
}}

Rules:
* 3-5 items per array. No more, no less.
* Be specific. "AI is changing things" is useless. "GPT-4 is replacing
  junior copywriters at 30% of agencies" is useful.
* Source from 2025-2026 industry reports, blog posts, or news. Skip
  pre-2025 sources — the world has shifted too much.
* Return ONLY the JSON object. No prose, no markdown fences, no
  preamble.
"""


def _strip_json(raw: str) -> Optional[dict]:
    """Defensive JSON extraction — handles markdown fences and prose."""
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("```"):
        s = s.lstrip("`")
        if "\n" in s:
            s = s.split("\n", 1)[1]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # Find the first balanced {...} object in the response.
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(s[start : end + 1])
            except json.JSONDecodeError:
                return None
        return None


async def _call_claude_with_web_search(business_type: str) -> Optional[dict]:
    """Call Claude with web_search enabled. Returns brief dict or None.

    Falls through to the no-web-search fallback if the SDK doesn't
    support the tool (older anthropic package) or if Anthropic has
    rate-limited the web tool.
    """
    # App-wide key (encrypted one from Settings, else .env).
    from workers import claude_client
    api_key = await claude_client.resolve_api_key()
    if not api_key:
        log.warning("[industry] no Anthropic API key set; can't research")
        return None

    try:
        import anthropic
    except ImportError:
        log.error("[industry] `anthropic` package not installed")
        return None

    client = anthropic.AsyncAnthropic(api_key=api_key, timeout=180.0)
    prompt = _research_prompt(business_type)

    # Try with web search first — gives us actual 2026 data.
    used_web = False
    try:
        msg = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=3000,
            messages=[{"role": "user", "content": prompt}],
            tools=[{
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 5,        # cap searches per research to bound cost
            }],
        )
        used_web = True
    except Exception as e:  # noqa: BLE001
        log.warning(
            "[industry] web_search tool unavailable (%s); falling back to "
            "training-data-only research",
            type(e).__name__,
        )
        # Retry without the tool. Claude's training cutoff is recent enough
        # that the brief is still useful, just less current.
        try:
            msg = await client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=3000,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as e2:  # noqa: BLE001
            log.error("[industry] research failed entirely: %s", e2)
            return None

    # Extract text blocks — when web_search is used, the response includes
    # tool_use blocks too which we ignore here (we only want the final text).
    text_parts = []
    try:
        for block in msg.content:
            if getattr(block, "type", None) == "text":
                text_parts.append(getattr(block, "text", ""))
    except Exception as e:  # noqa: BLE001
        log.warning("[industry] failed to extract text blocks: %s", e)
        return None
    raw = "".join(text_parts).strip()

    brief = _strip_json(raw)
    if not brief:
        log.warning(
            "[industry] response wasn't parseable JSON. First 200 chars: %s",
            raw[:200],
        )
        return None

    # Stamp metadata so the UI can show "researched 5 days ago, web search used".
    brief["researched_at"] = datetime.now(timezone.utc).isoformat()
    brief["model"] = "claude-sonnet-4-6"
    brief["used_web_search"] = used_web

    log.info(
        "[industry] researched %r — %d pain_points, %d trends, web=%s",
        business_type,
        len(brief.get("pain_points", []) or []),
        len(brief.get("trends_2026", []) or []),
        used_web,
    )
    return brief


# --------------------------------------------------------------------------- #
# Public surface
# --------------------------------------------------------------------------- #
async def get_industry_brief(business_type: str) -> Optional[dict]:
    """Return the cached or freshly-built brief for an industry.

    Returns None only if EVERYTHING fails (no API key, network down,
    Claude returns garbage). Callers should treat None as "skip the
    industry context, write a generic email" — never as a hard error.
    """
    if not business_type or not business_type.strip():
        return None

    cached = await _get_cached(business_type)
    if cached:
        return cached

    brief = await _call_claude_with_web_search(business_type)
    if brief:
        await _save(business_type, brief)
    return brief


async def refresh_industry_brief(business_type: str) -> Optional[dict]:
    """Force a re-research, ignoring the cache. Used by the Settings UI."""
    brief = await _call_claude_with_web_search(business_type)
    if brief:
        await _save(business_type, brief)
    return brief


def brief_to_writer_context(brief: dict | None) -> str:
    """Render a brief as a short text block ready for the writer's system prompt.

    Empty / None brief → empty string. Caller can unconditionally
    concatenate without checking for None.

    Output is bounded to ~600 chars so it doesn't dominate the prompt.
    The writer is supposed to use this as background context, not
    quote it verbatim.
    """
    if not brief or not isinstance(brief, dict):
        return ""

    def _pick(key: str, n: int = 3) -> list[str]:
        items = brief.get(key) or []
        if not isinstance(items, list):
            return []
        return [str(x).strip() for x in items[:n] if str(x).strip()]

    pains = _pick("pain_points")
    trends = _pick("trends_2026")
    angles = _pick("winning_pitch_angles")
    avoid = _pick("things_to_avoid")
    jargon = _pick("industry_jargon", n=5)

    lines: list[str] = []
    if pains:
        lines.append("Current pain points: " + "; ".join(pains))
    if trends:
        lines.append("2026 trends: " + "; ".join(trends))
    if angles:
        lines.append("Pitch angles that resonate: " + "; ".join(angles))
    if avoid:
        lines.append("AVOID these turn-offs: " + "; ".join(avoid))
    if jargon:
        lines.append("Industry terms to use naturally: " + ", ".join(jargon))

    if not lines:
        return ""

    return "INDUSTRY CONTEXT (use as background, don't quote):\n" + "\n".join(
        f"- {line}" for line in lines
    )
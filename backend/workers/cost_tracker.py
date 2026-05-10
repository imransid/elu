"""
EluInstnt — AI cost tracker
============================
Logs every LLM call (Claude or Ollama) into ``ai_calls`` and answers
budget questions for the router.

Why a dedicated module?
- The writer/analyzer/researcher each call ``llm_client.generate``,
  which calls into here once per generation. Keeping the SQL in one
  place avoids spreading INSERTs across five workers.
- Budget enforcement (auto-fallback to Ollama when monthly Claude spend
  hits the user's cap) needs a single source of truth for "how much
  have we spent this calendar month".

Public interface (used by ``llm_client``):
    log_call(...)            — record one call (always succeeds)
    is_over_budget(provider) — True iff Claude spend ≥ monthly cap
    monthly_spend_usd()      — float, current calendar month
    budget_status()          — dict for UI ("limit, spent, percent_used")

All functions are best-effort: a logging failure NEVER blocks a
generation. The pipeline cares about producing emails, not telemetry.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from db.connection import fetch_one, execute, fetch_all

log = logging.getLogger("eluinstnt.cost_tracker")


# --------------------------------------------------------------------------- #
# Settings access — uses the existing key/value `settings` table
# --------------------------------------------------------------------------- #
_DEFAULT_MONTHLY_BUDGET_USD = 25.0
_DEFAULT_BUDGET_ACTION = "fallback"  # 'fallback' | 'stop' | 'warn'


async def _get_setting(key: str, default: Any) -> Any:
    """Read a JSONB setting value. Returns ``default`` on miss/error."""
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception as e:  # noqa: BLE001
        log.debug("[cost_tracker] settings read failed for %s: %s", key, e)
        return default
    if not row:
        return default
    val = row.get("value")
    # asyncpg's JSONB codec returns the parsed value already, but defensively
    # handle the case where some other path stored a JSON string.
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:  # noqa: BLE001
            return val
    return val if val is not None else default


async def get_monthly_budget_usd() -> float:
    raw = await _get_setting("monthly_budget_usd", _DEFAULT_MONTHLY_BUDGET_USD)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MONTHLY_BUDGET_USD


async def get_budget_action() -> str:
    raw = await _get_setting("budget_action", _DEFAULT_BUDGET_ACTION)
    val = str(raw or "").strip().lower()
    return val if val in ("fallback", "stop", "warn") else _DEFAULT_BUDGET_ACTION


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #
async def log_call(
    *,
    task_name: str,
    provider: str,
    model: str,
    text: Optional[str] = None,
    input_tokens: int = 0,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float = 0.0,
    duration_ms: int = 0,
    lead_id: Optional[int] = None,
    pipeline_run_id: Optional[int] = None,
    ok: bool = True,
    error: Optional[str] = None,
    **_unused: Any,  # tolerate extra kwargs from upstream return shapes
) -> None:
    """Insert one row into ``ai_calls``. Never raises.

    Accepts the full LLM result dict as kwargs so callers can do::

        result = await llm_client.generate(...)
        await cost_tracker.log_call(task_name="email_writer", **result)
    """
    try:
        await execute(
            """
            INSERT INTO ai_calls (
                task_name, provider, model,
                lead_id, pipeline_run_id,
                input_tokens, cached_input_tokens, output_tokens,
                cost_usd, duration_ms,
                success, error_message
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            task_name,
            provider,
            model,
            lead_id,
            pipeline_run_id,
            int(input_tokens or 0),
            int(cached_input_tokens or 0),
            int(output_tokens or 0),
            float(cost_usd or 0.0),
            int(duration_ms or 0),
            bool(ok),
            error,
        )
    except Exception as e:  # noqa: BLE001
        # Telemetry is best-effort: never break a pipeline because logging failed.
        log.debug("[cost_tracker] log_call insert failed: %s", e)


# --------------------------------------------------------------------------- #
# Spend queries
# --------------------------------------------------------------------------- #
def _month_start_utc() -> datetime:
    """First instant of the current calendar month, UTC."""
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def monthly_spend_usd(provider: str = "claude") -> float:
    """Sum of ``cost_usd`` for the given provider this calendar month."""
    try:
        row = await fetch_one(
            """
            SELECT COALESCE(SUM(cost_usd), 0)::float8 AS total
              FROM ai_calls
             WHERE provider = $1
               AND created_at >= $2
            """,
            provider,
            _month_start_utc(),
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[cost_tracker] monthly_spend query failed: %s", e)
        return 0.0
    return float((row or {}).get("total") or 0.0)


async def is_over_budget(provider: str = "claude") -> bool:
    """True iff this month's paid-provider spend has reached the budget cap.

    Ollama (free) is never over budget. Returns False for any provider
    that's not 'claude' so we don't accidentally throttle local calls.
    """
    if provider != "claude":
        return False
    spent = await monthly_spend_usd("claude")
    cap = await get_monthly_budget_usd()
    if cap <= 0:
        return False  # 0 means "no limit"
    return spent >= cap


async def budget_status() -> dict:
    """Compact status dict for the Settings/Stats screens."""
    cap = await get_monthly_budget_usd()
    spent = await monthly_spend_usd("claude")
    pct = 0.0 if cap <= 0 else min(100.0, (spent / cap) * 100.0)
    return {
        "monthly_budget_usd": round(cap, 2),
        "spent_this_month_usd": round(spent, 6),
        "percent_used": round(pct, 1),
        "over_budget": cap > 0 and spent >= cap,
        "action_when_hit": await get_budget_action(),
    }


async def recent_calls(limit: int = 50) -> list[dict]:
    """Most recent AI calls — for a debug panel in Settings."""
    try:
        return await fetch_all(
            """
            SELECT id, created_at, task_name, provider, model,
                   input_tokens, cached_input_tokens, output_tokens,
                   cost_usd, duration_ms, success, error_message,
                   lead_id, pipeline_run_id
              FROM ai_calls
             ORDER BY created_at DESC
             LIMIT $1
            """,
            int(limit),
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[cost_tracker] recent_calls query failed: %s", e)
        return []


async def spend_by_task(provider: str = "claude") -> list[dict]:
    """Per-task cost breakdown for the current month."""
    try:
        return await fetch_all(
            """
            SELECT task_name,
                   COUNT(*)::int                         AS calls,
                   COALESCE(SUM(cost_usd), 0)::float8    AS cost_usd,
                   COALESCE(SUM(input_tokens), 0)::int   AS input_tokens,
                   COALESCE(SUM(output_tokens), 0)::int  AS output_tokens
              FROM ai_calls
             WHERE provider = $1
               AND created_at >= $2
          GROUP BY task_name
          ORDER BY cost_usd DESC
            """,
            provider,
            _month_start_utc(),
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[cost_tracker] spend_by_task query failed: %s", e)
        return []
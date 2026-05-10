"""
EluInstnt — LLM router (with usage logging)
=============================================
Same interface as before — ``generate(task_name, prompt, ...)`` and
``generate_json(task_name, prompt, ...)`` — but every dispatch now writes
a row to the ``ai_calls`` table so the Settings → AI Usage screen can
show spend, per-task breakdown, and recent activity.

Why log here (and not in claude_client)?
* One touchpoint covers BOTH providers. We get a complete picture
  including Ollama calls (cost $0) so the user can prove the dropdown
  is working when they switch providers.
* The router knows the task name. Individual provider clients don't —
  they'd need it passed in, which couples them to the routing logic.
* Failures get logged too. If Claude returns None (rate limit, bad
  key, etc.) and we fall back to Ollama, we end up with TWO rows for
  that one user request: one failed Claude call + one successful
  Ollama call. That's accurate — the user can see exactly what happened.

Settings keys (unchanged from before):
    {task}_provider, {task}_claude_model, {task}_ollama_model
    plus ai_<task>_*, ai_task_<task>_*, {task}_llm_* shapes for compat.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from workers import claude_client, ollama_client

log = logging.getLogger("eluinstnt.llm_client")


# --------------------------------------------------------------------------- #
# Pricing — duplicated from claude_client so we can compute cost for
# logging without round-tripping into that module's private helpers.
# Kept in sync manually; both tables are short.
# --------------------------------------------------------------------------- #
_CLAUDE_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-4-7":            (5.00, 25.00),
    "claude-opus-4-6":            (5.00, 25.00),
    "claude-sonnet-4-6":          (3.00, 15.00),
    "claude-haiku-4-5-20251001":  (1.00, 5.00),
    "claude-haiku-4-5":           (1.00, 5.00),
}


def _estimate_claude_cost_usd(model: str, in_tok: int, out_tok: int) -> float:
    rates = _CLAUDE_PRICING_USD_PER_MTOK.get(model) or (3.00, 15.00)
    in_rate, out_rate = rates
    return (in_tok / 1_000_000) * in_rate + (out_tok / 1_000_000) * out_rate


# --------------------------------------------------------------------------- #
# Config cache (unchanged)
# --------------------------------------------------------------------------- #
_CONFIG_CACHE_TTL_SEC = 30.0
_config_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = asyncio.Lock()


def invalidate_config_cache(task_name: Optional[str] = None) -> None:
    if task_name is None:
        _config_cache.clear()
    else:
        _config_cache.pop(task_name, None)


# --------------------------------------------------------------------------- #
# Defaults per task
# --------------------------------------------------------------------------- #
_TASK_DEFAULTS: dict[str, dict] = {
    "email_writer":       {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "ollama_model": "qwen2.5:7b"},
    "analyzer":           {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "ollama_model": "qwen2.5:7b"},
    "researcher":         {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "ollama_model": "qwen2.5:7b"},
    "quirlbot_humanizer": {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "ollama_model": "qwen2.5:7b"},
    "quirlbot_research":  {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "ollama_model": "qwen2.5:7b"},
    "reply_classifier":   {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "ollama_model": "qwen2.5:7b"},
    "whatsapp_writer":    {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "ollama_model": "qwen2.5:7b"},
}


# --------------------------------------------------------------------------- #
# Settings reader
# --------------------------------------------------------------------------- #
async def _read_setting(key: str) -> Optional[Any]:
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    return row.get("value")


async def _resolve_task_config(task_name: str) -> dict:
    defaults = _TASK_DEFAULTS.get(task_name, {
        "provider": "ollama",
        "claude_model": "claude-sonnet-4-6",
        "ollama_model": "qwen2.5:7b",
    })

    provider_keys = [
        f"{task_name}_provider",
        f"ai_{task_name}_provider",
        f"ai_task_{task_name}_provider",
        f"{task_name}_llm_provider",
    ]
    claude_model_keys = [
        f"{task_name}_claude_model",
        f"ai_{task_name}_claude_model",
        f"{task_name}_llm_claude_model",
    ]
    ollama_model_keys = [
        f"{task_name}_ollama_model",
        f"ai_{task_name}_ollama_model",
        f"{task_name}_llm_ollama_model",
    ]

    provider = None
    for k in provider_keys:
        v = await _read_setting(k)
        if v:
            provider = str(v).strip().lower()
            break
    if provider not in ("claude", "ollama"):
        provider = defaults["provider"]

    claude_model = None
    for k in claude_model_keys:
        v = await _read_setting(k)
        if v:
            claude_model = str(v).strip()
            break
    if not claude_model:
        claude_model = defaults["claude_model"]

    ollama_model = None
    for k in ollama_model_keys:
        v = await _read_setting(k)
        if v:
            ollama_model = str(v).strip()
            break
    if not ollama_model:
        v = await _read_setting("ollama_preferred_model")
        if v:
            ollama_model = str(v).strip()
        else:
            ollama_model = defaults["ollama_model"]

    return {
        "provider": provider,
        "claude_model": claude_model,
        "ollama_model": ollama_model,
    }


async def get_task_config(task_name: str) -> dict:
    now = time.monotonic()
    async with _cache_lock:
        cached = _config_cache.get(task_name)
        if cached and (now - cached[0] < _CONFIG_CACHE_TTL_SEC):
            return cached[1]
        cfg = await _resolve_task_config(task_name)
        _config_cache[task_name] = (now, cfg)
        return cfg


async def provider_status() -> dict:
    claude_ok = await claude_client.is_available()
    try:
        ollama_models = await ollama_client.list_models(force=True)
        ollama_ok = bool(ollama_models)
    except Exception:  # noqa: BLE001
        ollama_models = []
        ollama_ok = False

    return {
        "claude": {
            "available": claude_ok,
            "monthly_spend_usd": await claude_client.get_monthly_spend_usd(),
        },
        "ollama": {
            "available": ollama_ok,
            "models": ollama_models,
        },
    }


# --------------------------------------------------------------------------- #
# Usage logging
# --------------------------------------------------------------------------- #
# We log every call (success or failure, claude or ollama) so the
# Settings → AI Usage dashboard has a complete picture. Logging is
# best-effort: if the DB write fails, we swallow the error rather
# than failing the actual LLM call. Worst case we miss one row.
# --------------------------------------------------------------------------- #
async def _log_call(
    *,
    task_name: str,
    provider: str,
    model: str,
    success: bool,
    duration_ms: int,
    cost_usd: float = 0.0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    error_message: Optional[str] = None,
) -> None:
    try:
        from db.connection import execute
        await execute(
            """
            INSERT INTO ai_calls
                (task_name, provider, model, input_tokens, output_tokens,
                 cost_usd, success, duration_ms, error_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            task_name, provider, model,
            int(input_tokens), int(output_tokens),
            float(cost_usd), bool(success),
            int(duration_ms), (error_message or None),
        )
    except Exception as e:  # noqa: BLE001
        # Don't let logging break the actual call. Most likely cause:
        # ai_calls table doesn't exist yet (migration not applied).
        log.debug("[llm] usage log write failed: %s", e)


def _extract_token_counts(provider: str, raw_result: Any) -> tuple[int, int]:
    """Pull (input_tokens, output_tokens) from a provider response.

    For Claude the SDK exposes msg.usage but our client doesn't return
    that — it returns plain text. So we approximate from response length
    until/unless we plumb usage through. Approximation: 1 token ≈ 4 chars.
    For Ollama we just approximate too — Ollama doesn't bill so it's only
    used for "calls made" displays.
    """
    if not raw_result:
        return 0, 0
    # raw_result is either a string (generate) or a dict (generate_json).
    if isinstance(raw_result, dict):
        out_chars = sum(len(str(v)) for v in raw_result.values())
    else:
        out_chars = len(str(raw_result))
    # Output approximation only — input is harder to reconstruct here
    # without the original prompt+system. We log 0 for input and let
    # the dashboard show "approx" in tooltips.
    return 0, max(1, out_chars // 4)


# --------------------------------------------------------------------------- #
# Dispatch with logging
# --------------------------------------------------------------------------- #
async def _dispatch(
    task_name: str,
    *,
    json_mode: bool,
    prompt: str,
    system: Optional[str],
    temperature: float,
    timeout: float,
    max_tokens: int,
) -> Optional[Any]:
    cfg = await get_task_config(task_name)
    provider = cfg["provider"]

    async def _call_claude() -> Optional[Any]:
        fn = claude_client.generate_json if json_mode else claude_client.generate
        return await fn(
            prompt, system=system,
            model=cfg["claude_model"],
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
        )

    async def _call_ollama() -> Optional[Any]:
        fn = ollama_client.generate_json if json_mode else ollama_client.generate
        return await fn(
            prompt, system=system,
            model=cfg["ollama_model"],
            temperature=temperature,
            timeout=timeout,
        )

    primary, fallback, primary_name, fallback_name = (
        (_call_claude, _call_ollama, "claude", "ollama")
        if provider == "claude"
        else (_call_ollama, _call_claude, "ollama", "claude")
    )
    primary_model = cfg["claude_model"] if primary_name == "claude" else cfg["ollama_model"]
    fallback_model = cfg["ollama_model"] if primary_name == "claude" else cfg["claude_model"]

    log.info(
        "[llm] task=%s provider=%s model=%s json=%s",
        task_name, primary_name, primary_model, json_mode,
    )

    # ----- primary call -----
    started = time.monotonic()
    primary_error: Optional[str] = None
    try:
        result = await primary()
    except Exception as e:  # noqa: BLE001
        log.warning("[llm] %s call raised: %s", primary_name, e)
        result = None
        primary_error = str(e)[:500]

    duration_ms = int((time.monotonic() - started) * 1000)

    # Compute cost for the log row (Claude only — Ollama is $0).
    cost = 0.0
    in_tok, out_tok = 0, 0
    if primary_name == "claude" and result is not None:
        in_tok, out_tok = _extract_token_counts("claude", result)
        cost = _estimate_claude_cost_usd(primary_model, in_tok, out_tok)

    # Always write a log row so the dashboard sees this attempt.
    await _log_call(
        task_name=task_name, provider=primary_name, model=primary_model,
        success=result is not None,
        duration_ms=duration_ms,
        cost_usd=cost, input_tokens=in_tok, output_tokens=out_tok,
        error_message=primary_error if result is None else None,
    )

    if result is not None:
        return result

    # ----- fallback call -----
    log.warning(
        "[llm] %s returned no result for task=%s; trying fallback %s",
        primary_name, task_name, fallback_name,
    )

    if fallback_name == "claude" and not await claude_client.is_available():
        log.info("[llm] fallback claude unavailable, giving up")
        return None
    if fallback_name == "ollama" and not await ollama_client.is_available():
        log.info("[llm] fallback ollama unavailable, giving up")
        return None

    started = time.monotonic()
    fb_error: Optional[str] = None
    try:
        result = await fallback()
    except Exception as e:  # noqa: BLE001
        log.error("[llm] fallback %s also failed: %s", fallback_name, e)
        result = None
        fb_error = str(e)[:500]

    duration_ms = int((time.monotonic() - started) * 1000)

    cost = 0.0
    in_tok, out_tok = 0, 0
    if fallback_name == "claude" and result is not None:
        in_tok, out_tok = _extract_token_counts("claude", result)
        cost = _estimate_claude_cost_usd(fallback_model, in_tok, out_tok)

    await _log_call(
        task_name=task_name, provider=fallback_name, model=fallback_model,
        success=result is not None,
        duration_ms=duration_ms,
        cost_usd=cost, input_tokens=in_tok, output_tokens=out_tok,
        error_message=fb_error if result is None else None,
    )

    return result


# --------------------------------------------------------------------------- #
# Public surface — unchanged from before
# --------------------------------------------------------------------------- #
async def generate(
    task_name: str,
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    timeout: float = 120.0,
    max_tokens: int = 2000,
) -> Optional[str]:
    return await _dispatch(
        task_name, json_mode=False,
        prompt=prompt, system=system,
        temperature=temperature, timeout=timeout, max_tokens=max_tokens,
    )


async def generate_json(
    task_name: str,
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    timeout: float = 120.0,
    max_tokens: int = 2000,
) -> Optional[dict]:
    return await _dispatch(
        task_name, json_mode=True,
        prompt=prompt, system=system,
        temperature=temperature, timeout=timeout, max_tokens=max_tokens,
    )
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

from workers import claude_client, claude_code_client, gemini_client, ollama_client

log = logging.getLogger("eluinstnt.llm_client")


# --------------------------------------------------------------------------- #
# Pricing — duplicated from claude_client so we can compute cost for
# logging without round-tripping into that module's private helpers.
# Kept in sync manually; both tables are short.
# --------------------------------------------------------------------------- #
_CLAUDE_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-4-8":            (5.00, 25.00),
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


_GEMINI_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gemini-2.5-pro":   (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-1.5-pro":   (1.25, 5.00),
    "gemini-1.5-flash": (0.075, 0.30),
}


def _estimate_gemini_cost_usd(model: str, in_tok: int, out_tok: int) -> float:
    rates = _GEMINI_PRICING_USD_PER_MTOK.get(model) or (0.30, 2.50)
    in_rate, out_rate = rates
    return (in_tok / 1_000_000) * in_rate + (out_tok / 1_000_000) * out_rate


def _estimate_cost_usd(provider: str, model: str, in_tok: int, out_tok: int) -> float:
    """Per-provider cost for the usage log (Ollama is always $0)."""
    if provider == "claude":
        return _estimate_claude_cost_usd(model, in_tok, out_tok)
    if provider == "gemini":
        return _estimate_gemini_cost_usd(model, in_tok, out_tok)
    return 0.0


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
_DEF_GEMINI = "gemini-2.5-flash"
_TASK_DEFAULTS: dict[str, dict] = {
    "email_writer":       {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "outreach_strategist": {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b", "claude_code_model": "claude-opus-4-8"},
    "cover_letter":       {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "analyzer":           {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "researcher":         {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "quirlbot_humanizer": {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "quirlbot_research":  {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "reply_classifier":   {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "whatsapp_writer":    {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "autopp_writer":      {"provider": "ollama", "claude_model": "claude-sonnet-4-6", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
    "sheet_mapper":       {"provider": "ollama", "claude_model": "claude-haiku-4-5-20251001", "gemini_model": _DEF_GEMINI, "ollama_model": "qwen2.5:7b"},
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
        "gemini_model": _DEF_GEMINI,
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
    gemini_model_keys = [
        f"{task_name}_gemini_model",
        f"ai_{task_name}_gemini_model",
        f"{task_name}_llm_gemini_model",
    ]
    ollama_model_keys = [
        f"{task_name}_ollama_model",
        f"ai_{task_name}_ollama_model",
        f"{task_name}_llm_ollama_model",
    ]

    claude_code_model_keys = [
        f"{task_name}_claude_code_model",
        f"ai_{task_name}_claude_code_model",
    ]

    provider = None
    for k in provider_keys:
        v = await _read_setting(k)
        if v:
            provider = str(v).strip().lower()
            break
    # "claude_code" drives the local `claude` CLI on the user's subscription
    # (Opus, no API cost). Accepted alongside the metered providers.
    if provider not in ("claude", "gemini", "ollama", "claude_code"):
        provider = defaults["provider"]

    claude_model = None
    for k in claude_model_keys:
        v = await _read_setting(k)
        if v:
            claude_model = str(v).strip()
            break
    if not claude_model:
        claude_model = defaults["claude_model"]

    gemini_model = None
    for k in gemini_model_keys:
        v = await _read_setting(k)
        if v:
            gemini_model = str(v).strip()
            break
    if not gemini_model:
        gemini_model = defaults.get("gemini_model", _DEF_GEMINI)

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

    # Model the Claude Code CLI should use. Opus by default (the user wants
    # Opus quality; the subscription covers it). Only the family matters —
    # claude_code_client maps it to a `claude --model` alias.
    claude_code_model = None
    for k in claude_code_model_keys:
        v = await _read_setting(k)
        if v:
            claude_code_model = str(v).strip()
            break
    if not claude_code_model:
        claude_code_model = defaults.get("claude_code_model", "claude-opus-4-8")

    return {
        "provider": provider,
        "claude_model": claude_model,
        "gemini_model": gemini_model,
        "ollama_model": ollama_model,
        "claude_code_model": claude_code_model,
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
    gemini_ok = await gemini_client.is_available()
    claude_code_ok = await claude_code_client.is_available()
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
        "claude_code": {
            # Drives the local `claude` CLI on the subscription — no API spend.
            "available": claude_code_ok,
            "monthly_spend_usd": 0.0,
        },
        "gemini": {
            "available": gemini_ok,
            "monthly_spend_usd": await gemini_client.get_monthly_spend_usd(),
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
    schema: Optional[dict] = None,
) -> Optional[Any]:
    cfg = await get_task_config(task_name)
    provider = cfg["provider"]

    # Map a provider name -> (callable, model, availability-check). The callable
    # runs the provider's generate/generate_json with this task's params.
    def _model_for(name: str) -> str:
        return {
            "claude": cfg["claude_model"],
            "gemini": cfg["gemini_model"],
            "ollama": cfg["ollama_model"],
            "claude_code": cfg.get("claude_code_model", "claude-opus-4-8"),
        }[name]

    def _make_call(name: str):
        client = {
            "claude": claude_client,
            "gemini": gemini_client,
            "ollama": ollama_client,
            "claude_code": claude_code_client,
        }[name]
        fn = client.generate_json if json_mode else client.generate
        if name == "ollama":
            # Ollama client doesn't take max_tokens/schema.
            async def _run():
                return await fn(prompt, system=system, model=_model_for(name),
                                temperature=temperature, timeout=timeout)
        else:
            # Pass the JSON schema (structured outputs) only on the json path.
            extra = {"schema": schema} if (json_mode and schema) else {}
            async def _run():
                return await fn(prompt, system=system, model=_model_for(name),
                                temperature=temperature, max_tokens=max_tokens,
                                timeout=timeout, **extra)
        return _run

    _avail = {
        "claude": claude_client.is_available,
        "gemini": gemini_client.is_available,
        "ollama": ollama_client.is_available,
        "claude_code": claude_code_client.is_available,
    }

    # Primary = configured provider; fallback = Ollama (local/free), or Claude
    # when the primary already is Ollama. Preserves prior claude<->ollama behaviour.
    primary_name = provider
    fallback_name = "ollama" if provider != "ollama" else "claude"

    async def _attempt(name: str) -> Optional[Any]:
        model = _model_for(name)
        started = time.monotonic()
        err: Optional[str] = None
        try:
            res = await _make_call(name)()
        except Exception as e:  # noqa: BLE001
            log.warning("[llm] %s call raised: %s", name, e)
            res, err = None, str(e)[:500]
        duration_ms = int((time.monotonic() - started) * 1000)
        cost, in_tok, out_tok = 0.0, 0, 0
        if res is not None:
            in_tok, out_tok = _extract_token_counts(name, res)
            cost = _estimate_cost_usd(name, model, in_tok, out_tok)
        await _log_call(
            task_name=task_name, provider=name, model=model,
            success=res is not None, duration_ms=duration_ms,
            cost_usd=cost, input_tokens=in_tok, output_tokens=out_tok,
            error_message=err if res is None else None,
        )
        return res

    log.info("[llm] task=%s provider=%s model=%s json=%s",
             task_name, primary_name, _model_for(primary_name), json_mode)

    # ----- primary call -----
    result = await _attempt(primary_name)
    if result is not None:
        return result

    # ----- fallback call -----
    log.warning("[llm] %s returned no result for task=%s; trying fallback %s",
                primary_name, task_name, fallback_name)
    if not await _avail[fallback_name]():
        log.info("[llm] fallback %s unavailable, giving up", fallback_name)
        return None
    return await _attempt(fallback_name)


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
    schema: Optional[dict] = None,
) -> Optional[dict]:
    """Generate JSON. Pass ``schema`` (a JSON Schema) to enable native
    structured outputs on the Claude path — schema-guaranteed, no regex
    parsing. Gemini uses JSON mode; Ollama keeps the forgiving parse."""
    return await _dispatch(
        task_name, json_mode=True,
        prompt=prompt, system=system,
        temperature=temperature, timeout=timeout, max_tokens=max_tokens,
        schema=schema,
    )
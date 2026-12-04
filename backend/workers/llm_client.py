"""
EluInstnt — LLM router (with usage logging)
=============================================
Same interface as before — ``generate(task_name, prompt, ...)`` and
``generate_json(task_name, prompt, ...)`` — used by every text-generating
module (email writer, strategist, reply classifier, Quirlbot, AutoPP, CRM
sheet mapping…). Each module has its own provider/model/fallback, configured
in Settings → AI modules (see ``workers.ai_modules``).

Per call:
1. Try the module's provider. Provider clients refuse instantly (no request)
   when they can't work — no key, CLI not installed/signed in, model not on
   the free tier, provider paused by the circuit breaker — so an unusable
   provider costs nothing and can't loop.
2. If it fails and the module has a fallback provider, try that once.
3. Log every attempt to ``ai_calls`` with the real status (ok / error /
   skipped), the classified error, real token counts where the provider
   reports them, and the billing class. Skips of the same kind are logged at
   most once a minute per module/provider so a 500-lead run can't flood it.

``last_error()`` returns the reason the last call failed, for callers that
show it to the user.

Settings keys: {task}_provider, {task}_{provider}_model,
{task}_fallback_provider (plus legacy ai_<task>_* shapes, still read).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from workers import ai_core, claude_client, claude_code_client, gemini_client, ollama_client
from workers.ai_core import AIError

log = logging.getLogger("eluinstnt.llm_client")

_PROVIDERS = ("claude", "gemini", "ollama", "claude_code")


# --------------------------------------------------------------------------- #
# Config cache
# --------------------------------------------------------------------------- #
_CONFIG_CACHE_TTL_SEC = 30.0
_config_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = asyncio.Lock()


def invalidate_config_cache(task_name: Optional[str] = None) -> None:
    if task_name is None:
        _config_cache.clear()
    else:
        _config_cache.pop(task_name, None)


async def _read_setting(key: str) -> Optional[Any]:
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    return row.get("value")


async def _first_setting(keys: list[str]) -> Optional[str]:
    for k in keys:
        v = await _read_setting(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


async def _resolve_task_config(task_name: str) -> dict:
    from workers.ai_modules import ROUTED_DEFAULTS
    defaults = ROUTED_DEFAULTS.get(task_name, {
        "provider": "gemini", "claude_model": "claude-sonnet-5", "claude_code_model": "opus",
    })

    provider = await _first_setting([
        f"{task_name}_provider", f"ai_{task_name}_provider",
        f"ai_task_{task_name}_provider", f"{task_name}_llm_provider",
    ])
    provider = (provider or "").lower()
    if provider not in _PROVIDERS:
        provider = defaults["provider"]

    claude_model = await _first_setting([
        f"{task_name}_claude_model", f"ai_{task_name}_claude_model", f"{task_name}_llm_claude_model",
    ]) or defaults["claude_model"]

    gemini_model = await _first_setting([
        f"{task_name}_gemini_model", f"ai_{task_name}_gemini_model", f"{task_name}_llm_gemini_model",
    ]) or await gemini_client.resolve_default_model()

    ollama_keys = [f"{task_name}_ollama_model", f"ai_{task_name}_ollama_model", f"{task_name}_llm_ollama_model"]
    if task_name.startswith("quirlbot"):
        ollama_keys.append("ollama_model")  # Quirlbot's long-standing setting
    ollama_keys.append("ollama_preferred_model")
    ollama_model = await _first_setting(ollama_keys) or "qwen2.5:7b"

    claude_code_model = await _first_setting([
        f"{task_name}_claude_code_model", f"ai_{task_name}_claude_code_model",
    ]) or defaults.get("claude_code_model", "opus")

    fallback = (await _first_setting([f"{task_name}_fallback_provider"]) or "").lower()
    if fallback not in _PROVIDERS and fallback != "none":
        # No explicit fallback: use something that costs nothing — free-tier
        # Gemini when a key is set and the tier is "free", else the local
        # Ollama. Never an automatic paid API.
        if (provider != "gemini" and await gemini_client.billing_tier() == "free"
                and await gemini_client.has_api_key()):
            fallback = "gemini"
        elif provider != "ollama" and await ollama_client.is_available():
            fallback = "ollama"
        else:
            fallback = "none"
    if fallback == provider:
        fallback = "none"

    return {
        "provider": provider,
        "claude_model": claude_model,
        "gemini_model": gemini_model,
        "ollama_model": ollama_model,
        "claude_code_model": claude_code_model,
        "fallback_provider": fallback,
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
        "claude": {"available": claude_ok, "monthly_spend_usd": await claude_client.get_monthly_spend_usd()},
        "claude_code": {"available": claude_code_ok, "monthly_spend_usd": 0.0},
        "gemini": {"available": gemini_ok, "monthly_spend_usd": await gemini_client.get_monthly_spend_usd()},
        "ollama": {"available": ollama_ok, "models": ollama_models},
    }


# --------------------------------------------------------------------------- #
# Logging helpers
# --------------------------------------------------------------------------- #
_skip_logged: dict[tuple[str, str, str], float] = {}
skipped_counts: dict[str, int] = {}   # provider -> skips since the backend started


def _approx_usage(provider: str, raw_result: Any) -> dict:
    """Token approximation for providers that don't report usage (1 tok ≈ 4 chars)."""
    if not raw_result:
        return {}
    chars = sum(len(str(v)) for v in raw_result.values()) if isinstance(raw_result, dict) else len(str(raw_result))
    return {"output_tokens": max(1, chars // 4), "cost_usd": 0.0, "cost_is_estimate": True,
            "billing": ai_core.billing_for(provider)}


async def _record(task_name: str, provider: str, model: str, status: str, started: float,
                  usage: Optional[dict], error: Optional[AIError]) -> None:
    if status == "skipped" and error is not None:
        skipped_counts[provider] = skipped_counts.get(provider, 0) + 1
        k = (task_name, provider, error.kind)
        now = time.monotonic()
        if now - _skip_logged.get(k, 0) < 60:
            return
        _skip_logged[k] = now
    await ai_core.record_call(
        module=task_name, provider=provider, model=model, status=status,
        duration_ms=int((time.monotonic() - started) * 1000), usage=usage, error=error,
    )


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
def last_error() -> Optional[AIError]:
    """Why the most recent routed call in this task failed (None if it worked)."""
    return ai_core.last_error()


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

    def _model_for(name: str) -> str:
        return {
            "claude": cfg["claude_model"],
            "gemini": cfg["gemini_model"],
            "ollama": cfg["ollama_model"],
            "claude_code": cfg["claude_code_model"],
        }[name]

    async def _call(name: str) -> Optional[Any]:
        client = {"claude": claude_client, "gemini": gemini_client,
                  "ollama": ollama_client, "claude_code": claude_code_client}[name]
        fn = client.generate_json if json_mode else client.generate
        if name == "ollama":
            return await fn(prompt, system=system, model=_model_for(name),
                            temperature=temperature, timeout=timeout)
        extra = {"schema": schema} if (json_mode and schema) else {}
        return await fn(prompt, system=system, model=_model_for(name), temperature=temperature,
                        max_tokens=max_tokens, timeout=timeout, **extra)

    chain = [cfg["provider"]]
    if cfg.get("fallback_provider") not in (None, "none", cfg["provider"]):
        chain.append(cfg["fallback_provider"])

    errors: list[AIError] = []
    with ai_core.module_context(task_name), ai_core.routed_call():
        for i, name in enumerate(chain):
            model = _model_for(name)
            started = time.monotonic()
            ai_core.reset_call_context()
            try:
                res = await _call(name)
            except Exception as e:  # noqa: BLE001 — a client bug must not kill the caller
                log.warning("[llm] %s call raised: %s", name, ai_core.sanitize(str(e)))
                res = None
                ai_core.set_last_error(AIError("unknown", provider=name, model=model, detail=str(e)))
            if res is not None:
                usage = ai_core.last_usage() or _approx_usage(name, res)
                await _record(task_name, name, model, "ok", started, usage, None)
                if i > 0:
                    log.info("[llm] task=%s served by fallback %s after: %s",
                             task_name, name, errors[0].log_line() if errors else "")
                ai_core.set_last_error(None)
                return res
            err = ai_core.last_error() or AIError(
                "invalid_response", "The provider returned no answer.", provider=name, model=model)
            err.provider = err.provider or name
            err.model = err.model or model
            errors.append(err)
            await _record(task_name, name, model, "skipped" if err.local else "error", started, None, err)
            if not err.local:
                log.warning("[llm] task=%s %s/%s failed: %s", task_name, name, model, err.log_line())

    primary_err = errors[0] if errors else None
    ai_core.set_last_error(primary_err)
    return None


# --------------------------------------------------------------------------- #
# Public surface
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
    """Generate JSON. Pass ``schema`` (a JSON Schema) for native structured
    outputs on Claude / Claude Code; Gemini uses JSON mode; Ollama keeps the
    forgiving parse."""
    return await _dispatch(
        task_name, json_mode=True,
        prompt=prompt, system=system,
        temperature=temperature, timeout=timeout, max_tokens=max_tokens,
        schema=schema,
    )

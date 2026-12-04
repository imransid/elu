"""
EluInstnt — Ollama client
==========================
Thin async wrapper around Ollama's /api/generate endpoint, with three
important properties:

1.  **Availability is probed once per worker lifetime, cheaply**:
    a 1-second timeout health check against /api/tags. The result is
    cached for 60 seconds. If Ollama is down we don't waste a 30-second
    timeout on every single lead.

2.  **Graceful degradation**: callers can check `await is_available()`
    and skip to a deterministic template path if the LLM is not up.
    That way the pipeline still produces outputs on machines where
    Ollama has not been installed — we don't block the whole product
    on a local LLM being running.

3.  **Model preference + fallback**: callers can ask for a preferred
    model (e.g. ``qwen2.5:7b``) and a fallback (``llama3.2:3b``). If
    the preferred model isn't pulled on this machine we transparently
    downgrade and log a one-time "run `ollama pull …` for better
    results" hint so the user knows how to upgrade without any code
    changes.

Configured via env:
    OLLAMA_BASE_URL  (default http://localhost:11434)
    OLLAMA_MODEL     (default llama3.2:3b)
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Optional

import httpx

log = logging.getLogger("eluinstnt.ollama")

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

_HEALTH_CACHE_TTL = 60.0  # seconds
_health_cache: dict = {"ok": None, "checked_at": 0.0}

# Cache of the list of models /api/tags reports as pulled on this machine.
# TTL is long-ish because a user rarely `ollama pull`s more than once a
# session and we want to avoid a tags round-trip per email.
_TAGS_CACHE_TTL = 300.0  # 5 minutes
_tags_cache: dict = {"models": None, "checked_at": 0.0}

# Track which "please pull X" hints we've already emitted so a single
# pipeline run doesn't flood the log with the same suggestion.
_upgrade_hints_emitted: set[str] = set()


async def is_available(force: bool = False) -> bool:
    """Return True if an Ollama server is reachable. Result is cached."""
    now = time.monotonic()
    if (
        not force
        and _health_cache["ok"] is not None
        and now - _health_cache["checked_at"] < _HEALTH_CACHE_TTL
    ):
        return bool(_health_cache["ok"])

    ok = False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(1.5, connect=0.8)) as c:
            resp = await c.get(f"{OLLAMA_BASE_URL}/api/tags")
            ok = resp.status_code == 200
    except Exception:  # noqa: BLE001
        ok = False

    _health_cache["ok"] = ok
    _health_cache["checked_at"] = now
    return ok


async def list_models(force: bool = False) -> list[str]:
    """Return the list of model tags currently pulled on this machine.

    Values look like ``["qwen2.5:7b", "llama3.2:3b", ...]``. On failure
    (e.g. Ollama down) returns an empty list — callers treat that as
    "model not available" which fallbacks handle correctly.
    """
    now = time.monotonic()
    if (
        not force
        and _tags_cache["models"] is not None
        and now - _tags_cache["checked_at"] < _TAGS_CACHE_TTL
    ):
        return list(_tags_cache["models"])

    models: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(2.0, connect=0.8)) as c:
            resp = await c.get(f"{OLLAMA_BASE_URL}/api/tags")
            resp.raise_for_status()
            payload = resp.json()
        raw = payload.get("models") or []
        for entry in raw:
            # Ollama returns either {name: "qwen2.5:7b"} or {model: "..."}.
            name = (entry.get("name") or entry.get("model") or "").strip()
            if name:
                models.append(name)
    except Exception as e:  # noqa: BLE001
        log.debug("[ollama] list_models failed: %s", e)

    _tags_cache["models"] = models
    _tags_cache["checked_at"] = now
    return list(models)


def _emit_upgrade_hint(preferred: str) -> None:
    """Log a one-time 'for better results, run `ollama pull X`' hint."""
    if preferred in _upgrade_hints_emitted:
        return
    _upgrade_hints_emitted.add(preferred)
    log.warning(
        "[ollama] preferred model %r is not pulled locally — "
        "for dramatically better emails, run: `ollama pull %s`",
        preferred, preferred,
    )


async def resolve_model(
    preferred: Optional[str],
    fallback: Optional[str] = None,
) -> str:
    """Pick the best locally-available model, preferring `preferred`.

    Args:
        preferred: the upgrade target (e.g. ``qwen2.5:7b``). If it's
            already pulled, we use it.
        fallback: the safe default (e.g. ``llama3.2:3b``). If neither
            preferred nor fallback are pulled, we return whatever the
            caller passed (Ollama will error on the first call and the
            writer's template path takes over).

    Never raises — a network blip just returns the configured fallback.
    """
    pref = (preferred or "").strip()
    fb = (fallback or OLLAMA_MODEL).strip()

    if not pref:
        return fb

    try:
        pulled = await list_models()
    except Exception:  # noqa: BLE001
        return fb

    if pref in pulled:
        return pref
    _emit_upgrade_hint(pref)
    if fb in pulled or not pulled:
        return fb
    # Neither preferred nor fallback are pulled — pick any pulled model
    # so we still produce output instead of hard-failing.
    return pulled[0]


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    format_json: bool = False,
    temperature: float = 0.5,
    timeout: float = 60.0,
) -> Optional[str]:
    """
    Run a one-shot generation against Ollama. Returns the generated text
    (or None on any failure so the caller can fall back cleanly).

    When format_json=True we pass `format: "json"` to Ollama; this makes
    small local models much more consistent at emitting parseable JSON.
    """
    from workers import ai_core
    from workers.ai_core import AIError
    ai_core.reset_call_context()
    t0 = time.monotonic()
    use_model = model or OLLAMA_MODEL

    async def _fail(err: "AIError") -> None:
        ai_core.set_last_error(err)
        await ai_core.record_direct_call("ollama", use_model, t0, ok=False, error=err)

    if not await is_available():
        await _fail(AIError("provider_unavailable",
                            "Ollama isn't running on this computer. Install it from ollama.com and start it, "
                            "or pick another provider in Settings → AI modules.",
                            provider="ollama", model=use_model, local=True))
        return None

    body: dict = {
        "model": use_model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": temperature},
    }
    if system:
        body["system"] = system
    if format_json:
        body["format"] = "json"

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0)) as c:
            resp = await c.post(f"{OLLAMA_BASE_URL}/api/generate", json=body)
            resp.raise_for_status()
            data = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as e:
        # Only mark Ollama as fully unavailable on connection-level failures
        # (refused, DNS, timeout). An HTTP error from a live server (e.g. 404
        # model-not-found) does NOT mean the server is down — we just requested
        # a model name that isn't pulled yet.
        log.warning("[ollama] connection error: %s: %s", type(e).__name__, e)
        _health_cache["ok"] = False
        _health_cache["checked_at"] = time.monotonic()
        kind = "timeout" if isinstance(e, httpx.TimeoutException) else "provider_unavailable"
        await _fail(AIError(kind, "Ollama didn't respond." if kind == "timeout" else "Couldn't reach Ollama.",
                            provider="ollama", model=use_model, detail=type(e).__name__))
        return None
    except httpx.HTTPStatusError as e:
        log.warning(
            "[ollama] HTTP %d from /api/generate (model=%r): %s",
            e.response.status_code, body.get("model"), e,
        )
        code = e.response.status_code
        await _fail(AIError(
            "model_unavailable" if code == 404 else "server_error",
            f"Ollama doesn't have the model {use_model!r}. Run `ollama pull {use_model}`." if code == 404
            else f"Ollama returned HTTP {code}.",
            provider="ollama", model=use_model, status=code))
        return None
    except Exception as e:  # noqa: BLE001
        log.warning("[ollama] unexpected error in generate: %s: %s", type(e).__name__, e)
        await _fail(AIError("unknown", provider="ollama", model=use_model, detail=str(e)))
        return None

    text = (data.get("response") or "").strip() or None
    usage = {
        "input_tokens": int(data.get("prompt_eval_count") or 0),
        "output_tokens": int(data.get("eval_count") or 0),
        "cost_usd": 0.0, "cost_is_estimate": False, "billing": "local",
    }
    if text:
        ai_core.set_last_usage(usage)
        await ai_core.record_direct_call("ollama", use_model, t0, ok=True, usage=usage)
    else:
        await _fail(AIError("invalid_response", "Ollama returned an empty answer.", provider="ollama", model=use_model))
    return text


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    **kwargs,
) -> Optional[dict]:
    """Generate and parse as JSON. Returns None on any failure."""
    raw = await generate(prompt, system=system, format_json=True, **kwargs)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        # Some small models wrap JSON in prose. Try to find a JSON object.
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except Exception:  # noqa: BLE001
                return None
        return None

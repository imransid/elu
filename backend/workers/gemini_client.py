"""
EluInstnt — Gemini API client
==============================
Async wrapper around Google's Gemini (Generative Language) REST API. Mirrors
the ``generate()`` / ``generate_json()`` / ``is_available()`` surface of
``workers.claude_client`` and ``workers.ollama_client`` so ``llm_client.py`` can
route any task to Gemini transparently.

Why REST (httpx) instead of an SDK?
* ``httpx`` is already a dependency (used for Ollama). No new package to install,
  no SDK-version churn.
* The Gemini ``generateContent`` endpoint is a single POST — an SDK adds little.

Configuration
-------------
    GEMINI_API_KEY          Get one at https://aistudio.google.com/apikey
                            (the UI-set ``settings.gemini_api_key`` wins over this.)
    GEMINI_MONTHLY_CAP_USD  Optional soft cap (default $25). When this month's
                            spend exceeds the cap, ``is_available()`` returns
                            False so ``llm_client`` falls back to Ollama.

Public surface (matches claude_client)
--------------------------------------
``is_available() -> bool``
``resolve_api_key() -> str | None`` / ``has_api_key() -> bool``
``ping(model=None) -> (bool, str)``
``generate(prompt, *, system, model, temperature, max_tokens, timeout) -> str | None``
``generate_json(prompt, *, ...) -> dict | None``
``get_monthly_spend_usd() -> float`` / ``reset_monthly_spend() -> None``
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

log = logging.getLogger("eluinstnt.gemini_client")

_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_DEFAULT_MODEL = "gemini-2.5-flash"

# --------------------------------------------------------------------------- #
# Pricing — USD per million tokens (input, output). Approximate, standard tier.
# Unknown models fall back to Flash pricing rather than refusing to send.
# --------------------------------------------------------------------------- #
_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gemini-2.5-pro":   (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-1.5-pro":   (1.25, 5.00),
    "gemini-1.5-flash": (0.075, 0.30),
}
_DEFAULT_MONTHLY_CAP_USD = 25.0

_PLACEHOLDER_KEYS = {"your-key-here", "REPLACE_ME", "AIza-your-key-here"}
_API_KEY_SETTING = "gemini_api_key"


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = _PRICING_USD_PER_MTOK.get(model) or _PRICING_USD_PER_MTOK["gemini-2.5-flash"]
    in_rate, out_rate = rates
    return (input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate


# --------------------------------------------------------------------------- #
# In-process monthly spend tracker (persisted to settings, survives restarts).
# --------------------------------------------------------------------------- #
class _SpendTracker:
    def __init__(self) -> None:
        self._month_key: Optional[str] = None
        self._dollars: float = 0.0
        self._loaded = False
        self._lock = asyncio.Lock()

    @staticmethod
    def _current_month_key() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m")

    @staticmethod
    def _settings_key(month: str) -> str:
        return f"gemini_spend_{month}"

    async def _load_if_needed(self) -> None:
        if self._loaded and self._month_key == self._current_month_key():
            return
        from db.connection import fetch_one
        month = self._current_month_key()
        try:
            row = await fetch_one(
                "SELECT value FROM settings WHERE key = $1", self._settings_key(month)
            )
        except Exception as e:  # noqa: BLE001
            log.debug("[gemini] spend load failed: %s", e)
            row = None
        val = (row or {}).get("value") if row else None
        try:
            self._dollars = float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            self._dollars = 0.0
        self._month_key = month
        self._loaded = True

    async def add(self, dollars: float) -> None:
        if dollars <= 0:
            return
        async with self._lock:
            await self._load_if_needed()
            self._dollars += dollars
            from db.connection import execute
            try:
                await execute(
                    """
                    INSERT INTO settings (key, value) VALUES ($1, $2)
                    ON CONFLICT (key) DO UPDATE SET value = $2
                    """,
                    self._settings_key(self._month_key or self._current_month_key()),
                    self._dollars,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("[gemini] spend save failed: %s", e)

    async def get(self) -> float:
        async with self._lock:
            await self._load_if_needed()
            return self._dollars

    async def reset(self) -> None:
        async with self._lock:
            await self._load_if_needed()
            self._dollars = 0.0
            from db.connection import execute
            try:
                await execute(
                    "DELETE FROM settings WHERE key = $1",
                    self._settings_key(self._month_key or self._current_month_key()),
                )
            except Exception:  # noqa: BLE001
                pass


_spend = _SpendTracker()


# --------------------------------------------------------------------------- #
# Key + cap helpers
# --------------------------------------------------------------------------- #
def _clean_key(key: Optional[str]) -> Optional[str]:
    key = (key or "").strip()
    if not key or key in _PLACEHOLDER_KEYS:
        return None
    return key


def _env_key() -> Optional[str]:
    return _clean_key(os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""))


async def resolve_api_key() -> Optional[str]:
    """Effective key: UI-set ``settings.gemini_api_key`` wins, then env var."""
    try:
        from db.connection import fetch_one
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1", _API_KEY_SETTING
        )
    except Exception:  # noqa: BLE001
        row = None
    from security import decrypt_secret
    db_key = _clean_key(decrypt_secret((row or {}).get("value") if row else None))
    return db_key or _env_key()


async def has_api_key() -> bool:
    return await resolve_api_key() is not None


async def _monthly_cap_usd() -> float:
    try:
        from db.connection import fetch_one
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1", "gemini_monthly_cap_usd"
        )
    except Exception:  # noqa: BLE001
        row = None
    if row and row.get("value") is not None:
        try:
            return float(row["value"])
        except (TypeError, ValueError):
            pass
    raw = os.getenv("GEMINI_MONTHLY_CAP_USD", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return _DEFAULT_MONTHLY_CAP_USD


async def is_available() -> bool:
    """True if a key is set and this month's spend is under the cap."""
    if not await resolve_api_key():
        return False
    if await _spend.get() >= await _monthly_cap_usd():
        log.warning("[gemini] monthly cap reached — falling back to Ollama")
        return False
    return True


async def get_monthly_spend_usd() -> float:
    return await _spend.get()


async def reset_monthly_spend() -> None:
    await _spend.reset()


# --------------------------------------------------------------------------- #
# Connectivity check (zero generation cost — lists models)
# --------------------------------------------------------------------------- #
async def ping(model: Optional[str] = None) -> tuple[bool, str]:
    key = await resolve_api_key()
    if not key:
        return False, "No API key set."
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                f"{_API_BASE}/models", headers={"x-goog-api-key": key}
            )
        if r.status_code == 200:
            return True, "Connected."
        if r.status_code in (400, 401, 403):
            return False, f"Invalid API key ({r.status_code})."
        return False, f"Connection failed ({r.status_code})."
    except Exception as e:  # noqa: BLE001
        return False, f"Connection failed: {e}"


# --------------------------------------------------------------------------- #
# Generate
# --------------------------------------------------------------------------- #
async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: str = _DEFAULT_MODEL,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    format_json: bool = False,
    extra_parts: Optional[list[dict]] = None,
) -> Optional[str]:
    """Send one prompt to Gemini and return the text, or None on failure.

    ``extra_parts`` lets callers attach non-text content (e.g. an
    ``{"inline_data": {"mime_type": ..., "data": <base64>}}`` audio part) to
    the user turn. This is what powers multimodal calls like the pronunciation
    coach — Gemini can natively *hear* an audio clip, which Claude cannot.
    """
    key = await resolve_api_key()
    if not key:
        log.warning("[gemini] No API key (settings or GEMINI_API_KEY) — cannot call Gemini")
        return None
    if not await is_available():
        return None

    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
    }
    if format_json:
        gen_cfg["responseMimeType"] = "application/json"

    parts: list[dict] = [{"text": prompt}]
    if extra_parts:
        parts.extend(extra_parts)

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}

    url = f"{_API_BASE}/models/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}

    data: Optional[dict] = None
    last_error: Optional[Exception] = None
    for attempt in (1, 2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, headers=headers, json=body)
            if r.status_code == 429 and attempt == 1:
                log.warning("[gemini] 429 rate limit; retrying once after 2s")
                await asyncio.sleep(2)
                continue
            if r.status_code >= 500 and attempt == 1:
                await asyncio.sleep(1)
                continue
            if r.status_code != 200:
                log.error("[gemini] API error %s for model %s: %s",
                          r.status_code, model, r.text[:300])
                return None
            data = r.json()
            break
        except (httpx.ConnectError, httpx.ReadTimeout, asyncio.TimeoutError) as e:
            last_error = e
            if attempt == 1:
                await asyncio.sleep(1)
                continue
            break
        except Exception as e:  # noqa: BLE001
            log.error("[gemini] unexpected error: %s", e)
            return None
    if data is None:
        log.error("[gemini] all retries failed: %s", last_error)
        return None

    # Extract text from the first candidate's parts.
    try:
        candidates = data.get("candidates") or []
        if not candidates:
            fb = data.get("promptFeedback", {})
            log.warning("[gemini] no candidates (blocked? %s)", fb.get("blockReason"))
            return None
        parts = candidates[0].get("content", {}).get("parts", []) or []
        text = "".join(p.get("text", "") for p in parts).strip()
    except Exception as e:  # noqa: BLE001
        log.warning("[gemini] failed to extract text: %s", e)
        return None

    # Track spend from usageMetadata.
    try:
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount", 0) or 0)
        out_tok = int(usage.get("candidatesTokenCount", 0) or 0)
        cost = _estimate_cost_usd(model, in_tok, out_tok)
        await _spend.add(cost)
        log.info("[gemini] %s — in=%d out=%d cost=$%.4f total=$%.4f",
                 model, in_tok, out_tok, cost, await _spend.get())
    except Exception as e:  # noqa: BLE001
        log.debug("[gemini] spend tracking failed: %s", e)

    return text or None


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: str = _DEFAULT_MODEL,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    schema: Optional[dict] = None,
) -> Optional[dict]:
    """Generate and parse as JSON. Returns None on any failure.

    ``schema`` is accepted for interface parity with claude_client. Gemini's
    JSON mode (``responseMimeType=application/json``, set in ``generate``)
    already guarantees syntactically valid JSON; we keep to that rather than
    Gemini's ``responseSchema`` to avoid its stricter OpenAPI schema dialect.
    """
    raw = await generate(
        prompt, system=system, model=model, temperature=temperature,
        max_tokens=max_tokens, timeout=timeout, format_json=True,
    )
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.lstrip("`")
        if "\n" in raw:
            raw = raw.split("\n", 1)[1]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                pass
        log.warning("[gemini] response was not valid JSON: %s", raw[:200])
        return None


def _strip_json_fence(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.lstrip("`")
        if "\n" in raw:
            raw = raw.split("\n", 1)[1]
        if raw.endswith("```"):
            raw = raw[:-3]
    return raw.strip()


async def generate_json_with_audio(
    prompt: str,
    *,
    audio_b64: str,
    mime_type: str,
    system: Optional[str] = None,
    model: str = "gemini-2.5-flash",
    temperature: float = 0.4,
    max_tokens: int = 1200,
    timeout: float = 90.0,
) -> Optional[dict]:
    """Multimodal call: send a prompt + an audio clip, parse the reply as JSON.

    Used by the pronunciation coach. ``audio_b64`` is the raw base64 of the
    audio bytes (no data: URI prefix); ``mime_type`` must be one Gemini
    accepts (we send 16-bit PCM WAV → ``audio/wav``). Returns None on failure.
    """
    raw = await generate(
        prompt,
        system=system,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        format_json=True,
        extra_parts=[{"inline_data": {"mime_type": mime_type, "data": audio_b64}}],
    )
    if not raw:
        return None
    raw = _strip_json_fence(raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                pass
        log.warning("[gemini] audio response was not valid JSON: %s", raw[:200])
        return None

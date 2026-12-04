"""
EluInstnt — Gemini API client
==============================
Async wrapper around Google's Gemini (Generative Language) REST API. Mirrors
the ``generate()`` / ``generate_json()`` / ``is_available()`` surface of
``workers.claude_client`` and ``workers.ollama_client`` so ``llm_client.py`` can
route any task to Gemini transparently.

What this module guarantees
---------------------------
* **Real model IDs.** Models come from the live ``models.list`` endpoint
  (cached), never from display names. Google retires models for new users
  (``gemini-2.5-flash`` now answers 404 "no longer available to new users"),
  so nothing here hard-codes a model the account may not have.
* **Free tier first.** With ``gemini_billing_tier = "free"`` (the default) a
  model is only called if it has a quota row in ``gemini_quotas``; anything
  else might be paid-only, so it's never used automatically. Billing is never
  enabled from here.
* **Rate limiting.** Requests per minute / tokens per minute / requests per day
  are enforced locally per model from the configured quotas. Callers queue
  (FIFO) for a free slot up to ``max_wait`` seconds instead of hammering the
  API; the daily limit is counted from the ``ai_calls`` log and resets at
  midnight Pacific time, like Google's.
* **Classified errors.** Every failure is an ``ai_core.AIError`` with a kind
  (400/401/403/404/429/500/503/timeout/network/blocked/cut-off …) and a message
  that says what to do. ``generate()`` still returns ``None`` for the many
  existing callers; the router reads ``ai_core.last_error()`` for the reason.
* **Backoff.** 5xx / network / timeout / per-minute 429 are retried with
  exponential backoff + jitter; 400/401/403/404 and daily-quota 429 are not.

Settings keys
-------------
    gemini_api_key            encrypted key (security.encrypt_secret)
    gemini_billing_tier       "free" | "paid"
    gemini_quotas             {model_id: {rpm, tpm, rpd}}
    gemini_default_model      model id used when a module doesn't pick one
    gemini_models_cache       {fetched_at, models: [...]} from models.list
    gemini_audio_capability   {model_id: {ok, at, detail}} from "Test audio"
    gemini_last_ok_at         ISO time of the last successful request
    gemini_monthly_cap_usd    soft cap, only applies on the paid tier
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import math
import os
import random
import struct
import time
import wave
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from workers import ai_core
from workers.ai_core import AIError

log = logging.getLogger("eluinstnt.gemini_client")

_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
PREFERRED_MODEL = "gemini-3.5-flash-lite"

# Free-tier limits shown in the user's Google AI Studio (Dec 2026), keyed by
# the real model IDs from models.list. Editable in Settings; these are only the
# starting values. gemini-decision-1 only supports createDecision (not text
# generation), so it's listed for completeness but never offered for modules.
DEFAULT_FREE_QUOTAS: dict[str, dict[str, int]] = {
    "gemini-3.5-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500},
    "gemini-3.6-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-3.8-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-4-hydrogen": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-decision-1": {"rpm": 200, "tpm": 50_000, "rpd": 10_000},
}

# Paid-tier list prices, USD per million tokens (input, output). Only used on
# the paid tier, and always shown as an estimate. Models not listed get no
# cost estimate rather than a made-up one.
_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
}
_DEFAULT_MONTHLY_CAP_USD = 25.0

_PLACEHOLDER_KEYS = {"your-key-here", "REPLACE_ME", "AIza-your-key-here"}
_API_KEY_SETTING = "gemini_api_key"

# Model-name fragments that are not general text/audio generation models.
_NON_TEXT_FRAGMENTS = (
    "tts", "image", "banana", "lyria", "robotics", "computer-use", "antigravity",
    "deep-research", "embedding", "aqa", "live", "native-audio", "transcribe",
    "decision", "genie", "customtools",
)

# Audio input: 32 tokens per second (Gemini docs) — used for TPM estimates.
_AUDIO_TOKENS_PER_SEC = 32
_SUPPORTED_AUDIO_MIME = {
    "audio/wav", "audio/x-wav", "audio/wave", "audio/mp3", "audio/mpeg",
    "audio/aiff", "audio/x-aiff", "audio/aac", "audio/ogg", "audio/flac", "audio/x-flac",
}

_MODELS_TTL_SEC = 6 * 3600


# --------------------------------------------------------------------------- #
# Settings (short cache so a burst of calls doesn't re-read the DB each time)
# --------------------------------------------------------------------------- #
_settings_cache: dict[str, tuple[float, Any]] = {}
_SETTINGS_TTL = 15.0


async def _setting(key: str, default: Any = None) -> Any:
    now = time.monotonic()
    hit = _settings_cache.get(key)
    if hit and now - hit[0] < _SETTINGS_TTL:
        return hit[1] if hit[1] is not None else default
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
        val = row.get("value") if row else None
    except Exception:  # noqa: BLE001 — DB not ready
        val = None
    _settings_cache[key] = (now, val)
    return val if val is not None else default


async def _save_setting(key: str, value: Any) -> None:
    from db.connection import execute
    await execute(
        "INSERT INTO settings (key, value) VALUES ($1, $2) "
        "ON CONFLICT (key) DO UPDATE SET value = $2",
        key, value,
    )
    _settings_cache.pop(key, None)


def invalidate_settings_cache() -> None:
    _settings_cache.clear()


async def billing_tier() -> str:
    tier = str(await _setting("gemini_billing_tier", "free") or "free").lower()
    return "paid" if tier == "paid" else "free"


async def quotas() -> dict[str, dict[str, int]]:
    raw = await _setting("gemini_quotas")
    if not isinstance(raw, dict):
        return {k: dict(v) for k, v in DEFAULT_FREE_QUOTAS.items()}
    out: dict[str, dict[str, int]] = {}
    for model, q in raw.items():
        if not isinstance(q, dict):
            continue
        try:
            out[str(model)] = {
                "rpm": max(0, int(q.get("rpm") or 0)),
                "tpm": max(0, int(q.get("tpm") or 0)),
                "rpd": max(0, int(q.get("rpd") or 0)),
            }
        except (TypeError, ValueError):
            continue
    return out


# --------------------------------------------------------------------------- #
# Spend (paid tier only; free-tier calls cost $0)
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


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> Optional[float]:
    rates = _PRICING_USD_PER_MTOK.get(model)
    if not rates:
        return None
    in_rate, out_rate = rates
    return (input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate


# --------------------------------------------------------------------------- #
# Key helpers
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


async def key_source() -> Optional[str]:
    """'settings', 'env' or None — shown in Settings so an env key is explained."""
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _API_KEY_SETTING)
    except Exception:  # noqa: BLE001
        row = None
    from security import decrypt_secret
    if _clean_key(decrypt_secret((row or {}).get("value") if row else None)):
        return "settings"
    return "env" if _env_key() else None


async def _monthly_cap_usd() -> float:
    val = await _setting("gemini_monthly_cap_usd")
    if val is not None:
        try:
            return float(val)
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
    """True if a key is set, Gemini isn't paused, and (paid tier) under the cap."""
    if not await resolve_api_key():
        return False
    if ai_core.check_circuit("gemini"):
        return False
    if await billing_tier() == "paid" and await _spend.get() >= await _monthly_cap_usd():
        log.warning("[gemini] monthly cap reached")
        return False
    return True


async def get_monthly_spend_usd() -> float:
    return await _spend.get()


async def reset_monthly_spend() -> None:
    await _spend.reset()


# --------------------------------------------------------------------------- #
# Model discovery
# --------------------------------------------------------------------------- #
def _classify(m: dict, audio_caps: dict) -> dict:
    mid = str(m.get("name", "")).removeprefix("models/")
    methods = m.get("supportedGenerationMethods") or []
    text_ok = "generateContent" in methods and not any(f in mid for f in _NON_TEXT_FRAGMENTS)
    cap = audio_caps.get(mid) or {}
    if not text_ok or mid.startswith("gemma"):
        audio = "no"
    elif "ok" in cap:
        audio = "verified" if cap.get("ok") else "failed"
    else:
        audio = "untested"
    return {
        "id": mid,
        "display_name": m.get("displayName") or mid,
        "description": (m.get("description") or "")[:160],
        "input_limit": m.get("inputTokenLimit"),
        "output_limit": m.get("outputTokenLimit"),
        "thinking": bool(m.get("thinking")),
        "methods": methods,
        "text": text_ok,
        "audio": audio,
    }


async def list_models(force: bool = False) -> dict:
    """Models this key can use, from Google's models.list (cached 6h).

    Returns {"fetched_at": iso, "models": [...], "stale": bool}. Raises AIError
    on a forced refresh that fails; a non-forced read falls back to the cache.
    """
    cache = await _setting("gemini_models_cache")
    audio_caps = await _setting("gemini_audio_capability", {}) or {}
    fresh_enough = False
    if isinstance(cache, dict) and cache.get("fetched_at"):
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(cache["fetched_at"])).total_seconds()
            fresh_enough = age < _MODELS_TTL_SEC
        except (TypeError, ValueError):
            fresh_enough = False
    if not force and fresh_enough:
        return _decorate_models(cache, audio_caps, stale=False)

    key = await resolve_api_key()
    if not key:
        if isinstance(cache, dict) and cache.get("models"):
            return _decorate_models(cache, audio_caps, stale=True)
        raise AIError("missing_key", "Add a Google Gemini API key first.", provider="gemini")

    raw_models: list[dict] = []
    token: Optional[str] = None
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            for _ in range(10):
                params: dict[str, Any] = {"pageSize": 1000}
                if token:
                    params["pageToken"] = token
                r = await client.get(f"{_API_BASE}/models", headers={"x-goog-api-key": key}, params=params)
                if r.status_code != 200:
                    raise _error_from_response(r, model="")
                data = r.json()
                raw_models.extend(data.get("models") or [])
                token = data.get("nextPageToken")
                if not token:
                    break
    except AIError:
        if not force and isinstance(cache, dict) and cache.get("models"):
            return _decorate_models(cache, audio_caps, stale=True)
        raise
    except (httpx.TimeoutException, httpx.TransportError) as e:
        if not force and isinstance(cache, dict) and cache.get("models"):
            return _decorate_models(cache, audio_caps, stale=True)
        raise AIError("network", provider="gemini", detail=type(e).__name__) from e

    stored = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "models": [
            {k: m.get(k) for k in ("name", "displayName", "description", "inputTokenLimit",
                                   "outputTokenLimit", "thinking", "supportedGenerationMethods")}
            for m in raw_models
        ],
    }
    await _save_setting("gemini_models_cache", stored)
    return _decorate_models(stored, audio_caps, stale=False)


def _decorate_models(cache: dict, audio_caps: dict, *, stale: bool) -> dict:
    models = [_classify(m, audio_caps) for m in (cache.get("models") or [])]
    return {"fetched_at": cache.get("fetched_at"), "stale": stale, "models": models}


async def known_model_ids() -> Optional[set[str]]:
    """IDs from the cached list (no network); None if never fetched."""
    cache = await _setting("gemini_models_cache")
    if not isinstance(cache, dict) or not cache.get("models"):
        return None
    return {str(m.get("name", "")).removeprefix("models/") for m in cache["models"]}


async def resolve_default_model() -> str:
    """The configured default, else 3.5 Flash Lite, else the first free-tier
    text model the key actually has."""
    chosen = await _setting("gemini_default_model")
    if isinstance(chosen, str) and chosen.strip():
        return chosen.strip()
    ids = await known_model_ids()
    if ids is None or PREFERRED_MODEL in ids:
        return PREFERRED_MODEL
    q = await quotas()
    for mid in q:
        if mid in ids and not any(f in mid for f in _NON_TEXT_FRAGMENTS):
            return mid
    return PREFERRED_MODEL


async def model_allowed(model: str) -> Optional[AIError]:
    """On the free tier only models with a quota row are used automatically —
    anything else may be paid-only. Also rejects known non-text models."""
    if any(f in model for f in _NON_TEXT_FRAGMENTS):
        return AIError(
            "unsupported_capability",
            f"{model} can't generate text, so it can't be used here. Pick a text model.",
            provider="gemini", model=model, local=True,
        )
    if await billing_tier() == "free" and model not in await quotas():
        return AIError(
            "not_configured",
            f"{model} isn't in your free-tier quota list, so it won't be used automatically "
            "(it may be paid-only). Add its limits under Settings → Google Gemini → "
            "Free-tier quotas, or pick another model.",
            provider="gemini", model=model, local=True,
        )
    return None


# --------------------------------------------------------------------------- #
# Rate limiter (per model, FIFO queue)
# --------------------------------------------------------------------------- #
def _seconds_to_pacific_midnight() -> float:
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
    except Exception:  # noqa: BLE001 — tzdata missing
        now = datetime.now(timezone(timedelta(hours=-8)))
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60.0, (tomorrow - now).total_seconds())


def _fmt_wait(seconds: float) -> str:
    seconds = int(max(1, seconds))
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    h, m = divmod(round(seconds / 60), 60)
    return f"{h}h {m}m" if m else f"{h}h"


class _ModelLimiter:
    def __init__(self, model: str) -> None:
        self.model = model
        self.requests: deque[float] = deque()
        self.tokens: deque[tuple[float, int]] = deque()
        self.lock = asyncio.Lock()
        self.day_key: Optional[str] = None
        self.day_count = 0

    async def _load_day_count(self) -> None:
        try:
            from zoneinfo import ZoneInfo
            day = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            day = datetime.now(timezone(timedelta(hours=-8))).strftime("%Y-%m-%d")
        if self.day_key == day:
            return
        count = 0
        try:
            from db.connection import fetch_one
            row = await fetch_one(
                """
                SELECT COUNT(*)::int AS n FROM ai_calls
                WHERE provider = 'gemini' AND model = $1
                  AND COALESCE(status, CASE WHEN success THEN 'ok' ELSE 'error' END) IN ('ok', 'error')
                  AND COALESCE(error_kind, '') NOT IN
                      ('rate_limited', 'quota_exhausted', 'not_configured', 'missing_key',
                       'invalid_audio', 'unsupported_capability', 'network')
                  AND created_at >= (date_trunc('day', NOW() AT TIME ZONE 'America/Los_Angeles')
                                     AT TIME ZONE 'America/Los_Angeles')
                """,
                self.model,
            )
            count = int((row or {}).get("n") or 0)
        except Exception as e:  # noqa: BLE001
            log.debug("[gemini] day count load failed: %s", e)
        self.day_key = day
        self.day_count = count

    def _prune(self, now: float) -> None:
        while self.requests and now - self.requests[0] >= 60:
            self.requests.popleft()
        while self.tokens and now - self.tokens[0][0] >= 60:
            self.tokens.popleft()

    async def acquire(self, q: Optional[dict], est_tokens: int, max_wait: float) -> None:
        if not q:
            return  # paid tier with no configured limits
        rpm, tpm, rpd = q.get("rpm") or 0, q.get("tpm") or 0, q.get("rpd") or 0
        deadline = time.monotonic() + max_wait
        try:
            await asyncio.wait_for(self.lock.acquire(), timeout=max(0.1, max_wait))
        except asyncio.TimeoutError:
            raise AIError(
                "rate_limited",
                f"Too many {self.model} requests are queued. Try again in a moment.",
                provider="gemini", model=self.model, retry_after=max_wait, local=True,
            ) from None
        try:
            while True:
                await self._load_day_count()
                if rpd and self.day_count >= rpd:
                    wait = _seconds_to_pacific_midnight()
                    raise AIError(
                        "quota_exhausted",
                        f"Today's free quota for {self.model} is used up ({self.day_count}/{rpd} requests). "
                        f"It resets at midnight Pacific time, in about {_fmt_wait(wait)}. "
                        "Pick another model in Settings to keep going.",
                        provider="gemini", model=self.model, retry_after=wait, local=True,
                    )
                now = time.monotonic()
                self._prune(now)
                wait = 0.0
                if rpm and len(self.requests) >= rpm:
                    wait = max(wait, self.requests[0] + 60 - now)
                if tpm:
                    used = sum(t for _, t in self.tokens)
                    if used + est_tokens > tpm and self.tokens:
                        # Wait until enough old tokens fall out of the window.
                        need = used + est_tokens - tpm
                        freed = 0
                        for ts, t in self.tokens:
                            freed += t
                            if freed >= need:
                                wait = max(wait, ts + 60 - now)
                                break
                if wait <= 0:
                    self.requests.append(now)
                    self.tokens.append((now, est_tokens))
                    self.day_count += 1
                    return
                if now + wait > deadline:
                    raise AIError(
                        "rate_limited",
                        f"Free-tier limit for {self.model} reached ({rpm} requests/min). "
                        f"Try again in {_fmt_wait(wait)}.",
                        provider="gemini", model=self.model, retry_after=wait, local=True,
                    )
                log.info("[gemini] %s at its per-minute limit — queued %.1fs", self.model, wait)
                await asyncio.sleep(wait + 0.05)
        finally:
            self.lock.release()

    def settle_tokens(self, est: int, actual: int) -> None:
        if actual > est:
            self.tokens.append((time.monotonic(), actual - est))

    def refund(self) -> None:
        """A request the API rejected before using quota (e.g. network error)."""
        if self.requests:
            self.requests.pop()
        if self.day_count:
            self.day_count -= 1


_limiters: dict[str, _ModelLimiter] = {}


def _limiter(model: str) -> _ModelLimiter:
    lim = _limiters.get(model)
    if lim is None:
        lim = _limiters[model] = _ModelLimiter(model)
    return lim


async def quota_status() -> list[dict]:
    """Per-model usage vs configured limits (for the dashboard)."""
    out = []
    for model, q in (await quotas()).items():
        lim = _limiter(model)
        await lim._load_day_count()
        lim._prune(time.monotonic())
        out.append({
            "model": model,
            "rpm": q.get("rpm"), "tpm": q.get("tpm"), "rpd": q.get("rpd"),
            "used_today": lim.day_count,
            "remaining_today": max(0, (q.get("rpd") or 0) - lim.day_count) if q.get("rpd") else None,
            "used_last_minute": len(lim.requests),
            "resets_in_sec": round(_seconds_to_pacific_midnight()),
        })
    return out


# --------------------------------------------------------------------------- #
# Error mapping
# --------------------------------------------------------------------------- #
def _google_error(r: httpx.Response) -> tuple[str, str, list]:
    try:
        err = (r.json() or {}).get("error") or {}
    except Exception:  # noqa: BLE001
        return "", ai_core.sanitize(r.text, 300), []
    return err.get("status") or "", err.get("message") or "", err.get("details") or []


def _retry_delay(details: list) -> Optional[float]:
    for d in details:
        if "RetryInfo" in str(d.get("@type", "")):
            raw = str(d.get("retryDelay") or "").rstrip("s")
            try:
                return float(raw)
            except ValueError:
                return None
    return None


def _quota_violations(details: list) -> list[dict]:
    out = []
    for d in details:
        if "QuotaFailure" in str(d.get("@type", "")):
            out.extend(v for v in (d.get("violations") or []) if isinstance(v, dict))
    return out


def _error_from_response(r: httpx.Response, *, model: str) -> AIError:
    status_txt, message, details = _google_error(r)
    msg_low = message.lower()
    code = r.status_code
    detail = f"{status_txt} {message}".strip()
    kw = dict(provider="gemini", model=model, status=code, detail=detail)

    if code == 400:
        if "api key not valid" in msg_low or "api_key_invalid" in msg_low:
            return AIError("auth_failed", "Google rejected the Gemini API key. Check it in Settings → Google Gemini.", **kw)
        if "location is not supported" in msg_low:
            return AIError("permission_denied", "Gemini isn't available in your region for this key.", **kw)
        if any(w in msg_low for w in ("audio", "mime type", "inline_data", "unsupported file")):
            return AIError("invalid_audio", f"Gemini couldn't read the audio: {ai_core.sanitize(message, 160)}", **kw)
        if "not supported" in msg_low and model:
            return AIError("unsupported_capability", f"{model} doesn't support this request: {ai_core.sanitize(message, 160)}", **kw)
        return AIError("invalid_request", f"Gemini rejected the request: {ai_core.sanitize(message, 200)}", **kw)
    if code == 401:
        return AIError("auth_failed", "Google rejected the Gemini API key. Check it in Settings → Google Gemini.", **kw)
    if code == 403:
        return AIError(
            "permission_denied",
            "This Gemini key isn't allowed to do that (the API may be disabled for the key's project, "
            "or the key is restricted). " + ai_core.sanitize(message, 160),
            **kw,
        )
    if code == 404:
        hint = ""
        if "models/" in message:
            hint = " Google says: " + ai_core.sanitize(message, 220)
        return AIError(
            "model_unavailable",
            f"The model {model or '(unknown)'} isn't available to this key.{hint} "
            "Choose another model in Settings → AI modules.",
            **kw,
        )
    if code == 429:
        violations = _quota_violations(details)
        qids = " ".join(f"{v.get('quotaId', '')} {v.get('quotaMetric', '')}" for v in violations).lower()
        delay = _retry_delay(details)
        zero_quota = "limit: 0" in msg_low or any(str(v.get("quotaValue", "")).strip() == "0" for v in violations)
        if zero_quota:
            return AIError(
                "billing_required",
                f"{model} has no free-tier quota on this key (it may need billing). Pick a free-tier model.",
                **kw,
            )
        if "perday" in qids or "per day" in msg_low or "requestsperday" in qids:
            return AIError(
                "quota_exhausted",
                f"Google says today's quota for {model} is used up. It resets at midnight Pacific time. "
                "Pick another model in Settings to keep going.",
                retry_after=_seconds_to_pacific_midnight(), **kw,
            )
        return AIError(
            "rate_limited",
            f"Google's rate limit for {model} was hit. Try again in {_fmt_wait(delay or 30)}.",
            retry_after=delay or 30, **kw,
        )
    if code == 500:
        return AIError("server_error", "Gemini had an internal error. Try again shortly.", **kw)
    if code in (502, 503, 504):
        return AIError("provider_unavailable", "Gemini is temporarily overloaded or unavailable. Try again shortly.", **kw)
    return AIError("unknown", f"Gemini returned HTTP {code}.", **kw)


# --------------------------------------------------------------------------- #
# Core request
# --------------------------------------------------------------------------- #
_inflight: dict[str, asyncio.Future] = {}


def _estimate_input_tokens(body: dict) -> int:
    chars = 0
    audio_sec = 0.0
    for c in body.get("contents") or []:
        for p in c.get("parts") or []:
            if "text" in p:
                chars += len(p["text"])
            inline = p.get("inline_data") or p.get("inlineData")
            if inline:
                # base64 → bytes; 16 kHz mono 16-bit PCM ≈ 32 kB/s.
                audio_sec += (len(inline.get("data", "")) * 3 / 4) / 32000
    for p in (body.get("systemInstruction") or {}).get("parts") or []:
        chars += len(p.get("text", ""))
    return int(chars / 4 + audio_sec * _AUDIO_TOKENS_PER_SEC) + 16


async def _request(model: str, body: dict, *, timeout: float, max_wait: float) -> dict:
    """One generateContent call with limits, retries and classified errors.
    Identical concurrent requests share one API call (no duplicate spend)."""
    sig = hashlib.sha256((model + json.dumps(body, sort_keys=True)).encode()).hexdigest()
    pending = _inflight.get(sig)
    if pending is not None:
        return await asyncio.shield(pending)
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[sig] = fut
    try:
        result = await _request_uncached(model, body, timeout=timeout, max_wait=max_wait)
        fut.set_result(result)
        return result
    except BaseException as e:
        fut.set_exception(e)
        # Mark retrieved so an unawaited future doesn't warn.
        fut.exception()
        raise
    finally:
        _inflight.pop(sig, None)


async def _request_uncached(model: str, body: dict, *, timeout: float, max_wait: float) -> dict:
    key = await resolve_api_key()
    if not key:
        raise AIError("missing_key", "Add a Google Gemini API key in Settings → Google Gemini.",
                      provider="gemini", model=model, local=True)
    paused = ai_core.check_circuit("gemini", model)
    if paused:
        raise paused
    blocked = await model_allowed(model)
    if blocked:
        raise blocked
    tier = await billing_tier()
    if tier == "paid" and await _spend.get() >= await _monthly_cap_usd():
        raise AIError("quota_exhausted", "Your Gemini monthly budget cap is reached (Settings → Google Gemini).",
                      provider="gemini", model=model, local=True)

    q = (await quotas()).get(model)
    lim = _limiter(model)
    est = _estimate_input_tokens(body)
    url = f"{_API_BASE}/models/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}

    attempts = 4
    # Retries never stretch a call past ~1.5x its timeout in total.
    deadline = time.monotonic() + timeout * 1.5
    last: Optional[AIError] = None
    for attempt in range(1, attempts + 1):
        if attempt > 1 and time.monotonic() >= deadline:
            break
        await lim.acquire(q, est, max_wait)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
                r = await client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as e:
            last = AIError("timeout", f"Gemini didn't answer within {int(timeout)}s.", provider="gemini",
                           model=model, detail=type(e).__name__)
        except httpx.TransportError as e:
            lim.refund()
            last = AIError("network", provider="gemini", model=model, detail=type(e).__name__)
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError:
                    raise AIError("invalid_response", "Gemini sent a response that wasn't JSON.",
                                  provider="gemini", model=model) from None
            last = _error_from_response(r, model=model)
            if last.kind in ("server_error", "provider_unavailable"):
                lim.refund()  # the request didn't do any work
            if last.kind in ("auth_failed", "permission_denied", "invalid_request", "invalid_audio",
                             "model_unavailable", "quota_exhausted", "billing_required",
                             "unsupported_capability"):
                raise last
            if last.kind == "rate_limited":
                delay = last.retry_after or 30
                if attempt < attempts and delay <= max_wait:
                    log.warning("[gemini] 429 for %s — waiting %.0fs (attempt %d)", model, delay, attempt)
                    await asyncio.sleep(delay + random.uniform(0, 0.5))
                    continue
                raise last
        # 5xx / timeout / network → exponential backoff with jitter.
        if attempt < attempts and last and last.kind in ("server_error", "provider_unavailable", "timeout", "network"):
            backoff = min(16.0, 2 ** (attempt - 1)) + random.uniform(0, 0.5)
            if last.kind == "timeout" and attempt >= 2:
                break  # don't stack long timeouts
            if time.monotonic() + backoff >= deadline:
                break
            log.warning("[gemini] %s for %s — retrying in %.1fs (attempt %d)", last.kind, model, backoff, attempt)
            await asyncio.sleep(backoff)
            continue
        break
    raise last or AIError("unknown", provider="gemini", model=model)


def _extract(data: dict, model: str) -> tuple[str, dict, str]:
    """(text, usage, finish_reason) from a generateContent response."""
    candidates = data.get("candidates") or []
    if not candidates:
        reason = (data.get("promptFeedback") or {}).get("blockReason")
        raise AIError(
            "invalid_request",
            f"Gemini refused the request ({reason or 'no answer returned'}).",
            provider="gemini", model=model, detail=str(reason or ""),
        )
    cand = candidates[0]
    finish = str(cand.get("finishReason") or "")
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    um = data.get("usageMetadata") or {}
    usage = {
        "input_tokens": int(um.get("promptTokenCount") or 0),
        "output_tokens": int(um.get("candidatesTokenCount") or 0),
        "thinking_tokens": int(um.get("thoughtsTokenCount") or 0),
        "cached_input_tokens": int(um.get("cachedContentTokenCount") or 0),
    }
    if finish in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
        raise AIError("invalid_response", f"Gemini blocked its answer ({finish}).",
                      provider="gemini", model=model, detail=finish)
    if not text:
        if finish == "MAX_TOKENS":
            raise AIError("invalid_response", "Gemini's answer was cut off before any text (token limit).",
                          provider="gemini", model=model, detail=finish)
        raise AIError("invalid_response", "Gemini returned an empty answer.", provider="gemini",
                      model=model, detail=finish)
    return text, usage, finish


async def _usage_with_cost(model: str, usage: dict) -> dict:
    tier = await billing_tier()
    out = dict(usage)
    out["billing"] = ai_core.billing_for("gemini", tier)
    if tier == "paid":
        cost = _estimate_cost_usd(model, usage["input_tokens"], usage["output_tokens"] + usage["thinking_tokens"])
        out["cost_usd"] = cost or 0.0
        out["cost_is_estimate"] = True
        if cost:
            await _spend.add(cost)
    else:
        out["cost_usd"] = 0.0
        out["cost_is_estimate"] = False
    return out


async def call(
    prompt: str,
    *,
    model: Optional[str] = None,
    system: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    json_mode: bool = False,
    response_schema: Optional[dict] = None,
    extra_parts: Optional[list[dict]] = None,
    max_wait: float = 90.0,
    thinking_budget: Optional[int] = None,
) -> dict:
    """Strict call: returns {"text", "usage", "model", "finish_reason"} or
    raises AIError. Logs the call (unless the router is logging it).

    ``thinking_budget`` turns on the model's reasoning step (thinking tokens)
    for tasks that need judgment; models that reject it are retried without."""
    model = (model or "").strip() or await resolve_default_model()
    started = time.monotonic()
    gen_cfg: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
    if thinking_budget is not None:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
        if response_schema:
            gen_cfg["responseSchema"] = response_schema
    parts: list[dict] = [{"text": prompt}]
    if extra_parts:
        parts.extend(extra_parts)
    body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}], "generationConfig": gen_cfg}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}

    try:
        try:
            data = await _request(model, body, timeout=timeout, max_wait=max_wait)
        except AIError as e:
            if "thinkingConfig" in gen_cfg and e.kind in ("invalid_request", "unsupported_capability") \
                    and "think" in (e.detail + e.message).lower():
                gen_cfg.pop("thinkingConfig", None)
                log.info("[gemini] %s doesn't accept a thinking budget — retrying without it", model)
                data = await _request(model, body, timeout=timeout, max_wait=max_wait)
            else:
                raise
        text, usage, finish = _extract(data, model)
    except AIError as e:
        e.provider = e.provider or "gemini"
        e.model = e.model or model
        ai_core.maybe_open_circuit("gemini", model, e)
        ai_core.set_last_error(e)
        log.warning("[gemini] %s", e.log_line())
        await ai_core.record_direct_call("gemini", model, started, ok=False, error=e)
        raise
    lim = _limiter(model)
    lim.settle_tokens(_estimate_input_tokens(body), usage["input_tokens"])
    full = await _usage_with_cost(model, usage)
    ai_core.set_last_usage(full)
    ai_core.set_last_error(None)
    await _mark_ok()
    log.info("[gemini] %s ok — in=%d out=%d thinking=%d", model, usage["input_tokens"],
             usage["output_tokens"], usage["thinking_tokens"])
    await ai_core.record_direct_call("gemini", model, started, ok=True, usage=full)
    return {"text": text, "usage": full, "model": model, "finish_reason": finish}


_last_ok_written = 0.0


async def _mark_ok(force: bool = False) -> None:
    """Remember the last successful request (written at most once a minute)."""
    global _last_ok_written
    now = time.monotonic()
    if not force and now - _last_ok_written < 60:
        return
    _last_ok_written = now
    try:
        await _save_setting("gemini_last_ok_at", datetime.now(timezone.utc).isoformat())
    except Exception as e:  # noqa: BLE001
        log.debug("[gemini] last-ok save failed: %s", e)


def parse_json_text(raw: str, model: str = "") -> dict:
    """Parse a JSON object out of model text; AIError(invalid_response) if not."""
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.lstrip("`")
        if "\n" in s:
            s = s.split("\n", 1)[1]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        obj = None
        if start != -1 and end > start:
            try:
                obj = json.loads(s[start:end + 1])
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        raise AIError("invalid_response", "Gemini's answer wasn't the JSON we asked for.",
                      provider="gemini", model=model, detail=ai_core.sanitize(s, 120))
    return obj


# --------------------------------------------------------------------------- #
# Compatibility surface (returns None on failure; reason in ai_core.last_error)
# --------------------------------------------------------------------------- #
async def ping(model: Optional[str] = None) -> tuple[bool, str]:
    """Connectivity check that costs no generation quota (lists models)."""
    try:
        data = await list_models(force=True)
    except AIError as e:
        return False, e.message
    n = sum(1 for m in data["models"] if m["text"])
    await _mark_ok(force=True)
    ai_core.close_circuits("gemini")
    return True, f"Connected — {n} text models available to this key."


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    format_json: bool = False,
    extra_parts: Optional[list[dict]] = None,
) -> Optional[str]:
    """Send one prompt to Gemini and return the text, or None on failure."""
    ai_core.reset_call_context()
    try:
        out = await call(
            prompt, model=model, system=system, temperature=temperature,
            max_tokens=max_tokens, timeout=timeout, json_mode=format_json,
            extra_parts=extra_parts,
        )
    except AIError:
        return None
    return out["text"]


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    schema: Optional[dict] = None,  # noqa: ARG001 — parity with claude_client
) -> Optional[dict]:
    """Generate and parse JSON. None on failure (reason in ai_core.last_error)."""
    raw = await generate(
        prompt, system=system, model=model, temperature=temperature,
        max_tokens=max_tokens, timeout=timeout, format_json=True,
    )
    if raw is None:
        return None
    try:
        return parse_json_text(raw, model or "")
    except AIError as e:
        ai_core.set_last_error(e)
        log.warning("[gemini] %s", e.log_line())
        return None


async def generate_json_with_audio(
    prompt: str,
    *,
    audio_b64: str,
    mime_type: str,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.4,
    max_tokens: int = 2048,
    timeout: float = 90.0,
    response_schema: Optional[dict] = None,
    max_wait: float = 20.0,
    thinking_budget: Optional[int] = None,
) -> dict:
    """Prompt + audio clip → parsed JSON. Raises AIError (the pronunciation
    coach shows the reason to the user)."""
    mime = (mime_type or "").split(";")[0].strip().lower()
    if mime not in _SUPPORTED_AUDIO_MIME:
        raise AIError("invalid_audio", f"Gemini can't read {mime or 'that'} audio. Use WAV, MP3, OGG, AAC, AIFF or FLAC.",
                      provider="gemini", model=model or "", local=True)
    out = await call(
        prompt, model=model, system=system, temperature=temperature, max_tokens=max_tokens,
        timeout=timeout, json_mode=True, response_schema=response_schema,
        extra_parts=[{"inline_data": {"mime_type": mime, "data": audio_b64}}],
        max_wait=max_wait, thinking_budget=thinking_budget,
    )
    try:
        return parse_json_text(out["text"], out["model"])
    except AIError as e:
        ai_core.set_last_error(e)
        raise


# --------------------------------------------------------------------------- #
# "Test audio analysis" — proves a model can actually hear audio
# --------------------------------------------------------------------------- #
def make_test_wav(seconds: float = 1.0, freq: float = 440.0, rate: int = 16000) -> bytes:
    """A short sine tone as 16-bit mono WAV (generated, nothing recorded)."""
    n = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(9000 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n)
        )
        w.writeframes(frames)
    return buf.getvalue()


async def test_audio(model: Optional[str] = None) -> dict:
    """Send a generated 1-second tone and check the model returns valid JSON
    about it. Saves the result so the model picker can show 'audio verified'.
    Uses one request of the model's quota."""
    model = (model or "").strip() or await resolve_default_model()
    clip = base64.b64encode(make_test_wav()).decode()
    started = time.monotonic()
    try:
        obj = await generate_json_with_audio(
            'Listen to the attached clip and answer ONLY with JSON: {"heard": true|false, '
            '"kind": "speech" | "tone" | "music" | "noise" | "silence"}',
            audio_b64=clip, mime_type="audio/wav", model=model, temperature=0,
            max_tokens=512, timeout=60, max_wait=10,
        )
        ok = isinstance(obj, dict) and "kind" in obj
        detail = f"Model heard: {obj.get('kind')}" if ok else "Unexpected answer shape."
        err = None
    except AIError as e:
        ok, detail, err = False, e.message, e
    caps = dict(await _setting("gemini_audio_capability", {}) or {})
    if err is None or err.kind in ("invalid_audio", "unsupported_capability", "invalid_request"):
        caps[model] = {"ok": ok, "at": datetime.now(timezone.utc).isoformat(), "detail": detail[:200]}
        await _save_setting("gemini_audio_capability", caps)
    return {
        "ok": ok, "model": model, "detail": detail,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "error": err.to_dict() if err else None,
    }

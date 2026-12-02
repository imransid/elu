"""
EluInstnt — Claude API client
==============================
Thin async wrapper around the Anthropic Messages API. Mirrors the
``generate()`` / ``generate_json()`` interface of ``workers.ollama_client``
so ``llm_client.py`` can swap them transparently per-task.

Why a separate file from ``ollama_client``?
* Different SDK (``anthropic`` package vs raw ``aiohttp`` to localhost:11434)
* Different error handling (HTTP 429 retries, billing 402, model 404)
* Different cost model (input/output tokens billed) — we track usage
  inline so the router can enforce a monthly budget cap and fall back
  to Ollama when the cap is exceeded.

Configuration (env)
-------------------
    ANTHROPIC_API_KEY        REQUIRED. Get one at https://console.anthropic.com
    CLAUDE_MONTHLY_CAP_USD   Optional, default $25. Soft cap — when this
                             month's spend exceeds the cap, ``is_available()``
                             returns False so ``llm_client`` falls back to
                             Ollama for the rest of the month.

Public surface (matches ollama_client)
--------------------------------------
``is_available() -> bool``
``generate(prompt, *, system, model, temperature, max_tokens, timeout) -> str | None``
``generate_json(prompt, *, system, model, temperature, max_tokens, timeout) -> dict | None``
``get_monthly_spend_usd() -> float``    # for Settings UI
``reset_monthly_spend() -> None``       # for the start of each month
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

log = logging.getLogger("eluinstnt.claude_client")


# --------------------------------------------------------------------------- #
# Pricing table — used to estimate cost per call for the budget cap.
# Numbers are USD per million tokens, sourced from Anthropic's pricing page
# as of May 2026. If a model isn't listed we fall back to Sonnet pricing
# rather than refusing to send (better to overestimate than under).
# --------------------------------------------------------------------------- #
_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    # model_id                : (input_per_mtok, output_per_mtok)
    "claude-opus-4-8":          (5.00, 25.00),
    "claude-opus-4-7":          (5.00, 25.00),
    "claude-opus-4-6":          (5.00, 25.00),
    "claude-sonnet-4-6":        (3.00, 15.00),
    "claude-haiku-4-5-20251001":(1.00, 5.00),
    "claude-haiku-4-5":         (1.00, 5.00),  # alias some users may set
}

# Default monthly cap. The user can override by editing the value in
# Settings UI (which writes the same env-var key into the settings table)
# or by setting CLAUDE_MONTHLY_CAP_USD in .env.
_DEFAULT_MONTHLY_CAP_USD = 25.0


# --------------------------------------------------------------------------- #
# In-process spend tracker
# --------------------------------------------------------------------------- #
# Keeping a per-month counter in memory keeps the hot path fast — we don't
# round-trip the DB on every Claude call. The counter is rebuilt from the
# DB on the first call after a process restart so the cap survives reloads.
# --------------------------------------------------------------------------- #
class _SpendTracker:
    """Cheap month-bucket counter for Claude API costs.

    Persisted to the ``settings`` table under the key
    ``claude_spend_<YYYYMM>`` so the cap survives backend restarts. Each
    month gets its own row so old months stay queryable for "last
    month's bill" displays without affecting the current cap.
    """

    def __init__(self) -> None:
        self._month_key: Optional[str] = None
        self._dollars: float = 0.0
        self._loaded = False
        self._lock = asyncio.Lock()

    @staticmethod
    def _current_month_key() -> str:
        """Return e.g. '202605' for May 2026 (UTC)."""
        return datetime.now(timezone.utc).strftime("%Y%m")

    @staticmethod
    def _settings_key(month: str) -> str:
        return f"claude_spend_{month}"

    async def _load_if_needed(self) -> None:
        if self._loaded and self._month_key == self._current_month_key():
            return
        # Delayed import — db.connection imports asyncpg which we'd rather
        # not load at module import time (helps startup time + lets tests
        # mock the DB).
        from db.connection import fetch_one
        month = self._current_month_key()
        try:
            row = await fetch_one(
                "SELECT value FROM settings WHERE key = $1",
                self._settings_key(month),
            )
        except Exception as e:  # noqa: BLE001
            log.debug("[claude] spend load failed: %s", e)
            row = None
        val = (row or {}).get("value") if row else None
        # asyncpg's jsonb codec returns native Python types, but a NUMERIC
        # column would come back as Decimal — coerce to float defensively.
        try:
            self._dollars = float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            self._dollars = 0.0
        self._month_key = month
        self._loaded = True
        log.info(
            "[claude] loaded month %s spend: $%.4f",
            month, self._dollars,
        )

    async def add(self, dollars: float) -> None:
        """Increment the counter and persist the new total."""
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
                log.warning("[claude] spend save failed: %s", e)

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


def _estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Return USD cost for one call.

    Prompt-cache economics (per Anthropic): cache *reads* cost ~0.1x the input
    rate, cache *writes* (5-min TTL) cost ~1.25x. ``input_tokens`` from the API
    is already the uncached remainder, so the three input buckets are additive.
    """
    rates = _PRICING_USD_PER_MTOK.get(model) or _PRICING_USD_PER_MTOK["claude-sonnet-4-6"]
    in_rate, out_rate = rates
    return (
        (input_tokens / 1_000_000) * in_rate
        + (cache_read_tokens / 1_000_000) * in_rate * 0.10
        + (cache_write_tokens / 1_000_000) * in_rate * 1.25
        + (output_tokens / 1_000_000) * out_rate
    )


# Models that REMOVED sampling params (temperature/top_p/top_k) — sending any of
# them returns HTTP 400. Opus 4.7 and 4.8 dropped them in favour of `effort` +
# adaptive thinking. Keep this in sync as new models land.
_NO_SAMPLING_MODELS = ("claude-opus-4-7", "claude-opus-4-8")


def _rejects_sampling(model: str) -> bool:
    m = (model or "").strip()
    return any(m.startswith(p) for p in _NO_SAMPLING_MODELS)


# --------------------------------------------------------------------------- #
# Configuration helpers
# --------------------------------------------------------------------------- #
_PLACEHOLDER_KEYS = {"sk-your-key-here", "your-key-here", "REPLACE_ME"}
_API_KEY_SETTING = "anthropic_api_key"


def _clean_key(key: Optional[str]) -> Optional[str]:
    key = (key or "").strip()
    if not key or key in _PLACEHOLDER_KEYS:
        return None
    return key


def _api_key() -> Optional[str]:
    """Env-only key (sync). Prefer :func:`resolve_api_key` where ``await`` is available."""
    return _clean_key(os.getenv("ANTHROPIC_API_KEY", ""))


async def resolve_api_key() -> Optional[str]:
    """Effective Claude key: the UI-set ``settings.anthropic_api_key`` wins, then
    the ``ANTHROPIC_API_KEY`` env var. Lets users set the key from the AutoPP
    screen and have it survive restarts without editing .env."""
    try:
        from db.connection import fetch_one
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1", _API_KEY_SETTING
        )
    except Exception:  # noqa: BLE001 — DB not ready, etc.
        row = None
    from security import decrypt_secret
    db_key = _clean_key(decrypt_secret((row or {}).get("value") if row else None))
    return db_key or _api_key()


async def has_api_key() -> bool:
    return await resolve_api_key() is not None


async def ping(model: str = "claude-haiku-4-5-20251001") -> tuple[bool, str]:
    """Live connectivity check used by the UI's 'Test connection' button.

    Sends a 1-token message so the round trip is real but costs ~nothing.
    Returns (connected, human-readable detail).
    """
    key = await resolve_api_key()
    if not key:
        return False, "No API key set."
    try:
        import anthropic
    except ImportError:
        return False, "`anthropic` package not installed (pip install anthropic)."
    try:
        client = anthropic.AsyncAnthropic(api_key=key, timeout=20)
        await client.messages.create(
            model=model,
            max_tokens=1,
            messages=[{"role": "user", "content": "ping"}],
        )
        return True, f"Connected ({model})."
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status_code", None)
        if status == 401:
            return False, "Invalid API key (401)."
        if status == 402:
            return False, "Billing issue on this key (402)."
        if status == 404:
            return False, f"Model not found: {model} (404)."
        return False, f"Connection failed: {e}"


async def _monthly_cap_usd() -> float:
    """Read the monthly cap from settings table (fallback: env, fallback: default)."""
    # Settings table value wins — that's where the UI writes when user
    # changes the cap. Env var is the secondary source for fresh installs.
    try:
        from db.connection import fetch_one
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1",
            "claude_monthly_cap_usd",
        )
    except Exception:  # noqa: BLE001
        row = None

    if row and row.get("value") is not None:
        try:
            return float(row["value"])
        except (TypeError, ValueError):
            pass

    raw = os.getenv("CLAUDE_MONTHLY_CAP_USD", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass

    return _DEFAULT_MONTHLY_CAP_USD


# --------------------------------------------------------------------------- #
# Availability check
# --------------------------------------------------------------------------- #
async def is_available() -> bool:
    """Return True if Claude can be called right now.

    "Available" means BOTH of:
      * ``ANTHROPIC_API_KEY`` is set to something non-placeholder.
      * Current month's spend is under the configured cap.

    We deliberately don't ping the API here — that would make every
    ``generate()`` call pay for two round trips. Instead we assume the
    key is good and only flip to "unavailable" if a real call returns
    a 401, which the call site logs and surfaces.
    """
    if not await resolve_api_key():
        return False
    spend = await _spend.get()
    cap = await _monthly_cap_usd()
    if spend >= cap:
        log.warning(
            "[claude] monthly cap reached: $%.2f >= $%.2f — falling back to Ollama",
            spend, cap,
        )
        return False
    return True


async def get_monthly_spend_usd() -> float:
    """Public accessor for the Settings UI."""
    return await _spend.get()


async def reset_monthly_spend() -> None:
    """Wipe the current month's counter. Mostly useful for testing."""
    await _spend.reset()


# --------------------------------------------------------------------------- #
# Generate
# --------------------------------------------------------------------------- #
_IMG_MEDIA_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _image_content_blocks(image_paths: list[str]) -> list[dict]:
    """Build Anthropic image content blocks (base64) from local file paths.

    Unreadable / unsupported files are skipped (logged) rather than failing the
    whole call — a missing screenshot shouldn't block advice on the text.
    """
    import base64

    blocks: list[dict] = []
    for p in image_paths or []:
        ext = os.path.splitext(p)[1].lower()
        media = _IMG_MEDIA_BY_EXT.get(ext)
        if not media:
            log.debug("[claude] skipping unsupported image type: %s", p)
            continue
        try:
            with open(p, "rb") as f:
                data = base64.standard_b64encode(f.read()).decode("ascii")
        except OSError as e:  # noqa: BLE001
            log.debug("[claude] skipping unreadable image %s: %s", p, e)
            continue
        blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media, "data": data},
        })
    return blocks


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: str = "claude-sonnet-4-6",
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    format_json: bool = False,
    schema: Optional[dict] = None,
    image_paths: Optional[list[str]] = None,
) -> Optional[str]:
    """Send one prompt to Claude and return the text, or None on failure.

    ``format_json`` is accepted for parity with ollama_client but isn't
    a hard JSON mode on Anthropic — the SDK supports it via tool-use
    schemas which is overkill for our use. Instead we append a JSON
    instruction to the system prompt; ``generate_json`` then extracts
    the JSON object from the response.

    Returns None (not raises) on:
      * Missing API key
      * Network failure / timeout
      * 429 rate limit (after one retry)
      * 4xx errors (logged once)
      * Budget cap exceeded
    """
    key = await resolve_api_key()
    if not key:
        log.warning("[claude] No API key (settings or ANTHROPIC_API_KEY) — cannot call Claude")
        return None

    # Lazy import — keeps the SDK out of the critical path for users who
    # only ever use Ollama, and means a missing ``anthropic`` package
    # only fails the Claude path (not the whole app).
    try:
        import anthropic
    except ImportError:
        log.error(
            "[claude] `anthropic` package not installed. "
            "Run: pip install anthropic"
        )
        return None

    # Pre-flight cap check — saves an API call when we're already over budget.
    if not await is_available():
        return None

    sys_prompt = system or ""
    if format_json and not schema:
        # Soft hint — only when we DON'T have a schema. With a schema we use
        # native structured outputs below (constrained decoding), which
        # guarantees schema-valid JSON, so the prose hint is unnecessary.
        sys_prompt = (
            (sys_prompt + "\n\n" if sys_prompt else "")
            + "Respond with ONLY a single valid JSON object, no prose, "
            "no markdown fences."
        )

    client = anthropic.AsyncAnthropic(api_key=key, timeout=timeout)

    # Build request kwargs so we can adapt to per-model rules.
    # When images are supplied, the user turn becomes a multimodal content
    # list (images first, then the text) instead of a bare string.
    img_blocks = _image_content_blocks(image_paths) if image_paths else []
    user_content: Any = prompt
    if img_blocks:
        user_content = img_blocks + [{"type": "text", "text": prompt}]

    create_kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": user_content}],
    }
    # System prompt with prompt caching. Wrapping it as a cache_control block
    # lets the API reuse the prefix across calls that share the same system
    # text (e.g. every lead in a pipeline run, or every post in an AutoPP
    # batch) at ~0.1x input cost. Short prefixes simply don't cache (no error).
    if sys_prompt:
        create_kwargs["system"] = [{
            "type": "text",
            "text": sys_prompt,
            "cache_control": {"type": "ephemeral"},
        }]
    # Opus 4.7 / 4.8 removed temperature/top_p/top_k — sending them 400s.
    if not _rejects_sampling(model):
        create_kwargs["temperature"] = temperature
    # Structured outputs (GA): constrain the response to a JSON schema so the
    # result is guaranteed parseable — no regex extraction, no silent fallback.
    if schema:
        create_kwargs["output_config"] = {
            "format": {"type": "json_schema", "schema": schema}
        }

    # One automatic retry on transient errors (429, 5xx, network blips).
    last_error: Optional[Exception] = None
    for attempt in (1, 2):
        try:
            msg = await client.messages.create(**create_kwargs)
        except anthropic.RateLimitError as e:
            last_error = e
            if attempt == 1:
                log.warning("[claude] 429 rate limit; retrying once after 2s")
                await asyncio.sleep(2)
                continue
            break
        except anthropic.APIStatusError as e:
            # 401 = bad key; 402 = billing; 404 = bad model name.
            log.error(
                "[claude] API error %s for model %s: %s",
                getattr(e, "status_code", "?"), model, e,
            )
            return None
        except (anthropic.APIConnectionError, asyncio.TimeoutError) as e:
            last_error = e
            if attempt == 1:
                log.warning("[claude] connection error; retrying once: %s", e)
                await asyncio.sleep(1)
                continue
            break
        except Exception as e:  # noqa: BLE001
            log.error("[claude] unexpected error: %s", e)
            return None
        else:
            # Success — break out of the retry loop.
            break
    else:
        # for/else only runs if we didn't break — meaning all attempts failed.
        log.error("[claude] all retries failed: %s", last_error)
        return None

    if last_error and "msg" not in dir():
        # Defensive: if every attempt errored we may not have ``msg``.
        return None

    # Extract text content. Claude returns a list of content blocks; for
    # a normal text response there's one TextBlock. We concatenate all
    # text blocks defensively in case multi-block responses are used.
    try:
        text_parts = [
            getattr(block, "text", "")
            for block in msg.content
            if getattr(block, "type", None) == "text"
        ]
        text = "".join(text_parts).strip()
    except Exception as e:  # noqa: BLE001
        log.warning("[claude] failed to extract text: %s", e)
        return None

    # Track spend. Token counts come back on every successful response.
    try:
        in_tok = int(getattr(msg.usage, "input_tokens", 0) or 0)
        out_tok = int(getattr(msg.usage, "output_tokens", 0) or 0)
        cache_read = int(getattr(msg.usage, "cache_read_input_tokens", 0) or 0)
        cache_write = int(getattr(msg.usage, "cache_creation_input_tokens", 0) or 0)
        cost = _estimate_cost_usd(model, in_tok, out_tok, cache_read, cache_write)
        await _spend.add(cost)
        log.info(
            "[claude] %s — in=%d out=%d cache(r=%d,w=%d) cost=$%.4f total=$%.4f",
            model, in_tok, out_tok, cache_read, cache_write, cost, await _spend.get(),
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[claude] spend tracking failed: %s", e)

    return text or None


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: str = "claude-sonnet-4-6",
    temperature: float = 0.7,
    max_tokens: int = 2000,
    timeout: float = 120.0,
    schema: Optional[dict] = None,
    image_paths: Optional[list[str]] = None,
) -> Optional[dict]:
    """Generate and parse as JSON. Returns None on any failure.

    When ``schema`` is provided, native structured outputs guarantee the
    response matches it. Without one, we fall back to the forgiving-parse
    strategy (extract the first balanced JSON object from the response).
    """
    raw = await generate(
        prompt,
        system=system,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        format_json=True,
        schema=schema,
        image_paths=image_paths,
    )
    if not raw:
        return None

    # Strip markdown fences if the model added them.
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.lstrip("`")
        # Drop the optional language tag (e.g. "json\n").
        if "\n" in raw:
            raw = raw.split("\n", 1)[1]
        if raw.endswith("```"):
            raw = raw[: -3]
        raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Try to find the first complete JSON object inside the response.
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                pass
        log.warning("[claude] response was not valid JSON: %s", raw[:200])
        return None
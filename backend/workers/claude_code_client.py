"""
EluInstnt — Claude Code provider (local `claude` CLI, subscription auth)
========================================================================
A drop-in provider for the LLM router (``llm_client``) that drives the
locally-installed ``claude`` CLI (Claude Code) instead of the metered
Anthropic API. It authenticates with the user's Claude **subscription**
(macOS Keychain / OAuth), so there's no API key and no per-token billing —
the user just pays their flat Pro/Max plan and gets **Opus** quality.

Why this exists for the email writer:
    The writer already assembles a rich, schema-constrained prompt per lead
    (website audit + per-lead research bundle + the new intent signal +
    "winning examples" few-shot + the human-style rules). Routing that same
    prompt to Opus over the subscription produces the strongest outreach the
    app can write, at no API cost. Because it plugs in at the router level,
    nothing in the writer changes — the user just picks "Claude Code (Opus)"
    as the email_writer engine in Settings.

Interface parity:
    Exposes ``is_available()``, ``generate()`` and ``generate_json()`` with
    the same call shape the router uses for the other providers, so
    ``llm_client._dispatch`` can treat it like claude/gemini/ollama. On any
    failure it returns ``None`` (logged) so the router falls back cleanly to
    Ollama → template, exactly like a failed Claude-API call.

This mirrors the proven subprocess approach in ``workers.freezoner_cc``
(``--safe-mode`` for determinism, ANTHROPIC_API_KEY stripped so the CLI uses
the subscription, ``--json-schema`` for structured output, transient retry).
See the memory note [[prefer-claude-code-over-api]].
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from typing import Optional

log = logging.getLogger("eluinstnt.claude_code")

CLAUDE_BIN = os.getenv("CLAUDE_BIN", "claude")

# Auth env vars that would override the Keychain subscription. The app's .env
# sets ANTHROPIC_API_KEY (for the API engine), and the backend load_dotenv()s
# it into os.environ — which the `claude` subprocess would otherwise inherit
# and bill the API account (failing with "Credit balance is too low" when it's
# empty). Stripping these forces `claude` down to its subscription login.
_AUTH_ENV_TO_STRIP = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)

# Transient (retry-worthy) failure markers — a network/server blip, not a
# real error.
_TRANSIENT = (
    "socket connection was closed", "socket hang up", "econnreset", "econnrefused",
    "etimedout", "fetch failed", "network error", "connection error", "connection reset",
    "overloaded", "rate limit", "rate_limit", "429", "502", "503", "529",
    "internal server error", "service unavailable", "stream error", "premature close",
)


def _subscription_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _AUTH_ENV_TO_STRIP}


def _cli_model(model: Optional[str]) -> str:
    """Map an internal model string to a `claude --model` alias.

    The email_writer asks for Opus (the user wants Opus quality and the
    subscription covers it); we still honor sonnet/haiku if a caller picks
    them, so the same provider works for cheaper tasks later.
    """
    m = (model or "").lower()
    if "haiku" in m:
        return "haiku"
    if "sonnet" in m:
        return "sonnet"
    return "opus"


def _is_transient(text: str) -> bool:
    t = (text or "").lower()
    return any(m in t for m in _TRANSIENT)


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.S)


def _extract_json(text: str) -> Optional[dict]:
    """Best-effort: pull the first {...} object out of prose and parse it."""
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


async def is_available() -> bool:
    """True if the ``claude`` CLI is installed and on PATH.

    Async to match the other providers' ``is_available`` (the router awaits
    it for fallback/status). A login-shell PATH lookup would be more thorough
    for a GUI launch, but ``shutil.which`` honoring CLAUDE_BIN covers the
    common case; an actual auth problem surfaces as a clean error at call
    time and the router falls back.
    """
    return shutil.which(CLAUDE_BIN) is not None


async def _run_cli(
    *,
    prompt: str,
    system: Optional[str],
    model: Optional[str],
    timeout: float,
    schema: Optional[dict] = None,
    tools: str = "",
) -> Optional[dict]:
    """Run one headless ``claude -p`` turn; return the parsed JSON envelope.

    Returns None (logged) on any failure so the router can fall back. With
    ``tools=""`` (default) it's pure single-shot generation — all the
    per-lead context is already in the prompt. Pass ``tools="WebSearch,
    WebFetch"`` for live internet research (the strategist's deep-research
    mode), which also enables headless permissions so the tools can run.
    """
    if shutil.which(CLAUDE_BIN) is None:
        log.warning("[claude_code] `%s` not found on PATH — install it or pick another engine", CLAUDE_BIN)
        return None

    args = [
        CLAUDE_BIN, "-p",
        "--output-format", "json",
        "--model", _cli_model(model),
        "--safe-mode",          # strip this repo's CLAUDE.md/memory/hooks, keep Keychain auth
        "--tools", tools,       # "" = no tools; "WebSearch,WebFetch" = live research
    ]
    if tools:
        # Let the whitelisted tools run without an interactive prompt.
        args += ["--permission-mode", "bypassPermissions"]
    if system:
        args += ["--system-prompt", system]
    if schema is not None:
        args += ["--json-schema", json.dumps(schema)]

    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_subscription_env(),
            )
        except FileNotFoundError:
            log.warning("[claude_code] `%s` not found at spawn time", CLAUDE_BIN)
            return None

        try:
            out, err = await asyncio.wait_for(
                proc.communicate(prompt.encode("utf-8")), timeout=timeout
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            log.warning("[claude_code] timed out after %.0fs", timeout)
            return None

        raw = out.decode("utf-8", "ignore").strip()
        try:
            env = json.loads(raw)
        except json.JSONDecodeError:
            env = None

        if env is None:
            detail = (err.decode("utf-8", "ignore") or raw).strip()
            if _is_transient(detail) and attempt < attempts:
                log.warning("[claude_code] transient failure (attempt %d), retrying", attempt)
                await asyncio.sleep(2 * attempt)
                continue
            log.warning("[claude_code] no JSON envelope (exit %s): %s",
                        proc.returncode, detail[:200] or "no output")
            return None

        if env.get("is_error") or proc.returncode != 0:
            msg = (env.get("result") or "").strip() or "claude reported an error"
            if _is_transient(msg) and attempt < attempts:
                log.warning("[claude_code] transient API error (attempt %d), retrying", attempt)
                await asyncio.sleep(2 * attempt)
                continue
            low = msg.lower()
            if "credit balance" in low or "too low" in low:
                msg += (" — `claude` used an API key instead of your subscription;"
                        " run `claude` in a terminal to confirm you're signed in.")
            elif "not logged in" in low or "unauthorized" in low or "401" in low:
                msg += " — run `claude` once in a terminal to sign in."
            log.warning("[claude_code] %s", msg[:300])
            return None

        return env

    return None


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,   # noqa: ARG001 — CLI uses its own default; kept for interface parity
    max_tokens: int = 2000,     # noqa: ARG001 — not a CLI flag; kept for interface parity
    timeout: float = 180.0,
) -> Optional[str]:
    """Free-form text turn via the `claude` CLI. None on failure."""
    env = await _run_cli(prompt=prompt, system=system, model=model, timeout=timeout)
    if not env:
        return None
    text = (env.get("result") or "").strip()
    return text or None


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,   # noqa: ARG001 — interface parity
    max_tokens: int = 2000,     # noqa: ARG001 — interface parity
    timeout: float = 180.0,
    schema: Optional[dict] = None,
) -> Optional[dict]:
    """Schema-constrained JSON turn via the `claude` CLI. None on failure.

    With ``schema`` set, ``--json-schema`` puts the validated object in the
    envelope's ``structured_output``; we fall back to extracting a {...}
    block from the prose result if a run ever omits it.
    """
    env = await _run_cli(prompt=prompt, system=system, model=model, timeout=timeout, schema=schema)
    if not env:
        return None
    out = env.get("structured_output")
    if isinstance(out, dict):
        return out
    return _extract_json(env.get("result") or "")


async def generate_json_web(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    schema: Optional[dict] = None,
    timeout: float = 240.0,
) -> Optional[dict]:
    """Like ``generate_json`` but with live web research (WebSearch/WebFetch)
    enabled — the strategist's deep-research mode. Slower; used per-lead only
    when the user turns deep research on. None on failure (router/caller
    falls back to the synthesize-gathered-data path)."""
    env = await _run_cli(
        prompt=prompt, system=system, model=model, timeout=timeout,
        schema=schema, tools="WebSearch,WebFetch",
    )
    if not env:
        return None
    out = env.get("structured_output")
    if isinstance(out, dict):
        return out
    return _extract_json(env.get("result") or "")

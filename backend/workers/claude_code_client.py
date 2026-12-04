"""
EluInstnt — Claude Code provider (local `claude` CLI, subscription auth)
========================================================================
A drop-in provider for the LLM router (``llm_client``) that drives the
locally-installed ``claude`` CLI (Claude Code) instead of the metered
Anthropic API. It authenticates with the user's Claude **subscription**
(OAuth login), so there's no API key and no per-token billing.

Reliability rules
-----------------
* **Finding the CLI.** ``claude_code_path`` (Settings) → ``CLAUDE_BIN`` env →
  ``PATH`` → the standard install locations for Windows / macOS / Linux. A
  desktop app launched from a GUI often has a short PATH, so the fixed
  locations matter. Copies bundled inside editor extensions (VS Code / Cursor)
  are *reported* as candidates but never used unless the user picks one.
* **Windows.** npm installs ``claude.cmd``, a batch shim that can't safely
  carry multi-line arguments; we resolve it to ``node cli.js`` instead. The
  system prompt always goes through ``--system-prompt-file`` (no quoting or
  command-line length problems on any OS).
* **Sign-in.** ``claude auth status`` (free, no model call) is checked before
  the first real call and cached; a signed-out CLI fails fast with a clear
  message instead of once per lead.
* **Errors.** Every failure is an ``ai_core.AIError`` (not installed, not
  signed in, usage limit with reset time, unknown model, timeout, unreadable
  output…). Account-level failures pause the provider (circuit breaker) so a
  pipeline can't loop on doomed calls. Subscription limits are respected,
  never worked around.
* ``ANTHROPIC_API_KEY`` & co. are stripped from the child environment so the
  CLI uses the subscription login rather than billing an API account.
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import platform
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from workers import ai_core
from workers.ai_core import AIError

log = logging.getLogger("eluinstnt.claude_code")

CLAUDE_BIN = os.getenv("CLAUDE_BIN", "claude")
_PATH_SETTING = "claude_code_path"
_TIMEOUT_SETTING = "claude_code_timeout_sec"
_DEFAULT_TIMEOUT = 180.0

_AUTH_ENV_TO_STRIP = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    # Set by editor integrations; would make the child act as a plain Node.
    "ELECTRON_RUN_AS_NODE",
)

_TRANSIENT = (
    "socket connection was closed", "socket hang up", "econnreset", "econnrefused",
    "etimedout", "fetch failed", "network error", "connection error", "connection reset",
    "overloaded", "529", "502", "503", "internal server error", "service unavailable",
    "stream error", "premature close",
)


def _subscription_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _AUTH_ENV_TO_STRIP}


def _cli_model(model: Optional[str]) -> str:
    """Map an internal model string to a `claude --model` alias. Aliases
    always point at the newest model of that family the account can use."""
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


# --------------------------------------------------------------------------- #
# Locating the CLI
# --------------------------------------------------------------------------- #
def _home() -> Path:
    return Path.home()


def _standard_locations() -> list[Path]:
    h = _home()
    system = platform.system()
    if system == "Windows":
        appdata = Path(os.getenv("APPDATA", h / "AppData" / "Roaming"))
        local = Path(os.getenv("LOCALAPPDATA", h / "AppData" / "Local"))
        return [
            h / ".local" / "bin" / "claude.exe",          # native installer
            h / ".claude" / "local" / "claude.exe",
            local / "Programs" / "claude" / "claude.exe",
            appdata / "npm" / "claude.cmd",               # npm -g
            h / "scoop" / "shims" / "claude.exe",
        ]
    paths = [
        h / ".local" / "bin" / "claude",                  # native installer
        h / ".claude" / "local" / "claude",
        h / ".npm-global" / "bin" / "claude",
        h / ".volta" / "bin" / "claude",
        h / ".bun" / "bin" / "claude",
        Path("/usr/local/bin/claude"),
        Path("/usr/bin/claude"),
    ]
    if system == "Darwin":
        paths.insert(2, Path("/opt/homebrew/bin/claude"))
    return paths


def bundled_candidates() -> list[str]:
    """Copies shipped inside editor extensions. Reported, never auto-used."""
    h = _home()
    exe = "claude.exe" if platform.system() == "Windows" else "claude"
    found: list[str] = []
    for editor in (".vscode", ".vscode-insiders", ".cursor", ".windsurf"):
        pattern = str(h / editor / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / exe)
        found.extend(sorted(glob.glob(pattern), reverse=True))
    return found


_resolve_cache: dict[str, tuple[float, Optional[str], str]] = {}
_RESOLVE_TTL = 60.0


async def _configured_path() -> Optional[str]:
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _PATH_SETTING)
    except Exception:  # noqa: BLE001
        return None
    val = (row or {}).get("value") if row else None
    return str(val).strip() if isinstance(val, str) and val.strip() else None


async def resolve_binary(force: bool = False) -> tuple[Optional[str], str]:
    """(path, how_found) or (None, reason)."""
    now = time.monotonic()
    hit = _resolve_cache.get("bin")
    if hit and not force and now - hit[0] < _RESOLVE_TTL:
        return hit[1], hit[2]
    result: tuple[Optional[str], str] = (None, "not found")
    configured = await _configured_path()
    if configured:
        if Path(configured).is_file():
            result = (configured, "settings")
        else:
            result = (None, f"the path set in Settings doesn't exist: {configured}")
    else:
        env_bin = os.getenv("CLAUDE_BIN")
        if env_bin and Path(env_bin).is_file():
            result = (env_bin, "CLAUDE_BIN")
        else:
            on_path = shutil.which(CLAUDE_BIN)
            if on_path:
                result = (on_path, "PATH")
            else:
                for p in _standard_locations():
                    if p.is_file():
                        result = (str(p), "standard location")
                        break
    _resolve_cache["bin"] = (now, result[0], result[1])
    return result


def invalidate_caches() -> None:
    _resolve_cache.clear()
    _auth_cache.clear()
    _version_cache.clear()
    ai_core.close_circuits("claude_code")


def _exec_prefix(path: str) -> list[str]:
    """Command prefix for a resolved CLI path. A Windows npm .cmd shim is
    swapped for `node <cli.js>` (batch files mangle multi-line arguments)."""
    if platform.system() == "Windows" and path.lower().endswith((".cmd", ".bat")):
        base = Path(path).parent
        for rel in (("node_modules", "@anthropic-ai", "claude-code", "cli.js"),
                    ("node_modules", "@anthropic-ai", "claude-code", "cli.mjs")):
            script = base.joinpath(*rel)
            if script.is_file():
                node = shutil.which("node") or str(base / "node.exe")
                return [node, str(script)]
        return ["cmd.exe", "/d", "/s", "/c", path]
    return [path]


async def _run_simple(args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=_subscription_env(), cwd=tempfile.gettempdir(),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise
    return proc.returncode or 0, out.decode("utf-8", "ignore"), err.decode("utf-8", "ignore")


_version_cache: dict[str, tuple[float, Optional[str]]] = {}
_auth_cache: dict[str, tuple[float, dict]] = {}
_AUTH_TTL = 300.0


async def version(path: str) -> Optional[str]:
    hit = _version_cache.get(path)
    if hit and time.monotonic() - hit[0] < 600:
        return hit[1]
    try:
        code, out, _ = await _run_simple(_exec_prefix(path) + ["--version"], timeout=20)
        v = out.strip().splitlines()[0] if code == 0 and out.strip() else None
    except Exception:  # noqa: BLE001
        v = None
    _version_cache[path] = (time.monotonic(), v)
    return v


async def auth_status(path: str, force: bool = False) -> dict:
    """{'logged_in': bool|None, 'method', 'subscription', 'detail'} from the
    free `claude auth status` command. Personal details are dropped."""
    hit = _auth_cache.get(path)
    if hit and not force and time.monotonic() - hit[0] < _AUTH_TTL:
        return hit[1]
    info: dict = {"logged_in": None, "method": None, "subscription": None, "detail": ""}
    try:
        code, out, err = await _run_simple(_exec_prefix(path) + ["auth", "status"], timeout=25)
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            info["logged_in"] = bool(data.get("loggedIn"))
            info["method"] = data.get("authMethod")
            info["subscription"] = data.get("subscriptionType")
            info["detail"] = "Signed in." if info["logged_in"] else "Not signed in."
        else:
            low = (out + err).lower()
            if "not logged in" in low or "log in" in low or "login" in low:
                info["logged_in"] = False
                info["detail"] = "Not signed in."
            else:
                info["detail"] = ai_core.sanitize((err or out).strip() or f"exit {code}", 200)
    except asyncio.TimeoutError:
        info["detail"] = "`claude auth status` timed out."
    except Exception as e:  # noqa: BLE001
        info["detail"] = ai_core.sanitize(str(e), 200)
    _auth_cache[path] = (time.monotonic(), info)
    return info


async def status(force: bool = False) -> dict:
    """Everything the Settings card shows. No model call, no usage."""
    if force:
        invalidate_caches()
    path, how = await resolve_binary(force=force)
    out: dict = {
        "installed": bool(path), "path": path, "found_via": how,
        "version": None, "auth": None, "ready": False,
        "bundled_candidates": [] if path else bundled_candidates(),
        "platform": platform.system(),
        "paused": None,
        "timeout_sec": await _timeout_setting(),
    }
    if path:
        out["version"] = await version(path)
        out["auth"] = await auth_status(path, force=force)
        out["ready"] = out["auth"].get("logged_in") is not False
    paused = ai_core.check_circuit("claude_code")
    if paused:
        out["paused"] = paused.to_dict()
    return out


async def is_available() -> bool:
    """Installed, not signed-out, and not paused. Cheap after the first check."""
    if ai_core.check_circuit("claude_code"):
        return False
    path, _ = await resolve_binary()
    if not path:
        return False
    auth = await auth_status(path)
    return auth.get("logged_in") is not False


async def _timeout_setting() -> float:
    try:
        from db.connection import fetch_one
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _TIMEOUT_SETTING)
        val = float((row or {}).get("value")) if row and row.get("value") is not None else None
    except Exception:  # noqa: BLE001
        val = None
    return max(30.0, min(900.0, val)) if val else _DEFAULT_TIMEOUT


# --------------------------------------------------------------------------- #
# Error classification
# --------------------------------------------------------------------------- #
_RESET_EPOCH_RE = re.compile(r"\|(\d{9,11})")


def _classify_failure(msg: str, model: str) -> AIError:
    low = (msg or "").lower()
    kw = dict(provider="claude_code", model=model, detail=msg)
    if "usage limit" in low or "hit your limit" in low or "limit reached" in low or "out of extra usage" in low:
        retry = None
        m = _RESET_EPOCH_RE.search(msg or "")
        if m:
            retry = max(60.0, int(m.group(1)) - time.time())
            when = datetime.fromtimestamp(int(m.group(1)), tz=timezone.utc).astimezone().strftime("%H:%M")
            text = f"Your Claude subscription usage limit is reached. It resets around {when}."
        else:
            text = "Your Claude subscription usage limit is reached. Claude Code calls are paused until it resets."
        return AIError("usage_limit", text, retry_after=retry or 3600, **kw)
    if any(s in low for s in ("/login", "not logged in", "please log in", "invalid api key",
                              "oauth token", "authentication", "unauthorized", "401")):
        return AIError("not_signed_in", "The Claude Code CLI isn't signed in. Run `claude` once in a terminal and sign in.", **kw)
    if "credit balance" in low:
        return AIError("billing_required",
                       "`claude` tried to bill an API account instead of your subscription. Run `claude` and sign in with your Claude account.",
                       **kw)
    if "model" in low and any(s in low for s in ("not found", "not available", "invalid", "issue with the selected", "does not exist")):
        return AIError("model_unavailable", f"Claude Code can't use the model '{_cli_model(model)}' on your plan. Pick another model.", **kw)
    if "rate limit" in low or "429" in low:
        return AIError("rate_limited", "Claude is rate-limiting requests right now. Try again shortly.", retry_after=60, **kw)
    if _is_transient(msg):
        return AIError("provider_unavailable", "Claude's servers are busy right now. Try again shortly.", **kw)
    return AIError("unknown", "Claude Code reported an error: " + ai_core.sanitize(msg, 200), **kw)


# --------------------------------------------------------------------------- #
# Running a prompt
# --------------------------------------------------------------------------- #
async def _run_cli(
    *,
    prompt: str,
    system: Optional[str],
    model: Optional[str],
    timeout: Optional[float],
    schema: Optional[dict] = None,
    tools: str = "",
) -> dict:
    """Run one headless ``claude -p`` turn; return the JSON envelope or raise AIError."""
    alias = _cli_model(model)
    paused = ai_core.check_circuit("claude_code")
    if paused:
        raise paused
    path, how = await resolve_binary()
    if not path:
        err = AIError(
            "not_installed",
            "The Claude Code CLI isn't installed (or isn't where EluInstnt can see it). Install it, "
            "or set its path in Settings → Claude Code.",
            provider="claude_code", model=alias, detail=how, local=True,
        )
        ai_core.maybe_open_circuit("claude_code", alias, err)
        raise err
    auth = await auth_status(path)
    if auth.get("logged_in") is False:
        err = AIError("not_signed_in", provider="claude_code", model=alias, local=True)
        ai_core.maybe_open_circuit("claude_code", alias, err)
        raise err

    effective_timeout = float(timeout or await _timeout_setting())
    sys_file = None
    args = _exec_prefix(path) + [
        "-p",
        "--output-format", "json",
        "--model", alias,
        "--safe-mode",               # ignore the user's CLAUDE.md/hooks/plugins; auth unaffected
        "--no-session-persistence",  # don't fill ~/.claude/projects with app calls
        "--tools", tools,            # "" = no tools; "WebSearch,WebFetch" = live research
    ]
    if tools:
        args += ["--permission-mode", "bypassPermissions"]
    if system:
        fd, sys_file = tempfile.mkstemp(prefix="elu-sys-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(system)
        args += ["--system-prompt-file", sys_file]
    if schema is not None:
        args += ["--json-schema", json.dumps(schema, separators=(",", ":"))]

    try:
        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=_subscription_env(),
                    cwd=tempfile.gettempdir(),
                )
            except (FileNotFoundError, PermissionError, OSError) as e:
                _resolve_cache.clear()
                raise AIError("not_installed", "The Claude Code CLI couldn't be started: " + ai_core.sanitize(str(e), 160),
                              provider="claude_code", model=alias, detail=str(e)) from e

            try:
                out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=effective_timeout)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                raise AIError("timeout", f"Claude Code didn't finish within {int(effective_timeout)}s. "
                              "Raise the timeout in Settings → Claude Code for long tasks.",
                              provider="claude_code", model=alias) from None

            raw = out.decode("utf-8", "ignore").strip()
            stderr = err.decode("utf-8", "ignore").strip()
            try:
                env = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                env = None
                # Some versions print warnings before the JSON line.
                for line in reversed(raw.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            env = json.loads(line)
                            break
                        except json.JSONDecodeError:
                            continue

            if not isinstance(env, dict):
                detail = (stderr or raw or f"exit code {proc.returncode}").strip()
                if _is_transient(detail) and attempt < attempts:
                    log.warning("[claude_code] transient failure (attempt %d), retrying", attempt)
                    await asyncio.sleep(2 * attempt)
                    continue
                if "unknown option" in detail.lower() or "error: unknown" in detail.lower():
                    raise AIError("invalid_request",
                                  "This Claude Code version doesn't support an option EluInstnt needs. Update the CLI (`claude update`).",
                                  provider="claude_code", model=alias, detail=detail)
                if not raw and not stderr:
                    raise AIError("invalid_response", "Claude Code exited without any output.",
                                  provider="claude_code", model=alias, detail=f"exit {proc.returncode}")
                raise _classify_failure(detail, alias) if any(
                    w in detail.lower() for w in ("login", "limit", "model", "credit", "auth")
                ) else AIError("invalid_response", "Claude Code's output couldn't be read.",
                               provider="claude_code", model=alias, detail=detail)

            if env.get("is_error") or proc.returncode != 0:
                msg = str(env.get("result") or env.get("subtype") or stderr or "claude reported an error").strip()
                e = _classify_failure(msg, alias)
                if e.kind == "provider_unavailable" and attempt < attempts:
                    log.warning("[claude_code] transient API error (attempt %d), retrying", attempt)
                    await asyncio.sleep(2 * attempt)
                    continue
                if e.kind == "not_signed_in":
                    _auth_cache.clear()
                raise e
            return env
        raise AIError("provider_unavailable", provider="claude_code", model=alias)
    finally:
        if sys_file:
            try:
                os.unlink(sys_file)
            except OSError:
                pass


def _usage_from_envelope(env: dict) -> dict:
    u = env.get("usage") or {}
    return {
        "input_tokens": int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0),
        "cached_input_tokens": int(u.get("cache_read_input_tokens") or 0),
        "output_tokens": int(u.get("output_tokens") or 0),
        "thinking_tokens": 0,
        # The subscription covers it: no per-call charge. (total_cost_usd in
        # the envelope is an API-price equivalent, not a bill.)
        "cost_usd": 0.0,
        "cost_is_estimate": False,
        "billing": "subscription",
    }


async def _call(prompt: str, *, system, model, timeout, schema=None, tools="") -> dict:
    alias = _cli_model(model)
    started = time.monotonic()
    ai_core.reset_call_context()
    try:
        env = await _run_cli(prompt=prompt, system=system, model=model, timeout=timeout, schema=schema, tools=tools)
    except AIError as e:
        ai_core.maybe_open_circuit("claude_code", alias, e)
        ai_core.set_last_error(e)
        log.warning("[claude_code] %s", e.log_line())
        await ai_core.record_direct_call("claude_code", alias, started, ok=False, error=e)
        raise
    usage = _usage_from_envelope(env)
    ai_core.set_last_usage(usage)
    await ai_core.record_direct_call("claude_code", alias, started, ok=True, usage=usage)
    return env


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,   # noqa: ARG001 — CLI uses its own default
    max_tokens: int = 2000,     # noqa: ARG001 — not a CLI flag
    timeout: Optional[float] = None,
) -> Optional[str]:
    """Free-form text turn via the `claude` CLI. None on failure."""
    try:
        env = await _call(prompt, system=system, model=model, timeout=timeout)
    except AIError:
        return None
    text = (env.get("result") or "").strip()
    if not text:
        ai_core.set_last_error(AIError("invalid_response", "Claude Code returned an empty answer.",
                                       provider="claude_code", model=_cli_model(model)))
    return text or None


async def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,   # noqa: ARG001
    max_tokens: int = 2000,     # noqa: ARG001
    timeout: Optional[float] = None,
    schema: Optional[dict] = None,
) -> Optional[dict]:
    """Schema-constrained JSON turn via the `claude` CLI. None on failure."""
    try:
        env = await _call(prompt, system=system, model=model, timeout=timeout, schema=schema)
    except AIError:
        return None
    out = env.get("structured_output")
    if isinstance(out, dict):
        return out
    parsed = _extract_json(env.get("result") or "")
    if parsed is None:
        ai_core.set_last_error(AIError("invalid_response", "Claude Code's answer wasn't valid JSON.",
                                       provider="claude_code", model=_cli_model(model)))
    return parsed


async def generate_json_web(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    schema: Optional[dict] = None,
    timeout: float = 240.0,
) -> Optional[dict]:
    """Like ``generate_json`` but with live web research (WebSearch/WebFetch)."""
    try:
        env = await _call(prompt, system=system, model=model, timeout=timeout,
                          schema=schema, tools="WebSearch,WebFetch")
    except AIError:
        return None
    out = env.get("structured_output")
    if isinstance(out, dict):
        return out
    return _extract_json(env.get("result") or "")


async def test_call(model: Optional[str] = None) -> dict:
    """User-triggered end-to-end check: one tiny prompt on the subscription."""
    started = time.monotonic()
    ai_core.close_circuits("claude_code")
    _auth_cache.clear()
    try:
        env = await _call("Reply with exactly: OK", system="Answer in one word.", model=model, timeout=120)
    except AIError as e:
        return {"ok": False, "error": e.to_dict(), "duration_ms": int((time.monotonic() - started) * 1000)}
    return {
        "ok": True,
        "reply": (env.get("result") or "").strip()[:40],
        "model": _cli_model(model),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }

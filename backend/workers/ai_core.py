"""
EluInstnt — shared AI plumbing (errors, usage log, circuit breaker)
===================================================================
Every provider client (Gemini, Anthropic API, Claude Code CLI, Ollama) and the
task router use these pieces so failures look the same everywhere:

* ``AIError`` — one exception type with a ``kind`` per failure class (bad key,
  model gone, quota hit, CLI not installed, …), a user-facing message that says
  what to do, and a sanitized detail for the backend log.
* ``last_error`` / ``last_usage`` — context variables the provider clients set
  on every call. Their public ``generate()`` functions keep returning ``None``
  on failure (dozens of call sites rely on that), and the router reads these to
  log the real reason and the real token counts.
* ``record_call()`` — writes one ``ai_calls`` row (the AI Usage dashboard).
* Circuit breaker — when a provider is unusable (not installed, signed out,
  bad key, daily quota spent) further calls are skipped for a while instead of
  failing one by one, so a 500-lead pipeline doesn't make 1,000 doomed calls.

Nothing here ever logs prompts, email bodies, audio or full API keys.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

log = logging.getLogger("eluinstnt.ai_core")


# --------------------------------------------------------------------------- #
# Error kinds
# --------------------------------------------------------------------------- #
# kind -> (HTTP status for the UI, default user message)
ERROR_KINDS: dict[str, tuple[int, str]] = {
    "missing_key": (400, "No API key is set for this provider. Add one in Settings → AI configuration."),
    "invalid_request": (400, "The AI provider rejected the request as invalid."),
    "auth_failed": (401, "The API key was rejected. Check it in Settings → AI configuration."),
    "permission_denied": (403, "This API key isn't allowed to use that model or API."),
    "model_unavailable": (404, "That model isn't available to your account. Pick another model in Settings → AI configuration."),
    "rate_limited": (429, "Rate limit reached. Wait a moment and try again."),
    "quota_exhausted": (429, "The daily quota for this model is used up."),
    "billing_required": (402, "This model needs a paid plan or credits on your provider account."),
    "server_error": (502, "The AI provider had an internal error. Try again shortly."),
    "provider_unavailable": (503, "The AI provider is temporarily unavailable. Try again shortly."),
    "timeout": (504, "The AI provider took too long to answer."),
    "network": (503, "Couldn't reach the AI provider. Check your internet connection."),
    "invalid_audio": (400, "The recording couldn't be used."),
    "unsupported_capability": (422, "The selected model can't do this (for example, it can't listen to audio)."),
    "invalid_response": (502, "The AI returned an answer we couldn't read. Try again."),
    "not_installed": (503, "The Claude Code CLI isn't installed on this computer."),
    "not_signed_in": (503, "The Claude Code CLI isn't signed in. Run `claude` once in a terminal to sign in."),
    "usage_limit": (429, "Your Claude subscription usage limit is reached."),
    "not_configured": (400, "This module isn't set up to use that provider."),
    "unknown": (502, "The AI call failed."),
}

# Kinds that mean "don't retry this provider for a while" and how long (s).
_CIRCUIT_SECONDS: dict[str, float] = {
    "missing_key": 120,
    "auth_failed": 600,
    "permission_denied": 600,
    "not_installed": 300,
    "not_signed_in": 300,
    "usage_limit": 3600,
    "billing_required": 3600,
}


class AIError(Exception):
    """A classified AI-provider failure. ``message`` is safe to show users."""

    def __init__(
        self,
        kind: str,
        message: Optional[str] = None,
        *,
        provider: str = "",
        model: str = "",
        status: Optional[int] = None,
        detail: str = "",
        retry_after: Optional[float] = None,
        local: bool = False,
    ) -> None:
        if kind not in ERROR_KINDS:
            kind = "unknown"
        self.kind = kind
        self.provider = provider
        self.model = model
        self.status = status
        self.message = message or ERROR_KINDS[kind][1]
        self.detail = sanitize(detail)
        self.retry_after = retry_after
        # True when nothing was sent to the provider (paused, queue full,
        # local quota, missing key...). Logged as "skipped", not "failed".
        self.local = local
        super().__init__(self.message)

    @property
    def http_status(self) -> int:
        return ERROR_KINDS[self.kind][0]

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "code": self.kind,
            "message": self.message,
            "provider": self.provider or None,
            "model": self.model or None,
        }
        if self.status:
            out["status"] = self.status
        if self.retry_after:
            out["retry_after"] = round(float(self.retry_after), 1)
        if self.local:
            out["skipped"] = True
        return out

    def log_line(self) -> str:
        """Sanitized one-liner for the backend log / ai_calls.error_message."""
        head = f"{self.kind}"
        if self.status:
            head += f" ({self.status})"
        msg = self.message
        if self.detail and self.detail not in msg:
            msg += f" | {self.detail}"
        return sanitize(f"{head}: {msg}")[:600]


# --------------------------------------------------------------------------- #
# Sanitizing (keys, tokens, emails never reach logs or the UI)
# --------------------------------------------------------------------------- #
_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),                  # Google API keys
    re.compile(r"sk-ant-[0-9A-Za-z\-_]{10,}"),               # Anthropic keys
    re.compile(r"(?i)(key|token|secret|password|authorization)([=:\s\"']+)[^\s\"'&,]{8,}"),
    re.compile(r"[A-Za-z0-9_\-]{40,}"),                      # long opaque tokens
]
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def sanitize(text: Any, limit: int = 400) -> str:
    if text is None:
        return ""
    s = str(text)
    for pat in _SECRET_PATTERNS[:2]:
        s = pat.sub("[redacted-key]", s)
    s = _SECRET_PATTERNS[2].sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", s)
    s = _SECRET_PATTERNS[3].sub("[redacted]", s)
    s = _EMAIL_RE.sub("[email]", s)
    s = " ".join(s.split())
    return s[:limit]


def mask_key(key: Optional[str]) -> Optional[str]:
    """'••••••••abcd' — enough to recognize a key, never enough to use it."""
    if not key:
        return None
    k = key.strip()
    return "••••••••" + (k[-4:] if len(k) >= 12 else "")


# --------------------------------------------------------------------------- #
# Per-call context (set by provider clients, read by the router / endpoints)
# --------------------------------------------------------------------------- #
current_module: contextvars.ContextVar[str] = contextvars.ContextVar("ai_module", default="")
_routed: contextvars.ContextVar[bool] = contextvars.ContextVar("ai_routed", default=False)
_last_error: contextvars.ContextVar[Optional[AIError]] = contextvars.ContextVar("ai_last_error", default=None)
_last_usage: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("ai_last_usage", default=None)


def set_last_error(err: Optional[AIError]) -> None:
    _last_error.set(err)


def last_error() -> Optional[AIError]:
    return _last_error.get()


def set_last_usage(usage: Optional[dict]) -> None:
    _last_usage.set(usage)


def last_usage() -> Optional[dict]:
    return _last_usage.get()


def reset_call_context() -> None:
    _last_error.set(None)
    _last_usage.set(None)


@contextlib.contextmanager
def module_context(name: str) -> Iterator[None]:
    """Tag every AI call made inside this block with a module name."""
    token = current_module.set(name)
    try:
        yield
    finally:
        current_module.reset(token)


@contextlib.contextmanager
def routed_call() -> Iterator[None]:
    """Marks calls the router logs itself, so clients don't log them twice."""
    token = _routed.set(True)
    try:
        yield
    finally:
        _routed.reset(token)


def is_routed() -> bool:
    return _routed.get()


# --------------------------------------------------------------------------- #
# Billing classes — never mixed up in the dashboard
# --------------------------------------------------------------------------- #
BILLING_LABELS = {
    "free_tier": "Free tier",
    "paid_api": "Paid API",
    "subscription": "Subscription",
    "local": "Local",
    "unknown": "Unknown",
}


def billing_for(provider: str, gemini_tier: str = "free") -> str:
    if provider == "claude_code":
        return "subscription"
    if provider == "ollama":
        return "local"
    if provider == "claude":
        return "paid_api"
    if provider == "gemini":
        return "paid_api" if gemini_tier == "paid" else "free_tier"
    return "unknown"


# --------------------------------------------------------------------------- #
# Usage log
# --------------------------------------------------------------------------- #
async def record_call(
    *,
    module: str,
    provider: str,
    model: str,
    status: str,                      # ok | error | skipped
    duration_ms: int = 0,
    usage: Optional[dict] = None,
    error: Optional[AIError] = None,
) -> None:
    """Insert one ai_calls row. Best-effort: logging never breaks a call."""
    u = usage or {}
    try:
        from db.connection import execute
        await execute(
            """
            INSERT INTO ai_calls
                (task_name, provider, model, input_tokens, output_tokens,
                 cached_input_tokens, thinking_tokens, cost_usd, cost_is_estimate,
                 billing, success, status, duration_ms, error_kind, error_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
            """,
            module or "unknown", provider, model or "",
            int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
            int(u.get("cached_input_tokens") or 0), int(u.get("thinking_tokens") or 0),
            float(u.get("cost_usd") or 0.0), bool(u.get("cost_is_estimate", True)),
            u.get("billing") or billing_for(provider),
            status == "ok", status, int(duration_ms),
            error.kind if error else None,
            error.log_line() if error else None,
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[ai] usage log write failed: %s", e)


async def record_direct_call(
    provider: str, model: str, started: float, *, ok: bool,
    usage: Optional[dict] = None, error: Optional[AIError] = None,
) -> None:
    """Called by provider clients for calls that did NOT come through the
    router (FreeZoner, FIMA, Pronunciation…) so those show up in the
    dashboard too. Routed calls are logged by the router instead."""
    if is_routed():
        return
    await record_call(
        module=current_module.get() or "other",
        provider=provider, model=model,
        status="ok" if ok else ("skipped" if error is not None and error.local else "error"),
        duration_ms=int((time.monotonic() - started) * 1000),
        usage=usage, error=error,
    )


# --------------------------------------------------------------------------- #
# Circuit breaker
# --------------------------------------------------------------------------- #
@dataclass
class _Circuit:
    until: float
    error: AIError
    opened_at: float = field(default_factory=time.time)


_circuits: dict[str, _Circuit] = {}


def circuit_key(provider: str, model: str = "") -> str:
    return f"{provider}:{model}" if model else provider


def open_circuit(key: str, err: AIError, seconds: Optional[float] = None) -> None:
    secs = seconds if seconds is not None else _CIRCUIT_SECONDS.get(err.kind)
    if not secs:
        return
    _circuits[key] = _Circuit(until=time.monotonic() + secs, error=err)
    log.warning("[ai] pausing %s for %.0fs: %s", key, secs, err.log_line())


def maybe_open_circuit(provider: str, model: str, err: AIError) -> None:
    """Open the right circuit for an error: provider-wide for key/CLI/account
    problems, per-model for a model that's gone or whose daily quota is spent."""
    if err.kind in ("model_unavailable",):
        open_circuit(circuit_key(provider, model), err, 1800)
    elif err.kind == "quota_exhausted":
        open_circuit(circuit_key(provider, model), err, err.retry_after or 3600)
    elif err.kind == "usage_limit":
        open_circuit(circuit_key(provider), err, err.retry_after or 3600)
    elif err.kind in _CIRCUIT_SECONDS:
        open_circuit(circuit_key(provider), err)


def check_circuit(provider: str, model: str = "") -> Optional[AIError]:
    now = time.monotonic()
    for key in (circuit_key(provider), circuit_key(provider, model) if model else None):
        if not key:
            continue
        c = _circuits.get(key)
        if c is None:
            continue
        if c.until <= now:
            _circuits.pop(key, None)
            continue
        remaining = c.until - now
        e = c.error
        return AIError(
            e.kind, e.message, provider=e.provider or provider, model=e.model or model,
            status=e.status, detail=e.detail, retry_after=remaining, local=True,
        )
    return None


def close_circuits(provider: str) -> None:
    """Forget pauses for a provider — called when its key/path/settings change."""
    for key in [k for k in _circuits if k == provider or k.startswith(provider + ":")]:
        _circuits.pop(key, None)


def circuit_snapshot() -> list[dict]:
    now = time.monotonic()
    out = []
    for key, c in list(_circuits.items()):
        if c.until <= now:
            continue
        out.append({"key": key, "seconds_left": round(c.until - now), **c.error.to_dict()})
    return out

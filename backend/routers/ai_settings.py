"""
AI configuration + usage API (prefix ``/api/ai``)
=================================================
Backs Settings → AI configuration / AI modules / AI usage.

* Keys are written encrypted (``security.encrypt_secret``) to the same
  settings rows every module already reads (``gemini_api_key``,
  ``anthropic_api_key``) — one key per provider, app-wide.
* Responses only ever contain masked keys (``••••••••abcd``).
* A key is verified with a free model-list call before it's saved.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from db.connection import execute, fetch_all, fetch_one
from security import encrypt_secret
from workers import (
    ai_core, ai_modules, claude_client, claude_code_client, gemini_client,
    llm_client, ollama_client,
)
from workers.ai_core import AIError

log = logging.getLogger("eluinstnt.routers.ai_settings")

router = APIRouter(prefix="/api/ai", tags=["ai"])

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,119}$")


async def _set(key: str, value) -> None:
    await execute(
        "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = $2",
        key, value,
    )


async def _get(key: str, default=None):
    row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    val = (row or {}).get("value") if row else None
    return default if val is None else val


def _clean_key(raw: str, provider: str) -> str:
    key = (raw or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Paste an API key first.")
    if len(key) > 300 or any(c.isspace() for c in key):
        raise HTTPException(status_code=400, detail=f"That doesn't look like a {provider} API key.")
    return key


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #
async def _gemini_overview() -> dict:
    key = await gemini_client.resolve_api_key()
    tier = await gemini_client.billing_tier()
    cache = await _get("gemini_models_cache")
    return {
        "has_key": bool(key),
        "masked_key": ai_core.mask_key(key),
        "key_source": await gemini_client.key_source(),
        "tier": tier,
        "default_model": await gemini_client.resolve_default_model(),
        "preferred_model": gemini_client.PREFERRED_MODEL,
        "last_ok_at": await _get("gemini_last_ok_at"),
        "models_fetched_at": cache.get("fetched_at") if isinstance(cache, dict) else None,
        "quotas": await gemini_client.quotas(),
        "quota_status": await gemini_client.quota_status(),
        "monthly_cap_usd": await gemini_client._monthly_cap_usd(),
        "month_spend_usd": await gemini_client.get_monthly_spend_usd() if tier == "paid" else 0.0,
        "paused": [c for c in ai_core.circuit_snapshot() if c["key"].startswith("gemini")],
    }


async def _claude_overview() -> dict:
    key = await claude_client.resolve_api_key()
    return {
        "has_key": bool(key),
        "masked_key": ai_core.mask_key(key),
        "month_spend_usd": await claude_client.get_monthly_spend_usd(),
        "monthly_cap_usd": await claude_client._monthly_cap_usd(),
        "paused": [c for c in ai_core.circuit_snapshot() if c["key"].startswith("claude:") or c["key"] == "claude"],
    }


async def _ollama_overview() -> dict:
    try:
        models = await ollama_client.list_models(force=True)
    except Exception:  # noqa: BLE001
        models = []
    available = await ollama_client.is_available(force=True)
    return {"available": bool(available), "models": models}


async def _provider_ready(overview: dict) -> dict[str, tuple[bool, str]]:
    g, c, cc, o = overview["gemini"], overview["claude"], overview["claude_code"], overview["ollama"]
    return {
        "gemini": (g["has_key"], "" if g["has_key"] else "No Gemini API key."),
        "claude": (c["has_key"], "" if c["has_key"] else "No Anthropic API key."),
        "claude_code": (
            bool(cc["ready"]),
            "" if cc["ready"] else ("Claude Code CLI not installed." if not cc["installed"] else "Claude Code CLI not signed in."),
        ),
        "ollama": (o["available"], "" if o["available"] else "Ollama isn't running."),
    }


async def _modules_payload(ready: dict[str, tuple[bool, str]]) -> list[dict]:
    out = []
    for mod in ai_modules.MODULES:
        cfg = await ai_modules.get_module_config(mod["id"])
        prov = cfg["provider"]
        ok, why = ready.get(prov, (False, ""))
        problem = None
        if prov == "gemini":
            blocked = await gemini_client.model_allowed(cfg["model"])
            if blocked:
                ok, why = False, blocked.message
        paused = ai_core.check_circuit(prov, cfg["model"] or "")
        if paused:
            ok, why = False, paused.message
        if not ok:
            problem = why
        fb = cfg.get("fallback_provider") or "none"
        out.append({
            **{k: mod[k] for k in ("id", "label", "group", "description", "kind", "providers", "needs")},
            "note": mod.get("note"),
            "provider": prov,
            "model": cfg["model"],
            "models": cfg["models"],
            "fallback_provider": fb,
            "fallback_ready": ready.get(fb, (False, ""))[0] if fb != "none" else None,
            "ready": ok,
            "problem": problem,
        })
    return out


@router.get("/overview")
async def overview() -> dict:
    data = {
        "gemini": await _gemini_overview(),
        "claude": await _claude_overview(),
        "claude_code": await claude_code_client.status(),
        "ollama": await _ollama_overview(),
    }
    ready = await _provider_ready(data)
    return {
        "providers": data,
        "provider_labels": {k: v["label"] for k, v in ai_modules.PROVIDERS.items()},
        "modules": await _modules_payload(ready),
        "paused": ai_core.circuit_snapshot(),
    }


# --------------------------------------------------------------------------- #
# Gemini
# --------------------------------------------------------------------------- #
class KeyBody(BaseModel):
    api_key: str = Field(..., max_length=300)


@router.put("/gemini/key")
async def gemini_save_key(body: KeyBody) -> dict:
    key = _clean_key(body.api_key, "Gemini")
    # Verify before saving — models.list costs no generation quota.
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(f"{gemini_client._API_BASE}/models", headers={"x-goog-api-key": key},
                                 params={"pageSize": 1})
    except (httpx.TimeoutException, httpx.TransportError):
        r = None
    if r is not None and r.status_code != 200:
        err = gemini_client._error_from_response(r, model="")
        raise HTTPException(status_code=400, detail=f"Not saved: {err.message}")
    await _set("gemini_api_key", encrypt_secret(key))
    gemini_client.invalidate_settings_cache()
    ai_core.close_circuits("gemini")
    llm_client.invalidate_config_cache()
    verified = r is not None
    if verified:
        try:
            await gemini_client.list_models(force=True)
            await gemini_client._mark_ok(force=True)
        except AIError:
            pass
    return {"ok": True, "verified": verified, "masked_key": ai_core.mask_key(key),
            "detail": "Key saved and verified." if verified else "Key saved (couldn't reach Google to verify it)."}


@router.delete("/gemini/key")
async def gemini_remove_key() -> dict:
    await _set("gemini_api_key", "")
    gemini_client.invalidate_settings_cache()
    ai_core.close_circuits("gemini")
    still = await gemini_client.key_source()
    return {"ok": True, "has_key": bool(still),
            "detail": "Key removed." + (" A GEMINI_API_KEY in .env is still in use." if still == "env" else "")}


@router.post("/gemini/test")
async def gemini_test() -> dict:
    ok, detail = await gemini_client.ping()
    return {"ok": ok, "detail": detail, "last_ok_at": await _get("gemini_last_ok_at")}


class AudioTestBody(BaseModel):
    model: Optional[str] = Field(None, max_length=120)


@router.post("/gemini/test-audio")
async def gemini_test_audio(body: AudioTestBody) -> dict:
    model = (body.model or "").strip() or None
    if model and not _MODEL_RE.match(model):
        raise HTTPException(status_code=400, detail="Invalid model id.")
    with ai_core.module_context("settings_test"):
        return await gemini_client.test_audio(model)


@router.get("/gemini/models")
async def gemini_models(refresh: bool = False) -> dict:
    data = await gemini_client.list_models(force=refresh)
    q = await gemini_client.quotas()
    tier = await gemini_client.billing_tier()
    for m in data["models"]:
        m["free_quota"] = q.get(m["id"])
        m["selectable"] = bool(m["text"]) and (tier == "paid" or m["id"] in q)
    data["models"].sort(key=lambda m: (not m["selectable"], not m["text"], m["id"]))
    return data


class QuotaRow(BaseModel):
    rpm: int = Field(..., ge=0, le=100_000)
    tpm: int = Field(..., ge=0, le=100_000_000)
    rpd: int = Field(..., ge=0, le=10_000_000)


class GeminiConfigBody(BaseModel):
    tier: Optional[str] = Field(None, pattern="^(free|paid)$")
    default_model: Optional[str] = Field(None, max_length=120)
    quotas: Optional[dict[str, QuotaRow]] = None
    monthly_cap_usd: Optional[float] = Field(None, ge=0, le=100_000)


@router.put("/gemini/config")
async def gemini_config(body: GeminiConfigBody) -> dict:
    if body.tier is not None:
        await _set("gemini_billing_tier", body.tier)
    if body.quotas is not None:
        clean = {}
        for model, row in body.quotas.items():
            model = model.strip().removeprefix("models/")
            if not _MODEL_RE.match(model):
                raise HTTPException(status_code=400, detail=f"Invalid model id in quotas: {model[:40]}")
            clean[model] = row.model_dump()
        await _set("gemini_quotas", clean)
    if body.default_model is not None:
        model = body.default_model.strip()
        if model and not _MODEL_RE.match(model):
            raise HTTPException(status_code=400, detail="Invalid default model id.")
        gemini_client.invalidate_settings_cache()
        if model:
            blocked = await gemini_client.model_allowed(model)
            if blocked:
                raise HTTPException(status_code=400, detail=blocked.message)
        await _set("gemini_default_model", model or None)
    if body.monthly_cap_usd is not None:
        await _set("gemini_monthly_cap_usd", body.monthly_cap_usd)
    gemini_client.invalidate_settings_cache()
    llm_client.invalidate_config_cache()
    return await _gemini_overview()


# --------------------------------------------------------------------------- #
# Anthropic API
# --------------------------------------------------------------------------- #
@router.put("/claude/key")
async def claude_save_key(body: KeyBody) -> dict:
    key = _clean_key(body.api_key, "Anthropic")
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(claude_client.API_MODELS_URL, params={"limit": 1},
                                 headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    except (httpx.TimeoutException, httpx.TransportError):
        r = None
    if r is not None and r.status_code != 200:
        err = claude_client._error_from_status(r.status_code, r.text, "")
        raise HTTPException(status_code=400, detail=f"Not saved: {err.message}")
    await _set("anthropic_api_key", encrypt_secret(key))
    ai_core.close_circuits("claude")
    llm_client.invalidate_config_cache()
    return {"ok": True, "verified": r is not None, "masked_key": ai_core.mask_key(key),
            "detail": "Key saved and verified." if r is not None else "Key saved (couldn't reach Anthropic to verify it)."}


@router.delete("/claude/key")
async def claude_remove_key() -> dict:
    await _set("anthropic_api_key", "")
    ai_core.close_circuits("claude")
    return {"ok": True, "has_key": await claude_client.has_api_key()}


@router.post("/claude/test")
async def claude_test() -> dict:
    ok, detail = await claude_client.ping()
    return {"ok": ok, "detail": detail}


@router.get("/claude/models")
async def claude_models() -> dict:
    try:
        return {"live": True, "models": await claude_client.list_models()}
    except AIError as e:
        return {"live": False, "models": claude_client.FALLBACK_MODELS, "detail": e.message}


# --------------------------------------------------------------------------- #
# Claude Code CLI
# --------------------------------------------------------------------------- #
@router.get("/claude-code/status")
async def claude_code_status(refresh: bool = False) -> dict:
    return await claude_code_client.status(force=refresh)


class ClaudeCodeConfigBody(BaseModel):
    path: Optional[str] = Field(None, max_length=500)
    clear_path: bool = False
    timeout_sec: Optional[int] = Field(None, ge=30, le=900)


@router.put("/claude-code/config")
async def claude_code_config(body: ClaudeCodeConfigBody) -> dict:
    if body.clear_path:
        await _set("claude_code_path", None)
    elif body.path is not None:
        p = Path(body.path.strip().strip('"'))
        if not p.is_file():
            raise HTTPException(status_code=400, detail="That file doesn't exist.")
        if not p.stem.lower().startswith("claude") or p.suffix.lower() not in ("", ".exe", ".cmd"):
            raise HTTPException(status_code=400, detail="Point this at the `claude` program (claude, claude.exe or claude.cmd).")
        await _set("claude_code_path", str(p))
    if body.timeout_sec is not None:
        await _set("claude_code_timeout_sec", body.timeout_sec)
    claude_code_client.invalidate_caches()
    llm_client.invalidate_config_cache()
    return await claude_code_client.status(force=True)


class ClaudeCodeTestBody(BaseModel):
    model: Optional[str] = Field(None, max_length=40)


@router.post("/claude-code/test")
async def claude_code_test(body: ClaudeCodeTestBody) -> dict:
    with ai_core.module_context("settings_test"):
        return await claude_code_client.test_call(body.model)


# --------------------------------------------------------------------------- #
# Ollama
# --------------------------------------------------------------------------- #
@router.get("/ollama/status")
async def ollama_status() -> dict:
    return await _ollama_overview()


# --------------------------------------------------------------------------- #
# Modules
# --------------------------------------------------------------------------- #
@router.get("/modules")
async def modules() -> dict:
    data = {
        "gemini": await _gemini_overview(),
        "claude": await _claude_overview(),
        "claude_code": await claude_code_client.status(),
        "ollama": await _ollama_overview(),
    }
    return {"modules": await _modules_payload(await _provider_ready(data))}


class ModuleBody(BaseModel):
    provider: Optional[str] = Field(None, pattern="^(gemini|claude|claude_code|ollama)$")
    model: Optional[str] = Field(None, max_length=120)
    fallback_provider: Optional[str] = Field(None, pattern="^(none|gemini|claude|claude_code|ollama)$")


@router.put("/modules/{module_id}")
async def save_module(module_id: str, body: ModuleBody) -> dict:
    if module_id not in ai_modules.MODULES_BY_ID:
        raise HTTPException(status_code=404, detail="Unknown module.")
    if body.model is not None and not _MODEL_RE.match(body.model.strip()):
        raise HTTPException(status_code=400, detail="Invalid model id.")
    try:
        await ai_modules.save_module_config(
            module_id, provider=body.provider, model=body.model, fallback_provider=body.fallback_provider,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    llm_client.invalidate_config_cache(module_id)
    gemini_client.invalidate_settings_cache()
    payload = await modules()
    return next(m for m in payload["modules"] if m["id"] == module_id)


# --------------------------------------------------------------------------- #
# Usage dashboard
# --------------------------------------------------------------------------- #
_STATUS = "COALESCE(status, CASE WHEN success THEN 'ok' ELSE 'error' END)"
_C_STATUS = "COALESCE(c.status, CASE WHEN c.success THEN 'ok' ELSE 'error' END)"
_BILLING = "COALESCE(billing, 'unknown')"


def _iso(v) -> Optional[str]:
    return v.isoformat() if isinstance(v, datetime) else v


def _agg_select() -> str:
    return f"""
        COUNT(*) FILTER (WHERE {_STATUS} IN ('ok','error'))::int AS requests,
        COUNT(*) FILTER (WHERE {_STATUS} = 'ok')::int AS ok,
        COUNT(*) FILTER (WHERE {_STATUS} = 'error')::int AS failed,
        COUNT(*) FILTER (WHERE {_STATUS} = 'skipped')::int AS skipped,
        COALESCE(SUM(input_tokens), 0)::bigint AS input_tokens,
        COALESCE(SUM(output_tokens), 0)::bigint AS output_tokens,
        COALESCE(SUM(thinking_tokens), 0)::bigint AS thinking_tokens,
        COALESCE(SUM(cost_usd) FILTER (WHERE {_BILLING} = 'paid_api'), 0)::float AS est_cost_usd,
        MAX(created_at) FILTER (WHERE {_STATUS} = 'ok') AS last_ok_at,
        MAX(created_at) AS last_at
    """


def _row(r: dict) -> dict:
    out = dict(r)
    for k in ("last_ok_at", "last_at"):
        if k in out:
            out[k] = _iso(out[k])
    for k in ("input_tokens", "output_tokens", "thinking_tokens"):
        if k in out and out[k] is not None:
            out[k] = int(out[k])
    if "requests" in out:
        out["success_rate"] = round(100 * out["ok"] / out["requests"], 1) if out["requests"] else None
    return out


@router.get("/usage")
async def usage(days: int = Query(30, ge=1, le=365)) -> dict:
    since = f"created_at >= NOW() - INTERVAL '{int(days)} days'"
    totals = _row(await fetch_one(f"SELECT {_agg_select()} FROM ai_calls WHERE {since}") or {})
    today = _row(await fetch_one(f"SELECT {_agg_select()} FROM ai_calls WHERE created_at >= date_trunc('day', NOW())") or {})
    month = _row(await fetch_one(f"SELECT {_agg_select()} FROM ai_calls WHERE created_at >= date_trunc('month', NOW())") or {})
    all_time = _row(await fetch_one(f"SELECT {_agg_select()} FROM ai_calls") or {})

    daily = await fetch_all(f"""
        SELECT d::date AS day,
               COUNT(c.id) FILTER (WHERE {_C_STATUS} = 'ok')::int AS ok,
               COUNT(c.id) FILTER (WHERE {_C_STATUS} = 'error')::int AS failed,
               COUNT(c.id) FILTER (WHERE {_C_STATUS} = 'skipped')::int AS skipped
        FROM generate_series(date_trunc('day', NOW()) - INTERVAL '{int(days) - 1} days', date_trunc('day', NOW()), INTERVAL '1 day') d
        LEFT JOIN ai_calls c ON c.created_at::date = d::date
        GROUP BY d ORDER BY d
    """)
    monthly = await fetch_all(f"""
        SELECT to_char(date_trunc('month', created_at), 'YYYY-MM') AS month, {_agg_select()}
        FROM ai_calls WHERE created_at >= date_trunc('month', NOW()) - INTERVAL '11 months'
        GROUP BY 1 ORDER BY 1
    """)

    async def by(col: str) -> list[dict]:
        rows = await fetch_all(f"""
            SELECT {col} AS key, {_agg_select()}
            FROM ai_calls WHERE {since} GROUP BY 1 ORDER BY requests DESC, skipped DESC
        """)
        return [_row(r) for r in rows]

    errors = await fetch_all(f"""
        SELECT provider, model, COALESCE(error_kind, 'unknown') AS kind,
               COALESCE(error_message, 'No detail recorded.') AS message,
               COUNT(*)::int AS count, MAX(created_at) AS last_at, {_STATUS} AS status
        FROM ai_calls WHERE {since} AND {_STATUS} IN ('error', 'skipped')
        GROUP BY 1, 2, 3, 4, 7 ORDER BY last_at DESC LIMIT 12
    """)
    last_ok = await fetch_all(f"""
        SELECT provider, MAX(created_at) AS last_ok_at FROM ai_calls
        WHERE {_STATUS} = 'ok' GROUP BY provider
    """)
    return {
        "days": days,
        "totals": totals, "today": today, "month": month, "all_time": all_time,
        "daily": [{"day": r["day"].isoformat(), "ok": r["ok"], "failed": r["failed"], "skipped": r["skipped"]} for r in daily],
        "monthly": [_row(r) for r in monthly],
        "by_provider": await by("provider"),
        "by_model": await by("provider || ' · ' || model"),
        "by_module": await by("task_name"),
        "by_billing": await by(_BILLING),
        "errors": [{**dict(e), "last_at": _iso(e["last_at"])} for e in errors],
        "last_ok_by_provider": {r["provider"]: _iso(r["last_ok_at"]) for r in last_ok},
        "gemini_quota": await gemini_client.quota_status(),
        "gemini_tier": await gemini_client.billing_tier(),
        "paused": ai_core.circuit_snapshot(),
        "skipped_since_start": dict(llm_client.skipped_counts),
        "billing_labels": ai_core.BILLING_LABELS,
    }


@router.get("/usage/history")
async def usage_history(
    limit: int = Query(50, ge=1, le=200),
    before_id: Optional[int] = Query(None, ge=1),
    status: Optional[str] = Query(None, pattern="^(ok|error|skipped)$"),
    provider: Optional[str] = Query(None, pattern="^(gemini|claude|claude_code|ollama)$"),
    module: Optional[str] = Query(None, max_length=60),
) -> dict:
    where, args = [], []
    if before_id:
        args.append(before_id)
        where.append(f"id < ${len(args)}")
    if status:
        args.append(status)
        where.append(f"{_STATUS} = ${len(args)}")
    if provider:
        args.append(provider)
        where.append(f"provider = ${len(args)}")
    if module:
        args.append(module)
        where.append(f"task_name = ${len(args)}")
    args.append(limit)
    rows = await fetch_all(f"""
        SELECT id, created_at, task_name AS module, provider, model, {_STATUS} AS status,
               input_tokens, output_tokens, thinking_tokens, cost_usd::float AS cost_usd,
               cost_is_estimate, {_BILLING} AS billing, duration_ms, error_kind, error_message
        FROM ai_calls {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY id DESC LIMIT ${len(args)}
    """, *args)
    items = [{**dict(r), "created_at": _iso(r["created_at"])} for r in rows]
    return {"items": items, "next_before_id": items[-1]["id"] if len(items) == limit else None}

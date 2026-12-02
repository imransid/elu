"""
AutoPP — API router (prefix ``/api/autopp``).

All AutoPP HTTP endpoints live here; ``main.py`` mounts the router with a single
``app.include_router(autopp_router.router)`` line. Text generation flows through
``workers.llm_client`` (task ``autopp_writer``) so spend is tracked and the
monthly budget is honoured.
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from db.connection import execute, fetch_all, fetch_one
from workers import claude_client, gemini_client, llm_client
from workers.autopp import db_settings, engine, library, posters, profile

log = logging.getLogger("eluinstnt.routers.autopp")

router = APIRouter(prefix="/api/autopp", tags=["autopp"])

_VALID_POST_MODES = {"draft", "make", "zapier", "ayrshare", "official"}
_VALID_CONTENT_MODES = {"trending", "pillars"}
_VALID_GEN_MODES = {"auto", "manual"}


# --------------------------------------------------------------------------- #
# Request bodies
# --------------------------------------------------------------------------- #
class RunBody(BaseModel):
    dry_run: bool = False


class PreviewBody(BaseModel):
    n: int = 7


class WriterPatch(BaseModel):
    provider: str | None = None
    model: str | None = None


class SettingsPatch(BaseModel):
    enabled: bool | None = None
    post_time: str | None = None
    post_mode: str | None = None
    content_mode: str | None = None
    gen_mode: str | None = None
    make_webhook_url: str | None = None
    zapier_webhook_url: str | None = None
    writer: WriterPatch | None = None


class ApiKeyBody(BaseModel):
    api_key: str
    provider: str = "claude"


class TestWebhookBody(BaseModel):
    provider: str = "make"  # "make" | "zapier"


class LibraryUploadBody(BaseModel):
    posts: list[dict]


# --------------------------------------------------------------------------- #
# Writer (LLM task) config — bridges llm_client's settings keys + ai_task_config
# --------------------------------------------------------------------------- #
def _model_for_provider(cfg: dict, provider: str) -> str:
    if provider == "claude":
        return cfg["claude_model"]
    if provider == "gemini":
        return cfg["gemini_model"]
    return cfg["ollama_model"]


async def _writer_view() -> dict:
    """Active provider/model for the autopp_writer task (what llm_client uses)."""
    cfg = await llm_client.get_task_config(profile.WRITER_TASK)
    provider = cfg["provider"]
    return {"provider": provider, "model": _model_for_provider(cfg, provider)}


async def _apply_writer_patch(patch: WriterPatch) -> None:
    """Persist a writer change to BOTH the settings keys llm_client reads AND the
    ai_task_config row the AI-usage dashboard shows, then drop the 30s cache."""
    provider = patch.provider
    if provider is not None:
        provider = provider.strip().lower()
        if provider not in ("ollama", "claude", "gemini"):
            raise HTTPException(status_code=400, detail="provider must be 'ollama', 'claude', or 'gemini'")
        await db_settings.set(f"{profile.WRITER_TASK}_provider", provider)

    # Resolve the effective provider so we know which model key to write.
    current = await llm_client.get_task_config(profile.WRITER_TASK)
    eff_provider = provider or current["provider"]
    _model_key = {
        "claude": f"{profile.WRITER_TASK}_claude_model",
        "gemini": f"{profile.WRITER_TASK}_gemini_model",
        "ollama": f"{profile.WRITER_TASK}_ollama_model",
    }[eff_provider]

    if patch.model is not None:
        model = patch.model.strip()
        if not model:
            raise HTTPException(status_code=400, detail="model cannot be empty")
        await db_settings.set(_model_key, model)

    # Mirror into ai_task_config so the AI-usage screen stays consistent.
    view_model = patch.model.strip() if patch.model else _model_for_provider(current, eff_provider)
    await execute(
        """
        INSERT INTO ai_task_config (task_name, provider, model, updated_at)
        VALUES ($1, $2, $3, CURRENT_TIMESTAMP)
        ON CONFLICT (task_name)
        DO UPDATE SET provider = $2, model = $3, updated_at = CURRENT_TIMESTAMP
        """,
        profile.WRITER_TASK, eff_provider, view_model,
    )

    try:
        llm_client.invalidate_config_cache(profile.WRITER_TASK)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@router.get("/stats")
async def autopp_stats() -> dict:
    today_row = await fetch_one(
        "SELECT count(*) AS n FROM autopp_posts WHERE created_at >= date_trunc('day', now())"
    )
    total_row = await fetch_one("SELECT count(*) AS n FROM autopp_posts")
    enabled = bool(await db_settings.get("autopp_enabled"))
    post_time = str(await db_settings.get("autopp_post_time") or "09:00")
    return {
        "today": int(today_row["n"]) if today_row else 0,
        "total": int(total_row["n"]) if total_row else 0,
        "next_run": post_time if enabled else None,
        "enabled": enabled,
    }


@router.get("/posts")
async def autopp_posts(limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 100))
    rows = await fetch_all(
        """
        SELECT id, topic, status, mode, created_at, body
        FROM autopp_posts
        ORDER BY created_at DESC
        LIMIT $1
        """,
        limit,
    )
    posts = []
    for r in rows:
        body = r.get("body") or ""
        first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
        preview = first_line[:160]
        created = r.get("created_at")
        posts.append({
            "id": r["id"],
            "topic": r.get("topic"),
            "status": r.get("status"),
            "mode": r.get("mode"),
            "created_at": created.isoformat() if created else None,
            "preview": preview,
        })
    return {"posts": posts}


def _mask_url(url: str) -> str:
    """A safe preview of a webhook URL: host + a short hashed-looking tail."""
    if not url:
        return ""
    tail = url[-6:] if len(url) > 6 else url
    try:
        host = url.split("//", 1)[-1].split("/", 1)[0]
    except Exception:  # noqa: BLE001
        host = ""
    return f"{host}/…{tail}" if host else f"…{tail}"


@router.get("/settings")
async def autopp_get_settings() -> dict:
    s = await db_settings.all()
    webhook = await db_settings.make_webhook_url()
    zapier = await db_settings.zapier_webhook_url()
    return {
        "enabled": bool(s["autopp_enabled"]),
        "post_time": str(s["autopp_post_time"]),
        "post_mode": str(s["autopp_post_mode"]),
        "content_mode": str(s["autopp_content_mode"]),
        "gen_mode": str(s["autopp_gen_mode"]),
        "make_webhook_set": bool(webhook),
        "make_webhook_preview": _mask_url(webhook),
        "zapier_webhook_set": bool(zapier),
        "zapier_webhook_preview": _mask_url(zapier),
        "writer": await _writer_view(),
    }


@router.post("/settings")
async def autopp_update_settings(patch: SettingsPatch) -> dict:
    if patch.enabled is not None:
        await db_settings.set("autopp_enabled", bool(patch.enabled))

    if patch.post_time is not None:
        pt = patch.post_time.strip()
        try:
            hh, mm = pt.split(":")
            if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                raise ValueError
        except Exception:
            raise HTTPException(status_code=400, detail="post_time must be 'HH:MM'")
        await db_settings.set("autopp_post_time", f"{int(hh):02d}:{int(mm):02d}")

    if patch.post_mode is not None:
        if patch.post_mode not in _VALID_POST_MODES:
            raise HTTPException(status_code=400,
                                detail=f"post_mode must be one of {sorted(_VALID_POST_MODES)}")
        await db_settings.set("autopp_post_mode", patch.post_mode)

    if patch.content_mode is not None:
        if patch.content_mode not in _VALID_CONTENT_MODES:
            raise HTTPException(status_code=400,
                                detail=f"content_mode must be one of {sorted(_VALID_CONTENT_MODES)}")
        await db_settings.set("autopp_content_mode", patch.content_mode)

    if patch.gen_mode is not None:
        if patch.gen_mode not in _VALID_GEN_MODES:
            raise HTTPException(status_code=400,
                                detail=f"gen_mode must be one of {sorted(_VALID_GEN_MODES)}")
        await db_settings.set("autopp_gen_mode", patch.gen_mode)

    if patch.make_webhook_url is not None:
        url = patch.make_webhook_url.strip()
        # Empty string deletes/clears the webhook (falls back to env, if any).
        if url and not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400,
                                detail="Make webhook must be a URL starting with http:// or https://")
        await db_settings.set("autopp_make_webhook_url", url)

    if patch.zapier_webhook_url is not None:
        url = patch.zapier_webhook_url.strip()
        if url and not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400,
                                detail="Zapier webhook must be a URL starting with http:// or https://")
        await db_settings.set("autopp_zapier_webhook_url", url)

    if patch.writer is not None:
        await _apply_writer_patch(patch.writer)

    return await autopp_get_settings()


@router.post("/test-webhook")
async def autopp_test_webhook(body: TestWebhookBody) -> dict:
    """Fire a sample post at the configured Make/Zapier webhook so the user can
    confirm the pipe works (and see the fields parse in the tool's Test step)
    before trusting it for real posts."""
    provider = (body.provider or "make").strip().lower()
    if provider == "make":
        webhook = await db_settings.make_webhook_url()
        label = "Make.com"
    elif provider == "zapier":
        webhook = await db_settings.zapier_webhook_url()
        label = "Zapier"
    else:
        raise HTTPException(status_code=400, detail="provider must be 'make' or 'zapier'")
    if not webhook:
        raise HTTPException(status_code=400, detail=f"No {label} webhook set yet — save one first.")
    # Reuse the real posting path so a passing test means real posts will flow too.
    result = await posters.post(
        provider,
        "✅ Test post from EluInstnt AutoPP. If you see this in your Make/Zapier "
        "run, the connection works. You can ignore or delete it.",
        None,
        "",
    )
    return result


@router.post("/run")
async def autopp_run(body: RunBody) -> dict:
    """Generate one post. dry_run=True publishes/saves nothing."""
    try:
        result = await engine.run_once(dry_run=body.dry_run)
    except RuntimeError as e:
        # No candidates generated (LLM unavailable) — surface a clean 4xx-ish error.
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("[autopp] run failed")
        raise HTTPException(status_code=500, detail=f"AutoPP run failed: {e}")
    return {
        "topic": result["topic"],
        "body": result["body"],
        "image_path": result["image_path"],
        "status": result["status"],
        "post_id": result["post_id"],
        "mode": result.get("mode"),
        "engine": result.get("engine"),
        "detail": result.get("detail"),
        "error": result.get("error"),
    }


@router.get("/image")
async def autopp_image() -> Response:
    """Serve the most recently generated post image (card/pexels) for preview.

    The engine always writes to a single ``post_image.jpg`` under the output dir,
    so this serves that file. 404 when no image has been generated yet.
    """
    path = os.path.join(profile.OUTPUT_DIR, "post_image.jpg")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="No image generated yet.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/preview")
async def autopp_preview(body: PreviewBody) -> dict:
    """Generate N sample posts — no publishing, no DB writes."""
    try:
        posts = await engine.preview(body.n)
    except Exception as e:  # noqa: BLE001
        log.exception("[autopp] preview failed")
        raise HTTPException(status_code=500, detail=f"AutoPP preview failed: {e}")
    return {"posts": posts}


# --------------------------------------------------------------------------- #
# Claude API key + connection check
# --------------------------------------------------------------------------- #
# provider -> (client module, settings key for the API key, task-config model key)
_PROVIDER_KEYS = {
    "claude": (claude_client, "anthropic_api_key", "claude_model"),
    "gemini": (gemini_client, "gemini_api_key", "gemini_model"),
}


def _provider_or_400(provider: str):
    p = (provider or "claude").strip().lower()
    if p not in _PROVIDER_KEYS:
        raise HTTPException(status_code=400, detail="provider must be 'claude' or 'gemini'")
    return p


@router.post("/apikey")
async def autopp_set_api_key(body: ApiKeyBody) -> dict:
    """Store a provider's API key in settings (used app-wide, survives restarts).

    Pass an empty string to clear it (falls back to the provider's env var).
    """
    provider = _provider_or_400(body.provider)
    client, key_setting, _ = _PROVIDER_KEYS[provider]
    # Encrypt at rest — the plaintext key never touches the DB or a backup.
    from security import encrypt_secret
    await db_settings.set(key_setting, encrypt_secret((body.api_key or "").strip()))
    try:
        # Drop the writer config cache so the next call re-reads provider/key state.
        llm_client.invalidate_config_cache()
    except Exception:  # noqa: BLE001
        pass
    return {"provider": provider, "has_key": await client.has_api_key()}


@router.get("/connection")
async def autopp_connection(provider: str = "claude", test: bool = False) -> dict:
    """Report whether a provider (claude|gemini) is configured/reachable.

    ``test=false`` (default): cheap — just whether a key is present and under the
    budget cap. ``test=true``: makes a live ping to verify the key works.
    """
    provider = _provider_or_400(provider)
    client, _, model_key = _PROVIDER_KEYS[provider]

    has_key = await client.has_api_key()
    if not has_key:
        return {"provider": provider, "has_key": False, "connected": False, "detail": "No API key set."}

    if test:
        cfg = await llm_client.get_task_config(profile.WRITER_TASK)
        model = cfg[model_key]
        connected, detail = await client.ping(model)
        return {"provider": provider, "has_key": True, "connected": connected, "detail": detail, "model": model}

    available = await client.is_available()
    detail = "Key set." if available else "Key set, but monthly budget cap reached."
    return {"provider": provider, "has_key": True, "connected": available, "detail": detail}


# --------------------------------------------------------------------------- #
# Post library (manual mode source)
# --------------------------------------------------------------------------- #
@router.get("/library")
async def autopp_library_stats() -> dict:
    s = await library.stats()
    s["recent"] = await library.recent(10)
    return s


@router.post("/library/upload")
async def autopp_library_upload(body: LibraryUploadBody) -> dict:
    """Ingest a list of posts (BoltFusion JSON shape) into the manual library."""
    if not isinstance(body.posts, list) or not body.posts:
        raise HTTPException(status_code=400, detail="posts must be a non-empty list.")
    try:
        result = await library.ingest(body.posts)
    except Exception as e:  # noqa: BLE001
        log.exception("[autopp] library upload failed")
        raise HTTPException(status_code=500, detail=f"Library upload failed: {e}")
    return result

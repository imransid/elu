"""
AutoPP — orchestration (was autoPP/main.py + preview_week.py).

  run_once(dry_run)  -> generate ONE post (+image), publish via the configured
                        mode, persist a row in autopp_posts. dry_run skips both
                        publishing and the DB write and just returns the content.
  preview(n)         -> generate N sample posts (text only, no publish, no DB).
"""

from __future__ import annotations

import datetime
import logging

from db.connection import execute_returning, fetch_one
from workers import llm_client
from workers.autopp import content as content_mod
from workers.autopp import db_settings, images, library, posters, profile

log = logging.getLogger("eluinstnt.autopp.engine")


def _day_index() -> int:
    """Stable rotating index for content pillars (days since a fixed date)."""
    return (datetime.date.today() - datetime.date(2024, 1, 1)).days


async def _writer_engine_label() -> str:
    """Human-readable 'provider/model' for the audit column."""
    try:
        cfg = await llm_client.get_task_config(profile.WRITER_TASK)
        provider = cfg["provider"]
        model = cfg["claude_model"] if provider == "claude" else cfg["ollama_model"]
        return f"{provider}/{model}"
    except Exception:  # noqa: BLE001
        return "unknown"


def _first_line(text: str) -> str:
    """First non-empty line of a post body (a reasonable topic label)."""
    for ln in (text or "").splitlines():
        if ln.strip():
            return ln.strip()[:120]
    return "Library post"


async def run_once(dry_run: bool = False) -> dict:
    """Generate (auto) or fetch (manual) one post and, unless dry_run, publish
    + persist it.

    Returns: {topic, body, image_path, status, post_id, mode, engine,
              detail, error}.
    """
    day_index = _day_index()
    gen_mode = str(await db_settings.get("autopp_gen_mode") or profile.GEN_MODE_DEFAULT)
    content_mode = str(await db_settings.get("autopp_content_mode") or "trending")
    post_mode = str(await db_settings.get("autopp_post_mode") or profile.POST_MODE_DEFAULT)

    log.info("[autopp] run_once dry=%s gen_mode=%s content_mode=%s post_mode=%s",
             dry_run, gen_mode, content_mode, post_mode)

    # 1) GET TEXT — manual serves a pre-written library post; auto generates one.
    lib_id: int | None = None
    if gen_mode == "manual":
        item = await library.pick_unposted()
        if not item:
            raise RuntimeError(
                "Manual mode: no unposted library posts left. Upload a JSON in "
                "Settings or switch the source back to auto."
            )
        lib_id = item["id"]
        body = item["content"]
        topic = item.get("category") or _first_line(body)
        engine_label = "library/manual"
    else:
        engine_label = await _writer_engine_label()
        body, topic = await content_mod.generate_post(day_index, content_mode)

    # 2) IMAGE
    image_url = await images.build_image_url(topic)              # public URL (pexels)
    image_path = await images.generate_image(topic, profile.OUTPUT_DIR,  # local file
                                             post_text=body, url=image_url)

    if dry_run:
        return {
            "topic": topic, "body": body, "image_path": image_path,
            "status": "dry_run", "post_id": None, "mode": post_mode,
            "engine": engine_label, "detail": "Dry run — nothing published.",
            "error": None,
        }

    # 3) PUBLISH — wrap so a publish failure is recorded, never a hidden 500.
    try:
        result = await posters.post(post_mode, body, image_path, image_url)
    except Exception as e:  # noqa: BLE001
        result = {"status": "failed", "detail": f"Publish raised: {e}", "error": str(e)}

    status = result.get("status", "failed")
    error = result.get("error")

    # Flag the library row as sent so manual mode never re-picks it. Only on a
    # non-failed publish — a failed send should stay in the pool to retry.
    if lib_id is not None and status != "failed":
        try:
            await library.mark_posted(lib_id)
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] failed to mark library row %s posted: %s", lib_id, e)

    # 4) PERSIST
    row = await execute_returning(
        """
        INSERT INTO autopp_posts
            (topic, body, image_path, mode, status, engine, error)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING id
        """,
        topic, body, image_path, post_mode, status, engine_label, error,
    )
    post_id = row["id"] if row else None

    return {
        "topic": topic, "body": body, "image_path": image_path,
        "status": status, "post_id": post_id, "mode": post_mode,
        "engine": engine_label, "detail": result.get("detail", ""), "error": error,
    }


async def preview(n: int = 7) -> list[dict]:
    """Sample N posts for review — no publishing, no DB writes.

    In manual mode this returns unposted library rows; in auto mode it
    generates fresh candidates.
    """
    n = max(1, min(int(n), 14))
    gen_mode = str(await db_settings.get("autopp_gen_mode") or profile.GEN_MODE_DEFAULT)

    if gen_mode == "manual":
        rows = await library.recent(n * 3)
        samples = [
            {"topic": r.get("category") or "Library post", "body": r["preview"]}
            for r in rows if not r.get("posted")
        ]
        return samples[:n]

    content_mode = str(await db_settings.get("autopp_content_mode") or "trending")
    base = _day_index()
    posts: list[dict] = []
    for i in range(n):
        try:
            body, topic = await content_mod.generate_post(base + i, content_mode)
            posts.append({"topic": topic, "body": body})
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] preview sample %d failed: %s", i + 1, e)
    return posts


async def already_ran_today() -> bool:
    """True if a (non-dry) post was already created today — scheduler guard."""
    row = await fetch_one(
        "SELECT 1 AS hit FROM autopp_posts "
        "WHERE created_at >= date_trunc('day', now()) LIMIT 1"
    )
    return bool(row)

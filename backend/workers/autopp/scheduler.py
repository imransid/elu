"""
AutoPP — daily scheduler (modeled on workers/tracker.py).

A single long-lived asyncio task started on FastAPI lifespan. It wakes every
``TICK_SEC`` (so shutdown stays responsive), and once per calendar day — at or
after ``autopp_post_time`` (local time) when ``autopp_enabled`` is true — fires
``engine.run_once(dry_run=False)``.

Defensive posture, same as the reply tracker: it self-disables cleanly when
disabled or when required keys are missing — it logs and keeps looping rather
than crashing.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Optional

from workers.autopp import db_settings, engine, profile

log = logging.getLogger("eluinstnt.autopp.scheduler")

TICK_SEC = 45  # how often to re-check the clock / settings


def _parse_hhmm(value: str) -> Optional[datetime.time]:
    try:
        hh, mm = str(value).strip().split(":")
        return datetime.time(int(hh), int(mm))
    except Exception:  # noqa: BLE001
        return None


async def _mode_ready(mode: str) -> tuple[bool, str]:
    """Whether the configured publish mode has the keys it needs."""
    if mode == "draft":
        return True, ""
    if mode == "make":
        return (bool(await db_settings.make_webhook_url()), "Make.com webhook not set")
    if mode == "zapier":
        return (bool(await db_settings.zapier_webhook_url()), "Zapier webhook not set")
    if mode == "ayrshare":
        return (bool(profile.AYRSHARE_API_KEY), "AYRSHARE_API_KEY not set")
    if mode == "official":
        ok = bool(profile.LI_TOKEN and profile.LI_ORG_ID) or bool(
            profile.FB_PAGE_ID and profile.FB_PAGE_TOKEN
        )
        return ok, "LinkedIn/Meta credentials not set"
    return False, f"unknown post mode {mode!r}"


async def _due() -> tuple[bool, str]:
    """Decide whether a run should happen right now."""
    enabled = bool(await db_settings.get("autopp_enabled"))
    if not enabled:
        return False, "disabled"

    post_mode = str(await db_settings.get("autopp_post_mode") or profile.POST_MODE_DEFAULT)
    ready, why = await _mode_ready(post_mode)
    if not ready:
        return False, f"post mode '{post_mode}' not ready: {why}"

    post_time = _parse_hhmm(await db_settings.get("autopp_post_time") or "09:00")
    if post_time is None:
        return False, "invalid post_time"

    now = datetime.datetime.now()
    if now.time() < post_time:
        return False, "before post_time"

    if await engine.already_ran_today():
        return False, "already ran today"

    return True, "due"


# --------------------------------------------------------------------------- #
# Lifespan-managed background loop
# --------------------------------------------------------------------------- #
_task: Optional[asyncio.Task] = None
_last_skip_reason: Optional[str] = None


async def _loop() -> None:
    global _last_skip_reason
    log.info("[autopp.scheduler] started (tick=%ss)", TICK_SEC)
    while True:
        try:
            due, reason = await _due()
            if due:
                log.info("[autopp.scheduler] firing daily run")
                result = await engine.run_once(dry_run=False)
                log.info("[autopp.scheduler] run complete: status=%s post_id=%s",
                         result.get("status"), result.get("post_id"))
            elif reason != _last_skip_reason:
                # Only log a skip reason when it changes, to avoid log spam.
                log.debug("[autopp.scheduler] idle: %s", reason)
                _last_skip_reason = reason
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp.scheduler] tick failed: %s", e)
        try:
            await asyncio.sleep(TICK_SEC)
        except asyncio.CancelledError:
            raise


def start() -> None:
    """Start the background loop. Safe to call multiple times."""
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_loop(), name="autopp-scheduler")


def stop() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
    _task = None

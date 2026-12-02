"""
AutoPP — runtime settings stored in the shared ``settings`` table.

These are the user-editable knobs the UI writes and the engine/scheduler read.
They use the same JSONB ``settings`` table and ``INSERT ... ON CONFLICT`` upsert
pattern as the rest of the app (Quirlbot/mailer settings).
"""

from __future__ import annotations

from typing import Any

from db.connection import execute, fetch_one
from workers.autopp import profile

# settings.key -> default value (also seeded idempotently by migrations).
DEFAULTS: dict[str, Any] = {
    "autopp_enabled": False,
    "autopp_post_time": "09:00",
    "autopp_post_mode": profile.POST_MODE_DEFAULT,
    "autopp_content_mode": profile.CONTENT_MODE_DEFAULT,
    "autopp_gen_mode": profile.GEN_MODE_DEFAULT,
    "autopp_make_webhook_url": "",
    "autopp_zapier_webhook_url": "",
}


async def get(key: str) -> Any:
    """Read one autopp setting, falling back to its built-in default."""
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001 — DB not ready yet, etc.
        return DEFAULTS.get(key)
    if not row or row.get("value") is None:
        return DEFAULTS.get(key)
    return row["value"]


async def set(key: str, value: Any) -> None:
    """Upsert one autopp setting (JSONB value)."""
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        key,
        value,
    )


async def all() -> dict[str, Any]:
    """Return every autopp setting (with defaults applied)."""
    return {k: await get(k) for k in DEFAULTS}


async def make_webhook_url() -> str:
    """Effective Make.com webhook URL: the UI-set DB value wins, then the
    ``MAKE_WEBHOOK_URL`` env var. Empty string means 'not configured'."""
    val = await get("autopp_make_webhook_url")
    url = str(val).strip() if val else ""
    return url or (profile.MAKE_WEBHOOK_URL or "")


async def zapier_webhook_url() -> str:
    """Zapier 'Catch Hook' URL set in the UI. Empty string means 'not configured'.
    Mechanically identical to the Make webhook (we POST the same JSON body)."""
    val = await get("autopp_zapier_webhook_url")
    return str(val).strip() if val else ""

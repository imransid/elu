"""
AutoPP — pre-written post library (manual mode source).

Stores ready-to-publish posts (e.g. the BoltFusion 100-posts JSON) in the
``autopp_library`` table. In manual mode the engine pulls a random row where
``posted = FALSE``, publishes it, and calls :func:`mark_posted` so the same
post is never sent twice.

Upload shape (one item) — matches the BoltFusion JSON exactly, but every field
except ``content`` is optional::

    {"id": 1, "content": "...", "format": "text",
     "posted": "no", "category": "Technical Education"}
"""

from __future__ import annotations

import logging

from db.connection import execute, fetch_all, fetch_one

log = logging.getLogger("eluinstnt.autopp.library")


def _truthy(value) -> bool:
    """Coerce the JSON ``posted`` field ('yes'/'no'/true/...) to a bool."""
    return str(value).strip().lower() in ("yes", "true", "1", "y")


async def ingest(items: list[dict]) -> dict:
    """Insert a list of post dicts into the library (dedupe by content).

    Returns the post-import stats plus ``added`` / ``skipped`` counts.
    """
    added = 0
    skipped = 0
    for it in items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        content = str(it.get("content") or "").strip()
        if not content:
            skipped += 1
            continue
        # Skip exact-duplicate content so re-uploading the same file is a no-op.
        existing = await fetch_one(
            "SELECT id FROM autopp_library WHERE content = $1", content
        )
        if existing:
            skipped += 1
            continue
        ext_id = it.get("id")
        try:
            ext_id = int(ext_id) if ext_id is not None else None
        except (TypeError, ValueError):
            ext_id = None
        await execute(
            """
            INSERT INTO autopp_library (ext_id, content, category, format, posted)
            VALUES ($1, $2, $3, $4, $5)
            """,
            ext_id,
            content,
            (str(it.get("category")).strip() if it.get("category") else None),
            (str(it.get("format")).strip() if it.get("format") else "text"),
            _truthy(it.get("posted", "no")),
        )
        added += 1
    log.info("[autopp.library] ingest: added=%d skipped=%d", added, skipped)
    out = await stats()
    out.update({"added": added, "skipped": skipped})
    return out


async def pick_unposted() -> dict | None:
    """Pick one random not-yet-posted library row, or None if the pool is dry."""
    row = await fetch_one(
        """
        SELECT id, ext_id, content, category
        FROM autopp_library
        WHERE posted = FALSE
        ORDER BY random()
        LIMIT 1
        """
    )
    return dict(row) if row else None


async def mark_posted(lib_id: int) -> None:
    """Flag a library row as sent so it is never picked again."""
    await execute(
        "UPDATE autopp_library SET posted = TRUE, posted_at = CURRENT_TIMESTAMP WHERE id = $1",
        lib_id,
    )


async def stats() -> dict:
    """Return {total, posted, remaining} counts for the dashboard/settings UI."""
    total_row = await fetch_one("SELECT count(*) AS n FROM autopp_library")
    posted_row = await fetch_one(
        "SELECT count(*) AS n FROM autopp_library WHERE posted = TRUE"
    )
    total = int(total_row["n"]) if total_row else 0
    posted = int(posted_row["n"]) if posted_row else 0
    return {"total": total, "posted": posted, "remaining": total - posted}


async def recent(limit: int = 10) -> list[dict]:
    """Most recently added library rows (for an optional preview list)."""
    limit = max(1, min(int(limit), 50))
    rows = await fetch_all(
        """
        SELECT id, ext_id, category, posted, posted_at, created_at,
               left(content, 160) AS preview
        FROM autopp_library
        ORDER BY created_at DESC
        LIMIT $1
        """,
        limit,
    )
    return [dict(r) for r in rows]

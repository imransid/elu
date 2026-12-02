"""
EluInstnt — shared daily send quota (ONE source of truth)
=========================================================
Three different code paths send mail: the bulk sender (bulk_sender.py), the
status-modal bulk sender (bulk_status_sender.py), and the follow-up scheduler
(sequences.py). Each used to enforce ``daily_send_limit`` with its OWN
``COUNT(*) FROM emails WHERE sent_at::date = today`` query. Three independent
counters means each could send up to the full limit on its own, so together
they could send ~2-3x the cap in a day (a deliverability / blacklist risk).

This module makes the ``send_counters`` table the single authoritative counter
that ALL senders reserve against, race-free. A conditional ``UPDATE`` takes a
row lock and re-checks ``sent < limit`` under it, so two concurrent senders can
never both slip past a near-full limit. Reserve BEFORE sending; release only if
the send didn't actually happen.
"""

from __future__ import annotations

import logging

from db.connection import execute, fetch_one

log = logging.getLogger("eluinstnt.send_quota")


async def _setting_int(key: str, default: int) -> int:
    row = await fetch_one("SELECT value FROM settings WHERE key=$1", key)
    try:
        return int(row["value"]) if row and row.get("value") is not None else default
    except (TypeError, ValueError):
        return default


async def _setting_bool(key: str, default: bool) -> bool:
    row = await fetch_one("SELECT value FROM settings WHERE key=$1", key)
    if not row or row.get("value") is None:
        return default
    return str(row["value"]).strip().lower() in ("1", "true", "yes", "on")


async def daily_limit() -> int:
    """The effective daily send cap. Normally ``daily_send_limit`` (default 100),
    but with warmup on (default) a NEW sender is ramped: cap =
    min(daily_send_limit, warmup_base + warmup_step * days_since_first_send). A fresh
    Gmail blasting 100 cold emails on day one gets every reply metric filtered no
    matter how good the copy is; the ramp protects the sending reputation for free.
    For an established sender the first send is far in the past, so the ramp exceeds
    the configured cap and this is a no-op."""
    configured = await _setting_int("daily_send_limit", 100)
    if not await _setting_bool("warmup_enabled", True):
        return configured
    base = await _setting_int("warmup_base", 20)
    step = await _setting_int("warmup_step", 5)
    days = 0
    try:
        row = await fetch_one(
            "SELECT (CURRENT_DATE - MIN(sent_at)::date) AS days "
            "FROM emails WHERE sent_at IS NOT NULL"
        )
        if row and row.get("days") is not None:
            days = max(0, int(row["days"]))
    except Exception as e:  # noqa: BLE001
        log.debug("[quota] warmup day lookup failed: %s", e)
    ramp = base + step * days
    return max(1, min(configured, ramp))


async def remaining() -> int:
    """How many sends are left in today's shared quota (never negative). Reads
    the authoritative ``send_counters`` row so every sender agrees on the count."""
    limit = await daily_limit()
    row = await fetch_one("SELECT sent FROM send_counters WHERE day = CURRENT_DATE")
    used = int(row["sent"]) if row and row.get("sent") is not None else 0
    return max(0, limit - used)


async def reserve_send_slot() -> bool:
    """Atomically claim ONE send from today's quota — race-free across all senders.
    True => you own a slot and may send; False => the daily limit is reached
    (do NOT send). Seed today's row first so a MISSING row isn't misread as full."""
    limit = await daily_limit()
    await execute(
        "INSERT INTO send_counters (day, sent) VALUES (CURRENT_DATE, 0) "
        "ON CONFLICT (day) DO NOTHING"
    )
    row = await fetch_one(
        "UPDATE send_counters SET sent = sent + 1 "
        "WHERE day = CURRENT_DATE AND sent < $1 RETURNING sent",
        limit,
    )
    return row is not None


async def release_send_slot() -> None:
    """Give a reserved slot back when the send didn't actually happen (a failed
    send must not consume the quota). Never raises."""
    try:
        await execute(
            "UPDATE send_counters SET sent = GREATEST(0, sent - 1) WHERE day = CURRENT_DATE"
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[quota] release send slot failed: %s", e)

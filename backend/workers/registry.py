"""
Process-local registry of running pipeline tasks so /cancel can actually
stop work in flight (not just flip a DB status).

Only one uvicorn worker is spawned for this desktop app, so a simple
in-process dict is safe. If we ever horizontally scale, swap this for
Redis + a pub/sub cancel channel.
"""

from __future__ import annotations

import asyncio
from typing import Dict


_tasks: Dict[int, asyncio.Task] = {}


def register(run_id: int, task: asyncio.Task) -> None:
    _tasks[run_id] = task
    task.add_done_callback(lambda _t: _tasks.pop(run_id, None))


def get(run_id: int) -> asyncio.Task | None:
    return _tasks.get(run_id)


def cancel(run_id: int) -> bool:
    """Request cancellation. Returns True if a task was running."""
    task = _tasks.get(run_id)
    if not task or task.done():
        return False
    task.cancel()
    return True


def cancel_all() -> None:
    """Best-effort cancel everything (used on app shutdown)."""
    for t in list(_tasks.values()):
        if not t.done():
            t.cancel()
    _tasks.clear()


def active_run_ids() -> list[int]:
    return [rid for rid, t in _tasks.items() if not t.done()]

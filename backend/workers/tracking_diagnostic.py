"""
EluInstnt — Tracking diagnostic
=================================
Thin health-probe layer over the existing tracker + sender modules.
The "Tracking" panel in the Bulk Send modal calls into here to verify
that opens, replies, and SMTP delivery are all wired correctly BEFORE
the user pulls the trigger on a 500-email blast.

Public surface:
    run_full_diagnostic()  — checks SMTP / pixel / IMAP, returns one
                             record per probe with ok/latencyMs/message
    repair()               — best-effort restart of the IMAP poller

We deliberately do NOT raise on probe failure — the caller wants the
status of every probe, even the ones that failed, so it can render
green/yellow/red dots accordingly.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

import aioimaplib

from db.connection import fetch_one
from workers import email_accounts, sender, tracker

log = logging.getLogger("eluinstnt.tracking_diag")


# --------------------------------------------------------------------------- #
# Individual probes
# --------------------------------------------------------------------------- #

async def _probe_smtp(account_id: int = 0) -> dict:
    """Is SMTP configured AND able to authenticate?

    We don't actually send anything — we open a connection, STARTTLS,
    auth, then quit. Total round-trip is usually ~600-1500ms against
    Gmail. Anything > 5s and Gmail is likely throttling the IP, which
    matters because the bulk loop will hit the same throttle.

    ``account_id`` 0 probes the .env Default; otherwise that saved account.
    """
    try:
        cfg = await email_accounts.resolve_smtp_cfg(account_id)
    except sender.SenderNotConfigured:
        return {
            "name": "smtp",
            "ok": False,
            "message": "SMTP not configured. Set GMAIL_EMAIL and GMAIL_APP_PASSWORD in .env.",
        }
    except ValueError as e:
        return {"name": "smtp", "ok": False, "message": str(e)}
    use_ssl = bool(cfg.get("use_ssl"))
    t0 = time.perf_counter()
    try:
        import aiosmtplib
        client = aiosmtplib.SMTP(
            hostname=cfg["host"], port=cfg["port"],
            use_tls=use_ssl, start_tls=not use_ssl, timeout=10.0,
        )
        await client.connect()
        await client.login(cfg["email"], cfg["password"])
        await client.quit()
        return {
            "name": "smtp",
            "ok": True,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "message": f"Authenticated as {cfg['email']}",
        }
    except Exception as e:  # noqa: BLE001
        return {
            "name": "smtp", "ok": False,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "message": f"SMTP login failed: {e}",
        }


async def _probe_pixel() -> dict:
    """Is the open-tracking pixel reachable from the public URL?

    For a local-only Electron app the "public" URL is usually
    http://127.0.0.1:8000 — which only Gmail-on-the-same-machine can
    reach. That's a footgun: opens won't be tracked from real
    recipients. We surface it as a yellow warning rather than a hard
    fail, because some users genuinely do test locally.
    """
    base = os.getenv("PUBLIC_TRACKING_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    is_local = (
        "localhost" in base
        or "127.0.0.1" in base
        or base.endswith(":8000")
    )

    # Hit the pixel route ourselves to make sure it actually serves. A
    # 200 response with image/gif media type is what we expect.
    def fetch_pixel() -> tuple[int, str]:
        import urllib.request
        req = urllib.request.Request(f"{base}/t/__health_probe__.gif")
        with urllib.request.urlopen(req, timeout=4) as resp:  # noqa: S310
            return resp.status, resp.headers.get("content-type", "")

    t0 = time.perf_counter()
    try:
        # In a worker thread: the base is usually this very server, and a
        # blocking call on the event loop would wait on itself until timeout.
        status_code, content_type = await asyncio.to_thread(fetch_pixel)
        ok = status_code == 200 and "image" in content_type
        latency = int((time.perf_counter() - t0) * 1000)
        if not ok:
            return {
                "name": "pixel", "ok": False, "latency_ms": latency,
                "message": f"Unexpected response: {status_code}",
            }
        if is_local:
            return {
                "name": "pixel", "ok": False, "warn": True, "latency_ms": latency,
                "message": (
                    f"Pixel served from {base} — only reachable on this machine. "
                    "Set PUBLIC_TRACKING_BASE_URL to a public URL (or ngrok tunnel) "
                    "to capture opens from real recipients."
                ),
            }
        return {
            "name": "pixel", "ok": True, "latency_ms": latency,
            "message": f"Reachable at {base}/t/...",
        }
    except Exception as e:  # noqa: BLE001
        return {
            "name": "pixel", "ok": False,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "message": f"Pixel endpoint unreachable: {e}",
        }


async def _probe_imap(account_id: int = 0) -> dict:
    """Is reply-detection running AND able to authenticate to IMAP?"""
    if account_id:
        # The reply poller only watches the .env Default inbox.
        return {
            "name": "imap", "ok": False, "warn": True,
            "message": (
                "Automatic reply detection only watches the Default (.env) inbox — "
                "replies to this account won't be logged automatically."
            ),
        }
    cfg = tracker._imap_config()  # noqa: SLF001
    if not cfg:
        return {
            "name": "imap", "ok": False,
            "message": "IMAP not configured (same creds as SMTP).",
        }

    # Is the long-lived poller actually alive? If not, the user can hit
    # the Repair button to restart it without bouncing the backend.
    poller_alive = bool(tracker._task and not tracker._task.done())  # noqa: SLF001

    t0 = time.perf_counter()
    try:
        client = aioimaplib.IMAP4_SSL(host=cfg["host"], port=cfg["port"], timeout=10)
        await client.wait_hello_from_server()
        await client.login(cfg["email"], cfg["password"])
        await client.select("INBOX")
        await client.logout()
    except Exception as e:  # noqa: BLE001
        return {
            "name": "imap", "ok": False,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "poller_alive": poller_alive,
            "message": f"IMAP login failed: {e}",
        }

    latency = int((time.perf_counter() - t0) * 1000)
    if not poller_alive:
        return {
            "name": "imap", "ok": False, "warn": True, "latency_ms": latency,
            "poller_alive": False,
            "message": "IMAP authenticated, but the reply-poller isn't running. Click Repair.",
        }
    return {
        "name": "imap", "ok": True, "latency_ms": latency,
        "poller_alive": True,
        "message": f"Authenticated; poller running.",
    }


# --------------------------------------------------------------------------- #
# Aggregate
# --------------------------------------------------------------------------- #

async def run_full_diagnostic(account_id: int = 0) -> dict[str, Any]:
    """Run all three probes in parallel and roll up an overall status.

    ``account_id`` picks the sending account to probe (0 = .env Default).
    For a saved account only SMTP can make the status "down" — reply
    detection never covers it, which shouldn't block sending.

    Returns:
        {
          status: "healthy" | "degraded" | "down",
          probes: [{name, ok, latency_ms, message, ...}, ...],
          checked_at: <unix ts>,
        }
    """
    probes = await asyncio.gather(
        _probe_smtp(account_id),
        _probe_pixel(),
        _probe_imap(account_id),
        return_exceptions=False,
    )

    # SMTP failing means we literally can't send — that's "down".
    # Pixel/IMAP failing means we send but lose visibility — "degraded".
    smtp_ok = next(p for p in probes if p["name"] == "smtp")["ok"]
    visibility_failures = sum(
        1 for p in probes
        if p["name"] in ("pixel", "imap") and not p["ok"]
    )

    if not smtp_ok:
        status = "down"
    elif visibility_failures >= 2 and not account_id:
        status = "down"
    elif visibility_failures == 1:
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "checked_at": time.time(),
        "probes": probes,
    }


# --------------------------------------------------------------------------- #
# Repair — best-effort restart of the IMAP poller
# --------------------------------------------------------------------------- #

def repair() -> dict:
    """Idempotent: starts the IMAP poller if it's not already alive.
    The caller (POST /api/tracking/repair) typically follows this with
    another diagnostic so the UI can render the new state."""
    was_alive = bool(tracker._task and not tracker._task.done())  # noqa: SLF001
    tracker.start()
    is_alive = bool(tracker._task and not tracker._task.done())  # noqa: SLF001
    return {
        "was_alive": was_alive,
        "is_alive": is_alive,
        "action": "no-op" if was_alive else "started",
    }

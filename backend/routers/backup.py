"""
Backup & Restore — whole-database export/import (prefix ``/api/backup``).

Uses PostgreSQL's own ``pg_dump`` / ``pg_restore`` tools for a full-fidelity
backup of every table (schema + data), in the compressed custom format.

  GET  /api/backup/status   -> are the pg tools available + DB target
  GET  /api/backup/export   -> stream a ``*.dump`` backup file to download
  POST /api/backup/import   -> restore from an uploaded ``*.dump`` (DESTRUCTIVE)

Security note: the backup contains the ``settings`` table, where API keys are
stored ENCRYPTED (see ``security.py``). The master key lives outside the DB and
is never included in a backup, so an exported file is safe to store elsewhere —
the keys in it can only be decrypted on a machine that holds the same key.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from datetime import datetime

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

import security

log = logging.getLogger("eluinstnt.routers.backup")

router = APIRouter(prefix="/api/backup", tags=["backup"])

_DEFAULT_DB_URL = "postgresql://postgres@localhost:5432/eluinstnt"


def _db_url() -> str:
    return os.getenv("DATABASE_URL", _DEFAULT_DB_URL)


def _safe_target() -> str:
    """DB name only — never expose a URL that may carry a password."""
    url = _db_url()
    try:
        return url.rsplit("/", 1)[-1].split("?")[0] or "database"
    except Exception:  # noqa: BLE001
        return "database"


async def _run(cmd: list[str]) -> tuple[int, str]:
    """Run a subprocess, returning (returncode, stderr_text)."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    return proc.returncode or 0, (err or b"").decode(errors="replace")


def _cleanup(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


@router.get("/status")
async def backup_status() -> dict:
    return {
        "pg_dump": bool(shutil.which("pg_dump")),
        "pg_restore": bool(shutil.which("pg_restore")),
        "target": _safe_target(),
    }


@router.get("/export")
async def backup_export() -> FileResponse:
    """Produce a full ``pg_dump`` (custom format) and stream it as a download."""
    if not shutil.which("pg_dump"):
        raise HTTPException(status_code=503, detail="pg_dump is not installed on the server.")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fd, tmp = tempfile.mkstemp(prefix="elu_backup_", suffix=".dump")
    os.close(fd)

    code, err = await _run([
        "pg_dump", "--format=custom", "--no-owner", "--no-privileges",
        "--dbname", _db_url(), "--file", tmp,
    ])
    if code != 0:
        _cleanup(tmp)
        log.error("[backup] pg_dump failed: %s", err)
        raise HTTPException(status_code=500, detail=f"pg_dump failed: {err[:500]}")

    filename = f"eluinstnt_backup_{ts}.dump"
    return FileResponse(
        tmp,
        media_type="application/octet-stream",
        filename=filename,
        background=BackgroundTask(_cleanup, tmp),
    )


@router.post("/import")
async def backup_import(file: UploadFile = File(...)) -> dict:
    """Restore the database from an uploaded ``pg_dump`` custom-format file.

    DESTRUCTIVE: existing objects are dropped (``--clean --if-exists``) and
    recreated from the backup. Restarting the app afterwards is recommended.
    """
    if not shutil.which("pg_restore"):
        raise HTTPException(status_code=503, detail="pg_restore is not installed on the server.")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded backup file is empty.")

    fd, tmp = tempfile.mkstemp(prefix="elu_restore_", suffix=".dump")
    os.close(fd)
    try:
        with open(tmp, "wb") as f:
            f.write(data)

        code, err = await _run([
            "pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges",
            "--dbname", _db_url(), tmp,
        ])
        # pg_restore exits non-zero on benign warnings too (e.g. "does not exist,
        # skipping" from --clean on a fresh DB). Only treat it as a hard failure
        # when stderr actually contains an ERROR line.
        fatal = code != 0 and any(
            ln.strip().lower().startswith("pg_restore: error")
            for ln in err.splitlines()
        )
        if fatal:
            log.error("[backup] pg_restore failed: %s", err)
            raise HTTPException(status_code=500, detail=f"Restore failed: {err[:800]}")

        return {
            "status": "ok",
            "detail": "Database restored. Restart the app to be safe.",
            "warnings": err[:800] if err.strip() else None,
        }
    finally:
        _cleanup(tmp)


# --------------------------------------------------------------------------- #
# Encryption master key — back it up separately from the DB. Without it the
# encrypted API keys in a backup can't be decrypted (by design).
# --------------------------------------------------------------------------- #
@router.get("/key/status")
async def key_status() -> dict:
    return {"has_key": security.has_master_key(), "source": security.key_source()}


@router.get("/key/export")
async def key_export() -> Response:
    """Download the raw master key so it can be stored somewhere safe."""
    try:
        raw = security.export_master_key()
    except Exception as e:  # noqa: BLE001
        log.error("[backup] key export failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Could not export encryption key: {e}")
    return Response(
        content=raw,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="eluinstnt_secret.key"'},
    )


@router.post("/key/import")
async def key_import(file: UploadFile = File(...)) -> dict:
    """Install an uploaded master key (e.g. restoring on a new machine)."""
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded key file is empty.")
    try:
        security.import_master_key(data)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Not a valid encryption key: {e}")
    return {
        "status": "ok",
        "detail": "Encryption key imported. Encrypted values now use this key.",
    }

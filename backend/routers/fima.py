"""
FIMA — AI UI/UX design assistant. API router (prefix ``/api/fima``).

Phase 1: input upload + storage only (no AI yet). A "run" holds free-text notes,
an output mode, and uploaded inputs (screenshots on disk, HTML/CSS/other files
with extracted text). Plus the dedicated ``fima_engine`` setting (Convinea /
API) so the engine pill works; generation lands in a later phase.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from datetime import datetime, date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from db.connection import fetch_all, fetch_one, execute
from workers import fima_store
from workers import fima as fima_worker
from workers import fima_agent
from workers import fima_op
from workers import fima_render
from workers import fima_import
from workers import fima_zip
from workers import fima_figma
from workers import fima_projects
from workers import fima_github
from workers import fima_playbook

log = logging.getLogger("eluinstnt.routers.fima")

async def _use_configured_model() -> None:
    """Point FIMA's API engine at the model chosen in Settings → AI modules."""
    await fima_worker.refresh_api_model()


router = APIRouter(prefix="/api/fima", tags=["fima"], dependencies=[Depends(_use_configured_model)])

VALID_MODES = ("html", "prompt", "nextjs")
VALID_ENGINES = ("api", "claude_code")
_ENGINE_KEY = "fima_engine"
_DEFAULT_ENGINE = "claude_code"


def _ser(row: Optional[dict]) -> Optional[dict]:
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        out[k] = v.isoformat() if isinstance(v, (datetime, date)) else v
    return out


def _ser_all(rows: list) -> list:
    return [_ser(r) for r in rows]


# ============================ ENGINE ============================ #

class EngineBody(BaseModel):
    engine: str


async def _get_engine() -> str:
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _ENGINE_KEY)
    except Exception:  # noqa: BLE001
        row = None
    val = (row or {}).get("value") if row else None
    return val if val in VALID_ENGINES else _DEFAULT_ENGINE


@router.get("/engine")
async def get_engine():
    """Which engine FIMA uses + whether each option is usable (for the pill)."""
    from workers import freezoner_cc, claude_client
    return {
        "engine": await _get_engine(),
        "claude_code_available": freezoner_cc.is_available(),
        "api_key_set": await claude_client.has_api_key(),
        "options": list(VALID_ENGINES),
    }


@router.put("/engine")
async def set_engine(body: EngineBody):
    engine = (body.engine or "").strip()
    if engine not in VALID_ENGINES:
        raise HTTPException(status_code=400, detail=f"engine must be one of {list(VALID_ENGINES)}")
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        _ENGINE_KEY, engine,
    )
    return await get_engine()


# ============================ DESIGN PLAYBOOK ============================ #
# FIMA's editable design knowledge, injected into every generation.

class PlaybookBody(BaseModel):
    playbook: str = Field(..., max_length=40000)


@router.get("/playbook")
async def get_playbook():
    return {
        "playbook": await fima_playbook.get_playbook(),
        "default": fima_playbook.DEFAULT_PLAYBOOK,
        "customized": await fima_playbook.is_customized(),
    }


@router.put("/playbook")
async def put_playbook(body: PlaybookBody):
    if not body.playbook.strip():
        raise HTTPException(status_code=400, detail="Playbook can't be empty (use reset for the default).")
    await fima_playbook.save_playbook(body.playbook)
    return await get_playbook()


@router.post("/playbook/reset")
async def reset_playbook():
    await fima_playbook.reset_playbook()
    return await get_playbook()


# ============================ RUNS ============================ #

class RunCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    output_mode: Optional[str] = None
    notes: Optional[str] = None


class RunPatch(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    output_mode: Optional[str] = None
    notes: Optional[str] = None


@router.get("/runs")
async def list_runs():
    rows = await fetch_all(
        """
        SELECT r.*,
               (SELECT COUNT(*)::int FROM fima_inputs WHERE run_id = r.id) AS input_count
        FROM fima_runs r
        ORDER BY r.updated_at DESC, r.id DESC
        """
    )
    return {"runs": _ser_all(rows)}


@router.post("/runs")
async def create_run(body: RunCreate):
    mode = body.output_mode if body.output_mode in VALID_MODES else "html"
    row = await fetch_one(
        """
        INSERT INTO fima_runs (title, output_mode, notes)
        VALUES ($1, $2, $3) RETURNING *
        """,
        (body.title or "Untitled").strip() or "Untitled",
        mode,
        body.notes,
    )
    return {"run": _ser(row)}


class QuickBody(BaseModel):
    item: str = Field(..., max_length=200)
    platform: Optional[str] = "web"
    mode: Optional[str] = "flow"  # 'flow' (full multi-screen set) | 'single'


@router.post("/runs/quick")
async def quick_generate(body: QuickBody):
    """Quick Generate: an ITEM + PLATFORM produces a finished design in FIMA's
    fixed house style. ``mode='flow'`` (default) plans the COMPLETE screen set
    and assembles them into one shared artboard; ``mode='single'`` builds one
    screen. Either way it creates a NEW run (never overwrites an existing one)
    and kicks off the same background build/screenshot/fix loop, so every
    existing feature works on the result. Poll ``/runs/{id}/messages``."""
    item = (body.item or "").strip() or "product page"  # vague -> infer, never block
    platform = fima_worker.quick_platform(body.platform)
    mode = "single" if (body.mode or "").strip().lower() == "single" else "flow"
    if mode == "flow":
        title = f"{item} flow · {platform}"[:200]
        notes = (
            f"Quick Generate flow: the full {item} screen set for {platform}, in "
            "FIMA's monochrome house style."
        )
        msg = f"Quick generate the full {item} flow for {platform}."
    else:
        title = f"{item} · {platform}"[:200]
        notes = (
            f"Quick Generate: a {item} screen for {platform}, in FIMA's monochrome "
            "house style."
        )
        msg = f"Quick generate a {item} screen for {platform}."
    run = await fetch_one(
        """
        INSERT INTO fima_runs (title, output_mode, notes)
        VALUES ($1, 'html', $2) RETURNING *
        """,
        title, notes,
    )
    run_id = run["id"]
    await fima_agent.add_message(run_id, "user", content=msg)
    fima_agent.start_turn(
        run_id, msg, False, quick={"item": item, "platform": platform, "mode": mode}
    )
    return {"run": _ser(run), "status": "running"}


class FimaOpBody(BaseModel):
    figma_url: str = Field(..., max_length=2000)
    node_id: Optional[str] = ""
    platform: str = "web"            # 'web' | 'mobile'
    target: str = "nextjs"           # framework key valid for the platform
    figma_token: Optional[str] = None
    faithful: bool = False           # deterministic exact transcription (no LLM)
    refresh: bool = False            # bypass the disk cache and re-fetch from Figma
    pixel_perfect: bool = False      # strict web-build verify: tighter diff, higher bar, more passes
    figma_mcp: bool = False          # enrich the build with Figma MCP tokens + Code-Connect components
    title: Optional[str] = Field(None, max_length=200)


# Faithful mode targets (deterministic transpiler): web react/html, mobile RN.
_FAITHFUL_TARGETS = {"web": ("react", "html"), "mobile": ("react_native",)}


@router.post("/runs/fimaop")
async def fimaop_run(body: FimaOpBody):
    """FimaOP: turn a Figma link into a runnable project. Default = the staged
    acquire -> plan -> build -> visual-verify pipeline (Opus). ``faithful=True`` =
    a deterministic 1:1 transcription (no LLM, no diff loop): pixel-accurate,
    absolute layout, not responsive. Creates a NEW run; poll /runs/{id}/messages."""
    platform = (body.platform or "").strip().lower()
    target = (body.target or "").strip()
    if platform not in ("web", "mobile"):
        raise HTTPException(status_code=400, detail="platform must be 'web' or 'mobile'")
    if body.faithful:
        if target not in _FAITHFUL_TARGETS.get(platform, ()):
            raise HTTPException(
                status_code=400,
                detail=f"faithful {platform} target must be one of {list(_FAITHFUL_TARGETS.get(platform, ()))}")
        label = {"react": "React", "html": "HTML", "react_native": "React Native"}.get(target, target)
    else:
        if not fima_op.is_valid_target(platform, target):
            valid = [k for k, v in fima_op.TARGETS.items() if v["platform"] == platform]
            raise HTTPException(status_code=400, detail=f"target for {platform} must be one of {valid}")
        label = fima_op.TARGETS[target]["label"]
    if not (body.figma_url or "").strip():
        raise HTTPException(status_code=400, detail="Paste a Figma link.")
    if not (body.figma_token or "").strip() and not await fima_figma.has_token():
        raise HTTPException(status_code=400, detail="Add your Figma token (none is saved yet).")

    mode_word = "faithful" if body.faithful else "project"
    title = (body.title or f"{label} from Figma").strip()[:200] or f"{label} from Figma"
    notes = f"FimaOP ({'faithful/exact' if body.faithful else 'build'}): {label} from Figma ({platform})."
    run = await fetch_one(
        "INSERT INTO fima_runs (title, output_mode, notes) VALUES ($1, 'html', $2) RETURNING *",
        title, notes,
    )
    run_id = run["id"]
    await fima_agent.add_message(
        run_id, "user",
        content=f"FimaOP ({mode_word}): build a {label} {'transcription' if body.faithful else 'project'} from this Figma frame.")
    fima_agent.start_fimaop(run_id, {
        "figma_url": body.figma_url,
        "node_id": body.node_id or "",
        "platform": platform,
        "target": target,
        "figma_token": body.figma_token,
        "faithful": body.faithful,
        "refresh": body.refresh,
        "pixel_perfect": body.pixel_perfect,
        "figma_mcp": body.figma_mcp,
    })
    return {"run": _ser(run), "status": "running"}


@router.post("/runs/fimaop-bundle")
async def fimaop_bundle(file: UploadFile = File(...), platform: str = Form("web"), target: str = Form("react")):
    """FimaOP from an UPLOADED export bundle (plugin .fimaop.json or a .fig decoded
    client-side). NO Figma API, NO token, no rate limit — runs the deterministic
    faithful transpiler on the bundle. Creates a NEW run; poll /runs/{id}/messages."""
    import json as _json
    platform = (platform or "").strip().lower()
    target = (target or "").strip()
    valid = {"web": ("react", "html"), "mobile": ("react_native",)}.get(platform, ())
    if target not in valid:
        raise HTTPException(status_code=400, detail=f"faithful {platform} target must be one of {list(valid)}")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(raw) > 80 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Bundle too large (max 80MB).")
    try:
        bundle = _json.loads(raw.decode("utf-8", "ignore"))
    except Exception:
        raise HTTPException(status_code=400, detail="Couldn't parse the bundle JSON.")
    if not isinstance(bundle, dict) or bundle.get("schema") != "fimaop-export-v1" or not (bundle.get("frames") or bundle.get("screens")):
        raise HTTPException(status_code=400, detail="Not a fimaop-export-v1 bundle (expected schema + frames or screens).")

    label = {"react": "React", "html": "HTML", "react_native": "React Native"}.get(target, target)
    nframes = len(bundle.get("frames") or bundle.get("screens") or [])
    run = await fetch_one(
        "INSERT INTO fima_runs (title, output_mode, notes) VALUES ($1, 'html', $2) RETURNING *",
        f"{label} from upload"[:200], f"FimaOP faithful from an uploaded export ({platform}, {nframes} frame(s)).",
    )
    run_id = run["id"]
    await fima_agent.add_message(
        run_id, "user", content=f"FimaOP: faithful {label} from an uploaded export ({nframes} frame(s)), no API.")
    fima_agent.start_fimaop(run_id, {"target": target, "platform": platform, "faithful": True, "bundle": bundle})
    return {"run": _ser(run), "status": "running"}


async def _inputs_for(run_id: int) -> list:
    rows = await fetch_all(
        """
        SELECT id, run_id, kind, filename, mime, byte_size, created_at
          FROM fima_inputs WHERE run_id = $1 ORDER BY id ASC
        """,
        run_id,
    )
    return _ser_all(rows)


@router.get("/runs/{run_id}")
async def get_run(run_id: int):
    row = await fetch_one("SELECT * FROM fima_runs WHERE id = $1", run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"run": _ser(row), "inputs": await _inputs_for(run_id)}


@router.patch("/runs/{run_id}")
async def patch_run(run_id: int, body: RunPatch):
    fields = body.model_dump(exclude_unset=True)
    if "output_mode" in fields and fields["output_mode"] not in VALID_MODES:
        raise HTTPException(status_code=400, detail=f"output_mode must be one of {list(VALID_MODES)}")
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    sets, params = [], []
    for i, (k, v) in enumerate(fields.items(), start=1):
        sets.append(f"{k} = ${i}")
        params.append(v.strip() if isinstance(v, str) and k == "title" else v)
    params.append(run_id)
    sets.append("updated_at = NOW()")
    row = await fetch_one(
        f"UPDATE fima_runs SET {', '.join(sets)} WHERE id = ${len(params)} RETURNING *",
        *params,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"run": _ser(row)}


@router.delete("/runs/{run_id}")
async def delete_run(run_id: int):
    paths = await fetch_all(
        "SELECT file_path FROM fima_inputs WHERE run_id = $1", run_id
    )
    for p in paths:
        fima_store.delete_file(p["file_path"])
    result = await execute("DELETE FROM fima_runs WHERE id = $1", run_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Run not found")
    return {"status": "deleted", "run_id": run_id}


# ============================ INPUTS ============================ #

@router.post("/runs/{run_id}/inputs")
async def upload_inputs(run_id: int, files: list[UploadFile] = File(...)):
    """Upload one or more inputs (screenshots, HTML/CSS, other files)."""
    run = await fetch_one("SELECT id FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    saved = []
    for f in files:
        data = await f.read()
        if not data:
            continue
        if len(data) > fima_store.MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"{f.filename!r} is too large (max {fima_store.MAX_FILE_BYTES // (1024*1024)}MB).",
            )
        kind = fima_store.classify(f.filename or "", f.content_type)
        content = fima_store.extract_text(data) if kind == "text" else None
        rel_path, size = fima_store.save_file(run_id, data, f.filename or "file", f.content_type)
        row = await fetch_one(
            """
            INSERT INTO fima_inputs (run_id, kind, filename, file_path, content, mime, byte_size)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id, run_id, kind, filename, mime, byte_size, created_at
            """,
            run_id, kind, (f.filename or "file"), rel_path, content, f.content_type, size,
        )
        saved.append(_ser(row))

    if not saved:
        raise HTTPException(status_code=400, detail="No usable files uploaded.")
    await execute("UPDATE fima_runs SET updated_at = NOW() WHERE id = $1", run_id)
    return {"inputs": saved}


@router.delete("/inputs/{input_id}")
async def delete_input(input_id: int):
    row = await fetch_one("SELECT file_path FROM fima_inputs WHERE id = $1", input_id)
    if not row:
        raise HTTPException(status_code=404, detail="Input not found")
    fima_store.delete_file(row["file_path"])
    await execute("DELETE FROM fima_inputs WHERE id = $1", input_id)
    return {"status": "deleted", "input_id": input_id}


# ============================ GENERATE / OUTPUTS ============================ #

@router.post("/runs/{run_id}/generate")
async def generate(run_id: int, match_exactly: bool = False):
    """Generate a fresh HTML design for this run (stored as a new version).

    Runs on the dedicated FIMA engine (Convinea/Opus or API/Opus 4.8). The
    output is untrusted HTML — the frontend renders it in a sandboxed iframe.
    ``match_exactly`` clones an uploaded screenshot faithfully instead of redesigning.
    """
    result = await fima_worker.generate(run_id, match_exactly)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Generation failed")
    return {
        "output": _ser(result["output"]),
        "engine": result["engine"],
        "model": result["model"],
    }


@router.get("/runs/{run_id}/outputs")
async def list_outputs(run_id: int):
    """All generated versions for a run, newest first."""
    run = await fetch_one("SELECT id FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"outputs": _ser_all(await fima_worker.list_outputs(run_id))}


@router.post("/runs/{run_id}/refine")
async def refine(
    run_id: int,
    instruction: str = Form(...),
    base_version_id: Optional[int] = Form(None),
    match_exactly: bool = Form(False),
    files: list[UploadFile] = File(default=[]),
):
    """Update an existing version per the instruction (surgical edits, full
    rewrite fallback). Optional reference images guide the change. Stored as a
    new version; the rest stays intact. Multipart so images can ride along."""
    ref_images: list[bytes] = []
    ref_texts: list[dict] = []
    for f in files:
        data = await f.read()
        if not data:
            continue
        if len(data) > fima_store.MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"{f.filename!r} is too large.")
        if fima_store.is_image(f.content_type):
            ref_images.append(data)
            continue
        text = fima_store.extract_text(data)
        if text is None:
            raise HTTPException(
                status_code=400,
                detail=f"{f.filename!r} must be an image or a text/code file (HTML, CSS, JS, …).",
            )
        ref_texts.append({"filename": f.filename or "file", "content": text})

    result = await fima_worker.refine(
        run_id, instruction, base_version_id, ref_images, match_exactly, ref_texts
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Update failed")
    return {
        "output": _ser(result["output"]),
        "engine": result["engine"],
        "model": result["model"],
        "applied": result.get("applied"),
    }


# ============================ CHAT (conversational agent) ============================ #

class ChatBody(BaseModel):
    message: str = Field(..., max_length=8000)
    match_exactly: bool = False


@router.post("/runs/{run_id}/chat")
async def chat(run_id: int, body: ChatBody):
    """Send a chat message. Adds the user turn immediately, then kicks off the
    background agent (build/refine + self-screenshot critique loop). Poll
    ``/runs/{id}/messages`` for the live thread + status."""
    run = await fetch_one("SELECT id, status FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    msg = (body.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Type a message first.")
    if run.get("status") == "running" or fima_agent.is_running(run_id):
        raise HTTPException(status_code=409, detail="FIMA is still working on the last turn.")

    await fima_agent.add_message(run_id, "user", content=msg)
    fima_agent.start_turn(run_id, msg, body.match_exactly)
    return {"status": "running", "run_id": run_id}


@router.get("/runs/{run_id}/messages")
async def get_messages(run_id: int):
    """The full chat thread + live turn status + all design versions, so the UI
    can render the conversation and the preview from one poll."""
    run = await fetch_one(
        "SELECT id, status, status_detail FROM fima_runs WHERE id = $1", run_id
    )
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return {
        "messages": _ser_all(await fima_agent.list_messages(run_id)),
        "status": run.get("status") or "idle",
        "status_detail": run.get("status_detail"),
        "outputs": _ser_all(await fima_worker.list_outputs(run_id)),
    }


@router.get("/messages/{message_id}/shot")
async def serve_message_shot(message_id: int):
    """Serve a self-screenshot the agent took (thumbnail in the chat thread)."""
    row = await fetch_one("SELECT shot_path FROM fima_messages WHERE id = $1", message_id)
    if not row or not row.get("shot_path"):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    path = fima_store.resolve_path(row["shot_path"])
    if not path:
        raise HTTPException(status_code=404, detail="Screenshot file missing")
    return Response(
        content=path.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ============================ IMPORT ============================ #

class ImportBody(BaseModel):
    kind: str  # 'html' | 'url' | 'figma'
    mode: Optional[str] = "faithful"  # 'faithful' (preserve) | 'redesign' (reinterpret)
    html: Optional[str] = None
    url: Optional[str] = None
    figma_file_key: Optional[str] = None
    figma_node_id: Optional[str] = None


class FigmaTokenBody(BaseModel):
    token: str


@router.post("/runs/{run_id}/import")
async def import_design(run_id: int, body: ImportBody):
    """Import an existing design (HTML / URL / Figma) into this run as a rebuilt,
    chat-editable FIMA design. Runs in the background; poll /runs/{id}/messages."""
    run = await fetch_one("SELECT id, status FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if body.kind not in ("html", "url", "figma"):
        raise HTTPException(status_code=400, detail="kind must be html, url, or figma")
    if run.get("status") == "running" or fima_import.is_running(run_id) or fima_agent.is_running(run_id):
        raise HTTPException(status_code=409, detail="FIMA is still working on this design.")
    fima_import.start_import(run_id, body.model_dump())
    return {"status": "running", "run_id": run_id}


@router.post("/runs/{run_id}/import-zip")
async def import_zip(run_id: int, file: UploadFile = File(...), mode: str = Form("faithful")):
    """Import a .zip: safely unpack it, detect what's inside, and rebuild it as a
    FIMA design. Runs in the background; poll /runs/{id}/messages."""
    run = await fetch_one("SELECT id, status FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.get("status") == "running" or fima_import.is_running(run_id) or fima_agent.is_running(run_id):
        raise HTTPException(status_code=409, detail="FIMA is still working on this design.")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(data) > fima_zip.MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="This zip is too large to import safely.")
    rel_path, _ = fima_store.save_file(run_id, data, file.filename or "import.zip", "application/zip")
    fima_import.start_import(run_id, {"kind": "zip", "zip_path": rel_path, "filename": file.filename, "mode": mode})
    return {"status": "running", "run_id": run_id}


@router.get("/figma/status")
async def figma_status():
    return await fima_figma.status()


@router.put("/figma/token")
async def set_figma_token(body: FigmaTokenBody):
    if not (body.token or "").strip():
        raise HTTPException(status_code=400, detail="Paste a Figma personal access token.")
    await fima_figma.set_token(body.token)
    return await fima_figma.status()


@router.delete("/figma/token")
async def clear_figma_token():
    await fima_figma.clear_token()
    return await fima_figma.status()


class FigmaVerifyBody(BaseModel):
    token: Optional[str] = None


@router.post("/figma/verify")
async def figma_verify(body: FigmaVerifyBody):
    """Validate a token (the pasted one if given, else the saved one) against
    GET /v1/me, so the UI can show valid/expired BEFORE a build starts."""
    return await fima_figma.verify_token(body.token)


# ============================ OUTPUT / PROJECTS ============================ #

class ExportBody(BaseModel):
    format: str
    source_output_id: Optional[int] = None


@router.get("/formats")
async def list_formats():
    """The output formats FIMA can produce (for the export picker)."""
    out = []
    for fid, spec in fima_projects.FORMATS.items():
        out.append({
            "id": fid,
            "label": spec["label"],
            "stack": spec["stack"],
            "available": fid != "figma",  # Figma needs the external html.to.design service
        })
    return {"formats": out}


@router.get("/github/status")
async def github_status():
    return await fima_github.status()


@router.post("/runs/{run_id}/export")
async def export_run(run_id: int, body: ExportBody):
    """Scaffold a real project from a finished design in the chosen format
    (runs in the background; poll /runs/{id}/projects)."""
    run = await fetch_one("SELECT id FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    fmt = (body.format or "").strip()
    if fmt not in fima_projects.VALID_FORMATS:
        raise HTTPException(status_code=400, detail=f"format must be one of {list(fima_projects.VALID_FORMATS)}")
    proj = await fima_projects.create_project(run_id, fmt, body.source_output_id)
    fima_projects.start_export(proj["id"])
    return {"project": _ser(proj)}


class PngExportBody(BaseModel):
    mode: Optional[str] = "artboard"  # 'artboard' (whole board) | 'screens' (zip of frames)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s or "design"


@router.post("/runs/{run_id}/export/png")
async def export_png(run_id: int, body: PngExportBody):
    """Instant PNG export of the latest design. ``mode='artboard'`` returns one
    full-page 2x PNG of the whole artboard; ``mode='screens'`` returns a .zip with
    one cropped 2x PNG per screen, named from each frame's caption.

    This does NOT scaffold a project, touch gh, or run Convinea/Opus. It just
    reuses the same headless renderer the self-screenshot loop already uses on the
    exact HTML the latest version was rendered from.
    """
    run = await fetch_one("SELECT id, title FROM fima_runs WHERE id = $1", run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    latest = await fetch_one(
        "SELECT content, plan FROM fima_outputs WHERE run_id = $1 ORDER BY version DESC LIMIT 1",
        run_id,
    )
    html = (latest or {}).get("content") if latest else None
    if not html or not html.strip():
        raise HTTPException(status_code=400, detail="There's no design to export yet.")

    plan = latest.get("plan") if isinstance(latest.get("plan"), dict) else {}
    item = (plan.get("item") if plan else None) or run.get("title") or "design"
    platform = (plan.get("platform") if plan else None) or "web"
    base = _slug(f"{item}-{platform}")
    mode = "screens" if (body.mode or "").strip().lower() == "screens" else "artboard"

    try:
        if mode == "screens":
            shots = await fima_render.screenshot_frames(html, scale=2)
            if not shots:
                raise HTTPException(status_code=400, detail="No screens (.frame) found to export.")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for i, (name, png) in enumerate(shots, start=1):
                    z.writestr(f"{i:02d}-{_slug(name)}.png", png)
            return Response(
                content=buf.getvalue(),
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{base}-screens.zip"'},
            )
        png = await fima_render.screenshot_artboard(html, scale=2)
        return Response(
            content=png,
            media_type="image/png",
            headers={"Content-Disposition": f'attachment; filename="{base}.png"'},
        )
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/runs/{run_id}/projects")
async def list_run_projects(run_id: int):
    return {"projects": _ser_all(await fima_projects.list_projects(run_id))}


@router.get("/projects/{project_id}")
async def get_project(project_id: int):
    proj = await fima_projects.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    files = []
    pdir = fima_projects.resolve_dir(proj.get("path") or "")
    if pdir:
        files = fima_projects.list_tree(pdir, limit=600)
    return {"project": _ser(proj), "files": files}


@router.post("/projects/{project_id}/push")
async def push_project(project_id: int):
    """Save the project to GitHub (creates the repo the first time, opens a PR on
    later saves). Always available once the project is generated."""
    proj = await fima_projects.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    if fima_projects.is_running(project_id):
        raise HTTPException(status_code=409, detail="This project is still busy.")
    if not fima_github.gh_available():
        raise HTTPException(status_code=400, detail="The GitHub CLI (gh) isn't installed. Install it from cli.github.com.")
    fima_projects.start_push(project_id)
    return {"status": "pushing", "project_id": project_id}


@router.delete("/projects/{project_id}")
async def delete_project(project_id: int):
    proj = await fima_projects.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    pdir = fima_projects.resolve_dir(proj.get("path") or "")
    if pdir:
        import shutil
        shutil.rmtree(pdir, ignore_errors=True)
    await execute("DELETE FROM fima_projects WHERE id = $1", project_id)
    return {"status": "deleted", "project_id": project_id}


@router.get("/projects/{project_id}/download")
async def download_project(project_id: int):
    """Download the generated project as a .zip."""
    proj = await fima_projects.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    pdir = fima_projects.resolve_dir(proj.get("path") or "")
    if not pdir:
        raise HTTPException(status_code=404, detail="Project files not found")
    data = fima_projects.zip_project(pdir)
    safe = (proj.get("format") or "project")
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="fima-{safe}-{project_id}.zip"'},
    )


@router.get("/inputs/{input_id}/image")
async def serve_input_image(input_id: int):
    """Serve a stored image input (for thumbnails in the UI)."""
    row = await fetch_one(
        "SELECT file_path, mime, kind FROM fima_inputs WHERE id = $1", input_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Input not found")
    path = fima_store.resolve_path(row["file_path"])
    if not path:
        raise HTTPException(status_code=404, detail="File missing")
    return Response(
        content=path.read_bytes(),
        media_type=row.get("mime") or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=3600"},
    )

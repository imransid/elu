"""
EluInstnt — FIMA import (bring an existing design in)
=======================================================
Turns an existing design into a normal, chat-editable FIMA design:

  * HTML  - pasted markup, an uploaded file, or a live URL (rendered headless so we
            rebuild from the REAL rendered result, not just raw markup).
  * Figma - via the REST fallback (``fima_figma``): Figma renders the node to a PNG,
            and we rebuild from that + the node structure.

The pipeline is orchestrated step by step in Python, so every stage emits a TRUE,
specific working message to the chat thread (load -> read styles -> extract tokens
-> rebuild -> compare). It reuses the chat message store + the FIMA engine, and the
result is a normal ``fima_outputs`` version - from there it behaves like any FIMA
design (chat to refine, OUTPUT, Save to repo).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path
from typing import Optional

from db.connection import fetch_one, execute
from workers import fima as fima_worker
from workers import fima_agent
from workers import fima_render
from workers import fima_store

log = logging.getLogger("eluinstnt.fima_import")

_RUNNING: set[int] = set()
_TASKS: set[asyncio.Task] = set()


# =========================================================================== #
# Prompts
# =========================================================================== #
_TOKENS_SYSTEM = (
    "You are FIMA reading an existing design from a screenshot (plus optional "
    "markup) to recover its design system. Identify the real tokens you can see. "
    "Be concise and concrete. Never use em dashes."
)
_TOKENS_SCHEMA = {
    "type": "object",
    "properties": {
        "palette": {"type": "array", "items": {"type": "string"}},
        "typography": {"type": "string"},
        "spacing": {"type": "string"},
        "radius_shadow": {"type": "string"},
        "components": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["palette", "typography", "components"],
}

_REBUILD_SYSTEM = (
    "You are FIMA importing an existing design. Rebuild it as ONE clean, semantic, "
    "tokenized, self-contained HTML document - normalize into a tidy design system "
    "(CSS variables for color, type, spacing, radius, shadow), accessible and "
    "responsive, with real components, NOT a copy of messy source. Use no external "
    "resources (system fonts, inline SVG/CSS). Never use em dashes.\n"
    "IMPORTANT: a reference screenshot may show how the source CURRENTLY renders, but "
    "that render can be BROKEN - an error overlay or message (e.g. a '[bundle] error' "
    "toast), a blank or near-empty page, or an unstyled layout because external assets "
    "or scripts failed to load. NEVER reproduce a broken/error render. If the screenshot "
    "looks broken or like an error, reconstruct the INTENDED design from the source "
    "markup and the design intent it implies, and ignore the error state entirely.\n"
    "Return ONLY the HTML document, from <!doctype html> to </html>."
)


def _tokens_summary(t: dict) -> str:
    if not isinstance(t, dict):
        return "Extracted the design tokens."
    bits = []
    pal = t.get("palette") or []
    if pal:
        bits.append("Palette: " + ", ".join(map(str, pal[:6])))
    if t.get("typography"):
        bits.append("Type: " + str(t["typography"]))
    if t.get("spacing"):
        bits.append("Spacing: " + str(t["spacing"]))
    comps = t.get("components") or []
    if comps:
        bits.append("Components: " + ", ".join(map(str, comps[:8])))
    return "\n".join(bits) or "Extracted the design tokens."


def _rebuild_prompt(tokens: dict, markup: str, source_label: str, prefer: str = "image") -> str:
    parts = [f"Rebuild this imported {source_label} as a clean, tokenized FIMA design."]
    if prefer == "markup":
        parts += [
            "",
            "The SOURCE below is AUTHORITATIVE - it is the actual design. A reference "
            "screenshot may also be attached showing the current render, but it can be "
            "broken/incomplete (relative assets and scripts may not load offline). If the "
            "screenshot is an error or a broken/blank render, IGNORE it and build the "
            "intended design from the source.",
        ]
    else:
        parts += [
            "",
            "The reference screenshot shows the target appearance - match it closely. The "
            "source below is structural context.",
        ]
    summary = _tokens_summary(tokens)
    if summary:
        tok_note = ("=== TOKENS OBSERVED (these may reflect a broken render; trust the source if they conflict) ==="
                    if prefer == "markup" else "=== TOKENS YOU FOUND (normalize to these) ===")
        parts += ["", tok_note, summary]
    if markup:
        snippet = markup[:30_000]
        head = "=== SOURCE (authoritative) ===" if prefer == "markup" else "=== SOURCE STRUCTURE (hint only - do not copy verbatim) ==="
        parts += ["", head, "```", snippet, "```"]
    parts += ["", "Output only the rebuilt HTML document."]
    return "\n".join(parts)


# =========================================================================== #
# Engine helpers (vision)
# =========================================================================== #
def _stage_png(png: bytes) -> tuple[str, str]:
    tmpdir = tempfile.mkdtemp(prefix="fima_import_")
    path = os.path.join(tmpdir, "reference.png")
    with open(path, "wb") as f:
        f.write(png)
    return path, tmpdir


async def _extract_tokens(engine: str, png: Optional[bytes], markup: str, prefer: str = "image") -> dict:
    """Recover design tokens from the reference screenshot (and/or source markup).
    Works without a screenshot (frontend-source imports) by reading markup only.
    When ``prefer='markup'`` the source is trusted over a possibly-broken render."""
    if not png and not markup:
        return {}
    path, tmpdir = _stage_png(png) if png else (None, None)
    try:
        if prefer == "markup" and markup:
            prompt = (
                "Extract the design tokens, reading them primarily from the SOURCE "
                "markup/CSS below. A screenshot may be attached but can be a broken or "
                "error render, so trust the source where they differ.\nSource:\n"
                + markup[:12_000]
            )
        else:
            prompt = "Extract the design tokens"
            prompt += " from the reference screenshot." if png else " from this source markup/styles."
            if markup:
                prompt += "\nSource (hint):\n" + markup[:8000]
        if engine == "claude_code":
            from workers import freezoner_cc
            if not freezoner_cc.is_available():
                return {}
            data = await freezoner_cc.run_json(
                prompt=prompt + (f"\nRead the screenshot at `{path}` first." if png else ""),
                system=_TOKENS_SYSTEM, schema=_TOKENS_SCHEMA,
                image_dir=tmpdir, timeout=fima_worker.GEN_TIMEOUT,
            )
        else:
            from workers import claude_client
            if not await claude_client.has_api_key():
                return {}
            data = await claude_client.generate_json(
                prompt, system=_TOKENS_SYSTEM, schema=_TOKENS_SCHEMA,
                model=fima_worker.API_MODEL, max_tokens=1200, image_paths=[path] if path else None,
            )
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001 — token recovery is best-effort
        log.warning("[fima_import] token extraction skipped: %s", e)
        return {}
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


async def _rebuild(engine: str, png: Optional[bytes], prompt: str) -> str:
    """Rebuild the design. With a reference screenshot it uses vision; without one
    (frontend source) it rebuilds from the markup text in the prompt."""
    path, tmpdir = _stage_png(png) if png else (None, None)
    try:
        if engine == "claude_code":
            from workers import freezoner_cc
            raw = await freezoner_cc.run_chat(
                prompt=prompt + (f"\nRead the reference screenshot at `{path}` first." if png else ""),
                system=_REBUILD_SYSTEM, image_dir=tmpdir, timeout=fima_worker.GEN_TIMEOUT,
            )
        else:
            from workers import claude_client
            raw = await claude_client.generate(
                prompt, system=_REBUILD_SYSTEM, model=fima_worker.API_MODEL,
                max_tokens=8000, timeout=fima_worker.GEN_TIMEOUT, image_paths=[path] if path else None,
            )
        return fima_worker._extract_html(raw or "")  # noqa: SLF001
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


# =========================================================================== #
# Acquire the source (png + markup) for each import kind
# =========================================================================== #
async def _acquire(run_id: int, source: dict) -> tuple[Optional[bytes], str, str, str]:
    """Return ``(reference_png, source_markup, label, prefer)`` for the import.

    ``prefer`` is which input is authoritative: 'image' when the reference render
    is reliable (live URL, Figma, a rendered static site), or 'markup' when the
    render can be broken/incomplete and the SOURCE is the real design (pasted/file
    HTML rendered offline, or source-only reconstructions)."""
    kind = source.get("kind")
    if kind == "html":
        html = (source.get("html") or "").strip()
        if not html:
            raise RuntimeError("Paste or upload some HTML to import.")
        await fima_agent._set_status(run_id, "running", "Rendering the page")  # noqa: SLF001
        # Allow external assets so the reference reflects the real design; even so,
        # the pasted markup (no base URL for relative assets) is authoritative.
        png = await fima_render.screenshot_html(html, block_remote=False)
        return png, html, "HTML page", "markup"
    if kind == "url":
        url = (source.get("url") or "").strip()
        await fima_agent._set_status(run_id, "running", "Loading the page")  # noqa: SLF001
        png, html = await fima_render.screenshot_url(url)
        return png, html, "web page", "image"
    if kind == "figma":
        from workers import fima_figma
        await fima_agent._set_status(run_id, "running", "Connecting to Figma")  # noqa: SLF001
        png, node_json = await fima_figma.render_node(source.get("figma_file_key") or "", source.get("figma_node_id") or "")
        return png, node_json, "Figma design", "image"
    if kind == "zip":
        return await _acquire_zip(run_id, source.get("zip_path") or "")
    raise RuntimeError("Unknown import type.")


def _gather_source(sandbox: str, files: list[str], budget: int = 30_000) -> str:
    """Concatenate a sensible slice of source markup/style files (entry-ish first)
    for a source-based reconstruction, capped to a prompt budget."""
    def rank(f: str) -> tuple:
        b = os.path.basename(f).lower()
        score = 0
        if any(k in b for k in ("app", "index", "page", "layout", "home", "main")):
            score -= 2
        if b.endswith((".css", ".scss")):
            score -= 1
        return (score, f.count("/"), f)

    out, used = [], 0
    for rel in sorted(files, key=rank):
        p = os.path.join(sandbox, rel)
        try:
            text = Path(p).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        block = f"--- {rel} ---\n{text}\n"
        if used + len(block) > budget:
            block = block[: max(0, budget - used)]
        out.append(block)
        used += len(block)
        if used >= budget:
            break
    return "\n".join(out)


async def _acquire_zip(run_id: int, zip_path: str) -> tuple[Optional[bytes], str, str, str]:
    """Unpack a zip safely, detect what it is, and produce the reference + markup
    for the rebuild. Emits the safety/detection working messages; always cleans up
    the sandbox and the uploaded archive."""
    from workers import fima_zip

    await fima_agent._set_status(run_id, "running", "Unpacking the archive")  # noqa: SLF001
    src = fima_store.resolve_path(zip_path)
    if not src:
        raise RuntimeError("The uploaded archive is missing. Try the upload again.")
    data = src.read_bytes()

    sandbox = tempfile.mkdtemp(prefix="fima_zip_")
    try:
        await fima_agent._set_status(run_id, "running", "Checking it's safe")  # noqa: SLF001
        res = fima_zip.extract_zip(data, Path(sandbox))
        if not res["ok"]:
            raise RuntimeError(res["error"])
        files, dropped = res["files"], res["dropped"]

        await fima_agent._set_status(run_id, "running", "Detecting project type")  # noqa: SLF001
        cls = fima_zip.classify(files)
        note = f"Detected: {cls['human']}. Kept {len(files)} file{'' if len(files) == 1 else 's'}"
        if dropped:
            note += f", dropped {len(dropped)} for safety"
        note += "."
        pages = cls.get("pages") or []
        if len(pages) > 1:
            note += f" Found {len(pages)} pages; importing the entry page (multi-page import is coming)."
        await fima_agent.add_message(run_id, "step", kind="import", content=note)

        await fima_agent._set_status(run_id, "running", "Reading styles + assets")  # noqa: SLF001
        # 1) A renderable HTML entry -> render with its assets (highest fidelity).
        entry = cls.get("entry")
        if entry:
            png, html = await fima_render.screenshot_file(os.path.join(sandbox, entry))
            return png, html, f"ZIP ({cls['human']})", "image"
        # 2) Design export / asset bundle -> rebuild from the largest image.
        images = cls.get("images") or []
        if images:
            hero = max(images, key=lambda f: _safe_size(os.path.join(sandbox, f)))
            hero_abs = os.path.join(sandbox, hero)
            if hero.lower().endswith(".svg"):
                png, _ = await fima_render.screenshot_file(hero_abs)
            else:
                png = Path(hero_abs).read_bytes()
            return png, "", f"ZIP ({cls['human']})", "image"
        # 3) Frontend/source with no static entry -> reconstruct from source (no live render).
        source_files = cls.get("source_files") or []
        if source_files:
            await fima_agent._set_status(run_id, "running", "Reading the source")  # noqa: SLF001
            markup = _gather_source(sandbox, source_files)
            return None, markup, f"ZIP ({cls['human']}, reconstructed from source)", "markup"
        raise RuntimeError("Couldn't find anything importable in that zip.")
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
        fima_store.delete_file(zip_path)


def _safe_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


async def _save_reference(run_id: int, png: bytes) -> str:
    """Persist the reference screenshot as a run input (so it shows beside the
    rebuild) and return its relative path (also used as the thread thumbnail)."""
    rel_path, size = fima_store.save_file(run_id, png, "reference.png", "image/png")
    await execute(
        """
        INSERT INTO fima_inputs (run_id, kind, filename, file_path, mime, byte_size)
        VALUES ($1, 'image', 'reference.png', $2, 'image/png', $3)
        """,
        run_id, rel_path, size,
    )
    return rel_path


# =========================================================================== #
# FAITHFUL import (default) - preserve the real artifact, inline its resources,
# keep its JavaScript. No regeneration, so content/data/routes/interactivity all
# survive exactly (counters settle live, every SPA view works).
# =========================================================================== #
def _fetch_page(url: str) -> tuple[str, str]:
    if not url.startswith(("http://", "https://")):
        raise RuntimeError("Enter a full URL starting with http:// or https://")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 FIMA-import"})
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 — user-initiated import
            raw = resp.read(20 * 1024 * 1024)
            final = resp.geturl()
        return raw.decode("utf-8", "ignore"), final
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't fetch that URL: {e}")


def _inline_stats_note(stats: dict) -> str:
    if stats.get("self_contained"):
        return "The source was already self-contained; preserved as-is."
    bits = []
    for key, word in (("css", "stylesheet"), ("js", "script"), ("img", "image"), ("icon", "icon")):
        n = stats.get(key) or 0
        if n:
            bits.append(f"{n} {word}{'' if n == 1 else 's'}")
    note = "Inlined " + ", ".join(bits) if bits else "Made self-contained"
    if stats.get("skipped"):
        note += f" ({stats['skipped']} asset(s) couldn't be inlined and were left as-is)"
    return note + "."


async def _faithful_import(run_id: int, source: dict, engine: str) -> bool:
    """Preserve the source as a self-contained, behavior-intact design. Returns
    True if it handled the import, or False to fall back to redesign (e.g. a zip
    with no HTML runtime to preserve)."""
    from workers import fima_inline

    kind = source.get("kind")
    sandbox: Optional[str] = None
    try:
        await fima_agent._set_status(run_id, "running", "Loading the source")  # noqa: SLF001
        if kind == "html":
            raw = (source.get("html") or "").strip()
            if not raw:
                raise RuntimeError("Paste or upload some HTML to import.")
            base = None
            label = "HTML"
        elif kind == "url":
            await fima_agent._set_status(run_id, "running", "Fetching the page")  # noqa: SLF001
            raw, base = await asyncio.to_thread(_fetch_page, (source.get("url") or "").strip())
            label = "web page"
        elif kind == "zip":
            from workers import fima_zip
            src = fima_store.resolve_path(source.get("zip_path") or "")
            if not src:
                raise RuntimeError("The uploaded archive is missing. Try the upload again.")
            sandbox = tempfile.mkdtemp(prefix="fima_zip_")
            res = fima_zip.extract_zip(src.read_bytes(), Path(sandbox))
            if not res["ok"]:
                raise RuntimeError(res["error"])
            cls = fima_zip.classify(res["files"])
            entry = cls.get("entry")
            if not entry:
                # No HTML runtime to preserve (design/asset/source-only): redesign instead.
                return False
            pages = cls.get("pages") or []
            note = f"Detected: {cls['human']}. Kept {len(res['files'])} files"
            if res["dropped"]:
                note += f", dropped {len(res['dropped'])} for safety"
            if len(pages) > 1:
                note += f". {len(pages)} pages found (preserving the full site)"
            await fima_agent.add_message(run_id, "step", kind="import", content=note + ".")
            raw = (Path(sandbox) / entry).read_text(encoding="utf-8", errors="ignore")
            base = (Path(sandbox) / entry).parent
            label = "ZIP site"
        else:
            return False  # figma etc. -> redesign

        await fima_agent._set_status(run_id, "running", "Inlining styles, scripts, and assets")  # noqa: SLF001
        html, stats = await asyncio.to_thread(fima_inline.inline_html, raw, base)
        await fima_agent.add_message(run_id, "step", kind="import", content=_inline_stats_note(stats))

        if not html.strip():
            raise RuntimeError("The source was empty after processing.")

        out = await fima_worker.save_version(
            run_id, html, engine=engine, model="import/faithful", feedback=f"Faithful import from {label}",
        )
        await fima_agent.add_message(
            run_id, "step", kind="edit",
            content=f"Preserved as a self-contained copy with its JavaScript intact (v{out['version']}).",
            output_id=out["id"],
        )

        # Verify it renders (and let its own scripts run) for a comparison shot.
        await fima_agent._set_status(run_id, "running", "Checking it renders")  # noqa: SLF001
        try:
            shot = await fima_render.screenshot_html(html, block_remote=False)
            shot_rel, _ = fima_store.save_file(run_id, shot, "render.png", "image/png")
            await fima_agent.add_message(
                run_id, "step", kind="screenshot", content=f"Rendered v{out['version']}.",
                shot_path=shot_rel, output_id=out["id"],
            )
        except RuntimeError:
            pass

        await fima_agent.add_message(
            run_id, "assistant", output_id=out["id"],
            content=(
                f"Imported the {label} as a faithful, self-contained copy. Its own HTML, CSS, and "
                "JavaScript are preserved, so the real content, every page/state, and the interactions "
                "(carousels, tabs, counters, forms) all work - no regeneration. Chat to edit it, "
                "switch to Redesign if you want it reinterpreted, or Export when you're happy."
            ),
        )
        return True
    except RuntimeError as e:
        await fima_agent.add_message(run_id, "step", kind="error", content=str(e))
        await fima_agent.add_message(run_id, "assistant", content=f"Import failed: {e}")
        return True  # handled (with an error); don't also run redesign
    finally:
        if sandbox:
            shutil.rmtree(sandbox, ignore_errors=True)
            fima_store.delete_file(source.get("zip_path") or "")


# =========================================================================== #
# Orchestrator
# =========================================================================== #
async def run_import(run_id: int, source: dict) -> None:
    _RUNNING.add(run_id)
    try:
        await fima_agent._set_status(run_id, "running", "Starting the import")  # noqa: SLF001
        engine = await fima_worker._engine()  # noqa: SLF001

        mode = (source.get("mode") or "faithful").lower()
        label_by_kind = {"html": "HTML", "url": "URL", "figma": "Figma", "zip": "ZIP"}
        await fima_agent.add_message(
            run_id, "user",
            content=f"Import this {label_by_kind.get(source.get('kind'), 'design')}"
                    + (" (faithful copy)" if mode == "faithful" else " (redesign)")
                    + (f": {source.get('url')}" if source.get("kind") == "url" else "")
                    + (f": {source.get('filename')}" if source.get("kind") == "zip" and source.get("filename") else ""),
        )

        # Default: FAITHFUL import - preserve the real artifact (content, routes, JS)
        # instead of regenerating. Redesign (token rebuild) is opt-in below.
        if mode == "faithful":
            if await _faithful_import(run_id, source, engine):
                return
            await fima_agent.add_message(
                run_id, "step", kind="import",
                content="No HTML runtime to preserve here; reinterpreting it as a design instead.",
            )

        # 1) Acquire the reference (render / load / Figma / unpack zip).
        try:
            png, markup, label, prefer = await _acquire(run_id, source)
        except RuntimeError as e:
            await fima_agent.add_message(run_id, "step", kind="error", content=str(e))
            await fima_agent.add_message(run_id, "assistant", content=f"Import failed: {e}")
            return

        # A reference screenshot exists for rendered/image imports; source-only
        # reconstructions (some zips) have none.
        if png:
            ref_path = await _save_reference(run_id, png)
            await fima_agent.add_message(
                run_id, "step", kind="reference", content="Original (reference).", shot_path=ref_path,
            )
        else:
            await fima_agent.add_message(
                run_id, "step", kind="import",
                content="No live render available; reconstructing from the source markup.",
            )

        # 2) Extract tokens (read the styles).
        await fima_agent._set_status(run_id, "running", "Extracting color + type tokens")  # noqa: SLF001
        tokens = await _extract_tokens(engine, png, markup, prefer)
        await fima_agent.add_message(run_id, "step", kind="tokens", content=_tokens_summary(tokens))

        # 3) Rebuild as a clean, tokenized FIMA design.
        await fima_agent._set_status(run_id, "running", "Rebuilding as clean components")  # noqa: SLF001
        html = await _rebuild(engine, png, _rebuild_prompt(tokens, markup, label, prefer))
        if not html.strip():
            await fima_agent.add_message(run_id, "step", kind="error", content="The rebuild came back empty.")
            await fima_agent.add_message(run_id, "assistant", content="I couldn't rebuild that design. Try again or tweak the source.")
            return
        model = "claude-code/opus" if engine == "claude_code" else fima_worker.API_MODEL
        out = await fima_worker.save_version(run_id, html, engine=engine, model=model, feedback=f"Imported from {label}")
        await fima_agent.add_message(
            run_id, "step", kind="edit",
            content=f"Rebuilt as a clean, tokenized FIMA design (v{out['version']}).", output_id=out["id"],
        )

        # 4) Compare to the original (screenshot the rebuild).
        await fima_agent._set_status(run_id, "running", "Comparing to the original")  # noqa: SLF001
        try:
            shot = await fima_render.screenshot_html(html)
            shot_rel, _ = fima_store.save_file(run_id, shot, "render.png", "image/png")
            await fima_agent.add_message(
                run_id, "step", kind="screenshot",
                content=f"Rebuilt v{out['version']} (compare to the original above).",
                shot_path=shot_rel, output_id=out["id"],
            )
        except RuntimeError:
            pass

        await fima_agent.add_message(
            run_id, "assistant", output_id=out["id"],
            content=f"Imported from {label}. v{out['version']} is in the preview, rebuilt into a clean design system. "
                    "Chat to refine it, or use Export when you're happy.",
        )
    except Exception as e:  # noqa: BLE001
        log.exception("[fima_import] import failed")
        try:
            await fima_agent.add_message(run_id, "step", kind="error", content=f"Import failed: {e}")
            await fima_agent.add_message(run_id, "assistant", content=f"Import hit an error: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _RUNNING.discard(run_id)
        await fima_agent._set_status(run_id, "idle", None)  # noqa: SLF001


def is_running(run_id: int) -> bool:
    return run_id in _RUNNING


def start_import(run_id: int, source: dict) -> None:
    task = asyncio.create_task(run_import(run_id, source))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)

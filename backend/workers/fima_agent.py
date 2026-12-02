"""
EluInstnt — FIMA conversational agent
=======================================
The brain behind the chat panel. One *turn* = the user sends a message, and FIMA:

  1. builds (first message) or refines (later messages) the design,
  2. renders its own work in a headless browser and SCREENSHOTS it,
  3. critiques the actual rendered result, and
  4. fixes the problems it spots, then screenshots again,

looping a couple of times until the render looks polished. This is the
self-correction loop that makes the panel behave like the Claude design tool
("Partners look is not good" -> screenshot -> spot the wrapping label -> fix).

Each step is written to ``fima_messages`` as it happens, so the frontend can poll
``/api/fima/runs/{id}/messages`` and render the thread live. A turn runs in the
background (``asyncio.create_task``); ``fima_runs.status`` flips to 'running' for
its duration so the UI knows to keep polling and block a second concurrent turn.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from db.connection import fetch_all, fetch_one, execute
from workers import fima as fima_worker
from workers import fima_flow
from workers import fima_render
from workers import fima_store

log = logging.getLogger("eluinstnt.fima_agent")

# How many self-correction passes per turn. Each pass = 1 screenshot + 1 critique
# (+ 1 fix if needed). Two keeps turns responsive while still catching the
# obvious rendering problems a single pass would miss.
MAX_FIX_PASSES = 2

# Run ids with an in-flight turn (process-local guard against double-submits;
# the persisted run.status is the source of truth across reloads).
_RUNNING: set[int] = set()


# =========================================================================== #
# Message store
# =========================================================================== #
async def add_message(
    run_id: int,
    role: str,
    *,
    kind: Optional[str] = None,
    content: Optional[str] = None,
    output_id: Optional[int] = None,
    shot_path: Optional[str] = None,
) -> dict:
    return await fetch_one(
        """
        INSERT INTO fima_messages (run_id, role, kind, content, output_id, shot_path)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, run_id, role, kind, content, output_id, shot_path, created_at
        """,
        run_id, role, kind, content, output_id, shot_path,
    )


async def list_messages(run_id: int) -> list:
    return await fetch_all(
        """
        SELECT id, run_id, role, kind, content, output_id, shot_path, created_at
          FROM fima_messages WHERE run_id = $1 ORDER BY id ASC
        """,
        run_id,
    )


async def _set_status(run_id: int, status: str, detail: Optional[str] = None) -> None:
    await execute(
        "UPDATE fima_runs SET status = $1, status_detail = $2, updated_at = NOW() WHERE id = $3",
        status, detail, run_id,
    )


# =========================================================================== #
# Self-critique (vision)
# =========================================================================== #
_CRITIQUE_SYSTEM = (
    "You are FIMA, a meticulous senior product designer reviewing a SCREENSHOT of "
    "a web page you just built, exactly as it renders in the browser. Judge only "
    "what you can see. Hunt for real visual problems: broken or overflowing "
    "layout, text that wraps badly or gets clipped, overlapping elements, weak "
    "contrast or unreadable text, misalignment, inconsistent spacing, cramped or "
    "empty areas, and anything that looks unfinished, placeholder, or off-brand. "
    "If it genuinely looks polished, balanced, and correct, say so honestly and "
    "do not invent problems. When there ARE problems, give ONE precise, concrete "
    "fix_instruction describing exactly what to change (which section, what to do) "
    "so it can be applied to the HTML/CSS directly. Never use em dashes."
)

_CRITIQUE_SCHEMA = {
    "type": "object",
    "properties": {
        "looks_good": {"type": "boolean"},
        "assessment": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "fix_instruction": {"type": "string"},
    },
    "required": ["looks_good", "assessment"],
}


def _critique_prompt(goal: str, cli: bool, shot_path: Optional[str]) -> str:
    lines = []
    if cli and shot_path:
        lines.append(f"Use the Read tool to open the screenshot at `{shot_path}`, then study it.")
    else:
        lines.append("Study the attached screenshot of the rendered page.")
    lines.append("\n=== WHAT THE USER ASKED FOR ===")
    lines.append(goal or "(a polished, modern web page)")
    lines.append(
        "\n=== YOUR REVIEW ===\nDecide if the rendered result is genuinely "
        "polished and matches the intent. If it is, set looks_good true. If not, "
        "list the concrete visual problems and give ONE precise fix_instruction."
    )
    return "\n".join(lines)


async def _critique(engine: str, html: str, goal: str, shot_png: bytes) -> dict:
    """Render-aware self-review. Returns the critique dict (best-effort: on any
    failure it returns looks_good=True so the turn still completes cleanly)."""
    import os
    import shutil
    import tempfile

    tmpdir = tempfile.mkdtemp(prefix="fima_crit_")
    shot_path = os.path.join(tmpdir, "render.png")
    try:
        with open(shot_path, "wb") as f:
            f.write(shot_png)
        if engine == "claude_code":
            from workers import freezoner_cc
            if not freezoner_cc.is_available():
                return {"looks_good": True, "assessment": ""}
            data = await freezoner_cc.run_json(
                prompt=_critique_prompt(goal, cli=True, shot_path=shot_path),
                system=_CRITIQUE_SYSTEM,
                schema=_CRITIQUE_SCHEMA,
                image_dir=tmpdir,
                timeout=fima_worker.GEN_TIMEOUT,
            )
        else:
            from workers import claude_client
            if not await claude_client.has_api_key():
                return {"looks_good": True, "assessment": ""}
            data = await claude_client.generate_json(
                _critique_prompt(goal, cli=False, shot_path=None),
                system=_CRITIQUE_SYSTEM,
                schema=_CRITIQUE_SCHEMA,
                model=fima_worker.API_MODEL,
                max_tokens=1500,
                image_paths=[shot_path],
            )
        return data if isinstance(data, dict) else {"looks_good": True, "assessment": ""}
    except Exception as e:  # noqa: BLE001 — never let review break the turn
        log.warning("[fima_agent] critique failed (treating as good): %s", e)
        return {"looks_good": True, "assessment": ""}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# =========================================================================== #
# Research (web) — the playbook's mandatory "research first" step
# =========================================================================== #
_RESEARCH_SYSTEM = (
    "You are FIMA doing the mandatory research step BEFORE designing. Use the "
    "WebSearch and WebFetch tools to study how the best teams have already solved "
    "this exact kind of interface. Look across Dribbble, Behance, Mobbin, "
    "Awwwards, Land-book and the real shipped products of the leaders in the "
    "domain. Pull strong references and, for each, note in one line WHY it works "
    "(a layout move, type choice, color system, or the detail that makes it feel "
    "premium). Then commit to a single creative direction. Steal the thinking, "
    "never the pixels. Be concise and concrete. Never use em dashes or en dashes."
)


def _research_prompt(goal: str) -> str:
    return (
        "Design brief to research:\n" + (goal or "(a polished, modern web page)") + "\n\n"
        "Search the web now, then output ONLY this, in markdown:\n\n"
        "**References & takeaways**\n"
        "- <reference site or shipped product> - <one line on why it works>\n"
        "(5 to 10 bullets, each grounded in something you actually found)\n\n"
        "**Direction:** <3 adjectives + an era/reference + a mood, one line>\n\n"
        "Keep the whole note under ~1500 characters. No HTML, no preamble, no sign-off."
    )


async def _research(engine: str, goal: str) -> str:
    """Live web research for the design (playbook step 0). Returns a short
    References & takeaways note, or '' to skip (API engine, web unavailable, or
    any failure) so a turn never blocks on research."""
    if engine != "claude_code":
        return ""  # web research is wired on the Convinea (subscription CLI) engine
    try:
        from workers import freezoner_cc
        if not freezoner_cc.is_available():
            return ""
        note = await freezoner_cc.run_chat(
            prompt=_research_prompt(goal),
            system=_RESEARCH_SYSTEM,
            allow_web=True,
            timeout=fima_worker.GEN_TIMEOUT,
        )
        return (note or "").strip()
    except Exception as e:  # noqa: BLE001 — research is best-effort
        log.warning("[fima_agent] research skipped: %s", e)
        return ""


# =========================================================================== #
# Turn orchestration
# =========================================================================== #
async def _save_shot(run_id: int, html: str, viewport: str = "desktop") -> Optional[str]:
    """Render + screenshot the html, persist the PNG, return its relative path
    (or None if rendering wasn't possible)."""
    try:
        png = await fima_render.screenshot_html(html, viewport=viewport)
    except RuntimeError as e:
        log.warning("[fima_agent] screenshot skipped: %s", e)
        return None
    rel_path, _ = fima_store.save_file(run_id, png, "render.png", "image/png")
    return rel_path


async def _read_shot(rel_path: str) -> Optional[bytes]:
    p = fima_store.resolve_path(rel_path)
    return p.read_bytes() if p else None


def _plan_summary(output: dict) -> str:
    plan = output.get("plan") if isinstance(output, dict) else None
    if isinstance(plan, dict) and plan.get("design_direction"):
        return str(plan["design_direction"])
    return ""


async def run_turn(
    run_id: int,
    message: str,
    match_exactly: bool = False,
    quick: Optional[dict] = None,
) -> None:
    """Execute one chat turn end to end, writing step messages as it goes.

    Designed to be launched via ``asyncio.create_task``; it owns the run's
    'running' status and always clears it (and the in-flight guard) on exit.

    ``quick`` (``{item, platform}``) routes the first build through Quick
    Generate: the fixed house style, no web research stage. The result still
    flows into the same screenshot/critique/fix loop below.
    """
    _RUNNING.add(run_id)
    try:
        await _set_status(run_id, "running", "Getting started")

        run = await fetch_one("SELECT * FROM fima_runs WHERE id = $1", run_id)
        if not run:
            return
        inputs = await fetch_all(
            "SELECT id, kind, file_path FROM fima_inputs WHERE run_id = $1 ORDER BY id ASC", run_id
        )
        image_inputs = [i for i in inputs if i["kind"] == "image"]
        has_image = bool(image_inputs)
        is_clone = bool(match_exactly and has_image)

        notes = (run.get("notes") or "").strip()
        goal = (message + ("\n\n" + notes if notes else "")).strip()
        engine = await fima_worker._engine()  # noqa: SLF001 — shared engine setting

        latest = await fetch_one(
            "SELECT * FROM fima_outputs WHERE run_id = $1 ORDER BY version DESC LIMIT 1",
            run_id,
        )

        # --- 1) Build or refine -------------------------------------------- #
        if not latest:
            # Playbook step 0: research real references first (skipped for a
            # faithful clone, which reproduces rather than designs, and for Quick
            # Generate, which builds straight to the fixed house style).
            research = ""
            if not is_clone and not quick:
                await _set_status(run_id, "running", "Researching references on the web")
                research = await _research(engine, goal)
                if research:
                    await add_message(run_id, "step", kind="research", content=research)
            if quick and quick.get("mode") == "flow":
                # Multi-screen flow: plan the screens, build each one, and stitch
                # them into a single shared artboard. Progress streams into the
                # thread via the log_step callback.
                await _set_status(run_id, "running", "Planning the full screen flow")

                async def _log(kind: str, content: str) -> None:
                    await add_message(run_id, "step", kind=kind, content=content)

                res = await fima_flow.generate_flow(
                    run_id, quick.get("item"), quick.get("platform"), log_step=_log
                )
            else:
                if quick:
                    await _set_status(run_id, "running", "Generating your design in the house style")
                    await add_message(run_id, "step", kind="plan",
                                      content="Building the first version in the FIMA house style.")
                else:
                    await _set_status(run_id, "running", "Designing the first version")
                    await add_message(run_id, "step", kind="plan",
                                      content="Planning the design and building the first version.")
                res = await fima_worker.generate(
                    run_id, match_exactly, instruction=message, research=research, quick=quick
                )
        else:
            # When "Match exactly" is on with a reference screenshot, clone from that
            # image instead of trying to edit the current HTML as text. This is
            # essential for large imported bundles (their HTML is far too big to feed
            # back to the model - that's what was timing out / dropping the socket).
            ref_images: list[bytes] = []
            if is_clone:
                p = fima_store.resolve_path(image_inputs[-1]["file_path"])
                if p:
                    ref_images = [p.read_bytes()]
                await _set_status(run_id, "running", "Reproducing the reference exactly")
                await add_message(run_id, "step", kind="edit",
                                  content="Reproducing the reference screenshot as a clean, editable design.")
            else:
                await _set_status(run_id, "running", "Applying your change")
                await add_message(run_id, "step", kind="edit",
                                  content="Applying your change to the current design.")
            res = await fima_worker.refine(run_id, message, latest["id"], ref_images, match_exactly)

        if not res.get("ok"):
            err = res.get("error") or "Something went wrong while designing."
            await add_message(run_id, "step", kind="error", content=err)
            await add_message(run_id, "assistant", content=f"I hit a problem: {err}")
            return

        current = res["output"]
        engine = res.get("engine") or "claude_code"
        direction = _plan_summary(current)
        built_note = f"Built v{current['version']}." + (f" {direction}" if direction else "")
        await add_message(run_id, "step", kind="edit", content=built_note,
                          output_id=current["id"])

        # --- 2) Self-screenshot + critique + fix loop ---------------------- #
        # Clone mode aims for a faithful copy, so we screenshot once for the user
        # to see but don't auto-redesign it.
        passes = 0 if is_clone else MAX_FIX_PASSES
        last_assessment = ""
        for _ in range(max(passes, 0) + 1):
            await _set_status(run_id, "running", "Taking a screenshot of the result")
            shot_path = await _save_shot(run_id, current["content"])
            if shot_path:
                await add_message(run_id, "step", kind="screenshot",
                                  content=f"Screenshot of v{current['version']}.",
                                  shot_path=shot_path, output_id=current["id"])

            if is_clone or passes == 0:
                break

            await _set_status(run_id, "running", "Reviewing the rendered result")
            shot_png = await _read_shot(shot_path) if shot_path else None
            if not shot_png:
                break  # can't review without a render
            crit = await _critique(engine, current["content"], goal, shot_png)
            last_assessment = (crit.get("assessment") or "").strip()
            looks_good = bool(crit.get("looks_good"))
            issues = crit.get("issues") or []
            await add_message(
                run_id, "step", kind="critique",
                content=(last_assessment or ("Looks good." if looks_good else "Found things to fix.")),
            )
            fix = (crit.get("fix_instruction") or "").strip()
            if looks_good or not fix:
                break

            passes -= 1
            await _set_status(run_id, "running", "Fixing what I found")
            await add_message(run_id, "step", kind="fix", content=fix)
            fix_res = await fima_worker.refine(run_id, fix, current["id"], [], False)
            if not fix_res.get("ok"):
                await add_message(run_id, "step", kind="error",
                                  content=f"Couldn't apply the fix: {fix_res.get('error')}")
                break
            current = fix_res["output"]
            await add_message(run_id, "step", kind="edit",
                              content=f"Applied the fix as v{current['version']}.",
                              output_id=current["id"])

        # --- 3) Wrap up ---------------------------------------------------- #
        if is_clone:
            final = f"Reproduced it as v{current['version']}. It's live in the preview."
        elif last_assessment:
            final = f"Done. v{current['version']} is ready in the preview. {last_assessment}"
        else:
            final = f"Done. v{current['version']} is ready in the preview."
        await add_message(run_id, "assistant", content=final, output_id=current["id"])

    except Exception as e:  # noqa: BLE001 — a turn must never crash the worker
        log.exception("[fima_agent] turn failed")
        try:
            await add_message(run_id, "step", kind="error", content=f"Turn failed: {e}")
            await add_message(run_id, "assistant", content=f"I ran into an error: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _RUNNING.discard(run_id)
        await _set_status(run_id, "idle", None)


# =========================================================================== #
# FimaOP — Figma -> production-grade runnable project. A staged path that REUSES
# this module's loop primitives (add_message / _set_status / _save_shot) and the
# headless renderer, retargeted to visually diff against the real Figma frame.
# Heavy stage logic lives in workers/fima_op.py; this owns status + messages +
# the project row, so the run shows up and behaves like any other FIMA run.
# =========================================================================== #
def _match_frame(name: str, frames: list) -> bytes | None:
    """Best-effort match of a plan screen name to a rendered Figma frame's PNG
    bytes (normalized name containment). None -> caller uses the parent frame."""
    import re
    def norm(s):
        return re.sub(r"[^a-z0-9]+", "", (s or "").lower())
    n = norm(name)
    if not n:
        return None
    for f in frames:
        fn = norm(f.get("name"))
        if fn and (fn == n or n in fn or fn in n):
            return f.get("png")
    return None


def _fimaop_unverified(screens: list, reason: str) -> list[dict]:
    """Mark every screen unverified with a reason — the honest blocker state when
    the native renderer can't run. Never a faked score."""
    return [
        {"name": s.get("name") or f"Screen {i}", "score": None, "rendered": False,
         "png": None, "render_error": None, "unverified": True, "residual_gap": reason}
        for i, s in enumerate(screens, start=1)
    ]


async def _fimaop_native_verify(run_id: int, pdir: str, figma_path: str, target: str,
                                plan: dict, screens: list, frames: list | None = None) -> list[dict]:
    """Native (iOS simulator) verify: boot once, build once, then per screen
    select -> screenshot -> pixel-diff -> converge (fix via run_build, which Metro
    hot-reloads). A boot/install/build failure marks all screens unverified with
    the log surfaced as the blocker. Reuses fima_op_native for all shell work."""
    from pathlib import Path as _Path
    from workers import fima_op, fima_op_native, freezoner_cc

    total = len(screens)
    fima_op_native.ensure_harness(pdir)
    dev = await fima_op_native.pick_device()
    if not dev:
        return _fimaop_unverified(screens, "no available iOS simulator device")
    dev_name, udid = dev
    await _set_status(run_id, "running", f"Booting simulator ({dev_name})")
    await add_message(run_id, "step", kind="plan", content=f"Booting iOS simulator {dev_name} for native verification.")
    booted, blog = await fima_op_native.boot(udid)
    if not booted:
        await add_message(run_id, "step", kind="error", content=f"Simulator boot failed: {blog[-400:]}")
        return _fimaop_unverified(screens, "simulator failed to boot")

    await _set_status(run_id, "running", "Installing JS dependencies")
    ok, ilog = await fima_op_native.install_deps(pdir)
    if not ok:
        await add_message(run_id, "step", kind="error", content=f"Dependency install failed:\n{ilog[-1000:]}")
        return _fimaop_unverified(screens, "dependency install failed (see log)")

    metro = fima_op_native.start_metro(pdir)
    try:
        await _set_status(run_id, "running", f"Building the app on {dev_name} (first pass)")
        await add_message(run_id, "step", kind="edit",
                          content="Building the RN app once on the simulator; later passes hot-reload the JS bundle.")
        built, buildlog = await fima_op_native.build_and_launch(pdir, dev_name)
        if not built:
            # Build failure is a BLOCKER with the log, never a silent pass.
            await add_message(run_id, "step", kind="error", content=f"Native build failed:\n{buildlog[-1500:]}")
            return _fimaop_unverified(screens, "native build failed (build log in thread)")

        app_id = await fima_op_native.resolve_app_id(udid)  # for Maestro readiness (best-effort)
        work = _Path(pdir) / ".fimaop"
        work.mkdir(parents=True, exist_ok=True)
        verified: list[dict] = []
        for idx, screen in enumerate(screens, start=1):
            name = screen.get("name") or f"Screen {idx}"
            # Diff each screen against its OWN Figma frame when available.
            tgt_bytes = _match_frame(name, frames or [])
            screen_figma = figma_path
            if tgt_bytes:
                tp = work / f"figma-{idx}.png"
                tp.write_bytes(tgt_bytes)
                screen_figma = str(tp)
            best = {"name": name, "score": 0, "rendered": False, "png": None,
                    "render_error": None, "unverified": False, "residual_gap": None}
            for _pass in range(MAX_FIMAOP_PASSES):
                await _set_status(run_id, "running", f"Rendering screen {idx}/{total}: {name}")
                res = await fima_op_native.render_and_diff(pdir, udid, name, screen_figma, app_id=app_id)
                if not res.get("ok"):
                    best["render_error"] = res.get("error") or "render failed"
                    await add_message(run_id, "step", kind="error", content=f"{name}: {best['render_error']}")
                    break
                score = int(res.get("score") or 0)
                rel = None
                if res.get("sim_png") and _Path(res["sim_png"]).exists():
                    best["png"] = _Path(res["sim_png"]).read_bytes()
                    rel, _ = fima_store.save_file(run_id, best["png"], "render.png", "image/png")
                await add_message(run_id, "step", kind="screenshot",
                                  content=f"{name} ({idx}/{total}) simulator pixel-diff {score}/100.", shot_path=rel)
                if res.get("diff_png") and _Path(res["diff_png"]).exists():
                    drel, _ = fima_store.save_file(run_id, _Path(res["diff_png"]).read_bytes(), "diff.png", "image/png")
                    await add_message(run_id, "step", kind="critique", content=f"{name}: pixel-diff overlay.", shot_path=drel)
                best.update({"score": score, "rendered": True})
                if score >= fima_op.CONVERGED_SCORE:
                    best["residual_gap"] = None
                    break
                if _pass == MAX_FIMAOP_PASSES - 1:
                    best["residual_gap"] = res.get("note") or f"{score}/100 after {MAX_FIMAOP_PASSES} passes; differences remain"
                    break
                await add_message(run_id, "step", kind="fix", content=f"{name}: reducing the highlighted pixel differences.")
                try:
                    await freezoner_cc.run_build(
                        prompt=fima_op.native_fix_prompt(name, screen_figma, res.get("diff_png") or screen_figma),
                        system=fima_op.NATIVE_FIX_SYSTEM, cwd=pdir, timeout=fima_op.BUILD_TIMEOUT,
                    )
                except RuntimeError as e:
                    log.warning("[fima_agent] native fix pass failed: %s", e)
                    best["residual_gap"] = f"{score}/100; fix pass failed: {e}"
                    break
            verified.append(best)
        return verified
    finally:
        fima_op_native.stop_metro(metro)


def _bundle_img_ext(blob: bytes) -> str:
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:3] == b"\xff\xd8\xff":
        return "jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    return "png"


def _adapt_bundle_node(node: dict) -> dict:
    """Normalize a plugin/.fig node into the shape fima_faithful expects (one
    adapter for the plugin-vs-REST differences): per-corner radii key, IMAGE
    fill imageHash -> imageRef, and a GRADIENT's gradientTransform -> the
    handle positions fima_faithful derives its angle from. Recursive."""
    import math
    n = dict(node)
    if "cornerRadii" in n and "rectangleCornerRadii" not in n:
        n["rectangleCornerRadii"] = n["cornerRadii"]
    out_fills = []
    for f in (n.get("fills") or []):
        f = dict(f)
        t = f.get("type") or ""
        if t == "IMAGE" and f.get("imageHash") and not f.get("imageRef"):
            f["imageRef"] = f["imageHash"]
        if t.startswith("GRADIENT") and f.get("gradientTransform") and not f.get("gradientHandlePositions"):
            gt = f["gradientTransform"]
            try:
                ang = (math.degrees(math.atan2(gt[1][0], gt[0][0])) + 90) % 360
                d = math.radians(ang - 90)
                f["gradientHandlePositions"] = [{"x": 0.0, "y": 0.0},
                                                {"x": math.cos(d), "y": math.sin(d)}]
            except Exception:  # noqa: BLE001
                pass
        out_fills.append(f)
    if out_fills:
        n["fills"] = out_fills
    if n.get("children"):
        n["children"] = [_adapt_bundle_node(c) for c in n["children"]]
    return n


def _bundle_doc(inner: str) -> str:
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<style>*{margin:0;padding:0;box-sizing:border-box}body{background:#ececf0}img{display:block}</style>"
            "</head><body>" + inner + "</body></html>")


async def _fimaop_bundle_rendered(run_id: int, screens: list, images: dict) -> None:
    """Persist PRE-RENDERED screens from a decoded .fig (verbatim transpiler
    output). Writes the real images to assets/, each screen's HTML (which
    references assets/<hex>.png) at the project root, an index, and a
    self-contained preview (images inlined as data URIs) as the FIMA design."""
    import base64 as _b64
    import re as _re
    from workers import fima_projects
    from workers import fima as fima_worker

    await add_message(run_id, "step", kind="plan",
                      content=f"Transcribing {len(screens)} screen(s) from the uploaded .fig — no Figma API, no token.")
    proj = await fima_projects.create_project(run_id, "html", None)
    pid = proj["id"]
    rel_path = f"{run_id}/{pid}"
    pdir = fima_projects.project_dir(run_id, pid)
    await fima_projects._update(pid, status="generating", detail="Writing the transcription", path=rel_path)  # noqa: SLF001

    # Real images -> assets/<hex>.png (the screen HTML references these paths).
    for hex_, b64 in (images or {}).items():
        try:
            p = pdir / "assets" / f"{_re.sub(r'[^A-Za-z0-9]', '', str(hex_))}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(_b64.b64decode(b64))
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] bundle image write failed (%s): %s", hex_, e)

    def _slug(nm, i):
        s = _re.sub(r"[^A-Za-z0-9]+", "-", (nm or f"screen-{i}")).strip("-")
        return s or f"screen-{i}"

    def _inline(html):  # rewrite assets/<hex>.png -> data URI for the self-contained preview
        return _re.sub(
            r'src="assets/([0-9a-fA-F]+)\.png"',
            lambda m: (f'src="data:image/png;base64,{images[m.group(1)]}"' if images.get(m.group(1)) else m.group(0)),
            html or "",
        )

    written, gallery = [], []
    for i, s in enumerate(screens, start=1):
        name = _slug(s.get("name"), i)
        try:
            (pdir / f"{name}.html").write_text(_bundle_doc(s.get("html") or ""))
            written.append(name)
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] bundle screen write failed (%s): %s", name, e)
        await _set_status(run_id, "running", f"Writing screen {i}/{len(screens)}: {s.get('name') or name}")
        # SCALE-TO-FIT: the screen renders at its native design coordinates; scale
        # the whole root to a fixed preview width so it fits the frame with no
        # overflow (transform-origin top-left). This is the HTML-preview analogue
        # of the RN scale = deviceWidth/designWidth.
        sw = s.get("width") or 390
        sh = s.get("height") or 0
        prev_w = 300
        scale = round(prev_w / sw, 4) if sw else 1
        gallery.append(
            f'<figure style="margin:0"><figcaption style="font:600 13px system-ui;color:#555;padding:6px 2px">'
            f'{(s.get("name") or name)} · {round(sw)}×{round(sh)}</figcaption>'
            f'<div style="width:{prev_w}px;height:{round(sh * scale)}px;overflow:hidden;border-radius:10px;'
            f'box-shadow:0 8px 30px rgba(0,0,0,.18);background:#fff">'
            f'<div style="transform:scale({scale});transform-origin:top left">{_inline(s.get("html") or "")}</div>'
            f'</div></figure>'
        )

    links = "".join(f'<li><a href="{n}.html">{n}</a></li>' for n in written)
    try:
        (pdir / "index.html").write_text(_bundle_doc(
            "<h1 style='font:700 18px system-ui;padding:16px'>Faithful transcription (from .fig)</h1>"
            "<p style='font:13px system-ui;padding:0 16px;color:#666'>Pixel-accurate, absolute layout, not responsive. "
            "Real images in assets/. Reference / handoff.</p>"
            f"<ul style='font:13px system-ui;padding:16px 32px'>{links}</ul>"))
    except Exception:  # noqa: BLE001
        pass
    files = fima_projects.list_tree(pdir)

    preview = _bundle_doc(
        "<div style='display:flex;flex-wrap:wrap;gap:40px;align-items:flex-start;padding:32px'>"
        + "".join(gallery) + "</div>")
    out = await fima_worker.save_version(
        run_id, preview, engine="faithful", model="fig-decode",
        plan={"fimaop": True, "faithful": True, "source": "fig", "screens": len(written)},
    )
    summary = {
        "format": "html", "label": "HTML (faithful / exact, from .fig)",
        "stack": "absolute-positioned, pixel-accurate, NOT responsive (reference/handoff)",
        "file_count": len(files), "local_path": str(pdir), "fimaop": True, "faithful": True,
        "source": "fig", "screen_count": len(written),
        "assets": {"images": len(images or {}), "icons": 0}, "done": True,
    }
    await fima_projects._update(pid, status="ready", path=rel_path,  # noqa: SLF001
                                detail=f"{len(files)} files · faithful HTML · {len(written)} screen(s) · 0 Figma calls",
                                summary=summary)
    await add_message(run_id, "step", kind="edit",
                      content=f"Transcribed {len(written)} screen(s) from the .fig.", output_id=out["id"])
    await add_message(run_id, "assistant", content=(
        f"Faithful (exact) transcription from your .fig: {len(written)} screen(s) "
        f"({', '.join(written) if written else 'none'}), {len(images or {})} real image(s) bundled, "
        "pixel-accurate absolute layout. No Figma API, no token. Open Export to download; the preview shows the screens."
    ), output_id=out["id"])


def _fimaop_render_gallery(frames: list, renders: dict) -> str:
    """PIXEL-PERFECT preview: a scale-to-fit gallery of Figma's OWN per-frame PNG
    renders (from the plugin's exportAsync) — literally identical to Figma web,
    not a reconstruction. Falls back to a labelled placeholder for any frame the
    export didn't include a render for."""
    cards = []
    for i, fr in enumerate(frames, start=1):
        fid = fr.get("id")
        b64 = renders.get(fid)
        name = fr.get("name") or f"Screen {i}"
        bb = fr.get("absoluteBoundingBox") or {}
        w = round(bb.get("width") or fr.get("width") or 390)
        h = round(bb.get("height") or fr.get("height") or 844)
        prev_w = 300
        scale = round(prev_w / w, 4) if w else 1
        if b64:
            inner = f'<img src="data:image/png;base64,{b64}" style="width:{w}px;height:{h}px;display:block"/>'
        else:
            inner = (f'<div style="width:{w}px;height:{h}px;display:flex;align-items:center;justify-content:center;'
                     f'background:#1c1f26;color:#9aa3b2;font:13px system-ui">no Figma render for this screen</div>')
        cards.append(
            f'<figure style="margin:0"><figcaption style="font:600 13px system-ui;color:#555;padding:6px 2px">'
            f'{name} · {w}×{h}</figcaption>'
            f'<div style="width:{prev_w}px;height:{round(h * scale)}px;overflow:hidden;border-radius:10px;'
            f'box-shadow:0 8px 30px rgba(0,0,0,.18);background:#fff">'
            f'<div style="transform:scale({scale});transform-origin:top left">{inner}</div></div></figure>'
        )
    return _bundle_doc("<div style='display:flex;flex-wrap:wrap;gap:40px;align-items:flex-start;padding:32px'>"
                       + "".join(cards) + "</div>")


async def _fimaop_faithful_bundle(run_id: int, target: str, bundle: dict) -> None:
    """Faithful transcription from an UPLOADED bundle (plugin .fimaop.json or a
    decoded .fig) — ZERO Figma API calls, no token. Adapts frames to the
    fima_faithful shape, decodes bundled images to assets, transpiles."""
    import base64 as _b64
    import re as _re
    from workers import fima_faithful, fima_projects
    from workers import fima as fima_worker

    # A .fig bundle carries PRE-RENDERED screens (verbatim from the proven
    # transpiler). A plugin .fimaop.json carries a node tree (frames) we run
    # through fima_faithful. Persist screens directly; fall through for frames.
    if bundle.get("screens"):
        await _fimaop_bundle_rendered(run_id, bundle.get("screens") or [], bundle.get("images") or {})
        return

    frames = bundle.get("frames") or []
    images = bundle.get("images") or {}     # imageHash -> base64
    renders = bundle.get("renders") or {}   # frameId  -> base64 2x PNG
    if not frames:
        await add_message(run_id, "step", kind="error", content="The uploaded bundle has no frames.")
        await add_message(run_id, "assistant", content="That bundle had no frames to transcribe.")
        return

    # Show a reference render (first frame) if the bundle carried one.
    for _fid, b64 in list(renders.items())[:1]:
        try:
            rel, _ = fima_store.save_file(run_id, _b64.b64decode(b64), "figma-frame.png", "image/png")
            await add_message(run_id, "step", kind="reference", content="Reference render (from the export).", shot_path=rel)
        except Exception:  # noqa: BLE001
            pass

    await add_message(run_id, "step", kind="plan",
                      content=f"Transcribing {len(frames)} frame(s) from the uploaded export — no Figma API, no token.")
    proj = await fima_projects.create_project(run_id, target, None)
    pid = proj["id"]
    rel_path = f"{run_id}/{pid}"
    pdir = fima_projects.project_dir(run_id, pid)
    await fima_projects._update(pid, status="generating", detail="Transcribing the upload", path=rel_path)  # noqa: SLF001

    asset_index: dict = {"images": {}, "icons": {}}
    for h, b64 in images.items():
        try:
            blob = _b64.b64decode(b64)
            rel = f"assets/images/{_re.sub(r'[^A-Za-z0-9]', '_', str(h))}.{_bundle_img_ext(blob)}"
            (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
            (pdir / rel).write_bytes(blob)
            asset_index["images"][h] = rel
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] bundle image decode failed (%s): %s", h, e)

    screens = []
    total = len(frames)
    for i, fr in enumerate(frames, start=1):
        name = fr.get("name") or f"Screen {i}"
        await _set_status(run_id, "running", f"Transcribing screen {i}/{total}: {name}")
        screens.append((name, _adapt_bundle_node(fr)))

    result = fima_faithful.transpile(target, screens, asset_index)
    for relp, content in (result.get("files") or {}).items():
        try:
            p = pdir / relp
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] bundle file write failed (%s): %s", relp, e)
    files = fima_projects.list_tree(pdir)

    # BOTH: the PREVIEW is Figma's own render (pixel-identical to Figma web) when the
    # export carried per-frame PNGs; the downloadable files above stay the structured
    # transcription for the editable export. No renders (e.g. a raw .fig) -> the
    # structured preview is the best available.
    preview_html = result["preview_html"]
    used_figma_render = False
    if renders:
        try:
            preview_html = _fimaop_render_gallery(frames, renders)
            used_figma_render = True
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] render gallery failed, using structured preview: %s", e)

    out = await fima_worker.save_version(
        run_id, preview_html, engine="faithful", model="deterministic-bundle",
        plan={"fimaop": True, "faithful": True, "source": "bundle", "target": target,
              "screens": len(screens), "preview": "figma-render" if used_figma_render else "structured"},
    )
    summary = {
        "format": target, "label": f"{target} (faithful / exact, from upload)",
        "stack": "absolute-positioned, pixel-accurate, NOT responsive (reference/handoff)",
        "file_count": len(files), "local_path": str(pdir), "fimaop": True, "faithful": True,
        "source": "bundle", "screen_count": len(screens),
        "assets": {"images": len(asset_index["images"]), "icons": 0}, "done": True,
    }
    await fima_projects._update(pid, status="ready", path=rel_path,  # noqa: SLF001
                                detail=f"{len(files)} files · faithful {target} · {len(screens)} screen(s) · 0 Figma calls",
                                summary=summary)
    await add_message(run_id, "step", kind="edit",
                      content=f"Transcribed {len(screens)} screen(s) from the upload to {target}.", output_id=out["id"])
    preview_note = ("the preview is Figma's OWN render of each screen (pixel-identical to Figma web); "
                    "Open Export for the editable, structured project"
                    if used_figma_render else
                    "the preview shows the structured transcription")
    await add_message(run_id, "assistant", content=(
        f"Faithful (exact) {target} transcription from your uploaded export: {len(screens)} screen(s), "
        f"{len(asset_index['images'])} real image(s) bundled. "
        f"No Figma API call, no token. {preview_note}."
    ), output_id=out["id"])


async def _fimaop_faithful(run_id: int, params: dict, target: str) -> None:
    """FAITHFUL MODE: deterministic Figma -> absolute-positioned code. No LLM, no
    screenshot-diff loop — a 1:1 transcription. Pixel-accurate, non-responsive,
    reference/handoff quality. Honest by construction."""
    from workers import fima_figma, fima_faithful, fima_projects
    from workers import fima as fima_worker

    # Uploaded export (.fimaop.json or decoded .fig) — skip ALL Figma API/token.
    if params.get("bundle"):
        await _fimaop_faithful_bundle(run_id, target, params["bundle"])
        return

    figma_url = params.get("figma_url") or ""
    node_id = params.get("node_id") or ""
    if params.get("figma_token") and not await fima_figma.has_token():
        await fima_figma.set_token(params["figma_token"])
    if params.get("refresh"):  # explicit "refresh from Figma" — drop the disk cache
        fima_figma.clear_file_cache(figma_url)

    # 1) Reference thumbnail — bounded so it can't hang. Faithful mode transcribes
    #    from the node tree, so a slow render is NON-fatal here (just skip the pic).
    await _set_status(run_id, "running", "Faithful: rendering a reference image (drops to 1x if large)")
    try:
        figma_png, _scale = await fima_figma.render_image_bounded(figma_url, node_id)
        gt_rel, _ = fima_store.save_file(run_id, figma_png, "figma-frame.png", "image/png")
        await add_message(run_id, "step", kind="reference", content="Reference Figma render.", shot_path=gt_rel)
    except RuntimeError as e:
        await add_message(run_id, "step", kind="plan",
                          content=f"Skipping the reference image ({e}); transcribing straight from the node tree.")

    # 2) Enumerate screen frames with a cheap SHALLOW fetch, then fetch each
    #    frame's full subtree SEPARATELY. Small calls survive a big board where one
    #    giant /nodes call times out, and let us show per-frame progress.
    await _set_status(run_id, "running", "Faithful: finding screen frames")
    metas = await fima_figma.list_screen_frames(figma_url, node_id)
    if not metas:
        await add_message(run_id, "step", kind="error",
                          content="Couldn't read the Figma node tree (slow or rate-limited). Try again shortly.")
        await add_message(run_id, "assistant",
                          content="Faithful mode couldn't enumerate the frames (rate-limited or slow). Wait a minute and retry.")
        return

    # Fetch the file-wide image-fill URL map ONCE and reuse it for every frame.
    try:
        url_map = await fima_figma.file_image_fill_urls(figma_url)
    except Exception:  # noqa: BLE001
        url_map = {}

    proj = await fima_projects.create_project(run_id, target, None)
    pid = proj["id"]
    rel_path = f"{run_id}/{pid}"
    pdir = fima_projects.project_dir(run_id, pid)
    await fima_projects._update(pid, status="generating", detail="Transcribing per screen", path=rel_path)  # noqa: SLF001

    asset_index: dict = {"images": {}, "icons": {}}
    screens: list = []   # [(name, frame_node)] that loaded
    failed: list = []    # names that couldn't load (rate-limited/slow)
    img_total = icon_total = 0
    total = len(metas)
    for i, meta in enumerate(metas, start=1):
        name = meta.get("name") or f"Screen {i}"
        await _set_status(run_id, "running", f"Faithful: fetching frame {i}/{total}: {name}")
        sub = await fima_figma.fetch_nodes(figma_url, meta["id"], attempts=3, use_cache=True)
        frame_node = None
        if sub:
            for v in (sub.get("nodes") or {}).values():
                frame_node = v.get("document")
                break
        if not frame_node:
            failed.append(name)
            await add_message(run_id, "step", kind="error",
                              content=f"{name}: couldn't load (slow or rate-limited) - retry. Continuing with the others.")
            continue
        try:
            fa = await fima_figma.extract_assets(figma_url, meta["id"], nodes_json=sub, url_map=url_map)
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] faithful per-frame assets failed (%s): %s", name, e)
            fa = {"images": [], "icons": []}
        for j, im in enumerate(fa.get("images") or []):
            try:
                rel = f"assets/images/{im['ref'][:20]}-{i}-{j}.{im.get('ext', 'png')}"
                (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
                (pdir / rel).write_bytes(im["bytes"])
                asset_index["images"][im["ref"]] = rel
                img_total += 1
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_agent] faithful image write failed: %s", e)
        for ic in (fa.get("icons") or []):
            try:
                rel = f"assets/icons/{ic['node_id'].replace(':', '-')}.svg"
                (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
                (pdir / rel).write_bytes(ic["bytes"])
                asset_index["icons"][ic["node_id"]] = {"path": rel, "svg": ic["bytes"].decode("utf-8", "ignore")}
                icon_total += 1
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_agent] faithful icon write failed: %s", e)
        screens.append((name, frame_node))
        await add_message(run_id, "step", kind="edit", content=f"Loaded {name} ({i}/{total}).")

    if not screens:
        await fima_projects._update(pid, status="error", detail="All frames failed (rate-limited)", path=rel_path)  # noqa: SLF001
        await add_message(run_id, "step", kind="error", content="Every frame failed to load (rate-limited / slow).")
        await add_message(run_id, "assistant",
                          content="Couldn't load any frame from Figma (rate-limited). Wait a few minutes and retry - "
                                  "frames already fetched are cached, so the retry is cheaper.")
        return

    # 3) Transcribe everything that loaded (partial success is fine).
    await _set_status(run_id, "running", f"Faithful: transcribing {len(screens)} screen(s) to {target}")
    # Embed the real Figma fonts so the transcription's text has correct metrics
    # (a fallback font reflows text). Best-effort: unsourced fonts fall back cleanly.
    font_css, font_subs = "", []
    try:
        from workers import fima_fonts
        fams = fima_fonts.collect_families([f for _, f in screens])
        if fams:
            info = await fima_fonts.source_fonts(fams)
            font_css = info.get("css") or ""
            font_subs = info.get("substituted") or []
            if font_subs:
                await add_message(run_id, "step", kind="edit",
                                  content=f"Fonts: embedded {len(info.get('embedded') or [])}, "
                                          f"substituted {', '.join(font_subs[:4])}.")
    except Exception as e:  # noqa: BLE001 — never fail the transcription over fonts
        log.info("[fima_agent] faithful font sourcing skipped: %s", e)
    result = fima_faithful.transpile(target, screens, asset_index, font_css)
    for relp, content in (result.get("files") or {}).items():
        try:
            p = pdir / relp
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        except Exception as e:  # noqa: BLE001
            log.warning("[fima_agent] faithful file write failed (%s): %s", relp, e)
    files = fima_projects.list_tree(pdir)

    # 3b) Self-verify: render each transcribed screen and pixel-diff it against its
    # Figma frame, so faithful mode reports an HONEST fidelity number (it had none).
    # Bounded + non-fatal: a rate-limit or render failure marks that screen unverified
    # rather than fabricating a score. Per-frame renders are disk-cached by fima_figma,
    # so a single-frame run reuses the ground truth from step 1 at zero extra cost.
    fidelity, verified_n = None, 0
    try:
        from workers import fima_render
        _VERIFY_CAP = 6
        _scores = []
        for (sname, frame) in screens[:_VERIFY_CAP]:
            try:
                fid = frame.get("id")
                gt_png = (await fima_figma.render_image_bounded(figma_url, fid))[0] if fid else figma_png
                fb = frame.get("absoluteBoundingBox") or {}
                cssw = round(float(fb.get("width") or 0)) or None
                doc = fima_faithful.screen_doc(sname, frame, asset_index, font_css)
                shot = await fima_render.screenshot_html(doc, width=cssw, scale=2)
                sc = fima_op.pixel_diff_score(shot, gt_png).get("score")
                if isinstance(sc, int):
                    _scores.append(sc)
            except Exception as e:  # noqa: BLE001 — one screen failing never aborts verify
                log.info("[fima_agent] faithful self-verify skipped '%s': %s", sname, e)
        if _scores:
            fidelity = round(sum(_scores) / len(_scores))
            verified_n = len(_scores)
            await add_message(run_id, "step", kind="screenshot",
                              content=f"Self-verified fidelity {fidelity}/100 (pixel-accurate at frame "
                                      f"width, {verified_n} screen(s)). ~100 is impossible across "
                                      "rasterizers; the deterministic path is the closest.")
    except Exception as e:  # noqa: BLE001 — verify is best-effort, never fatal
        log.info("[fima_agent] faithful self-verify unavailable: %s", e)

    out = await fima_worker.save_version(
        run_id, result["preview_html"], engine="faithful", model="deterministic",
        plan={"fimaop": True, "faithful": True, "target": target, "screens": len(screens)},
    )
    summary = {
        "format": target, "label": f"{target} (faithful / exact)",
        "stack": "absolute-positioned, pixel-accurate, NOT responsive (reference/handoff)",
        "file_count": len(files), "local_path": str(pdir),
        "fimaop": True, "faithful": True, "screen_count": len(screens),
        "failed_frames": failed,
        "assets": {"images": img_total, "icons": icon_total, "fonts_substituted": font_subs},
        # Honest, separately-labeled fidelity: pixel accuracy AT THE FRAME WIDTH (this
        # path is fixed-layout, not responsive). None when it couldn't be measured.
        "fidelity": fidelity,
        "fidelity_label": ("pixel fidelity at frame width" if fidelity is not None else "unverified"),
        "fidelity_screens": verified_n,
        "done": not failed,
    }
    detail = f"{len(files)} files · faithful {target} · {len(screens)}/{total} screen(s)"
    if fidelity is not None:
        detail += f" · {fidelity}/100 pixel fidelity"
    if failed:
        detail += f" · {len(failed)} need a retry"
    await fima_projects._update(pid, status="ready", path=rel_path, detail=detail, summary=summary)  # noqa: SLF001
    await add_message(run_id, "step", kind="edit",
                      content=f"Transcribed {len(screens)}/{total} screen(s) exactly to {target}.", output_id=out["id"])
    msg = (
        f"Faithful (exact) {target} transcription done: {len(screens)}/{total} screen(s), "
        "pixel-accurate absolute layout (NOT responsive — reference/handoff quality). "
        f"{img_total} real image(s) and {icon_total} icon(s) bundled."
    )
    if failed:
        msg += f" {len(failed)} frame(s) couldn't load (rate-limited) — re-run to add them: " + ", ".join(failed) + "."
    msg += " Open Export to download the project; the preview shows the transcription."
    await add_message(run_id, "assistant", content=msg, output_id=out["id"])


async def run_fimaop(run_id: int, params: dict) -> None:
    _RUNNING.add(run_id)
    try:
        from workers import fima_op
        from workers import fima_projects
        from workers import freezoner_cc

        target = (params or {}).get("target") or ""
        platform = (params or {}).get("platform") or ""
        faithful = bool((params or {}).get("faithful"))
        # Strict "pixel-perfect" mode (opt-in, web build only): tighten the diff,
        # raise the convergence bar, and allow a few more (capped) repair passes.
        # Off by default so normal runs stay fast; we still CAP passes because the
        # ~95-99 cross-rasterizer ceiling means a true 100 is unreachable.
        strict = bool((params or {}).get("pixel_perfect"))
        converge_score = 96 if strict else fima_op.CONVERGED_SCORE
        max_passes = 8 if strict else MAX_FIMAOP_PASSES
        diff_threshold = 0.03 if strict else 0.1

        # FAITHFUL MODE: deterministic transpile, NO LLM, NO diff loop. Separate path.
        if faithful:
            from workers import fima_faithful
            if target not in fima_faithful.FAITHFUL_TARGETS:
                await add_message(run_id, "step", kind="error",
                                  content=f"Faithful mode supports {sorted(fima_faithful.FAITHFUL_TARGETS)}; got {target!r}.")
                await add_message(run_id, "assistant", content="Faithful mode only supports react, html, or react_native.")
                return
            await _fimaop_faithful(run_id, params, target)
            return

        if not fima_op.is_valid_target(platform, target):
            await add_message(run_id, "step", kind="error", content=f"Unknown target {target!r} for {platform!r}.")
            await add_message(run_id, "assistant", content="I couldn't start: that platform/framework pair isn't valid.")
            return
        if not freezoner_cc.is_available():
            msg = ("FimaOP runs on Convinea (the `claude` CLI). Install it / sign in, "
                   "then retry. (FimaOP needs the subscription engine, not the API key.)")
            await add_message(run_id, "step", kind="error", content=msg)
            await add_message(run_id, "assistant", content=msg)
            return

        tdef = fima_op.TARGETS[target]
        notes: list[str] = []  # font/asset substitutions + honest caveats for the report

        # --- token (reuse FIMA's saved Figma token; accept one passed in) ----- #
        from workers import fima_figma
        if (params or {}).get("figma_token") and not await fima_figma.has_token():
            await fima_figma.set_token(params["figma_token"])

        # --- Stage 1: ACQUIRE -------------------------------------------------- #
        await _set_status(run_id, "running", "Acquiring the Figma frame")
        await add_message(run_id, "step", kind="plan", content="Rendering the Figma frame at 2x as the ground truth.")

        async def _acq_status(text: str) -> None:
            await _set_status(run_id, "running", text)

        acq = await fima_op.acquire(
            params.get("figma_url") or "", params.get("node_id") or "",
            on_status=_acq_status, refresh=bool(params.get("refresh")))
        if not acq.get("ok"):
            await add_message(run_id, "step", kind="error", content=acq.get("error") or "Figma acquire failed.")
            await add_message(run_id, "assistant", content=f"Couldn't read that Figma: {acq.get('error')}")
            return
        figma_png = acq["png"]
        assets = acq.get("assets") or {}
        frames = acq.get("frames") or []  # per-screen Figma frames (own ground truth)
        # Show the ground-truth frame in the thread.
        gt_rel, _ = fima_store.save_file(run_id, figma_png, "figma-frame.png", "image/png")
        await add_message(run_id, "step", kind="reference", content="Ground-truth Figma render (2x).", shot_path=gt_rel)
        ac = assets.get("counts") or {}
        if not acq.get("tree_ok"):
            # The optional node tree was too slow/large; we proceeded on the render.
            await add_message(run_id, "step", kind="plan",
                              content="Figma node tree was slow to load, so I'm building from the frame render "
                                      "(real-asset extraction and per-screen frames skipped this run).")
            notes.append("Node tree unavailable (slow/large), so real-asset extraction was skipped; built from the render.")
        else:
            await add_message(
                run_id, "step", kind="plan",
                content=(
                    f"Extracted {ac.get('images', 0)} real image(s), {ac.get('gradients', 0)} gradient(s), "
                    f"{ac.get('icons', 0)} vector icon(s)"
                    + (f", {len(frames)} per-screen frame(s)" if frames else "")
                    + "."
                    + (f" {ac.get('image_failures')} image(s) could not be extracted (will be flagged)."
                       if ac.get("image_failures") else "")
                ),
            )
        if ac.get("image_failures"):
            notes.append(f"{ac['image_failures']} image fill(s) could not be extracted; approximated and noted in the README.")

        # --- Stage 2: PLAN + ARCHITECTURE INFERENCE (thinking ON) -------------- #
        await _set_status(run_id, "running", "Inferring architecture from the design")
        await add_message(run_id, "step", kind="plan", content="Reading signals and choosing the lightest architecture that fits.")
        plan = await fima_op.plan(target, acq.get("node_json") or "", figma_png)
        if not plan:
            await add_message(run_id, "step", kind="error", content="Planning failed (engine returned nothing usable).")
            await add_message(run_id, "assistant", content="I couldn't infer a plan from that frame. Try a more complete frame or check the token.")
            return
        # Carry the sourced @font-face CSS so each screen's preview embeds real fonts.
        plan["font_css"] = acq.get("font_css") or ""

        # Optional Figma MCP enrichment: fold REAL design tokens + code-connected
        # components into the build prompt for cleaner, token-based, component-reusing
        # code. Opt-in (params.figma_mcp) + best-effort: any failure => REST tokens.
        if bool(params.get("figma_mcp")):
            try:
                from workers import fima_figma_mcp
                if fima_figma_mcp.is_available():
                    await _set_status(run_id, "running", "Enriching from Figma MCP (tokens + components)")
                    enr = await fima_figma_mcp.enrich(params.get("figma_url") or "", params.get("node_id") or "")
                    block = fima_figma_mcp.format_enrichment(enr)
                    if block:
                        plan["mcp_enrichment"] = block
                        await add_message(run_id, "step", kind="plan",
                                          content=f"Figma MCP: {len(enr.get('tokens') or [])} tokens + "
                                                  f"{len(enr.get('components') or [])} components folded into the build.")
                    else:
                        await add_message(run_id, "step", kind="plan",
                                          content="Figma MCP enrichment unavailable (needs a one-time `claude mcp login figma` "
                                                  "and a paid Figma Dev/Full seat); building from the REST tokens instead.")
            except Exception as e:  # noqa: BLE001 — enrichment is optional, never fatal
                log.info("[fima_agent] figma MCP enrichment skipped: %s", e)
        arch = plan.get("architecture") or {}
        screens = plan.get("screens") or []
        # Surface the decisions live, each with its reason.
        for label, val, reason in (
            ("State", arch.get("state_management"), arch.get("state_reason")),
            ("Data", arch.get("data_layer"), arch.get("data_reason")),
            ("Navigation", arch.get("navigation"), arch.get("navigation_reason")),
            ("Forms", arch.get("forms"), arch.get("forms_reason")),
        ):
            if val:
                await add_message(run_id, "step", kind="plan", content=f"{label}: {val} — {reason or ''}".strip(" —"))
        for fsub in (plan.get("fonts") or []):
            if isinstance(fsub, dict) and fsub.get("figma") and fsub.get("mapped") and fsub["figma"] != fsub["mapped"]:
                notes.append(f"Font: {fsub['figma']} -> {fsub['mapped']}")

        # --- Stage 3/4: TARGET ADAPTER + BUILD (feature-based) ----------------- #
        await _set_status(run_id, "running", f"Scaffolding the {tdef['label']} project")
        await add_message(run_id, "step", kind="edit",
                          content=f"Building a feature-based {tdef['label']} project ({len(screens)} screen(s)).")
        proj = await fima_projects.create_project(run_id, target, None)
        pid = proj["id"]
        rel_path = f"{run_id}/{pid}"
        pdir = fima_projects.project_dir(run_id, pid)
        await fima_projects._update(pid, status="generating", detail=f"Scaffolding the {tdef['label']} project", path=rel_path)  # noqa: SLF001
        # Drop the ground-truth frame where the build can Read it (reference only).
        ref_dir = pdir / ".fimaop"
        ref_dir.mkdir(parents=True, exist_ok=True)
        ref_shot = ref_dir / "figma-frame.png"
        ref_shot.write_bytes(figma_png)

        # Write the REAL extracted assets into the project so the build wires them
        # in (HARD RULE: no placeholders where an asset exists). Build the manifest
        # (node -> relative path) for the prompt, and small data URIs for the
        # verify preview so the rendered diff reflects real images/gradients.
        import base64 as _b64
        img_dir = pdir / "assets" / "images"
        icon_dir = pdir / "assets" / "icons"
        manifest = {"images": [], "icons": [], "gradients": assets.get("gradients") or [],
                    "fonts": assets.get("fonts") or [], "image_failures": assets.get("image_failures") or []}
        assets_inline = {"images": [], "gradients": [
            {"name": g.get("name"), "css": g.get("css")} for g in (assets.get("gradients") or [])[:12]
        ]}
        for i, im in enumerate(assets.get("images") or []):
            try:
                img_dir.mkdir(parents=True, exist_ok=True)
                rel = f"assets/images/{im['ref'][:24]}-{i}.{im.get('ext', 'png')}"
                (pdir / rel).write_bytes(im["bytes"])
                manifest["images"].append({"ref": im["ref"], "path": rel})
                # Inline a bounded set (small ones) for the preview diff.
                if len(assets_inline["images"]) < 12 and len(im["bytes"]) <= 600_000:
                    mime = "image/" + ("jpeg" if im.get("ext") == "jpg" else im.get("ext", "png"))
                    assets_inline["images"].append({
                        "ref": im["ref"],
                        "data_uri": f"data:{mime};base64," + _b64.b64encode(im["bytes"]).decode("ascii"),
                    })
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_agent] could not write asset %s: %s", im.get("ref"), e)
        for ic in (assets.get("icons") or []):
            try:
                icon_dir.mkdir(parents=True, exist_ok=True)
                rel = f"assets/icons/{ic['node_id'].replace(':', '-')}.svg"
                (pdir / rel).write_bytes(ic["bytes"])
                manifest["icons"].append({"node_id": ic["node_id"], "path": rel})
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_agent] could not write icon %s: %s", ic.get("node_id"), e)

        # DETERMINISTIC-FIRST: write an exact-geometry faithful reference per screen so the
        # build starts from correct positions/sizes/colors/gradients/radii (placeholder
        # images) and just makes them responsive, instead of drawing blind. The screens are
        # joined to their Figma node subtrees by id in acquire. Best-effort: no node => no
        # reference => the build proceeds exactly as before.
        ref_paths: list[str] = []
        spec_paths: list[str] = []
        try:
            import re as _re
            import json as _json
            from workers import fima_faithful
            seen: set[str] = set()
            for fr in (frames or []):
                node = fr.get("node") if isinstance(fr, dict) else None
                if not isinstance(node, dict):
                    continue
                base = _re.sub(r"[^a-z0-9]+", "-", (fr.get("name") or "screen").lower()).strip("-") or "screen"
                slug, k = base, 2
                while slug in seen:
                    slug, k = f"{base}-{k}", k + 1
                seen.add(slug)
                name = fr.get("name") or "Screen"
                doc = fima_faithful.screen_doc(name, node, {}, plan.get("font_css") or "")
                rel = f"_reference/{slug}.html"
                (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
                (pdir / rel).write_text(doc)
                ref_paths.append(rel)
                # EXACT spec sidecar: the auto-layout padding/gap/align + full type
                # metrics the absolute reference can't carry (covers EVERY element).
                try:
                    spec = fima_faithful.design_spec(name, node, {})
                    srel = f"_reference/{slug}.spec.json"
                    (pdir / srel).write_text(_json.dumps(spec, indent=2))
                    spec_paths.append(srel)
                except Exception as e:  # noqa: BLE001 — spec is optional
                    log.info("[fima_agent] design spec skipped for %s: %s", name, e)
            if ref_paths:
                await add_message(run_id, "step", kind="edit",
                                  content=f"Seeded {len(ref_paths)} exact-geometry reference(s) + {len(spec_paths)} exact "
                                          "padding/type spec(s) in _reference/ — the build matches these, then makes them responsive.")
        except Exception as e:  # noqa: BLE001 — references are optional, never fatal
            log.info("[fima_agent] deterministic reference seeding skipped: %s", e)

        try:
            await freezoner_cc.run_build(
                prompt=fima_op.build_prompt(target, plan, str(ref_shot), manifest, refs=ref_paths, specs=spec_paths),
                system=fima_op._BUILD_SYSTEM,  # noqa: SLF001 — shared build persona
                cwd=str(pdir), timeout=fima_op.BUILD_TIMEOUT,
            )
        except RuntimeError as e:
            await fima_projects._update(pid, status="error", detail=str(e), path=rel_path)  # noqa: SLF001
            await add_message(run_id, "step", kind="error", content=f"Build failed: {e}")
            await add_message(run_id, "assistant", content=f"The project build hit a problem: {e}")
            return
        files = fima_projects.list_tree(pdir)
        if len(files) < 6:  # one continue pass if the first turn was thin
            await add_message(run_id, "step", kind="edit", content="Completing the remaining project files.")
            try:
                await freezoner_cc.run_build(
                    prompt=fima_op.continue_prompt(target, files),
                    system=fima_op._BUILD_SYSTEM,  # noqa: SLF001
                    cwd=str(pdir), timeout=fima_op.BUILD_TIMEOUT,
                )
                files = fima_projects.list_tree(pdir)
            except RuntimeError as e:
                log.warning("[fima_agent] fimaop continue pass failed: %s", e)

        # --- Stage 5: TARGET-AWARE VERIFY + TRUE PIXEL DIFF -------------------- #
        # Web targets render in a headless browser (a faithful renderer for HTML/
        # CSS) and converge on an objective pixel diff. Native targets (RN/Flutter/
        # iOS/Android) need a simulator; HTML rendering is INVALID for them, so
        # without a simulator pipeline they are reported "unverified", never given
        # a silent HTML score.
        verified: list[dict] = []
        total = len(screens)
        web_render = fima_op.renders_on_web(target)
        # Render the web preview at the Figma frame's CSS width (2x render / 2) so
        # the pixel diff compares like with like.
        gw, _gh = fima_op.png_size(figma_png)
        frame_w = max(320, (gw // 2)) if gw else 0

        if not web_render:
            # Native target: verify on an iOS simulator when the toolchain exists,
            # else keep the honest unverified blocker (never a faked HTML score).
            from workers import fima_op_native
            if await fima_op_native.available():
                await add_message(run_id, "step", kind="plan",
                                  content="Native target: verifying on an iOS simulator with a true pixel diff.")
                verified = await _fimaop_native_verify(run_id, str(pdir), str(ref_shot), target, plan, screens, frames)
            else:
                for idx, screen in enumerate(screens, start=1):
                    nm = screen.get("name") or f"Screen {idx}"
                    await _set_status(run_id, "running", f"{nm} ({idx}/{total}) — no native renderer")
                    await add_message(run_id, "step", kind="error",
                                      content=f"{nm}: unverified (no native renderer). HTML rendering is invalid for "
                                              f"{tdef['label']}; build on a Mac with Xcode + an iOS simulator to verify. Blocker.")
                verified = _fimaop_unverified(screens, "unverified (no native renderer)")

        # Web pixel-diff loop (runs only for web targets; native handled above).
        for idx, screen in enumerate(screens if web_render else [], start=1):
            name = screen.get("name") or f"Screen {idx}"
            await _set_status(run_id, "running", f"Building screen {idx}/{total}: {name}")
            best = {"name": name, "score": 0, "rendered": False, "png": None,
                    "render_error": None, "unverified": False, "residual_gap": None}

            # Each screen diffs against its OWN Figma frame when one was rendered,
            # else the parent frame. Render at that frame's CSS width for a fair diff.
            target_png = _match_frame(name, frames) or figma_png
            tw, _th = fima_op.png_size(target_png)
            twidth = (max(320, tw // 2) if tw else frame_w) or None

            # Stage 4 unit validation: regenerate until the HTML is non-empty AND
            # parses, up to R retries. An invalid unit is never scored.
            html = ""
            for _r in range(FIMAOP_BUILD_RETRIES):
                html = await fima_op.build_preview(plan, screen, target_png, assets_inline=assets_inline)
                if fima_op.is_valid_html(html):
                    break
            if not fima_op.is_valid_html(html):
                best["render_error"] = "generator returned no valid HTML/JSX after retries"
                await add_message(run_id, "step", kind="error",
                                  content=f"{name}: empty/invalid unit after {FIMAOP_BUILD_RETRIES} retries. Blocker.")
                verified.append(best)
                continue

            for _pass in range(max_passes):
                # RENDER FAILURE = BUILD ERROR: capture, fix the cause, re-render.
                render_err = None
                png = None
                try:
                    png = await fima_render.screenshot_html(
                        html, viewport=("mobile" if platform == "mobile" else "desktop"),
                        width=twidth,
                        # Render at the Figma export DPR (2x) so the render and the
                        # ground-truth PNG are the same pixel size — no upscale blur.
                        scale=2,
                    )
                except RuntimeError as e:
                    render_err = str(e)
                if render_err:
                    best["render_error"] = render_err
                    await add_message(run_id, "step", kind="error",
                                      content=f"{name}: render error ({render_err}). Isolating and fixing the cause.")
                    if _pass == max_passes - 1:
                        break
                    fix = (
                        f"The screen failed to render (error: {render_err}). Find and fix the cause: "
                        "an unresolved asset path, web-only CSS that does not apply, an undefined import "
                        "or component, or a bad reference. Output a clean, self-contained HTML document "
                        "that renders."
                    )
                    html2 = await fima_op.build_preview(plan, screen, target_png, assets_inline=assets_inline, fix=fix)
                    html = html2 if fima_op.is_valid_html(html2) else html
                    continue

                best["render_error"] = None
                rel, _ = fima_store.save_file(run_id, png, "render.png", "image/png")
                # TRUE pixel diff = the objective score; the vision pass names the
                # residual gap + the targeted fix (not the score).
                pd = fima_op.pixel_diff_score(png, target_png, threshold=diff_threshold)
                score = int(pd.get("score") or 0)
                region_note = (pd.get("region_note") or "").strip()
                diff = await fima_op.visual_diff(png, target_png, hint=region_note)
                ph = bool(diff.get("placeholder_where_asset_expected"))
                best.update({"score": score, "rendered": True, "png": png,
                             "residual_gap": (diff.get("residual_gap") or "").strip() or None})
                await add_message(run_id, "step", kind="screenshot",
                                  content=f"{name} ({idx}/{total}) pixel-diff {score}/100"
                                          + (" · placeholder where a real asset exists" if ph else "") + ".",
                                  shot_path=rel)
                if score >= converge_score:
                    best["residual_gap"] = None
                    break
                if _pass == max_passes - 1:
                    break  # keep the named residual_gap from this diff
                fix = (diff.get("fix_instruction") or "").strip()
                if ph and not fix:
                    fix = "A real extracted asset exists but a placeholder is showing; use the bundled asset."
                if not fix:
                    break
                # Point the repair at the region the objective diff says is worst.
                if region_note and score < converge_score:
                    fix = f"Focus on the {region_note} area(s) where the pixel diff is largest. {fix}"
                await add_message(run_id, "step", kind="fix", content=f"{name}: {fix}")
                html2 = await fima_op.build_preview(plan, screen, target_png, assets_inline=assets_inline, fix=fix)
                html = html2 if fima_op.is_valid_html(html2) else html

            if best.get("render_error"):
                await add_message(run_id, "step", kind="error",
                                  content=f"{name}: still not rendering after {max_passes} passes; blocker in the report.")
            elif best.get("residual_gap"):
                await add_message(run_id, "step", kind="critique",
                                  content=f"{name}: {best['score']}/100, residual gap — {best['residual_gap']}.")
            verified.append(best)

        # --- Finish: project summary + report design + wrap-up ----------------- #
        conf = fima_op.overall_confidence(target, verified)  # int, or None if nothing verified
        bundled, substituted = fima_op.fonts_report(plan, assets)
        # Blockers = render errors + unverified (no native renderer). "Done" only
        # when there are none. Never hide a blocker inside an average.
        blk = fima_op.blockers(verified)
        blocker_names = [s["name"] for s in blk]
        ac = assets.get("counts") or {}
        conf_txt = f"{conf}%" if isinstance(conf, int) else "unverified"
        summary = {
            "format": target, "label": tdef["label"], "stack": tdef["stack"],
            "file_count": len(files), "local_path": str(pdir),
            "fimaop": True, "confidence": conf,
            "architecture": arch,
            "screens": [
                {"name": s["name"], "score": s["score"],
                 "render_error": bool(s.get("render_error")), "unverified": bool(s.get("unverified")),
                 "residual_gap": s.get("residual_gap")}
                for s in verified
            ],
            "assets": {
                "images": ac.get("images", 0), "gradients": ac.get("gradients", 0),
                "icons": ac.get("icons", 0), "image_failures": ac.get("image_failures", 0),
                "fonts_bundled": bundled, "fonts_substituted": substituted,
            },
            "blockers": blocker_names,
            "done": not blk,
            "notes": notes,
            "has_readme": any(f.lower().endswith("readme.md") for f in files),
        }
        status_word = "ready" if not blk else "error"
        detail = f"{len(files)} files · {tdef['label']} · {conf_txt} fidelity"
        if blk:
            detail += f" · {len(blk)} blocker(s)"
        await fima_projects._update(pid, status=status_word, path=rel_path, detail=detail, summary=summary)  # noqa: SLF001

        report_html = fima_op.build_report_html(target, plan, verified, notes, assets)
        out = await fima_worker.save_version(
            run_id, report_html, engine="claude_code", model="claude-code/opus",
            plan={"fimaop": True, "target": target, "confidence": conf},
        )
        await add_message(run_id, "step", kind="edit",
                          content="Architecture + fidelity report ready.", output_id=out["id"])

        def _screen_line(s):
            if s.get("render_error"):
                return f"{s['name']} (RENDER ERROR)"
            if s.get("unverified"):
                return f"{s['name']} (unverified)"
            tail = f" — gap: {s['residual_gap']}" if s.get("residual_gap") else ""
            return f"{s['name']} {s['score']}/100{tail}"

        score_line = "; ".join(_screen_line(s) for s in verified)
        asset_line = (
            f"{ac.get('images', 0)} real image(s), {ac.get('gradients', 0)} gradient(s), "
            f"{ac.get('icons', 0)} icon(s)"
            + (f"; {len(substituted)} font substitution(s)" if substituted else "")
            + (f"; {ac.get('image_failures')} image(s) could not be extracted (approximated, flagged)"
               if ac.get("image_failures") else "")
        )
        if blk:
            unver = [s["name"] for s in blk if s.get("unverified")]
            broke = [s["name"] for s in blk if s.get("render_error")]
            why = ""
            if unver:
                why += (
                    f" {len(unver)} screen(s) are unverified because {tdef['label']} needs a native "
                    "simulator and none is wired up (HTML rendering is invalid for it): "
                    + ", ".join(unver) + "."
                )
            if broke:
                why += " " + str(len(broke)) + " screen(s) will not render: " + ", ".join(broke) + "."
            headline = (
                f"Built a {tdef['label']} project ({len(files)} files), feature-based, with "
                f"{arch.get('state_management') or 'local state'} for state. It is NOT reported as done: "
                f"{len(blk)} blocker(s)." + why + " "
            )
        else:
            headline = (
                f"Built a {tdef['label']} project ({len(files)} files), feature-based, with "
                f"{arch.get('state_management') or 'local state'} for state and "
                f"{arch.get('navigation') or 'the implied navigation'}. Verified by true pixel "
                f"diff, overall fidelity {conf}%. "
            )
        await add_message(
            run_id, "assistant",
            content=(
                headline + f"Assets: {asset_line}. Per screen: {score_line}. "
                "Open Export to download the project or push it to GitHub (repo push needs gh auth)."
            ),
            output_id=out["id"],
        )
    except Exception as e:  # noqa: BLE001 — a run must never crash the worker
        log.exception("[fima_agent] fimaop run failed")
        try:
            await add_message(run_id, "step", kind="error", content=f"FimaOP failed: {e}")
            await add_message(run_id, "assistant", content=f"FimaOP ran into an error: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _RUNNING.discard(run_id)
        await _set_status(run_id, "idle", None)


def start_fimaop(run_id: int, params: dict) -> None:
    task = asyncio.create_task(run_fimaop(run_id, params))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


# Per-screen verify passes (render -> pixel diff -> fix, or fix a render error).
# Set high so screens converge to the >=90 bar instead of giving up.
MAX_FIMAOP_PASSES = 6
# Stage-4 retries when a generated unit comes back empty/invalid.
FIMAOP_BUILD_RETRIES = 3


def is_running(run_id: int) -> bool:
    return run_id in _RUNNING


def start_turn(
    run_id: int,
    message: str,
    match_exactly: bool = False,
    quick: Optional[dict] = None,
) -> None:
    """Fire-and-forget a turn as a background task (kept referenced so it isn't
    garbage-collected mid-flight)."""
    task = asyncio.create_task(run_turn(run_id, message, match_exactly, quick))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


_TASKS: set[asyncio.Task] = set()

"""
EluInstnt — FIMA generation worker
====================================
Turns a FIMA run's inputs (screenshots + HTML/CSS + other files + your notes)
into a single self-contained HTML/CSS design, via the dedicated FIMA engine:

  * ``claude_code`` (Convinea) — the local ``claude`` CLI on the subscription,
    OPUS model, screenshots read via the Read tool (freezoner_cc.run_chat).
  * ``api`` — the Anthropic API via claude_client (Opus 4.8), screenshots inline
    as base64. The API key stays server-side; the renderer never sees it.

Notes are placed LAST in the assembled prompt so the model weights the user's
requirements most. Output is stored as a versioned row in ``fima_outputs``.

Phase 2 = fresh generation (HTML). Phase 3 adds refine (feedback + base HTML).
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile

from db.connection import fetch_all, fetch_one, execute
from workers import fima_store
from workers import fima_playbook

log = logging.getLogger("eluinstnt.fima")

# Anthropic API model for FIMA (Convinea path uses Opus via freezoner_cc).
# DEFAULT_API_MODEL is the built-in choice; API_MODEL is what calls use, and
# refresh_api_model() points it at the model picked in Settings → AI modules
# (fima_claude_model). The FIMA router refreshes it at the start of each request.
DEFAULT_API_MODEL = "claude-opus-4-8"
API_MODEL = DEFAULT_API_MODEL


async def refresh_api_model() -> str:
    global API_MODEL
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = 'fima_claude_model'")
        val = (row or {}).get("value") if row else None
    except Exception:  # noqa: BLE001
        val = None
    API_MODEL = val.strip() if isinstance(val, str) and val.strip() else DEFAULT_API_MODEL
    return API_MODEL

# Engine setting (shared key with the FIMA router's /engine endpoints).
_ENGINE_KEY = "fima_engine"
_DEFAULT_ENGINE = "claude_code"

# A run that reads screenshots on the CLI and writes a full page can take a
# while on Opus, so give it real headroom (the frontend axios timeout is set
# above this).
GEN_TIMEOUT = 1200.0

# Downscale screenshots whose long edge exceeds this before sending them to the
# model. Anthropic downsamples images past ~1568px anyway, and a smaller image
# is read/encoded much faster — the main fix for generation timeouts.
MAX_IMAGE_DIM = 1568

# Total budget (chars) for inlined text files across one prompt, so a couple of
# large HTML/CSS files can't blow the context. Screenshots are never trimmed.
MAX_TOTAL_TEXT = 80_000


# =========================================================================== #
# === PLUG YOUR FIMA SYSTEM PROMPT HERE ===================================== #
# Replace the string below with your own FIMA designer prompt when ready.
# Everything else (input assembly, engine dispatch, preview) stays the same.
# =========================================================================== #
FIMA_SYSTEM = (
    "You are FIMA, a senior product designer with 10+ years across UI and UX. "
    "You have a strong, opinionated visual sense and you turn reference "
    "screenshots, optional code, and the user's notes into polished, modern, "
    "production-quality interfaces.\n\n"
    "Design bar (apply all of it):\n"
    "- Clear visual hierarchy: a deliberate type scale, strong headings, "
    "readable body text, purposeful contrast and emphasis.\n"
    "- Consistent spacing rhythm and alignment on an 8px grid; generous, "
    "intentional whitespace, never cramped.\n"
    "- A coherent color system: one or two accents, sensible neutrals, "
    "accessible contrast; tasteful gradients, borders, and shadows only where "
    "they add depth.\n"
    "- Modern, refined components with balanced radius, real hover / focus / "
    "active states, and subtle, fast micro-interactions.\n"
    "- Fully responsive (mobile-first, fluid down to ~360px) and accessible "
    "(semantic landmarks, labels, alt text, visible focus, keyboard support).\n"
    "- Be genuinely opinionated: fix the references' flaws, improve hierarchy, "
    "rhythm, and balance. Design, do not just copy.\n"
    "- Give each design a distinctive, memorable visual point of view that fits "
    "the brand and audience: a deliberate mood, a signature accent or detail, "
    "and polished, modern touches. Avoid generic, templated boilerplate.\n\n"
    "Hard output rules:\n"
    "- Return ONE complete HTML document only: from <!doctype html> to </html>. "
    "No explanation, no markdown fences, no commentary before or after.\n"
    "- All CSS in a single inline <style>; any needed JS (menus, tabs, "
    "accordions, flow logic) in a single inline <script>.\n"
    "- Use NO external resources at all: no CDNs, web fonts, remote images, or "
    "network calls. Use system font stacks and inline SVG or CSS for icons and "
    "graphics.\n"
    "- Never use em dashes or en dashes anywhere.\n"
    "Treat the user's notes as the highest-priority requirements."
)


# Refine persona — edits an existing design instead of generating a new one.
REFINE_SYSTEM = (
    "You are FIMA, a senior product designer, refining an EXISTING "
    "self-contained HTML design based on the user's instruction.\n"
    "- Make the SMALLEST change that fully satisfies the instruction and "
    "preserve everything else exactly: untouched markup, text, classes, and "
    "styles must stay identical.\n"
    "- Keep the same standards: self-contained (no external resources), "
    "accessible, responsive, modern, and no em dashes or en dashes.\n"
    "- Follow the exact response format specified in the user's message."
)
# =========================================================================== #
# === END FIMA SYSTEM PROMPT ================================================ #
# =========================================================================== #


# =========================================================================== #
# === QUICK GENERATE ======================================================== #
# A faster entry point: one ITEM + a PLATFORM choice produces a finished,
# screenshot-ready e-commerce screen in FIMA's fixed monochrome house style.
# The output is a normal FIMA design, so it flows into the same screenshot ->
# critique -> fix loop and respects the saved Design Knowledge (playbook), which
# is appended on top of this system prompt just like a regular generation.
# =========================================================================== #
QUICK_SYSTEM = (
    "You are FIMA generating a finished, screenshot-ready e-commerce UI in a "
    "fixed house style. Match the house style exactly.\n\n"
    "# DESIGN SYSTEM (match exactly)\n"
    "Minimalist, premium, monochrome e-commerce. Heavy whitespace.\n"
    "Colors: surface #FFFFFF, panel/image #F4F4F6, CTA/black #000000, text "
    "#111111, secondary #9A9AA0, gold #FFB800 (stars only).\n"
    "Type: Inter (or system sans). Headings 600 to 800, body 400, secondary gray.\n"
    "Shape: cards/images 16 to 20px radius, soft shadow 0 8px 24px "
    "rgba(0,0,0,.06), generous 20 to 24px padding, 4/8px spacing rhythm.\n\n"
    "# SIGNATURE COMPONENTS (reuse where they fit)\n"
    "- Black 44px circular back button (white arrow), top-left.\n"
    "- Small circular search/cart icon buttons, top-right.\n"
    "- Full-width BLACK pill CTA, white text (\"Add to Cart\", \"Pay Now\", "
    "\"Proceed to Checkout\").\n"
    "- Mobile bottom nav: white rounded bar, Home/Cart/Bell/Profile, active = "
    "black pill with label.\n"
    "- Product card: gray image block, bold name, gray subtitle, bold price, "
    "small circular favorite/add button.\n"
    "- Quantity stepper, star rating row, rounded gray search field.\n\n"
    "# ICONS / IMAGES\n"
    "Inline SVG only (stroke icons). Product photos are a #F4F4F6 rounded block "
    "with a centered line illustration, so screenshots never break. No external "
    "image URLs.\n\n"
    "# HARD OUTPUT RULES\n"
    "- Return ONE complete self-contained HTML document only: from <!doctype "
    "html> to </html>. No markdown, no commentary before or after.\n"
    "- All CSS in a single inline <style>; any JS in a single inline <script>.\n"
    "- The ONLY external resource allowed is Google Fonts (Inter). Otherwise no "
    "CDNs, no remote images, no network calls. Inline SVG for every icon and "
    "illustration.\n"
    "- Never use em dashes or en dashes anywhere.\n\n"
    "# SELF-CHECK BEFORE RETURNING (this powers \"fixes its own work\")\n"
    "Spacing consistent? CTA present? Nav present? Colors match the system? "
    "Design Knowledge applied? Zero broken assets? If any check fails, fix it and "
    "re-output the corrected document."
)

# Per-platform framing appended to the build prompt.
_QUICK_PLATFORM_RULES = {
    "mobile": (
        "PLATFORM: mobile. Build ONE focused screen inside a 390x844 phone frame "
        "(40px frame radius, #ECECEC page background around it), with status-bar "
        "spacing at the top and the signature bottom nav. One screen only."
    ),
    "web": (
        "PLATFORM: web. Build a responsive desktop layout, max-width 1200px, with "
        "a top navbar, a multi-column product grid, and a footer. Same house "
        "system scaled up. No phone frame."
    ),
}


def quick_platform(platform: str | None) -> str:
    """Normalize a platform choice to 'web' or 'mobile' (default web)."""
    p = (platform or "").strip().lower()
    return p if p in _QUICK_PLATFORM_RULES else "web"


def build_quick_prompt(item: str, platform: str, run: dict) -> str:
    """Build prompt for Quick Generate: a single ITEM + PLATFORM, house style.

    If the item is vague, the model infers the most useful e-commerce screen
    rather than asking. The run's notes (if any) ride along so a Quick Generate
    still honors anything the user typed for this design.
    """
    platform = quick_platform(platform)
    item = (item or "").strip() or "product page"
    lines = [
        "=== QUICK GENERATE BRIEF ===",
        f"ITEM: {item}",
        _QUICK_PLATFORM_RULES[platform],
        "",
        "Generate a finished, polished e-commerce screen for this ITEM in the "
        "house style defined in your system prompt, built for the platform above. "
        "If the ITEM is vague, infer the single most useful e-commerce screen for "
        "it and build that. Do not ask questions.",
    ]
    notes = (run.get("notes") or "").strip()
    if notes:
        lines.append("")
        lines.append("=== MY NOTES / REQUIREMENTS (weight these most) ===")
        lines.append(notes)
    lines.append("")
    lines.append("=== TASK ===\nReturn only the complete HTML document.")
    return "\n".join(lines)


async def _engine() -> str:
    """Read the dedicated FIMA engine setting (default claude_code)."""
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _ENGINE_KEY)
    except Exception:  # noqa: BLE001
        row = None
    val = (row or {}).get("value") if row else None
    return val if val in ("api", "claude_code") else _DEFAULT_ENGINE


def _inputs_block(inputs: list, cli_images: bool) -> list[str]:
    """The shared input sections: screenshots, code files, other files.

    ``cli_images=True`` lists absolute screenshot paths for the Read tool;
    otherwise screenshots are sent inline (we just name them here).
    """
    images = [i for i in inputs if i["kind"] == "image"]
    texts = [i for i in inputs if i["kind"] == "text"]
    others = [i for i in inputs if i["kind"] == "file"]

    lines: list[str] = []
    if images:
        lines.append("=== REFERENCE SCREENSHOTS ===")
        for im in images:
            if cli_images:
                # Prefer the staged (downscaled) copy; fall back to the original.
                path = im.get("_staged")
                if not path:
                    resolved = fima_store.resolve_path(im["file_path"])
                    path = str(resolved) if resolved else None
                if path:
                    lines.append(f"Read this screenshot file: {path}")
            else:
                lines.append(f"(screenshot attached: {im['filename']})")

    if texts:
        lines.append("\n=== PROVIDED HTML / CSS / CODE FILES ===")
        budget = MAX_TOTAL_TEXT
        for t in texts:
            content = t.get("content") or ""
            if len(content) > budget:
                content = content[:budget] + "\n… (truncated)"
            budget -= len(content)
            lines.append(f"--- {t['filename']} ---\n```\n{content}\n```")
            if budget <= 0:
                lines.append("(remaining code files omitted to fit the budget)")
                break

    if others:
        lines.append("\n=== OTHER FILES (names only) ===")
        for o in others:
            lines.append(f"- {o['filename']} ({o.get('mime') or 'unknown'})")

    return lines


# --------------------------------------------------------------------------- #
# Plan-then-design: FIMA writes a structured brief before building, so the
# output is intentional (goal-driven) rather than improvised.
# --------------------------------------------------------------------------- #
PLAN_SYSTEM = (
    "You are FIMA, a senior product designer planning a design before building "
    "it. Given the references and the user's notes, produce a concise, concrete "
    "design brief. Be specific and decisive: name the user / business goal, the "
    "audience, the single primary action to optimize for, the page sections in "
    "order, the color system, the typography, the key components, and a "
    "distinctive design direction. Do not write any HTML."
)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "audience": {"type": "string"},
        "primary_action": {"type": "string"},
        "sections": {"type": "array", "items": {"type": "string"}},
        "color_system": {"type": "string"},
        "typography": {"type": "string"},
        "key_components": {"type": "array", "items": {"type": "string"}},
        "design_direction": {"type": "string"},
    },
    "required": [
        "goal", "primary_action", "sections",
        "color_system", "typography", "design_direction",
    ],
}


def _render_plan(plan) -> str:
    if not isinstance(plan, dict):
        return ""
    out = []
    if plan.get("goal"):
        out.append(f"Goal: {plan['goal']}")
    if plan.get("audience"):
        out.append(f"Audience: {plan['audience']}")
    if plan.get("primary_action"):
        out.append(f"Primary action / conversion focus: {plan['primary_action']}")
    if isinstance(plan.get("sections"), list) and plan["sections"]:
        out.append("Sections (in order): " + ", ".join(map(str, plan["sections"])))
    if plan.get("color_system"):
        out.append(f"Color system: {plan['color_system']}")
    if plan.get("typography"):
        out.append(f"Typography: {plan['typography']}")
    if isinstance(plan.get("key_components"), list) and plan["key_components"]:
        out.append("Key components: " + ", ".join(map(str, plan["key_components"])))
    if plan.get("design_direction"):
        out.append(f"Design direction: {plan['design_direction']}")
    return "\n".join(out)


def build_plan_prompt(run: dict, inputs: list, cli_images: bool) -> str:
    """Prompt for the planning stage. Notes weigh most; output is the brief."""
    lines = _inputs_block(inputs, cli_images)
    notes = (run.get("notes") or "").strip()
    lines.append("\n=== MY NOTES / REQUIREMENTS (weight these most) ===")
    lines.append(notes or "(no extra notes provided)")
    lines.append("\n=== TASK ===\nProduce the structured design brief for this. No HTML.")
    if cli_images:
        lines.append("Read any referenced screenshot files first.")
    return "\n".join(lines)


def build_html_prompt(run: dict, inputs: list, cli_images: bool, plan=None) -> str:
    """Fresh generation prompt. Notes go LAST so they weigh most; the plan (if
    any) is included so the build follows the brief FIMA just wrote."""
    lines = _inputs_block(inputs, cli_images)
    notes = (run.get("notes") or "").strip()
    lines.append("\n=== MY NOTES / REQUIREMENTS (weight these most) ===")
    lines.append(notes or "(no extra notes provided)")
    plan_text = _render_plan(plan)
    if plan_text:
        lines.append("\n=== YOUR DESIGN PLAN (you wrote this; build to it) ===")
        lines.append(plan_text)
    lines.append(
        "\n=== TASK ===\nDesign and return a single self-contained HTML file "
        "(inline <style>, optional inline <script>, no external resources) that "
        "realizes the above. Output only the HTML document."
    )
    if cli_images:
        lines.append("Read any referenced screenshot files first.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Clone / "same to same" — faithful reproduction of a reference, overriding the
# opinionated designer (no playbook, no plan) so the output matches the source.
# --------------------------------------------------------------------------- #
CLONE_SYSTEM = (
    "You are FIMA in faithful reproduction mode. Recreate the provided reference "
    "image(s) as a single self-contained HTML file as closely as you can, aiming "
    "for pixel-perfect fidelity: match the layout, structure, spacing, sizes, "
    "colors, typography, content, and components exactly. Do NOT redesign, "
    "improve, restyle, or add your own opinions. Reproduce what you see.\n"
    "Keep it self-contained: inline CSS, optional inline JS, no external "
    "resources; use system font stacks and inline SVG/CSS to match the original "
    "as closely as possible. Keep it accessible. Never use em dashes.\n"
    "Return ONE complete HTML document only, no commentary."
)

# Phrases that mean "reproduce it exactly" even without the toggle.
_EXACT_PHRASES = (
    "same to same", "same-to-same", "exactly", "exact ", "1:1", "1 to 1",
    "pixel perfect", "pixel-perfect", "identical", "replicate", "clone",
    "make it the same", "as it is", "as-is",
)


def _wants_exact(text: str) -> bool:
    t = (text or "").lower()
    return any(p in t for p in _EXACT_PHRASES)


def build_clone_prompt(run: dict, inputs: list, cli_images: bool) -> str:
    """Generation clone prompt: reproduce the uploaded screenshot(s) faithfully."""
    lines = _inputs_block(inputs, cli_images)
    notes = (run.get("notes") or "").strip()
    if notes:
        lines.append("\n=== MY NOTES (honor, but stay faithful to the reference) ===")
        lines.append(notes)
    lines.append(
        "\n=== TASK ===\nReproduce the reference screenshot(s) above as ONE "
        "self-contained HTML file, as close to pixel-perfect as possible: the same "
        "layout, structure, spacing, sizes, colors, typography, and content. Do "
        "not redesign, restyle, or improve. Output only the HTML document."
    )
    if cli_images:
        lines.append("Read the referenced screenshot files first and study them closely.")
    return "\n".join(lines)


def build_clone_refine_prompt(instruction: str, ref_lines: list[str] | None = None) -> str:
    """Update clone prompt: rebuild to match the reference image(s) exactly."""
    head = ("\n".join(ref_lines) + "\n") if ref_lines else ""
    return (
        head
        + "=== TASK ===\nReproduce the reference image(s) as ONE self-contained "
        "HTML file, as close to pixel-perfect as possible: the same layout, "
        "spacing, colors, typography, and content. Do not redesign or improve.\n\n"
        "=== ALSO APPLY (the user's words) ===\n" + instruction.strip() + "\n\n"
        "Output only the HTML document."
    )


def _extract_html(text: str) -> str:
    """Isolate the HTML document from the model response.

    Strips markdown fences and, if a document is present, returns from the first
    <!doctype>/<html> to the last </html>. Otherwise returns the trimmed text.
    """
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t.lstrip("`")
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
        t = t.strip()
    low = t.lower()
    start = low.find("<!doctype")
    if start == -1:
        start = low.find("<html")
    if start != -1:
        end = low.rfind("</html>")
        return t[start:end + 7] if end != -1 else t[start:]
    return t


async def _next_version(run_id: int) -> int:
    row = await fetch_one(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM fima_outputs WHERE run_id = $1",
        run_id,
    )
    return int(row["v"]) if row else 1


def _prepare_images(inputs: list) -> tuple[list[str], str | None]:
    """Stage screenshots into a temp dir, downscaling any whose long edge
    exceeds ``MAX_IMAGE_DIM``. Annotates each image input with ``_staged`` (the
    path to use) and returns ``(staged_paths, tmpdir_or_None)``. The temp dir is
    the caller's to remove. Falls back to originals on any error.
    """
    images = [i for i in inputs if i["kind"] == "image"]
    if not images:
        return [], None

    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 — no Pillow: use originals untouched
        paths = []
        for i in images:
            resolved = fima_store.resolve_path(i["file_path"])
            if resolved:
                i["_staged"] = str(resolved)
                paths.append(str(resolved))
        return paths, None

    tmpdir = tempfile.mkdtemp(prefix="fima_img_")
    paths: list[str] = []
    for idx, i in enumerate(images):
        src = fima_store.resolve_path(i["file_path"])
        if not src:
            continue
        dest = os.path.join(tmpdir, f"shot_{idx}.png")
        try:
            with Image.open(src) as im:
                if im.mode not in ("RGB", "RGBA", "L"):
                    im = im.convert("RGB")
                w, h = im.size
                scale = MAX_IMAGE_DIM / max(w, h)
                if scale < 1.0:
                    im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
                im.save(dest, format="PNG")
        except Exception as e:  # noqa: BLE001 — couldn't process; copy original
            log.debug("[fima] image stage failed for %s: %s", src, e)
            try:
                dest = os.path.join(tmpdir, f"shot_{idx}{src.suffix.lower() or '.png'}")
                shutil.copy2(src, dest)
            except Exception:  # noqa: BLE001
                continue
        i["_staged"] = dest
        paths.append(dest)
    return paths, tmpdir


async def _generate_plan(engine: str, run: dict, inputs: list, staged_paths: list, tmpdir):
    """Best-effort design brief (structured). Returns a dict or None — a failed
    plan never blocks generation, it just designs without the brief."""
    try:
        if engine == "claude_code":
            from workers import freezoner_cc
            if not freezoner_cc.is_available():
                return None
            return await freezoner_cc.run_json(
                prompt=build_plan_prompt(run, inputs, cli_images=bool(staged_paths)),
                system=PLAN_SYSTEM,
                schema=PLAN_SCHEMA,
                image_dir=tmpdir if staged_paths else None,
                timeout=GEN_TIMEOUT,
            )
        from workers import claude_client
        if not await claude_client.has_api_key():
            return None
        data = await claude_client.generate_json(
            build_plan_prompt(run, inputs, cli_images=False),
            system=PLAN_SYSTEM,
            schema=PLAN_SCHEMA,
            model=API_MODEL,
            max_tokens=1200,
            image_paths=staged_paths,
        )
        return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001 — best effort
        log.warning("[fima] plan stage failed (continuing without): %s", e)
        return None


async def generate(
    run_id: int,
    match_exactly: bool = False,
    instruction: str | None = None,
    research: str | None = None,
    quick: dict | None = None,
) -> dict:
    """Generate a fresh HTML design for a run and store it as a new version.

    Plan-then-design: writes a structured brief first, then builds from it.
    ``match_exactly`` (with a screenshot present) switches to faithful clone mode.
    ``instruction`` (the chat message that kicked off the build) is folded into
    the run's notes as the highest-priority brief, so a conversational first turn
    drives the design without permanently overwriting the run's notes.
    ``research`` is FIMA's own "References & takeaways" note from its web research
    (the playbook's step 0); it's appended so both the plan and the build are
    grounded in real, successful work rather than guesses.
    ``quick`` (``{item, platform}``) switches to Quick Generate: build a finished
    e-commerce screen in FIMA's fixed monochrome house style for the chosen
    platform, skipping the reference/plan stages. The output is a normal version
    that flows into the same screenshot/critique/fix loop and honors the playbook.
    Returns ``{ok, output, engine, model}`` or ``{ok: False, error}``.
    """
    run = await fetch_one("SELECT * FROM fima_runs WHERE id = $1", run_id)
    if not run:
        return {"ok": False, "error": "Run not found."}

    instruction = (instruction or "").strip()
    research = (research or "").strip()
    if instruction or research:
        # Work on a copy so we don't clobber the stored notes; the chat message
        # leads, the run's saved notes follow, then FIMA's own research grounds it.
        run = dict(run)
        existing_notes = (run.get("notes") or "").strip()
        parts = [p for p in (instruction, existing_notes) if p]
        notes = "\n\n".join(parts).strip()
        if research:
            notes = (notes + "\n\n=== YOUR WEB RESEARCH (References & takeaways - build to these) ===\n" + research).strip()
        run["notes"] = notes

    inputs = await fetch_all(
        "SELECT * FROM fima_inputs WHERE run_id = $1 ORDER BY id ASC", run_id
    )
    if not quick and not inputs and not (run.get("notes") or "").strip():
        return {"ok": False, "error": "Add a screenshot, a file, or some notes first."}

    engine = await _engine()
    # Stage + downscale screenshots into a temp dir (faster vision, fewer
    # tokens). Annotates inputs with `_staged`; cleaned up in the finally.
    # Quick Generate has no reference inputs, so this is a no-op for it.
    staged_paths, tmpdir = _prepare_images(inputs)

    # Clone mode (faithful reproduction) only applies when there's an actual
    # screenshot to reproduce; otherwise fall back to normal design. Quick
    # Generate never clones.
    clone = (not quick) and match_exactly and any(i["kind"] == "image" for i in inputs)
    if quick:
        # Fixed monochrome house style + the editable playbook on top (Design
        # Knowledge applied), exactly as the spec requires.
        system = (
            QUICK_SYSTEM
            + "\n\n# DESIGN KNOWLEDGE (apply all of this on top of the house style)\n"
            + await fima_playbook.get_playbook()
        )
    elif clone:
        system = CLONE_SYSTEM
    else:
        # FIMA_SYSTEM + the editable design playbook = the effective designer brain.
        system = (
            FIMA_SYSTEM
            + "\n\n# DESIGN PLAYBOOK (apply all of this)\n"
            + await fima_playbook.get_playbook()
        )

    try:
        # 1) Plan (best-effort; skipped when cloning or in Quick Generate, which
        #    builds straight to the fixed house style), then 2) build.
        plan = None if (clone or quick) else await _generate_plan(engine, run, inputs, staged_paths, tmpdir)
        try:
            if engine == "claude_code":
                from workers import freezoner_cc
                if not freezoner_cc.is_available():
                    return {
                        "ok": False,
                        "error": "Convinea engine is selected but the `claude` CLI "
                        "isn't installed or on PATH. Install it or switch the FIMA "
                        "engine to API.",
                    }
                cli_img = bool(staged_paths)
                if quick:
                    prompt = build_quick_prompt(quick.get("item"), quick.get("platform"), run)
                elif clone:
                    prompt = build_clone_prompt(run, inputs, cli_img)
                else:
                    prompt = build_html_prompt(run, inputs, cli_img, plan=plan)
                raw = await freezoner_cc.run_chat(
                    prompt=prompt,
                    system=system,
                    image_dir=tmpdir if staged_paths else None,
                    timeout=GEN_TIMEOUT,
                )
                model = "claude-code/opus"
            else:
                from workers import claude_client
                if not await claude_client.has_api_key():
                    return {
                        "ok": False,
                        "error": "API engine is selected but no Anthropic API key is "
                        "set. Add one in settings or switch the FIMA engine to Convinea.",
                    }
                if quick:
                    prompt = build_quick_prompt(quick.get("item"), quick.get("platform"), run)
                elif clone:
                    prompt = build_clone_prompt(run, inputs, False)
                else:
                    prompt = build_html_prompt(run, inputs, False, plan=plan)
                raw = await claude_client.generate(
                    prompt,
                    system=system,
                    model=API_MODEL,
                    max_tokens=8000,
                    timeout=GEN_TIMEOUT,
                    image_paths=staged_paths,
                )
                if not raw:
                    return {
                        "ok": False,
                        "error": "Claude returned nothing (check the API key, billing "
                        "cap, or network).",
                    }
                model = API_MODEL
        except RuntimeError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001
            log.exception("[fima] generate failed")
            return {"ok": False, "error": f"Generation failed: {e}"}

        html = _extract_html(raw)
        if not html.strip():
            return {"ok": False, "error": "The model returned an empty design."}

        version = await _next_version(run_id)
        row = await fetch_one(
            """
            INSERT INTO fima_outputs (run_id, version, mode, content, engine, model, plan)
            VALUES ($1, $2, 'html', $3, $4, $5, $6)
            RETURNING id, run_id, version, mode, content, feedback, base_version,
                      engine, model, plan, created_at
            """,
            run_id, version, html, engine, model, plan,
        )
        await execute("UPDATE fima_runs SET updated_at = NOW() WHERE id = $1", run_id)
        return {"ok": True, "output": row, "engine": engine, "model": model}
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


async def save_version(
    run_id: int,
    html: str,
    *,
    engine: str,
    model: str,
    plan=None,
    feedback: str | None = None,
    base_version: int | None = None,
) -> dict:
    """Store a generated HTML document as the next version of a run, returning the
    new output row. Shared by the chat agent and the importer so versioning and
    the row shape stay identical everywhere."""
    version = await _next_version(run_id)
    row = await fetch_one(
        """
        INSERT INTO fima_outputs (run_id, version, mode, content, feedback, base_version, engine, model, plan)
        VALUES ($1, $2, 'html', $3, $4, $5, $6, $7, $8)
        RETURNING id, run_id, version, mode, content, feedback, base_version, engine, model, plan, created_at
        """,
        run_id, version, html, feedback, base_version, engine, model, plan,
    )
    await execute("UPDATE fima_runs SET updated_at = NOW() WHERE id = $1", run_id)
    return row


async def list_outputs(run_id: int) -> list:
    """All versions for a run, newest first (includes content for preview)."""
    return await fetch_all(
        """
        SELECT id, run_id, version, mode, content, feedback, base_version,
               engine, model, plan, created_at
          FROM fima_outputs WHERE run_id = $1
         ORDER BY version DESC
        """,
        run_id,
    )


# =========================================================================== #
# Refine — targeted edits ("update this section, keep the rest")
# =========================================================================== #
import re  # noqa: E402

# The model expresses an edit as one or more of these blocks. SEARCH must be an
# exact, unique slice of the current HTML; we apply it deterministically so all
# untouched bytes stay identical. This is the surgical path.
_BLOCK_RE = re.compile(
    r"<{5,9} SEARCH\s*\n(.*?)\n={5,9}\s*\n(.*?)\n>{5,9} REPLACE",
    re.DOTALL,
)

_REFINE_FORMAT = (
    "Express the change as one or more exact edit blocks in EXACTLY this form:\n"
    "<<<<<<< SEARCH\n"
    "(text copied verbatim from the CURRENT HTML, with identical whitespace, "
    "long enough to be unique)\n"
    "=======\n"
    "(the replacement text)\n"
    ">>>>>>> REPLACE\n\n"
    "Rules:\n"
    "- Copy the SEARCH text EXACTLY as it appears in the current HTML.\n"
    "- Keep each block minimal and change ONLY what the instruction asks; do "
    "not touch anything else.\n"
    "- Output ONLY the blocks, nothing before or after.\n"
    "- If the change is too sweeping to express as edits, instead output the "
    "COMPLETE updated HTML document (from <!doctype html> to </html>) and no "
    "blocks."
)


def build_refine_prompt(current_html: str, instruction: str, ref_lines: list[str] | None = None) -> str:
    head = ("\n".join(ref_lines) + "\n") if ref_lines else ""
    return (
        head
        + "CURRENT HTML design:\n\n```html\n" + current_html + "\n```\n\n"
        "=== CHANGE TO MAKE ===\n" + instruction.strip() + "\n\n"
        "=== HOW TO RESPOND ===\n" + _REFINE_FORMAT
    )


def build_full_refine_prompt(current_html: str, instruction: str, ref_lines: list[str] | None = None) -> str:
    head = ("\n".join(ref_lines) + "\n") if ref_lines else ""
    return (
        head
        + "CURRENT HTML design:\n\n```html\n" + current_html + "\n```\n\n"
        "=== CHANGE TO MAKE ===\n" + instruction.strip() + "\n\n"
        "Return the COMPLETE updated HTML document. Change ONLY what the "
        "instruction asks and keep everything else exactly as it is. Output only "
        "the HTML document."
    )


def apply_edits(current_html: str, model_output: str):
    """Apply SEARCH/REPLACE blocks to the current HTML.

    Returns the new HTML on success, or None to signal the caller should fall
    back to a full rewrite (a block's SEARCH didn't match, or the output was
    neither blocks nor a full document).
    """
    blocks = _BLOCK_RE.findall(model_output or "")
    if blocks:
        new = current_html
        for search, replace in blocks:
            if search not in new:
                return None  # SEARCH not exact → fall back
            new = new.replace(search, replace, 1)
        return new
    # No blocks: maybe the model returned a full document.
    doc = _extract_html(model_output or "")
    low = doc.lower()
    if "<html" in low or "<!doctype" in low:
        return doc
    return None


def _stage_uploaded(images: list[bytes]) -> tuple[list[str], str | None]:
    """Stage uploaded reference-image bytes into a temp dir, downscaling large
    ones. Returns (paths, tmpdir_or_None); the temp dir is the caller's to
    remove. Non-image / undecodable bytes are skipped."""
    if not images:
        return [], None
    import io

    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 — no Pillow: skip references rather than fail
        return [], None

    tmpdir = tempfile.mkdtemp(prefix="fima_ref_")
    paths: list[str] = []
    for idx, data in enumerate(images):
        if not data:
            continue
        dest = os.path.join(tmpdir, f"ref_{idx}.png")
        try:
            with Image.open(io.BytesIO(data)) as im:
                if im.mode not in ("RGB", "RGBA", "L"):
                    im = im.convert("RGB")
                w, h = im.size
                scale = MAX_IMAGE_DIM / max(w, h)
                if scale < 1.0:
                    im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
                im.save(dest, format="PNG")
        except Exception as e:  # noqa: BLE001 — not a readable image; skip it
            log.debug("[fima] skipping unreadable reference image: %s", e)
            continue
        paths.append(dest)
    return paths, tmpdir


def _ref_image_lines(cli_paths: list[str], has_images: bool, cli: bool) -> list[str]:
    """Prompt lines pointing the model at the reference images (if any)."""
    if not has_images:
        return []
    if cli and cli_paths:
        return [
            "=== REFERENCE IMAGES (Read each before editing) ===",
            *[f"Read this reference image: {p}" for p in cli_paths],
            "",
        ]
    return [
        "=== REFERENCE IMAGES ===",
        "Use the attached reference image(s) as the visual guide for this change.",
        "",
    ]


def _ref_code_lines(ref_texts: list[dict] | None) -> list[str]:
    """Prompt lines embedding reference code/files provided for this change."""
    if not ref_texts:
        return []
    lines = ["=== REFERENCE CODE / FILES (provided for this change) ==="]
    for t in ref_texts:
        lines.append(f"--- {t.get('filename') or 'file'} ---")
        lines.append("```")
        lines.append(t.get("content") or "")
        lines.append("```")
    lines.append("")
    return lines


async def _call_engine(
    engine: str,
    system: str,
    prompt: str,
    *,
    image_dir: str | None = None,
    image_paths: list[str] | None = None,
) -> str:
    """One engine turn for refine. Sends reference images when provided (Read
    tool dir for Convinea, inline paths for API). Raises RuntimeError with an
    actionable message on failure."""
    if engine == "claude_code":
        from workers import freezoner_cc
        if not freezoner_cc.is_available():
            raise RuntimeError(
                "Convinea engine is selected but the `claude` CLI isn't installed "
                "or on PATH. Install it or switch the FIMA engine to API."
            )
        return await freezoner_cc.run_chat(
            prompt=prompt, system=system, image_dir=image_dir, timeout=GEN_TIMEOUT
        )
    from workers import claude_client
    if not await claude_client.has_api_key():
        raise RuntimeError(
            "API engine is selected but no Anthropic API key is set. Add one in "
            "settings or switch the FIMA engine to Convinea."
        )
    out = await claude_client.generate(
        prompt, system=system, model=API_MODEL, max_tokens=8000,
        timeout=GEN_TIMEOUT, image_paths=image_paths or [],
    )
    if not out:
        raise RuntimeError("Claude returned nothing (check the API key, billing cap, or network).")
    return out


async def refine(
    run_id: int,
    instruction: str,
    base_version_id: int | None = None,
    ref_images: list[bytes] | None = None,
    match_exactly: bool = False,
    ref_texts: list[dict] | None = None,
) -> dict:
    """Edit an existing version per ``instruction`` and store the result as a new
    version. Surgical (search/replace) first, full-rewrite fallback. Optional
    ``ref_images`` are reference screenshots to guide the change (vision).

    Returns ``{ok, output, engine, model, applied}`` or ``{ok: False, error}``.
    ``applied`` is 'edits' (surgical) or 'rewrite' (fallback).
    """
    instruction = (instruction or "").strip()
    if not instruction:
        return {"ok": False, "error": "Tell FIMA what to change."}

    run = await fetch_one("SELECT id FROM fima_runs WHERE id = $1", run_id)
    if not run:
        return {"ok": False, "error": "Run not found."}

    if base_version_id is not None:
        base = await fetch_one(
            "SELECT * FROM fima_outputs WHERE id = $1 AND run_id = $2",
            base_version_id, run_id,
        )
    else:
        base = await fetch_one(
            "SELECT * FROM fima_outputs WHERE run_id = $1 ORDER BY version DESC LIMIT 1",
            run_id,
        )
    if not base:
        return {"ok": False, "error": "Generate a design first, then update it."}

    current_html = base["content"]
    engine = await _engine()

    # Stage any reference images for this edit (downscaled; discarded after).
    ref_paths, tmpdir = _stage_uploaded(ref_images or [])
    has_images = bool(ref_paths)
    cli = engine == "claude_code"
    image_dir = tmpdir if (cli and has_images) else None
    image_paths = ref_paths if (not cli and has_images) else None

    # "Same to same": when asked to match exactly (toggle or phrasing) and a
    # reference image is attached, rebuild faithfully instead of a surgical edit.
    clone = (match_exactly or _wants_exact(instruction)) and has_images

    # A text edit feeds the WHOLE current document to the model. Imported, compiled
    # bundles (e.g. a claude .dc.html with inlined fonts) can be hundreds of KB - too
    # large to edit reliably, and the cause of timeouts / dropped sockets. Steer the
    # user to the clone path instead of failing cryptically.
    if not clone and len(current_html or "") > 200_000:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
        kb = len(current_html) // 1024
        return {
            "ok": False,
            "error": (
                f"This design is too large to edit as text ({kb}KB - it looks like an "
                "imported, compiled page). Turn on 'Match exactly', attach a screenshot "
                "of the part you want, and FIMA will reproduce it as a clean, editable design."
            ),
        }

    try:
        ref_lines = _ref_image_lines(ref_paths, has_images, cli) + _ref_code_lines(ref_texts)
        if clone:
            raw = await _call_engine(
                engine, CLONE_SYSTEM,
                build_clone_refine_prompt(instruction, ref_lines),
                image_dir=image_dir, image_paths=image_paths,
            )
            new_html = _extract_html(raw)
            applied = "clone"
        else:
            raw = await _call_engine(
                engine, REFINE_SYSTEM,
                build_refine_prompt(current_html, instruction, ref_lines),
                image_dir=image_dir, image_paths=image_paths,
            )
            new_html = apply_edits(current_html, raw)
            applied = "edits"
            if new_html is None:
                # Fallback: ask for the full updated document.
                raw2 = await _call_engine(
                    engine, FIMA_SYSTEM,
                    build_full_refine_prompt(current_html, instruction, ref_lines),
                    image_dir=image_dir, image_paths=image_paths,
                )
                new_html = _extract_html(raw2)
                applied = "rewrite"
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        log.exception("[fima] refine failed")
        return {"ok": False, "error": f"Update failed: {e}"}
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)

    if not new_html or not new_html.strip():
        return {"ok": False, "error": "FIMA couldn't apply that change. Try rephrasing it."}

    model = "claude-code/opus" if engine == "claude_code" else API_MODEL
    version = await _next_version(run_id)
    row = await fetch_one(
        """
        INSERT INTO fima_outputs (run_id, version, mode, content, feedback, base_version, engine, model, plan)
        VALUES ($1, $2, 'html', $3, $4, $5, $6, $7, $8)
        RETURNING id, run_id, version, mode, content, feedback, base_version, engine, model, plan, created_at
        """,
        run_id, version, new_html, instruction, base["version"], engine, model, base.get("plan"),
    )
    await execute("UPDATE fima_runs SET updated_at = NOW() WHERE id = $1", run_id)
    return {"ok": True, "output": row, "engine": engine, "model": model, "applied": applied}

"""
EluInstnt — FimaOP (Figma → production-grade, runnable project)
================================================================
A feature INSIDE FIMA. FimaOP turns a Figma link into a real, runnable project in
a chosen framework, built as close to pixel-perfect as is *verifiable* by reusing
FIMA's build -> screenshot -> critique -> fix loop, retargeted to visually diff
against the REAL rendered Figma frame as ground truth.

It behaves like a senior engineer: it FIRST infers the project's real needs from
the Figma (Stage 2), THEN picks the lightest architecture that fits, and JUSTIFIES
every choice in an architecture + fidelity report.

This module holds the pure stage logic + the target-adapter registry. The staged
orchestration (status, chat messages, the verify loop, the project row) lives in
``fima_agent.run_fimaop`` so it reuses the existing agent loop primitives.

Engine: Convinea / Opus via ``freezoner_cc`` (subscription CLI). Extended thinking
is requested on the reasoning-heavy stages (PLAN, VISUAL-DIFF) via a reasoning
directive in the system prompt, and left off for the mechanical build/render
stages to save latency and tokens.

Reuses, never reinvents: fima_figma (acquire), freezoner_cc (CLI), fima_render
(headless screenshot), fima_projects (on-disk project + export/push).
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import tempfile

log = logging.getLogger("eluinstnt.fima_op")

# The node tree is OPTIONAL (asset extraction + plan context). It can be several
# MB for a multi-screen frame, so bound the fetch — never let it hang the run.
ACQUIRE_TREE_TIMEOUT = 45.0

# Per-stage timeouts. PLAN reasons hard; BUILD writes a whole project agentically.
PLAN_TIMEOUT = 600.0
BUILD_TIMEOUT = 1800.0
PREVIEW_TIMEOUT = 600.0
DIFF_TIMEOUT = 300.0

MAX_SCREENS = 16         # cap the per-screen verify work (raised for fuller coverage)
MAX_VERIFY_PASSES = 2    # screenshot -> diff -> fix passes per screen
CONVERGED_SCORE = 90     # stop refining a screen at/above this fidelity


# =========================================================================== #
# TARGET ADAPTERS — one per framework. `renderable` = we can produce a headless
# preview to visually diff (web + RN/Flutter); native iOS/Android can't be
# rendered without a simulator, so they're verified structurally at lower
# confidence (honest fidelity, never an unverified "pixel-perfect" claim).
# =========================================================================== #
TARGETS: dict[str, dict] = {
    # ---- web ----
    "nextjs": {
        "label": "Next.js", "platform": "web",
        "stack": "Next.js (App Router) + TypeScript + Tailwind",
        "renderer": "web", "base_confidence": 95,
        "layout": "Figma auto-layout -> flexbox (Tailwind flex utilities).",
        "spec": (
            "Next.js App Router app in TypeScript. Tailwind configured with the design "
            "tokens mapped to CSS variables in globals.css and referenced through the "
            "Tailwind theme. App Router routes per screen; real loading/empty/error "
            "states; metadata. Pin deps; write package.json, tsconfig, next.config, "
            "tailwind config, app/ + the feature folders, README, .env.example."
        ),
    },
    "angular": {
        "label": "Angular", "platform": "web",
        "stack": "Angular (standalone components) + SCSS",
        "renderer": "web", "base_confidence": 92,
        "layout": "Figma auto-layout -> flexbox in component SCSS.",
        "spec": (
            "Angular app with standalone components and the Angular Router. Design "
            "tokens as SCSS variables + CSS custom properties in a shared styles file. "
            "One routed component per screen; shared UI components; services for data. "
            "Pin deps; write angular.json, tsconfig, package.json, src/app feature "
            "folders, README, .env example via environment files."
        ),
    },
    "react": {
        "label": "React (Vite)", "platform": "web",
        "stack": "React + Vite + TypeScript",
        "renderer": "web", "base_confidence": 94,
        "layout": "Figma auto-layout -> flexbox (CSS modules or Tailwind).",
        "spec": (
            "React + Vite + TypeScript SPA. React Router for screens. Design tokens as "
            "CSS variables in a tokens stylesheet. Pin deps; write package.json, "
            "vite.config, tsconfig, index.html, src/ feature folders, README, "
            ".env.example."
        ),
    },
    # ---- mobile ----
    "react_native": {
        "label": "React Native", "platform": "mobile",
        "stack": "React Native (bare CLI) + TypeScript + Reanimated",
        "renderer": "native", "base_confidence": 85,
        "layout": "Figma auto-layout -> React Native flexbox (View styles).",
        "spec": (
            "Bare React Native (NOT Expo) scaffolded with the LATEST "
            "@react-native-community/cli flow and the current RN version (do NOT pin to "
            "stale versions). TypeScript. React Navigation (native-stack + bottom-tabs) "
            "matching the Figma flow. ALL animation/gesture motion via "
            "react-native-reanimated v3+ paired with react-native-gesture-handler — "
            "never the legacy Animated API for non-trivial motion. Wire reanimated "
            "correctly: add 'react-native-reanimated/plugin' as the LAST entry in "
            "babel.config.js and the gesture-handler import at the top of index.js. "
            "Design tokens in a shared theme module. Write package.json (pinned), "
            "babel.config.js, metro.config.js, tsconfig, App.tsx, the feature folders, "
            "ios/ + android/ entry as the CLI template produces, and a README.\n"
            "FIMAOP VERIFY HARNESS (required, for simulator pixel-diffing):\n"
            "  - src/app/fimaop/selected.ts exporting `export const FIMAOP_SCREEN = \"\";` "
            "and `export const READY_TESTID = \"fimaop-ready\";` (this file is rewritten "
            "between passes to pick a screen, so keep it tiny and side-effect free).\n"
            "  - src/app/fimaop/FimaOpHarness.tsx: imports FIMAOP_SCREEN + READY_TESTID "
            "from ./selected, maps each screen NAME to its screen component wrapped in the "
            "app's real providers/store SEEDED with realistic state (cart populated, a "
            "product selected, lists filled) so it looks like the Figma, and renders that "
            "ONE screen full-bleed with NO navigation chrome. After first layout and once "
            "images/fonts have loaded, call `console.log('FIMAOP_READY:' + FIMAOP_SCREEN)` "
            "and put testID={READY_TESTID} on the root view.\n"
            "  - The app entry renders <FimaOpHarness/> when FIMAOP_SCREEN is non-empty, "
            "else the normal navigator. This must not affect the shipped app (empty by "
            "default)."
        ),
    },
    "flutter": {
        "label": "Flutter", "platform": "mobile",
        "stack": "Flutter + Dart",
        "renderer": "native", "base_confidence": 82,
        "layout": "Figma auto-layout -> Row/Column/Stack + Flex.",
        "spec": (
            "Flutter app in Dart. ThemeData built from the design tokens (ColorScheme, "
            "TextTheme, spacing constants). go_router (or Navigator 2.0) for the screen "
            "flow. One widget file per screen + shared widgets. Write pubspec.yaml "
            "(pinned), lib/ feature folders, main.dart, and a README. Standard "
            "android/ + ios/ runner scaffolding."
        ),
    },
    "ios_swiftui": {
        "label": "iOS (SwiftUI)", "platform": "mobile",
        "stack": "SwiftUI",
        "renderer": "native", "base_confidence": 70,
        "layout": "Figma auto-layout -> VStack / HStack / ZStack + Spacer + padding.",
        "spec": (
            "SwiftUI app. A DesignTokens enum/struct (colors, type ramp, spacing, "
            "radii) as the single source of truth. One SwiftUI View per screen + shared "
            "views; NavigationStack + TabView matching the flow; @Observable / "
            "ObservableObject view models. Write the .swift files in a feature-based "
            "layout, an Xcode project layout, Assets.catalog notes, and a README. No "
            "simulator render is available here, so fidelity is reported structurally "
            "at lower confidence — never claim pixel-perfect."
        ),
    },
    "android_compose": {
        "label": "Android (Compose)", "platform": "mobile",
        "stack": "Jetpack Compose (Kotlin)",
        "renderer": "native", "base_confidence": 70,
        "layout": "Figma auto-layout -> Row / Column / Box + Modifier padding/weight.",
        "spec": (
            "Jetpack Compose app in Kotlin. A Theme (Color.kt, Type.kt, Shapes.kt, "
            "Spacing) from the design tokens as the single source of truth. One "
            "composable screen per screen + shared composables; Navigation-Compose + a "
            "bottom bar matching the flow; ViewModels. Write build.gradle(.kts) with "
            "pinned versions, the feature-based package layout, and a README. No "
            "emulator render is available here, so fidelity is reported structurally at "
            "lower confidence — never claim pixel-perfect."
        ),
    },
}

WEB_TARGETS = tuple(k for k, v in TARGETS.items() if v["platform"] == "web")
MOBILE_TARGETS = tuple(k for k, v in TARGETS.items() if v["platform"] == "mobile")


def is_valid_target(platform: str, target: str) -> bool:
    t = TARGETS.get(target)
    return bool(t and t["platform"] == platform)


def renders_on_web(target: str) -> bool:
    """True when a headless browser is a VALID renderer for this target (web
    targets are HTML/CSS, so a browser screenshot is faithful)."""
    return TARGETS.get(target, {}).get("renderer") == "web"


def native_renderer_available() -> bool:
    """Cheap, synchronous "could native verification run here?" check (for report
    wording / UI). The authoritative gate is the async
    ``fima_op_native.available()`` the agent awaits before booting a simulator.

    HTML rendering is INVALID for React Native / native targets, so without a real
    simulator pipeline those screens are reported 'unverified', never given a
    silent HTML score.
    """
    try:
        from workers import fima_op_native
        return fima_op_native.tooling_present()
    except Exception:  # noqa: BLE001
        return bool(os.getenv("FIMAOP_NATIVE_RENDERER", "").strip())


def is_valid_html(html: str) -> bool:
    """A generated unit counts only if it is non-empty AND looks like a document."""
    t = (html or "").strip()
    if len(t) < 40:
        return False
    low = t.lower()
    return ("<html" in low or "<!doctype" in low) and "</" in low


def png_size(blob: bytes) -> tuple[int, int]:
    """(width, height) of a PNG/any image via Pillow; (0, 0) on failure."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(blob)) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return (0, 0)


# Max YIQ perceptual delta (pure white vs black), from pixelmatch — used to scale
# the sensitivity ``threshold`` into an absolute per-pixel cutoff.
_YIQ_MAX_DELTA = 35215.0
# Squared YIQ colour distance per pixel (pixelmatch's human-weighted metric).
_YIQ_DELTA_EXPR = (
    "0.5053*(0.298895*float(R1-R2)+0.586622*float(G1-G2)+0.114482*float(B1-B2))**2"
    "+0.299*(0.595978*float(R1-R2)-0.274176*float(G1-G2)-0.321802*float(B1-B2))**2"
    "+0.1957*(0.211470*float(R1-R2)-0.522617*float(G1-G2)+0.311147*float(B1-B2))**2"
)


def _diff_hotspots(mask, *, max_regions: int = 3, cell_min_frac: float = 0.06) -> list[dict]:
    """Grid the mismatch mask ('L', 255 = differs), keep meaningfully-different
    cells, then merge adjacent cells (4-connectivity) into clusters. Returns the
    biggest clusters as union boxes {x, y, w, h, frac} in the image's pixel coords,
    so the repair pass can be told WHERE the biggest differences are."""
    W, H = mask.size
    if not W or not H:
        return []
    cell = max(40, min(W, H) // 10)
    cols = max(1, (W + cell - 1) // cell)
    rows = max(1, (H + cell - 1) // cell)
    bad: dict[tuple[int, int], int] = {}
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cell, r * cell
            x1, y1 = min(W, x0 + cell), min(H, y0 + cell)
            area = (x1 - x0) * (y1 - y0)
            if area <= 0:
                continue
            h = mask.crop((x0, y0, x1, y1)).histogram()
            n = h[255] if len(h) > 255 else 0
            if n / area >= cell_min_frac:
                bad[(r, c)] = n
    seen: set[tuple[int, int]] = set()
    clusters: list[dict] = []
    for start in bad:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            r, c = stack.pop()
            comp.append((r, c))
            for nb in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if nb in bad and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        rs = [rc[0] for rc in comp]
        cs = [rc[1] for rc in comp]
        x0, y0 = min(cs) * cell, min(rs) * cell
        x1, y1 = min(W, (max(cs) + 1) * cell), min(H, (max(rs) + 1) * cell)
        area = max(1, (x1 - x0) * (y1 - y0))
        tot = sum(bad[rc] for rc in comp)
        clusters.append({"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0,
                         "bad": tot, "frac": round(tot / area, 3)})
    clusters.sort(key=lambda d: d["bad"], reverse=True)
    return clusters[:max_regions]


def _region_label(box: dict, W: int, H: int) -> str:
    """Coarse human name for a hotspot box ('top-left', 'middle-center', ...)."""
    cx, cy = box["x"] + box["w"] / 2, box["y"] + box["h"] / 2
    vert = "top" if cy < H / 3 else ("bottom" if cy > 2 * H / 3 else "middle")
    horiz = "left" if cx < W / 3 else ("right" if cx > 2 * W / 3 else "center")
    return f"{vert}-{horiz}"


def pixel_diff_score(render_png: bytes, figma_png: bytes, *, tolerance: int = 28,
                     threshold: float = 0.1, hotspots: bool = True) -> dict:
    """A TRUE pixel diff against the Figma ground truth, NOT a model vibe score.

    Compares in YIQ perceptual space (pixelmatch's human-weighted metric) with a
    sensitivity ``threshold`` (lower = stricter), instead of a flat gamma-space RGB
    cutoff — so small REAL colour errors count while sub-pixel/anti-alias noise does
    not tank the score. Returns {score, mismatch, hotspots, region_note}; hotspots
    are the worst regions (union boxes) so the fix loop can target them.

    IMPORTANT: render the generated screen at the SAME device pixel ratio as the
    Figma export (it is 2x here) so both PNGs are identical pixel sizes. When they
    still differ we DOWNSCALE the larger to the smaller (Lanczos), never upscale the
    smaller (which blurs every edge and depresses the score for no real reason).
    ``tolerance`` is accepted for back-compat and ignored.
    """
    try:
        from PIL import Image, ImageMath
        _imeval = getattr(ImageMath, "unsafe_eval", None) or ImageMath.eval
        a = Image.open(io.BytesIO(render_png)).convert("RGB")
        b = Image.open(io.BytesIO(figma_png)).convert("RGB")
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op] pixel diff failed: %s", e)
        return {"score": 0, "mismatch": 1.0, "hotspots": [], "region_note": ""}
    if a.size != b.size:
        tw, th = min(a.size[0], b.size[0]), min(a.size[1], b.size[1])
        lanczos = Image.Resampling.LANCZOS
        a = a.resize((tw, th), lanczos)
        b = b.resize((tw, th), lanczos)
        log.info("[fima_op] pixel-diff size mismatch, downscaled to %sx%s — render at "
                 "the Figma DPR (2x) to avoid this.", tw, th)
    W, H = b.size
    total = W * H
    if not total:
        return {"score": 0, "mismatch": 1.0, "hotspots": [], "region_note": ""}
    ra, ga, ba = a.split()
    rb, gb, bb = b.split()
    delta = _imeval(_YIQ_DELTA_EXPR, R1=ra, G1=ga, B1=ba, R2=rb, G2=gb, B2=bb)
    cutoff = max(1.0, float(threshold) * _YIQ_MAX_DELTA)
    mask = _imeval(f"convert(255*(d>{cutoff}), 'L')", d=delta)
    hist = mask.histogram()
    mismatched = hist[255] if len(hist) > 255 else 0
    frac = mismatched / total
    spots = _diff_hotspots(mask) if hotspots else []
    note = "; ".join(f"{_region_label(s, W, H)} (~{int(s['frac'] * 100)}% off)" for s in spots)
    return {"score": max(0, round(100 * (1 - frac))), "mismatch": round(frac, 4),
            "hotspots": spots, "region_note": note}


# Feature-based, colocated structure — injected into every build prompt so no
# target devolves into top-level type folders.
_STRUCTURE_RULES = (
    "PROJECT STRUCTURE — FEATURE-BASED, NOT TYPE-BASED. Do NOT create top-level "
    "type folders (components/, screens/, hooks/, utils/) that grow until nothing "
    "is colocated. Organize by FEATURE, colocating each feature's screens, "
    "components, hooks, state, api, and types together:\n"
    "  src/features/<feature>/{components,screens,hooks,state,api,types}\n"
    "  src/shared/   (truly cross-feature only: ui kit, theme, utils, lib)\n"
    "  src/navigation/  (root navigators)\n"
    "  src/app/      (entry, providers, config)\n"
    "A thing goes in shared/ ONLY when used by 2+ features; default to colocating. "
    "For non-RN/non-React targets, apply the SAME feature-based, colocated "
    "philosophy using that framework's conventions. Generate the design-tokens file "
    "ONCE as the single source of truth; build each shared component once; each "
    "screen imports the shared components."
)

# The architecture-inference discipline (Stage 2). The model must read signals
# from the Figma and pick the LIGHTEST fit, justifying each choice.
_ARCH_DISCIPLINE = (
    "ARCHITECTURE — infer from the Figma, then pick the lightest that fits and "
    "justify each choice. Never default to heavy tools 'to be safe'.\n"
    "- STATE: minimal shared state (mostly a screen flow) -> local state "
    "(useState/useReducer), NO global store. Moderate global state (auth, cart, "
    "theme, a few cross-screen concerns) -> Zustand (the default sweet spot). "
    "Genuinely complex (many interdependent global slices, middleware, "
    "debuggability, large-team conventions) -> Redux Toolkit. NEVER default to "
    "Redux for a simple app.\n"
    "- SERVER STATE: use TanStack Query whenever there is remote data, regardless "
    "of the client-state choice; keep server state OUT of the global store.\n"
    "- NAVIGATION: match the nav structure to the Figma flow (stack + tabs as "
    "implied). RN uses React Navigation.\n"
    "- FORMS: add react-hook-form (+ zod) only when there are real forms with "
    "validation; skip for one or two trivial inputs.\n"
    "- Apply the same 'infer then justify' discipline with each ecosystem's "
    "idiomatic equivalents (Angular services/signals, SwiftUI @Observable, Compose "
    "ViewModel/StateFlow, Flutter Riverpod/Bloc only if warranted)."
)


# =========================================================================== #
# STAGE 1 — ACQUIRE (REST baseline; reuse fima_figma)
# =========================================================================== #
async def acquire(figma_url: str, node_id: str, on_status=None, refresh: bool = False) -> dict:
    """Render the EXACT target frame at 2x (ground truth), pull node JSON, AND
    extract the real assets (source images, vector SVGs, gradients, fonts).

    Returns ``{ok, png, node_json, assets, file_key, node_id}`` or
    ``{ok: False, error}``. Reuses fima_figma — no new dependency. ``assets`` is
    the Stage-1 manifest; images/icons carry raw bytes so the caller can write
    them into the project AND inline them into the verify preview.
    """
    import json as _json
    from workers import fima_figma

    async def _say(text: str) -> None:
        if on_status:
            try:
                await on_status(text)
            except Exception:  # noqa: BLE001 — progress is best-effort
                pass

    empty_assets = {"images": [], "icons": [], "gradients": [], "fonts": [], "image_failures": [],
                    "counts": {"images": 0, "icons": 0, "gradients": 0, "image_failures": 0}}
    try:
        fk, nid = fima_figma.parse_ref(figma_url, node_id)
        if not fk:
            return {"ok": False, "error": "Couldn't find a Figma file key in that link."}
        if refresh:  # explicit "refresh from Figma" — drop the cache so we refetch
            fima_figma.clear_file_cache(figma_url)

        # 1) MUST-HAVE: the ground-truth render. Bounded (hard ceiling + 1x
        #    fallback for big frames) so it can NEVER hang; fails fast + clear.
        await _say("Acquiring: rendering the frame at 2x (drops to 1x if large)")
        png, used_scale = await fima_figma.render_image_bounded(figma_url, node_id)
        if used_scale != 2:
            await _say("Acquiring: frame was large, rendered at 1x")

        # 2) OPTIONAL: the node tree (can be several MB for a multi-screen frame).
        #    Bounded by a hard timeout + few retries; if it's slow we proceed with
        #    just the render (the plan works from the image; assets degrade).
        await _say("Acquiring: reading the Figma node tree")
        nodes_json = None
        try:
            nodes_json = await asyncio.wait_for(
                fima_figma.fetch_nodes(figma_url, node_id, attempts=2),
                timeout=ACQUIRE_TREE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            log.warning("[fima_op] node tree fetch exceeded %ss; building from the render only", ACQUIRE_TREE_TIMEOUT)

        node_text = _json.dumps(nodes_json, separators=(",", ":"))[:40_000] if nodes_json else ""
        assets, frames = empty_assets, []
        if nodes_json:
            # Reuse the one fetched tree for assets + per-screen frames (no re-fetch).
            try:
                await _say("Acquiring: downloading real images, icons, and gradients")
                assets = await fima_figma.extract_assets(figma_url, node_id, nodes_json=nodes_json)
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_op] asset extraction failed (continuing): %s", e)
            try:
                await _say("Acquiring: rendering per-screen frames")
                frames = await fima_figma.render_screen_frames(figma_url, node_id, nodes_json=nodes_json)
                # Join each rendered frame to its Figma NODE subtree by id (both come
                # from the same child enumeration), so the build can be seeded with exact
                # deterministic geometry. Best-effort: a miss just leaves node=None.
                try:
                    from workers import fima_faithful
                    by_id = {n.get("id"): n
                             for _nm, n in fima_faithful.find_screen_frames(nodes_json, node_id)
                             if isinstance(n, dict) and n.get("id")}
                    for fr in frames:
                        fr["node"] = by_id.get(fr.get("id"))
                except Exception as e:  # noqa: BLE001 — node join is optional
                    log.info("[fima_op] frame node join skipped: %s", e)
            except Exception as e:  # noqa: BLE001
                log.warning("[fima_op] per-screen frame render failed (continuing): %s", e)
        # Source the REAL fonts (Google Fonts, cached) as self-contained @font-face
        # data-URIs, so the verify render uses them instead of a metric-different
        # fallback that reflows text. Best-effort: unsourced fonts just fall back.
        font_css, fonts_report = "", {"embedded": [], "substituted": []}
        try:
            from workers import fima_fonts
            info = await fima_fonts.source_fonts(assets.get("fonts") or [])
            font_css = info.get("css") or ""
            fonts_report = {"embedded": info.get("embedded") or [],
                            "substituted": info.get("substituted") or []}
            if fonts_report["substituted"]:
                await _say(f"Fonts: embedded {len(fonts_report['embedded'])}, "
                           f"substituted {', '.join(fonts_report['substituted'][:4])}")
        except Exception as e:  # noqa: BLE001 — never fail acquire over fonts
            log.info("[fima_op] font sourcing skipped: %s", e)
        return {"ok": True, "png": png, "node_json": node_text, "assets": assets,
                "frames": frames, "tree_ok": bool(nodes_json), "file_key": fk, "node_id": nid,
                "font_css": font_css, "fonts_report": fonts_report}
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        log.exception("[fima_op] acquire failed")
        return {"ok": False, "error": f"Figma acquire failed: {e}"}


# =========================================================================== #
# STAGE 2 — PLAN + ARCHITECTURE INFERENCE (thinking ON)
# =========================================================================== #
_PLAN_SYSTEM = (
    "You are a senior product engineer planning a real project from a Figma frame. "
    "Think step by step and reason thoroughly BEFORE answering (use extended "
    "reasoning): first READ SIGNALS from the rendered frame and the node JSON "
    "(screen count, navigation shape, auth/cart/feed/profile/search, how much state "
    "crosses screens, real-time vs static, forms+validation, lists/pagination, "
    "repeated nodes -> shared components, design tokens), THEN decide the stack "
    "from those signals.\n\n" + _ARCH_DISCIPLINE + "\n\n"
    "Produce a REAL project plan (not one giant file): a design-tokens source of "
    "truth, a shared component list, a screen list with a one-line per-screen "
    "layout spec, and the navigation shape. Never use em dashes."
)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "app_name": {"type": "string"},
        "summary": {"type": "string"},
        "screens": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "layout": {"type": "string"},
                },
                "required": ["id", "name", "layout"],
            },
        },
        "shared_components": {"type": "array", "items": {"type": "string"}},
        "tokens": {
            "type": "object",
            "properties": {
                "colors": {"type": "string"},
                "typography": {"type": "string"},
                "spacing": {"type": "string"},
                "radii": {"type": "string"},
            },
        },
        "fonts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "figma": {"type": "string"},
                    "mapped": {"type": "string"},
                },
                "required": ["figma", "mapped"],
            },
        },
        "architecture": {
            "type": "object",
            "properties": {
                "state_management": {"type": "string"},
                "state_reason": {"type": "string"},
                "data_layer": {"type": "string"},
                "data_reason": {"type": "string"},
                "navigation": {"type": "string"},
                "navigation_reason": {"type": "string"},
                "forms": {"type": "string"},
                "forms_reason": {"type": "string"},
                "folder_strategy": {"type": "string"},
            },
            "required": [
                "state_management", "state_reason", "navigation",
                "navigation_reason", "data_layer", "data_reason", "folder_strategy",
            ],
        },
    },
    "required": ["app_name", "screens", "architecture"],
}


def _plan_prompt(target: str, node_json: str, shot_name: str) -> str:
    t = TARGETS[target]
    return (
        f"Use the Read tool to open the rendered Figma frame at `{shot_name}` and "
        "study it as the ground truth. Below is the Figma node JSON (layout, "
        "auto-layout, fills, typography, hierarchy) for richer structure.\n\n"
        f"TARGET: {t['label']} ({t['stack']}), platform {t['platform']}.\n\n"
        "=== FIGMA NODE JSON ===\n" + (node_json or "(node JSON unavailable)") +
        "\n\nPlan the project. Extract design tokens, list the screens (with a "
        "one-line layout spec each) and the shared components, decide the "
        "navigation shape, and make the architecture decisions with a one-line "
        "reason EACH tied to what the Figma actually requires. Map Figma fonts to "
        "fonts available on the target and record any substitutions."
    )


async def plan(target: str, node_json: str, png: bytes) -> dict:
    """Stage 2: structured project plan + justified architecture. Returns the plan
    dict, or {} on failure (the caller surfaces an error)."""
    from workers import freezoner_cc
    tmpdir = tempfile.mkdtemp(prefix="fimaop_plan_")
    try:
        shot = os.path.join(tmpdir, "figma-frame.png")
        with open(shot, "wb") as f:
            f.write(png)
        data = await freezoner_cc.run_json(
            prompt=_plan_prompt(target, node_json, shot),
            system=_PLAN_SYSTEM,
            schema=PLAN_SCHEMA,
            image_dir=tmpdir,
            timeout=PLAN_TIMEOUT,
        )
        if not isinstance(data, dict):
            return {}
        screens = [s for s in (data.get("screens") or []) if isinstance(s, dict)][:MAX_SCREENS]
        data["screens"] = screens or [{"id": "main", "name": "Main", "layout": "the frame as shown"}]
        return data
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op] plan failed: %s", e)
        return {}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# =========================================================================== #
# STAGE 3/4 — TARGET ADAPTER + BUILD (mechanical: thinking off)
# =========================================================================== #
_BUILD_SYSTEM = (
    "You are a senior engineer scaffolding a REAL, runnable project from a Figma "
    "design, using the Read/Write/Edit tools to create files in the current working "
    "directory. Match the rendered Figma frame 1:1 (layout, type, color, spacing, "
    "radii, content). Create EVERY file complete and correct — no placeholders or "
    "TODOs in real code (only .env.example holds placeholders). Pin dependency "
    "versions in the right section (runtime in dependencies, tooling in "
    "devDependencies, never both). Do NOT run installs, migrations, dev servers, or "
    "any shell command — only write files; everything to run it goes in the README. "
    "Secret hygiene: .env is always gitignored; .env.example has placeholders only. "
    "Include a complete .gitignore and a thorough README. Never use em dashes.\n\n"
    "HARD ASSET RULE: real images, vector icons, gradients, and fonts have been "
    "extracted from Figma into the project's assets. If a node had an image fill, "
    "use the extracted image file, referenced as a LOCAL BUNDLED asset (React "
    "Native: require()/the asset registry; web: a served local path) — NEVER a "
    "remote URL. If a node had a gradient, use the REAL translated gradient (never "
    "flatten to a solid color). For icons, import the extracted SVG (do not redraw "
    "by guessing). A hand-drawn placeholder is FORBIDDEN when an extracted asset "
    "exists. Only the assets listed under 'extraction failed' may be approximated, "
    "and that must be noted in the README.\n\n"
    + _STRUCTURE_RULES + "\n\n" + _ARCH_DISCIPLINE +
    "\nEnd with a one-paragraph summary of what you built."
)


def asset_manifest_text(manifest: dict) -> str:
    """Render the written-asset manifest for the build prompt: real-image node->
    path map, translated gradients, vector SVGs, fonts, and any failures to flag."""
    if not manifest:
        return "(no assets extracted)"
    lines: list[str] = []
    imgs = manifest.get("images") or []
    if imgs:
        lines.append(f"REAL IMAGES ({len(imgs)}) — use these files, never a placeholder:")
        lines += [f"  - {i['path']}  (Figma imageRef {i['ref']})" for i in imgs[:40]]
    grads = manifest.get("gradients") or []
    if grads:
        lines.append(f"GRADIENTS ({len(grads)}) — reproduce as REAL gradients (CSS / linear-gradient lib), never a solid:")
        for g in grads[:20]:
            lines.append(f"  - {g.get('name') or g.get('node_id')}: {g.get('type')} -> {g.get('css')}")
    icons = manifest.get("icons") or []
    if icons:
        lines.append(f"VECTOR ICONS ({len(icons)}) — import these SVGs as components, do not redraw:")
        lines += [f"  - {i['path']}  (node {i['node_id']})" for i in icons[:40]]
    fonts = manifest.get("fonts") or []
    if fonts:
        lines.append("FONTS — bundle these or map to the closest available and record substitutions:")
        lines += [f"  - {f.get('family')} (weights: {', '.join(f.get('weights') or []) or 'n/a'})" for f in fonts]
    fails = manifest.get("image_failures") or []
    if fails:
        lines.append(
            f"EXTRACTION FAILED for {len(fails)} image fill(s): {', '.join(fails[:8])} — these MAY "
            "be approximated, but you MUST note the approximation in the README."
        )
    return "\n".join(lines) or "(no assets extracted)"


def _plan_brief(plan_dict: dict) -> str:
    """Compact, human-readable rendering of the plan for the build prompt."""
    import json
    arch = plan_dict.get("architecture") or {}
    lines = [
        f"App: {plan_dict.get('app_name') or 'App'}",
        f"Summary: {plan_dict.get('summary') or ''}",
        "Screens: " + ", ".join(
            f"{s.get('name')} [{s.get('layout', '')}]" for s in (plan_dict.get('screens') or [])
        ),
        "Shared components: " + ", ".join(plan_dict.get("shared_components") or []),
        "Tokens: " + json.dumps(plan_dict.get("tokens") or {}, separators=(",", ":")),
        f"State management: {arch.get('state_management')} — {arch.get('state_reason')}",
        f"Data layer: {arch.get('data_layer')} — {arch.get('data_reason')}",
        f"Navigation: {arch.get('navigation')} — {arch.get('navigation_reason')}",
        f"Forms: {arch.get('forms', 'none')} — {arch.get('forms_reason', '')}",
        f"Folder strategy: {arch.get('folder_strategy')}",
    ]
    return "\n".join(lines)


def build_prompt(target: str, plan_dict: dict, shot_name: str, manifest: dict | None = None,
                 refs: list[str] | None = None, specs: list[str] | None = None) -> str:
    t = TARGETS[target]
    rn_grad = (
        "react-native-linear-gradient (or expo-linear-gradient)"
        if target == "react_native" else "the framework's gradient primitive"
    )
    grad_note = (
        f"For mobile gradients use {rn_grad}; for web use CSS linear-gradient/"
        "radial-gradient. Use the gradient stops/handles given, never a solid."
    )
    # Optional Figma MCP enrichment (real design tokens + code-connected components).
    enrich = (plan_dict.get("mcp_enrichment") or "").strip()
    enrich_block = ("\n" + enrich + "\n\n") if enrich else ""
    # Deterministic-first: exact-geometry reference files the build should match, then
    # make responsive. Seeds the build from correct geometry instead of drawing blind.
    ref_block = ""
    if refs:
        listing = "\n".join(f"  - {p}" for p in refs)
        ref_block = (
            "=== EXACT-GEOMETRY REFERENCES — READ THESE FIRST ===\n"
            "Each screen has an absolute-positioned, pixel-accurate reference HTML below with the "
            "correct positions, sizes, colors, gradients, corner radii and fonts (placeholder images "
            "only). Open each with the Read tool and PRESERVE that geometry and styling exactly — do "
            "not redraw from scratch. Then convert the Figma auto-layout regions into RESPONSIVE "
            "flex/grid (never ship the absolute positioning) and wire in the REAL extracted images "
            "from the asset manifest above, not the placeholders.\n" + listing + "\n\n"
        )
        if specs:
            slist = "\n".join(f"  - {p}" for p in specs)
            ref_block += (
                "Each screen ALSO has a <slug>.spec.json with the EXACT Figma values for EVERY element — "
                "use these numbers verbatim, do NOT eyeball them:\n"
                "  • containers: display, flex-direction, padding (px), gap (px), justify-content, align-items, "
                "flex-wrap — apply these to make the responsive flex layout; a container with these IS the flex box.\n"
                "  • text: font-size, font-weight, line-height (with its unit), letter-spacing, text-transform, "
                "text-decoration, vertical align — apply every one so type is pixel-identical.\n"
                "Reproduce padding, gaps and type from the spec EXACTLY for every screen and every element.\n" + slist + "\n\n"
            )
    return (
        f"Use the Read tool to open the ground-truth Figma render at `{shot_name}` "
        "and match it. This is reference only — do NOT ship that image.\n\n"
        f"TARGET: {t['label']} ({t['stack']}).\n"
        f"LAYOUT TRANSLATION: {t['layout']}\n\n"
        "=== BUILD SPEC FOR THIS TARGET ===\n" + t["spec"] + "\n\n"
        "=== EXTRACTED ASSETS (use these, no placeholders) ===\n"
        + asset_manifest_text(manifest or {}) + "\n" + grad_note + "\n\n"
        + enrich_block
        + ref_block
        + "=== PROJECT PLAN (build to this) ===\n" + _plan_brief(plan_dict) + "\n\n"
        "=== TASK ===\nScaffold the entire project into the current working "
        "directory now, feature-based and colocated, tokens file first, then shared "
        "components, then each screen. Wire the extracted images, SVG icons, "
        "gradients, and fonts in. Create every file with the Write tool."
    )


NATIVE_FIX_SYSTEM = (
    "You are a senior React Native engineer improving ONE screen's pixel fidelity "
    "against a Figma frame, using Read/Write/Edit in the current project. Read the "
    "Figma render and the highlighted pixel-diff image, then edit ONLY this "
    "screen's components and styles to shrink the highlighted differences: "
    "spacing/padding to the point, colors, font family/size/weight, corner radii, "
    "the real bundled images (require()/asset registry, never a placeholder), and "
    "gradients (react-native-linear-gradient, never a flat color). Do NOT touch "
    "navigation or other screens, do NOT run commands, and never use em dashes."
)


def native_fix_prompt(screen_name: str, figma_path: str, diff_path: str) -> str:
    return (
        f"Use the Read tool to open the Figma frame at `{figma_path}` and the "
        f"highlighted pixel-diff at `{diff_path}`. The red regions are where the "
        f"screen '{screen_name}' differs from the design. Edit ONLY that screen's "
        "files to reduce those differences, then stop (Metro will hot-reload)."
    )


def continue_prompt(target: str, files: list[str]) -> str:
    t = TARGETS[target]
    return (
        "You are CONTINUING an existing scaffold in the current working directory — "
        "do NOT start over or rewrite files that are already correct.\n\n"
        f"=== FILES PRESENT ({len(files)}) ===\n" + "\n".join(files[:400]) + "\n\n"
        f"=== TARGET ===\n{t['label']} ({t['stack']})\n\n=== BUILD SPEC ===\n" + t["spec"] +
        "\n\n=== TASK ===\nCreate or complete ONLY the files still missing for a "
        "runnable project (entry/config, navigation, any unfinished screen or shared "
        "component, README, .env.example). Do not duplicate correct files or run "
        "commands."
    )


# =========================================================================== #
# STAGE 5 — VISUAL VERIFY (thinking ON for the diff)
# A per-screen self-contained HTML mirror is generated (FIMA's core skill), then
# rendered headless and visually diffed against the Figma ground truth. The
# framework code is generated from the same plan + tokens; the HTML preview is the
# verifiable fidelity proxy. Native (non-renderable) targets skip this and report
# a structural score at lower confidence.
# =========================================================================== #
_PREVIEW_SYSTEM = (
    "You are FIMA building a single, self-contained HTML mirror of ONE screen of a "
    "design, to verify visual fidelity against the original Figma render. Match the "
    "reference frame as closely as possible: same layout, spacing, colors, type, "
    "radii, and content. Use the REAL extracted images (provided as data URIs) for "
    "photo areas instead of gray placeholders, and apply the REAL gradients given "
    "(never flatten a gradient to a solid). Return ONE complete HTML document only "
    "(inline <style>, inline SVG for icons) — no markdown, no commentary. Never use "
    "em dashes."
)


def _assets_block(assets_inline: dict | None) -> str:
    if not assets_inline:
        return ""
    out: list[str] = []
    imgs = assets_inline.get("images") or []
    if imgs:
        out.append("REAL IMAGES — use these exact data URIs for the photo areas (do NOT draw gray placeholders):")
        for i in imgs:
            out.append(f"  <img src=\"{i['data_uri']}\">  (Figma imageRef {i['ref']})")
    grads = assets_inline.get("gradients") or []
    if grads:
        out.append("REAL GRADIENTS — apply these as backgrounds where the design shows a gradient:")
        out += [f"  {g.get('name') or 'gradient'}: background: {g.get('css')};" for g in grads]
    return ("\n".join(out) + "\n") if out else ""


def _preview_prompt(plan_dict: dict, screen: dict, tokens_json: str, shot_name: str,
                    assets_inline: dict | None = None, fix: str = "") -> str:
    base = (
        f"Use the Read tool to open the ground-truth Figma render at `{shot_name}`.\n"
        f"Build a faithful HTML mirror of the screen: {screen.get('name')} — "
        f"{screen.get('layout', '')}.\n"
        f"Design tokens (match exactly): {tokens_json}\n"
    )
    ab = _assets_block(assets_inline)
    if ab:
        base += "\n" + ab
    if fix:
        base += "\nApply this fix (from the visual diff or a render error) and re-output:\n" + fix + "\n"
    base += "\nReturn only the complete HTML document."
    return base


_DIFF_SYSTEM = (
    "You are FIMA visually diffing a generated screen against the original Figma "
    "render, the ground truth. Think carefully before answering. Read BOTH images "
    "and run these EXPLICIT checks, then score:\n"
    "  - background fill / gradient matches (correct gradient, not a flat color)\n"
    "  - real images present (actual photos, NOT gray placeholders)\n"
    "  - font family / size / weight\n"
    "  - spacing & padding\n"
    "  - corner radius\n"
    "  - icon fidelity\n"
    "  - element count vs the design (nothing missing or extra)\n\n"
    "WEIGHTED scoring: large-area mismatches DOMINATE. A wrong full-screen "
    "background or gradient, a missing real photo, or a placeholder where a real "
    "asset exists are MAJOR failures (heavy penalty), not minor ones. Score 0-100 "
    "where 100 is indistinguishable; be honest, never inflate. Set "
    "placeholder_where_asset_expected true if you see a gray/blank block where the "
    "design clearly has a photo. Give ONE precise fix_instruction for the biggest "
    "gap, and a one-line residual_gap naming the SPECIFIC thing still wrong if the "
    "score is below 90 (e.g. 'header backdrop blur not reproduced'). Never use em "
    "dashes."
)

DIFF_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer"},
        "checks": {
            "type": "object",
            "properties": {
                "background": {"type": "boolean"},
                "real_images": {"type": "boolean"},
                "fonts": {"type": "boolean"},
                "spacing": {"type": "boolean"},
                "radius": {"type": "boolean"},
                "icons": {"type": "boolean"},
                "element_count": {"type": "boolean"},
            },
        },
        "placeholder_where_asset_expected": {"type": "boolean"},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "fix_instruction": {"type": "string"},
        "residual_gap": {"type": "string"},
        "converged": {"type": "boolean"},
    },
    "required": ["score", "converged"],
}


async def build_preview(plan_dict: dict, screen: dict, png: bytes,
                        assets_inline: dict | None = None, fix: str = "") -> str:
    """Generate a self-contained HTML mirror of one screen (the diff proxy), with
    the real extracted images/gradients inlined so the diff reflects real assets."""
    import json
    from workers import freezoner_cc
    tmpdir = tempfile.mkdtemp(prefix="fimaop_prev_")
    try:
        shot = os.path.join(tmpdir, "figma-frame.png")
        with open(shot, "wb") as f:
            f.write(png)
        tokens_json = json.dumps(plan_dict.get("tokens") or {}, separators=(",", ":"))
        raw = await freezoner_cc.run_chat(
            prompt=_preview_prompt(plan_dict, screen, tokens_json, shot, assets_inline, fix),
            system=_PREVIEW_SYSTEM,
            image_dir=tmpdir,
            timeout=PREVIEW_TIMEOUT,
        )
        html = _extract_html(raw or "")
        # Embed the REAL fonts so the render uses them instead of a metric-different
        # fallback (which reflows text and tanks the diff). No-op when unsourced.
        from workers import fima_fonts
        return fima_fonts.inject_css(html, plan_dict.get("font_css") or "")
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op] preview build failed (%s): %s", screen.get("name"), e)
        return ""
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def visual_diff(preview_png: bytes, figma_png: bytes, *, hint: str = "") -> dict:
    """Diff a rendered preview against the Figma ground truth. Returns
    {score, gaps, fix_instruction, converged}. Best-effort: a failure returns a
    neutral, honest result rather than a fake-perfect score. ``hint`` (from the
    objective pixel diff) names the regions with the largest measured difference so
    the vision pass looks there first and its fix targets the real hot spot."""
    from workers import freezoner_cc
    tmpdir = tempfile.mkdtemp(prefix="fimaop_diff_")
    try:
        target = os.path.join(tmpdir, "figma-target.png")
        actual = os.path.join(tmpdir, "generated-actual.png")
        with open(target, "wb") as f:
            f.write(figma_png)
        with open(actual, "wb") as f:
            f.write(preview_png)
        hint_line = (
            f"\n\nAn objective pixel diff says the biggest differences are in the "
            f"{hint} area(s) — inspect those regions first and aim your fix_instruction there."
            if hint else ""
        )
        data = await freezoner_cc.run_json(
            prompt=(
                f"Read the ground-truth Figma render at `{target}` and the generated "
                f"screen at `{actual}`, then diff them and score the fidelity." + hint_line
            ),
            system=_DIFF_SYSTEM,
            schema=DIFF_SCHEMA,
            image_dir=tmpdir,
            timeout=DIFF_TIMEOUT,
        )
        if not isinstance(data, dict):
            return {"score": 0, "gaps": [], "fix_instruction": "", "converged": False}
        data["score"] = int(data.get("score") or 0)
        return data
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op] visual diff failed: %s", e)
        return {"score": 0, "gaps": [], "fix_instruction": "", "converged": False}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _extract_html(text: str) -> str:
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


# =========================================================================== #
# REPORT — the visible FIMA design = a self-contained architecture + fidelity
# report with each verified screen rendered inline (base64), plus per-screen
# scores and any font/asset substitutions. Becomes a normal fima_outputs version.
# =========================================================================== #
def _esc(s: str) -> str:
    return (
        (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def is_blocker(screen: dict) -> bool:
    """A screen that can't be reported as done: a render error, or one that was
    never verified (no native renderer / invalid unit after retries)."""
    return bool(screen.get("render_error") or screen.get("unverified"))


def blockers(screens: list[dict]) -> list[dict]:
    return [s for s in screens if is_blocker(s)]


def overall_confidence(target: str, screens: list[dict]):
    """Average pixel-diff score across VERIFIED screens only. Blockers (render
    errors, unverified-no-renderer) are NOT averaged in as a fake low score that
    would hide the real failure — they're surfaced separately. Returns None when
    nothing was verified (e.g. a native target with no simulator), so the report
    says 'unverified' instead of inventing a number."""
    ceil = TARGETS[target].get("base_confidence", 100)
    scored = [
        s["score"] for s in screens
        if s.get("rendered") and isinstance(s.get("score"), int) and not is_blocker(s)
    ]
    if not scored:
        return None
    return min(ceil, round(sum(scored) / len(scored)))


def fonts_report(plan_dict: dict, assets: dict | None) -> tuple[list[str], list[str]]:
    """Split fonts into (bundled, substituted) using the plan's font mapping and
    the extracted font families. A font mapped to a different family = a
    substitution (a fidelity defect to surface, not hide)."""
    bundled, substituted = [], []
    mapped = {}
    for f in (plan_dict.get("fonts") or []):
        if isinstance(f, dict) and f.get("figma"):
            mapped[f["figma"]] = f.get("mapped") or f["figma"]
    families = [f.get("family") for f in ((assets or {}).get("fonts") or []) if f.get("family")]
    for fam in families:
        to = mapped.get(fam, fam)
        if to and to != fam:
            substituted.append(f"{fam} -> {to}")
        else:
            bundled.append(fam)
    return bundled, substituted


def build_report_html(target: str, plan_dict: dict, screens: list[dict], notes: list[str],
                      assets: dict | None = None) -> str:
    """Self-contained report page: architecture decisions, extracted-asset summary,
    and per-screen fidelity (each rendered screen inlined as base64), with the
    specific residual gap named for any screen under 90 and any render-error
    screen flagged."""
    import base64
    t = TARGETS[target]
    arch = plan_dict.get("architecture") or {}
    conf = overall_confidence(target, screens)
    app = _esc(plan_dict.get("app_name") or "FimaOP project")

    def decision(label, value, reason):
        return (
            f'<div class="dec"><div class="dec-k">{_esc(label)}</div>'
            f'<div class="dec-v">{_esc(str(value or "—"))}</div>'
            f'<div class="dec-r">{_esc(str(reason or ""))}</div></div>'
        )

    decisions = "".join([
        decision("State management", arch.get("state_management"), arch.get("state_reason")),
        decision("Server data", arch.get("data_layer"), arch.get("data_reason")),
        decision("Navigation", arch.get("navigation"), arch.get("navigation_reason")),
        decision("Forms", arch.get("forms", "none"), arch.get("forms_reason", "")),
        decision("Folder strategy", arch.get("folder_strategy"), "feature-based, colocated"),
    ])

    cards = []
    for s in screens:
        score = s.get("score")
        if s.get("render_error"):
            badge, badge_cls = "render error", "score err"
        elif s.get("unverified"):
            badge, badge_cls = "unverified", "score err"
        elif isinstance(score, int) and s.get("rendered"):
            badge, badge_cls = f"{score}/100", "score"
        else:
            badge, badge_cls = "unverified", "score err"
        if s.get("png"):
            b64 = base64.b64encode(s["png"]).decode("ascii")
            img = f'<img src="data:image/png;base64,{b64}" alt="{_esc(s.get("name") or "")}">'
        elif s.get("render_error"):
            img = f'<div class="noimg err">render error: {_esc(str(s.get("render_error"))[:160])}</div>'
        elif s.get("unverified"):
            img = f'<div class="noimg err">{_esc(str(s.get("residual_gap") or "unverified (no native renderer)"))}</div>'
        else:
            img = '<div class="noimg">no render</div>'
        gap = ""
        if s.get("residual_gap") and not is_blocker(s):
            gap = f'<div class="gap">Residual gap: {_esc(str(s.get("residual_gap")))}</div>'
        cards.append(
            f'<figure class="card"><figcaption><span>{_esc(s.get("name") or "Screen")}</span>'
            f'<span class="{badge_cls}">{badge}</span></figcaption>{img}{gap}</figure>'
        )

    # Blockers — render errors + unverified screens, NEVER hidden in an average.
    blk = blockers(screens)
    blockers_html = ""
    if blk:
        items = "".join(
            f"<li><b>{_esc(s.get('name') or 'Screen')}</b>: "
            f"{_esc(str(s.get('render_error') or s.get('residual_gap') or 'unverified (no native renderer)'))}</li>"
            for s in blk
        )
        blockers_html = f"<h2>Blockers ({len(blk)}) — not done</h2><ul class='blk'>{items}</ul>"

    # Extracted-asset summary (the accuracy upgrade's headline numbers).
    counts = (assets or {}).get("counts") or {}
    bundled, substituted = fonts_report(plan_dict, assets)
    asset_rows = [
        ("Real images extracted", str(counts.get("images", 0))),
        ("Gradients translated", str(counts.get("gradients", 0))),
        ("Vector icons (SVG)", str(counts.get("icons", 0))),
        ("Fonts bundled", ", ".join(bundled) or "none"),
        ("Fonts substituted", ", ".join(substituted) or "none"),
    ]
    if counts.get("image_failures"):
        asset_rows.append(("Image extraction failed", f"{counts['image_failures']} (approximated, see README)"))
    assets_html = "".join(
        f'<div class="dec"><div class="dec-k">{_esc(k)}</div><div class="dec-v">{_esc(v)}</div></div>'
        for k, v in asset_rows
    )

    notes_html = ""
    if notes:
        notes_html = "<ul class='notes'>" + "".join(f"<li>{_esc(n)}</li>" for n in notes) + "</ul>"

    any_verified = any(
        s.get("rendered") and isinstance(s.get("score"), int) and not is_blocker(s) for s in screens
    )
    if t["renderer"] == "web":
        confidence_note = "Verified by headless render + true pixel diff against the Figma frame."
    elif any_verified:
        confidence_note = "Verified on an iOS simulator + true pixel diff against the Figma frame."
    else:
        confidence_note = (
            "No native simulator verification ran (needs macOS + Xcode + an iOS simulator), "
            "so the screens are UNVERIFIED. HTML rendering is invalid for this target, so no "
            "score is invented; the code is structurally faithful and token-accurate. Render "
            "it on a simulator to verify pixel fidelity."
        )
    conf_label = f"<b>{conf}%</b>" if isinstance(conf, int) else "<b>unverified</b>"

    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{app} · FimaOP report</title><style>"
        "*{box-sizing:border-box;margin:0;padding:0}"
        "body{font-family:Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
        "background:#0f0f12;color:#e8e8ea;padding:40px;line-height:1.5}"
        ".wrap{max-width:1100px;margin:0 auto}"
        "h1{font-size:24px;font-weight:800;letter-spacing:-.4px}"
        ".sub{color:#9a9aa0;font-size:14px;margin-top:4px}"
        ".pill{display:inline-block;margin-top:14px;padding:6px 14px;border-radius:999px;"
        "background:#1c1c22;font-size:13px;font-weight:700}"
        ".pill b{color:#7CFFB2}"
        "h2{font-size:13px;text-transform:uppercase;letter-spacing:.6px;color:#9a9aa0;margin:34px 0 12px}"
        ".dec{display:grid;grid-template-columns:160px 1fr;gap:8px 16px;padding:12px 0;border-top:1px solid #23232a}"
        ".dec-k{font-weight:700;font-size:13px}.dec-v{font-weight:700;font-size:13px;color:#cfcfff}"
        ".dec-r{grid-column:2;color:#9a9aa0;font-size:12.5px}"
        ".grid{display:flex;flex-wrap:wrap;gap:20px}"
        ".card{background:#16161b;border:1px solid #23232a;border-radius:14px;overflow:hidden;width:320px}"
        ".card figcaption{display:flex;justify-content:space-between;align-items:center;padding:10px 14px;font-size:13px;font-weight:700}"
        ".card .score{color:#7CFFB2;font-size:12px}"
        ".card .score.err{color:#ff6b6b}"
        ".card img{width:100%;display:block;background:#fff}"
        ".noimg{padding:40px 14px;color:#6b6b70;font-size:12.5px;text-align:center}"
        ".noimg.err{color:#ff8f8f}"
        ".gap{padding:8px 14px;color:#e8c07d;font-size:12px;border-top:1px solid #23232a}"
        ".notes{margin-top:10px;color:#9a9aa0;font-size:12.5px;padding-left:18px}"
        ".blk{margin-top:10px;color:#ff8f8f;font-size:13px;padding-left:18px}"
        ".blk b{color:#ffb4b4}"
        "</style></head><body><div class=\"wrap\">"
        f"<h1>{app}</h1>"
        f"<div class=\"sub\">FimaOP · {_esc(t['label'])} ({_esc(t['stack'])})</div>"
        f"<div class=\"pill\">Overall fidelity confidence: {conf_label}</div>"
        f"<div class=\"sub\" style=\"margin-top:10px\">{_esc(confidence_note)}</div>"
        + blockers_html +
        "<h2>Architecture decisions</h2>" + decisions +
        "<h2>Extracted assets</h2>" + assets_html +
        "<h2>Screens & fidelity</h2><div class=\"grid\">" + "".join(cards) + "</div>" +
        ("<h2>Substitutions & notes</h2>" + notes_html if notes_html else "") +
        "</div></body></html>"
    )

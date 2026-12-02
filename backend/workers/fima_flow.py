"""
EluInstnt — FIMA flow generator (multi-screen Quick Generate)
==============================================================
Quick Generate, scaled up from one screen to the COMPLETE expected flow of an
app. Three stages:

  1. PLANNER  — APP + PLATFORM -> the full ordered set of screens a polished
                version of this app needs (entry -> core -> detail -> settings).
  2. BUILDER  — one call per screen, each returning ONLY the inner HTML for that
                screen, built against a single shared design system + frame so
                every screen is visually consistent. Screens build concurrently.
  3. ASSEMBLE — all screens are injected into ONE self-contained artboard: a
                gallery of phone frames (mobile) or stacked pages (web), with the
                shared CSS defined once and a standard status bar / bottom nav /
                navbar / footer owned by the frame (so they never drift).

The artboard is stored as a normal ``fima_outputs`` version via
``fima.save_version``, so it flows into the same screenshot -> critique -> fix ->
refine loop as every other FIMA design. The editable Design Knowledge (playbook)
is applied on top of the house style, exactly like single-screen generation.
"""

from __future__ import annotations

import asyncio
import html as _html
import logging
import re

from workers import fima
from workers import fima_playbook

log = logging.getLogger("eluinstnt.fima_flow")

# Concurrency for the per-screen builds. The CLI engine spawns a subprocess per
# call, so keep this modest; a mobile flow of ~10 screens still finishes in a
# few waves while staying responsive.
_MAX_CONCURRENCY = 3


def quick_platform(platform: str | None) -> str:
    return fima.quick_platform(platform)


# =========================================================================== #
# SHARED DESIGN SYSTEM — defined ONCE in the artboard.
# The per-screen builder is told to use only these classes/variables, and to
# NOT emit the status bar, bottom nav, navbar, or footer (the frame owns those).
# =========================================================================== #
SHARED_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
:root{
  --surface:#FFFFFF; --panel:#F4F4F6; --ink:#000000; --text:#111111;
  --muted:#9A9AA0; --gold:#FFB800; --line:#ECECEC;
  --radius:18px; --radius-sm:12px; --shadow:0 8px 24px rgba(0,0,0,.06);
  --font:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:#ECECEC;font-family:var(--font);color:var(--text);padding:48px 40px 64px;-webkit-font-smoothing:antialiased;}
.flow-head{max-width:1280px;margin:0 auto 32px;}
.flow-title{font-size:26px;font-weight:800;letter-spacing:-.5px;}
.flow-sub{color:#6b6b70;font-size:14px;margin-top:6px;}
.artboard{display:flex;flex-wrap:wrap;gap:44px;justify-content:center;align-items:flex-start;}
.frame{display:flex;flex-direction:column;gap:14px;align-items:center;}
.frame-label{font-size:13px;font-weight:700;color:#3a3a3f;letter-spacing:.2px;}

/* ---- mobile phone shell (frame-owned) ---- */
.phone{width:390px;height:844px;background:var(--surface);border-radius:40px;
  box-shadow:0 30px 70px rgba(0,0,0,.20);overflow:hidden;position:relative;display:flex;flex-direction:column;}
.statusbar{height:50px;display:flex;align-items:center;justify-content:space-between;
  padding:0 30px;font-size:14px;font-weight:600;flex-shrink:0;}
.statusbar .sig{display:flex;gap:6px;align-items:center;}
.screen{flex:1;overflow-y:auto;padding:6px 22px 116px;display:flex;flex-direction:column;gap:20px;}
.bottom-nav{position:absolute;left:18px;right:18px;bottom:18px;height:64px;background:var(--surface);
  border-radius:26px;box-shadow:0 12px 34px rgba(0,0,0,.14);display:flex;align-items:center;
  justify-content:space-around;padding:0 10px;}
.nav-item{display:flex;align-items:center;gap:7px;color:var(--muted);background:none;border:none;
  font-size:13px;font-weight:600;cursor:pointer;padding:9px 13px;border-radius:18px;}
.nav-item.active{background:var(--ink);color:#fff;}

/* ---- web page shell (frame-owned) ---- */
.page{width:1200px;background:var(--surface);border-radius:18px;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.12);}
.navbar{display:flex;align-items:center;justify-content:space-between;padding:22px 40px;border-bottom:1px solid var(--line);}
.navbar .brand{font-weight:800;font-size:18px;letter-spacing:-.3px;}
.navlinks{display:flex;gap:30px;font-size:14px;font-weight:500;align-items:center;}
.navlinks a{color:var(--text);text-decoration:none;}
.navlinks a.muted{color:var(--muted);}
.web-body{padding:40px;display:flex;flex-direction:column;gap:40px;}
.footer{padding:40px;background:var(--panel);display:flex;justify-content:space-between;gap:24px;
  color:var(--muted);font-size:13px;flex-wrap:wrap;}

/* ---- shared content components (use these in the inner HTML) ---- */
.topbar{display:flex;align-items:center;justify-content:space-between;padding:6px 0 2px;}
.back-btn{width:44px;height:44px;border-radius:50%;background:var(--ink);color:#fff;border:none;
  display:flex;align-items:center;justify-content:center;flex-shrink:0;cursor:pointer;}
.icon-btn{width:40px;height:40px;border-radius:50%;background:var(--panel);border:none;
  display:flex;align-items:center;justify-content:center;color:var(--text);cursor:pointer;}
.icon-row{display:flex;gap:10px;}
.h1{font-size:26px;font-weight:800;letter-spacing:-.4px;line-height:1.15;}
.h2{font-size:19px;font-weight:700;}
.h3{font-size:15px;font-weight:700;}
.sub,.muted{color:var(--muted);font-size:13px;}
.price{font-size:20px;font-weight:800;}
.cta{width:100%;height:56px;border-radius:30px;background:var(--ink);color:#fff;border:none;
  font-size:15px;font-weight:700;display:flex;align-items:center;justify-content:center;gap:8px;cursor:pointer;}
.cta.secondary{background:var(--panel);color:var(--text);}
.btn{height:44px;padding:0 22px;border-radius:24px;background:var(--ink);color:#fff;border:none;
  font-size:14px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;gap:8px;}
.btn.ghost{background:var(--panel);color:var(--text);}
.card{background:var(--surface);border-radius:var(--radius);box-shadow:var(--shadow);padding:18px;}
.panel{background:var(--panel);border-radius:var(--radius);padding:18px;}
.img{background:var(--panel);border-radius:var(--radius);display:flex;align-items:center;justify-content:center;color:#cfcfd6;width:100%;}
.img.hero{height:300px;}
.img.sq{aspect-ratio:1;}
.img.wide{height:200px;}
.search{display:flex;align-items:center;gap:10px;background:var(--panel);border-radius:16px;
  padding:14px 16px;color:var(--muted);font-size:14px;}
.stars{display:inline-flex;gap:2px;color:var(--gold);align-items:center;}
.stars .count{color:var(--muted);font-size:12px;margin-left:5px;font-weight:600;}
.stepper{display:inline-flex;align-items:center;gap:18px;background:var(--panel);border-radius:24px;
  padding:9px 16px;font-weight:700;font-size:15px;}
.stepper button{width:26px;height:26px;border-radius:50%;border:none;background:var(--surface);
  font-size:16px;cursor:pointer;line-height:1;}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;}
.grid.web{grid-template-columns:repeat(4,1fr);}
.grid.web3{grid-template-columns:repeat(3,1fr);}
.product{display:flex;flex-direction:column;gap:8px;position:relative;}
.product .name{font-weight:700;font-size:14px;}
.fav{position:absolute;top:10px;right:10px;width:34px;height:34px;border-radius:50%;background:var(--surface);
  box-shadow:var(--shadow);border:none;display:flex;align-items:center;justify-content:center;cursor:pointer;}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;}
.col{display:flex;flex-direction:column;gap:14px;}
.list-row{display:flex;align-items:center;gap:14px;padding:14px 0;border-bottom:1px solid var(--line);}
.list-row:last-child{border-bottom:none;}
.chip{padding:9px 16px;border-radius:20px;background:var(--panel);font-size:13px;font-weight:600;white-space:nowrap;cursor:pointer;}
.chip.active{background:var(--ink);color:#fff;}
.chips{display:flex;gap:8px;overflow-x:auto;padding-bottom:2px;}
.avatar{width:56px;height:56px;border-radius:50%;background:var(--panel);flex-shrink:0;}
.avatar.lg{width:88px;height:88px;}
.divider{height:1px;background:var(--line);}
.badge{display:inline-flex;align-items:center;justify-content:center;min-width:20px;height:20px;
  padding:0 6px;border-radius:10px;background:var(--ink);color:#fff;font-size:11px;font-weight:700;}
""".strip()


# A compact, builder-facing reference of the shared classes (pasted into the
# per-screen prompt). Mirrors SHARED_CSS without dumping the whole stylesheet.
CLASS_LIST = """
TOKENS (CSS vars): --surface #FFF, --panel #F4F4F6, --ink #000, --text #111,
  --muted #9A9AA0, --gold #FFB800 (stars only), --radius 18px, --shadow.

FRAME-OWNED (already on the page - DO NOT output these): the phone shell, the
  top status bar, the bottom nav (mobile), and the navbar + footer (web).

LAYOUT: .topbar (row with back-btn + icon-row), .row, .col, .grid (2-col),
  .grid.web / .grid.web3 (desktop), .chips + .chip/.chip.active, .divider.

TEXT: .h1 .h2 .h3, .sub/.muted (gray), .price (bold).

BUTTONS: .back-btn (44px black circle, white arrow), .icon-btn (circular gray),
  .cta (full-width black pill) and .cta.secondary, .btn / .btn.ghost.

SURFACES: .card (white + shadow), .panel (gray block), .img (gray rounded image
  placeholder) with .img.hero/.img.sq/.img.wide, .search (rounded gray field).

COMMERCE: .product (+ .product .name, .fav heart button), .stars (+ .stars .count),
  .stepper with - / + buttons, .badge, .avatar / .avatar.lg, .list-row.
""".strip()


# =========================================================================== #
# STAGE 1 — PLANNER
# =========================================================================== #
_PLANNER_SYSTEM = (
    "You are FIMA's flow planner. Given an app type and platform, output the "
    "COMPLETE set of screens a polished version of this app needs - the full "
    "expected flow, not one screen. Order them as a real user journey: entry "
    "then core then detail then settings. Include every screen a designer would "
    "expect for this app type. Infer sensibly, never ask. Use short names; each "
    "purpose is one line naming what is on that screen. Never use em dashes."
)

_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "screens": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "purpose": {"type": "string"},
                },
                "required": ["id", "name", "purpose"],
            },
        }
    },
    "required": ["screens"],
}


def _planner_prompt(item: str, platform: str) -> str:
    count = "6 to 10 screens" if platform == "mobile" else "4 to 6 pages"
    return (
        f"APP: {item}\nPLATFORM: {platform}\n\n"
        f"Return {count} as JSON shaped exactly like "
        '{"screens":[{"id":"dashboard","name":"Dashboard","purpose":"balance, '
        'quick actions, recent transactions"}]}.\n'
        "Order them as the real user flow (entry -> core -> detail -> settings). "
        "Short names. purpose = one line of what is on the screen."
    )


def _clamp_screens(screens: list, platform: str) -> list:
    """Keep the plan within the platform's range and well-formed."""
    clean = []
    seen = set()
    for s in screens or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        if not name:
            continue
        sid = str(s.get("id") or "").strip() or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if sid in seen:
            continue
        seen.add(sid)
        clean.append({"id": sid, "name": name, "purpose": str(s.get("purpose") or "").strip()})
    cap = 10 if platform == "mobile" else 6
    return clean[:cap]


async def plan_screens(engine: str, item: str, platform: str) -> list:
    """Stage 1: the full ordered screen set for this app. Returns [] on failure."""
    try:
        if engine == "claude_code":
            from workers import freezoner_cc
            if not freezoner_cc.is_available():
                return []
            data = await freezoner_cc.run_json(
                prompt=_planner_prompt(item, platform),
                system=_PLANNER_SYSTEM,
                schema=_PLAN_SCHEMA,
                timeout=fima.GEN_TIMEOUT,
            )
        else:
            from workers import claude_client
            if not await claude_client.has_api_key():
                return []
            data = await claude_client.generate_json(
                _planner_prompt(item, platform),
                system=_PLANNER_SYSTEM,
                schema=_PLAN_SCHEMA,
                model=fima.API_MODEL,
                max_tokens=2000,
                timeout=fima.GEN_TIMEOUT,
            )
        screens = (data or {}).get("screens") if isinstance(data, dict) else None
        return _clamp_screens(screens or [], platform)
    except Exception as e:  # noqa: BLE001 — planning failure handled by caller
        log.warning("[fima_flow] plan failed: %s", e)
        return []


# =========================================================================== #
# STAGE 2 — PER-SCREEN BUILDER
# =========================================================================== #
def _builder_system(playbook: str) -> str:
    return (
        "You are FIMA's design engine building ONE screen of a multi-screen flow "
        "in a fixed monochrome e-commerce house style (minimalist, premium, heavy "
        "whitespace; black CTAs, gold reserved for stars only).\n\n"
        "Return ONLY the inner HTML for this screen's content. NO <html>, <head>, "
        "<style>, <script>, and NO frame wrapper. It is injected into a shared "
        "artboard that already defines the design system AND the frame (phone "
        "shell + status bar + bottom nav for mobile; page + navbar + footer for "
        "web), so do NOT output any of those.\n\n"
        "Use ONLY the shared classes/variables listed below; reach for an inline "
        "style only for a one-off tweak. Use inline SVG (stroke) for every icon. "
        "Image slots are gray rounded blocks via the .img classes (no external "
        "images). Fill the screen with believable, specific content: real-looking "
        "names, amounts, dates, ratings. Keep it clean, aligned, and consistent "
        "with the sibling screens. Never use em dashes or en dashes.\n\n"
        "# SHARED CLASSES\n" + CLASS_LIST + "\n\n"
        "# DESIGN KNOWLEDGE (apply on top)\n" + playbook
    )


def _builder_prompt(item: str, platform: str, screen: dict, all_names: list[str]) -> str:
    if platform == "mobile":
        frame_note = (
            "Mobile screen: single focused column. Start with a .topbar (a "
            ".back-btn plus an .icon-row of .icon-btn) where it fits. Do NOT add a "
            "status bar or bottom nav - the frame supplies them. The content sits "
            "in a scrollable area, so it can run taller than the viewport."
        )
    else:
        frame_note = (
            "Web page body only: it is placed inside .web-body (between the shared "
            "navbar and footer, which you must NOT output). Use full-width "
            "sections, a hero where it fits, and .grid.web / .grid.web3 for "
            "product or content grids."
        )
    return (
        f"APP: {item}\nPLATFORM: {platform}\n"
        f"SCREEN: {screen['name']} - {screen.get('purpose') or ''}\n"
        f"FULL FLOW (stay consistent with these): {', '.join(all_names)}\n\n"
        f"{frame_note}\n\n"
        "Output realistic content for THIS screen only. Return ONLY the inner "
        "HTML, nothing else."
    )


_FENCE_RE = re.compile(r"^```[a-zA-Z]*\n?|\n?```$")


def _clean_inner(raw: str) -> str:
    """Strip fences and, if the model slipped a full document in, pull the body's
    inner HTML so it still drops cleanly into the frame."""
    t = (raw or "").strip()
    t = _FENCE_RE.sub("", t).strip()
    low = t.lower()
    if "<body" in low:
        start = low.find("<body")
        gt = t.find(">", start)
        end = low.rfind("</body>")
        if gt != -1 and end != -1:
            t = t[gt + 1:end].strip()
    elif low.startswith("<!doctype") or low.startswith("<html"):
        # No <body> tag but a document wrapper: drop <head> and the html tags.
        t = re.sub(r"(?is)<head\b.*?</head>", "", t)
        t = re.sub(r"(?is)</?html[^>]*>|<!doctype[^>]*>", "", t).strip()
    # Never let a stray stylesheet/script ride along into the shared artboard.
    t = re.sub(r"(?is)<style\b.*?</style>", "", t)
    t = re.sub(r"(?is)<script\b.*?</script>", "", t)
    return t.strip()


async def _build_screen(engine: str, item: str, platform: str, screen: dict,
                        all_names: list[str], system: str) -> dict:
    """Build one screen's inner HTML. Returns the screen dict with ``html`` set
    (or ``html=None`` on failure, so the rest of the flow still renders)."""
    prompt = _builder_prompt(item, platform, screen, all_names)
    try:
        if engine == "claude_code":
            from workers import freezoner_cc
            raw = await freezoner_cc.run_chat(prompt=prompt, system=system, timeout=fima.GEN_TIMEOUT)
        else:
            from workers import claude_client
            raw = await claude_client.generate(
                prompt, system=system, model=fima.API_MODEL,
                max_tokens=6000, timeout=fima.GEN_TIMEOUT,
            )
        inner = _clean_inner(raw or "")
        return {**screen, "html": inner or None}
    except Exception as e:  # noqa: BLE001 — one screen failing must not kill the flow
        log.warning("[fima_flow] screen %r failed: %s", screen.get("name"), e)
        return {**screen, "html": None}


async def _build_all(engine: str, item: str, platform: str, screens: list, system: str) -> list:
    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    all_names = [s["name"] for s in screens]

    async def one(s):
        async with sem:
            return await _build_screen(engine, item, platform, s, all_names, system)

    return await asyncio.gather(*[one(s) for s in screens])


# =========================================================================== #
# STAGE 3 — ASSEMBLE the shared artboard
# =========================================================================== #
_STATUSBAR = (
    '<div class="statusbar"><span>9:41</span><span class="sig">'
    '<svg width="18" height="12" viewBox="0 0 18 12" fill="none"><rect x="0" y="7" width="3" height="5" rx="1" fill="#111"/>'
    '<rect x="5" y="4" width="3" height="8" rx="1" fill="#111"/><rect x="10" y="1" width="3" height="11" rx="1" fill="#111"/>'
    '<rect x="15" y="1" width="3" height="11" rx="1" fill="#111" opacity=".3"/></svg>'
    '<svg width="22" height="12" viewBox="0 0 24 13" fill="none"><rect x="1" y="1" width="20" height="11" rx="3" stroke="#111" stroke-opacity=".4"/>'
    '<rect x="3" y="3" width="14" height="7" rx="1.5" fill="#111"/><rect x="22" y="4.5" width="2" height="4" rx="1" fill="#111" fill-opacity=".4"/></svg>'
    '</span></div>'
)

# Bottom-nav tabs and the keyword that marks one active for a given screen.
_NAV_TABS = [
    ("Home", ['<path d="M3 10.5 12 3l9 7.5"/>', '<path d="M5 9.5V21h14V9.5"/>'], ("home", "dashboard", "discover", "shop", "feed", "explore")),
    ("Cart", ['<circle cx="9" cy="20" r="1.4"/>', '<circle cx="18" cy="20" r="1.4"/>', '<path d="M2 3h3l2.4 12h11l1.8-9H6"/>'], ("cart", "bag", "basket", "checkout", "order")),
    ("Bell", ['<path d="M6 9a6 6 0 1 1 12 0c0 5 2 6 2 6H4s2-1 2-6Z"/>', '<path d="M10 20a2 2 0 0 0 4 0"/>'], ("bell", "notif", "alert", "activity", "inbox")),
    ("You", ['<circle cx="12" cy="8" r="4"/>', '<path d="M4 21a8 8 0 0 1 16 0"/>'], ("profile", "you", "account", "settings", "wallet")),
]


def _bottom_nav(screen: dict) -> str:
    key = (screen.get("id", "") + " " + screen.get("name", "")).lower()
    active_idx = 0
    for i, (_, _, keys) in enumerate(_NAV_TABS):
        if any(k in key for k in keys):
            active_idx = i
            break
    items = []
    for i, (label, paths, _) in enumerate(_NAV_TABS):
        icon = (
            f'<svg width="20" height="20" viewBox="0 0 24 24" fill="none" '
            f'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
            f'stroke-linejoin="round">{"".join(paths)}</svg>'
        )
        if i == active_idx:
            items.append(f'<button class="nav-item active">{icon}<span>{label}</span></button>')
        else:
            items.append(f'<button class="nav-item">{icon}</button>')
    return '<div class="bottom-nav">' + "".join(items) + "</div>"


def _navbar(item: str) -> str:
    brand = _html.escape(item.strip().title() or "Studio")
    return (
        '<div class="navbar"><div class="brand">' + brand + '</div>'
        '<div class="navlinks"><a href="#">Shop</a><a href="#" class="muted">New</a>'
        '<a href="#" class="muted">About</a><a href="#" class="muted">Contact</a></div>'
        '<div class="icon-row"><button class="icon-btn">'
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4-4"/></svg>'
        '</button><button class="icon-btn">'
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="20" r="1.4"/><circle cx="18" cy="20" r="1.4"/><path d="M2 3h3l2.4 12h11l1.8-9H6"/></svg>'
        '</button></div></div>'
    )


def _footer(item: str) -> str:
    brand = _html.escape(item.strip().title() or "Studio")
    return (
        '<div class="footer"><div>&copy; 2026 ' + brand + '. All rights reserved.</div>'
        '<div>Shop &middot; Support &middot; Privacy &middot; Terms</div></div>'
    )


def assemble_artboard(item: str, platform: str, screens: list) -> str:
    """Stitch every built screen into ONE self-contained artboard document."""
    frames = []
    for s in screens:
        label = _html.escape(s.get("name") or "Screen")
        inner = s.get("html") or '<div class="panel">Screen unavailable</div>'
        if platform == "mobile":
            body = (
                '<div class="phone">' + _STATUSBAR
                + '<div class="screen">' + inner + '</div>'
                + _bottom_nav(s) + '</div>'
            )
        else:
            body = (
                '<div class="page">' + _navbar(item)
                + '<div class="web-body">' + inner + '</div>'
                + _footer(item) + '</div>'
            )
        frames.append(
            '<figure class="frame"><figcaption class="frame-label">'
            + label + '</figcaption>' + body + '</figure>'
        )

    title = _html.escape(item.strip().title() or "App")
    kind = "Mobile flow" if platform == "mobile" else "Web flow"
    sub = f"{len(screens)} screen{'s' if len(screens) != 1 else ''} - FIMA house style"
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{title} - {kind}</title><style>{SHARED_CSS}</style></head><body>"
        f'<div class="flow-head"><div class="flow-title">{title}</div>'
        f'<div class="flow-sub">{kind} &middot; {sub}</div></div>'
        '<div class="artboard">' + "".join(frames) + "</div>"
        "</body></html>"
    )


# =========================================================================== #
# ORCHESTRATOR
# =========================================================================== #
async def generate_flow(run_id: int, item: str, platform: str, log_step=None) -> dict:
    """Plan -> build every screen -> assemble -> store as a new version.

    ``log_step(kind, content)`` is an optional async callback used to stream
    progress into the chat thread. Returns the same ``{ok, output, engine,
    model}`` contract as ``fima.generate`` so the agent loop continues straight
    into its screenshot/critique/fix passes.
    """
    item = (item or "").strip() or "app"
    platform = quick_platform(platform)
    engine = await fima._engine()  # noqa: SLF001 — shared engine setting

    async def _emit(kind: str, content: str) -> None:
        if log_step:
            try:
                await log_step(kind, content)
            except Exception:  # noqa: BLE001 — progress is best-effort
                pass

    await _emit("plan", "Planning the full screen flow.")
    screens = await plan_screens(engine, item, platform)
    if not screens:
        return {
            "ok": False,
            "error": "Couldn't plan the flow (check the FIMA engine: the `claude` "
            "CLI must be installed, or set an Anthropic API key).",
        }
    await _emit("plan", "Flow: " + " -> ".join(s["name"] for s in screens))

    system = _builder_system(await fima_playbook.get_playbook())
    await _emit("edit", f"Designing {len(screens)} screens in the house style.")
    built = await _build_all(engine, item, platform, screens, system)

    usable = [b for b in built if b.get("html")]
    if not usable:
        return {"ok": False, "error": "Screen generation returned nothing usable."}
    missing = len(built) - len(usable)
    if missing:
        await _emit("edit", f"{missing} screen(s) didn't build; assembling the rest.")

    model = "claude-code/opus" if engine == "claude_code" else fima.API_MODEL
    html = assemble_artboard(item, platform, built)
    row = await fima.save_version(
        run_id, html, engine=engine, model=model,
        plan={"item": item, "platform": platform, "screens": screens},
    )
    return {"ok": True, "output": row, "engine": engine, "model": model}

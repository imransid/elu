"""
EluInstnt — FimaOP FAITHFUL MODE (deterministic, no LLM)
=========================================================
A SEPARATE FimaOP path that transcribes a Figma frame DIRECTLY into absolute-
positioned code. No model interpretation, no screenshot-diff loop — it copies the
node tree's exact geometry and styles 1:1. The result is pixel-faithful,
throwaway-quality, NON-responsive code, best for reference / handoff.

Pipeline (the orchestration lives in fima_agent._fimaop_faithful):
  1. full node tree (REST)  ->  2. download real assets  ->
  3. transpile every node to an absolutely-positioned element  ->
  4. emit one component per frame + assets + a literal tokens file.

This module is the pure transpiler: given the node tree + an asset index, it emits
the files. It is deterministic Python (no `claude`, no Playwright), so it actually
runs anywhere; the only network it relies on (tree + asset download) already
happened in fima_figma.
"""

from __future__ import annotations

import html as _html
import logging
import math
import re

log = logging.getLogger("eluinstnt.fima_faithful")

# Targets this transpiler emits. (Web react/html + React Native, per the spec.)
FAITHFUL_TARGETS = {"react", "html", "react_native"}

MAX_ELEMENTS = 1500   # safety cap per screen so a pathological frame can't explode
_GRADIENTS = ("GRADIENT_LINEAR", "GRADIENT_RADIAL", "GRADIENT_ANGULAR", "GRADIENT_DIAMOND")
_CONTAINER_TYPES = ("FRAME", "GROUP", "COMPONENT", "INSTANCE", "SECTION", "COMPONENT_SET")
_VECTOR_TYPES = ("VECTOR", "LINE", "REGULAR_POLYGON", "STAR", "BOOLEAN_OPERATION", "ELLIPSE")


# --------------------------------------------------------------------------- #
# Color / paint / effect helpers (literal value copy, no "closest")
# --------------------------------------------------------------------------- #
def _color(c: dict | None, opacity: float = 1.0) -> str | None:
    if not c:
        return None
    a = float(c.get("a", 1)) * float(opacity)
    return (f"rgba({int(round(c.get('r', 0) * 255))},{int(round(c.get('g', 0) * 255))},"
            f"{int(round(c.get('b', 0) * 255))},{round(a, 3)})")


def _gradient(paint: dict) -> dict:
    stops = [
        {"color": _color(s.get("color") or {}), "pos": round(float(s.get("position", 0) or 0), 4)}
        for s in (paint.get("gradientStops") or [])
    ]
    angle = 180
    handles = paint.get("gradientHandlePositions") or []
    if len(handles) >= 2:
        dx = (handles[1].get("x", 0) or 0) - (handles[0].get("x", 0) or 0)
        dy = (handles[1].get("y", 0) or 0) - (handles[0].get("y", 0) or 0)
        angle = round((math.degrees(math.atan2(dy, dx)) + 90) % 360)
    return {"stops": stops, "angle": angle, "radial": paint.get("type") == "GRADIENT_RADIAL"}


def _gradient_css(g: dict) -> str:
    body = ", ".join(f"{s['color']} {round(s['pos'] * 100)}%" for s in g["stops"]) or "transparent, transparent"
    return f"radial-gradient(circle, {body})" if g["radial"] else f"linear-gradient({g['angle']}deg, {body})"


def _first_fill(node: dict, asset_index: dict) -> dict | None:
    """The node's dominant fill as a normalized descriptor:
    {type: solid|gradient|image, ...}. Honors visibility; copies values exactly."""
    for f in node.get("fills") or []:
        if not isinstance(f, dict) or f.get("visible") is False:
            continue
        t = f.get("type")
        if t == "SOLID":
            return {"type": "solid", "color": _color(f.get("color"), f.get("opacity", 1))}
        if t in _GRADIENTS:
            return {"type": "gradient", "grad": _gradient(f)}
        if t == "IMAGE":
            rel = (asset_index.get("images") or {}).get(f.get("imageRef"))
            if rel:
                mode = (f.get("scaleMode") or "FILL").upper()
                fit = {"FILL": "cover", "FIT": "contain", "STRETCH": "fill", "TILE": "cover"}.get(mode, "cover")
                return {"type": "image", "src": rel, "fit": fit}
        break  # only the top visible fill matters for a faithful copy
    return None


def _radius(node: dict):
    rr = node.get("rectangleCornerRadii")
    if isinstance(rr, list) and len(rr) == 4:
        return [float(x) for x in rr]
    cr = node.get("cornerRadius")
    return float(cr) if isinstance(cr, (int, float)) and cr else None


def _shadows(node: dict) -> list[dict]:
    out = []
    for e in node.get("effects") or []:
        if not isinstance(e, dict) or e.get("visible") is False:
            continue
        if e.get("type") in ("DROP_SHADOW", "INNER_SHADOW"):
            o = e.get("offset") or {}
            out.append({
                "inset": e["type"] == "INNER_SHADOW",
                "x": float(o.get("x", 0)), "y": float(o.get("y", 0)),
                "blur": float(e.get("radius", 0)), "spread": float(e.get("spread", 0)),
                "color": _color(e.get("color")) or "rgba(0,0,0,0.2)",
            })
    return out


def _text_style(node: dict) -> dict:
    s = node.get("style") or {}
    fill = None
    for f in node.get("fills") or []:
        if f.get("type") == "SOLID":
            fill = _color(f.get("color"), f.get("opacity", 1))
            break
        if f.get("type") in _GRADIENTS:
            stops = f.get("gradientStops") or []
            fill = _color((stops[0] or {}).get("color")) if stops else None
            break
    size = float(s.get("fontSize", 16))
    # Line height: gate on lineHeightUnit — REST returns lineHeightPx even for % and
    # Auto, so trusting it blindly hardcodes a px value and kills % line heights.
    unit = s.get("lineHeightUnit")
    lh_css, lh_px = None, None
    if unit == "PIXELS" and s.get("lineHeightPx"):
        lh_px = float(s["lineHeightPx"]); lh_css = f"{lh_px}px"
    elif unit == "FONT_SIZE_%" and s.get("lineHeightPercentFontSize"):
        ratio = float(s["lineHeightPercentFontSize"]) / 100.0
        lh_px = round(size * ratio, 2); lh_css = str(round(ratio, 3))
    elif unit == "INTRINSIC_%":
        lh_css = "normal"
    elif s.get("lineHeightPx"):  # older files with no unit — px as before
        lh_px = float(s["lineHeightPx"]); lh_css = f"{lh_px}px"
    case = s.get("textCase") or "ORIGINAL"
    return {
        "color": fill or "rgba(0,0,0,1)",
        "fontFamily": s.get("fontFamily") or "system-ui",
        "fontSize": size,
        "fontWeight": int(s.get("fontWeight", 400)),
        # letterSpacing is ALREADY px from REST even if the designer typed a % — keep px.
        "letterSpacing": float(s["letterSpacing"]) if s.get("letterSpacing") else None,
        "textAlign": (s.get("textAlignHorizontal") or "LEFT").lower(),
        "lineHeight": lh_px,       # numeric px (React Native), or None
        "lineHeightCss": lh_css,   # exact web value ("24px" | "1.5" | "normal"), or None
        # Previously dropped — the "exact font" gap:
        "textAlignV": {"TOP": "flex-start", "CENTER": "center", "BOTTOM": "flex-end"}.get(
            s.get("textAlignVertical") or "TOP", "flex-start"),
        "textTransform": {"UPPER": "uppercase", "LOWER": "lowercase", "TITLE": "capitalize"}.get(case),
        "fontVariant": "small-caps" if case in ("SMALL_CAPS", "SMALL_CAPS_FORCED") else None,
        "textDecoration": {"UNDERLINE": "underline", "STRIKETHROUGH": "line-through"}.get(
            s.get("textDecoration") or ""),
        "italic": bool(s.get("italic")),
    }


# --------------------------------------------------------------------------- #
# Tree -> element list (flat, each positioned relative to the frame origin)
# --------------------------------------------------------------------------- #
def find_screen_frames(nodes_json: dict, target_node_id: str) -> list[tuple]:
    """Return [(name, frame_node)] — the direct child screen frames of the target,
    or [(name, target_doc)] when the target is itself a single screen."""
    docs = []
    for v in ((nodes_json or {}).get("nodes") or {}).values():
        doc = v.get("document") if isinstance(v, dict) else None
        if doc:
            docs.append(doc)
    if not docs:
        return []
    out = []
    for doc in docs:
        kids = [c for c in (doc.get("children") or [])
                if c.get("type") in _CONTAINER_TYPES and (c.get("absoluteBoundingBox") or {}).get("height", 0) >= 400]
        if kids:
            out.extend((k.get("name") or "Screen", k) for k in kids)
        else:
            out.append((doc.get("name") or "Screen", doc))
    return out


def _iter(node):
    stack = [node]
    while stack:
        n = stack.pop(0)
        if isinstance(n, dict):
            yield n
            for c in (n.get("children") or []):
                stack.append(c)


def _elements(frame: dict, asset_index: dict) -> list[dict]:
    """Flatten the frame's subtree into absolutely-positioned elements (pre-order =
    correct z-order: ancestors paint under descendants)."""
    fb = frame.get("absoluteBoundingBox") or {}
    ox, oy = float(fb.get("x", 0)), float(fb.get("y", 0))
    els: list[dict] = []
    for node in _iter(frame):
        if node is frame or node.get("visible") is False:
            continue
        bb = node.get("absoluteBoundingBox")
        if not bb:
            continue
        x, y = round(float(bb.get("x", 0)) - ox, 2), round(float(bb.get("y", 0)) - oy, 2)
        w, h = round(float(bb.get("width", 0)), 2), round(float(bb.get("height", 0)), 2)
        if w <= 0 or h <= 0:
            continue
        ntype = node.get("type")
        el = {"x": x, "y": y, "w": w, "h": h,
              "opacity": node.get("opacity", 1) if node.get("opacity", 1) < 1 else None,
              "radius": _radius(node), "shadows": _shadows(node),
              "clip": bool(node.get("clipsContent"))}
        # stroke -> border
        strokes = node.get("strokes") or []
        sw = node.get("strokeWeight", 0) or 0
        if strokes and sw and strokes[0].get("visible") is not False:
            # strokeAlign matters for pixel registration: a CSS border grows the box
            # inward (border-box), which only matches Figma's INSIDE alignment.
            el["border"] = {"w": float(sw), "color": _color(strokes[0].get("color")),
                            "align": (node.get("strokeAlign") or "INSIDE")}

        if ntype == "TEXT":
            el["kind"] = "text"
            el["text"] = node.get("characters", "") or ""
            el["ts"] = _text_style(node)
        else:
            fill = _first_fill(node, asset_index)
            svg = (asset_index.get("icons") or {}).get(node.get("id"))
            if fill and fill["type"] == "image":
                el.update(kind="image", src=fill["src"], fit=fill.get("fit", "cover"))
            elif svg and ntype in _VECTOR_TYPES:
                el.update(kind="svg", svg_path=svg.get("path"), svg=svg.get("svg"))
            elif fill and fill["type"] == "solid":
                el.update(kind="box", bg=fill["color"])
            elif fill and fill["type"] == "gradient":
                el.update(kind="box", grad=fill["grad"])
            else:
                # No paint (e.g. a plain group) but may have border/shadow/clip.
                if not (el.get("border") or el["shadows"] or el["radius"]):
                    continue
                el["kind"] = "box"
        els.append(el)
        if len(els) >= MAX_ELEMENTS:
            log.info("[fima_faithful] element cap (%d) hit for frame %s", MAX_ELEMENTS, frame.get("name"))
            break
    return els


# --------------------------------------------------------------------------- #
# Serializers
# --------------------------------------------------------------------------- #
def _radius_css(r) -> str | None:
    if r is None:
        return None
    if isinstance(r, list):
        return " ".join(f"{v}px" for v in r)
    return f"{r}px"


def _shadow_css(shadows: list[dict]) -> str | None:
    if not shadows:
        return None
    return ", ".join(
        ("inset " if s["inset"] else "") + f"{s['x']}px {s['y']}px {s['blur']}px {s['spread']}px {s['color']}"
        for s in shadows
    )


def _common_box_css(el: dict) -> list[str]:
    css = [f"left:{el['x']}px", f"top:{el['y']}px", f"width:{el['w']}px", f"height:{el['h']}px", "position:absolute"]
    if el.get("opacity") is not None:
        css.append(f"opacity:{el['opacity']}")
    rad = _radius_css(el.get("radius"))
    if rad:
        css.append(f"border-radius:{rad}")
    sh = _shadow_css(el.get("shadows"))
    if sh:
        css.append(f"box-shadow:{sh}")
    b = el.get("border")
    if b and b.get("color"):
        w, col, align = b["w"], b["color"], str(b.get("align") or "INSIDE").upper()
        if align == "OUTSIDE":
            # Outline draws OUTSIDE the box without consuming layout space, matching
            # an OUTSIDE Figma stroke (a CSS border would eat into the geometry).
            css.append(f"outline:{w}px solid {col}")
            css.append("outline-offset:0")
        elif align == "CENTER":
            # Straddles the edge: center the outline on the border line.
            css.append(f"outline:{w}px solid {col}")
            css.append(f"outline-offset:-{w / 2}px")
        else:  # INSIDE — box-sizing:border-box models this exactly
            css.append(f"border:{w}px solid {col}")
    if el.get("clip"):
        css.append("overflow:hidden")
    return css


def _el_html(el: dict) -> str:
    css = _common_box_css(el)
    if el["kind"] == "image":
        css.append(f"object-fit:{el.get('fit', 'cover')}")
        return f'<img src="{el["src"]}" style="{";".join(css)}" />'
    if el["kind"] == "svg" and el.get("svg_path"):
        css.append("object-fit:contain")
        return f'<img src="{el["svg_path"]}" style="{";".join(css)}" />'
    if el["kind"] == "text":
        ts = el["ts"]
        css += [f"color:{ts['color']}", f"font-family:'{ts['fontFamily']}',system-ui,sans-serif",
                f"font-size:{ts['fontSize']}px", f"font-weight:{ts['fontWeight']}",
                f"text-align:{ts['textAlign']}", "white-space:pre-wrap", "display:flex",
                "flex-direction:column", f"justify-content:{ts.get('textAlignV', 'flex-start')}"]
        if ts.get("lineHeightCss"):
            css.append(f"line-height:{ts['lineHeightCss']}")
        if ts["letterSpacing"]:
            css.append(f"letter-spacing:{ts['letterSpacing']}px")
        if ts.get("textTransform"):
            css.append(f"text-transform:{ts['textTransform']}")
        if ts.get("fontVariant"):
            css.append(f"font-variant-caps:{ts['fontVariant']}")
        if ts.get("textDecoration"):
            css.append(f"text-decoration:{ts['textDecoration']}")
        if ts.get("italic"):
            css.append("font-style:italic")
        return f'<div style="{";".join(css)}">{_html.escape(el["text"])}</div>'
    if el.get("grad"):
        css.append(f"background:{_gradient_css(el['grad'])}")
    elif el.get("bg"):
        css.append(f"background:{el['bg']}")
    return f'<div style="{";".join(css)}"></div>'


def _frame_html(name: str, frame: dict, els: list[dict]) -> str:
    fb = frame.get("absoluteBoundingBox") or {}
    w, h = round(float(fb.get("width", 0))), round(float(fb.get("height", 0)))
    body = "".join(_el_html(e) for e in els)
    return (f'<section style="position:relative;width:{w}px;height:{h}px;overflow:hidden;'
            f'background:#fff;flex:0 0 auto">{body}</section>')


def to_html_gallery(screens: list[tuple], asset_index: dict, font_css: str = "") -> str:
    """A single self-contained HTML doc: each screen as a fixed-size canvas. Used
    BOTH as a downloadable index.html and as the FIMA in-app preview. ``font_css``
    is an optional @font-face block so text renders in the REAL Figma fonts."""
    frames_html = []
    for name, frame in screens:
        els = _elements(frame, asset_index)
        frames_html.append(
            f'<figure style="margin:0"><figcaption style="font:600 13px system-ui;'
            f'color:#555;padding:6px 2px">{_html.escape(name)}</figcaption>'
            f'{_frame_html(name, frame, els)}</figure>'
        )
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Faithful Figma transcription</title>"
        "<style>*{margin:0;padding:0;box-sizing:border-box}"
        "body{background:#ececf0;padding:32px;display:flex;flex-wrap:wrap;gap:40px;align-items:flex-start}"
        f"img{{display:block}}{font_css}</style></head><body>" + "".join(frames_html) + "</body></html>"
    )


def screen_doc(name: str, frame: dict, asset_index: dict, font_css: str = "") -> str:
    """A standalone HTML document for ONE screen at its exact frame size — used to
    render + pixel-diff a single transcribed screen against its Figma frame (faithful
    self-verify). Same reset + optional real-font block as the gallery; the body is
    padding-free so the frame fills the page for a fair diff."""
    els = _elements(frame, asset_index)
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        "<style>*{margin:0;padding:0;box-sizing:border-box}body{background:#fff}"
        f"img{{display:block}}{font_css}</style></head><body>"
        + _frame_html(name, frame, els) + "</body></html>"
    )


# --------------------------------------------------------------------------- #
# EXACT design spec — the auto-layout padding/gap/alignment the absolute reference
# can't carry, so the responsive build uses exact numbers instead of eyeballing.
# Deterministic; covers EVERY container + text node on a screen (no element cap).
# --------------------------------------------------------------------------- #
def _auto_layout(node: dict) -> dict | None:
    """Exact CSS flexbox for a Figma auto-layout container, or None when the node is
    not auto-layout (NONE/GRID/absent -> the absolute path stays in charge)."""
    mode = node.get("layoutMode")
    if mode not in ("HORIZONTAL", "VERTICAL"):
        return None  # NONE / GRID / absent -> not flexbox
    css: dict = {"display": "flex",
                 "flex-direction": "row" if mode == "HORIZONTAL" else "column",
                 "box-sizing": "border-box"}
    pt = float(node.get("paddingTop", 0) or 0); pr = float(node.get("paddingRight", 0) or 0)
    pb = float(node.get("paddingBottom", 0) or 0); pl = float(node.get("paddingLeft", 0) or 0)
    if any((pt, pr, pb, pl)):
        css["padding"] = f"{pt}px {pr}px {pb}px {pl}px"
    prim = node.get("primaryAxisAlignItems") or "MIN"
    css["justify-content"] = {"MIN": "flex-start", "CENTER": "center", "MAX": "flex-end",
                              "SPACE_BETWEEN": "space-between"}.get(prim, "flex-start")
    css["align-items"] = {"MIN": "flex-start", "CENTER": "center", "MAX": "flex-end",
                          "BASELINE": "baseline"}.get(node.get("counterAxisAlignItems") or "MIN", "flex-start")
    wrap = node.get("layoutWrap") == "WRAP"
    if wrap:
        css["flex-wrap"] = "wrap"
    item = node.get("itemSpacing", 0) or 0
    # GOTCHA: SPACE_BETWEEN ignores itemSpacing; a negative gap has no CSS equivalent.
    if prim != "SPACE_BETWEEN" and item and item > 0:
        if wrap:
            cross = node.get("counterAxisSpacing")
            cross = float(cross) if cross is not None else float(item)
            css["gap"] = (f"{cross}px {float(item)}px" if mode == "HORIZONTAL"
                          else f"{float(item)}px {cross}px")  # row-gap column-gap
        else:
            css["gap"] = f"{float(item)}px"
    return css


def _child_layout(node: dict) -> dict:
    """Per-child sizing for a flex child: absolute exemption, fill/hug, grow/stretch."""
    if node.get("layoutPositioning") == "ABSOLUTE":
        return {"absolute": True}  # exempt from flex flow — stays position:absolute
    out: dict = {}
    if node.get("layoutGrow") == 1:
        out["flex"] = "1 0 0"
    if node.get("layoutAlign") == "STRETCH":
        out["align-self"] = "stretch"
    sh, sv = node.get("layoutSizingHorizontal"), node.get("layoutSizingVertical")
    if sh == "FILL":
        out["width"] = "100%"
    elif sh == "HUG":
        out["width"] = "fit-content"
    if sv == "FILL":
        out["height"] = "100%"
    elif sv == "HUG":
        out["height"] = "fit-content"
    return out


def design_spec(name: str, frame: dict, asset_index: dict | None = None) -> dict:
    """Machine-readable EXACT spec for a screen: every auto-layout container's flex CSS
    (padding/gap/justify/align) and every text node's full type metrics. Complete — no
    element cap — so the build can match EVERY element, not a sample. json-serialisable."""
    fb = frame.get("absoluteBoundingBox") or {}
    ox, oy = float(fb.get("x", 0)), float(fb.get("y", 0))

    def _box(n):
        b = n.get("absoluteBoundingBox") or {}
        if not b:
            return None
        return {"x": round(float(b.get("x", 0)) - ox, 2), "y": round(float(b.get("y", 0)) - oy, 2),
                "w": round(float(b.get("width", 0)), 2), "h": round(float(b.get("height", 0)), 2)}

    containers, texts = [], []
    for node in _iter(frame):
        if not isinstance(node, dict) or node.get("visible") is False:
            continue
        al = _auto_layout(node)
        if al is not None:
            kids = [{"name": c.get("name") or "", "sizing": cl}
                    for c in (node.get("children") or []) if (cl := _child_layout(c))]
            containers.append({"id": node.get("id"), "name": node.get("name") or "",
                               "box": _box(node), "flex": al, "children": kids})
        if node.get("type") == "TEXT":
            ts = {k: v for k, v in _text_style(node).items() if v is not None}
            texts.append({"id": node.get("id"), "name": node.get("name") or "",
                          "text": (node.get("characters") or "")[:80], "box": _box(node), "type": ts})
    return {"screen": name,
            "size": {"w": round(float(fb.get("width", 0)), 2), "h": round(float(fb.get("height", 0)), 2)},
            "containers": containers, "text": texts}


def _slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", " ", name or "Screen").title().replace(" ", "")
    return (s or "Screen") if not s[:1].isdigit() else "S" + s


def _react_screen(name: str, frame: dict, els: list[dict]) -> str:
    """A throwaway, pixel-faithful React component (absolute layout). Uses an html
    string under the hood for an exact 1:1 copy — honest 'reference' quality."""
    fb = frame.get("absoluteBoundingBox") or {}
    w, h = round(float(fb.get("width", 0))), round(float(fb.get("height", 0)))
    inner = ("".join(_el_html(e) for e in els)
             .replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${").replace("</", "<\\/"))
    comp = _slug(name)
    return (
        f"// Faithful (exact) transcription of the Figma frame '{name}'.\n"
        "// Pixel-accurate, absolute layout, NOT responsive. Reference/handoff only.\n"
        f"export default function {comp}() {{\n"
        f"  return (\n"
        f"    <div style={{{{ position: 'relative', width: {w}, height: {h}, overflow: 'hidden', background: '#fff' }}}}\n"
        f"      dangerouslySetInnerHTML={{{{ __html: `{inner}` }}}} />\n"
        f"  );\n}}\n"
    )


def _rn_style_obj(el: dict) -> str:
    parts = [f"position:'absolute'", f"left:{el['x']}", f"top:{el['y']}", f"width:{el['w']}", f"height:{el['h']}"]
    if el.get("opacity") is not None:
        parts.append(f"opacity:{el['opacity']}")
    r = el.get("radius")
    if isinstance(r, (int, float)):
        parts.append(f"borderRadius:{r}")
    elif isinstance(r, list):
        parts += [f"borderTopLeftRadius:{r[0]}", f"borderTopRightRadius:{r[1]}",
                  f"borderBottomRightRadius:{r[2]}", f"borderBottomLeftRadius:{r[3]}"]
    b = el.get("border")
    if b and b.get("color"):
        parts += [f"borderWidth:{b['w']}", f"borderColor:'{b['color']}'"]
    sh = (el.get("shadows") or [None])[0]
    if sh:
        parts += [f"shadowColor:'{sh['color']}'", f"shadowOffset:{{width:{sh['x']},height:{sh['y']}}}",
                  "shadowOpacity:1", f"shadowRadius:{sh['blur']}", f"elevation:{int(sh['blur'])}"]
    if el["kind"] == "box" and el.get("bg"):
        parts.append(f"backgroundColor:'{el['bg']}'")
    return "{" + ", ".join(parts) + "}"


def _rn_screen(name: str, frame: dict, els: list[dict]) -> str:
    fb = frame.get("absoluteBoundingBox") or {}
    w, h = round(float(fb.get("width", 0))), round(float(fb.get("height", 0)))
    comp = _slug(name)
    lines, needs_lg, needs_svg = [], False, False
    for el in els:
        st = _rn_style_obj(el)
        if el["kind"] == "text":
            ts = el["ts"]
            tparts = [f"color:'{ts['color']}'", f"fontSize:{ts['fontSize']}", f"fontWeight:'{ts['fontWeight']}'",
                      f"textAlign:'{ts['textAlign']}'"]
            if ts["lineHeight"]:
                tparts.append(f"lineHeight:{ts['lineHeight']}")
            if ts["letterSpacing"]:
                tparts.append(f"letterSpacing:{ts['letterSpacing']}")
            if ts.get("textTransform"):
                tparts.append(f"textTransform:'{ts['textTransform']}'")
            if ts.get("italic"):
                tparts.append("fontStyle:'italic'")
            if ts.get("textDecoration"):
                tparts.append(f"textDecorationLine:'{ts['textDecoration']}'")
            body = _js_str(el["text"])
            lines.append(f"      <Text style={{[{st}, {{{', '.join(tparts)}}}]}}>{{{body}}}</Text>")
        elif el["kind"] == "image":
            lines.append(f"      <Image source={{require('../../{el['src']}')}} style={{{st}}} resizeMode='{('cover' if el.get('fit')=='cover' else 'contain')}' />")
        elif el["kind"] == "svg" and el.get("svg"):
            needs_svg = True
            svg_xml = el["svg"].replace("\\", "\\\\").replace("`", "").replace("${", "")
            lines.append(f"      <SvgXml xml={{`{svg_xml}`}} width={{{el['w']}}} height={{{el['h']}}} style={{{st}}} />")
        elif el.get("grad"):
            needs_lg = True
            g = el["grad"]
            colors = ", ".join(f"'{s['color']}'" for s in g["stops"]) or "'transparent','transparent'"
            locs = ", ".join(str(s["pos"]) for s in g["stops"])
            lines.append(f"      <LinearGradient colors={{[{colors}]}} locations={{[{locs}]}} useAngle angle={{{g['angle']}}} style={{{st}}} />")
        else:
            lines.append(f"      <View style={{{st}}} />")
    imports = ["import React from 'react';", "import { View, Text, Image } from 'react-native';"]
    if needs_lg:
        imports.append("import LinearGradient from 'react-native-linear-gradient';")
    if needs_svg:
        imports.append("import { SvgXml } from 'react-native-svg';")
    return (
        "// Faithful (exact) transcription of the Figma frame '" + name + "'.\n"
        "// Pixel-accurate, absolute layout, NOT responsive. Reference/handoff only.\n"
        + "\n".join(imports) + "\n\n"
        f"export default function {comp}() {{\n"
        f"  return (\n"
        f"    <View style={{{{ position: 'relative', width: {w}, height: {h}, backgroundColor: '#fff', overflow: 'hidden' }}}}>\n"
        + "\n".join(lines) + "\n"
        f"    </View>\n  );\n}}\n"
    )


def _js_str(s: str) -> str:
    return "'" + (s or "").replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


# --------------------------------------------------------------------------- #
# Top-level: transpile -> files + preview html
# --------------------------------------------------------------------------- #
def transpile(target: str, screens: list[tuple], asset_index: dict, font_css: str = "") -> dict:
    """Return {files: {relpath: content}, preview_html, screen_count}. ``screens``
    is [(name, frame_node)]; assets are already written to disk and indexed.
    ``font_css`` is an optional @font-face block (real Figma fonts as data URIs) so
    the preview/exports render text with correct metrics instead of a fallback."""
    files: dict[str, str] = {}
    names = [_slug(n) for n, _ in screens]
    preview = to_html_gallery(screens, asset_index, font_css)

    if target == "html":
        for (name, frame) in screens:
            els = _elements(frame, asset_index)
            files[f"screens/{_slug(name)}.html"] = (
                "<!doctype html><html><head><meta charset=\"utf-8\"><style>"
                "*{margin:0;padding:0;box-sizing:border-box}body{background:#ececf0}img{display:block}"
                f"{font_css}</style></head><body>" + _frame_html(name, frame, els) + "</body></html>"
            )
        links = "".join(f'<li><a href="screens/{s}.html">{s}</a></li>' for s in names)
        files["index.html"] = (
            "<!doctype html><html><head><meta charset=\"utf-8\"><title>Faithful transcription</title>"
            "</head><body><h1>Faithful Figma transcription</h1>"
            "<p>Pixel-accurate, absolute layout, not responsive. Reference / handoff only.</p>"
            f"<ul>{links}</ul></body></html>"
        )

    elif target == "react":
        for (name, frame) in screens:
            els = _elements(frame, asset_index)
            files[f"src/screens/{_slug(name)}.tsx"] = _react_screen(name, frame, els)
        imports = "\n".join(f"import {s} from './screens/{s}';" for s in names)
        body = "".join(f"<{s} />" for s in names)
        files["src/App.tsx"] = (imports + "\n\nexport default function App() {\n"
                                f"  return (<div style={{{{ display:'flex', flexWrap:'wrap', gap:40, padding:32, background:'#ececf0' }}}}>{body}</div>);\n}}\n")
        files["src/main.tsx"] = ("import React from 'react';\nimport { createRoot } from 'react-dom/client';\n"
                                 "import App from './App';\ncreateRoot(document.getElementById('root')!).render(<App />);\n")
        files["index.html"] = ("<!doctype html><html><head><meta charset=\"utf-8\"><title>Faithful</title></head>"
                                "<body><div id=\"root\"></div><script type=\"module\" src=\"/src/main.tsx\"></script></body></html>")
        files["package.json"] = _react_package()
        files["vite.config.ts"] = "import react from '@vitejs/plugin-react';\nexport default { plugins: [react()] };\n"

    elif target == "react_native":
        needs_lg = needs_svg = False
        for (name, frame) in screens:
            els = _elements(frame, asset_index)
            src = _rn_screen(name, frame, els)
            needs_lg = needs_lg or "react-native-linear-gradient" in src
            needs_svg = needs_svg or "react-native-svg" in src
            files[f"src/screens/{_slug(name)}.tsx"] = src
        imports = "\n".join(f"import {s} from './src/screens/{s}';" for s in names)
        first = names[0] if names else "Screen"
        files["App.tsx"] = (
            "import React from 'react';\nimport { ScrollView } from 'react-native';\n" + imports +
            "\n\n// Faithful reference: renders the first screen full-bleed. Swap the import to view others.\n"
            f"export default function App() {{\n  return (<ScrollView>{{<{first} />}}</ScrollView>);\n}}\n"
        )
        files["package.json"] = _rn_package(needs_lg, needs_svg)
        files["README.md"] = (
            "# Faithful (exact) React Native transcription\n\n"
            "Pixel-accurate, absolute-positioned, NOT responsive. Reference / handoff only.\n\n"
            "Each `src/screens/*.tsx` is a 1:1 transcription of a Figma frame. Drop them into a "
            "React Native app (run `npm install`, then your usual `react-native run-ios`). "
            + ("Gradients use react-native-linear-gradient. " if needs_lg else "")
            + ("SVGs use react-native-svg (SvgXml). " if needs_svg else "")
        )

    return {"files": files, "preview_html": preview, "screen_count": len(screens)}


def _react_package() -> str:
    import json as _j
    return _j.dumps({
        "name": "faithful-figma", "private": True, "type": "module",
        "scripts": {"dev": "vite", "build": "vite build"},
        "dependencies": {"react": "^18.3.1", "react-dom": "^18.3.1"},
        "devDependencies": {"@vitejs/plugin-react": "^4.3.1", "vite": "^5.4.0", "typescript": "^5.5.0"},
    }, indent=2)


def _rn_package(needs_lg: bool, needs_svg: bool) -> str:
    import json as _j
    deps = {"react": "18.3.1", "react-native": "0.75.4"}
    if needs_lg:
        deps["react-native-linear-gradient"] = "^2.8.3"
    if needs_svg:
        deps["react-native-svg"] = "^15.6.0"
    return _j.dumps({"name": "faithful-figma-rn", "private": True, "dependencies": deps}, indent=2)

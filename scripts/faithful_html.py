#!/usr/bin/env python3
"""
FimaOP — standalone FAITHFUL transpiler (no Figma API, no token, pure stdlib).

Reads a .fimaop.json bundle (schema "fimaop-export-v1", produced by the Figma
export plugin) and writes pixel-faithful HTML per frame + index.html + an assets/
folder of the decoded images. Every node is absolutely positioned from its
bounding box relative to the frame origin; z-order = tree order. Styles copied
1:1 (solid fills, real gradients, per-corner radius, shadows, strokes, exact
typography, IMAGE fills -> bundled asset). Throwaway/reference quality, not
responsive.

Usage:
    python3 faithful_html.py <bundle.fimaop.json> [out_dir]
"""

import base64
import html
import json
import math
import os
import re
import sys

_GRAD = ("GRADIENT_LINEAR", "GRADIENT_RADIAL", "GRADIENT_ANGULAR", "GRADIENT_DIAMOND")


def _num(x):
    """Compact number: 1.0 -> '1', 0.15 -> '0.15', 24.0 -> '24'."""
    s = ("%f" % float(x)).rstrip("0").rstrip(".")
    return s if s else "0"


def _px(v):
    return _num(round(float(v), 2)) + "px"


def color_css(c, opacity=1.0):
    """Plugin colors are {r,g,b} 0-1 with a SEPARATE paint opacity; REST colors
    carry their own alpha. Honor both: alpha = (color.a or 1) * paint_opacity."""
    if not c:
        return None
    a = float(c.get("a", 1.0)) * (1.0 if opacity is None else float(opacity))
    return "rgba(%d,%d,%d,%s)" % (
        round(c.get("r", 0) * 255), round(c.get("g", 0) * 255),
        round(c.get("b", 0) * 255), _num(round(a, 3)),
    )


def gradient_css(p):
    stops = p.get("gradientStops") or []
    body = ", ".join("%s %d%%" % (color_css(s.get("color")), round((s.get("position", 0) or 0) * 100))
                     for s in stops) or "transparent, transparent"
    if p.get("type") == "GRADIENT_RADIAL":
        return "radial-gradient(circle, %s)" % body
    # Angle from the gradient transform (approximate; exact mapping needs the
    # inverse matrix). gradientTransform is a 2x3 affine [[a,b,tx],[c,d,ty]].
    angle = 180
    gt = p.get("gradientTransform")
    if gt and len(gt) >= 2 and len(gt[0]) >= 2:
        angle = round((math.degrees(math.atan2(gt[1][0], gt[0][0])) + 90) % 360)
    return "linear-gradient(%ddeg, %s)" % (angle, body)


def _radius_css(node):
    rr = node.get("cornerRadii")
    if isinstance(rr, list) and len(rr) == 4:
        return " ".join(_px(v) for v in rr)
    cr = node.get("cornerRadius")
    return _px(cr) if isinstance(cr, (int, float)) and cr else None


def _shadow_css(node):
    out = []
    for e in node.get("effects") or []:
        if not isinstance(e, dict) or e.get("visible") is False:
            continue
        if e.get("type") in ("DROP_SHADOW", "INNER_SHADOW"):
            o = e.get("offset") or {}
            out.append(("inset " if e["type"] == "INNER_SHADOW" else "")
                       + "%s %s %s %s %s" % (_px(o.get("x", 0)), _px(o.get("y", 0)),
                                             _px(e.get("radius", 0)), _px(e.get("spread", 0)),
                                             color_css(e.get("color"))))
    return ", ".join(out)


def _first_fill(node):
    for f in node.get("fills") or []:
        if not isinstance(f, dict) or f.get("visible") is False:
            continue
        t = f.get("type")
        if t == "SOLID":
            return {"kind": "solid", "value": color_css(f.get("color"), f.get("opacity", 1))}
        if t in _GRAD:
            return {"kind": "grad", "value": gradient_css(f)}
        if t == "IMAGE" and f.get("imageHash"):
            fit = "cover" if (f.get("scaleMode") or "FILL").upper() == "FILL" else "contain"
            return {"kind": "image", "hash": f["imageHash"], "fit": fit}
        break
    return None


def _text_color(node):
    for f in node.get("fills") or []:
        if f.get("type") == "SOLID":
            return color_css(f.get("color"), f.get("opacity", 1))
    return "rgba(0,0,0,1)"


def el_html(node, ox, oy, asset_map):
    bb = node.get("absoluteBoundingBox")
    if not bb:
        return ""
    x, y = bb.get("x", 0) - ox, bb.get("y", 0) - oy
    w, h = bb.get("width", 0), bb.get("height", 0)
    if w <= 0 or h <= 0:
        return ""
    css = ["position:absolute", "left:%s" % _px(x), "top:%s" % _px(y),
           "width:%s" % _px(w), "height:%s" % _px(h)]
    op = node.get("opacity", 1)
    if op is not None and op < 1:
        css.append("opacity:%s" % _num(op))
    if node.get("clipsContent"):
        css.append("overflow:hidden")
    rad = _radius_css(node)
    if rad:
        css.append("border-radius:%s" % rad)
    sh = _shadow_css(node)
    if sh:
        css.append("box-shadow:%s" % sh)
    strokes = node.get("strokes") or []
    sw = node.get("strokeWeight", 0) or 0
    if strokes and sw:
        css.append("border:%s solid %s" % (_px(sw), color_css(strokes[0].get("color"), strokes[0].get("opacity", 1))))

    if node.get("type") == "TEXT":
        st = node.get("style") or {}
        valign = {"TOP": "flex-start", "CENTER": "center", "BOTTOM": "flex-end"}.get(st.get("textAlignVertical", "TOP"), "flex-start")
        css += ["color:%s" % _text_color(node),
                "font-family:'%s',system-ui,sans-serif" % (st.get("fontFamily") or "Inter"),
                "font-size:%s" % _px(st.get("fontSize", 16)),
                "font-weight:%d" % int(st.get("fontWeight", 400)),
                "text-align:%s" % (st.get("textAlignHorizontal", "LEFT").lower()),
                "display:flex", "flex-direction:column", "white-space:pre-wrap",
                "justify-content:%s" % valign]
        if st.get("lineHeightPx"):
            css.append("line-height:%s" % _px(st["lineHeightPx"]))
        if st.get("letterSpacing"):
            css.append("letter-spacing:%s" % _px(st["letterSpacing"]))
        return '<div style="%s">%s</div>' % (";".join(css), html.escape(node.get("characters", "")))

    fill = _first_fill(node)
    if fill and fill["kind"] == "image":
        rel = asset_map.get(fill["hash"])
        if rel:
            css.append("object-fit:%s" % fill["fit"])
            return '<img src="%s" style="%s" />' % (rel, ";".join(css))
    if fill and fill["kind"] in ("solid", "grad") and fill["value"]:
        css.append("background:%s" % fill["value"])
    return '<div style="%s"></div>' % ";".join(css)


def _has_visual(node):
    return bool(node.get("type") == "TEXT" or _first_fill(node) or (node.get("strokes") and node.get("strokeWeight"))
                or node.get("effects") or _radius_css(node))


def frame_html(frame, asset_map):
    bb = frame.get("absoluteBoundingBox") or {"x": 0, "y": 0, "width": 0, "height": 0}
    ox, oy = bb.get("x", 0), bb.get("y", 0)
    w, h = bb.get("width", 0), bb.get("height", 0)
    bg = "rgba(255,255,255,1)"
    ff = _first_fill(frame)
    if ff and ff["kind"] in ("solid", "grad") and ff.get("value"):
        bg = ff["value"]
    els = []

    def walk(node):
        for ch in node.get("children") or []:
            if ch.get("visible") is False:
                continue
            if _has_visual(ch):
                s = el_html(ch, ox, oy, asset_map)
                if s:
                    els.append(s)
            walk(ch)

    walk(frame)
    canvas = "position:relative;width:%s;height:%s;overflow:hidden;background:%s" % (_px(w), _px(h), bg)
    return '<div style="%s">%s</div>' % (canvas, "".join(els))


def _slug(name):
    s = re.sub(r"[^A-Za-z0-9]+", "-", name or "frame").strip("-")
    return s or "frame"


def _img_ext(blob):
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:3] == b"\xff\xd8\xff":
        return "jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    return "png"


def _doc(inner):
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<style>*{margin:0;padding:0;box-sizing:border-box}body{background:#ececf0}img{display:block}</style>"
            "</head><body>" + inner + "</body></html>")


def transpile(bundle, out_dir):
    os.makedirs(os.path.join(out_dir, "assets"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "screens"), exist_ok=True)

    # Decode + write real images, map imageHash -> local asset path.
    asset_map = {}
    for h, b64 in (bundle.get("images") or {}).items():
        try:
            blob = base64.b64decode(b64)
            ext = _img_ext(blob)
            rel = "assets/%s.%s" % (re.sub(r"[^A-Za-z0-9]", "_", h), ext)
            with open(os.path.join(out_dir, rel), "wb") as f:
                f.write(blob)
            asset_map[h] = rel
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("image decode failed (%s): %s\n" % (h, e))

    written = []
    for frame in bundle.get("frames") or []:
        name = _slug(frame.get("name", "frame"))
        # screens/ are one level down, so asset refs need a ../ prefix there.
        screen_map = {k: "../" + v for k, v in asset_map.items()}
        body = frame_html(frame, screen_map)
        path = os.path.join(out_dir, "screens", name + ".html")
        with open(path, "w") as f:
            f.write(_doc(body))
        written.append(name)

    links = "".join('<li><a href="screens/%s.html">%s</a></li>' % (n, n) for n in written)
    with open(os.path.join(out_dir, "index.html"), "w") as f:
        f.write(_doc("<h1 style='font:700 18px system-ui;padding:16px'>Faithful transcription</h1>"
                     "<p style='font:13px system-ui;padding:0 16px;color:#666'>Pixel-accurate, absolute layout, "
                     "not responsive. Reference / handoff.</p><ul style='font:13px system-ui;padding:16px 32px'>"
                     + links + "</ul>"))
    return written


def main(argv):
    if len(argv) < 2:
        sys.stderr.write("usage: faithful_html.py <bundle.fimaop.json> [out_dir]\n")
        return 2
    with open(argv[1], "r") as f:
        bundle = json.load(f)
    if bundle.get("schema") != "fimaop-export-v1":
        sys.stderr.write("warning: unexpected schema %r\n" % bundle.get("schema"))
    out_dir = argv[2] if len(argv) > 2 else "faithful_out"
    written = transpile(bundle, out_dir)
    print("Wrote %d frame(s) to %s/: %s" % (len(written), out_dir, ", ".join(written)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

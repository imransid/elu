"""
EluInstnt — FIMA font sourcing (pixel-faithful text)
====================================================
Figma's REST API returns font family NAMES + weights, never the font binaries. A
headless Chromium render therefore substitutes a fallback font whose metrics
(advance widths, x-height, ascent/descent) differ, so text REFLOWS and every text
run shows up as a large "difference" in the pixel diff — even when the design is
actually correct. Text is the dominant fidelity ceiling.

This module sources the REAL font (Google Fonts, cached on disk), rewrites Google's
``@font-face`` CSS so the woff2 is embedded as a ``data:`` URI (the FIMA render
blocks all remote requests, so a linked font would never load), and hands back a
self-contained ``<style>``-able block. Fonts that can't be sourced (system or
licensed) are reported as substitutions and simply fall back to the existing
``system-ui`` stack.

Everything here is BEST-EFFORT: any failure yields empty CSS, so the render behaves
exactly as before — no regression, ever.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("eluinstnt.fima_fonts")

_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "fima_fonts")
# A modern desktop UA so Google serves woff2 (older UAs get ttf/eot).
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
_CSS2 = "https://fonts.googleapis.com/css2"
_WOFF2_RE = re.compile(r"url\((https://fonts\.gstatic\.com/[^)]+?\.woff2)\)")
_FETCH_TIMEOUT = 12.0
_MAX_FONT_BYTES = 2_000_000  # skip absurdly large families


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "font"


def _weights_param(weights: list[str]) -> str:
    """['700','400','400'] -> 'wght@400;700' (numeric, deduped, sorted; 400 default)."""
    nums = set()
    for w in weights or []:
        try:
            nums.add(int(float(str(w))))
        except (TypeError, ValueError):
            continue
    if not nums:
        nums = {400}
    return "wght@" + ";".join(str(n) for n in sorted(nums))


def _google_css_url(family: str, weights: list[str]) -> str:
    fam = urllib.parse.quote(family.strip())
    return f"{_CSS2}?family={fam}:{_weights_param(weights)}&display=swap"


def collect_families(nodes) -> list[dict]:
    """Walk a Figma node (or list of nodes) and collect the fonts used by TEXT nodes
    as ``[{family, weights}]`` — for the faithful path, which has raw frame nodes
    rather than the extract_assets manifest."""
    acc: dict[str, set] = {}

    def walk(n):
        if not isinstance(n, dict):
            return
        st = n.get("style") or {}
        fam = st.get("fontFamily")
        if fam:
            w = st.get("fontWeight")
            acc.setdefault(fam, set()).add(
                str(int(w)) if isinstance(w, (int, float)) else str(w or "400")
            )
        for ch in (n.get("children") or []):
            walk(ch)

    for n in (nodes if isinstance(nodes, list) else [nodes]):
        walk(n)
    return [{"family": k, "weights": sorted(v)} for k, v in acc.items()]


def build_font_face(family: str, weight: str, woff2: bytes, *, style: str = "normal") -> str:
    """A self-contained @font-face rule with the woff2 embedded as a data URI."""
    b64 = base64.b64encode(woff2).decode("ascii")
    return (f"@font-face{{font-family:'{family}';font-style:{style};font-weight:{weight};"
            f"font-display:swap;src:url(data:font/woff2;base64,{b64}) format('woff2')}}")


def inject_css(html: str, css: str) -> str:
    """Insert ``css`` as a ``<style>`` block into ``html`` — right before </head>
    when present, else after <head>, else synthesize a head after <html>, else
    prepend. Returns ``html`` unchanged when there is nothing to inject."""
    if not css or not html:
        return html
    block = f"<style>{css}</style>"
    low = html.lower()
    i = low.find("</head>")
    if i != -1:
        return html[:i] + block + html[i:]
    i = low.find("<head>")
    if i != -1:
        return html[:i + 6] + block + html[i + 6:]
    m = re.search(r"<html[^>]*>", html, re.IGNORECASE)
    if m:
        return html[:m.end()] + "<head>" + block + "</head>" + html[m.end():]
    return block + html


def _fetch_bytes(url: str, *, timeout: float = _FETCH_TIMEOUT) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — fixed hosts (fonts.googleapis/gstatic)
            data = r.read(_MAX_FONT_BYTES + 1)
        return data if 0 < len(data) <= _MAX_FONT_BYTES else None
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.info("[fima_fonts] fetch failed (%s): %s", url.rsplit("/", 1)[-1][:40], e)
        return None


def _fetch_text(url: str, *, timeout: float = _FETCH_TIMEOUT) -> str | None:
    b = _fetch_bytes(url, timeout=timeout)
    return b.decode("utf-8", "ignore") if b else None


def _source_family_css_blocking(family: str, weights: list[str]) -> str | None:
    """Self-contained @font-face CSS (woff2 as data URIs) for ONE Google family, or
    None if it isn't a Google font / the fetch failed. Cached on disk by family+weights
    so re-runs cost zero network."""
    key = _slug(family) + "-" + hashlib.sha1("|".join(sorted(weights)).encode()).hexdigest()[:8]
    cache = os.path.join(_CACHE_DIR, key + ".css")
    try:
        if os.path.exists(cache):
            with open(cache, encoding="utf-8") as f:
                return f.read() or None
    except OSError:
        pass

    css = _fetch_text(_google_css_url(family, weights))
    if not css or "@font-face" not in css:
        return None
    urls = list(dict.fromkeys(_WOFF2_RE.findall(css)))
    if not urls:
        return None
    replaced = 0
    for u in urls:
        b = _fetch_bytes(u)
        if not b:
            continue
        css = css.replace(u, "data:font/woff2;base64," + base64.b64encode(b).decode("ascii"))
        replaced += 1
    if not replaced:
        return None
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            f.write(css)
    except OSError:
        pass
    return css


async def source_fonts(fonts: list[dict], *, timeout: float = 25.0) -> dict:
    """For each ``{family, weights}``, source a self-contained @font-face block from
    Google Fonts (cached). Returns ``{css, embedded, substituted}``. Runs the blocking
    fetches off the event loop; never raises — an unsourced family just lands in
    ``substituted`` and the render falls back to system-ui."""
    out_css: list[str] = []
    embedded: list[str] = []
    substituted: list[str] = []
    for fdef in fonts or []:
        fam = (fdef.get("family") or "").strip()
        if not fam:
            continue
        weights = [str(w) for w in (fdef.get("weights") or [])] or ["400"]
        css = None
        try:
            css = await asyncio.wait_for(
                asyncio.to_thread(_source_family_css_blocking, fam, weights), timeout=timeout
            )
        except (asyncio.TimeoutError, Exception) as e:  # noqa: BLE001 — best-effort
            log.info("[fima_fonts] source '%s' failed: %s", fam, e)
        if css:
            out_css.append(css)
            embedded.append(fam)
        else:
            substituted.append(fam)
    return {"css": "\n".join(out_css), "embedded": embedded, "substituted": substituted}

"""
EluInstnt — FIMA resource inliner (faithful import)
=====================================================
Turns an HTML page into ONE self-contained document by inlining its external
resources - stylesheets, scripts, images, icons, and fonts - so it renders and
behaves exactly like the source, offline, with its own JavaScript intact.

This is the heart of FAITHFUL import: we preserve the real artifact (its content,
data, routes, and interactivity) instead of regenerating an approximation. Nothing
is executed here; we only fetch + embed bytes.

Resolution:
  * base is an http(s) URL  -> relative refs are urljoin'd and fetched over http.
  * base is a local Path    -> relative refs are read from disk (inside that dir).
  * base is None            -> only absolute http(s) refs can be inlined; a
                               self-contained file is returned untouched.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import urllib.request
from pathlib import Path
from typing import Optional, Union
from urllib.parse import urljoin, urldefrag

log = logging.getLogger("eluinstnt.fima_inline")

Base = Union[str, Path, None]

MAX_ASSET_BYTES = 6 * 1024 * 1024     # any single inlined asset
TOTAL_BUDGET = 16 * 1024 * 1024       # total bytes we'll inline before stopping
FETCH_TIMEOUT = 20

_MIME = {
    ".css": "text/css", ".js": "application/javascript", ".mjs": "application/javascript",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".avif": "image/avif", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".json": "application/json",
}


def _mime(ref: str) -> str:
    return _MIME.get(os.path.splitext(urldefrag(ref)[0])[1].lower(), "application/octet-stream")


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _is_external(ref: Optional[str]) -> bool:
    return bool(ref) and not ref.startswith(("data:", "blob:", "#", "javascript:", "about:"))


def needs_inlining(html: str) -> bool:
    """Quick check: are there any external resources to inline? A fully
    self-contained document (e.g. a hand-built runtime file) returns False and is
    preserved byte-for-byte."""
    low = html.lower()
    if re.search(r"<link[^>]+rel=['\"]?stylesheet", low) and re.search(r"<link[^>]+href=", low):
        return True
    if re.search(r"<script[^>]+\ssrc=", low):
        return True
    if re.search(r"<img[^>]+\ssrc=['\"]?(?!data:|blob:)", low):
        return True
    return False


class _Budget:
    def __init__(self) -> None:
        self.used = 0

    def take(self, n: int) -> bool:
        if self.used + n > TOTAL_BUDGET:
            return False
        self.used += n
        return True


def _resolve(ref: str, base: Base):
    """Return a fetchable target: an http(s) URL string, a local Path, or None."""
    ref = urldefrag(ref)[0]
    if ref.startswith(("http://", "https://")):
        return ref
    if ref.startswith("//"):
        return "https:" + ref
    if isinstance(base, Path):
        target = (base / ref).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            return None  # escapes the sandbox
        return target
    if isinstance(base, str) and base:
        return urljoin(base, ref)
    return None


def _fetch(ref: str, base: Base, budget: _Budget) -> Optional[bytes]:
    target = _resolve(ref, base)
    if target is None:
        return None
    try:
        if isinstance(target, Path):
            if not target.is_file() or target.stat().st_size > MAX_ASSET_BYTES:
                return None
            data = target.read_bytes()
        else:
            req = urllib.request.Request(target, headers={"User-Agent": "Mozilla/5.0 FIMA-import"})
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:  # noqa: S310 — user-initiated import
                data = resp.read(MAX_ASSET_BYTES + 1)
            if len(data) > MAX_ASSET_BYTES:
                return None
    except Exception as e:  # noqa: BLE001 — leave the ref on any failure
        log.debug("[fima_inline] fetch failed for %s: %s", ref, e)
        return None
    if not budget.take(len(data)):
        return None
    return data


_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)")


def _inline_css_urls(css: str, css_base: Base, budget: _Budget) -> str:
    """Best-effort: inline url(...) assets (bg images, @font-face) inside a CSS
    blob as data URIs, resolved relative to the stylesheet's own location."""
    def repl(m: re.Match) -> str:
        ref = m.group(2).strip()
        if not _is_external(ref):
            return m.group(0)
        data = _fetch(ref, css_base, budget)
        if data is None:
            return m.group(0)
        return f"url({_data_uri(data, _mime(ref))})"

    return _CSS_URL_RE.sub(repl, css)


def inline_html(html: str, base: Base = None) -> tuple[str, dict]:
    """Inline external resources into ``html`` and return ``(self_contained_html,
    stats)``. A self-contained document is returned unchanged."""
    stats = {"css": 0, "js": 0, "img": 0, "icon": 0, "skipped": 0, "self_contained": False}
    if not needs_inlining(html):
        stats["self_contained"] = True
        return html, stats

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    budget = _Budget()

    for link in soup.find_all("link"):
        rel = " ".join(link.get("rel") or []).lower()
        href = link.get("href")
        if not _is_external(href):
            continue
        if "stylesheet" in rel:
            data = _fetch(href, base, budget)
            if data is None:
                stats["skipped"] += 1
                continue
            css = _inline_css_urls(data.decode("utf-8", "ignore"), _resolve(href, base), budget)
            style = soup.new_tag("style")
            style.string = css
            if link.get("media"):
                style["media"] = link["media"]
            link.replace_with(style)
            stats["css"] += 1
        elif "icon" in rel or "apple-touch-icon" in rel:
            data = _fetch(href, base, budget)
            if data is not None:
                link["href"] = _data_uri(data, _mime(href))
                stats["icon"] += 1

    for s in soup.find_all("script"):
        src = s.get("src")
        if not _is_external(src):
            continue
        data = _fetch(src, base, budget)
        if data is None:
            stats["skipped"] += 1
            continue
        ns = soup.new_tag("script")
        if s.get("type"):
            ns["type"] = s["type"]
        ns.string = data.decode("utf-8", "ignore")
        s.replace_with(ns)
        stats["js"] += 1

    for img in soup.find_all("img"):
        # Drop srcset so the browser can't pull an external candidate over the data: src.
        if img.has_attr("srcset"):
            del img["srcset"]
        src = img.get("src")
        if not _is_external(src):
            continue
        data = _fetch(src, base, budget)
        if data is not None:
            img["src"] = _data_uri(data, _mime(src))
            stats["img"] += 1
        else:
            stats["skipped"] += 1

    out = str(soup)
    if html.lstrip()[:9].lower() == "<!doctype" and not out.lstrip()[:9].lower() == "<!doctype":
        out = "<!doctype html>\n" + out
    return out, stats

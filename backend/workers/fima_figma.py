"""
EluInstnt — FIMA Figma import (REST fallback)
===============================================
The lower-fidelity-but-works-anywhere path for importing a Figma design. The user
provides a Personal Access Token (stored encrypted, like the other API keys) plus
a file key + node id. We then:

  1. ask Figma to RENDER the node to a PNG via GET /v1/images (Figma's own renderer,
     so fidelity is high), and
  2. pull the node's JSON via GET /v1/files/:key/nodes for structure/token context.

The importer then rebuilds from that image + structure through the same pipeline as
an HTML import. The REST API is read-only, which is fine for import.

(The higher-fidelity Dev Mode MCP path is deferred: it needs a paid Figma Dev seat
and a local MCP server we can't drive headlessly here.)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

log = logging.getLogger("eluinstnt.fima_figma")

_TOKEN_KEY = "figma_token"
_API = "https://api.figma.com/v1"
# Figma rate-limits the REST API (esp. /images). Serialize our calls and retry
# 429/5xx with backoff that honors Retry-After, so a burst doesn't fail the run.
_FIGMA_LOCK = asyncio.Lock()
_RETRY_STATUS = {429, 500, 502, 503, 504}
# Last seen rate-limit window (from 429 headers), so the UI can show the real
# unlock time and disable Build during a cooldown instead of a vague timeout.
_RATE_LIMIT: dict = {}


# =========================================================================== #
# DISK CACHE — keyed by file-key. After the FIRST fetch of a file's tree/assets,
# everything is read from disk; re-runs/iterations/retries cost ZERO Figma calls.
# Free plan is ~6 file-requests/month, so this is the single most important fix.
# Only an explicit "refresh from Figma" (clear_file_cache) re-hits the API.
# =========================================================================== #
def _cache_root() -> Path:
    base = os.getenv("ELU_USERDATA_DIR", "").strip()
    root = (Path(base) if base else Path(__file__).resolve().parent.parent / "data") / "fima_figma_cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cache_dir(file_key: str) -> Path:
    d = _cache_root() / re.sub(r"[^A-Za-z0-9_-]", "_", file_key or "unknown")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_read_json(file_key: str, key: str):
    p = _cache_dir(file_key) / f"{key}.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            return None
    return None


def _cache_write_json(file_key: str, key: str, data) -> None:
    try:
        (_cache_dir(file_key) / f"{key}.json").write_text(json.dumps(data))
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_figma] cache write failed (%s): %s", key, e)


def _cache_read_bytes(file_key: str, rel: str) -> Optional[bytes]:
    p = _cache_dir(file_key) / rel
    return p.read_bytes() if p.exists() else None


def _cache_glob(file_key: str, pattern: str) -> list[Path]:
    try:
        return sorted(_cache_dir(file_key).glob(pattern))
    except Exception:  # noqa: BLE001
        return []


def _cache_write_bytes(file_key: str, rel: str, blob: bytes) -> None:
    try:
        p = _cache_dir(file_key) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_figma] cache write failed (%s): %s", rel, e)


def clear_file_cache(file_key: str) -> None:
    """Drop a file's cache so the next run re-fetches from Figma (explicit refresh)."""
    import shutil
    fk, _ = parse_ref(file_key, "")
    shutil.rmtree(_cache_dir(fk), ignore_errors=True)


def rate_limit_status() -> dict:
    """Whether we're in a known Figma cooldown (from the last 429's Retry-After)."""
    import datetime
    until = _RATE_LIMIT.get("until", 0)
    now = time.time()
    if until > now:
        return {
            "limited": True,
            "until": datetime.datetime.fromtimestamp(until).isoformat(timespec="minutes"),
            "seconds": int(until - now),
            "type": _RATE_LIMIT.get("type"),
            "tier": _RATE_LIMIT.get("tier"),
        }
    return {"limited": False}
_MAX_RETRIES = 3            # cap retries (spec: 2-3), never spin
_DEFAULT_TIMEOUT = 60.0     # per-request socket timeout (read)
# Hard ceiling on the ground-truth render (incl. retries), enforced by the caller.
RENDER_CEILING = 75.0
# Cap the node JSON we feed the model so a big frame can't blow the prompt budget.
_MAX_NODE_JSON = 40_000


# =========================================================================== #
# Token (encrypted in settings, same as the Claude / Gemini keys)
# =========================================================================== #
async def get_token() -> Optional[str]:
    try:
        from db.connection import fetch_one
        from security import decrypt_secret
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", _TOKEN_KEY)
    except Exception:  # noqa: BLE001
        return None
    return decrypt_secret((row or {}).get("value") if row else None)


async def has_token() -> bool:
    return bool((await get_token()) or "")


async def set_token(token: str) -> None:
    from db.connection import execute
    from security import encrypt_secret
    await execute(
        "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = $2",
        _TOKEN_KEY, encrypt_secret((token or "").strip()),
    )


async def status() -> dict:
    t = await get_token()
    return {"connected": bool(t), "last4": (t[-4:] if t and len(t) >= 4 else None),
            "rate_limit": rate_limit_status()}


async def verify_token(token: Optional[str] = None) -> dict:
    """Validate a token against GET /v1/me (the cheapest authed call). Returns
    {status, ...}: 'valid' (+handle/email) | 'invalid' (401/403, likely expired) |
    'ratelimited' (429) | 'unreachable' (network/timeout) | 'none' (no token)."""
    t = (token or "").strip() or await get_token()
    if not t:
        return {"status": "none"}
    try:
        data = await _aget(f"{_API}/me", {"X-Figma-Token": t}, throttle=False, attempts=2, timeout=15.0)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"status": "invalid", "code": e.code}
        if e.code == 429:
            return {"status": "ratelimited", "code": 429}
        return {"status": "error", "code": e.code}
    except Exception:  # noqa: BLE001 — network / timeout
        return {"status": "unreachable"}
    if not isinstance(data, dict):
        return {"status": "unreachable"}
    return {"status": "valid", "handle": data.get("handle"), "email": data.get("email")}


async def clear_token() -> None:
    await set_token("")


# =========================================================================== #
# HTTP (stdlib, off the event loop) — no new dependency
# =========================================================================== #
def _get(url: str, headers: dict, *, binary: bool = False, attempts: int = _MAX_RETRIES,
         timeout: float = _DEFAULT_TIMEOUT):
    """Blocking GET with an explicit timeout and CAPPED retry: 429/5xx are retried
    (honoring Retry-After), a socket timeout is retried at most once (retrying a
    too-slow render rarely helps). Runs in a worker thread via _aget. Never spins."""
    path = url.split("?", 1)[0].rsplit("/", 1)[-1]
    last_err: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — fixed host
                data = resp.read()
            return data if binary else json.loads(data.decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:  # noqa: PERF203
            last_err = e
            log.info("[fima_figma] GET %s -> %s (attempt %d/%d)", path, e.code, attempt + 1, attempts)
            if e.code == 429:
                # Record the cooldown window from the rate-limit headers so the UI
                # can show the real unlock time, never a vague timeout.
                hdr = e.headers or {}
                ra = (hdr.get("Retry-After") or "").strip()
                secs = float(ra) if ra.isdigit() else 3600.0
                global _RATE_LIMIT
                _RATE_LIMIT = {"until": time.time() + secs,
                               "type": hdr.get("X-Figma-Rate-Limit-Type"),
                               "tier": hdr.get("X-Figma-Plan-Tier")}
            if e.code in _RETRY_STATUS and attempt < attempts - 1:
                ra2 = (e.headers.get("Retry-After") if e.headers else None) or ""
                delay = float(ra2) if ra2.strip().isdigit() else min(2.0 * (2 ** attempt), 20.0)
                time.sleep(delay)
                continue
            raise
        except urllib.error.URLError as e:  # includes socket timeout
            last_err = e
            log.info("[fima_figma] GET %s -> network/timeout: %s (attempt %d/%d)", path, e, attempt + 1, attempts)
            # A timeout means too-slow/too-big; one quick retry at most, then fail.
            if attempt < min(attempts - 1, 1):
                time.sleep(2.0)
                continue
            raise
    if last_err:
        raise last_err


async def _aget(url: str, headers: dict, *, binary: bool = False, throttle: bool = True,
                attempts: int = _MAX_RETRIES, timeout: float = _DEFAULT_TIMEOUT):
    """``throttle=True`` (API calls) serializes behind the lock so a burst doesn't
    trip Figma's rate limiter. Asset DOWNLOADS hit a CDN (not the rate-limited
    API), so they pass ``throttle=False`` and can run concurrently."""
    if throttle:
        async with _FIGMA_LOCK:
            return await asyncio.to_thread(_get, url, headers, binary=binary, attempts=attempts, timeout=timeout)
    return await asyncio.to_thread(_get, url, headers, binary=binary, attempts=attempts, timeout=timeout)


def _figma_err_text(e: Exception) -> str:
    """A plain-language reason. 429 is a rate limit, NOT a bad key — say so, with
    the real unlock time + plan tier when we have them, so the user waits instead
    of fiddling with a token that's actually fine."""
    if getattr(e, "code", None) == 429:
        rl = rate_limit_status()
        tier = (rl.get("tier") or "").lower()
        plan = " (Free plan allows very few file requests per month)" if "free" in tier else ""
        when = f" Locked until {rl['until']}." if rl.get("limited") else ""
        return ("Figma rate limit hit (HTTP 429)" + plan + "." + when +
                " Your token and file are fine - cached builds still work. Re-runs of an "
                "already-fetched file use the cache and cost no Figma calls.")
    return f"Couldn't reach Figma - check the file key or token. ({e})"


def parse_ref(file_key: str, node_id: str) -> tuple[str, str]:
    """Normalize inputs: accept a raw key or a pasted Figma URL for the file, and a
    node id with either ':' or '-' separators."""
    fk = (file_key or "").strip()
    if "figma.com" in fk:
        # https://www.figma.com/design/<KEY>/<name>?node-id=1-2
        import re
        m = re.search(r"/(?:file|design)/([A-Za-z0-9]+)", fk)
        if m:
            fk = m.group(1)
        m2 = re.search(r"node-id=([0-9]+[-:][0-9]+)", file_key or "")
        if m2 and not node_id:
            node_id = m2.group(1)
    nid = (node_id or "").strip().replace("-", ":")
    return fk, nid


async def render_node(file_key: str, node_id: str) -> tuple[bytes, str]:
    """Return ``(png_bytes, node_json_text)`` for a Figma node. Raises RuntimeError
    with a plain-language message on any failure."""
    token = await get_token()
    if not token:
        raise RuntimeError("Add your Figma token first to import from Figma.")
    fk, nid = parse_ref(file_key, node_id)
    if not fk or not nid:
        raise RuntimeError("Need a Figma file key and a node id (or a frame URL with node-id).")

    headers = {"X-Figma-Token": token}
    # 1) Ask Figma to render the node to a PNG.
    try:
        img = await _aget(f"{_API}/images/{fk}?ids={nid}&format=png&scale=2", headers)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_figma_err_text(e)) from e
    if isinstance(img, dict) and img.get("err"):
        raise RuntimeError(f"Figma error: {img['err']}")
    url = ((img or {}).get("images") or {}).get(nid)
    if not url:
        raise RuntimeError("Figma didn't return a render for that node - check the node id.")
    try:
        png = await _aget(url, {}, binary=True, throttle=False, attempts=3)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't download the Figma render. ({e})") from e

    # 2) Pull the node JSON for structure/token context (best-effort).
    node_text = ""
    try:
        nodes = await _aget(f"{_API}/files/{fk}/nodes?ids={nid}", headers)
        node_text = json.dumps(nodes, separators=(",", ":"))[:_MAX_NODE_JSON]
    except Exception as e:  # noqa: BLE001
        log.debug("[fima_figma] node json fetch failed (continuing): %s", e)

    return png, node_text


# =========================================================================== #
# REAL ASSET EXTRACTION — the #1 fidelity fix. Pull the actual photos, gradients,
# vector icons, and fonts out of the frame so the build uses them instead of
# guessing/placeholders. All REST (no MCP, no new dependency).
# =========================================================================== #
_GRADIENT_TYPES = ("GRADIENT_LINEAR", "GRADIENT_RADIAL", "GRADIENT_ANGULAR", "GRADIENT_DIAMOND")
MAX_IMAGES = 24       # cap real-image downloads per frame
MAX_ICONS = 20        # cap SVG vector exports per frame (apps have many vectors)
MAX_ASSET_BYTES = 8 * 1024 * 1024
_DL_CONCURRENCY = 6   # parallel CDN downloads (these don't hit the API rate limit)


async def render_image(file_key: str, node_id: str, *, scale: int = 2, attempts: int = 2,
                       refresh: bool = False) -> bytes:
    """Render JUST the node to a PNG (no /nodes call) — the ground-truth target.
    Cached on disk per (node, scale): a re-run reads the cache, no Figma call."""
    fk, nid = parse_ref(file_key, node_id)
    if not fk or not nid:
        raise RuntimeError("Need a Figma file key and a node id (or a frame URL with node-id).")
    crel = f"render/{re.sub(r'[^A-Za-z0-9]', '_', nid)}_{scale}.png"
    if not refresh:
        cached = _cache_read_bytes(fk, crel)
        if cached:
            return cached
    token = await get_token()
    if not token:
        raise RuntimeError("Add your Figma token first to import from Figma.")
    headers = {"X-Figma-Token": token}
    try:
        img = await _aget(f"{_API}/images/{fk}?ids={nid}&format=png&scale={scale}", headers, attempts=attempts)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_figma_err_text(e)) from e
    if isinstance(img, dict) and img.get("err"):
        raise RuntimeError(f"Figma error: {img['err']}")
    url = ((img or {}).get("images") or {}).get(nid)
    if not url:
        raise RuntimeError("Figma didn't return a render for that node - check the node id.")
    try:
        png = await _aget(url, {}, binary=True, throttle=False, attempts=2)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't download the Figma render. ({e})") from e
    _cache_write_bytes(fk, crel, png)
    return png


async def render_image_bounded(file_key: str, node_id: str, *, ceiling: float = RENDER_CEILING):
    """Ground-truth render that CANNOT hang. Tries 2x within a hard time ceiling;
    on a timeout (big frame), retries once at 1x; if still slow / rate-limited it
    raises a clear, actionable error instead of spinning. Returns ``(png, scale)``.
    """
    last: Exception | None = None
    for scale in (2, 1):
        try:
            png = await asyncio.wait_for(
                render_image(file_key, node_id, scale=scale, attempts=2), timeout=ceiling)
            return png, scale
        except asyncio.TimeoutError:
            last = RuntimeError("timeout")
            log.warning("[fima_figma] render scale=%s exceeded %ss%s", scale, ceiling,
                        "; retrying at 1x" if scale == 2 else "")
            continue
        except RuntimeError as e:
            last = e
            msg = str(e).lower()
            if "429" in msg or "rate-limit" in msg:  # 1x won't help a rate limit
                raise
            continue
    raise RuntimeError(
        "Figma did not respond in time - the frame may be too large, or you may be rate-limited. "
        "Try again in a minute, or point FimaOP at a single screen frame."
    ) from last


async def fetch_nodes(file_key: str, node_id: str, *, attempts: int = _MAX_RETRIES,
                      depth: Optional[int] = None, use_cache: bool = True,
                      refresh: bool = False) -> Optional[dict]:
    """The node tree for asset walking. Returns None on failure. ``depth`` bounds
    the payload; ``use_cache`` reads/writes a DISK cache keyed by file-key so
    re-runs cost zero Figma calls; ``refresh`` forces a re-fetch."""
    fk, nid = parse_ref(file_key, node_id)
    if not fk or not nid:
        return None
    key = f"nodes_{re.sub(r'[^A-Za-z0-9]', '_', nid)}_{depth or 0}"
    if use_cache and not refresh:
        cached = _cache_read_json(fk, key)
        if cached is not None:
            return cached
    token = await get_token()
    if not token:
        return None
    url = f"{_API}/files/{fk}/nodes?ids={nid}"
    if depth:
        url += f"&depth={int(depth)}"
    try:
        data = await _aget(url, {"X-Figma-Token": token}, attempts=attempts)
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_figma] node tree fetch failed: %s", e)
        return None
    if use_cache and isinstance(data, dict):
        _cache_write_json(fk, key, data)
    return data


_FRAME_TYPES = ("FRAME", "COMPONENT", "INSTANCE", "SECTION", "GROUP")


async def list_screen_frames(file_key: str, node_id: str, *, refresh: bool = False) -> list[dict]:
    """Enumerate the screen frames under the target with a SHALLOW (cheap) fetch,
    so we can then fetch each frame's full subtree separately (small calls, far
    less likely to time out on a big board). Returns [{id, name}]; if the target
    is itself a single screen, returns just that node. Cached on disk."""
    nodes = await fetch_nodes(file_key, node_id, depth=3, attempts=3, use_cache=True, refresh=refresh)
    if not nodes:
        return []
    out: list[dict] = []
    for v in ((nodes or {}).get("nodes") or {}).values():
        doc = v.get("document") if isinstance(v, dict) else None
        if not doc:
            continue
        kids = [c for c in (doc.get("children") or [])
                if c.get("type") in _FRAME_TYPES and (c.get("absoluteBoundingBox") or {}).get("height", 0) >= 400]
        if kids:
            out.extend({"id": k.get("id"), "name": k.get("name") or "Screen"} for k in kids if k.get("id"))
        elif doc.get("id"):
            out.append({"id": doc["id"], "name": doc.get("name") or "Screen"})
    # dedupe by id, keep order
    seen, uniq = set(), []
    for f in out:
        if f["id"] not in seen:
            seen.add(f["id"])
            uniq.append(f)
    return uniq


async def file_image_fill_urls(file_key: str) -> dict:
    """imageRef -> temporary download URL for every image fill in the file
    (GET /v1/files/:key/images). URLs expire (<=14 days), so download promptly."""
    token = await get_token()
    fk, _ = parse_ref(file_key, "")
    try:
        data = await _aget(f"{_API}/files/{fk}/images", {"X-Figma-Token": token})
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_figma] image-fill url fetch failed: %s", e)
        return {}
    meta = (data or {}).get("meta") or {}
    return meta.get("images") or (data or {}).get("images") or {}


async def export_node_images(file_key: str, node_ids: list[str], *, fmt: str = "svg", scale: int = 1) -> dict:
    """Export specific nodes (GET /v1/images/:key?ids=...&format=...). Returns
    ``node_id -> bytes`` for everything that exported + downloaded."""
    token = await get_token()
    fk, _ = parse_ref(file_key, "")
    ids = ",".join([n for n in (node_ids or []) if n])
    if not ids:
        return {}
    try:
        data = await _aget(f"{_API}/images/{fk}?ids={ids}&format={fmt}&scale={scale}", {"X-Figma-Token": token})
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_figma] node image export failed: %s", e)
        return {}
    urls = (data or {}).get("images") or {}
    return await _download_many(list(urls.items()))


async def _download(url: str) -> Optional[bytes]:
    # CDN download: no rate-limit throttle, few retries (don't stall the run).
    try:
        return await _aget(url, {}, binary=True, throttle=False, attempts=2)
    except Exception:  # noqa: BLE001
        return None


async def _download_many(items: list[tuple]) -> dict:
    """Download [(key, url), ...] concurrently (bounded). Returns {key: bytes} for
    the ones that succeeded — failures are simply omitted."""
    sem = asyncio.Semaphore(_DL_CONCURRENCY)

    async def one(key, url):
        if not url:
            return key, None
        async with sem:
            return key, await _download(url)

    pairs = await asyncio.gather(*[one(k, u) for k, u in items])
    return {k: b for k, b in pairs if b}


def _iter_nodes(doc):
    stack = [doc]
    while stack:
        n = stack.pop()
        if not isinstance(n, dict):
            continue
        yield n
        for c in (n.get("children") or []):
            stack.append(c)


def _rgba(c: dict) -> str:
    return (
        f"rgba({int(round((c.get('r', 0) or 0) * 255))},"
        f"{int(round((c.get('g', 0) or 0) * 255))},"
        f"{int(round((c.get('b', 0) or 0) * 255))},{round(c.get('a', 1), 3)})"
    )


def gradient_to_css(paint: dict) -> str:
    """Translate a Figma gradient paint to a REAL CSS gradient (never flatten to a
    solid). Linear angle is derived from the gradient handle positions."""
    stops = paint.get("gradientStops") or []
    parts = [f"{_rgba(s.get('color') or {})} {round((s.get('position', 0) or 0) * 100)}%" for s in stops]
    body = ", ".join(parts) or "rgba(0,0,0,0), rgba(0,0,0,0)"
    if paint.get("type") == "GRADIENT_RADIAL":
        return f"radial-gradient(circle, {body})"
    handles = paint.get("gradientHandlePositions") or []
    angle = 180
    if len(handles) >= 2:
        import math
        dx = (handles[1].get("x", 0) or 0) - (handles[0].get("x", 0) or 0)
        dy = (handles[1].get("y", 0) or 0) - (handles[0].get("y", 0) or 0)
        angle = round((math.degrees(math.atan2(dy, dx)) + 90) % 360)
    return f"linear-gradient({angle}deg, {body})"


def _walk_assets(nodes_json: dict) -> dict:
    """Collect image fill refs, gradient paints, vector node ids, and fonts from
    the full node tree."""
    image_refs: set[str] = set()
    gradients: list[dict] = []
    vector_ids: list[str] = []
    fonts: dict[str, set] = {}
    for v in ((nodes_json or {}).get("nodes") or {}).values():
        doc = v.get("document") if isinstance(v, dict) else None
        if not doc:
            continue
        for n in _iter_nodes(doc):
            for paint in (n.get("fills") or []):
                if not isinstance(paint, dict) or paint.get("visible") is False:
                    continue
                t = paint.get("type")
                if t == "IMAGE" and paint.get("imageRef"):
                    image_refs.add(paint["imageRef"])
                elif t in _GRADIENT_TYPES:
                    gradients.append({"node_id": n.get("id"), "name": n.get("name"), "paint": paint})
            if n.get("type") == "VECTOR" and n.get("id"):
                vector_ids.append(n["id"])
            style = n.get("style") or {}
            fam = style.get("fontFamily")
            if fam:
                w = style.get("fontWeight")
                fonts.setdefault(fam, set()).add(int(w) if isinstance(w, (int, float)) else str(w))
    return {
        "image_refs": image_refs,
        "gradients": gradients,
        "vector_ids": vector_ids,
        "fonts": [{"family": k, "weights": sorted(str(x) for x in v)} for k, v in fonts.items()],
    }


async def render_screen_frames(file_key: str, node_id: str, *, max_frames: int = 20,
                               nodes_json: Optional[dict] = None, refresh: bool = False) -> list[dict]:
    """Render EACH screen frame under the target node at 2x, so every screen can be
    diffed against its OWN Figma ground truth (not the parent frame).

    The target node-id usually points at a page/section that contains the screen
    FRAMEs as direct children; we render those. Returns [{id, name, png}]. Empty
    when the target is itself a single screen (no child frames) — the caller then
    falls back to the parent render. Pass ``nodes_json`` to reuse an already-
    fetched tree and avoid a duplicate /nodes call.
    """
    if nodes_json is None:
        nodes_json = await fetch_nodes(file_key, node_id)
    if not nodes_json:
        return []
    candidates: list[dict] = []
    for v in ((nodes_json or {}).get("nodes") or {}).values():
        doc = v.get("document") if isinstance(v, dict) else None
        if not doc:
            continue
        for ch in (doc.get("children") or []):
            if ch.get("type") not in ("FRAME", "COMPONENT", "INSTANCE"):
                continue
            bb = ch.get("absoluteBoundingBox") or {}
            w, h = bb.get("width") or 0, bb.get("height") or 0
            # Screen-like frames only (skip tiny decorative groups).
            if h >= 400 and 200 <= w <= 2000:
                candidates.append({"id": ch.get("id"), "name": ch.get("name") or "", "w": w, "h": h})
    # Dedupe by id, prefer the largest (screen-sized) frames, cap the count.
    uniq = {c["id"]: c for c in candidates if c.get("id")}
    frames = sorted(uniq.values(), key=lambda c: -(c["w"] * c["h"]))[:max_frames]
    if not frames:
        return []
    fk, _ = parse_ref(file_key, "")
    out: list[dict] = []
    uncached = []
    for f in frames:
        c = None if refresh else _cache_read_bytes(fk, f"frame/{re.sub(r'[^A-Za-z0-9]', '_', f['id'])}.png")
        if c:
            out.append({"id": f["id"], "name": f["name"], "png": c})
        else:
            uncached.append(f)
    if uncached:
        pngs = await export_node_images(file_key, [f["id"] for f in uncached], fmt="png", scale=2)
        for f in uncached:
            blob = pngs.get(f["id"])
            if blob:
                _cache_write_bytes(fk, f"frame/{re.sub(r'[^A-Za-z0-9]', '_', f['id'])}.png", blob)
                out.append({"id": f["id"], "name": f["name"], "png": blob})
    return out


def _img_ext(blob: bytes) -> str:
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:3] == b"\xff\xd8\xff":
        return "jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return "png"


async def extract_assets(file_key: str, node_id: str, *, nodes_json: Optional[dict] = None,
                         url_map: Optional[dict] = None, refresh: bool = False) -> dict:
    """Full Stage-1 asset extraction, CACHE-FIRST: cached image/SVG bytes are read
    from disk so a re-run needs NO /v1/files/:key/images and NO /v1/images export
    call. Only assets not already cached are fetched. Returns the usual manifest.
    Pass ``nodes_json`` to reuse a fetched tree; ``refresh`` bypasses the cache."""
    empty = {"images": [], "icons": [], "gradients": [], "fonts": [], "image_failures": [],
             "counts": {"images": 0, "icons": 0, "gradients": 0, "image_failures": 0}}
    if nodes_json is None:
        nodes_json = await fetch_nodes(file_key, node_id, refresh=refresh)
    if not nodes_json:
        return empty
    fk, _ = parse_ref(file_key, "")
    found = _walk_assets(nodes_json)

    # Real source images — cache-first by imageRef. Only uncached refs trigger the
    # (Tier-1) URL-map fetch + download.
    images: list[dict] = []
    failures: list[str] = []
    refs = list(found["image_refs"])[:MAX_IMAGES]
    uncached_refs = []
    for ref in refs:
        hit = (None if refresh else (_cache_glob(fk, f"images/{re.sub(r'[^A-Za-z0-9]', '_', ref)}.*") or [None])[0])
        if hit:
            images.append({"ref": ref, "bytes": hit.read_bytes(), "ext": hit.suffix.lstrip(".") or "png"})
        else:
            uncached_refs.append(ref)
    if uncached_refs:
        if url_map is None:
            url_map = await file_image_fill_urls(file_key)
        missing = [r for r in uncached_refs if not url_map.get(r)]
        failures.extend(missing)
        downloaded = await _download_many([(r, url_map[r]) for r in uncached_refs if url_map.get(r)])
        for ref in uncached_refs:
            blob = downloaded.get(ref)
            if blob and len(blob) <= MAX_ASSET_BYTES:
                ext = _img_ext(blob)
                _cache_write_bytes(fk, f"images/{re.sub(r'[^A-Za-z0-9]', '_', ref)}.{ext}", blob)
                images.append({"ref": ref, "bytes": blob, "ext": ext})
            elif ref not in missing:
                failures.append(ref)

    # Vector icons -> SVG — cache-first by node id.
    icons: list[dict] = []
    uncached_ids = []
    for vid in found["vector_ids"][:MAX_ICONS]:
        c = None if refresh else _cache_read_bytes(fk, f"svg/{re.sub(r'[^A-Za-z0-9]', '_', vid)}.svg")
        if c:
            icons.append({"node_id": vid, "bytes": c})
        else:
            uncached_ids.append(vid)
    if uncached_ids:
        svgmap = await export_node_images(file_key, uncached_ids, fmt="svg")
        for nid, blob in svgmap.items():
            if blob and len(blob) <= MAX_ASSET_BYTES:
                _cache_write_bytes(fk, f"svg/{re.sub(r'[^A-Za-z0-9]', '_', nid)}.svg", blob)
                icons.append({"node_id": nid, "bytes": blob})

    gradients = [
        {
            "node_id": g["node_id"], "name": g.get("name"),
            "type": g["paint"].get("type"), "css": gradient_to_css(g["paint"]),
            "stops": [
                {"color": _rgba(s.get("color") or {}), "position": round(s.get("position", 0) or 0, 4)}
                for s in (g["paint"].get("gradientStops") or [])
            ],
        }
        for g in found["gradients"]
    ]

    return {
        "images": images, "icons": icons, "gradients": gradients,
        "fonts": found["fonts"], "image_failures": failures,
        "counts": {
            "images": len(images), "icons": len(icons),
            "gradients": len(gradients), "image_failures": len(failures),
        },
    }

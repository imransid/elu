"""
AutoPP — visuals (ported from autoPP/content.py image helpers).

  IMAGE_SOURCE="card"   -> branded hook-card rendered locally with Pillow
  IMAGE_SOURCE="pexels" -> public stock-photo downloaded from Pexels (free key)
  IMAGE_SOURCE="none"   -> text-only

Pillow rendering is CPU-bound and blocking, and the Pexels download uses httpx
async — both are kept off the event loop's critical path (Pillow via
``asyncio.to_thread``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import textwrap

import httpx

from workers.autopp import profile

log = logging.getLogger("eluinstnt.autopp.images")


# --------------------------------------------------------------------------- #
# Branded hook-card (Pillow)
# --------------------------------------------------------------------------- #
def _hook_line(text: str) -> str:
    """First non-empty line of the post = the hook (used on the card)."""
    for line in text.splitlines():
        if line.strip():
            return line.strip().strip('"“”')
    return profile.BUSINESS["tagline"]


def _load_font(size: int):
    from PIL import ImageFont
    for path in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial Bold.ttf",
        "/System/Library/Fonts/SFNS.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


def _render_card(post_text: str, out_dir: str) -> str | None:
    """Render the hook on Bolt Fusion's brand colours (blocking; run in a thread)."""
    try:
        from PIL import Image, ImageDraw
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "post_image.jpg")
        W = H = 1200
        navy, gold, white, muted = (profile.BRAND[k] for k in ("navy", "gold", "white", "muted"))

        img = Image.new("RGB", (W, H), navy)
        d = ImageDraw.Draw(img)

        # gold accent bar top-left
        d.rectangle([90, 150, 230, 162], fill=gold)

        hook = _hook_line(post_text)
        font = _load_font(70)
        lines = (textwrap.wrap(hook, width=20) or [hook])[:6]
        y = 230
        for line in lines:
            d.text((90, y), line, font=font, fill=white)
            y += 92

        d.text((90, H - 170), profile.BUSINESS["name"].upper(),
               font=_load_font(40), fill=gold)
        d.text((90, H - 110), "boltfusiontech.com  ·  Ship dependable products faster.",
               font=_load_font(30), fill=muted)

        img.save(path, "JPEG", quality=90)
        return path
    except Exception as e:  # noqa: BLE001
        log.warning("[autopp.images] card render failed (%s); text-only.", e)
        return None


async def make_hook_card(post_text: str, out_dir: str) -> str | None:
    return await asyncio.to_thread(_render_card, post_text, out_dir)


# --------------------------------------------------------------------------- #
# Pexels stock photo
# --------------------------------------------------------------------------- #
def _image_query(topic: str) -> str:
    t = topic.lower()
    if "rag" in t or "search" in t:        return "developer working laptop code"
    if "integration" in t or "api" in t:   return "software developer screen code"
    if "reliab" in t or "monitor" in t:    return "engineers team computers office"
    if "mvp" in t or "scop" in t:          return "startup founders whiteboard planning"
    if "design" in t or "ux" in t:         return "designer working laptop candid"
    if "offshore" in t or "team" in t:     return "diverse software team meeting candid"
    if "factory" in t or "iiot" in t:      return "engineer factory laptop"
    if "fintech" in t or "trading" in t:   return "person using finance app phone"
    return "software engineers working candid office"


async def build_image_url(topic: str) -> str | None:
    """Public stock-photo URL (Pexels) — only used when IMAGE_SOURCE='pexels'."""
    if profile.IMAGE_SOURCE != "pexels" or not profile.PEXELS_API_KEY:
        return None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(
                "https://api.pexels.com/v1/search",
                headers={"Authorization": profile.PEXELS_API_KEY},
                params={"query": _image_query(topic), "per_page": 1,
                        "orientation": "landscape", "size": "large"},
            )
            r.raise_for_status()
            photos = r.json().get("photos", [])
            if not photos:
                return None
            return photos[0]["src"].get("landscape") or photos[0]["src"].get("large")
    except Exception as e:  # noqa: BLE001
        log.warning("[autopp.images] Pexels lookup failed (%s).", e)
        return None


async def generate_image(topic: str, out_dir: str, post_text: str = "",
                         url: str | None = None) -> str | None:
    """Local image file per IMAGE_SOURCE. Returns path or None (text-only)."""
    if profile.IMAGE_SOURCE == "none":
        return None
    if profile.IMAGE_SOURCE == "card":
        return await make_hook_card(post_text, out_dir)
    # pexels: download the public URL
    url = url or await build_image_url(topic)
    if not url:
        return None
    try:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "post_image.jpg")
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
            r = await client.get(url)
            r.raise_for_status()
            await asyncio.to_thread(_write_bytes, path, r.content)
        return path
    except Exception as e:  # noqa: BLE001
        log.warning("[autopp.images] image download failed (%s); text-only.", e)
        return None


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)

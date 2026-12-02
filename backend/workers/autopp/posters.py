"""
AutoPP — pluggable posting back-ends (ported from autoPP/posters.py).

Choose with the ``autopp_post_mode`` DB setting (seeded from POST_MODE in .env):

  draft     -> writes a review file you approve & post manually   (safe default)
  make      -> sends the post to a Make.com webhook (free, automatic)
  ayrshare  -> posts via the Ayrshare API (paid, holds approvals)
  official  -> posts via LinkedIn + Meta Graph APIs directly      (needs approval)

The original module printed results; here each backend RETURNS a result dict so
the engine can persist an accurate status:

    {"status": "sent" | "draft" | "failed", "detail": str, "error": str | None}

HTTP uses the repo's async stack (httpx). LinkedIn/Meta calls are kept as the
original REST flows.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os

import httpx

from workers.autopp import db_settings, oauth, profile

log = logging.getLogger("eluinstnt.autopp.posters")


def _ok(status: str, detail: str) -> dict:
    return {"status": status, "detail": detail, "error": None}


def _fail(detail: str) -> dict:
    return {"status": "failed", "detail": detail, "error": detail}


# --------------------------------------------------------------------------- #
# DRAFT  — the safe default. No API approval, no ban risk.
# --------------------------------------------------------------------------- #
async def post_draft(text: str, image_path: str | None, image_url: str | None = None) -> dict:
    out_dir = profile.OUTPUT_DIR
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "post_to_review.txt")
    img = image_path or "(none — text only)"
    body = (
        "=== READY TO POST — review, then publish on LinkedIn + Facebook ===\n\n"
        f"{text}\n\n"
        f"Image: {img}\n"
    )
    await asyncio.to_thread(_write_text, path, body)
    log.info("[autopp] draft saved -> %s", path)
    return _ok("draft", f"Draft saved to {path}")


def _write_text(path: str, body: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)


# --------------------------------------------------------------------------- #
# WEBHOOK — free/automatic via an incoming webhook (Make.com, Zapier, n8n, ...)
#
# Make's "Custom webhook" and Zapier's "Catch Hook" both accept the SAME thing:
# an HTTP POST with a small JSON body, whose fields they auto-parse and map into
# a downstream "post to LinkedIn Company Page" step. So one sender serves both —
# only the stored URL (and the friendly label) differ.
# --------------------------------------------------------------------------- #
# Cap the inline image so we never blow past a webhook's payload limit (Zapier's
# Catch Hook is ~2 MB; base64 inflates by ~4/3, so ~1 MB of raw image is the ceiling).
_MAX_INLINE_IMAGE_BYTES = 1_000_000
_IMAGE_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _image_b64(path: str | None) -> tuple[str | None, str | None]:
    """(base64, mime) for a small local image, or (None, None). Used so a rendered
    hook-card image (a LOCAL file the webhook can't fetch) can still ride along in the
    payload for a Make/Zapier scenario to attach. Skipped when too large or missing."""
    try:
        if not path or not os.path.exists(path):
            return None, None
        size = os.path.getsize(path)
        if size <= 0 or size > _MAX_INLINE_IMAGE_BYTES:
            if size > _MAX_INLINE_IMAGE_BYTES:
                log.info("[autopp] webhook image too large to inline (%d bytes) — sending text only.", size)
            return None, None
        with open(path, "rb") as f:
            data = f.read()
        mime = _IMAGE_MIME.get(os.path.splitext(path)[1].lower(), "image/jpeg")
        return base64.b64encode(data).decode("ascii"), mime
    except Exception as e:  # noqa: BLE001 — image is optional, never fail the post over it
        log.info("[autopp] webhook image encode skipped: %s", e)
        return None, None


async def _post_via_webhook(text: str, image_path: str | None, image_url: str | None,
                            webhook: str, label: str) -> dict:
    if not webhook:
        return _fail(f"{label} skipped: no {label} webhook configured (set it in AutoPP settings).")
    payload: dict = {"text": text, "imageUrl": image_url or ""}
    # Prefer a public URL (Pexels). Otherwise inline the rendered image as base64 so a
    # Make/Zapier scenario can still attach it — a local path is useless to the webhook.
    if not (image_url or "").strip():
        b64, mime = await asyncio.to_thread(_image_b64, image_path)
        if b64:
            payload["imageBase64"] = b64
            payload["imageMime"] = mime
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(webhook, json=payload)
        if r.is_success:
            return _ok("sent", f"Sent to {label} webhook ({r.status_code}).")
        return _fail(f"{label} webhook error {r.status_code}: {r.text[:200]}")
    except Exception as e:  # noqa: BLE001
        return _fail(f"{label} webhook failed: {e}")


async def post_make(text: str, image_path: str | None, image_url: str | None = None) -> dict:
    webhook = await db_settings.make_webhook_url()
    return await _post_via_webhook(text, image_path, image_url, webhook, "Make.com")


async def post_zapier(text: str, image_path: str | None, image_url: str | None = None) -> dict:
    webhook = await db_settings.zapier_webhook_url()
    return await _post_via_webhook(text, image_path, image_url, webhook, "Zapier")


# --------------------------------------------------------------------------- #
# AYRSHARE — paid third-party path
# --------------------------------------------------------------------------- #
async def post_ayrshare(text: str, image_path: str | None, image_url: str | None = None) -> dict:
    if not profile.AYRSHARE_API_KEY:
        return _fail("Ayrshare skipped: no AYRSHARE_API_KEY configured.")
    headers = {
        "Authorization": f"Bearer {profile.AYRSHARE_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict = {"post": text, "platforms": ["linkedin", "facebook"]}
    if image_url:
        payload["mediaUrls"] = [image_url]
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post("https://api.ayrshare.com/api/post",
                                  headers=headers, json=payload)
            # If the image URL was rejected, retry text-only.
            if not r.is_success and image_url and r.status_code in (400, 403):
                payload.pop("mediaUrls", None)
                r = await client.post("https://api.ayrshare.com/api/post",
                                      headers=headers, json=payload)
        if r.is_success:
            return _ok("sent", f"Ayrshare posted: {r.json()}")
        return _fail(f"Ayrshare error {r.status_code}: {r.text[:200]}")
    except Exception as e:  # noqa: BLE001
        return _fail(f"Ayrshare failed: {e}")


# --------------------------------------------------------------------------- #
# OFFICIAL — LinkedIn (profile or company page) + Facebook Page
#
# Credentials come from the in-app "Connections" (OAuth login) via
# ``oauth.*_publish_creds()``, falling back to the legacy ``.env`` values, so an
# existing install keeps working and a freshly-connected account just works.
# --------------------------------------------------------------------------- #
def _li_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "LinkedIn-Version": profile.LI_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }


async def _linkedin_upload_image(client: httpx.AsyncClient, path: str,
                                 token: str, owner_urn: str) -> str | None:
    init = await client.post(
        "https://api.linkedin.com/rest/images?action=initializeUpload",
        headers=_li_headers(token),
        json={"initializeUploadRequest": {"owner": owner_urn}}, timeout=60,
    )
    init.raise_for_status()
    value = init.json()["value"]
    data = await asyncio.to_thread(_read_bytes, path)
    up = await client.put(value["uploadUrl"],
                          headers={"Authorization": f"Bearer {token}"},
                          content=data, timeout=120)
    up.raise_for_status()
    return value["image"]


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


async def _post_linkedin(client: httpx.AsyncClient, text: str, image_path: str | None) -> str:
    creds = await oauth.linkedin_publish_creds()
    token = creds["token"]
    author = creds["author_urn"]
    if not (token and author):
        return "LinkedIn skipped (not connected — connect it in AutoPP settings)."
    body: dict = {
        "author": author,
        "commentary": text,
        "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED",
                         "targetEntities": [], "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    if image_path:
        try:
            urn = await _linkedin_upload_image(client, image_path, token, author)
            body["content"] = {"media": {"id": urn, "altText": "Post image"}}
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] LinkedIn image upload failed (%s); text-only.", e)
    r = await client.post("https://api.linkedin.com/rest/posts",
                          headers=_li_headers(token), json=body, timeout=60)
    if r.status_code == 201:
        return f"LinkedIn posted ({creds['target_type']}): {r.headers.get('x-restli-id')}"
    return f"LinkedIn error {r.status_code}: {r.text[:200]}"


async def _post_facebook(client: httpx.AsyncClient, text: str, image_path: str | None) -> str:
    creds = await oauth.facebook_publish_creds()
    page_id = creds["page_id"]
    page_token = creds["page_token"]
    if not (page_id and page_token):
        return "Facebook skipped (not connected — connect a Page in AutoPP settings)."
    base = f"https://graph.facebook.com/{profile.FB_VERSION}/{page_id}"
    if image_path:
        data = await asyncio.to_thread(_read_bytes, image_path)
        r = await client.post(f"{base}/photos",
                              data={"message": text, "access_token": page_token},
                              files={"source": ("post_image.jpg", data, "image/jpeg")},
                              timeout=120)
    else:
        r = await client.post(f"{base}/feed",
                              data={"message": text, "access_token": page_token},
                              timeout=60)
    if r.is_success:
        return f"Facebook posted: {r.json()}"
    return f"Facebook error {r.status_code}: {r.text[:200]}"


async def post_official(text: str, image_path: str | None, image_url: str | None = None) -> dict:
    results: list[str] = []
    any_ok = False
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            li = await _post_linkedin(client, text, image_path)
            fb = await _post_facebook(client, text, image_path)
        results = [li, fb]
        any_ok = ("posted" in li) or ("posted" in fb)
    except Exception as e:  # noqa: BLE001
        return _fail(f"Official publish failed: {e}")
    detail = " | ".join(results)
    return _ok("sent", detail) if any_ok else _fail(detail)


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
_BACKENDS = {
    "draft": post_draft,
    "make": post_make,
    "zapier": post_zapier,
    "ayrshare": post_ayrshare,
    "official": post_official,
}


async def post(mode: str, text: str, image_path: str | None,
               image_url: str | None = None) -> dict:
    backend = _BACKENDS.get(mode, post_draft)
    return await backend(text, image_path, image_url)

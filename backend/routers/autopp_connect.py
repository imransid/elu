"""
AutoPP — social "Connections" API (prefix ``/api/autopp/connect``).

Drives the Make.com-style OAuth login so a user can connect LinkedIn + Facebook
from the app and let the ``official`` post mode publish directly. The OAuth
handshake itself lives in :mod:`workers.autopp.oauth`; this router only exposes
the HTTP surface:

  GET  /status                       — connection status for both providers
  POST /linkedin/config              — save LinkedIn Client ID / Secret / scope
  GET  /linkedin/start               — 302 to LinkedIn's consent screen
  GET  /linkedin/callback            — OAuth redirect target (closes the popup)
  GET  /linkedin/targets             — profile + admin'd company pages
  POST /linkedin/target              — choose profile vs a company page
  POST /linkedin/disconnect

  POST /facebook/config              — save Facebook App ID / Secret / scope
  GET  /facebook/start               — 302 to Facebook's consent screen
  GET  /facebook/callback            — OAuth redirect target (closes the popup)
  GET  /facebook/pages               — Pages the user manages
  POST /facebook/page                — choose the Page to post to
  POST /facebook/disconnect

The callback endpoints are opened in a popup window by the frontend; they return
a tiny self-closing HTML page so the user lands back in the app.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from workers.autopp import oauth

log = logging.getLogger("eluinstnt.routers.autopp_connect")

router = APIRouter(prefix="/api/autopp/connect", tags=["autopp-connect"])


# --------------------------------------------------------------------------- #
# Request bodies
# --------------------------------------------------------------------------- #
class LinkedInConfig(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None  # only stored when a non-empty value is sent
    scope: str | None = None
    redirect_base: str | None = None


class FacebookConfig(BaseModel):
    app_id: str | None = None
    app_secret: str | None = None  # only stored when a non-empty value is sent
    scope: str | None = None
    redirect_base: str | None = None


class LinkedInTarget(BaseModel):
    type: str = "person"
    org_id: str | None = None
    urn: str | None = None
    name: str | None = None


class FacebookPage(BaseModel):
    page_id: str


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _close_page(message: str) -> HTMLResponse:
    """A minimal HTML page that reports the result and closes the OAuth popup."""
    safe = message.replace("<", "&lt;").replace(">", "&gt;")
    html = (
        "<!doctype html><html><head><meta charset='utf-8'><title>AutoPP</title>"
        "<style>body{font-family:system-ui,sans-serif;background:#0d1b2a;color:#f5f7fa;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
        "div{max-width:420px;text-align:center;padding:24px;line-height:1.6}"
        "</style></head><body><div>"
        f"<p>{safe}</p><p style='color:#94a3b8;font-size:13px'>You can close this window.</p>"
        "</div><script>try{window.close();}catch(e){}"
        "setTimeout(function(){try{window.close();}catch(e){}},1500);</script>"
        "</body></html>"
    )
    return HTMLResponse(html)


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #
@router.get("/status")
async def connect_status() -> dict:
    return await oauth.status()


# --------------------------------------------------------------------------- #
# LinkedIn
# --------------------------------------------------------------------------- #
@router.post("/linkedin/config")
async def linkedin_config(body: LinkedInConfig) -> dict:
    if body.client_id is not None:
        await oauth.set_setting("linkedin_client_id", body.client_id.strip())
    # Only overwrite the secret when the user actually typed one (blank = keep).
    if body.client_secret:
        await oauth.set_setting("linkedin_client_secret", body.client_secret.strip())
    if body.scope is not None:
        await oauth.set_setting("linkedin_scope", body.scope.strip())
    if body.redirect_base is not None:
        await oauth.set_setting("oauth_redirect_base", body.redirect_base.strip())
    return await oauth.status()


@router.get("/linkedin/start")
async def linkedin_start():
    try:
        url = await oauth.linkedin_authorize_url()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url)


@router.get("/linkedin/callback")
async def linkedin_callback(code: str = "", state: str = "",
                            error: str = "", error_description: str = ""):
    if error:
        return _close_page(f"LinkedIn connection cancelled: {error_description or error}")
    try:
        await oauth.linkedin_handle_callback(code, state)
        return _close_page("LinkedIn connected.")
    except Exception as e:  # noqa: BLE001
        log.warning("[autopp] LinkedIn callback failed: %s", e)
        return _close_page(f"LinkedIn connection failed: {e}")


@router.get("/linkedin/targets")
async def linkedin_targets() -> dict:
    return {"targets": await oauth.linkedin_targets()}


@router.post("/linkedin/target")
async def linkedin_target(body: LinkedInTarget) -> dict:
    try:
        await oauth.linkedin_set_target(body.type, body.org_id, body.urn, body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await oauth.status()


@router.post("/linkedin/disconnect")
async def linkedin_disconnect() -> dict:
    await oauth.linkedin_disconnect()
    return await oauth.status()


# --------------------------------------------------------------------------- #
# Facebook
# --------------------------------------------------------------------------- #
@router.post("/facebook/config")
async def facebook_config(body: FacebookConfig) -> dict:
    if body.app_id is not None:
        await oauth.set_setting("facebook_app_id", body.app_id.strip())
    if body.app_secret:
        await oauth.set_setting("facebook_app_secret", body.app_secret.strip())
    if body.scope is not None:
        await oauth.set_setting("facebook_scope", body.scope.strip())
    if body.redirect_base is not None:
        await oauth.set_setting("oauth_redirect_base", body.redirect_base.strip())
    return await oauth.status()


@router.get("/facebook/start")
async def facebook_start():
    try:
        url = await oauth.facebook_authorize_url()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url)


@router.get("/facebook/callback")
async def facebook_callback(code: str = "", state: str = "",
                            error: str = "", error_reason: str = "",
                            error_description: str = ""):
    if error:
        return _close_page(f"Facebook connection cancelled: {error_description or error_reason or error}")
    try:
        await oauth.facebook_handle_callback(code, state)
        return _close_page("Facebook connected. Pick a Page in the app.")
    except Exception as e:  # noqa: BLE001
        log.warning("[autopp] Facebook callback failed: %s", e)
        return _close_page(f"Facebook connection failed: {e}")


@router.get("/facebook/pages")
async def facebook_pages() -> dict:
    try:
        return {"pages": await oauth.facebook_pages()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/facebook/page")
async def facebook_page(body: FacebookPage) -> dict:
    try:
        await oauth.facebook_select_page(body.page_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await oauth.status()


@router.post("/facebook/disconnect")
async def facebook_disconnect() -> dict:
    await oauth.facebook_disconnect()
    return await oauth.status()

"""
AutoPP — social "Connections" (Make.com-style OAuth login for LinkedIn + Meta).

This is the glue that lets a user *connect* their LinkedIn and Facebook accounts
from the app UI (instead of hand-editing ``.env``) so the ``official`` post mode
in :mod:`workers.autopp.posters` can publish directly.

What lives here
---------------
* Per-provider OAuth flows — build the authorize URL, exchange the ``?code`` on
  the callback for an access token, and discover what the user can post as
  (their personal LinkedIn URN, the LinkedIn company pages they administer, and
  the Facebook Pages they manage).
* A tiny settings layer over the shared ``settings`` table. Secrets (app secret,
  access tokens, page tokens) are encrypted at rest via :mod:`security`; the
  non-secret connection metadata (display names, chosen target, scopes) is
  stored as plain JSON. The keys are registered in
  ``security.SECRET_SETTING_KEYS`` so a DB backup never leaks a usable token.
* ``*_publish_creds()`` resolvers used by the poster: the UI-connected account
  wins, then the legacy ``.env`` values, so existing installs keep working.

What this module does NOT do
----------------------------
You still need a developer app on each platform (LinkedIn Developer Portal /
Meta for Developers) to obtain a Client ID + Secret, register the redirect URI
shown in the UI, and — for some scopes — pass the platform's app review. This
module just drives the OAuth handshake against *your* app.
"""

from __future__ import annotations

import logging
import os
import secrets as _secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from security import decrypt_secret, encrypt_secret
from workers.autopp import db_settings, profile

log = logging.getLogger("eluinstnt.autopp.oauth")

# --------------------------------------------------------------------------- #
# Endpoints & defaults
# --------------------------------------------------------------------------- #
LINKEDIN_AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
LINKEDIN_TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
LINKEDIN_USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
LINKEDIN_ORG_ACLS_URL = "https://api.linkedin.com/v2/organizationalEntityAcls"

FB_DIALOG_URL = "https://www.facebook.com/{version}/dialog/oauth"
FB_GRAPH_URL = "https://graph.facebook.com/{version}"

# Personal-profile posting only needs ``w_member_social``. Company-page posting
# additionally needs the Community Management API scopes
# (``r_organization_admin w_organization_social``) — which require that product
# to be approved on your LinkedIn app, so they are NOT requested by default.
DEFAULT_LINKEDIN_SCOPE = "openid profile email w_member_social"
DEFAULT_FACEBOOK_SCOPE = "pages_show_list,pages_manage_posts,pages_read_engagement"

DEFAULT_REDIRECT_BASE = "http://localhost:8000"

# settings.key -> whether the value is a secret (encrypted at rest).
_SECRET_KEYS = {
    "linkedin_client_secret",
    "linkedin_access_token",
    "facebook_app_secret",
    "facebook_user_token",
    "facebook_page_token",
}


# --------------------------------------------------------------------------- #
# Settings helpers (transparent encrypt/decrypt for secret keys)
# --------------------------------------------------------------------------- #
async def get_setting(key: str, default=None):
    """Read a connection setting, decrypting secret keys transparently."""
    val = await db_settings.get(key)
    if val is None or val == "":
        return default
    if key in _SECRET_KEYS:
        return decrypt_secret(val) or default
    return val


async def set_setting(key: str, value) -> None:
    """Write a connection setting, encrypting secret keys at rest."""
    if key in _SECRET_KEYS:
        value = encrypt_secret((value or "").strip() if isinstance(value, str) else value)
    await db_settings.set(key, value)


async def redirect_uri(provider: str) -> str:
    """The OAuth redirect URI the user must register in their developer app."""
    base = (await get_setting("oauth_redirect_base")) or DEFAULT_REDIRECT_BASE
    return f"{str(base).rstrip('/')}/api/autopp/connect/{provider}/callback"


def _new_state() -> str:
    return _secrets.token_urlsafe(24)


# --------------------------------------------------------------------------- #
# App-level LinkedIn credentials (the "one central app" / Option B path)
# --------------------------------------------------------------------------- #
# If LINKEDIN_CLIENT_ID / LINKEDIN_CLIENT_SECRET are set in the environment
# (.env), the app owns ONE registered LinkedIn app and every user just does the
# login popup — no per-user credential paste. When they're absent we fall back
# to the credentials the user saved in the UI (the classic BYO flow), so both
# paths keep working. A user login can never yield these; they identify the
# registered app and must be created once in the LinkedIn Developer Portal.
_LI_ENV_CLIENT_ID = "LINKEDIN_CLIENT_ID"
_LI_ENV_CLIENT_SECRET = "LINKEDIN_CLIENT_SECRET"


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _linkedin_app_managed() -> bool:
    """True when the app supplies BOTH LinkedIn credentials via env, so the UI
    can hide the credential form and offer a one-click connect."""
    return bool(_env(_LI_ENV_CLIENT_ID) and _env(_LI_ENV_CLIENT_SECRET))


# Resolve id + secret from the SAME source (all-or-nothing): env only when the
# full pair is present, otherwise the UI-saved BYO settings. This avoids ever
# pairing an env id with a settings secret (or vice-versa) from a different app,
# which would fail the token exchange in a confusing way.
async def _linkedin_client_id():
    if _linkedin_app_managed():
        return _env(_LI_ENV_CLIENT_ID)
    return await get_setting("linkedin_client_id")


async def _linkedin_client_secret():
    if _linkedin_app_managed():
        return _env(_LI_ENV_CLIENT_SECRET)
    return await get_setting("linkedin_client_secret")


# --------------------------------------------------------------------------- #
# LinkedIn
# --------------------------------------------------------------------------- #
async def linkedin_authorize_url() -> str:
    client_id = await _linkedin_client_id()
    if not client_id:
        raise ValueError("Set the LinkedIn Client ID (and Secret) first.")
    scope = (await get_setting("linkedin_scope")) or DEFAULT_LINKEDIN_SCOPE
    state = _new_state()
    await set_setting("linkedin_oauth_state", state)
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": await redirect_uri("linkedin"),
        "state": state,
        "scope": scope,
    }
    return f"{LINKEDIN_AUTH_URL}?{urlencode(params)}"


async def linkedin_handle_callback(code: str, state: str) -> None:
    expected = await get_setting("linkedin_oauth_state")
    if not expected or state != expected:
        raise ValueError("OAuth state mismatch — please retry the connection.")
    await set_setting("linkedin_oauth_state", "")

    client_id = await _linkedin_client_id()
    client_secret = await _linkedin_client_secret()
    if not (client_id and client_secret):
        raise ValueError("LinkedIn Client ID/Secret missing.")

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": await redirect_uri("linkedin"),
        "client_id": client_id,
        "client_secret": client_secret,
    }
    async with httpx.AsyncClient(timeout=60) as client:
        tok = await client.post(
            LINKEDIN_TOKEN_URL, data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if not tok.is_success:
            raise ValueError(f"Token exchange failed ({tok.status_code}): {tok.text[:200]}")
        payload = tok.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise ValueError("LinkedIn did not return an access token.")
        await set_setting("linkedin_access_token", access_token)
        # Track expiry so the UI can prompt a reconnect before the ~60-day
        # token silently dies (self-serve apps don't get refresh tokens).
        try:
            ttl = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError):
            ttl = 0
        if ttl > 0:
            exp = datetime.now(timezone.utc) + timedelta(seconds=ttl)
            await set_setting("linkedin_token_expires_at", exp.isoformat())
        else:
            await set_setting("linkedin_token_expires_at", "")

        # Identify the member so we can post as them and show a friendly name.
        try:
            me = await client.get(
                LINKEDIN_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if me.is_success:
                info = me.json()
                sub = info.get("sub")
                if sub:
                    await set_setting("linkedin_member_urn", f"urn:li:person:{sub}")
                await set_setting("linkedin_member_name", info.get("name") or "LinkedIn member")
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] LinkedIn userinfo failed: %s", e)

    # Default to posting on the personal profile until the user picks a page.
    if not await get_setting("linkedin_target_type"):
        await set_setting("linkedin_target_type", "person")


async def linkedin_targets() -> list[dict]:
    """Where the connected user can post: their profile + any admin'd company pages."""
    token = await get_setting("linkedin_access_token")
    if not token:
        return []
    targets: list[dict] = []
    member_urn = await get_setting("linkedin_member_urn")
    if member_urn:
        targets.append({
            "type": "person",
            "urn": member_urn,
            "org_id": None,
            "name": await get_setting("linkedin_member_name") or "My profile",
        })

    # Company pages the user administers — needs the r_organization_admin scope;
    # absent that, the call 403s and we simply offer the personal profile only.
    try:
        params = {
            "q": "roleAssignee",
            "role": "ADMINISTRATOR",
            "state": "APPROVED",
            "projection": "(elements*(organizationalTarget~(id,localizedName)))",
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Restli-Protocol-Version": "2.0.0",
        }
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.get(LINKEDIN_ORG_ACLS_URL, params=params, headers=headers)
        if r.is_success:
            for el in r.json().get("elements", []):
                org_urn = el.get("organizationalTarget", "")
                decorated = el.get("organizationalTarget~", {}) or {}
                org_id = str(decorated.get("id") or org_urn.rsplit(":", 1)[-1])
                if not org_id:
                    continue
                targets.append({
                    "type": "organization",
                    "urn": f"urn:li:organization:{org_id}",
                    "org_id": org_id,
                    "name": decorated.get("localizedName") or f"Company page {org_id}",
                })
        else:
            log.info("[autopp] LinkedIn org pages unavailable (%s) — personal only.",
                     r.status_code)
    except Exception as e:  # noqa: BLE001
        log.info("[autopp] LinkedIn org lookup skipped: %s", e)
    return targets


async def linkedin_set_target(target_type: str, org_id: str | None,
                              urn: str | None, name: str | None) -> None:
    target_type = (target_type or "person").strip().lower()
    if target_type not in ("person", "organization"):
        raise ValueError("target_type must be 'person' or 'organization'.")
    await set_setting("linkedin_target_type", target_type)
    if target_type == "organization":
        if not org_id:
            raise ValueError("org_id is required for a company page.")
        await set_setting("linkedin_org_id", str(org_id))
        await set_setting("linkedin_org_name", name or f"Company page {org_id}")
    else:
        await set_setting("linkedin_org_id", "")
        await set_setting("linkedin_org_name", "")


async def linkedin_disconnect() -> None:
    for key in ("linkedin_access_token", "linkedin_member_urn", "linkedin_member_name",
                "linkedin_target_type", "linkedin_org_id", "linkedin_org_name",
                "linkedin_oauth_state", "linkedin_token_expires_at"):
        await set_setting(key, "")


async def linkedin_publish_creds() -> dict:
    """Effective LinkedIn posting credentials: UI-connected account wins, then .env."""
    token = await get_setting("linkedin_access_token") or profile.LI_TOKEN
    target_type = await get_setting("linkedin_target_type")
    org_id = await get_setting("linkedin_org_id") or profile.LI_ORG_ID
    member_urn = await get_setting("linkedin_member_urn")

    if not target_type:
        target_type = "organization" if org_id else "person"

    if target_type == "organization" and org_id:
        author = f"urn:li:organization:{org_id}"
    else:
        author = member_urn  # urn:li:person:...
    return {"token": token, "author_urn": author, "target_type": target_type}


# --------------------------------------------------------------------------- #
# Facebook (Pages only — Meta no longer allows personal-profile publishing)
# --------------------------------------------------------------------------- #
def _fb_graph() -> str:
    return FB_GRAPH_URL.format(version=profile.FB_VERSION)


async def facebook_authorize_url() -> str:
    app_id = await get_setting("facebook_app_id")
    if not app_id:
        raise ValueError("Set the Facebook App ID (and Secret) first.")
    scope = (await get_setting("facebook_scope")) or DEFAULT_FACEBOOK_SCOPE
    state = _new_state()
    await set_setting("facebook_oauth_state", state)
    params = {
        "client_id": app_id,
        "redirect_uri": await redirect_uri("facebook"),
        "state": state,
        "scope": scope,
        "response_type": "code",
    }
    return f"{FB_DIALOG_URL.format(version=profile.FB_VERSION)}?{urlencode(params)}"


async def facebook_handle_callback(code: str, state: str) -> None:
    expected = await get_setting("facebook_oauth_state")
    if not expected or state != expected:
        raise ValueError("OAuth state mismatch — please retry the connection.")
    await set_setting("facebook_oauth_state", "")

    app_id = await get_setting("facebook_app_id")
    app_secret = await get_setting("facebook_app_secret")
    if not (app_id and app_secret):
        raise ValueError("Facebook App ID/Secret missing.")

    graph = _fb_graph()
    async with httpx.AsyncClient(timeout=60) as client:
        # 1) code -> short-lived user token
        r = await client.get(f"{graph}/oauth/access_token", params={
            "client_id": app_id,
            "redirect_uri": await redirect_uri("facebook"),
            "client_secret": app_secret,
            "code": code,
        })
        if not r.is_success:
            raise ValueError(f"Token exchange failed ({r.status_code}): {r.text[:200]}")
        short_token = r.json().get("access_token")
        if not short_token:
            raise ValueError("Facebook did not return an access token.")

        # 2) short-lived -> long-lived user token (page tokens derived from it
        #    are effectively non-expiring).
        long_token = short_token
        try:
            r2 = await client.get(f"{graph}/oauth/access_token", params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": short_token,
            })
            if r2.is_success:
                long_token = r2.json().get("access_token") or short_token
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] Facebook long-lived exchange failed: %s", e)

    await set_setting("facebook_user_token", long_token)


async def facebook_pages() -> list[dict]:
    """Pages the connected user manages (id + name only — tokens stay server-side)."""
    token = await get_setting("facebook_user_token")
    if not token:
        return []
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{_fb_graph()}/me/accounts",
                             params={"access_token": token, "fields": "id,name"})
    if not r.is_success:
        raise ValueError(f"Could not list Pages ({r.status_code}): {r.text[:200]}")
    return [{"id": p.get("id"), "name": p.get("name")} for p in r.json().get("data", [])]


async def facebook_select_page(page_id: str) -> dict:
    """Persist the chosen Page and its (long-lived) Page access token."""
    token = await get_setting("facebook_user_token")
    if not token:
        raise ValueError("Connect Facebook first.")
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{_fb_graph()}/me/accounts",
                             params={"access_token": token, "fields": "id,name,access_token"})
    if not r.is_success:
        raise ValueError(f"Could not load Pages ({r.status_code}): {r.text[:200]}")
    for p in r.json().get("data", []):
        if str(p.get("id")) == str(page_id):
            await set_setting("facebook_page_id", str(p["id"]))
            await set_setting("facebook_page_name", p.get("name") or "")
            await set_setting("facebook_page_token", p.get("access_token") or "")
            return {"page_id": str(p["id"]), "page_name": p.get("name")}
    raise ValueError("That Page is not in your manageable Pages list.")


async def facebook_disconnect() -> None:
    for key in ("facebook_user_token", "facebook_page_id", "facebook_page_name",
                "facebook_page_token", "facebook_oauth_state"):
        await set_setting(key, "")


async def facebook_publish_creds() -> dict:
    """Effective Facebook posting credentials: UI-connected Page wins, then .env."""
    return {
        "page_id": await get_setting("facebook_page_id") or profile.FB_PAGE_ID,
        "page_token": await get_setting("facebook_page_token") or profile.FB_PAGE_TOKEN,
    }


# --------------------------------------------------------------------------- #
# Status (for the UI)
# --------------------------------------------------------------------------- #
async def status() -> dict:
    li_id = await _linkedin_client_id()
    li_secret = await _linkedin_client_secret()
    li_token = await get_setting("linkedin_access_token")
    fb_id = await get_setting("facebook_app_id")
    fb_secret = await get_setting("facebook_app_secret")
    fb_token = await get_setting("facebook_user_token")

    # LinkedIn token expiry -> a friendly "reconnect in N days" for the UI.
    li_exp_iso = await get_setting("linkedin_token_expires_at")
    li_expires_in_days, li_token_expired = None, False
    if li_token and li_exp_iso:
        try:
            exp = datetime.fromisoformat(li_exp_iso)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            secs = (exp - datetime.now(timezone.utc)).total_seconds()
            li_expires_in_days = max(0, int(secs // 86400))
            li_token_expired = secs <= 0
        except (ValueError, TypeError):
            pass

    return {
        "linkedin": {
            "configured": bool(li_id and li_secret),
            "connected": bool(li_token),
            "app_managed": _linkedin_app_managed(),
            "member_name": await get_setting("linkedin_member_name") or None,
            "target_type": await get_setting("linkedin_target_type") or "person",
            "org_name": await get_setting("linkedin_org_name") or None,
            "scope": (await get_setting("linkedin_scope")) or DEFAULT_LINKEDIN_SCOPE,
            "redirect_uri": await redirect_uri("linkedin"),
            "has_client_id": bool(li_id),
            "expires_at": li_exp_iso or None,
            "expires_in_days": li_expires_in_days,
            "token_expired": li_token_expired,
        },
        "facebook": {
            "configured": bool(fb_id and fb_secret),
            "connected": bool(fb_token),
            "page_id": await get_setting("facebook_page_id") or None,
            "page_name": await get_setting("facebook_page_name") or None,
            "redirect_uri": await redirect_uri("facebook"),
            "has_app_id": bool(fb_id),
        },
    }

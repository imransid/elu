"""
CRM Sheet Sync — API router (prefix ``/api/crm``).

Settings + actions for pushing leads into a Google Sheet. The LLM picker for the
``sheet_mapper`` task reuses the shared ``/api/ai-config/sheet_mapper`` endpoints;
this router only owns the sheet link, the (encrypted) service-account JSON, and
the test/sync actions.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from workers import crm_sync
from workers.autopp import db_settings  # generic settings upsert

log = logging.getLogger("eluinstnt.routers.crm")

router = APIRouter(prefix="/api/crm", tags=["crm"])


class CrmConfigPatch(BaseModel):
    sheet_url: str | None = None
    sheet_tab: str | None = None
    service_account_json: str | None = None  # raw JSON text; "" clears it


@router.get("/config")
async def crm_get_config() -> dict:
    return await crm_sync.get_config()


@router.post("/config")
async def crm_set_config(patch: CrmConfigPatch) -> dict:
    if patch.sheet_url is not None:
        url = patch.sheet_url.strip()
        if url and crm_sync.sheet_id_from_url(url) is None:
            raise HTTPException(status_code=400, detail="That doesn't look like a Google Sheet link.")
        await db_settings.set("crm_sheet_url", url)

    if patch.sheet_tab is not None:
        await db_settings.set("crm_sheet_tab", patch.sheet_tab.strip() or "Leads")

    if patch.service_account_json is not None:
        raw = patch.service_account_json.strip()
        if raw:
            try:
                obj = json.loads(raw)
            except Exception:
                raise HTTPException(status_code=400, detail="Credentials must be valid JSON.")
            if obj.get("type") != "service_account" or not obj.get("client_email") or not obj.get("private_key"):
                raise HTTPException(
                    status_code=400,
                    detail="That JSON isn't a Google service-account key (needs type, client_email, private_key).",
                )
            from security import encrypt_secret
            await db_settings.set("google_service_account_json", encrypt_secret(raw))
        else:
            await db_settings.set("google_service_account_json", "")

    return await crm_sync.get_config()


@router.post("/test")
async def crm_test() -> dict:
    return await crm_sync.test_connection()


@router.post("/sync")
async def crm_run_sync() -> dict:
    try:
        return await crm_sync.sync()
    except Exception as e:  # noqa: BLE001
        log.exception("[crm] sync failed")
        raise HTTPException(status_code=500, detail=f"Sync failed: {e}")

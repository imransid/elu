"""
CRM Sheet Sync — push app leads into a Google Sheet (live, via the API).
========================================================================
Writes the app's leads into the user's Bolt-Fusion-style CRM Google Sheet.

How it works
------------
1.  Auth with a Google **service-account** JSON (stored ENCRYPTED in settings).
    The user shares their sheet with the service account's email.
2.  Read the target worksheet's header row + the ``Settings`` tab's dropdown
    lists (Industries, Lead Sources, Services, Statuses, Countries…) so the
    mapping targets the user's ACTUAL allowed values.
3.  The configured ``sheet_mapper`` LLM (Settings → CRM Sheet Sync) classifies
    each lead's Industry / Country / Lead Source / Service Interest into those
    exact dropdown values and writes a one-line Notes summary. Hard data
    (email, phone, website, LinkedIn, company) is copied VERBATIM, never
    invented. Status + Touches + Date are derived deterministically from real
    data. Every LLM field has a deterministic fallback.
4.  Rows are written back preserving the sheet's formula columns (ID, Date
    auto-calc, Days to Follow-up).

gspread is synchronous (blocking HTTP), so every Sheets call runs in a worker
thread via ``asyncio.to_thread`` to keep the event loop free.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Optional

import httpx

from db.connection import execute, fetch_all, fetch_one
from workers import llm_client

log = logging.getLogger("eluinstnt.crm_sync")

_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
_MAPPER_TASK = "sheet_mapper"
_BATCH = 15  # leads per LLM call

# Bundled CRM template used to (re)build the layout in a blank sheet.
_TEMPLATE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "data", "bolt_fusion_crm_template.xlsx"
)
# Leads tab dropdowns → their Settings-tab source range (matches the template).
_LEADS_FIRST_DATA_ROW = 5
_LEADS_LAST_DATA_ROW = 204
_LEADS_DROPDOWNS = [
    # (0-based column, Settings source range)
    (5,  "Settings!$A$3:$A$17"),   # F  Industry
    (6,  "Settings!$G$3:$G$19"),   # G  Country
    (11, "Settings!$B$3:$B$17"),   # L  Lead Source
    (12, "Settings!$C$3:$C$15"),   # M  Service Interest
    (13, "Settings!$D$3:$D$5"),    # N  Priority
    (16, "Settings!$F$3:$F$12"),   # Q  Send Email Template
    (17, "Settings!$E$3:$E$12"),   # R  Status
]
# Columns whose formulas we PRESERVE when (re)building the Leads tab: A=ID,
# B=Date Added, T=Days to Follow-up (1-based).
_LEADS_FORMULA_COLS = (1, 2, 20)

# Data-driven dropdowns whose Settings list we EXTEND with the values the leads
# produce: (ext-list key, Settings column letter, Leads column 0-based).
_DYNAMIC_LISTS = [
    ("industries",  "A", 5),    # Leads F  → Settings A
    ("countries",   "G", 6),    # Leads G  → Settings G
    ("leadsources", "B", 11),   # Leads L  → Settings B
    ("services",    "C", 12),   # Leads M  → Settings C
]

# Shown when the link points to an uploaded Office file instead of a native
# Google Sheet — the Sheets API can't read/write .xlsx, so it must be converted.
_OFFICE_FILE_HINT = (
    "This link is an uploaded Excel (.xlsx) file, not a native Google Sheet, so "
    "the Google Sheets API can't write to it. In Google Drive, open the file and "
    "choose File → Save as Google Sheets, then paste that NEW sheet's link here."
)

# Sheet headers we WRITE (normalized → how we fill them). Everything not listed
# here is PRESERVED (untouched), which protects the ID/Days formula columns and
# any custom columns the user added.
_VALUE_HEADERS = {
    "dateadded", "name", "companyname", "industry", "country", "email",
    "number", "website", "linkedinurl", "leadsource", "serviceinterest",
    "status", "touches", "notes",
    # Newer Bolt Fusion sheet columns the app now populates.
    "jobtitle", "companycity", "entitytype",
    "companylinkedin", "facebookurl", "twitterurl",
}
# Recognized template columns we clear to blank on a (replace-mode) sync because
# the app has no data for them — keeps rows clean instead of half-stale.
# (jobtitle moved out: we now fill it when the lead has a contact title.)
_BLANK_HEADERS = {
    "priority", "dealvalue", "assignername",
    "sendemailtemplate", "nextfollowup",
}
_WRITABLE = _VALUE_HEADERS | _BLANK_HEADERS


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def _pick_ws(worksheets: list, name: str):
    """Find a worksheet by name, case/space-insensitive (gspread is exact-match)."""
    target = (name or "").strip().lower()
    for w in worksheets:
        if (w.title or "").strip().lower() == target:
            return w
    return None


# --------------------------------------------------------------------------- #
# Config (settings table)
# --------------------------------------------------------------------------- #
async def _setting(key: str) -> Optional[str]:
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001
        return None
    if not row or row.get("value") is None:
        return None
    v = row["value"]
    return v.strip() if isinstance(v, str) else str(v)


async def get_credentials() -> Optional[dict]:
    """Decrypt + parse the service-account JSON, or None if not set/invalid."""
    raw = await _setting("google_service_account_json")
    if not raw:
        return None
    from security import decrypt_secret
    dec = decrypt_secret(raw)
    if not dec:
        return None
    try:
        return json.loads(dec)
    except Exception:  # noqa: BLE001
        return None


async def get_config() -> dict:
    creds = await get_credentials()
    cfg = await llm_client.get_task_config(_MAPPER_TASK)
    provider = cfg["provider"]
    model = (cfg["claude_model"] if provider == "claude"
             else cfg["gemini_model"] if provider == "gemini"
             else cfg["ollama_model"])
    return {
        "sheet_url": await _setting("crm_sheet_url") or "",
        "sheet_tab": await _setting("crm_sheet_tab") or "Leads",
        "has_credentials": creds is not None,
        "service_account_email": (creds or {}).get("client_email"),
        "llm": {"provider": provider, "model": model},
    }


def sheet_id_from_url(url: str) -> Optional[str]:
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", url or "")
    if m:
        return m.group(1)
    # Bare ID fallback.
    s = (url or "").strip()
    return s if re.fullmatch(r"[a-zA-Z0-9-_]{20,}", s) else None


# --------------------------------------------------------------------------- #
# gspread client (blocking — always called via asyncio.to_thread)
# --------------------------------------------------------------------------- #
def _build_client(creds: dict):
    import gspread
    from google.oauth2.service_account import Credentials

    credentials = Credentials.from_service_account_info(creds, scopes=_SCOPES)
    return gspread.authorize(credentials)


def _open_sheet(creds: dict, sheet_id: str):
    return _build_client(creds).open_by_key(sheet_id)


# --------------------------------------------------------------------------- #
# Connection test
# --------------------------------------------------------------------------- #
async def _link_reachable(sheet_id: str) -> dict:
    """Lightweight check that the link resolves to a real Google Sheet, without
    any credentials. 200 = publicly readable; a redirect to login = valid but
    private (needs a shared service account); 404 = bad link."""
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            r = await client.get(url)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": f"Could not reach the sheet: {e}"}
    if r.status_code == 200:
        return {"ok": True, "detail": "Link is valid and the sheet is reachable. "
                "Add a service-account key below (and share the sheet with it) to enable live sync."}
    if r.status_code in (301, 302, 303, 307, 308):
        return {"ok": True, "detail": "Valid Google Sheet, but it's private. To sync, add a "
                "service-account key below and share the sheet with that email (Editor)."}
    if r.status_code == 404:
        return {"ok": False, "detail": "Sheet not found — double-check the link."}
    return {"ok": False, "detail": f"Could not reach the sheet (HTTP {r.status_code})."}


async def test_connection() -> dict:
    sheet_id = sheet_id_from_url(await _setting("crm_sheet_url") or "")
    if not sheet_id:
        return {"ok": False, "detail": "No valid Google Sheet link set."}

    creds = await get_credentials()
    # No credentials yet — just validate the link is reachable (manual link test).
    if not creds:
        out = await _link_reachable(sheet_id)
        out["needs_credentials"] = True
        return out

    # Full API test — proves the service account can actually open the sheet.
    try:
        sh = await asyncio.to_thread(_open_sheet, creds, sheet_id)
        title = sh.title
        tabs = await asyncio.to_thread(lambda: [ws.title for ws in sh.worksheets()])
        return {
            "ok": True,
            "detail": f"Connected to '{title}' — ready to sync.",
            "title": title,
            "worksheets": tabs,
            "service_account_email": creds.get("client_email"),
        }
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        low = msg.lower()
        if "office file" in low or "not supported for this document" in low:
            return {"ok": False, "detail": _OFFICE_FILE_HINT}
        if "PERMISSION_DENIED" in msg or "permission" in low:
            return {"ok": False, "detail": "Permission denied — share the sheet with the service-account email (Editor)."}
        if "not found" in low or "404" in msg:
            return {"ok": False, "detail": "Sheet not found — check the link."}
        return {"ok": False, "detail": f"Connection failed: {msg[:300]}"}


# --------------------------------------------------------------------------- #
# Read the sheet structure (header row + dropdown lists from the Settings tab)
# --------------------------------------------------------------------------- #
def _find_header_row(values: list[list[str]]) -> int:
    """Return the 0-based index of the header row (the one with Email + Status)."""
    for i, row in enumerate(values[:15]):
        norms = {_norm(c) for c in row}
        if "email" in norms and "status" in norms and ("companyname" in norms or "name" in norms):
            return i
    return 3  # the Bolt Fusion template puts headers on row 4 (index 3)


def _read_settings_lists(settings_values: list[list[str]]) -> dict[str, list[str]]:
    """Map each Settings column's label → its list of allowed values.

    The Settings tab is: row1 title, row2 labels, row3+ values, one list per
    column. We key by the normalized label so we don't depend on column order.
    """
    if len(settings_values) < 3:
        return {}
    labels = settings_values[1]  # row 2
    out: dict[str, list[str]] = {}
    for col, label in enumerate(labels):
        key = _norm(label)
        if not key:
            continue
        vals = []
        for r in settings_values[2:]:
            if col < len(r):
                v = str(r[col]).strip()
                if v:
                    vals.append(v)
        if vals:
            out[key] = vals
    return out


# --------------------------------------------------------------------------- #
# Lead data + deterministic derivations
# --------------------------------------------------------------------------- #
async def _fetch_leads() -> list[dict]:
    leads = await fetch_all(
        """
        SELECT id, name, business_name, business_type, website, email, phone,
               whatsapp, linkedin_url, address, city, country, source,
               compliment, created_at, application_sent_at,
               job_title, company_linkedin, facebook_url, twitter_url, entity_type
        FROM leads
        ORDER BY id
        """
    )
    stats = await fetch_all(
        """
        SELECT lead_id,
               count(*) FILTER (WHERE sent_at IS NOT NULL) AS sent_count,
               bool_or(replied_at IS NOT NULL) AS replied,
               bool_or(opened_at IS NOT NULL) AS opened
        FROM emails GROUP BY lead_id
        """
    )
    by_id = {s["lead_id"]: s for s in stats}
    out = []
    for l in leads:
        d = dict(l)
        d["_stats"] = by_id.get(l["id"], {})
        out.append(d)
    return out


def _derive_status(lead: dict, allowed: list[str]) -> str:
    st = lead.get("_stats") or {}
    if st.get("replied"):
        val = "Replied"
    elif st.get("opened"):
        val = "Engaged"
    elif st.get("sent_count") or lead.get("application_sent_at"):
        val = "Contacted"
    else:
        val = "New"
    return _match(val, allowed, val)


def _touches(lead: dict) -> Any:
    n = int((lead.get("_stats") or {}).get("sent_count") or 0)
    return n if n > 0 else ""


def _match(value: Any, allowed: list[str], default: str) -> str:
    """Return the canonical allowed value matching `value` (case-insensitive),
    else `default` (if `default` itself isn't allowed, fall back to 'Other' or
    the raw default)."""
    if value:
        v = str(value).strip()
        low = {a.lower(): a for a in allowed}
        if v.lower() in low:
            return low[v.lower()]
    if allowed:
        low = {a.lower(): a for a in allowed}
        if default and default.lower() in low:
            return low[default.lower()]
        if "other" in low:
            return low["other"]
    return default or ""


# Deterministic classifiers → canonical, real values (NOT just "Other"). When a
# produced value isn't yet in the sheet's dropdown, _ensure_settings_lists adds
# it, so fields are accurate AND the dropdown stays valid.
_INDUSTRY_KEYWORDS = [
    (("design", "creative", "graphic", "web design"), "Design Agency"),
    (("proptech", "property", "real estate", "realty", "realestate", "housing", "estate"), "Proptech"),
    (("fintech", "payment", "bank", "finance", "wallet", "trading", "crypto", "neobank"), "FinTech"),
    (("healthtech", "medtech", "health", "medical", "clinic", "pharma", "biotech", "telehealth"), "HealthTech"),
    (("artificial intelligence", "machine learning", "generative", " rag", " llm", "neural", " ai "), "AI / ML"),
    (("robot", "drone", "mechatronic"), "Robotics"),
    (("defense", "defence", "aerospace", "military", "munitions", "tactical"), "Defense"),
    (("software", "saas", "app dev", "developer", "systems", "solutions", "digital", " it "), "SaaS / Software"),
    (("ecommerce", "e-commerce", "commerce", "retail", "shop", "store"), "E-commerce"),
    (("manufactur", "industrial", "factory"), "Manufacturing"),
    (("logistic", "supply", "freight", "shipping", "courier"), "Logistics"),
    (("edtech", "education", "learning", "school", "university", "training"), "EdTech"),
    (("marketing", "advertis", " seo", "branding"), "Marketing Agency"),
    (("legal", " law", "attorney", "lawyer"), "Legal"),
    (("hospitality", "hotel", "restaurant", "food", "travel", "tourism"), "Hospitality"),
    (("media", "publish", "news", "content"), "Media / Publishing"),
    (("consult",), "Consulting"),
]
_SERVICE_KEYWORDS = [
    (("design", "creative", "graphic"), "UI / UX Design"),
    (("artificial intelligence", "machine learning", " rag", " ai ", " llm"), "AI / ML Solution"),
    (("proptech", "property", "real estate", "marketplace"), "SaaS Product Build"),
    (("software", "saas", "app", "developer", "systems"), "Custom Software"),
    (("marketing", " seo", "advertis"), "Digital Marketing"),
    (("ecommerce", "e-commerce", "shop", "store"), "Web Development"),
]
_COUNTRY_MAP = {
    "नेपाल": "Nepal", "np": "Nepal", "nepal": "Nepal",
    "philippines": "Philippines", "ph": "Philippines",
    "malaysia": "Malaysia", "my": "Malaysia",
    "الإمارات العربية المتحدة": "UAE", "ae": "UAE", "uae": "UAE",
    "united arab emirates": "UAE", "dubai": "UAE", "abu dhabi": "UAE", "sharjah": "UAE",
    "us": "United States", "usa": "United States", "united states": "United States",
    "uk": "United Kingdom", "gb": "United Kingdom", "england": "United Kingdom", "united kingdom": "United Kingdom",
    "sa": "Saudi Arabia", "ksa": "Saudi Arabia", "saudi": "Saudi Arabia", "saudi arabia": "Saudi Arabia",
    "in": "India", "india": "India", "bd": "Bangladesh", "bangladesh": "Bangladesh",
    "pk": "Pakistan", "pakistan": "Pakistan", "sg": "Singapore", "singapore": "Singapore",
    "ca": "Canada", "canada": "Canada", "au": "Australia", "australia": "Australia",
    "de": "Germany", "germany": "Germany", "fr": "France", "france": "France",
    "nl": "Netherlands", "netherlands": "Netherlands", "jp": "Japan", "japan": "Japan",
    "br": "Brazil", "brazil": "Brazil", "mx": "Mexico", "mexico": "Mexico",
}
_SOURCE_MAP = {
    "google_maps": "Google Maps", "gmaps": "Google Maps",
    "openstreetmap": "OpenStreetMap", "osm": "OpenStreetMap",
    "cold_email": "Cold Email", "linkedin": "LinkedIn", "referral": "Referral",
    "website_form": "Website Form", "upwork": "Upwork", "fiverr": "Fiverr",
}


def _kw_match(text: str, table: list, default: str) -> str:
    low = " " + (text or "").lower().strip() + " "
    for keys, label in table:
        if any(k in low for k in keys):
            return label
    return default


def _industry_for(bt: str) -> str:
    return _kw_match(bt, _INDUSTRY_KEYWORDS, (bt.strip().title() if bt and bt.strip() else "Other"))


def _service_for(bt: str) -> str:
    return _kw_match(bt, _SERVICE_KEYWORDS, "Other")


def _country_for(raw: str) -> str:
    r = (raw or "").strip()
    return _COUNTRY_MAP.get(r.lower(), r.title() if r else "Other")


def _source_for(raw: str) -> str:
    r = (raw or "").strip().lower()
    return _SOURCE_MAP.get(r, r.title() if r else "Other")


def _fallback_map(lead: dict, lists: dict[str, list[str]]) -> dict:
    """Pure-deterministic mapping → canonical real values (used when the LLM is
    off/over quota, and as the safety net under LLM output)."""
    bt = (lead.get("business_type") or "").strip()
    return {
        "industry": _industry_for(bt),
        "country": _country_for(lead.get("country") or ""),
        "lead_source": _source_for(lead.get("source") or ""),
        "service_interest": _service_for(bt),
        "notes": (lead.get("compliment") or "").strip(),
    }


# --------------------------------------------------------------------------- #
# LLM batch mapping
# --------------------------------------------------------------------------- #
_MAP_SYSTEM = (
    "You map CRM leads onto a FIXED set of dropdown values. Return ONLY a JSON "
    "object. For each lead choose industry, country, lead_source and "
    "service_interest by copying the EXACT string from the matching allowed "
    "list (verbatim, same spelling/case). If nothing fits, use 'Other' when it "
    "is in the list. Write 'notes' as ONE short factual sentence built only "
    "from the provided context — never invent clients, numbers, or facts. Do "
    "not include email, phone, website, or status; those are handled "
    "separately."
)


# Native structured-outputs schema (Claude path) — guarantees the array parses.
_MAP_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "leads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "industry": {"type": "string"},
                    "country": {"type": "string"},
                    "lead_source": {"type": "string"},
                    "service_interest": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": [
                    "id", "industry", "country",
                    "lead_source", "service_interest", "notes",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["leads"],
    "additionalProperties": False,
}


def _lead_brief(lead: dict) -> dict:
    return {
        "id": lead["id"],
        "company": lead.get("business_name") or "",
        "business_type": lead.get("business_type") or "",
        "city": lead.get("city") or "",
        "country_raw": lead.get("country") or "",
        "source_raw": lead.get("source") or "",
        "context": (lead.get("compliment") or "")[:300],
    }


async def _llm_map_batch(batch: list[dict], lists: dict[str, list[str]]) -> dict[int, dict]:
    allowed = {
        "industry": lists.get("industries", []),
        "country": lists.get("countries", []),
        "lead_source": lists.get("leadsources", []),
        "service_interest": lists.get("services", []),
    }
    prompt = (
        "ALLOWED VALUES (choose verbatim):\n"
        f"industry: {allowed['industry']}\n"
        f"country: {allowed['country']}\n"
        f"lead_source: {allowed['lead_source']}\n"
        f"service_interest: {allowed['service_interest']}\n\n"
        "LEADS:\n"
        f"{json.dumps([_lead_brief(l) for l in batch], ensure_ascii=False)}\n\n"
        'Return ONLY: {"leads":[{"id":<int>,"industry":"","country":"",'
        '"lead_source":"","service_interest":"","notes":""}, ...]}'
    )
    try:
        data = await llm_client.generate_json(
            _MAPPER_TASK, prompt, system=_MAP_SYSTEM,
            temperature=0.2, timeout=120.0, max_tokens=1500,
            schema=_MAP_SCHEMA,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[crm_sync] LLM batch failed: %s", e)
        data = None
    out: dict[int, dict] = {}
    if isinstance(data, dict):
        for item in data.get("leads", []) or []:
            if isinstance(item, dict) and item.get("id") is not None:
                try:
                    out[int(item["id"])] = item
                except (TypeError, ValueError):
                    continue
    return out


def _choose(llm_val, existing: list[str], fb_val: str) -> str:
    """LLM value wins only if it's a valid EXISTING dropdown value (canonicalized);
    otherwise the deterministic canonical value (which may be a new value we add)."""
    if llm_val:
        low = {a.lower(): a for a in existing}
        if str(llm_val).strip().lower() in low:
            return low[str(llm_val).strip().lower()]
    return fb_val


async def _map_all(leads: list[dict], lists: dict[str, list[str]]) -> tuple[dict[int, dict], dict[str, list[str]]]:
    """Return ({lead_id: mapped_fields}, extended_lists). Maps deterministically
    to real canonical values (LLM refines within the existing options); collects
    every produced value so the caller can add new ones to the sheet's dropdowns."""
    llm_out: dict[int, dict] = {}
    for i in range(0, len(leads), _BATCH):
        llm_out.update(await _llm_map_batch(leads[i:i + _BATCH], lists))

    industries = lists.get("industries", [])
    countries = lists.get("countries", [])
    sources = lists.get("leadsources", [])
    services = lists.get("services", [])

    ext = {"industries": list(industries), "countries": list(countries),
           "leadsources": list(sources), "services": list(services)}

    def _register(key: str, val: str) -> None:
        if val and val.lower() not in {x.lower() for x in ext[key]}:
            ext[key].append(val)

    mapped: dict[int, dict] = {}
    for lead in leads:
        fb = _fallback_map(lead, lists)
        raw = llm_out.get(lead["id"], {})
        industry = _choose(raw.get("industry"), industries, fb["industry"])
        country = _choose(raw.get("country"), countries, fb["country"])
        lead_source = _choose(raw.get("lead_source"), sources, fb["lead_source"])
        service = _choose(raw.get("service_interest"), services, fb["service_interest"])
        notes = (str(raw.get("notes")).strip() if raw.get("notes") else "") or fb["notes"]
        _register("industries", industry)
        _register("countries", country)
        _register("leadsources", lead_source)
        _register("services", service)
        mapped[lead["id"]] = {
            "industry": industry, "country": country, "lead_source": lead_source,
            "service_interest": service, "notes": notes[:480],
        }
    return mapped, ext


# --------------------------------------------------------------------------- #
# Build + write rows
# --------------------------------------------------------------------------- #
def _cell(norm_header: str, lead: dict, m: dict, status: str, touches: Any) -> Any:
    if norm_header in _BLANK_HEADERS:
        return ""
    if norm_header == "dateadded":
        ca = lead.get("created_at")
        return ca.date().isoformat() if ca else ""
    if norm_header == "name":
        # "Name" = the contact person; fall back to the company when we only
        # scraped a business (most leads have no contact name).
        return lead.get("name") or lead.get("business_name") or ""
    if norm_header == "companyname":
        return lead.get("business_name") or ""
    if norm_header == "industry":
        return m["industry"]
    if norm_header == "country":
        return m["country"]
    if norm_header == "email":
        return lead.get("email") or ""
    if norm_header == "number":
        return lead.get("phone") or ""
    if norm_header == "website":
        return lead.get("website") or ""
    if norm_header == "linkedinurl":
        return lead.get("linkedin_url") or ""
    if norm_header == "leadsource":
        return m["lead_source"]
    if norm_header == "serviceinterest":
        return m["service_interest"]
    if norm_header == "status":
        return status
    if norm_header == "touches":
        return touches
    if norm_header == "notes":
        return m["notes"]
    if norm_header == "jobtitle":
        return lead.get("job_title") or ""
    if norm_header == "companycity":
        return lead.get("city") or ""
    if norm_header == "entitytype":
        return _entity_type(lead)
    if norm_header == "companylinkedin":
        return lead.get("company_linkedin") or ""
    if norm_header == "facebookurl":
        return lead.get("facebook_url") or ""
    if norm_header == "twitterurl":
        return lead.get("twitter_url") or ""
    return ""


# How the lead was sourced → the sheet's "Entity Type" wording. Uses the
# stored value if present (e.g. from an import), else derives from source.
_ENTITY_TYPE_MAP = {
    "google_maps": "Google Maps",
    "openstreetmap": "OpenStreetMap",
    "manual": "Manual",
    "import": "Import",
    "csv": "Import",
    "xlsx": "Import",
}


def _entity_type(lead: dict) -> str:
    stored = (lead.get("entity_type") or "").strip()
    if stored:
        return stored
    src = (lead.get("source") or "").strip().lower()
    return _ENTITY_TYPE_MAP.get(src, src.replace("_", " ").title() if src else "")


def _contiguous_segments(headers: list[str]) -> list[tuple[int, int, list[str]]]:
    """Group consecutive WRITABLE columns into (start_col, end_col, norm_headers)
    runs (1-based cols). Non-writable columns (ID/Days/custom) break a run so we
    never overwrite them."""
    segs: list[tuple[int, int, list[str]]] = []
    cur_start = None
    cur: list[str] = []
    for idx, h in enumerate(headers, start=1):
        nh = _norm(h)
        if nh in _WRITABLE:
            if cur_start is None:
                cur_start = idx
            cur.append(nh)
        else:
            if cur_start is not None:
                segs.append((cur_start, idx - 1, cur))
                cur_start, cur = None, []
    if cur_start is not None:
        segs.append((cur_start, cur_start + len(cur) - 1, cur))
    return segs


def _a1(row: int, col: int) -> str:
    import gspread.utils as gu
    return gu.rowcol_to_a1(row, col)


def _row_values(lead: dict, mapped: dict, statuses: list[str], norm_headers: list[str]) -> list:
    status = _derive_status(lead, statuses)
    touches = _touches(lead)
    m = mapped[lead["id"]]
    return [_cell(h, lead, m, status, touches) for h in norm_headers]


def _key_columns(header_row: list[str]) -> tuple[Optional[int], list[int]]:
    """0-based column indices used to match a lead to an existing row."""
    hn = [_norm(h) for h in header_row]
    email_col = hn.index("email") if "email" in hn else None
    company_cols = [i for i, h in enumerate(hn) if h in ("companyname", "name")]
    return email_col, company_cols


def _existing_keymap(values: list[list[str]], data_start: int,
                     email_col: Optional[int], company_cols: list[int]) -> tuple[dict, int]:
    """Map existing rows by email/company → 1-based sheet row, and the last used row."""
    key_to_row: dict[str, int] = {}
    last_used = data_start - 1
    for r0 in range(data_start - 1, len(values)):
        row = values[r0]
        email = (row[email_col].strip().lower()
                 if email_col is not None and email_col < len(row) else "")
        comp = ""
        for c in company_cols:
            if c < len(row) and str(row[c]).strip():
                comp = str(row[c]).strip().lower()
                break
        if email or comp:
            last_used = r0 + 1
        if email:
            key_to_row.setdefault("e:" + email, r0 + 1)
        if comp:
            key_to_row.setdefault("c:" + comp, r0 + 1)
    return key_to_row, last_used


def _write_merge(ws, header_row: list[str], data_start: int, values: list[list[str]],
                 leads: list[dict], mapped: dict[int, dict],
                 statuses: list[str]) -> tuple[int, int, int]:
    """Upsert: update rows that match an existing lead (by email, then company),
    append the rest. Preserves formula columns (ID/Days).
    Returns (updated, added, last_data_row)."""
    segments = _contiguous_segments(header_row)
    email_col, company_cols = _key_columns(header_row)
    key_to_row, last_used = _existing_keymap(values, data_start, email_col, company_cols)

    updates: list[tuple[int, dict]] = []
    appends: list[dict] = []
    for lead in leads:
        email = (lead.get("email") or "").strip().lower()
        comp = (lead.get("business_name") or "").strip().lower()
        row_no = key_to_row.get("e:" + email) if email else None
        if row_no is None and comp:
            row_no = key_to_row.get("c:" + comp)
        (updates.append((row_no, lead)) if row_no else appends.append(lead))

    requests = []
    last_row = last_used
    # Updates — scattered rows, one range per writable segment per row.
    for row_no, lead in updates:
        for c1, c2, nh in segments:
            requests.append({
                "range": f"{_a1(row_no, c1)}:{_a1(row_no, c2)}",
                "values": [_row_values(lead, mapped, statuses, nh)],
            })
    # Appends — one contiguous block from the first free row.
    if appends:
        start = max(last_used + 1, data_start)
        r2 = start + len(appends) - 1
        last_row = max(last_row, r2)
        for c1, c2, nh in segments:
            matrix = [_row_values(l, mapped, statuses, nh) for l in appends]
            requests.append({"range": f"{_a1(start, c1)}:{_a1(r2, c2)}", "values": matrix})

    if requests:
        ws.batch_update(requests, value_input_option="USER_ENTERED")
    return len(updates), len(appends), max(last_row, data_start - 1)


def _ensure_settings_lists(sh, sws, ext: dict[str, list[str]]) -> dict[int, str]:
    """Write the (existing + newly-produced) dropdown values into the Settings
    tab columns so every mapped value is a valid dropdown option. Returns
    {Leads-column-0-based: 'Settings!$X$3:$X$N'} for the extended lists."""
    if sws is None:
        return {}
    try:
        needed_rows = max((len(ext.get(k, [])) for k, _, _ in _DYNAMIC_LISTS), default=0) + 4
        if sws.row_count < needed_rows:
            sws.resize(rows=needed_rows, cols=max(sws.col_count, 7))
    except Exception:  # noqa: BLE001
        pass

    data, ranges = [], {}
    for key, col, leads_col in _DYNAMIC_LISTS:
        vals = ext.get(key, [])
        if not vals:
            continue
        end = 2 + len(vals)  # values live in rows 3..end
        data.append({"range": f"{col}3:{col}{end}", "values": [[v] for v in vals]})
        ranges[leads_col] = f"Settings!${col}$3:${col}${end}"
    if data:
        try:
            sws.batch_update(data, value_input_option="RAW")
        except Exception as e:  # noqa: BLE001
            log.warning("[crm_sync] could not extend Settings lists: %s", e)
            return {}
    return ranges


def _ensure_leads_region(sh, ws, last_row: int,
                         dropdown_ranges: Optional[dict[int, str]] = None) -> None:
    """Extend the Leads scaffold + styling to cover EVERY data row (the template
    only ships ~200 formatted rows, so leads past that come out plain). Writes
    the ID/Days formulas, re-applies dropdowns, zebra banding, conditional
    formatting and per-column formatting across rows 5..end. Idempotent — also
    repairs a sheet whose leads already overflowed. Blocking (gspread)."""
    import openpyxl
    from workers import crm_format

    gid = ws.id
    first = _LEADS_FIRST_DATA_ROW
    end = max(int(last_row), _LEADS_LAST_DATA_ROW) + 40  # headroom for manual rows

    # 1) ID (A) + Days-to-follow-up (T) formulas across the whole data region.
    a_vals = [[f'=IF($C{r}<>"",COUNTA($C$5:$C{r}),"")'] for r in range(first, end + 1)]
    t_vals = [[f'=IF(AND($S{r}<>"",$R{r}<>"Won",$R{r}<>"Lost"),$S{r}-TODAY(),"")']
              for r in range(first, end + 1)]
    ws.batch_update(
        [{"range": f"A{first}:A{end}", "values": a_vals},
         {"range": f"T{first}:T{end}", "values": t_vals}],
        value_input_option="USER_ENTERED",
    )

    # 2) Delete existing banding + conditional formats on the Leads tab so we can
    #    re-add them covering the full range (avoids duplicates / partial ranges).
    del_reqs = []
    try:
        meta = sh.fetch_sheet_metadata(params={
            "fields": "sheets(properties(sheetId),bandedRanges(bandedRangeId),conditionalFormats)"})
        sm = next((s for s in meta.get("sheets", [])
                   if s.get("properties", {}).get("sheetId") == gid), {})
        for br in sm.get("bandedRanges", []) or []:
            if "bandedRangeId" in br:
                del_reqs.append({"deleteBanding": {"bandedRangeId": br["bandedRangeId"]}})
        for i in range(len(sm.get("conditionalFormats", []) or []) - 1, -1, -1):
            del_reqs.append({"deleteConditionalFormatRule": {"sheetId": gid, "index": i}})
    except Exception as e:  # noqa: BLE001
        log.warning("[crm_sync] could not read sheet metadata: %s", e)

    # 3) Re-add dropdowns + banding + per-column format + CF across rows 5..end.
    #    Use the extended Settings ranges for the data-driven lists so the new
    #    industry/country/source values are valid dropdown options.
    dropdown_ranges = dropdown_ranges or {}
    add_reqs = []
    for col0, src in _LEADS_DROPDOWNS:
        rng = dropdown_ranges.get(col0, src)
        add_reqs.append({"setDataValidation": {
            "range": {"sheetId": gid, "startRowIndex": first - 1, "endRowIndex": end,
                      "startColumnIndex": col0, "endColumnIndex": col0 + 1},
            "rule": {"condition": {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": "=" + rng}]},
                     "showCustomUi": True, "strict": False},
        }})
    try:
        tws = openpyxl.load_workbook(_TEMPLATE_PATH, data_only=False)["Leads"]
        add_reqs += crm_format.data_band_requests(tws, gid, first, end)
        add_reqs += crm_format.cf_requests(tws, gid, end_row=end)
    except Exception as e:  # noqa: BLE001
        log.warning("[crm_sync] could not build region styling: %s", e)

    # Delete + re-add in ONE atomic batch: if any request is invalid the whole
    # call is rejected and the sheet is left unchanged (never half-stripped).
    all_reqs = del_reqs + add_reqs
    if all_reqs:
        try:
            sh.batch_update({"requests": all_reqs})
        except Exception as e:  # noqa: BLE001
            log.warning("[crm_sync] region styling failed: %s", e)


# --------------------------------------------------------------------------- #
# Build the full CRM layout in a blank sheet (from the bundled template)
# --------------------------------------------------------------------------- #
def _has_crm_header(values: list[list[str]]) -> bool:
    for row in values[:15]:
        norms = {_norm(c) for c in row}
        if "email" in norms and "status" in norms and ("companyname" in norms or "name" in norms):
            return True
    return False


def _tmpl_cell(v) -> Any:
    """openpyxl cell value → a value gspread can write with USER_ENTERED."""
    if v is None:
        return ""
    import datetime as _dt
    if isinstance(v, _dt.datetime):
        return v.date().isoformat()
    if isinstance(v, _dt.date):
        return v.isoformat()
    return v  # str (incl. '=formula'), int, float


def _build_crm(sh) -> None:
    """Replicate the bundled Bolt Fusion CRM template into ``sh``: every tab's
    values + formulas, the Leads dropdowns, and a cleared Leads data area.
    Blocking (gspread) — call via asyncio.to_thread."""
    import openpyxl
    from workers import crm_format

    wb = openpyxl.load_workbook(_TEMPLATE_PATH, data_only=False)
    existing = {w.title: w for w in sh.worksheets()}
    leads_gid = None
    gids: dict[str, int] = {}

    for tws in wb.worksheets:
        title = tws.title
        rows = [[_tmpl_cell(c.value) for c in row] for row in tws.iter_rows()]
        while rows and all(x == "" for x in rows[-1]):
            rows.pop()
        is_leads = _norm(title) == "leads"

        # On the Leads tab clear the sample data, keeping the ID/Date/Days formulas.
        if is_leads:
            for r in rows[_LEADS_FIRST_DATA_ROW - 1:]:
                for ci in range(len(r)):
                    if (ci + 1) not in _LEADS_FORMULA_COLS:
                        r[ci] = ""

        ncols = max((len(r) for r in rows), default=1)
        nrows = max(len(rows), _LEADS_LAST_DATA_ROW if is_leads else len(rows), 5)

        if title in existing:
            tgt = existing[title]
            tgt.resize(rows=nrows, cols=ncols)
            tgt.clear()
        else:
            tgt = sh.add_worksheet(title=title, rows=nrows, cols=ncols)

        if rows:
            tgt.update(values=rows, range_name="A1", value_input_option="USER_ENTERED")
        gids[_norm(title)] = tgt.id
        if is_leads:
            leads_gid = tgt.id

    # Drop a leftover empty default "Sheet1" so the sheet looks clean.
    for w in sh.worksheets():
        if _norm(w.title) == "sheet1" and w.id != leads_gid:
            try:
                if not any(any(str(c).strip() for c in row) for row in w.get_all_values()):
                    sh.del_worksheet(w)
            except Exception:  # noqa: BLE001
                pass

    # Recreate the Leads dropdowns (data validation referencing the Settings lists).
    if leads_gid is not None:
        reqs = []
        for col0, src in _LEADS_DROPDOWNS:
            reqs.append({"setDataValidation": {
                "range": {
                    "sheetId": leads_gid,
                    "startRowIndex": _LEADS_FIRST_DATA_ROW - 1,
                    "endRowIndex": _LEADS_LAST_DATA_ROW,
                    "startColumnIndex": col0,
                    "endColumnIndex": col0 + 1,
                },
                "rule": {
                    "condition": {"type": "ONE_OF_RANGE",
                                  "values": [{"userEnteredValue": "=" + src}]},
                    "showCustomUi": True,
                    "strict": False,
                },
            }})
        if reqs:
            try:
                sh.batch_update({"requests": reqs})
            except Exception as e:  # noqa: BLE001 — dropdowns are nice-to-have
                log.warning("[crm_sync] could not set Leads dropdowns: %s", e)

    # Replicate the template's visual design (fills, fonts, alignment, column
    # widths, frozen panes, conditional formatting) so the built sheet looks
    # identical to the template — not just structurally correct.
    style_reqs: list = []
    merge_reqs: list = []
    for tws in wb.worksheets:
        gid = gids.get(_norm(tws.title))
        if gid is None:
            continue
        dr = ((_LEADS_FIRST_DATA_ROW, _LEADS_LAST_DATA_ROW)
              if _norm(tws.title) == "leads" else None)
        low, merges = crm_format.styling_requests(tws, gid, data_region=dr)
        style_reqs += low
        merge_reqs += merges
    if style_reqs:
        try:
            sh.batch_update({"requests": style_reqs})
        except Exception as e:  # noqa: BLE001 — styling is best-effort
            log.warning("[crm_sync] could not apply formatting: %s", e)
    if merge_reqs:
        try:
            sh.batch_update({"requests": merge_reqs})
        except Exception as e:  # noqa: BLE001
            log.warning("[crm_sync] could not apply merges: %s", e)


def _share_editor_hint(creds: Optional[dict]) -> str:
    email = (creds or {}).get("client_email") or "the service-account email"
    return ("The service account can read the sheet but can't edit it. In the sheet, "
            f"click Share and give {email} the Editor role (not Viewer), then sync again.")


async def _set_setting(key: str, value: str) -> None:
    try:
        await execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2) "
            "ON CONFLICT (key) DO UPDATE SET value = $2", key, value)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def sync() -> dict:
    creds = await get_credentials()
    if not creds:
        return {"ok": False, "detail": "No service-account credentials set."}
    sheet_id = sheet_id_from_url(await _setting("crm_sheet_url") or "")
    if not sheet_id:
        return {"ok": False, "detail": "No valid Google Sheet link set."}
    tab = await _setting("crm_sheet_tab") or "Leads"

    try:
        sh = await asyncio.to_thread(_open_sheet, creds, sheet_id)
        worksheets = await asyncio.to_thread(sh.worksheets)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        low = msg.lower()
        if "office file" in low or "not supported for this document" in low:
            return {"ok": False, "detail": _OFFICE_FILE_HINT}
        if "permission" in low:
            return {"ok": False, "detail": "Permission denied — share the sheet with the service-account email (Editor)."}
        return {"ok": False, "detail": f"Could not open sheet: {msg[:300]}"}

    # Read the target tab (if any) to decide whether the CRM layout is present.
    ws = _pick_ws(worksheets, tab)
    values: list[list[str]] = []
    if ws is not None:
        try:
            values = await asyncio.to_thread(ws.get_all_values)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "detail": f"Could not read the sheet: {str(e)[:300]}"}

    created_layout = False
    if ws is None or not _has_crm_header(values):
        # Blank / non-CRM sheet → build the whole thing from the template.
        if not os.path.isfile(_TEMPLATE_PATH):
            return {"ok": False, "detail": "Sheet is blank and the CRM template isn't bundled, so I can't auto-create it."}
        try:
            await asyncio.to_thread(_build_crm, sh)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "permission" in msg.lower() or "403" in msg:
                return {"ok": False, "detail": _share_editor_hint(creds)}
            log.exception("[crm_sync] build failed")
            return {"ok": False, "detail": f"Could not create the CRM layout: {msg[:300]}"}
        created_layout = True
        await _set_setting("crm_sheet_tab", "Leads")
        tab = "Leads"
        worksheets = await asyncio.to_thread(sh.worksheets)
        ws = _pick_ws(worksheets, "Leads")
        if ws is None:
            return {"ok": False, "detail": "Built the layout but couldn't find the Leads tab."}
        values = await asyncio.to_thread(ws.get_all_values)

    sws = _pick_ws(worksheets, "Settings")
    try:
        settings_values = await asyncio.to_thread(sws.get_all_values) if sws else []
    except Exception:  # noqa: BLE001
        settings_values = []

    hdr_idx = _find_header_row(values)
    header_row = values[hdr_idx]
    data_start = hdr_idx + 2  # 1-based row of the first data row
    lists = _read_settings_lists(settings_values)
    statuses = lists.get("statuses", [])

    leads = await _fetch_leads()
    if not leads:
        return {"ok": False, "detail": "No leads in the database to sync."}

    mapped, ext = await _map_all(leads, lists)

    # Make sure every produced value (e.g. Design Agency, Proptech, Nepal,
    # Philippines, Google Maps) is a valid option in the sheet's dropdowns.
    dropdown_ranges = {}
    try:
        dropdown_ranges = await asyncio.to_thread(_ensure_settings_lists, sh, sws, ext)
    except Exception as e:  # noqa: BLE001
        log.warning("[crm_sync] ensure settings lists failed: %s", e)

    try:
        updated, added, last_row = await asyncio.to_thread(
            _write_merge, ws, header_row, data_start, values, leads, mapped, statuses
        )
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "permission" in msg.lower() or "403" in msg:
            return {"ok": False, "detail": _share_editor_hint(creds)}
        log.exception("[crm_sync] write failed")
        return {"ok": False, "detail": f"Write failed: {msg[:300]}"}

    # Extend formulas + dropdowns + banding + conditional formatting to cover
    # every lead row (repairs overflow past the template's ~200-row scaffold),
    # using the extended dropdown ranges so the new values stay valid.
    try:
        await asyncio.to_thread(_ensure_leads_region, sh, ws, last_row, dropdown_ranges)
    except Exception as e:  # noqa: BLE001
        log.warning("[crm_sync] ensure region failed: %s", e)

    bits = []
    if created_layout:
        bits.append("built the CRM layout")
    if added:
        bits.append(f"added {added}")
    if updated:
        bits.append(f"updated {updated}")
    summary = ", ".join(bits) if bits else "no changes"
    log.info("[crm_sync] %s on '%s'", summary, sh.title)
    return {
        "ok": True,
        "detail": f"Synced to '{sh.title}': {summary}.",
        "added": added,
        "updated": updated,
        "created_layout": created_layout,
        "tab": tab,
    }

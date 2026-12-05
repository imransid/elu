"""
EluInstnt — Leads import / export
==================================
One worker that handles two related operations:

* **Export**: dump the leads table to ``.xlsx`` for backup, manual edit
  in Excel/Numbers, or sharing with a teammate.
* **Import**: bring an ``.xlsx`` (or ``.csv``) back in, intelligently
  deduplicating against what's already in the database.

The deduplication is the careful part. We don't want a re-imported
file to create 60 fresh rows alongside the original 60 — but we also
don't want to silently overwrite manual edits the user made to a lead
since the export. The strategy:

1.  **Match priority** (first hit wins, every match is exact):
      a. ``id`` column (round-trip: export → edit → re-import)
      b. ``email`` (case-insensitive)
      c. ``website`` (normalised: scheme/path/trailing-slash stripped)
      d. ``phone`` (normalised to digits only with country code)
      e. ``(business_name + city)`` lowercased — last-resort fuzzy match

2.  **On match** → "fill-in update": only write columns that are
    currently NULL or empty. Never clobber data the user already has.

3.  **On no match** → INSERT a fresh lead row.

4.  **Reporting**: return per-row outcome so the UI can show
    "Imported 47 · Updated 12 · Unchanged 3 · Errors 1".

Public surface
--------------
``export_leads_to_xlsx(filters=None) -> bytes``
``import_leads_from_xlsx(file_bytes, filename) -> ImportSummary``
``import_leads_from_csv(file_bytes, filename) -> ImportSummary``
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

from db.connection import execute, fetch_all, fetch_one

log = logging.getLogger("eluinstnt.leads_io")


# --------------------------------------------------------------------------- #
# Column schema — the contract between export and import
# --------------------------------------------------------------------------- #
# These are the columns that appear (in order) in exports AND that the
# importer recognises by name. Extra columns in an imported file are
# tolerated (just ignored). Missing columns are tolerated (treated as
# blank). The first column is always ``id`` so a round-trip preserves
# row identity.
EXPORT_COLUMNS: tuple[tuple[str, str], ...] = (
    # (db_column, header_in_xlsx)
    ("id",                       "ID"),
    ("business_name",            "Business Name"),
    ("business_type",            "Business Type"),
    ("website",                  "Website"),
    ("email",                    "Email"),
    ("phone",                    "Phone"),
    ("whatsapp",                 "WhatsApp"),
    ("linkedin_url",             "LinkedIn URL"),
    ("job_title",                "Job Title"),
    ("company_linkedin",         "Company LinkedIn"),
    ("facebook_url",             "Facebook URL"),
    ("twitter_url",              "Twitter URL"),
    ("address",                  "Address"),
    ("city",                     "City"),
    ("country",                  "Country"),
    ("entity_type",              "Entity Type"),
    ("source",                   "Source"),
    ("compliment",               "Compliment"),
    ("email_verification_status","Email Status"),
    ("created_at",               "Created At"),
)

# Lead-table column ids (src/lib/leadColumns.jsx — the Leads screen's Columns
# menu) → (field, header) pairs, so a download carries exactly the columns
# shown on screen. "_"-fields are derived in _cell(); the rest are leads
# columns, or the latest email's subject. Headers map back on import via
# _HEADER_ALIASES where the field is importable.
UI_EXPORT_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "business":   (("business_name", "Business"),),
    "email":      (("email", "Email"),),
    "phone":      (("phone", "Phone"),),
    "website":    (("website", "Website"),),
    "signal":     (("_signal", "Signal"),),
    "realness":   (("_realness", "Realness"),),
    "status":     (("_status", "Status"),),
    "subject":    (("email_subject", "Email Subject"),),
    "contact":    (("name", "Contact Person"),),
    "whatsapp":   (("whatsapp", "WhatsApp"),),
    "compliment": (("compliment", "Compliment"),),
    "location":   (("city", "City"), ("country", "Country")),
    "type":       (("business_type", "Type"),),
    "date":       (("created_at", "Added"),),
}


def resolve_export_columns(ids: Optional[Iterable[str]]) -> tuple[tuple[str, str], ...]:
    """(field, header) pairs for these lead-table column ids, in the order
    given. No ids (or none known) → the full EXPORT_COLUMNS round-trip set."""
    picked = [pair for i in (ids or ()) for pair in UI_EXPORT_COLUMNS.get(i, ())]
    return tuple(picked) or EXPORT_COLUMNS


# Headers the importer will accept as aliases for each db column. Lower-
# cased and spaces removed for matching. Lets users export, hand-edit a
# header to be more readable, and re-import without breaking.
_HEADER_ALIASES: dict[str, str] = {
    # canonical keys (lowercased, no spaces) → db column
    "id":                "id",
    "leadid":            "id",
    "businessname":      "business_name",
    "business":          "business_name",
    "name":              "business_name",
    "contactperson":     "name",
    "company":           "business_name",
    "businesstype":      "business_type",
    "type":              "business_type",
    "category":          "business_type",
    "website":           "website",
    "url":               "website",
    "site":              "website",
    "email":             "email",
    "emailaddress":      "email",
    "phone":             "phone",
    "phonenumber":       "phone",
    "mobile":            "phone",
    "whatsapp":          "whatsapp",
    "wa":                "whatsapp",
    "linkedinurl":       "linkedin_url",
    "linkedin":          "linkedin_url",
    "jobtitle":          "job_title",
    "title":             "job_title",
    "role":              "job_title",
    "position":          "job_title",
    "companylinkedin":   "company_linkedin",
    "companylinkedinurl":"company_linkedin",
    "facebookurl":       "facebook_url",
    "facebook":          "facebook_url",
    "fb":                "facebook_url",
    "twitterurl":        "twitter_url",
    "twitter":           "twitter_url",
    "x":                 "twitter_url",
    "address":           "address",
    "city":              "city",
    "town":              "city",
    "companycity":       "city",
    "country":           "country",
    "entitytype":        "entity_type",
    "source":            "source",
    "compliment":        "compliment",
    "icebreaker":        "compliment",
    "emailstatus":       "email_verification_status",
    "verificationstatus":"email_verification_status",
    "createdat":         "created_at",
    "created":           "created_at",
    "added":             "created_at",
}


# Columns that we'll allow the importer to write to. Everything else
# (timestamps, FK ids, internal flags) is read-only from the importer's
# perspective. Keeps a careless edit to "pipeline_run_id" from breaking
# the relationship graph.
_IMPORTABLE_COLUMNS: frozenset[str] = frozenset({
    "business_name", "name", "business_type", "website", "email",
    "phone", "whatsapp", "linkedin_url",
    "job_title", "company_linkedin", "facebook_url", "twitter_url",
    "address", "city", "country", "entity_type", "source",
    "compliment", "email_verification_status",
})


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class RowOutcome:
    """What happened to one row from the import file."""
    row_number: int                  # 1-based, header is row 1
    action: str                      # 'inserted' | 'updated' | 'unchanged' | 'skipped' | 'error'
    matched_by: Optional[str] = None # 'id' | 'email' | 'website' | 'phone' | 'name_city'
    lead_id: Optional[int] = None
    business_name: Optional[str] = None
    error: Optional[str] = None
    fields_updated: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ImportSummary:
    """Top-line numbers + per-row detail."""
    total_rows: int
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: int = 0
    rows: list[RowOutcome] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "total_rows": self.total_rows,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
            "errors": self.errors,
            # Cap the row list so the UI doesn't choke on a 10k-row import.
            "rows": [
                {
                    "row_number": r.row_number,
                    "action": r.action,
                    "matched_by": r.matched_by,
                    "lead_id": r.lead_id,
                    "business_name": r.business_name,
                    "error": r.error,
                    "fields_updated": r.fields_updated,
                }
                for r in self.rows[:500]
            ],
            "rows_truncated": len(self.rows) > 500,
        }


# --------------------------------------------------------------------------- #
# Normalisers (used both in export — for matching keys — and in import)
# --------------------------------------------------------------------------- #
def _norm_email(value: Any) -> Optional[str]:
    """Lowercased, stripped. None for blank / non-string."""
    if not value:
        return None
    s = str(value).strip().lower()
    return s or None


def _norm_website(value: Any) -> Optional[str]:
    """Drop scheme, ``www.``, trailing slash & path so two cosmetic variants
    of the same URL match. ``https://Foo.com/`` and ``foo.com`` collapse
    to the same key.
    """
    if not value:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    # Add a scheme so urlparse always populates netloc.
    if "://" not in s:
        s = "http://" + s
    try:
        host = urlparse(s).netloc or ""
    except Exception:  # noqa: BLE001
        host = s
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _norm_phone(value: Any) -> Optional[str]:
    """Strip everything but digits. ``+880 1334-718742`` → ``8801334718742``."""
    if not value:
        return None
    s = re.sub(r"\D", "", str(value))
    if len(s) < 7:                # too short to be meaningful
        return None
    # Drop a leading '00' international prefix if present.
    if s.startswith("00"):
        s = s[2:]
    return s or None


def _norm_name_city(name: Any, city: Any) -> Optional[str]:
    """Lowercased ``name||city`` for last-resort fuzzy matching."""
    if not name:
        return None
    n = str(name).strip().lower()
    c = str(city or "").strip().lower()
    if not n:
        return None
    return f"{n}||{c}"


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
async def _export_rows(
    pipeline_run_id: Optional[int],
    status_filter: Optional[str],
) -> list[dict]:
    """Leads selected for export (shared by the .xlsx and .csv exports), with
    the latest email's status and subject for the Status / Email Subject
    columns."""
    where = []
    args: list[Any] = []
    if pipeline_run_id is not None:
        args.append(pipeline_run_id)
        where.append(f"l.pipeline_run_id = ${len(args)}")
    if status_filter:
        # latest-email status — uses a lateral subquery so we don't
        # accidentally explode the row count when a lead has many emails.
        args.append(status_filter)
        where.append(
            f"EXISTS (SELECT 1 FROM emails e WHERE e.lead_id = l.id "
            f"AND e.status = ${len(args)}::email_status)"
        )

    sql = (
        "SELECT l.*, le.status::text AS email_status, le.subject AS email_subject "
        "FROM leads l "
        "LEFT JOIN LATERAL (SELECT status, subject FROM emails "
        "WHERE lead_id = l.id ORDER BY created_at DESC LIMIT 1) le ON true"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY l.id ASC"

    rows = await fetch_all(sql, *args)
    log.info("[leads_io] export: %d rows selected", len(rows))
    return rows


_SIGNAL_LABELS = {"hiring": "Hiring", "funding": "News", "tech": "Tech"}


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _cell(row: dict, field: str) -> Any:
    """One export cell. "_"-fields render like the lead table's badges."""
    if field == "_signal":
        score = row.get("signal_score") or 0
        top = _as_dict(row.get("signals")).get("top")
        if not score or not isinstance(top, dict):
            return None
        label = _SIGNAL_LABELS.get(top.get("type"), "Tech")
        text = str(top.get("text") or "").strip()
        return f"{label} ({score}/100)" + (f": {text}" if text else "")
    if field == "_realness":
        score = row.get("realness_score")
        if score is None:
            return None
        band = _as_dict(row.get("realness_factors")).get("band") or (
            "strong" if score >= 70 else "likely" if score >= 45
            else "weak" if score >= 25 else "suspect"
        )
        return f"{score} · {band}"
    if field == "_status":
        return str(row.get("email_status") or "new").capitalize()
    value = row.get(field)
    if isinstance(value, (dict, list)):
        value = str(value)
    return value


async def export_leads_to_csv(
    *,
    pipeline_run_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    columns: Optional[Iterable[str]] = None,
) -> bytes:
    """Build a .csv of all leads (or a filtered subset) and return its bytes.

    ``columns`` = lead-table column ids (the on-screen Columns choice); None
    gives the full EXPORT_COLUMNS set. Encoded as UTF-8 with a BOM — without
    it Excel mis-reads non-Latin text (e.g. Bengali business names) as
    mojibake.
    """
    cols = resolve_export_columns(columns)
    rows = await _export_rows(pipeline_run_id, status_filter)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([h for _, h in cols])
    for r in rows:
        out_row = []
        for field, _ in cols:
            v = _cell(r, field)
            if isinstance(v, datetime):
                v = v.isoformat(sep=" ", timespec="seconds")
            out_row.append("" if v is None else v)
        writer.writerow(out_row)
    return buf.getvalue().encode("utf-8-sig")


async def export_leads_to_xlsx(
    *,
    pipeline_run_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    columns: Optional[Iterable[str]] = None,
) -> bytes:
    """Build an .xlsx of all leads (or a filtered subset) and return its bytes.

    Args:
        pipeline_run_id: Limit to leads from one pipeline run. None = all.
        status_filter: Limit to leads whose latest email has this status.
        columns: Lead-table column ids (the on-screen Columns choice);
            None = the full EXPORT_COLUMNS set.

    The return value is raw bytes so the API endpoint can stream it as a
    download without writing a temp file.
    """
    # Lazy-import openpyxl so a bad install doesn't crash module load.
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as e:
        raise RuntimeError(
            "openpyxl is required for Excel export. "
            "Run: pip install openpyxl"
        ) from e

    cols = resolve_export_columns(columns)
    rows = await _export_rows(pipeline_run_id, status_filter)

    wb = Workbook()
    ws = wb.active
    ws.title = "Leads"

    # Header row.
    headers = [h for _, h in cols]
    ws.append(headers)
    header_font = Font(bold=True, color="FFFFFF", name="Arial", size=11)
    header_fill = PatternFill("solid", start_color="1F2937")  # slate-800
    for col_idx, _h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="left", vertical="center")

    # Data rows. asyncpg returns datetime objects; openpyxl handles those
    # natively.
    for r in rows:
        ws.append([_cell(r, field) for field, _ in cols])

    # Column widths — generous for URL/email columns, tight for IDs.
    width_overrides = {
        "ID": 8, "Business Name": 28, "Business": 28, "Business Type": 18,
        "Type": 18, "Website": 36, "Email": 32, "Phone": 16, "WhatsApp": 16,
        "LinkedIn URL": 36, "Address": 36, "City": 16, "Country": 14,
        "Source": 14, "Compliment": 50, "Email Status": 14, "Created At": 22,
        "Added": 20, "Contact Person": 22, "Signal": 44, "Realness": 14,
        "Status": 12, "Email Subject": 44,
    }
    for col_idx, header in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = (
            width_overrides.get(header, 18)
        )

    # Freeze the header row so a long export stays navigable.
    ws.freeze_panes = "A2"

    # Stream to bytes.
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #
def _normalise_header(raw: str) -> Optional[str]:
    """Map a header cell value to a db column name (or None to ignore)."""
    if not raw:
        return None
    key = re.sub(r"[^a-z0-9]", "", str(raw).strip().lower())
    return _HEADER_ALIASES.get(key)


def _coerce(value: Any) -> Optional[str]:
    """Convert a cell value to a non-empty string, or None if blank."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    s = str(value).strip()
    return s or None


async def _build_match_index() -> dict[str, dict[str, int]]:
    """Pre-load lookup keys for every existing lead, in one query.

    For a 60-lead DB this is ~5KB. For a 100k-lead DB it's ~10MB —
    still fine, and avoids N database round-trips during import.
    Returns a dict of dicts so each match strategy gets its own
    namespace and there's no cross-key collision.
    """
    rows = await fetch_all(
        """
        SELECT id, business_name, email, website, phone, city
          FROM leads
        """
    )
    idx: dict[str, dict[str, int]] = {
        "by_email": {}, "by_website": {}, "by_phone": {}, "by_name_city": {},
    }
    for r in rows:
        lead_id = int(r["id"])
        if (e := _norm_email(r.get("email"))):
            idx["by_email"].setdefault(e, lead_id)
        if (w := _norm_website(r.get("website"))):
            idx["by_website"].setdefault(w, lead_id)
        if (p := _norm_phone(r.get("phone"))):
            idx["by_phone"].setdefault(p, lead_id)
        if (nc := _norm_name_city(r.get("business_name"), r.get("city"))):
            idx["by_name_city"].setdefault(nc, lead_id)
    return idx


def _find_match(
    record: dict[str, Any],
    idx: dict[str, dict[str, int]],
) -> tuple[Optional[int], Optional[str]]:
    """Run the dedup priority chain. Returns (lead_id, matched_by) or (None, None)."""
    # 1. ID column wins outright (round-trip from a previous export).
    raw_id = record.get("id")
    if raw_id not in (None, ""):
        try:
            return int(raw_id), "id"
        except (TypeError, ValueError):
            pass  # fall through to other strategies

    # 2. Email.
    e = _norm_email(record.get("email"))
    if e and e in idx["by_email"]:
        return idx["by_email"][e], "email"

    # 3. Website.
    w = _norm_website(record.get("website"))
    if w and w in idx["by_website"]:
        return idx["by_website"][w], "website"

    # 4. Phone.
    p = _norm_phone(record.get("phone")) or _norm_phone(record.get("whatsapp"))
    if p and p in idx["by_phone"]:
        return idx["by_phone"][p], "phone"

    # 5. (name, city) — last resort, fuzzier.
    nc = _norm_name_city(record.get("business_name"), record.get("city"))
    if nc and nc in idx["by_name_city"]:
        return idx["by_name_city"][nc], "name_city"

    return None, None


async def _insert_lead(record: dict[str, Any]) -> int:
    """Insert a fresh lead row and return its id. Empty fields stay NULL."""
    cols = [c for c in _IMPORTABLE_COLUMNS if record.get(c) not in (None, "")]
    if "business_name" not in cols:
        # The DB schema requires business_name. Reject the row up here
        # so the caller can record a clean "skipped" outcome.
        raise ValueError("business_name is required")

    placeholders = ", ".join(f"${i + 1}" for i in range(len(cols)))
    col_list = ", ".join(cols)
    values = [record[c] for c in cols]

    row = await fetch_one(
        f"INSERT INTO leads ({col_list}) VALUES ({placeholders}) RETURNING id",
        *values,
    )
    return int(row["id"])


async def _update_lead_fill_in(
    lead_id: int,
    record: dict[str, Any],
) -> list[str]:
    """Update only fields that are currently NULL/empty on the existing row.

    Returns the list of column names actually written. If the existing
    row has every field populated already, returns [] (no-op update,
    caller marks the row "unchanged").
    """
    existing = await fetch_one(
        f"SELECT {', '.join(_IMPORTABLE_COLUMNS)} FROM leads WHERE id = $1",
        lead_id,
    )
    if not existing:
        # Lead vanished between match-index build and now — rare race;
        # treat as a fresh insert by signalling no update.
        return []

    to_update: dict[str, Any] = {}
    for col in _IMPORTABLE_COLUMNS:
        new_val = record.get(col)
        if new_val in (None, ""):
            continue
        cur_val = existing.get(col)
        if cur_val in (None, ""):
            to_update[col] = new_val

    if not to_update:
        return []

    set_parts = [f"{col} = ${i + 2}" for i, col in enumerate(to_update.keys())]
    sql = f"UPDATE leads SET {', '.join(set_parts)} WHERE id = $1"
    await execute(sql, lead_id, *to_update.values())
    return list(to_update.keys())


# --- file readers --------------------------------------------------------- #
def _read_xlsx(file_bytes: bytes) -> tuple[list[str], list[list[Any]]]:
    """Parse the first sheet of an .xlsx blob → (header_row, data_rows).

    Header is the first non-empty row. Data rows preserve order.
    """
    try:
        from openpyxl import load_workbook
    except ImportError as e:
        raise RuntimeError("openpyxl is required for Excel import.") from e

    wb = load_workbook(filename=io.BytesIO(file_bytes), data_only=True, read_only=True)
    ws = wb.active
    header: list[str] = []
    rows: list[list[Any]] = []

    for raw in ws.iter_rows(values_only=True):
        if not header:
            header = [str(c).strip() if c is not None else "" for c in raw]
            # Skip a fully blank header row (shouldn't happen but defensive)
            if not any(header):
                header = []
            continue
        # Skip rows that are entirely blank.
        if all(c in (None, "") for c in raw):
            continue
        rows.append(list(raw))
    return header, rows


def _read_csv(file_bytes: bytes) -> tuple[list[str], list[list[Any]]]:
    """Parse a CSV blob — same shape as ``_read_xlsx``."""
    text = file_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    header: list[str] = []
    rows: list[list[Any]] = []
    for raw in reader:
        if not header:
            header = [c.strip() for c in raw]
            continue
        if all((c or "").strip() == "" for c in raw):
            continue
        rows.append(raw)
    return header, rows


# --- main importer -------------------------------------------------------- #
async def _do_import(
    header: list[str],
    rows: list[list[Any]],
) -> ImportSummary:
    """Dispatch one parsed file into the database."""
    summary = ImportSummary(total_rows=len(rows))

    if not header or not rows:
        return summary

    # Map header positions → db column names. Unknown headers map to None
    # and are silently dropped.
    col_map: list[Optional[str]] = [_normalise_header(h) for h in header]

    if not any(c == "business_name" for c in col_map):
        # Without a business_name column we literally can't insert anything
        # and the dedup matchers can't fall back to (name, city) either.
        # Refuse the whole file with a single error, not row-by-row.
        summary.errors = len(rows)
        for i, _r in enumerate(rows, start=2):
            summary.rows.append(RowOutcome(
                row_number=i, action="error",
                error="File has no 'Business Name' column. "
                      "Add a column header named 'Business Name' (or 'name') and try again.",
            ))
        return summary

    idx = await _build_match_index()

    for row_num, raw_row in enumerate(rows, start=2):       # row 1 = header
        record: dict[str, Any] = {}
        for col_pos, db_col in enumerate(col_map):
            if not db_col:
                continue
            value = raw_row[col_pos] if col_pos < len(raw_row) else None
            record[db_col] = _coerce(value)

        biz_name = record.get("business_name")

        try:
            lead_id, matched_by = _find_match(record, idx)

            if lead_id is None:
                # Fresh insert.
                if not biz_name:
                    summary.skipped += 1
                    summary.rows.append(RowOutcome(
                        row_number=row_num, action="skipped",
                        error="No business_name and no match against existing leads.",
                    ))
                    continue
                new_id = await _insert_lead(record)
                # Add the new row to the index so a duplicate later in
                # the same file matches it (handles user-error cases
                # like the same business listed twice in one sheet).
                if (e := _norm_email(record.get("email"))):
                    idx["by_email"].setdefault(e, new_id)
                if (w := _norm_website(record.get("website"))):
                    idx["by_website"].setdefault(w, new_id)
                if (p := _norm_phone(record.get("phone"))):
                    idx["by_phone"].setdefault(p, new_id)
                if (nc := _norm_name_city(biz_name, record.get("city"))):
                    idx["by_name_city"].setdefault(nc, new_id)
                summary.inserted += 1
                summary.rows.append(RowOutcome(
                    row_number=row_num, action="inserted",
                    lead_id=new_id, business_name=biz_name,
                ))
                continue

            # Match found → fill-in update only.
            updated_fields = await _update_lead_fill_in(lead_id, record)
            if updated_fields:
                summary.updated += 1
                summary.rows.append(RowOutcome(
                    row_number=row_num, action="updated",
                    matched_by=matched_by, lead_id=lead_id,
                    business_name=biz_name, fields_updated=updated_fields,
                ))
            else:
                summary.unchanged += 1
                summary.rows.append(RowOutcome(
                    row_number=row_num, action="unchanged",
                    matched_by=matched_by, lead_id=lead_id,
                    business_name=biz_name,
                ))
        except Exception as e:  # noqa: BLE001
            log.warning("[leads_io] row %d failed: %s", row_num, e)
            summary.errors += 1
            summary.rows.append(RowOutcome(
                row_number=row_num, action="error",
                business_name=biz_name, error=f"{type(e).__name__}: {e}",
            ))

    log.info(
        "[leads_io] import done: %d inserted, %d updated, %d unchanged, "
        "%d skipped, %d errors (out of %d total)",
        summary.inserted, summary.updated, summary.unchanged,
        summary.skipped, summary.errors, summary.total_rows,
    )
    return summary


# Public wrappers ---------------------------------------------------------- #
async def import_leads_from_xlsx(file_bytes: bytes, filename: str = "") -> ImportSummary:
    """Import leads from an .xlsx blob. Filename is for log context only."""
    log.info("[leads_io] import xlsx: %s (%d bytes)", filename or "?", len(file_bytes))
    header, rows = _read_xlsx(file_bytes)
    return await _do_import(header, rows)


async def import_leads_from_csv(file_bytes: bytes, filename: str = "") -> ImportSummary:
    """Import leads from a .csv blob. Filename is for log context only."""
    log.info("[leads_io] import csv: %s (%d bytes)", filename or "?", len(file_bytes))
    header, rows = _read_csv(file_bytes)
    return await _do_import(header, rows)
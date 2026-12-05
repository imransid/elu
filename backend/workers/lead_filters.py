"""
EluInstnt — Leads filter SQL (one definition for the list and bulk send)
=======================================================================
The Leads screen's filters (search · status · type · signal · quality) are
applied by GET /api/leads AND by the bulk "Send Mail" it opens. Both build
their WHERE clause here, so the audience a bulk send targets is exactly the
list on screen — previously the bulk side silently dropped the type /
signal / quality filters and would have mailed every lead.

The caller's query must alias ``leads`` as ``l`` and the lead's most recent
email row as ``latest_alias`` (a LEFT JOIN LATERAL ... LIMIT 1).
"""

from __future__ import annotations

from typing import Any, Optional

# Lead "status" is the latest email's status; "new" = no email yet.
EMAIL_STATUSES = frozenset({"draft", "sent", "opened", "replied", "bounced", "failed"})
SIGNAL_TYPES = frozenset({"hiring", "funding", "tech"})


def lead_filter_clause(
    *,
    status: Optional[str] = None,
    country: Optional[str] = None,
    business_type: Optional[str] = None,
    search: Optional[str] = None,
    is_software: Optional[bool] = None,
    has_signal: Optional[bool] = None,
    signal_type: Optional[str] = None,
    min_signal: Optional[int] = None,
    min_realness: Optional[int] = None,
    pipeline_run_id: Optional[int] = None,
    lead_ids: Optional[list[int]] = None,
    latest_alias: str = "e",
    **_ignored: Any,
) -> tuple[str, list[Any]]:
    """Parametrised WHERE fragment (no leading WHERE) + its params ($1…).

    ``pipeline_run_id`` / ``lead_ids`` scope to one saved search list or an
    explicit selection (Send Mail screen). Unknown keys (e.g. template_id)
    are ignored so a whole filter dict can be passed with **.
    """
    parts: list[str] = []
    params: list[Any] = []

    def arg(value: Any) -> str:
        params.append(value)
        return f"${len(params)}"

    if pipeline_run_id:
        parts.append(f"l.pipeline_run_id = {arg(int(pipeline_run_id))}")
    if lead_ids:
        parts.append(f"l.id = ANY({arg([int(i) for i in lead_ids])}::int[])")
    if country:
        parts.append(f"l.country = {arg(country)}")
    if business_type:
        # Types are stored lowercased by New Pipeline, but imports may not be.
        parts.append(f"LOWER(l.business_type) = LOWER({arg(business_type.strip())})")
    if search:
        p = arg(f"%{search.strip()}%")
        parts.append(
            f"(l.business_name ILIKE {p} OR l.email ILIKE {p} "
            f"OR l.name ILIKE {p} OR l.phone ILIKE {p})"
        )
    if status:
        if status == "new":
            parts.append(f"{latest_alias}.status IS NULL")
        elif status in EMAIL_STATUSES:
            parts.append(f"{latest_alias}.status = {arg(status)}::email_status")
        else:
            parts.append("FALSE")  # unknown status matches nothing, never everything
    if is_software is not None:
        parts.append(f"l.is_software_lead = {arg(bool(is_software))}")
    if has_signal:
        parts.append("l.signal_score > 0")
    if signal_type:
        if signal_type in SIGNAL_TYPES:
            parts.append(f"l.signals->'top'->>'type' = {arg(signal_type)}")
        else:
            parts.append("FALSE")
    if min_signal is not None:
        parts.append(f"l.signal_score >= {arg(int(min_signal))}")
    if min_realness is not None:
        parts.append(f"l.realness_score >= {arg(int(min_realness))}")

    return " AND ".join(parts), params

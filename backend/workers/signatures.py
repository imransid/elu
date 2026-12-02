"""
EluInstnt — Signature templates
=================================
Named, reusable email signatures for the Mailer's Compose tab, plus a
per-account default so a signature can follow the chosen From address.

Model:
  * ``signature_templates`` table holds the named signatures.
  * The legacy single signature (``settings.mailer_signature``, read via
    ``mailer.get_signature``) is the implicit "Default" option, exposed to the
    UI as signature id ``0`` — it is NOT a row here.
  * ``settings.account_signature_defaults`` is a JSON map
    ``{account_id: signature_id}`` (account_id "0" = the .env Default account;
    signature_id 0 = the Default/global signature). It only records which
    signature pre-selects when you pick an account on Compose.

Sending itself is unchanged: Compose resolves the chosen template to its body
and passes it as ``signature_override`` to the existing send endpoint.
"""

from __future__ import annotations

from typing import Optional

from db.connection import execute, execute_returning, fetch_all, fetch_one

_DEFAULTS_KEY = "account_signature_defaults"


# --------------------------------------------------------------------------- #
# Template CRUD
# --------------------------------------------------------------------------- #
async def list_templates() -> list[dict]:
    rows = await fetch_all(
        "SELECT id, name, body, created_at FROM signature_templates ORDER BY name"
    )
    return [dict(r) for r in rows]


async def create_template(name: str, body: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("A template name is required.")
    row = await execute_returning(
        """
        INSERT INTO signature_templates (name, body)
        VALUES ($1, $2)
        RETURNING id, name, body, created_at
        """,
        name, body or "",
    )
    return dict(row) if row else {}


async def update_template(template_id: int, name: str, body: str) -> Optional[dict]:
    name = (name or "").strip()
    if not name:
        raise ValueError("A template name is required.")
    row = await execute_returning(
        """
        UPDATE signature_templates
           SET name = $2, body = $3
         WHERE id = $1
        RETURNING id, name, body, created_at
        """,
        template_id, name, body or "",
    )
    return dict(row) if row else None


async def delete_template(template_id: int) -> bool:
    status = await execute(
        "DELETE FROM signature_templates WHERE id = $1", template_id
    )
    deleted = status.endswith("1")
    if deleted:
        # Drop any per-account defaults that pointed at this template so they
        # fall back to the Default signature instead of a dangling id.
        defaults = await get_account_defaults()
        pruned = {k: v for k, v in defaults.items() if v != template_id}
        if pruned != defaults:
            await _write_defaults(pruned)
    return deleted


# --------------------------------------------------------------------------- #
# Per-account default signature
# --------------------------------------------------------------------------- #
async def get_account_defaults() -> dict:
    """Return {account_id(str): signature_id(int)}. Missing keys → Default (0)."""
    row = await fetch_one("SELECT value FROM settings WHERE key = $1", _DEFAULTS_KEY)
    val = row.get("value") if row else None
    if not isinstance(val, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in val.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


async def _write_defaults(mapping: dict) -> None:
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        _DEFAULTS_KEY, mapping,
    )


async def resolve_for_account(account_id: int) -> str:
    """Return the signature TEXT an account should use.

    Uses the account's chosen template if set, otherwise the global/Default
    signature (``mailer.get_signature``). Used when sending job applications
    so the letter is signed with the right identity.
    """
    defaults = await get_account_defaults()
    sig_id = defaults.get(str(int(account_id)), 0)
    if sig_id and sig_id > 0:
        row = await fetch_one(
            "SELECT body FROM signature_templates WHERE id = $1", sig_id
        )
        if row and (row.get("body") or "").strip():
            return row["body"]
    from workers import mailer  # lazy import to avoid a cycle
    return await mailer.get_signature()


async def set_account_default(account_id: int, signature_id: int) -> dict:
    """Set (or clear) the default signature for an account.

    ``signature_id`` 0 means "use the Default/global signature" — we just drop
    the key so it naturally falls back. Returns the updated map.
    """
    defaults = await get_account_defaults()
    key = str(int(account_id))
    if signature_id and signature_id > 0:
        defaults[key] = int(signature_id)
    else:
        defaults.pop(key, None)
    await _write_defaults(defaults)
    return defaults

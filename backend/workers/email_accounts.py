"""
EluInstnt — Multi-account email store
======================================
The Mailer screen can send/read through more than one email account. The
ORIGINAL account still lives in ``.env`` (``GMAIL_EMAIL`` / ``GMAIL_APP_PASSWORD``
/ host+port) and is surfaced in the UI as a read-only "Default" account with
id ``0``. Any EXTRA accounts the user adds from the UI live in the
``email_accounts`` table.

This module is the single place that:
  * auto-detects SMTP/IMAP host+port from an email's provider,
  * does CRUD over ``email_accounts``,
  * remembers which account the picker is set to (``active_email_account_id``
    in ``settings``),
  * and — most importantly — *resolves* an account id into the exact same
    config dict shapes the rest of the code already expects:
      - SMTP:  ``sender._cfg()``  → {email, password, host, port, test_to,
               tracking_base, use_ssl}
      - IMAP:  ``tracker._imap_config()`` → {email, password, host, port}

Because the resolver returns those existing shapes, ``mailer.py`` only has to
pass an ``account_id`` through; everything downstream is unchanged. An
``account_id`` of ``0`` or ``None`` always means "the .env Default account",
so nothing breaks when the user hasn't added any accounts.

Out of scope (by design): bulk-send and the pipeline auto-sender keep using
the .env account directly via ``sender``/``tracker`` — they never call here.
"""

from __future__ import annotations

import os
from typing import Optional

from db.connection import execute, execute_returning, fetch_all, fetch_one
from workers import sender, tracker

_ACTIVE_SETTING_KEY = "active_email_account_id"

# Columns we ever expose to the UI — never includes ``password`` or the CV
# bytes. ``cv_filename IS NOT NULL`` becomes a ``has_cv`` boolean in the UI.
_PUBLIC_COLUMNS = (
    "id, label, email, smtp_host, smtp_port, imap_host, imap_port, "
    "use_ssl, is_personal, cv_filename, created_at"
)


# --------------------------------------------------------------------------- #
# Provider auto-detection
# --------------------------------------------------------------------------- #
# Maps a recognised mail domain to its SMTP/IMAP servers. ``use_ssl`` here
# refers to the SMTP connection (implicit TLS on 465 vs STARTTLS on 587);
# IMAP is always implicit-SSL on 993 for these providers, which matches how
# ``mailer._*_sync`` already connects (``imaplib.IMAP4_SSL``).
_PROVIDERS: dict[str, dict] = {
    "gmail.com":      {"smtp_host": "smtp.gmail.com",        "imap_host": "imap.gmail.com"},
    "googlemail.com": {"smtp_host": "smtp.gmail.com",        "imap_host": "imap.gmail.com"},
    "outlook.com":    {"smtp_host": "smtp-mail.outlook.com", "imap_host": "outlook.office365.com"},
    "hotmail.com":    {"smtp_host": "smtp-mail.outlook.com", "imap_host": "outlook.office365.com"},
    "live.com":       {"smtp_host": "smtp-mail.outlook.com", "imap_host": "outlook.office365.com"},
    "office365.com":  {"smtp_host": "smtp.office365.com",    "imap_host": "outlook.office365.com"},
    "yahoo.com":      {"smtp_host": "smtp.mail.yahoo.com",   "imap_host": "imap.mail.yahoo.com"},
    "icloud.com":     {"smtp_host": "smtp.mail.me.com",      "imap_host": "imap.mail.me.com"},
    "me.com":         {"smtp_host": "smtp.mail.me.com",      "imap_host": "imap.mail.me.com"},
}


def detect_provider(email: str) -> dict:
    """Best-effort SMTP/IMAP defaults for an email address.

    Known providers use their documented servers. For an unknown / custom
    domain we fall back to the common ``smtp.<domain>`` / ``imap.<domain>``
    convention most mail hosts (Hostinger, Zoho, cPanel, etc.) follow. The
    user can always override host/port via the form's Advanced section.

    Defaults to STARTTLS on 587 for SMTP and implicit SSL on 993 for IMAP.
    """
    domain = (email or "").split("@", 1)[-1].strip().lower()
    known = _PROVIDERS.get(domain)
    smtp_host = known["smtp_host"] if known else (f"smtp.{domain}" if domain else "")
    imap_host = known["imap_host"] if known else (f"imap.{domain}" if domain else "")
    return {
        "smtp_host": smtp_host,
        "smtp_port": 587,
        "imap_host": imap_host,
        "imap_port": 993,
        "use_ssl": False,   # 587 → STARTTLS; the form can flip this for 465
    }


# --------------------------------------------------------------------------- #
# Active-account setting (frontend preselect; persists across restarts)
# --------------------------------------------------------------------------- #
async def get_active_account_id() -> int:
    """Return the picker's saved account id. 0 == .env Default."""
    try:
        row = await fetch_one(
            "SELECT value FROM settings WHERE key = $1", _ACTIVE_SETTING_KEY
        )
    except Exception:  # noqa: BLE001
        return 0
    if not row or row.get("value") is None:
        return 0
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return 0


async def set_active_account_id(account_id: int) -> None:
    """Persist the picker selection. Stored in the shared ``settings`` table."""
    await execute(
        """
        INSERT INTO settings (key, value) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET value = $2
        """,
        _ACTIVE_SETTING_KEY, int(account_id),
    )


# --------------------------------------------------------------------------- #
# CRUD
# --------------------------------------------------------------------------- #
async def _get_account(account_id: int) -> Optional[dict]:
    """Fetch a single account row INCLUDING the password (internal use)."""
    return await fetch_one(
        "SELECT * FROM email_accounts WHERE id = $1", account_id
    )


async def list_accounts_for_ui() -> dict:
    """Return all selectable accounts (Default + user-added), sans passwords,
    plus which one is currently active."""
    env_email = os.getenv("GMAIL_EMAIL", "").strip()
    accounts: list[dict] = [{
        "id": 0,
        "label": "Default",
        "email": env_email or "(not configured)",
        "is_env": True,
        "configured": sender.is_configured(),
        # The .env Default account can't hold a CV / be a personal account —
        # only user-added accounts can (they live in the DB).
        "is_personal": False,
        "has_cv": False,
        "cv_filename": None,
    }]
    rows = await fetch_all(
        f"SELECT {_PUBLIC_COLUMNS} FROM email_accounts ORDER BY id"
    )
    for r in rows:
        accounts.append({
            "id": r["id"],
            "label": r.get("label") or r["email"],
            "email": r["email"],
            "smtp_host": r["smtp_host"],
            "smtp_port": r["smtp_port"],
            "imap_host": r["imap_host"],
            "imap_port": r["imap_port"],
            "use_ssl": r["use_ssl"],
            "is_env": False,
            "configured": True,
            "is_personal": r.get("is_personal", False),
            "has_cv": bool(r.get("cv_filename")),
            "cv_filename": r.get("cv_filename"),
        })
    return {"accounts": accounts, "active_id": await get_active_account_id()}


# --------------------------------------------------------------------------- #
# Personal accounts + CV (job-application feature)
# --------------------------------------------------------------------------- #
async def set_personal(account_id: int, is_personal: bool) -> None:
    """Mark/unmark a user-added account as a personal (job-search) account."""
    if not account_id:
        raise ValueError("The Default account can't be a personal account.")
    await execute(
        "UPDATE email_accounts SET is_personal = $2 WHERE id = $1",
        account_id, bool(is_personal),
    )


async def store_cv(account_id: int, filename: str, text: str, blob: bytes) -> None:
    """Persist an uploaded CV (filename + extracted text + original bytes)."""
    if not account_id:
        raise ValueError("The Default account can't hold a CV.")
    await execute(
        """
        UPDATE email_accounts
           SET cv_filename = $2, cv_text = $3, cv_file = $4
         WHERE id = $1
        """,
        account_id, filename, text, blob,
    )


async def get_cv(account_id: int) -> Optional[dict]:
    """Return {filename, text, file(bytes)} for the account's CV, or None."""
    if not account_id:
        return None
    row = await fetch_one(
        "SELECT cv_filename, cv_text, cv_file FROM email_accounts WHERE id = $1",
        account_id,
    )
    if not row or not row.get("cv_filename"):
        return None
    return {
        "filename": row["cv_filename"],
        "text": row.get("cv_text") or "",
        "file": bytes(row["cv_file"]) if row.get("cv_file") else b"",
    }


async def is_personal_with_cv(account_id: int) -> bool:
    """True only if the account exists, is marked personal, and has a CV."""
    if not account_id:
        return False
    row = await fetch_one(
        "SELECT is_personal, cv_filename FROM email_accounts WHERE id = $1",
        account_id,
    )
    return bool(row and row.get("is_personal") and row.get("cv_filename"))


def _resolve_fields(
    *,
    email: Optional[str],
    password: Optional[str],
    label: Optional[str] = None,
    smtp_host: Optional[str] = None,
    smtp_port: Optional[int] = None,
    imap_host: Optional[str] = None,
    imap_port: Optional[int] = None,
    use_ssl: Optional[bool] = None,
) -> dict:
    """Validate + auto-fill an account's fields from raw form input.

    Shared by ``create_account`` (which then inserts) and
    ``verify_account_input`` (which only tests), so a tested account and a
    saved account always use identical settings. Raises ``ValueError`` on
    missing email/password or an undeterminable host.
    """
    email = (email or "").strip()
    password = (password or "").strip()
    if not email or "@" not in email:
        raise ValueError("A valid email address is required.")
    if not password:
        raise ValueError("A password (app password) is required.")

    guess = detect_provider(email)
    smtp_host = (smtp_host or "").strip() or guess["smtp_host"]
    imap_host = (imap_host or "").strip() or guess["imap_host"]
    smtp_port = int(smtp_port or guess["smtp_port"])
    imap_port = int(imap_port or guess["imap_port"])
    # If the caller didn't say, infer SSL from the SMTP port (465 → implicit).
    use_ssl = bool(use_ssl) if use_ssl is not None else (smtp_port == 465)

    if not smtp_host or not imap_host:
        raise ValueError(
            "Couldn't determine mail servers for that domain. "
            "Fill in the SMTP and IMAP hosts under Advanced."
        )
    return {
        "email": email,
        "password": password,
        "label": (label or "").strip() or None,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "imap_host": imap_host,
        "imap_port": imap_port,
        "use_ssl": use_ssl,
    }


def _cfgs_from_fields(fields: dict) -> tuple[dict, dict]:
    """Turn resolved fields into the (smtp_cfg, imap_cfg) dicts mailer expects."""
    smtp_cfg = {
        "email": fields["email"],
        "password": fields["password"],
        "host": fields["smtp_host"],
        "port": fields["smtp_port"],
        "use_ssl": fields["use_ssl"],
        "test_to": fields["email"],
        "tracking_base": os.getenv(
            "PUBLIC_TRACKING_BASE_URL", "http://127.0.0.1:8000"
        ).rstrip("/"),
    }
    imap_cfg = {
        "email": fields["email"],
        "password": fields["password"],
        "host": fields["imap_host"],
        "port": fields["imap_port"],
    }
    return smtp_cfg, imap_cfg


async def verify_account_input(**kwargs) -> dict:
    """Test SMTP+IMAP login for the given form input WITHOUT saving anything.

    Returns the same ``ConnectionStatus.to_dict()`` shape the Mailer status
    endpoint returns, so the Add-account form can confirm "connected" before
    it commits a (possibly broken) account to the DB.
    """
    fields = _resolve_fields(**kwargs)
    smtp_cfg, imap_cfg = _cfgs_from_fields(fields)
    # Lazy import to avoid a circular import (mailer imports this module).
    from workers import mailer
    status = await mailer.check_connection_cfg(smtp_cfg, imap_cfg)
    return status.to_dict()


async def create_account(
    *,
    email: str,
    password: str,
    label: Optional[str] = None,
    smtp_host: Optional[str] = None,
    smtp_port: Optional[int] = None,
    imap_host: Optional[str] = None,
    imap_port: Optional[int] = None,
    use_ssl: Optional[bool] = None,
) -> dict:
    """Insert a new account, auto-filling any host/port the caller omitted.

    Returns the created row (without the password). Raises ``ValueError`` on
    missing email/password or when a host can't be determined.
    """
    f = _resolve_fields(
        email=email, password=password, label=label,
        smtp_host=smtp_host, smtp_port=smtp_port,
        imap_host=imap_host, imap_port=imap_port, use_ssl=use_ssl,
    )
    row = await execute_returning(
        f"""
        INSERT INTO email_accounts
            (label, email, password, smtp_host, smtp_port,
             imap_host, imap_port, use_ssl)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING {_PUBLIC_COLUMNS}
        """,
        f["label"], f["email"], f["password"],
        f["smtp_host"], f["smtp_port"], f["imap_host"], f["imap_port"], f["use_ssl"],
    )
    return dict(row) if row else {}


async def delete_account(account_id: int) -> bool:
    """Delete a user-added account. The Default (.env, id 0) can't be deleted.

    If the deleted account was the active one, reset the picker to Default.
    """
    if not account_id:
        raise ValueError("The Default account can't be deleted.")
    status = await execute(
        "DELETE FROM email_accounts WHERE id = $1", account_id
    )
    deleted = status.endswith("1")
    if deleted and await get_active_account_id() == account_id:
        await set_active_account_id(0)
    return deleted


# --------------------------------------------------------------------------- #
# Resolvers — turn an account id into the cfg dicts the mailer expects
# --------------------------------------------------------------------------- #
async def resolve_smtp_cfg(account_id: Optional[int]) -> dict:
    """SMTP config dict matching ``sender._cfg()``. 0/None → .env Default.

    Raises ``sender.SenderNotConfigured`` if the Default account isn't set up,
    or ``ValueError`` if a DB account id doesn't exist.
    """
    if not account_id:  # 0 or None
        return sender._cfg()
    row = await _get_account(account_id)
    if not row:
        raise ValueError(f"Email account {account_id} not found.")
    return {
        "email": row["email"],
        "password": row["password"],
        "host": row["smtp_host"],
        "port": row["smtp_port"],
        "use_ssl": row["use_ssl"],
        "test_to": row["email"],
        "tracking_base": os.getenv(
            "PUBLIC_TRACKING_BASE_URL", "http://127.0.0.1:8000"
        ).rstrip("/"),
    }


async def resolve_imap_cfg(account_id: Optional[int]) -> Optional[dict]:
    """IMAP config dict matching ``tracker._imap_config()``. 0/None → Default.

    Returns ``None`` (same as ``tracker._imap_config``) when the account
    isn't usable, so callers keep their existing "no IMAP" handling.
    """
    if not account_id:  # 0 or None
        return tracker._imap_config()
    row = await _get_account(account_id)
    if not row:
        return None
    return {
        "email": row["email"],
        "password": row["password"],
        "host": row["imap_host"],
        "port": row["imap_port"],
    }

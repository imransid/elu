"""
EluInstnt — secret encryption at rest
======================================
Symmetric (Fernet / AES-128-CBC + HMAC) encryption for sensitive settings such
as the Claude and Gemini API keys, so they are never stored as plaintext in the
``settings`` table (or in a database backup).

Master key
----------
The encryption key lives OUTSIDE the database so a stolen DB dump (or a restored
backup) is useless on its own:

  1. ``ELU_SECRET_KEY`` env var (a urlsafe-base64 Fernet key), if set; else
  2. a key file at ``backend/.secret.key`` (chmod 600), auto-generated on first
     use. Override the path with ``ELU_SECRET_KEY_FILE``.

Keep that key safe. If it is lost, encrypted values cannot be recovered — you
just re-enter the API keys. Database backups deliberately do NOT include the key
file, which is what makes an exported backup safe to store elsewhere.

Format
------
Encrypted values are stored as the string ``"enc:v1:<fernet-token>"``. Values
without that prefix are treated as legacy plaintext (read transparently, and
migrated to ciphertext by :func:`migrate_plaintext_secrets` on startup).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

log = logging.getLogger("eluinstnt.security")

_PREFIX = "enc:v1:"
_KEY_ENV = "ELU_SECRET_KEY"
_KEY_FILE = os.getenv("ELU_SECRET_KEY_FILE") or str(
    Path(__file__).resolve().parent / ".secret.key"
)

# Settings keys that hold secrets and should always be encrypted at rest.
SECRET_SETTING_KEYS = (
    "anthropic_api_key",
    "gemini_api_key",
    "google_service_account_json",
    # Brave Search (lead discovery).
    "brave_api_key",
    # AutoPP social connections (OAuth app secrets + access tokens).
    "linkedin_client_secret",
    "linkedin_access_token",
    "facebook_app_secret",
    "facebook_user_token",
    "facebook_page_token",
)

_fernet = None  # lazily constructed cryptography.fernet.Fernet


def _load_fernet():
    """Build (once) the Fernet instance from the env key or the on-disk key file."""
    global _fernet
    if _fernet is not None:
        return _fernet

    from cryptography.fernet import Fernet

    env_key = os.getenv(_KEY_ENV, "").strip()
    if env_key:
        raw = env_key.encode()
    else:
        p = Path(_KEY_FILE)
        if p.exists():
            raw = p.read_bytes().strip()
        else:
            raw = Fernet.generate_key()
            p.write_bytes(raw)
            try:
                os.chmod(p, 0o600)
            except OSError:  # e.g. Windows — best effort
                pass
            log.info("[security] generated a new master key at %s", _KEY_FILE)

    _fernet = Fernet(raw)
    return _fernet


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_PREFIX)


def encrypt_secret(plaintext: Optional[str]) -> str:
    """Encrypt a plaintext secret to the ``enc:v1:`` envelope. '' encrypts to ''."""
    if not plaintext:
        return ""
    token = _load_fernet().encrypt(plaintext.encode()).decode()
    return _PREFIX + token


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    """Decrypt a stored secret. Returns None for empty values; passes through
    legacy plaintext unchanged; returns None if a ciphertext can't be decrypted
    (e.g. the master key changed)."""
    if not value:
        return None
    if not is_encrypted(value):
        return value  # legacy plaintext or env-provided value
    try:
        return _load_fernet().decrypt(value[len(_PREFIX):].encode()).decode()
    except Exception as e:  # noqa: BLE001
        log.error("[security] could not decrypt a secret (wrong master key?): %s", e)
        return None


def make_unsub_token(email: Optional[str]) -> str:
    """Return a stateless, tamper-proof unsubscribe token for an email.

    The address is encrypted into a Fernet token so the one-click
    unsubscribe link carries the recipient with it (no DB lookup, no
    schema change) and can't be forged or enumerated. Returns '' for an
    empty address. URL-safe except for trailing '=' padding, so callers
    pass it as a query parameter, not a path segment.
    """
    norm = (email or "").strip().lower()
    if not norm:
        return ""
    return _load_fernet().encrypt(norm.encode()).decode()


def read_unsub_token(token: Optional[str]) -> Optional[str]:
    """Decrypt an unsubscribe token back to the email, or None if invalid.

    No expiry is enforced (an unsubscribe link should work forever), so we
    decrypt with ttl=None. Returns None on any tampering / wrong key.
    """
    if not token:
        return None
    try:
        return _load_fernet().decrypt(token.encode(), ttl=None).decode()
    except Exception:  # noqa: BLE001 — forged/garbage token
        return None


def key_source() -> str:
    """Where the active master key comes from: 'env', 'file', or 'none'."""
    if os.getenv(_KEY_ENV, "").strip():
        return "env"
    if Path(_KEY_FILE).exists():
        return "file"
    return "none"


def has_master_key() -> bool:
    return key_source() != "none"


def export_master_key() -> bytes:
    """Return the raw master key bytes (for the user to back up safely).

    Ensures a key exists first (creates the file on first use), so an export
    always yields the key that current ciphertext was/will be encrypted with.
    """
    _load_fernet()  # ensure a key exists
    env_key = os.getenv(_KEY_ENV, "").strip()
    if env_key:
        return env_key.encode()
    return Path(_KEY_FILE).read_bytes().strip()


def import_master_key(data: bytes) -> None:
    """Install an uploaded master key (validates it, then writes the key file).

    Note: if ``ELU_SECRET_KEY`` is set in the environment, that still takes
    precedence over the file — clear it to use an imported key.
    """
    raw = (data or b"").strip()
    from cryptography.fernet import Fernet

    Fernet(raw)  # raises ValueError if not a valid 32-byte urlsafe-base64 key

    p = Path(_KEY_FILE)
    p.write_bytes(raw)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass

    global _fernet
    _fernet = None  # force reload on next use so the new key takes effect
    log.info("[security] imported a new master key into %s", _KEY_FILE)


async def migrate_plaintext_secrets() -> None:
    """One-time: encrypt any secret settings still stored as plaintext.

    Safe to call on every startup — already-encrypted values are skipped.
    """
    try:
        from db.connection import execute, fetch_one
    except Exception:  # noqa: BLE001
        return
    for key in SECRET_SETTING_KEYS:
        try:
            row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
        except Exception:  # noqa: BLE001 — DB not ready
            return
        val = (row or {}).get("value") if row else None
        if isinstance(val, str) and val and not is_encrypted(val):
            try:
                await execute(
                    """
                    INSERT INTO settings (key, value) VALUES ($1, $2)
                    ON CONFLICT (key) DO UPDATE SET value = $2
                    """,
                    key,
                    encrypt_secret(val),
                )
                log.info("[security] encrypted existing plaintext secret: %s", key)
            except Exception as e:  # noqa: BLE001
                log.warning("[security] failed to migrate secret %s: %s", key, e)

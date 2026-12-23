"""
Auth — sign-in for the desktop UI (prefix ``/api/auth``).

  POST /api/auth/login   -> {token, user}   email + password (+ remember)
  GET  /api/auth/me      -> {user}          Authorization: Bearer <token>
  POST /api/auth/logout  -> {ok}            revokes the current session

Passwords are hashed with PBKDF2-HMAC-SHA256 (600k iterations, per-user salt).
A session is a random 256-bit token handed to the UI; only its SHA-256 is
stored, so a database dump (or backup) can't be replayed as a login.

``seed_admin()`` runs on startup and creates the admin account from
ADMIN_EMAIL / ADMIN_PASSWORD (defaults below) when it doesn't exist yet. It
never touches an existing account, so a changed password sticks.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from db.connection import execute, fetch_one

log = logging.getLogger("eluinstnt.routers.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

_DEFAULT_ADMIN_EMAIL = "boltfusion@gmail.com"
_DEFAULT_ADMIN_PASSWORD = "#Bolt1234"
_DEFAULT_ADMIN_NAME = "Bolt Fusion Admin"

_PBKDF2_ITERATIONS = 600_000
_SESSION_DAYS_REMEMBER = 30
_SESSION_HOURS_SHORT = 12

# Simple in-memory brute-force brake: after _MAX_FAILURES wrong passwords for
# one email inside _FAILURE_WINDOW seconds, that email is locked for _LOCKOUT.
_MAX_FAILURES = 5
_FAILURE_WINDOW = 600
_LOCKOUT = 60
_failures: dict[str, list[float]] = {}


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    """Return ``pbkdf2_sha256$<iterations>$<salt>$<hash>``."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), _unb64(salt), int(iterations))
        return hmac.compare_digest(digest, _unb64(expected))
    except (ValueError, TypeError):
        return False


# A real hash to check against when the email is unknown, so a wrong email
# takes as long as a wrong password (no user enumeration by timing).
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
    }


# ---------------------------------------------------------------------------
# Startup seed
# ---------------------------------------------------------------------------

async def seed_admin() -> None:
    """Create the admin account if it isn't there yet (idempotent)."""
    email = (os.getenv("ADMIN_EMAIL") or _DEFAULT_ADMIN_EMAIL).strip().lower()
    password = os.getenv("ADMIN_PASSWORD") or _DEFAULT_ADMIN_PASSWORD
    name = os.getenv("ADMIN_NAME") or _DEFAULT_ADMIN_NAME
    try:
        existing = await fetch_one("SELECT id FROM users WHERE email = $1", email)
        if existing:
            return
        password_hash = await asyncio.to_thread(hash_password, password)
        await execute(
            """
            INSERT INTO users (email, password_hash, name, role)
            VALUES ($1, $2, $3, 'admin')
            ON CONFLICT (email) DO NOTHING
            """,
            email, password_hash, name,
        )
        log.info("[auth] seeded admin account %s", email)
        print(f"[EluInstnt] Seeded admin account: {email}")
    except Exception as e:  # noqa: BLE001 — never block startup on the seed
        log.warning("[auth] could not seed admin account: %s", e)


# ---------------------------------------------------------------------------
# Session dependency
# ---------------------------------------------------------------------------

def _bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Not signed in.")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Not signed in.")
    return token


async def current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    """FastAPI dependency: the signed-in user, or 401."""
    token = _bearer(authorization)
    row = await fetch_one(
        """
        SELECT u.id, u.email, u.name, u.role, s.id AS session_id
        FROM user_sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = $1 AND s.expires_at > NOW() AND u.is_active
        """,
        _token_hash(token),
    )
    if not row:
        raise HTTPException(status_code=401, detail="Your session has expired. Please sign in again.")
    await execute("UPDATE user_sessions SET last_seen_at = NOW() WHERE id = $1", row["session_id"])
    return dict(row)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

class LoginBody(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., max_length=256)
    remember: bool = True


def _check_lockout(email: str) -> None:
    now = time.monotonic()
    recent = [t for t in _failures.get(email, []) if now - t < _FAILURE_WINDOW]
    _failures[email] = recent
    if len(recent) >= _MAX_FAILURES and now - recent[-1] < _LOCKOUT:
        wait = int(_LOCKOUT - (now - recent[-1])) + 1
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )


@router.post("/login")
async def login(body: LoginBody):
    email = body.email.strip().lower()
    if not email or not body.password:
        raise HTTPException(status_code=400, detail="Enter your email and password.")
    _check_lockout(email)

    row = await fetch_one(
        "SELECT id, email, name, role, password_hash, is_active FROM users WHERE email = $1",
        email,
    )
    stored = row["password_hash"] if row else _DUMMY_HASH
    ok = await asyncio.to_thread(verify_password, body.password, stored)
    if not row or not ok or not row["is_active"]:
        _failures.setdefault(email, []).append(time.monotonic())
        raise HTTPException(status_code=401, detail="Incorrect email or password.")
    _failures.pop(email, None)

    token = secrets.token_urlsafe(32)
    hours = _SESSION_DAYS_REMEMBER * 24 if body.remember else _SESSION_HOURS_SHORT
    await execute("DELETE FROM user_sessions WHERE expires_at < NOW()")
    await execute(
        """
        INSERT INTO user_sessions (user_id, token_hash, expires_at)
        VALUES ($1, $2, NOW() + make_interval(hours => $3::int))
        """,
        row["id"], _token_hash(token), hours,
    )
    await execute("UPDATE users SET last_login_at = NOW() WHERE id = $1", row["id"])
    return {"token": token, "user": _public_user(row)}


@router.get("/me")
async def me(user: dict = Depends(current_user)):
    return {"user": _public_user(user)}


@router.post("/logout")
async def logout(authorization: Optional[str] = Header(default=None)):
    try:
        token = _bearer(authorization)
    except HTTPException:
        return {"ok": True}
    await execute("DELETE FROM user_sessions WHERE token_hash = $1", _token_hash(token))
    return {"ok": True}

"""
auth.py — JWT token management + user store.

Users are stored in {DATA_DIR}/users.json:
{
  "usuario-a": {
    "token_hash": "...",   # sha256 of the raw token
    "is_admin": false,
    "created_at": "2026-03-19T..."
  }
}

Tokens are opaque strings (UUID4-based), never stored in plain text.
"""

import json
import re
import hashlib
import secrets
import os
from datetime import datetime
from pathlib import Path
from typing import Optional
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

DATA_DIR = Path(os.environ.get("SYNC_DATA_DIR", "/data"))
USERS_FILE = DATA_DIR / "users.json"

bearer_scheme = HTTPBearer()

# Usernames become directory names under {DATA_DIR}/sessions, so keep them strict.
USERNAME_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}$")


def _load_users() -> dict:
    if not USERS_FILE.exists():
        return {}
    return json.loads(USERS_FILE.read_text())


def _save_users(users: dict):
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps(users, indent=2))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def generate_token(username: str, is_admin: bool = False, token: Optional[str] = None) -> str:
    """Create a new user and return their raw token. Call once per user.

    If token is given it is used as the user's token (e.g. a pre-generated admin
    token from the environment); otherwise a random one is generated.
    """
    if not USERNAME_RE.match(username or ""):
        raise ValueError(
            "Invalid username: use 1-64 characters from A-Z, a-z, 0-9, '.', '_', '-' "
            "(must not start with '.')"
        )
    users = _load_users()
    if username in users:
        raise ValueError(f"User '{username}' already exists")
    if token is not None and len(token) < 24:
        raise ValueError("Token must be at least 24 characters long")
    token = token or secrets.token_urlsafe(32)
    users[username] = {
        "token_hash": _hash_token(token),
        "is_admin": is_admin,
        "created_at": datetime.utcnow().isoformat(),
    }
    _save_users(users)
    return token


def bootstrap_admin() -> Optional[str]:
    """
    Create the first admin user from the environment if the user store is empty.

    SYNC_ADMIN_USER   name of the admin to create (required to enable bootstrap)
    SYNC_ADMIN_TOKEN  optional pre-set token (>= 24 chars); if omitted a random
                      token is generated and printed once to the server log

    Does nothing when users already exist, so it is safe to leave the variables
    set across restarts. Returns a message describing what happened, or None.
    """
    admin_user = os.environ.get("SYNC_ADMIN_USER", "").strip()
    if not admin_user or _load_users():
        return None
    preset = os.environ.get("SYNC_ADMIN_TOKEN", "").strip() or None
    token = generate_token(admin_user, is_admin=True, token=preset)
    if preset:
        return f"Created admin user '{admin_user}' with the token from SYNC_ADMIN_TOKEN."
    return (
        f"Created admin user '{admin_user}'. Admin token (shown only once, store it safely):\n"
        f"    {token}"
    )


def delete_user(username: str):
    users = _load_users()
    if username not in users:
        raise ValueError(f"User '{username}' not found")
    del users[username]
    _save_users(users)


def list_users() -> list[dict]:
    users = _load_users()
    return [
        {"username": u, "is_admin": d["is_admin"], "created_at": d["created_at"]}
        for u, d in users.items()
    ]


def _resolve_user(token: str) -> Optional[tuple[str, bool]]:
    """Return (username, is_admin) for a valid token, or None."""
    h = _hash_token(token)
    for username, data in _load_users().items():
        if data["token_hash"] == h:
            return username, data["is_admin"]
    return None


def get_current_user(credentials: HTTPAuthorizationCredentials = Security(bearer_scheme)):
    result = _resolve_user(credentials.credentials)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return {"username": result[0], "is_admin": result[1]}


def require_admin(credentials: HTTPAuthorizationCredentials = Security(bearer_scheme)):
    result = _resolve_user(credentials.credentials)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if not result[1]:
        raise HTTPException(status_code=403, detail="Admin access required")
    return {"username": result[0], "is_admin": True}

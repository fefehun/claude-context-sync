"""
dashboard.py — Admin web dashboard (HTML, Jinja2).

Routes:
  GET  /admin/              → dashboard stats page
  GET  /admin/users         → users table
  GET  /admin/sessions      → sessions (grouped, search, sort, delete)
  POST /admin/sessions/delete → delete a session or one version
  GET  /admin/devices       → devices overview
  GET  /admin/shares        → shares table
  POST /admin/users/create  → create user form action
  POST /admin/users/{u}/delete → delete user form action
  POST /admin/shares/{id}/revoke → revoke share form action
  GET  /admin/login         → login page
  POST /admin/login         → authenticate (sets cookie)

Auth: cookie `admin_token` checked against the user store (must be admin).
"""

import json
import os
from datetime import datetime
from pathlib import Path
from fastapi import APIRouter, Request, Form, Cookie
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from typing import Optional

from . import auth, storage, sharing

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter()


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _resolve_admin_cookie(admin_token: Optional[str]) -> Optional[dict]:
    """Return user dict if token is valid and is_admin, else None."""
    if not admin_token:
        return None
    result = auth._resolve_user(admin_token)
    if result is None:
        return None
    username, is_admin = result
    if not is_admin:
        return None
    return {"username": username, "is_admin": True}


def _require_admin(request: Request):
    """Return (admin_user, redirect_response). One of them will be None."""
    token = request.cookies.get("admin_token")
    user = _resolve_admin_cookie(token)
    if user is None:
        return None, RedirectResponse("/admin/login", status_code=302)
    return user, None


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request, "error": None})


@router.post("/login")
async def login_submit(request: Request, token: str = Form(...)):
    result = auth._resolve_user(token)
    if result is None or not result[1]:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "Invalid token or not an admin."},
            status_code=401,
        )
    response = RedirectResponse("/admin/", status_code=302)
    response.set_cookie("admin_token", token, httponly=True, samesite="lax", max_age=86400 * 7)
    return response


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

BACKUP_STATUS_FILE = os.environ.get("SYNC_BACKUP_STATUS", "")
BACKUP_STALE_HOURS = 30


def backup_status() -> Optional[dict]:
    """
    Status of the NAS backup (written by the backup container, mounted read-only).
    None when no backup is configured; adds "stale" when the last run is too old.
    """
    if not BACKUP_STATUS_FILE:
        return None
    try:
        status = json.loads(Path(BACKUP_STATUS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"ok": False, "error": "No backup has run yet"}
    except Exception as e:
        return {"ok": False, "error": f"Backup status unreadable: {e}"}
    try:
        finished = datetime.fromisoformat(status.get("finished", ""))
        now = datetime.now(finished.tzinfo) if finished.tzinfo else datetime.now()
        age_h = (now - finished).total_seconds() / 3600
        status["age_hours"] = round(age_h, 1)
        if age_h > BACKUP_STALE_HOURS:
            status["stale"] = f"Last backup is {age_h:.0f} hours old"
    except ValueError:
        pass
    for k in ("backup_bytes", "sent_bytes", "share_free_bytes"):
        if isinstance(status.get(k), (int, float)):
            status[k.replace("_bytes", "_gb")] = round(status[k] / 1024 ** 3, 2)
    return status


@router.get("/", response_class=HTMLResponse)
def dashboard_page(request: Request):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    stats = storage.get_storage_stats()
    stats["total_mb"] = round(stats["total_bytes"] / (1024 * 1024), 2)
    stats["total_shares"] = len(sharing.list_all_shares())

    return templates.TemplateResponse(
        "dashboard.html",
        {"request": request, "stats": stats, "active": "dashboard", "backup": backup_status()},
    )


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@router.get("/users", response_class=HTMLResponse)
def users_page(request: Request):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    users = auth.list_users()
    return templates.TemplateResponse(
        "users.html",
        {"request": request, "users": users, "active": "users",
         "error": None, "success": None, "new_token": None},
    )


@router.post("/users/create", response_class=HTMLResponse)
async def create_user_form(
    request: Request,
    username: str = Form(...),
    is_admin: Optional[str] = Form(None),
):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    users = auth.list_users()
    new_token = None
    error = None
    success = None

    try:
        admin_flag = is_admin == "true"
        new_token = auth.generate_token(username, is_admin=admin_flag)
        success = f"User '{username}' created successfully."
        users = auth.list_users()
    except ValueError as e:
        error = str(e)

    return templates.TemplateResponse(
        "users.html",
        {"request": request, "users": users, "active": "users",
         "error": error, "success": success, "new_token": new_token},
    )


@router.post("/users/{username}/delete")
async def delete_user_form(request: Request, username: str):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    try:
        auth.delete_user(username)
    except ValueError:
        pass
    return RedirectResponse("/admin/users", status_code=302)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def _group_sessions(bundles: list) -> list:
    """One entry per (user, session) with its versions newest first."""
    groups: dict = {}
    for b in bundles:
        groups.setdefault((b["username"], b["session_id"]), []).append(b)
    result = []
    for (username, session_id), versions in groups.items():
        versions.sort(key=lambda v: v["modified"], reverse=True)
        latest = versions[0]
        result.append({
            "username": username,
            "session_id": session_id,
            "session_prefix": latest["session_prefix"],
            "session_name": next((v["session_name"] for v in versions if v.get("session_name")), ""),
            "device": latest.get("device", ""),
            "client_version": latest.get("client_version", ""),
            "project": latest["project"],
            "modified": latest["modified"],
            "size": sum(v["size"] for v in versions),
            "versions": versions,
            "tagged": sum(1 for v in versions if v.get("tag")),
            "tagged_size": sum(v["size"] for v in versions if v.get("tag")),
            "diverged": any(v.get("diverged") for v in versions),
        })
    return result


SORTS = {
    "latest": (lambda g: g["modified"], True),
    "name": (lambda g: (g["session_name"] or g["session_prefix"]).lower(), False),
    "size": (lambda g: g["size"], True),
}


@router.get("/sessions", response_class=HTMLResponse)
def sessions_page(request: Request, user: Optional[str] = None, device: Optional[str] = None,
                  q: Optional[str] = None, sort: str = "latest", msg: Optional[str] = None):
    admin, redirect = _require_admin(request)
    if redirect:
        return redirect

    all_bundles = storage.list_all_bundles()
    users = sorted({b["username"] for b in all_bundles})
    devices = sorted({b["device"] for b in all_bundles if b.get("device")})

    sessions = _group_sessions([
        b for b in all_bundles
        if (not user or b["username"] == user) and (not device or b.get("device") == device)
    ])
    if q:
        needle = q.lower()
        sessions = [g for g in sessions if any(
            needle in (g.get(k) or "").lower()
            for k in ("session_name", "device", "project", "session_id", "username"))
            or any(needle in (v.get("tag") or "").lower() for v in g["versions"])]
    key, reverse = SORTS.get(sort, SORTS["latest"])
    sessions.sort(key=key, reverse=reverse)
    # Kept (tagged) storage per user
    kept: dict = {}
    for b in all_bundles:
        if b.get("tag"):
            k = kept.setdefault(b["username"], {"count": 0, "size": 0})
            k["count"] += 1
            k["size"] += b["size"]

    return templates.TemplateResponse(
        "sessions.html",
        {"request": request, "sessions": sessions, "active": "sessions",
         "users": users, "devices": devices, "selected_user": user or "",
         "selected_device": device or "", "q": q or "", "sort": sort if sort in SORTS else "latest",
         "message": msg or "", "kept": kept},
    )


@router.post("/sessions/delete")
async def delete_session_form(request: Request, username: str = Form(...), prefix: str = Form(...),
                              filename: Optional[str] = Form(None), back: str = Form("/admin/sessions")):
    """Delete a whole session (all versions) or a single version (filename)."""
    admin, redirect = _require_admin(request)
    if redirect:
        return redirect
    try:
        count = storage.delete_bundle(username, prefix, filename=filename or None)
        msg = f"Deleted {count} bundle(s)."
    except Exception as e:
        msg = f"Delete failed: {e}"
    # Only redirect back inside the admin UI
    target = back if back.startswith("/admin/sessions") else "/admin/sessions"
    sep = "&" if "?" in target else "?"
    from urllib.parse import quote
    return RedirectResponse(f"{target}{sep}msg={quote(msg)}", status_code=302)


@router.post("/sessions/tag")
async def tag_version_form(request: Request, username: str = Form(...), prefix: str = Form(...),
                           filename: str = Form(...), tag: Optional[str] = Form(None),
                           untag: Optional[str] = Form(None), back: str = Form("/admin/sessions")):
    """Tag (= keep) a version, or remove its tag."""
    admin, redirect = _require_admin(request)
    if redirect:
        return redirect
    try:
        if untag:
            ok = storage.set_tag(username, prefix, filename, None)
            msg = "Tag removed." if ok else "Version not found."
        elif tag and tag.strip():
            ok = storage.set_tag(username, prefix, filename, tag, by=admin["username"])
            msg = f"Tagged and kept: {tag.strip()}" if ok else "Version not found."
        else:
            msg = "Enter a tag text."
    except Exception as e:
        msg = f"Tagging failed: {e}"
    target = back if back.startswith("/admin/sessions") else "/admin/sessions"
    sep = "&" if "?" in target else "?"
    from urllib.parse import quote
    return RedirectResponse(f"{target}{sep}msg={quote(msg)}", status_code=302)


@router.get("/devices", response_class=HTMLResponse)
def devices_page(request: Request):
    admin, redirect = _require_admin(request)
    if redirect:
        return redirect
    rows: dict = {}
    for b in storage.list_all_bundles():
        key = (b["username"], b.get("device") or "")
        r = rows.setdefault(key, {"username": key[0], "device": key[1], "last_sync": "",
                                  "sessions": set(), "size": 0, "client_version": ""})
        r["sessions"].add(b["session_id"])
        r["size"] += b["size"]
        if b["modified"] > r["last_sync"]:
            r["last_sync"] = b["modified"]
            r["client_version"] = b.get("client_version", "")
    devices = sorted(rows.values(), key=lambda r: r["last_sync"], reverse=True)
    for r in devices:
        r["sessions"] = len(r["sessions"])
    return templates.TemplateResponse(
        "devices.html", {"request": request, "devices": devices, "active": "devices"})


# ---------------------------------------------------------------------------
# Shares
# ---------------------------------------------------------------------------

@router.get("/shares", response_class=HTMLResponse)
def shares_page(request: Request):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    all_shares = sharing.list_all_shares()
    return templates.TemplateResponse(
        "shares.html",
        {"request": request, "shares": all_shares, "active": "shares"},
    )


@router.post("/shares/{share_id}/revoke")
async def revoke_share_form(request: Request, share_id: str):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect

    try:
        sharing.delete_share(share_id, user["username"], is_admin=True)
    except ValueError:
        pass
    return RedirectResponse("/admin/shares", status_code=302)

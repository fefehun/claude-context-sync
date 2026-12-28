"""
main.py — Claude Sync Central Server (FastAPI).

Endpoints:
  POST   /api/sessions/push                → upload bundle
  GET    /api/sessions                     → list my sessions
  GET    /api/sessions/{prefix}            → download latest bundle for session
  GET    /api/sessions/{prefix}/versions   → list all versions of a session
  DELETE /api/sessions/{prefix}            → delete all versions of a session

  POST   /api/admin/users                  → create user (admin)
  DELETE /api/admin/users/{username}       → delete user (admin)
  GET    /api/admin/users                  → list users (admin)
  GET    /api/admin/sessions               → all sessions, all users (admin)
  GET    /api/admin/dashboard              → storage stats (admin)
  GET    /api/admin/shares                 → list all shares (admin)

  POST   /api/sharing/share                → share a session with another user
  GET    /api/sharing/inbox                → list sessions shared with me
  DELETE /api/sharing/{share_id}           → revoke a share
  POST   /api/sharing/{share_id}/apply     → generate CLAUDE.md content for a shared session
  GET    /api/sharing/{share_id}/bundle    → download the shared bundle

  GET    /admin/                           → web admin dashboard
  GET    /health                           → liveness check
"""

from fastapi import FastAPI, Depends, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from contextlib import asynccontextmanager
from typing import Optional
import os

from . import auth, storage, git_backup, sharing, dashboard

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        msg = auth.bootstrap_admin()
    except ValueError as e:
        msg = f"Admin bootstrap failed: {e}"
    if msg:
        print(f"[bootstrap] {msg}", flush=True)
    try:
        moved = storage.migrate_session_folders()
        if moved:
            print(f"[migrate] moved {moved} bundle(s) so each session lives in one project folder", flush=True)
    except Exception as e:
        print(f"[migrate] WARNING: {e}", flush=True)
    yield


app = FastAPI(title="Claude Sync Server", version="1.1.0", lifespan=lifespan)

MAX_UPLOAD_BYTES = int(os.environ.get("SYNC_MAX_UPLOAD_MB", "500") or 500) * 1024 * 1024

# Mount admin web dashboard
app.include_router(dashboard.router, prefix="/admin")


@app.exception_handler(storage.InvalidPathComponent)
async def invalid_path_handler(request: Request, exc: storage.InvalidPathComponent):
    """Reject unsafe client-supplied names (path traversal attempts) with 400."""
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Sessions — authenticated user scope
# ---------------------------------------------------------------------------

@app.post("/api/sessions/push")
async def push_session(
    project: str = Form(...),
    filename: str = Form(...),
    file: UploadFile = File(...),
    device: Optional[str] = Form(None),
    session_name: Optional[str] = Form(None),
    session_id: Optional[str] = Form(None),
    client_version: Optional[str] = Form(None),
    parent: Optional[str] = Form(None),
    diverged: Optional[str] = Form(None),
    tag: Optional[str] = Form(None),
    backup: Optional[str] = Form(None),
    project_path: Optional[str] = Form(None),
    user: dict = Depends(auth.get_current_user),
):
    """Upload a bundle file. project = project folder name, filename = bundle filename.

    device / session_name / session_id / client_version are optional metadata
    (newer clients); stored next to the bundle and returned by the list endpoints.
    The upload is streamed to disk; only the newest SYNC_KEEP_VERSIONS versions
    of the session are kept.
    """
    meta = {"device": device, "session_name": session_name, "session_id": session_id,
            "client_version": client_version, "parent": parent, "diverged": diverged, "tag": tag,
            "backup": backup, "project_path": project_path}
    try:
        path, size = await storage.save_bundle_stream(
            user["username"], project, filename, file, MAX_UPLOAD_BYTES, meta=meta)
    except storage.EmptyUpload:
        raise HTTPException(status_code=400, detail="Empty file")
    except storage.UploadTooLarge:
        raise HTTPException(status_code=413,
                            detail=f"Bundle too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)")
    git_backup.backup_bundle(path, user["username"])

    return {
        "ok": True,
        "username": user["username"],
        "project": path.parent.name,
        "filename": filename,
        "size": size,
        "device": device or "",
        "session_name": session_name or "",
    }


@app.get("/api/sessions")
def list_sessions(
    project: Optional[str] = None,
    user: dict = Depends(auth.get_current_user),
):
    """List all bundles for the authenticated user."""
    bundles = storage.list_bundles(user["username"], project=project)
    return {"bundles": bundles}


@app.get("/api/sessions/{prefix}/versions")
def list_versions(
    prefix: str,
    user: dict = Depends(auth.get_current_user),
):
    """List all versions of a specific session (by 8-char prefix)."""
    all_bundles = storage.list_bundles(user["username"])
    versions = [b for b in all_bundles if b["filename"].startswith(prefix)]
    if not versions:
        raise HTTPException(status_code=404, detail="No bundles found for this session")
    return {"versions": versions}


@app.get("/api/sessions/{prefix}")
def download_session(
    prefix: str,
    filename: Optional[str] = None,
    user: dict = Depends(auth.get_current_user),
):
    """Download a bundle. If filename is given, download that exact file; otherwise latest."""
    if filename:
        path = storage.get_bundle_by_name(user["username"], filename)
        if path is None:
            raise HTTPException(status_code=404, detail=f"Bundle '{filename}' not found")
    else:
        path = storage.get_latest_bundle(user["username"], prefix)
        if path is None:
            raise HTTPException(status_code=404, detail=f"No bundle found for prefix '{prefix}'")

    return FileResponse(
        path=str(path),
        filename=path.name,
        media_type="application/octet-stream",
    )


@app.delete("/api/sessions/{prefix}")
def delete_session(
    prefix: str,
    filename: Optional[str] = None,
    user: dict = Depends(auth.get_current_user),
):
    """Delete all versions of one of my sessions, or only the version `filename`."""
    count = storage.delete_bundle(user["username"], prefix, filename=filename)
    if count == 0:
        raise HTTPException(status_code=404, detail=f"No bundles found for prefix '{prefix}'")
    return {"ok": True, "deleted": count}


# ---------------------------------------------------------------------------
# Per-project Claude memory
# ---------------------------------------------------------------------------

@app.post("/api/memory/{project}")
async def push_memory(project: str, request: Request, user: dict = Depends(auth.get_current_user)):
    """
    Upsert the memory files of one of my projects.
    JSON body {"files": {name: content}, "bases": {name: sha256 last synced}, "device": "..."}.
    With "bases" (0.9.0 clients) a file changed by another machine meanwhile is
    stored as a conflict copy instead of being overwritten; overwritten versions
    are always kept in the project's .history/.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Expected a JSON body")
    body = body or {}
    ns = body.get("namespace")          # 0.10.0: the device's own memory namespace
    results = storage.save_memory(user["username"], project, body.get("files", {}),
                                  bases=body.get("bases"), device=str(body.get("device", ""))[:100],
                                  ns_device=str(ns)[:100] if ns else None)
    return {"ok": True, "project": project, "files": len(results), "results": results,
            "conflicts": {n: r.split(":", 1)[1] for n, r in results.items() if r.startswith("conflict:")}}


@app.get("/api/memory")
def list_memory(by_device: bool = False, user: dict = Depends(auth.get_current_user)):
    """
    {"projects": {project: {filename: sha256}}} of all my memory projects (0.9.0);
    ?by_device=1 (0.10.0): {project: {"": shared, "<device>": {filename: sha256}}}.
    """
    return {"projects": storage.list_memory_projects(user["username"], by_device=by_device)}


@app.get("/api/memory/{project}")
def get_memory(project: str, device: Optional[str] = None, user: dict = Depends(auth.get_current_user)):
    """Return the memory files of one of my projects (+ sha256); ?device=X: that machine's own memory."""
    files = storage.load_memory(user["username"], project, device or None)
    return {"project": project, "files": files, "hashes": {n: storage._sha(t) for n, t in files.items()}}


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------

@app.post("/api/admin/users")
def create_user(
    username: str = Form(...),
    is_admin: bool = Form(False),
    admin: dict = Depends(auth.require_admin),
):
    """Create a new user and return their token. Token is shown only once."""
    try:
        token = auth.generate_token(username, is_admin=is_admin)
    except ValueError as e:
        status = 409 if "already exists" in str(e) else 400
        raise HTTPException(status_code=status, detail=str(e))
    return {
        "ok": True,
        "username": username,
        "token": token,
        "warning": "Store this token safely — it will not be shown again.",
    }


@app.delete("/api/admin/users/{username}")
def delete_user(
    username: str,
    admin: dict = Depends(auth.require_admin),
):
    try:
        auth.delete_user(username)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True, "deleted": username}


@app.get("/api/admin/users")
def list_users(admin: dict = Depends(auth.require_admin)):
    return {"users": auth.list_users()}


@app.get("/api/admin/sessions")
def admin_list_sessions(admin: dict = Depends(auth.require_admin)):
    """List all bundles from all users."""
    return {"bundles": storage.list_all_bundles()}


@app.post("/api/sessions/{prefix}/tag")
def tag_version(prefix: str, filename: str = Form(...), tag: str = Form(...),
                user: dict = Depends(auth.get_current_user)):
    """Tag (= keep) one of my versions."""
    if not tag.strip():
        raise HTTPException(status_code=400, detail="Empty tag")
    if not storage.set_tag(user["username"], prefix, filename, tag, by=user["username"]):
        raise HTTPException(status_code=404, detail="Version not found")
    return {"ok": True, "filename": filename, "tag": tag.strip()[:storage.MAX_TAG_LENGTH]}


@app.delete("/api/sessions/{prefix}/tag")
def untag_version(prefix: str, filename: str, user: dict = Depends(auth.get_current_user)):
    """Remove the tag of one of my versions (it returns to normal retention)."""
    if not storage.set_tag(user["username"], prefix, filename, None):
        raise HTTPException(status_code=404, detail="Version not found")
    return {"ok": True, "filename": filename}


@app.post("/api/admin/sessions/{username}/{prefix}/tag")
def admin_tag_version(username: str, prefix: str, filename: str = Form(...), tag: str = Form(...),
                      admin: dict = Depends(auth.require_admin)):
    if not tag.strip():
        raise HTTPException(status_code=400, detail="Empty tag")
    if not storage.set_tag(username, prefix, filename, tag, by=admin["username"]):
        raise HTTPException(status_code=404, detail="Version not found")
    return {"ok": True}


@app.delete("/api/admin/sessions/{username}/{prefix}/tag")
def admin_untag_version(username: str, prefix: str, filename: str, admin: dict = Depends(auth.require_admin)):
    if not storage.set_tag(username, prefix, filename, None):
        raise HTTPException(status_code=404, detail="Version not found")
    return {"ok": True}


@app.delete("/api/admin/sessions/{username}/{prefix}")
def admin_delete_session(
    username: str,
    prefix: str,
    filename: Optional[str] = None,
    admin: dict = Depends(auth.require_admin),
):
    """Admin: delete all versions of any user's session, or only the version `filename`."""
    count = storage.delete_bundle(username, prefix, filename=filename)
    if count == 0:
        raise HTTPException(status_code=404, detail="No matching bundles")
    return {"ok": True, "deleted": count}


@app.get("/api/admin/dashboard")
def admin_dashboard(admin: dict = Depends(auth.require_admin)):
    stats = storage.get_storage_stats()
    stats["total_mb"] = round(stats["total_bytes"] / (1024 * 1024), 2)
    return stats


@app.get("/api/admin/shares")
def admin_list_shares(admin: dict = Depends(auth.require_admin)):
    """List all shares (admin only)."""
    return {"shares": sharing.list_all_shares()}


# ---------------------------------------------------------------------------
# Sharing endpoints
# ---------------------------------------------------------------------------

@app.post("/api/sharing/share")
def share_session_endpoint(
    session_prefix: str = Form(...),
    project: str = Form(...),
    share_with: str = Form(...),
    message: str = Form(""),
    user: dict = Depends(auth.get_current_user),
):
    """Share a session bundle with another user (or '*' for everyone)."""
    # Verify the session prefix exists for this user
    bundle = storage.get_latest_bundle(user["username"], session_prefix)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"No bundle found for prefix '{session_prefix}'")

    share_id = sharing.create_share(
        session_prefix=session_prefix,
        project=project,
        shared_by=user["username"],
        shared_with=share_with,
        message=message,
    )
    return {
        "ok": True,
        "share_id": share_id,
        "session_prefix": session_prefix,
        "shared_with": share_with,
    }


@app.get("/api/sharing/inbox")
def sharing_inbox(user: dict = Depends(auth.get_current_user)):
    """List sessions shared with the current user."""
    return {"shares": sharing.list_inbox(user["username"])}


@app.delete("/api/sharing/{share_id}")
def revoke_share(
    share_id: str,
    user: dict = Depends(auth.get_current_user),
):
    """Revoke a share. Owner or admin can revoke."""
    try:
        sharing.delete_share(share_id, user["username"], user["is_admin"])
    except ValueError as e:
        raise HTTPException(status_code=404 if "not found" in str(e) else 403, detail=str(e))
    return {"ok": True, "revoked": share_id}


def _recent_user_messages(bundle: dict, limit: int = 5) -> list:
    """Last `limit` typed user prompts of a bundle (session.messages, type 'user'), 200 chars each."""
    messages = (bundle.get("session") or {}).get("messages") or bundle.get("messages") or []
    texts = []
    for m in messages:
        if not isinstance(m, dict) or m.get("isMeta"):
            continue
        if m.get("type") != "user" and m.get("role") not in ("user", "human"):
            continue
        content = (m.get("message") or {}).get("content", m.get("content", ""))
        if isinstance(content, list):
            content = " ".join(b.get("text", "") for b in content
                               if isinstance(b, dict) and b.get("type") == "text")
        text = " ".join(str(content).split())
        if text and not text.startswith("<"):
            texts.append(text[:200])
    return texts[-limit:]


@app.post("/api/sharing/{share_id}/apply")
def apply_share(
    share_id: str,
    user: dict = Depends(auth.get_current_user),
):
    """Return CLAUDE.md content for injecting a shared session's context."""
    share = sharing.get_share(share_id)
    if share is None:
        raise HTTPException(status_code=404, detail="Share not found")

    # Check access
    if share["shared_with"] not in (user["username"], "*") and not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Not authorized to access this share")

    # Get bundle path from the owner's storage
    bundle_path = storage.get_latest_bundle(share["shared_by"], share["session_prefix"])
    if bundle_path is None:
        raise HTTPException(status_code=404, detail="Bundle not found on server")

    # Extract context from bundle
    import json as _json
    import gzip

    try:
        raw = bundle_path.read_bytes()
        # Try gzip first
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
        data = _json.loads(raw)
        human_msgs = _recent_user_messages(data)
    except Exception:
        human_msgs = []  # e.g. encrypted bundle: no readable context

    from datetime import datetime
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    last_activity = share.get("created_at", "")[:19].replace("T", " ")

    lines = [
        "<!-- claude-sync:start -->",
        f"## Team Context (auto-updated: {now})",
        "",
        f"### {share['shared_by']} — {share['project']}",
        f"Last activity: {last_activity}",
    ]
    if human_msgs:
        lines.append("Recent messages:")
        for msg in human_msgs:
            lines.append(f"- {msg}")
    lines.append("<!-- claude-sync:end -->")

    return {"ok": True, "claude_md_content": "\n".join(lines), "share_id": share_id}


@app.get("/api/sharing/{share_id}/bundle")
def download_shared_bundle(
    share_id: str,
    user: dict = Depends(auth.get_current_user),
):
    """Download the bundle associated with a share."""
    share = sharing.get_share(share_id)
    if share is None:
        raise HTTPException(status_code=404, detail="Share not found")

    # Check access
    if share["shared_with"] not in (user["username"], "*") and not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Not authorized to access this share")

    bundle_path = storage.get_latest_bundle(share["shared_by"], share["session_prefix"])
    if bundle_path is None:
        raise HTTPException(status_code=404, detail="Bundle not found")

    return FileResponse(
        path=str(bundle_path),
        filename=bundle_path.name,
        media_type="application/octet-stream",
    )

"""
storage.py — Bundle storage on disk.

Layout:
  {DATA_DIR}/sessions/{username}/{project}/{bundle_file}

bundle_file format: {session_id}_{YYYYMMDD-HHMMSS}.bundle.gz[.enc]

Each bundle may have an optional metadata sidecar {bundle_file}.meta.json with
device / session_name / session_id (sent by newer clients). Sidecars are never
treated as bundles.
"""

import json
import os
import shutil
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

DATA_DIR = Path(os.environ.get("SYNC_DATA_DIR", "/data"))
SESSIONS_DIR = DATA_DIR / "sessions"

MAX_NAME_LENGTH = 200

# Optional metadata sidecar written next to each bundle: {bundle_file}.meta.json
META_SUFFIX = ".meta.json"
META_FIELDS = ("device", "session_name", "session_id")
MAX_META_LENGTH = 200


class InvalidPathComponent(ValueError):
    """Raised when a client-supplied name is not safe to use as a path component."""


def safe_component(value: str, kind: str = "name") -> str:
    """
    Validate a single client-supplied path component (username, project, filename).

    Human-readable names (spaces, accents) are allowed, but anything that could
    escape the intended directory is rejected: path separators, '.', '..',
    leading dots, control characters and overly long values.
    """
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_LENGTH:
        raise InvalidPathComponent(f"Invalid {kind}")
    if "/" in value or "\\" in value or value.startswith("."):
        raise InvalidPathComponent(f"Invalid {kind}")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise InvalidPathComponent(f"Invalid {kind}")
    return value


def _ensure_inside(path: Path, root: Path) -> Path:
    """Defense in depth: make sure the resolved path stays inside root."""
    resolved = path.resolve()
    if resolved != root.resolve() and root.resolve() not in resolved.parents:
        raise InvalidPathComponent("Path escapes storage directory")
    return path


def _user_dir(username: str) -> Path:
    safe_component(username, "username")
    return _ensure_inside(SESSIONS_DIR / username, SESSIONS_DIR)


def is_meta_file(path: Path) -> bool:
    return path.name.endswith(META_SUFFIX)


def _is_bundle_file(path: Path) -> bool:
    return path.is_file() and not is_meta_file(path)


def _meta_path(bundle_path: Path) -> Path:
    return bundle_path.with_name(bundle_path.name + META_SUFFIX)


def read_meta(bundle_path: Path) -> dict:
    """Return the sidecar metadata of a bundle ({} when missing or unreadable)."""
    try:
        data = json.loads(_meta_path(bundle_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _clean_meta(meta: Optional[dict]) -> dict:
    """Keep only known fields as single-line strings of bounded length."""
    cleaned = {}
    for key in META_FIELDS:
        value = (meta or {}).get(key)
        if value is None:
            continue
        value = " ".join(str(value).split())[:MAX_META_LENGTH]
        if value:
            cleaned[key] = value
    return cleaned


def save_bundle(username: str, project: str, filename: str, data: bytes,
                meta: Optional[dict] = None) -> Path:
    safe_component(project, "project")
    safe_component(filename, "filename")
    if filename.endswith(META_SUFFIX):
        raise InvalidPathComponent("Invalid filename")
    base = _user_dir(username)
    dest_dir = _ensure_inside(base / project, base)
    dest = _ensure_inside(dest_dir / filename, dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    cleaned = _clean_meta(meta)
    if cleaned:
        cleaned["uploaded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _meta_path(dest).write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def list_bundles(username: str, project: Optional[str] = None) -> list[dict]:
    """List all bundles for a user, optionally filtered by project."""
    base = _user_dir(username)
    if not base.exists():
        return []
    results = []
    if project:
        safe_component(project, "project")
    projects = [base / project] if project else list(base.iterdir())
    for proj_dir in projects:
        if not proj_dir.is_dir():
            continue
        for f in sorted(proj_dir.iterdir()):
            if not _is_bundle_file(f):
                continue
            meta = read_meta(f)
            results.append({
                "project": proj_dir.name,
                "filename": f.name,
                "size": f.stat().st_size,
                "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(),
                "session_prefix": f.name[:8],
                # Optional metadata; empty for bundles pushed by older clients
                "session_id": meta.get("session_id") or f.name.split("_", 1)[0],
                "session_name": meta.get("session_name", ""),
                "device": meta.get("device", ""),
            })
    return results


def list_all_bundles() -> list[dict]:
    """List all bundles for all users (admin only)."""
    if not SESSIONS_DIR.exists():
        return []
    results = []
    for user_dir in SESSIONS_DIR.iterdir():
        if not user_dir.is_dir():
            continue
        for entry in list_bundles(user_dir.name):
            entry["username"] = user_dir.name
            results.append(entry)
    return results


def get_latest_bundle(username: str, session_prefix: str) -> Optional[Path]:
    """Return the most recent bundle matching the session prefix."""
    base = _user_dir(username)
    if not base.exists():
        return None
    candidates = []
    for proj_dir in base.iterdir():
        if not proj_dir.is_dir():
            continue
        for f in proj_dir.iterdir():
            if _is_bundle_file(f) and f.name.startswith(session_prefix):
                candidates.append(f)
    if not candidates:
        return None
    return max(candidates, key=lambda f: f.stat().st_mtime)


def get_bundle_by_name(username: str, filename: str) -> Optional[Path]:
    """Return a specific bundle by exact filename."""
    safe_component(filename, "filename")
    base = _user_dir(username)
    if not base.exists():
        return None
    for proj_dir in base.iterdir():
        if not proj_dir.is_dir():
            continue
        candidate = proj_dir / filename
        if _is_bundle_file(candidate):
            return candidate
    return None


def delete_bundle(username: str, session_prefix: str) -> int:
    """Delete all bundles matching the session prefix. Returns count deleted."""
    base = _user_dir(username)
    if not base.exists():
        return 0
    count = 0
    for proj_dir in base.iterdir():
        if not proj_dir.is_dir():
            continue
        for f in list(proj_dir.iterdir()):
            if _is_bundle_file(f) and f.name.startswith(session_prefix):
                f.unlink()
                _meta_path(f).unlink(missing_ok=True)
                count += 1
    return count


def get_storage_stats() -> dict:
    """Return total storage usage stats."""
    if not SESSIONS_DIR.exists():
        return {"total_bytes": 0, "total_bundles": 0, "users": 0}
    total_bytes = 0
    total_bundles = 0
    users = 0
    for user_dir in SESSIONS_DIR.iterdir():
        if not user_dir.is_dir():
            continue
        users += 1
        for proj_dir in user_dir.iterdir():
            if not proj_dir.is_dir():
                continue
            for f in proj_dir.iterdir():
                if _is_bundle_file(f):
                    total_bytes += f.stat().st_size
                    total_bundles += 1
    return {"total_bytes": total_bytes, "total_bundles": total_bundles, "users": users}

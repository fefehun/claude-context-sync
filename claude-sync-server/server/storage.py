"""
storage.py — Bundle storage on disk.

Layout:
  {DATA_DIR}/sessions/{username}/{project}/{bundle_file}

bundle_file format: {session_id}_{YYYYMMDD-HHMMSS}.bundle.gz[.enc]

Each bundle may have an optional metadata sidecar {bundle_file}.meta.json with
device / session_name / session_id (sent by newer clients). Sidecars are never
treated as bundles.
"""

import gzip
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

DATA_DIR = Path(os.environ.get("SYNC_DATA_DIR", "/data"))
SESSIONS_DIR = DATA_DIR / "sessions"

MAX_NAME_LENGTH = 200

# Optional metadata sidecar written next to each bundle: {bundle_file}.meta.json
META_SUFFIX = ".meta.json"
META_FIELDS = ("device", "session_name", "session_id", "client_version", "parent", "diverged", "tag", "backup",
               "project_path")
MAX_META_LENGTH = 200
MAX_PATH_LENGTH = 1024      # project_path: the session's original working folder (0.8.6)
PATH_SCAN_BYTES = 64 * 1024 * 1024  # old bundles: look for the first "cwd" in this much decompressed text
_SCAN_MARK = f"{PATH_SCAN_BYTES // (1024 * 1024)}MB"
_CWD_JSON_RE = re.compile(r'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')

MAX_TAG_LENGTH = 100

# Keep only the newest N UNTAGGED versions of each session (0 = keep all);
# tagged versions are kept forever (tag = keep)
KEEP_VERSIONS = int(os.environ.get("SYNC_KEEP_VERSIONS", "3") or 0)
UPLOAD_CHUNK = 1024 * 1024
TMP_PREFIX = ".upload-"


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
    # Hidden files are in-progress uploads (or other housekeeping), never bundles
    return path.is_file() and not is_meta_file(path) and not path.name.startswith(".")


def session_key(filename: str) -> str:
    """Session id part of a bundle filename: '<session-id>_<timestamp>.bundle...'."""
    return filename.split("_", 1)[0]


def _looks_encoded(project: str) -> bool:
    """Project folder names sent by clients < 0.6.2 were Claude's encoded paths."""
    return project.startswith("-") or bool(re.match(r"^[A-Za-z]--", project))


def _session_bundles(base: Path, key: str) -> list:
    """All bundle files of one session (any project folder) for a user."""
    found = []
    if not base.exists():
        return found
    for proj_dir in base.iterdir():
        if not proj_dir.is_dir():
            continue
        for f in proj_dir.iterdir():
            if _is_bundle_file(f) and session_key(f.name) == key:
                found.append(f)
    return found


def _move_bundle(src: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    os.replace(src, dest_dir / src.name)
    meta = _meta_path(src)
    if meta.exists():
        os.replace(meta, dest_dir / meta.name)
    _remove_if_empty(src.parent)


def _remove_if_empty(directory: Path) -> None:
    try:
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    except OSError:
        pass


def _resolve_project_dir(base: Path, project: str, key: str) -> Path:
    """
    Keep all versions of a session in ONE project folder:
    - if the incoming name is a legacy encoded path and the session already has
      versions elsewhere, use that folder;
    - otherwise the incoming (readable) name wins and older versions are moved there.
    """
    target = _ensure_inside(base / project, base)
    existing_dirs = {f.parent for f in _session_bundles(base, key)} - {target}
    if not existing_dirs:
        return target
    if _looks_encoded(project):
        return sorted(existing_dirs)[0]
    for old in _session_bundles(base, key):
        if old.parent != target:
            _move_bundle(old, target)
    return target


def prune_versions(username: str, key: str, keep: Optional[int] = None) -> int:
    """Delete all but the newest `keep` versions of a session. Returns the number deleted."""
    keep = KEEP_VERSIONS if keep is None else keep
    if keep <= 0:
        return 0
    bundles = sorted((f for f in _session_bundles(_user_dir(username), key) if not read_meta(f).get("tag")),
                     key=lambda f: (f.name.split("_", 1)[-1], f.stat().st_mtime), reverse=True)
    removed = 0
    for old in bundles[keep:]:
        old.unlink(missing_ok=True)
        _meta_path(old).unlink(missing_ok=True)
        _remove_if_empty(old.parent)
        removed += 1
    return removed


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
        if key == "project_path":   # keep spaces as they are; only one line, bounded
            value = str(value).replace("\r", "").replace("\n", "").strip()[:MAX_PATH_LENGTH]
        else:
            value = " ".join(str(value).split())[:MAX_META_LENGTH]
        if value:
            cleaned[key] = value
    return cleaned


class UploadTooLarge(Exception):
    pass


class EmptyUpload(Exception):
    pass


def _prepare_destination(username: str, project: str, filename: str) -> Path:
    safe_component(project, "project")
    safe_component(filename, "filename")
    if filename.endswith(META_SUFFIX):
        raise InvalidPathComponent("Invalid filename")
    base = _user_dir(username)
    dest_dir = _resolve_project_dir(base, project, session_key(filename))
    dest = _ensure_inside(dest_dir / filename, dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    return dest


def _finalize(dest: Path, username: str, meta: Optional[dict]) -> Path:
    cleaned = _clean_meta(meta)
    if cleaned.get("tag"):
        cleaned["tag"] = cleaned["tag"][:MAX_TAG_LENGTH]
        cleaned["tagged_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cleaned["tagged_by"] = cleaned.get("device", "")
    if cleaned:
        cleaned["uploaded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _meta_path(dest).write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    prune_versions(username, session_key(dest.name))
    return dest


def save_bundle(username: str, project: str, filename: str, data: bytes,
                meta: Optional[dict] = None) -> Path:
    """Store a bundle given as bytes (small uploads / tests)."""
    if not data:
        raise EmptyUpload()
    dest = _prepare_destination(username, project, filename)
    tmp = dest.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex}")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return _finalize(dest, username, meta)


async def save_bundle_stream(username: str, project: str, filename: str, upload,
                             max_bytes: int, meta: Optional[dict] = None) -> tuple:
    """
    Stream an UploadFile to disk in chunks (memory stays small regardless of size).
    Written to a hidden temp file and renamed into place only when complete, so a
    failed or oversized upload never leaves a partial bundle. Returns (path, size).
    """
    dest = _prepare_destination(username, project, filename)
    tmp = dest.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex}")
    size = 0
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = await upload.read(UPLOAD_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise UploadTooLarge()
                out.write(chunk)
        if size == 0:
            raise EmptyUpload()
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        _remove_if_empty(dest.parent)
        raise
    return _finalize(dest, username, meta), size


def scan_project_path(bundle_path: Path) -> str:
    """The first "cwd" recorded in a bundle ("" if none found early / encrypted / unreadable)."""
    if bundle_path.name.endswith(".enc"):
        return ""
    try:
        opener = gzip.open if bundle_path.name.endswith(".gz") else open
        with opener(bundle_path, "rb") as f:
            # Chunk by chunk with a small overlap (a match may span two chunks),
            # so memory stays small even when the first cwd is far in.
            tail, read = b"", 0
            while read < PATH_SCAN_BYTES:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                read += len(chunk)
                text = (tail + chunk).decode("utf-8", errors="replace")
                m = _CWD_JSON_RE.search(text)
                if m:
                    value = json.loads(m.group(1))
                    return value.strip()[:MAX_PATH_LENGTH] if isinstance(value, str) else ""
                tail = (tail + chunk)[-(2 * MAX_PATH_LENGTH + 64):]
    except Exception:
        pass
    return ""


def _write_meta(bundle_path: Path, meta: dict) -> None:
    tmp = bundle_path.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex}")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _meta_path(bundle_path))


def project_path_of(bundle_path: Path, meta: dict) -> str:
    """
    The session's original working folder. Sent by 0.8.6+ clients; for older
    bundles it is read once from the bundle itself and cached in the sidecar.
    """
    # "project_path_scanned" = the scan limit used; a larger limit rescans the misses
    if meta.get("project_path") or meta.get("project_path_scanned") == _SCAN_MARK:
        return meta.get("project_path", "")
    value = scan_project_path(bundle_path)
    try:
        cached = dict(meta) if meta else {"session_id": session_key(bundle_path.name)}
        cached["project_path"] = value
        cached["project_path_scanned"] = _SCAN_MARK
        _write_meta(bundle_path, cached)
    except Exception:
        pass
    return value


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
                "session_id": meta.get("session_id") or session_key(f.name),
                "session_name": meta.get("session_name", ""),
                "device": meta.get("device", ""),
                "client_version": meta.get("client_version", ""),
                "tag": meta.get("tag", ""),
                "tagged_at": meta.get("tagged_at", ""),
                "tagged_by": meta.get("tagged_by", ""),
                "parent": meta.get("parent", ""),
                "diverged": str(meta.get("diverged", "")).lower() in ("1", "true", "yes"),
                "backup": str(meta.get("backup", "")).lower() in ("1", "true", "yes"),
                "project_path": project_path_of(f, meta),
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


PREFIX_RE = re.compile(r"^[0-9A-Fa-f-]{8,36}$")


def set_tag(username: str, session_prefix: str, filename: str, tag: Optional[str], by: str = "") -> bool:
    """Tag (keep) a version or remove its tag (tag=None). Untagging re-applies retention."""
    if not PREFIX_RE.match(session_prefix or ""):
        raise InvalidPathComponent("Invalid session id prefix (at least 8 hex characters)")
    safe_component(filename, "filename")
    if not filename.startswith(session_prefix):
        raise InvalidPathComponent("Filename does not belong to this session")
    path = get_bundle_by_name(username, filename)
    if path is None:
        return False
    meta = read_meta(path) or {"session_id": session_key(filename)}
    if tag:
        meta["tag"] = " ".join(str(tag).split())[:MAX_TAG_LENGTH]
        meta["tagged_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta["tagged_by"] = by
    else:
        for k in ("tag", "tagged_at", "tagged_by"):
            meta.pop(k, None)
    tmp = path.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex}")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _meta_path(path))
    if not tag:
        prune_versions(username, session_key(filename))
    return True


def delete_bundle(username: str, session_prefix: str, filename: Optional[str] = None) -> int:
    """
    Delete versions of a session: all of them, or only `filename` if given.
    The prefix must be at least 8 hex characters so a short prefix can't wipe
    many sessions. Returns the number of bundles deleted.
    """
    if not PREFIX_RE.match(session_prefix or ""):
        raise InvalidPathComponent("Invalid session id prefix (at least 8 hex characters)")
    if filename is not None:
        safe_component(filename, "filename")
        if not filename.startswith(session_prefix):
            raise InvalidPathComponent("Filename does not belong to this session")
    base = _user_dir(username)
    if not base.exists():
        return 0
    count = 0
    for proj_dir in list(base.iterdir()):
        if not proj_dir.is_dir():
            continue
        for f in list(proj_dir.iterdir()):
            if not _is_bundle_file(f) or not f.name.startswith(session_prefix):
                continue
            if filename is not None and f.name != filename:
                continue
            f.unlink()
            _meta_path(f).unlink(missing_ok=True)
            count += 1
        _remove_if_empty(proj_dir)
    return count


_CWD_RE = re.compile(r'"cwd":\s*"([^"]{1,500})"')


def _project_name_from_bundle(bundle: Path) -> str:
    """Last folder of the first recorded cwd in a (gzip) bundle; '' if unknown/encrypted."""
    if bundle.name.endswith(".enc"):
        return ""
    try:
        import gzip
        opener = gzip.open if bundle.name.endswith(".gz") else open
        with opener(bundle, "rb") as fh:
            head = fh.read(512 * 1024).decode("utf-8", errors="replace")
        m = _CWD_RE.search(head)
        if not m:
            return ""
        cwd = m.group(1).replace("\\\\", "/").replace("\\", "/").rstrip("/")
        return cwd.split("/")[-1].strip()
    except Exception:
        return ""


def migrate_session_folders() -> int:
    """
    One-time cleanup: versions of the same session spread over several project
    folders (legacy encoded names vs readable names) are moved into one folder:
    the readable one if any, else the folder of the newest version.
    Returns the number of bundles moved.
    """
    moved = 0
    if not SESSIONS_DIR.exists():
        return 0
    for user_dir in SESSIONS_DIR.iterdir():
        if not user_dir.is_dir():
            continue
        by_session: dict = {}
        for proj_dir in user_dir.iterdir():
            if not proj_dir.is_dir():
                continue
            for f in proj_dir.iterdir():
                if _is_bundle_file(f):
                    by_session.setdefault(session_key(f.name), []).append(f)
        for files in by_session.values():
            dirs = {f.parent for f in files}
            readable = sorted(d for d in dirs if not _looks_encoded(d.name))
            if len(dirs) < 2 and readable:
                continue
            if readable:
                target = readable[0]
            else:
                # Only legacy encoded folders: derive the readable name from the
                # session's working directory recorded inside the newest bundle
                newest = max(files, key=lambda f: f.stat().st_mtime)
                name = _project_name_from_bundle(newest)
                if name:
                    try:
                        target = _ensure_inside(user_dir / safe_component(name, "project"), user_dir)
                    except InvalidPathComponent:
                        target = newest.parent
                else:
                    target = newest.parent
            for f in files:
                if f.parent != target:
                    _move_bundle(f, target)
                    moved += 1
    return moved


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


# ---------------------------------------------------------------------------
# Per-project Claude memory (~/.claude/projects/<project>/memory/*)
# Layout: {DATA_DIR}/memory/{username}/{project}/{file}
# ---------------------------------------------------------------------------

MEMORY_DIR = DATA_DIR / "memory"
MAX_MEMORY_FILE = 1024 * 1024        # 1 MB per file
MAX_MEMORY_TOTAL = 10 * 1024 * 1024  # 10 MB per push


MEMORY_HISTORY = ".history"          # every overwritten version is kept here


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _conflict_name(name: str, device: str, ts: str) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    dev = re.sub(r"[^A-Za-z0-9_-]+", "-", device or "unknown").strip("-")[:40] or "unknown"
    return f"{stem}.conflict-{dev}-{ts}" + (f".{ext}" if ext else "")


DEVICES_DIR = ".devices"             # per-device memory: <project>/.devices/<device>/ (0.10.0)


def _memory_root(username: str, project: str, ns_device: Optional[str] = None) -> Path:
    """The project's shared (legacy) memory folder, or the per-device one when ns_device is given."""
    safe_component(username, "username")
    safe_component(project, "project")
    root = _ensure_inside(MEMORY_DIR / username / project, MEMORY_DIR)
    if ns_device:
        safe_component(ns_device, "device")
        if ns_device.startswith("."):
            raise InvalidPathComponent("Invalid device")
        root = _ensure_inside(root / DEVICES_DIR / ns_device, root)
    return root


def save_memory(username: str, project: str, files: dict, bases: Optional[dict] = None,
                device: str = "", ns_device: Optional[str] = None) -> dict:
    """
    Upsert memory files of a project; never deletes and never loses a version.

    bases (0.9.0 clients): {name: sha256 of the server version the client last
    synced, "" if it never saw one}. If the server version changed meanwhile
    (another machine), the upload is stored as a conflict copy
    <stem>.conflict-<device>-<time>.<ext> instead of overwriting. Without bases
    (older clients) the file is overwritten. Every overwritten version is kept
    in <project>/.history/. Returns {name: created|updated|unchanged|conflict:<copy>}.
    ns_device (0.10.0 clients): store in the device's own namespace
    <project>/.devices/<device>/, so two machines never touch each other's files.
    """
    if not isinstance(files, dict):
        raise InvalidPathComponent("files must be an object")
    if bases is not None and not isinstance(bases, dict):
        raise InvalidPathComponent("bases must be an object")
    total = 0
    for name, content in files.items():
        safe_component(name, "filename")
        if name.startswith("."):
            raise InvalidPathComponent("Invalid filename")
        if not isinstance(content, str):
            raise InvalidPathComponent("file content must be text")
        size = len(content.encode("utf-8"))
        if size > MAX_MEMORY_FILE:
            raise InvalidPathComponent(f"memory file too large: {name}")
        total += size
    if total > MAX_MEMORY_TOTAL:
        raise InvalidPathComponent("memory push too large")
    root = _memory_root(username, project, ns_device)
    root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    results = {}

    def write(dest: Path, content: str):
        tmp = dest.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex}")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, dest)

    for name, content in files.items():
        dest = _ensure_inside(root / name, root)
        current = dest.read_text(encoding="utf-8", errors="replace") if dest.is_file() else None
        if current == content:
            results[name] = "unchanged"
            continue
        if current is None:
            write(dest, content)
            results[name] = "created"
            continue
        if bases is not None and str(bases.get(name, "")) != _sha(current):
            copy = _conflict_name(name, device, ts)
            write(_ensure_inside(root / copy, root), content)
            results[name] = f"conflict:{copy}"
            continue
        hist = root / MEMORY_HISTORY
        hist.mkdir(exist_ok=True)
        write(_ensure_inside(hist / f"{name}.{ts}", hist), current)
        write(dest, content)
        results[name] = "updated"
    return results


def memory_hashes(username: str, project: str, ns_device: Optional[str] = None) -> dict:
    """{filename: sha256} of a project's memory ({} if none)."""
    return {name: _sha(text) for name, text in load_memory(username, project, ns_device).items()}


def memory_devices(username: str, project: str) -> list:
    root = _memory_root(username, project) / DEVICES_DIR
    return sorted(d.name for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")) \
        if root.is_dir() else []


def list_memory_projects(username: str, by_device: bool = False) -> dict:
    """
    {project: {filename: sha256}} of every memory project of a user (shared memory);
    by_device: {project: {"": shared hashes, "<device>": hashes, ...}}.
    """
    safe_component(username, "username")
    base = MEMORY_DIR / username
    if not base.is_dir():
        return {}
    out = {}
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        if by_device:
            entry = {"": memory_hashes(username, d.name)}
            for dev in memory_devices(username, d.name):
                entry[dev] = memory_hashes(username, d.name, dev)
            out[d.name] = entry
        else:
            out[d.name] = memory_hashes(username, d.name)
    return out


def load_memory(username: str, project: str, ns_device: Optional[str] = None) -> dict:
    """Return {filename: content} of a project's memory ({} if none); ns_device: that device's own memory."""
    root = _memory_root(username, project, ns_device)
    if not root.is_dir():
        return {}
    out = {}
    for f in sorted(root.iterdir()):
        if f.is_file() and not f.name.startswith("."):
            out[f.name] = f.read_text(encoding="utf-8", errors="replace")
    return out

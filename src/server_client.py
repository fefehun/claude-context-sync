"""
server_client.py — HTTP client for the Claude Sync Central Server.

Used by sync-push, sync-pull, sync-list when a server URL is configured.
Falls back to git when server is unavailable.
"""

import os
import json
from pathlib import Path
from typing import Optional

CONFIG_DIR = Path.home() / ".claude-context-sync"
SERVER_CONFIG_FILE = CONFIG_DIR / "server.json"


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def get_server_config() -> dict:
    if not SERVER_CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(SERVER_CONFIG_FILE.read_text())
    except Exception:
        return {}


def save_server_config(data: dict):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SERVER_CONFIG_FILE.write_text(json.dumps(data, indent=2))


class ServerUnavailable(RuntimeError):
    """The configured server could not be reached (no silent fallback to git)."""


def get_server_url() -> Optional[str]:
    return get_server_config().get("server_url")


def get_token() -> Optional[str]:
    return get_server_config().get("token")


def set_server_url(url: str):
    cfg = get_server_config()
    cfg["server_url"] = url.rstrip("/")
    save_server_config(cfg)


def clear_server_url():
    """Remove the server URL (back to git mode); the token is kept."""
    cfg = get_server_config()
    cfg.pop("server_url", None)
    save_server_config(cfg)


def set_token(token: str):
    cfg = get_server_config()
    cfg["token"] = token
    save_server_config(cfg)


# ---------------------------------------------------------------------------
# HTTP operations
# ---------------------------------------------------------------------------

def _headers() -> dict:
    token = get_token()
    if not token:
        raise RuntimeError("No server token configured. Run: claude-sync token --save TOKEN")
    return {"Authorization": f"Bearer {token}"}


def push_bundle(bundle_path: Path, project: str, metadata: Optional[dict] = None) -> dict:
    """Upload a bundle file to the server. Returns server response dict.

    metadata (optional): device / session_name / session_id sent as extra form
    fields. Servers that don't know these fields simply ignore them.
    """
    import urllib.request
    import urllib.parse

    url = get_server_url()
    if not url:
        raise RuntimeError("No server URL configured")

    try:
        import requests
    except ImportError:
        raise RuntimeError("requests library required for server mode: pip install requests")
    form = {"project": project, "filename": bundle_path.name}
    for key in ("device", "session_name", "session_id", "client_version", "parent", "diverged", "tag", "backup",
                "project_path"):
        if metadata and metadata.get(key):
            form[key] = str(metadata[key])
    # Streamed multipart body (0.8.3): requests' files= builds the whole body in
    # memory, which for multi-GB bundles means GBs of RAM.
    body = _StreamingMultipart(form, bundle_path)
    try:
        resp = requests.post(
            f"{url}/api/sessions/push",
            headers={**_headers(), "Content-Type": body.content_type, "Content-Length": str(len(body))},
            data=body,
            timeout=(30, 3600),
        )
    finally:
        body.close()
    resp.raise_for_status()
    return resp.json()


class _StreamingMultipart:
    """multipart/form-data body read sequentially from small parts + the bundle file."""

    def __init__(self, fields: dict, file_path: Path, file_field: str = "file"):
        import uuid as _uuid
        self.boundary = f"claude-sync-{_uuid.uuid4().hex}"
        pre = b"".join(
            (f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n").encode("utf-8")
            + str(v).encode("utf-8") + b"\r\n"
            for k, v in fields.items())
        pre += (f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
                f"filename=\"{file_path.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode("utf-8")
        post = f"\r\n--{self.boundary}--\r\n".encode("utf-8")
        self._size = len(pre) + file_path.stat().st_size + len(post)
        self._parts = [pre, None, post]
        self._file = open(file_path, "rb")
        self._idx = 0
        self._off = 0

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def __len__(self) -> int:
        return self._size

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 1 << 20
        out = b""
        while len(out) < size and self._idx < 3:
            part = self._parts[self._idx]
            if part is None:
                chunk = self._file.read(size - len(out))
                if chunk:
                    out += chunk
                    continue
                self._idx += 1
                continue
            take = part[self._off:self._off + size - len(out)]
            out += take
            self._off += len(take)
            if self._off >= len(part):
                self._idx += 1
                self._off = 0
        return out

    def close(self) -> None:
        try:
            self._file.close()
        except Exception:
            pass


def list_sessions(project: Optional[str] = None) -> list[dict]:
    """List bundles from server."""
    try:
        import requests
    except ImportError:
        raise RuntimeError("requests library required for server mode: pip install requests")

    url = get_server_url()
    params = {}
    if project:
        params["project"] = project
    resp = requests.get(f"{url}/api/sessions", headers=_headers(), params=params, timeout=30)
    resp.raise_for_status()
    return resp.json().get("bundles", [])


def pull_bundle(session_prefix: str, dest_dir: Path, filename: Optional[str] = None) -> Path:
    """Download a bundle from server. Returns local path of downloaded file."""
    try:
        import requests
    except ImportError:
        raise RuntimeError("requests library required for server mode: pip install requests")

    url = get_server_url()
    params = {}
    if filename:
        params["filename"] = filename
    resp = requests.get(
        f"{url}/api/sessions/{session_prefix}",
        headers=_headers(),
        params=params,
        timeout=120,
        stream=True,
    )
    resp.raise_for_status()

    # Get filename from Content-Disposition or params
    out_filename = filename
    if not out_filename:
        cd = resp.headers.get("content-disposition", "")
        if "filename=" in cd:
            out_filename = cd.split("filename=")[-1].strip().strip('"')
        else:
            out_filename = f"{session_prefix}_download.bundle.gz"

    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / out_filename
    with open(out_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)
    return out_path


def create_admin_user(username: str, is_admin: bool = False) -> dict:
    """Admin: create a new user and get their token."""
    try:
        import requests
    except ImportError:
        raise RuntimeError("requests library required")

    url = get_server_url()
    resp = requests.post(
        f"{url}/api/admin/users",
        headers=_headers(),
        data={"username": username, "is_admin": str(is_admin).lower()},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def share_session(session_prefix: str, project: str, share_with: str, message: str = "") -> dict:
    """Share a session with another user."""
    import requests
    url = get_server_url()
    resp = requests.post(
        f"{url}/api/sharing/share",
        headers=_headers(),
        data={"session_prefix": session_prefix, "project": project, "share_with": share_with, "message": message},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def get_inbox() -> list:
    """List sessions shared with the current user."""
    import requests
    url = get_server_url()
    resp = requests.get(f"{url}/api/sharing/inbox", headers=_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json().get("shares", [])


def download_shared_bundle(share_id: str, out_path: Path) -> Path:
    """Download a shared bundle to out_path."""
    import requests
    url = get_server_url()
    resp = requests.get(f"{url}/api/sharing/{share_id}/bundle", headers=_headers(), stream=True, timeout=60)
    resp.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)
    return out_path


def health_check() -> bool:
    """Return True if server is reachable."""
    try:
        import requests
        url = get_server_url()
        if not url:
            return False
        resp = requests.get(f"{url}/health", timeout=5)
        return resp.status_code == 200
    except Exception:
        return False


def delete_session(session_prefix: str, filename: Optional[str] = None) -> dict:
    """Delete all versions of one of my sessions on the server, or only `filename`."""
    import requests
    url = get_server_url()
    params = {"filename": filename} if filename else {}
    resp = requests.delete(f"{url}/api/sessions/{session_prefix}", headers=_headers(),
                           params=params, timeout=60)
    if resp.status_code == 404:
        return {"deleted": 0}
    resp.raise_for_status()
    return resp.json()


def push_memory(project: str, files: dict, bases: Optional[dict] = None, device: str = "",
                namespace: Optional[str] = None) -> dict:
    """
    Upload the Claude memory files of a project. With `bases` ({name: sha256 last synced})
    the server stores a file changed meanwhile by another machine as a conflict copy.
    """
    import requests
    from urllib.parse import quote
    url = get_server_url()
    body = {"files": files}
    if bases is not None:
        body.update(bases=bases, device=device)
    if namespace:
        body["namespace"] = namespace        # 0.10.0: this device's own memory
    resp = requests.post(f"{url}/api/memory/{quote(project, safe='')}", headers=_headers(),
                         json=body, timeout=120)
    resp.raise_for_status()
    return resp.json()


def list_memory() -> dict:
    """{project: {"": shared hashes, "<device>": {filename: sha256}}} (0.10.0 servers)."""
    import requests
    url = get_server_url()
    resp = requests.get(f"{url}/api/memory", headers=_headers(), params={"by_device": 1}, timeout=60)
    if resp.status_code in (404, 405):
        raise RuntimeError("The server is too old for memory check/sync (needs 0.10.0)")
    resp.raise_for_status()
    projects = resp.json().get("projects", {})
    # a 0.9.0 server ignores by_device: {project: {file: sha}} -> treat it as shared only
    if any(isinstance(v, dict) and v and not all(isinstance(x, dict) for x in v.values())
           for v in projects.values()):
        raise RuntimeError("The server is too old for per-device memory (needs 0.10.0)")
    return projects


def get_memory(project: str, device: Optional[str] = None) -> dict:
    """Return {filename: content} of a project's memory on the server ({} if none/unsupported)."""
    import requests
    from urllib.parse import quote
    url = get_server_url()
    resp = requests.get(f"{url}/api/memory/{quote(project, safe='')}", headers=_headers(),
                        params={"device": device} if device else None, timeout=60)
    if resp.status_code == 404:
        return {}
    resp.raise_for_status()
    return resp.json().get("files", {})


def set_tag(session_prefix: str, filename: str, tag: Optional[str]) -> dict:
    """Tag (keep) a version on the server, or remove its tag (tag=None)."""
    import requests
    url = get_server_url()
    if tag:
        resp = requests.post(f"{url}/api/sessions/{session_prefix}/tag", headers=_headers(),
                             data={"filename": filename, "tag": tag}, timeout=60)
    else:
        resp = requests.delete(f"{url}/api/sessions/{session_prefix}/tag", headers=_headers(),
                               params={"filename": filename}, timeout=60)
    resp.raise_for_status()
    return resp.json()

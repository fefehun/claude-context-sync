"""
sync_core.py - One push/pull/list/tag implementation for BOTH sync modes.

Since 0.8.0 the CLI talks to a `Backend` (server or git) through the same code
path, so features behave identically in git and server mode:
  - versions are listed, grouped and picked the same way
  - `pull <prefix>` always takes the latest version
  - pulls never overwrite a local session unless forced (or imported as a copy)
  - tags (tag = keep), lineage (parent version) and divergence detection
  - a local backup copy of every pushed/pulled bundle
Server-only by nature: users/tokens, sharing, dashboard, retention.
"""

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from . import logger
from .exporter import SessionExporter
from .importer import SessionImporter
from .git_sync import GitSync, readable_folder_name, _read_meta, META_SUFFIX

STATE_FILE = Path.home() / ".claude-context-sync" / "push-state.json"
BACKUP_DIR = Path.home() / ".claude-context-sync" / "backups"


class DivergedError(Exception):
    """Another machine pushed a newer version since this machine last synced the session."""

    def __init__(self, latest: Dict, parent: Optional[str]):
        self.latest = latest
        self.parent = parent
        super().__init__(
            f"{latest.get('device') or 'another device'} pushed a newer version "
            f"({latest.get('filename')}) since this machine last synced the session")


class NotFound(Exception):
    pass


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def _iso_from_ts(ts: str) -> str:
    """'20260307-091500[-123]' -> '2026-03-07T09:15:00[.123]'."""
    if len(ts) >= 15 and ts[8] == "-":
        iso = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}T{ts[9:11]}:{ts[11:13]}:{ts[13:15]}"
        return iso + (f".{ts[16:19]}" if len(ts) >= 19 and ts[15] == "-" else "")
    return ts


def _normalize(entry: Dict) -> Dict:
    """Common version dict for both backends."""
    entry.setdefault("session_id", entry["filename"].split("_", 1)[0])
    entry.setdefault("session_prefix", entry["filename"][:8])
    for k in ("device", "session_name", "client_version", "tag", "tagged_at", "parent", "project", "project_path"):
        entry[k] = entry.get(k) or ""
    for flag in ("diverged", "backup"):
        d = entry.get(flag)
        entry[flag] = d is True or str(d).lower() in ("1", "true", "yes")
    return entry


def _newest(vs: List[Dict]) -> Optional[Dict]:
    """Newest version, ignoring 'saved before overwrite' backups when a real version exists."""
    real = [v for v in vs if not v.get("backup")] or vs
    return max(real, key=lambda v: (v["modified"], v["filename"])) if real else None


class Backend:
    mode = ""

    def describe(self) -> str: ...
    def list_versions(self) -> List[Dict]: ...
    def fetch(self, version: Dict, dest_dir: Path) -> Path: ...
    def push(self, bundle_path: Path, session_id: str, project: str, label: str, meta: Dict) -> Dict: ...
    def delete(self, prefix: str, filename: Optional[str]) -> int: ...
    def set_tag(self, version: Dict, tag: Optional[str]) -> None: ...
    def push_memory(self, project: str, files: Dict[str, str], bases=None, device: str = "",
                    namespace: Optional[str] = None) -> Dict: ...
    def get_memory(self, project: str, device: Optional[str] = None) -> Dict[str, str]: ...
    def list_memory(self) -> Dict[str, Dict[str, str]]: ...

    def memory_key(self, project: str) -> str:
        """Name the remote stores a project's memory under."""
        return project


class ServerBackend(Backend):
    mode = "server"

    def __init__(self, url: str):
        self.url = url

    def describe(self) -> str:
        return self.url

    def _call(self, fn, *args, **kwargs):
        from .server_client import ServerUnavailable
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # requests' ConnectionError/Timeout, HTTP errors
            name = type(e).__name__
            if "Connection" in name or "Timeout" in name:
                raise ServerUnavailable(f"Server {self.url} is not reachable — try again later") from e
            raise

    def list_versions(self) -> List[Dict]:
        from .server_client import list_sessions
        return [_normalize(dict(b)) for b in self._call(list_sessions)]

    def fetch(self, version: Dict, dest_dir: Path) -> Path:
        from .server_client import pull_bundle
        return Path(self._call(pull_bundle, version["session_prefix"], dest_dir, filename=version["filename"]))

    def push(self, bundle_path, session_id, project, label, meta) -> Dict:
        from .server_client import push_bundle
        r = self._call(push_bundle, Path(bundle_path), project or "default", metadata=meta)
        return {"filename": r.get("filename", Path(bundle_path).name), "project": r.get("project", project)}

    def delete(self, prefix, filename) -> int:
        from .server_client import delete_session
        return self._call(delete_session, prefix, filename=filename).get("deleted", 0)

    def set_tag(self, version, tag) -> None:
        from .server_client import set_tag
        self._call(set_tag, version["session_prefix"], version["filename"], tag)

    def push_memory(self, project, files, bases=None, device="", namespace=None) -> Dict:
        from .server_client import push_memory
        return self._call(push_memory, project, files, bases=bases, device=device, namespace=namespace)

    def list_memory(self) -> Dict[str, Dict[str, str]]:
        from .server_client import list_memory
        return self._call(list_memory)

    def get_memory(self, project, device=None) -> Dict[str, str]:
        from .server_client import get_memory
        return self._call(get_memory, project, device)


class GitBackend(Backend):
    mode = "git"

    def __init__(self, repo_url: str):
        self.repo_url = repo_url
        self.git = GitSync(repo_url=repo_url)

    def describe(self) -> str:
        return self.repo_url

    def list_versions(self) -> List[Dict]:
        out = []
        for b in self.git.list_bundles():
            p = Path(b["path"])
            meta = _read_meta(p)
            entry = dict(meta)
            entry.update({
                "filename": b["filename"],
                "project": b["project_folder"],
                "size": p.stat().st_size if p.exists() else 0,
                "modified": _iso_from_ts(b["timestamp"]) if b["timestamp"] else
                datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                "path": str(p),
            })
            out.append(_normalize(entry))
        return out

    def fetch(self, version: Dict, dest_dir: Path) -> Path:
        dest = Path(dest_dir) / version["filename"]
        shutil.copy2(version["path"], dest)
        return dest

    def push(self, bundle_path, session_id, project, label, meta) -> Dict:
        dest = Path(self.git.push_bundle(str(bundle_path), session_id, label=label,
                                         project_name=project, metadata=meta))
        return {"filename": dest.name, "project": dest.parent.name}

    def delete(self, prefix, filename) -> int:
        return self.git.delete_bundles(prefix, filename=filename)

    def set_tag(self, version, tag) -> None:
        if not self.git.set_tag(version["filename"], tag, who=_device()):
            raise NotFound(version["filename"])

    def push_memory(self, project, files, bases=None, device="", namespace=None) -> Dict:
        self.git.ensure_repo()
        return {"results": self.git.push_memory(project, files, bases=bases, device=device, namespace=namespace)}

    def list_memory(self) -> Dict[str, Dict[str, str]]:
        self.git.ensure_repo()
        return self.git.list_memory()

    def memory_key(self, project: str) -> str:
        from .git_sync import readable_folder_name
        return readable_folder_name(project)

    def get_memory(self, project, device=None) -> Dict[str, str]:
        return self.git.get_memory(project, device=device)


def resolve_repo(repo_option: Optional[str]) -> str:
    if repo_option:
        return repo_option
    from .path_transformer import PathTransformer
    default = PathTransformer().get_default_repo()
    if not default:
        raise ValueError("No default repository configured. Pass --repo or run: claude-sync repo <url>")
    return default


def get_backend(repo_option: Optional[str] = None) -> Backend:
    """Server backend if a server URL is configured (never silently git), else git."""
    from .server_client import get_server_url
    url = get_server_url()
    if url:
        return ServerBackend(url)
    return GitBackend(resolve_repo(repo_option))


# ---------------------------------------------------------------------------
# Version selection / grouping (identical for both modes)
# ---------------------------------------------------------------------------

def group_versions(versions: List[Dict]) -> List[Dict]:
    """One group per session, versions newest first, groups newest first."""
    groups: Dict[str, List[Dict]] = {}
    for v in versions:
        groups.setdefault(v["session_id"], []).append(v)
    out = []
    for sid, vs in groups.items():
        vs.sort(key=lambda v: (v["modified"], v["filename"]), reverse=True)
        latest = _newest(vs)
        for v in vs:
            v["is_latest"] = v is latest
        tagged = [v for v in vs if v["tag"]]
        out.append({
            "session_id": sid,
            "session_prefix": vs[0]["session_prefix"],
            "project": vs[0]["project"],
            "device": vs[0]["device"],
            "session_name": next((v["session_name"] for v in vs if v["session_name"]), ""),
            "project_path": next((v["project_path"] for v in vs if v["project_path"]), ""),
            "versions": vs,
            "tagged": len(tagged),
            "tagged_size": sum(v.get("size", 0) for v in tagged),
        })
    out.sort(key=lambda g: g["versions"][0]["modified"], reverse=True)
    for g in out:
        g["latest"] = next(v for v in g["versions"] if v["is_latest"])
    return out


def select_version(versions: List[Dict], prefix: Optional[str] = None, filename: Optional[str] = None,
                   tag: Optional[str] = None) -> Dict:
    cands = versions
    if filename:
        cands = [v for v in cands if v["filename"] == filename]
    if prefix:
        cands = [v for v in cands if v["filename"].startswith(prefix) or v["session_id"].startswith(prefix)]
    if tag:
        cands = [v for v in cands if v["tag"] == tag] or [v for v in cands if tag.lower() in v["tag"].lower()]
    if not cands:
        what = filename or (f"tag '{tag}'" if tag else f"session '{prefix}'")
        raise NotFound(f"No version found for {what}")
    if filename or tag:
        return max(cands, key=lambda v: (v["modified"], v["filename"]))
    return _newest(cands)


def latest_of_session(versions: List[Dict], session_id: str) -> Optional[Dict]:
    return _newest([v for v in versions if v["session_id"] == session_id])


# ---------------------------------------------------------------------------
# Per-machine sync state: last version pushed/pulled per session (+ fingerprint)
# ---------------------------------------------------------------------------

def _target_key(backend: Backend) -> str:
    return f"{backend.mode}:{backend.describe()}"


def load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def session_state(backend: Backend, session_id: str) -> Dict:
    return load_state().get(_target_key(backend), {}).get(session_id, {})


def fingerprint(jsonl: Path) -> Dict:
    st = Path(jsonl).stat()
    return {"mtime": st.st_mtime, "size": st.st_size}


def record_state(backend: Backend, session_id: str, project_dir: Optional[Path], filename: str) -> None:
    """Remember which version this machine's copy of the session corresponds to."""
    if not project_dir:
        return
    try:
        state = load_state()
        entry = fingerprint(Path(project_dir) / f"{session_id}.jsonl")
        entry["filename"] = filename
        entry["pushed_at"] = datetime.now().isoformat(timespec="seconds")
        state.setdefault(_target_key(backend), {})[session_id] = entry
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        pass


def unchanged_since_sync(backend: Backend, session_id: str, project_dir: Optional[Path]) -> bool:
    prev = session_state(backend, session_id)
    if not prev or not project_dir:
        return False
    try:
        fp = fingerprint(Path(project_dir) / f"{session_id}.jsonl")
    except OSError:
        return False
    return prev.get("size") == fp["size"] and prev.get("mtime") == fp["mtime"]


def local_sync_status(backend: Optional[Backend], session_id: str, project_dir: Optional[Path],
                      state: Optional[dict] = None) -> Dict:
    """
    This machine's sync state of a local session against the configured remote,
    WITHOUT network access (0.8.4): {"state": "never"|"unchanged"|"changed",
    "filename": last pushed/pulled version or "", "synced_at": ISO or ""}.
    Whether the remote has a newer version is decided by the caller (the
    extension compares "filename" with the remote's latest version).
    """
    if backend is None:
        return {"state": "never", "filename": "", "synced_at": ""}
    if state is None:            # pass load_state() when asking for many sessions
        state = load_state()
    prev = state.get(_target_key(backend), {}).get(session_id, {})
    if not prev:
        return {"state": "never", "filename": "", "synced_at": ""}
    try:
        fp = fingerprint(Path(project_dir) / f"{session_id}.jsonl") if project_dir else None
    except OSError:
        fp = None
    same = bool(fp) and prev.get("size") == fp["size"] and prev.get("mtime") == fp["mtime"]
    return {"state": "unchanged" if same else "changed", "filename": prev.get("filename", ""),
            "synced_at": prev.get("pushed_at", "")}


# ---------------------------------------------------------------------------
# Local backups (both modes)
# ---------------------------------------------------------------------------

KEEP_LOCAL_BACKUPS_ENV = "CLAUDE_SYNC_KEEP_LOCAL_BACKUPS"


def keep_local_backups() -> int:
    """How many local copies to keep per session (0 = all; env CLAUDE_SYNC_KEEP_LOCAL_BACKUPS)."""
    try:
        return max(0, int(os.environ.get(KEEP_LOCAL_BACKUPS_ENV, "0") or 0))
    except ValueError:
        return 0


def prune_local_backups(folder: Path, prefix: str, keep: Optional[int] = None) -> int:
    """Delete all but the newest `keep` local copies of a session in `folder`. Returns the number deleted."""
    keep = keep_local_backups() if keep is None else keep
    if keep <= 0:
        return 0
    copies = sorted((p for p in Path(folder).glob(f"{prefix}_*.bundle*") if p.is_file()),
                    key=lambda p: (p.name, p.stat().st_mtime), reverse=True)
    removed = 0
    for old in copies[keep:]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def save_local_backup(bundle_path: Path, session_id: str, project: str) -> str:
    """Keep a local copy of a pushed/pulled bundle under ~/.claude-context-sync/backups/
    (only the newest CLAUDE_SYNC_KEEP_LOCAL_BACKUPS copies per session when set)."""
    src = Path(bundle_path)
    if not src.exists() or src.name.endswith(".enc"):
        return ""
    try:
        d = BACKUP_DIR / readable_folder_name(project)
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = d / f"{session_id[:8]}_{ts}.bundle.gz"
        if src.name.endswith(".gz"):
            shutil.copy2(src, dest)
        else:
            import gzip
            with open(src, "rb") as fi, gzip.open(dest, "wb") as fo:
                shutil.copyfileobj(fi, fo)
        prune_local_backups(d, session_id[:8])
        return str(dest)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _device() -> str:
    from .session_meta import get_device_name
    return get_device_name()


def _project_info(exporter: SessionExporter, session_id: str):
    """(project_dir, project_name, commit label) of a local session."""
    project_dir = exporter.find_project_by_session(session_id)
    if not project_dir:
        return None, "", ""
    index = exporter.read_sessions_index(project_dir)
    meta = exporter.find_session_metadata(index, session_id) or {}
    from .session_meta import find_session_cwd, derive_session_name
    pp = meta.get("projectPath") or meta.get("fullPath", "")
    name = ""
    if pp:
        name = Path(pp.replace("${PROJECTS}/", "").replace("${HOME}/", "")).name
    if not name:
        cwd = find_session_cwd(Path(project_dir) / f"{session_id}.jsonl")
        name = cwd.replace("\\", "/").rstrip("/").split("/")[-1] if cwd else ""
    if not name:
        name = exporter._decode_project_name(Path(project_dir).name)
    first = (meta.get("firstPrompt") or derive_session_name(Path(project_dir) / f"{session_id}.jsonl"))[:50]
    return project_dir, name, f"{name} | {first}"


def find_local_session(session_id: str) -> Optional[Path]:
    """The session's .jsonl in any configured Claude config dir (None if not local)."""
    from .claude_dirs import find_session
    return find_session(session_id)[1]


# ---------------------------------------------------------------------------
# Push
# ---------------------------------------------------------------------------

def push_session(backend: Backend, session_id: str, *, compress: bool = True, encrypt: bool = False,
                 passphrase_prompt=None, with_subagents: bool = False, tag: Optional[str] = None,
                 check_divergence: bool = False, allow_diverged: bool = False,
                 versions: Optional[List[Dict]] = None, backup: bool = False, echo=print) -> Dict:
    """
    Export a local session and push it. Records lineage (parent = the version this
    machine last pushed/pulled) and marks the version `diverged` if the remote's
    latest version of the session is a different one. With check_divergence and
    not allow_diverged, raises DivergedError instead of pushing.
    Returns {"filename", "project", "diverged", "parent"}.
    """
    exporter = SessionExporter()
    project_dir, project_name, label = _project_info(exporter, session_id)
    if not project_dir:
        raise FileNotFoundError(f"Session '{session_id}' not found in Claude projects")

    parent = session_state(backend, session_id).get("filename", "")
    if versions is None:
        versions = backend.list_versions()
    latest = latest_of_session(versions, session_id)
    diverged = bool(latest) and latest["filename"] != parent and (
        bool(parent) or latest.get("device", "") != _device())
    if diverged and check_divergence and not allow_diverged:
        raise DivergedError(latest, parent)

    tmp_dir = Path(tempfile.mkdtemp(prefix="claude-sync-"))
    try:
        # Millisecond suffix: two pushes of a session within the same second
        # (e.g. Push All + Auto Sync) must not overwrite each other. Older
        # clients parse the first 15 characters, so the format stays compatible.
        now = datetime.now()
        ts = now.strftime("%Y%m%d-%H%M%S") + f"-{now.microsecond // 1000:03d}"
        output = tmp_dir / f"{session_id}_{ts}.bundle"
        exporter.export_session(session_id, str(output), compress=compress, include_subagents=with_subagents)
        final = Path(str(output) + ".gz") if compress else output
        if encrypt:
            from .crypto import encrypt_bundle, load_passphrase, PassphraseNotFound
            try:
                passphrase = load_passphrase()
            except PassphraseNotFound:
                passphrase = passphrase_prompt() if passphrase_prompt else None
            if passphrase:
                enc = Path(str(final) + ".enc")
                enc.write_bytes(encrypt_bundle(final.read_bytes(), passphrase=passphrase))
                final.unlink()
                final = enc

        from .session_meta import build_metadata
        meta = build_metadata(session_id, project_name, final.name, project_dir)
        if parent:
            meta["parent"] = parent
        if diverged:
            meta["diverged"] = "1"
        if backup:
            meta["backup"] = "1"   # never counts as the session's latest version
        if tag:
            meta["tag"] = " ".join(tag.split())[:100]
            meta["tagged_at"] = datetime.now().isoformat(timespec="seconds")
            meta["tagged_by"] = meta.get("device", "")

        result = backend.push(final, session_id, project_name, label, meta)
        save_local_backup(final, session_id, project_name)
        if not backup:
            record_state(backend, session_id, project_dir, result["filename"])
        sync_memory_up(backend, project_dir, project_name)
        result.update({"diverged": diverged, "parent": parent, "project_name": project_name})
        return result
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Pull
# ---------------------------------------------------------------------------

def pull_version(backend: Backend, version: Dict, *, project_path: str, force: bool = False,
                 no_overwrite: bool = True, as_copy: bool = False, copy_label: Optional[str] = None,
                 save_local_first: bool = False, passphrase_prompt=None,
                 target_dir: Optional[str] = None, memory: str = "add", echo=print) -> Dict:
    """
    Import one version. memory: "add" brings the memory the session's source device
    saved (missing files only, never overwrites), "none" leaves the folder's memory alone. Never overwrites a local session unless `force` (or
    `save_local_first`, which first pushes the local state as a tagged version).
    Returns {"session_id", "project_dir", "saved_local": filename or ""}.
    """
    sid = version["session_id"]
    local = find_local_session(sid)
    saved = ""
    if local and save_local_first and not as_copy:
        if unchanged_since_sync(backend, sid, local.parent):
            saved = session_state(backend, sid).get("filename", "")
            echo(f"[OK] Your local state is already on the remote as {saved}")
        else:
            label = f"{_device()} state before overwrite – {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            r = push_session(backend, sid, tag=label, allow_diverged=True, backup=True, echo=echo)
            saved = r["filename"]
            echo(f"[OK] Saved your local state first: {saved} (tag: {label})")
        force = True

    tmp_dir = Path(tempfile.mkdtemp(prefix="claude-sync-pull-"))
    try:
        path = backend.fetch(version, tmp_dir)
        if str(path).endswith(".enc"):
            from .crypto import decrypt_bundle, load_passphrase, PassphraseNotFound
            try:
                passphrase = load_passphrase()
            except PassphraseNotFound:
                if not passphrase_prompt:
                    raise RuntimeError("Bundle is encrypted but no passphrase is saved (run crypto-setup)")
                passphrase = passphrase_prompt()
            plain = Path(str(path)[:-4])
            plain.write_bytes(decrypt_bundle(path.read_bytes(), passphrase=passphrase))
            path = plain
        save_local_backup(path, sid, version.get("project", ""))
        importer = SessionImporter()
        importer.import_session(str(path), force=force, project_path_override=project_path,
                                no_overwrite=no_overwrite and not force, as_copy=as_copy,
                                copy_label=copy_label or version.get("tag") or version.get("device") or None,
                                target_dir=target_dir)
        project_dir = getattr(importer, "last_project_dir", None)
        new_sid = getattr(importer, "last_session_id", sid)
        # The imported copy corresponds to this version: it is the parent of the
        # next push from this machine, and an untouched copy isn't re-pushed.
        record_state(backend, new_sid, project_dir, version["filename"])
        sync_memory_down(backend, project_dir, getattr(importer, "last_project_name", ""), echo=echo,
                         source_device=version.get("device", ""), mode=memory)
        return {"session_id": new_sid, "project_dir": str(project_dir or ""), "saved_local": saved}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Memory (per project)
# ---------------------------------------------------------------------------

_memory_synced: set = set()


def read_local_memory(project_dir: Path) -> Dict[str, str]:
    from .memory_sync import read_local_memory as _r
    return _r(project_dir)


def sync_memory_up(backend: Backend, project_dir: Optional[Path], project_name: str) -> int:
    """After a push: upload this project's memory (conflict-aware, 0.9.0; never overwrites another machine's change)."""
    if not project_dir or str(project_dir) in _memory_synced:
        return 0
    _memory_synced.add(str(project_dir))
    try:
        from .memory_sync import sync
        r = sync(backend, project_dir=Path(project_dir), up=True, down=False, device=_device(), echo=lambda *_: None)
        if r["up"] or r["conflicts"]:
            logger.log_app(f"Memory synced up: {project_name} ({r['up']} file(s), {len(r['conflicts'])} conflict(s))")
        return r["up"]
    except Exception as e:
        logger.log_app(f"Memory sync up skipped for {project_name}: {e}")
        return 0


def sync_memory_down(backend: Backend, project_dir: Optional[Path], project_name: str, echo=print,
                     source_device: str = "", mode: str = "add") -> None:
    """
    After a pull (0.10.0): bring the memory the session's source device saved for this
    project. Never overwrites: missing files added, different ones saved as <name>.remote.<ext>,
    and it says so when the folder already had memory.
    """
    if not project_dir:
        return
    try:
        from .memory_sync import bring_session_memory, project_name_of_dir
        name = project_name or project_name_of_dir(Path(project_dir))
        bring_session_memory(backend, Path(project_dir), name, source_device or _device(), mode=mode, echo=echo)
    except Exception as e:
        logger.log_app(f"Memory sync down skipped for {project_name}: {e}")

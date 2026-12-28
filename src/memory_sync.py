"""
memory_sync.py - Check and two-way sync of Claude Code project memory (0.9.0, per device since 0.10.0).

Claude Code keeps one `memory/` folder per project folder (all sessions of the
folder share it). The server (or the Git repo) stores it per project name AND
per device (0.10.0): every machine syncs only its own copy
(<project>/.devices/<device>/), so two machines that use a folder with the same
name never mix or overwrite each other's memory. Another machine's memory comes
only with a pull of one of its sessions into a folder that has no memory yet
(bring_session_memory).

Sync only UPLOADS (0.10.1): nothing is ever downloaded automatically, except a
session pull into a folder that has no memory yet (bring_session_memory).
"Pull Memory" (sync(down=True)) downloads explicitly, only files missing here.
Every file is compared three ways: the local copy (L), the remote copy (R) and
the version this machine last synced (B, kept in memory-state.json):

  L == R                 -> ok
  only local  (no R)     -> up
  only remote (no L)     -> down (into the existing local project folder)
  deleted here (no L, R == B) -> left alone (not downloaded again)
  L changed, R == B      -> up   (base B: the server updates it)
  R changed, L == B      -> down (local copy saved under memory-backups/ first)
  both changed / no B    -> conflict: the local version goes up as a conflict
                            copy (the server never overwrites another machine's
                            change) and the remote version comes down next to
                            the local one as <name>.remote.<ext>

Nothing is ever deleted, locally or remotely.
"""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

MAX_MEMORY_FILE = 1024 * 1024
MAX_PUSH_BYTES = 8 * 1024 * 1024          # below the server's 10 MB per request
STATE_FILE = Path.home() / ".claude-context-sync" / "memory-state.json"
BACKUP_DIR = Path.home() / ".claude-context-sync" / "memory-backups"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def namespace_of(device: str) -> str:
    """The name of a device's own memory namespace on the server / in the repo."""
    d = re.sub(r"[^A-Za-z0-9._-]+", "-", device or "unknown").strip("-.")[:100]
    return d or "unknown"


def remote_name(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}.remote.{ext}" if dot else f"{name}.remote"


# ─────────────────────────────────────────────
# State (last synced hash per file)
# ─────────────────────────────────────────────

def load_state() -> dict:
    try:
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(STATE_FILE)


# ─────────────────────────────────────────────
# Local projects
# ─────────────────────────────────────────────

def read_local_memory(project_dir: Path) -> Dict[str, str]:
    mem = Path(project_dir) / "memory"
    files = {}
    if mem.is_dir():
        for f in sorted(mem.iterdir()):
            if f.is_file() and not f.name.startswith(".") and f.stat().st_size <= MAX_MEMORY_FILE:
                files[f.name] = f.read_text(encoding="utf-8", errors="replace")
    return files


def _encode(path: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", path)


def project_name_of_dir(project_dir: Path, max_lines: int = 5000) -> str:
    """
    The project name the pushes of this Claude project folder use: the last part
    of the session working folder that belongs to this project folder (the cwd
    whose encoded form is the folder name), else of any cwd, else decoded from
    the folder name.
    """
    project_dir = Path(project_dir)
    sessions = sorted(project_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    fallback = ""
    for f in sessions[:5]:
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= max_lines:
                        break
                    if '"cwd"' not in line:
                        continue
                    try:
                        cwd = json.loads(line).get("cwd")
                    except Exception:
                        continue
                    if not isinstance(cwd, str) or not cwd.strip():
                        continue
                    last = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
                    if _encode(cwd) == project_dir.name:
                        return last
                    fallback = fallback or last
        except OSError:
            continue
    if fallback:
        return fallback
    from .exporter import SessionExporter
    return SessionExporter._decode_project_name(SessionExporter.__new__(SessionExporter), project_dir.name)


def local_projects(key=lambda n: n) -> Dict[str, List[Path]]:
    """{remote key of the project name: [Claude project folders]} of every configured Claude dir."""
    from .claude_dirs import all_projects_dirs
    out: Dict[str, List[Path]] = {}
    for _g, d in all_projects_dirs():
        has_memory = any((d / "memory").glob("*")) if (d / "memory").is_dir() else False
        if not has_memory and not any(d.glob("*.jsonl")):
            continue
        name = project_name_of_dir(d)
        if name:
            out.setdefault(key(name), []).append(d)
    return out


# ─────────────────────────────────────────────
# Plan (pure, unit tested)
# ─────────────────────────────────────────────

def plan_project(local: Dict[str, str], remote_hashes: Dict[str, str], base: Dict[str, str]) -> Dict[str, str]:
    """{file: ok|up|down|conflict} for one project (local content, remote hashes, last synced hashes)."""
    plan = {}
    for name in sorted(set(local) | set(remote_hashes)):
        if name.startswith(".") or ".remote." in name or name.endswith(".remote") or ".conflict-" in name:
            continue
        L = sha(local[name]) if name in local else None
        R = remote_hashes.get(name)
        B = base.get(name)
        if L == R:
            plan[name] = "ok"
        elif R is None:
            plan[name] = "up"
        elif L is None:
            plan[name] = "deleted" if R == B else "down"
        elif R == B:
            plan[name] = "up"
        elif L == B:
            plan[name] = "down"
        else:
            plan[name] = "conflict"
    return plan


# ─────────────────────────────────────────────
# Check and sync
# ─────────────────────────────────────────────

def _remote_projects(backend, device: str) -> Tuple[Dict[str, Dict[str, str]], Dict[str, List[str]]]:
    """(this device's {project: {file: sha}}, {project: [other devices with memory]})."""
    ns = namespace_of(device)
    own, others = {}, {}
    for project, by_dev in (backend.list_memory() or {}).items():
        if ns in by_dev:
            own[project] = by_dev[ns]
        others[project] = sorted(d for d, h in by_dev.items() if d and d != ns and h)
    return own, others


def synced_project_dirs(backend) -> set:
    """Local Claude project folders that hold a session this machine pushed or pulled (sync record)."""
    from .sync_core import load_state as load_sync_state, _target_key
    sids = load_sync_state().get(_target_key(backend), {}).keys()
    out = set()
    from .claude_dirs import all_projects_dirs
    for _g, d in all_projects_dirs():
        if any((d / f"{sid}.jsonl").exists() for sid in sids):
            out.add(str(d))
    return out


def _selected(backend, only_synced: bool, project_dir: Optional[Path]) -> Dict[str, List[Path]]:
    locals_ = local_projects(backend.memory_key)
    if project_dir is not None:
        pd = Path(project_dir)
        locals_ = {n: [pd] for n, ds in locals_.items() if any(Path(d) == pd for d in ds)}
    if only_synced:
        keep = synced_project_dirs(backend)
        locals_ = {n: ds for n, ds in locals_.items() if any(str(d) in keep for d in ds)}
    return locals_


def check(backend, project: Optional[str] = None, device: str = "", only_synced: bool = True) -> List[dict]:
    """
    One row per local project (this machine's memory vs. this machine's copy on the server):
    status ok | needs upload | conflict | server has more | ambiguous; other devices for information.
    """
    state = load_state().get(_key(backend, device), {})
    remote, others = _remote_projects(backend, device)
    locals_ = _selected(backend, only_synced, None)
    rows = []
    for name in sorted(locals_):
        if project and name != project:
            continue
        dirs = locals_[name]
        row = {"project": name, "dirs": [str(d) for d in dirs], "up": 0, "down": 0, "conflict": 0, "ok": 0,
               "deleted": 0, "devices": others.get(name, [])}
        if len(dirs) > 1:
            row["status"] = "ambiguous"
            rows.append(row)
            continue
        local = read_local_memory(dirs[0])
        if not local and name not in remote:
            continue                                   # no memory at all
        plan = plan_project(local, remote.get(name, {}), state.get(name, {}))
        for action in plan.values():
            row[action] += 1
        row["status"] = ("conflict" if row["conflict"] else "needs upload" if row["up"]
                         else "server has more" if row["down"] else "ok")
        rows.append(row)
    return rows


def _key(backend, device: str = "") -> str:
    return f"{backend.mode}:{backend.describe()}#{namespace_of(device)}"


def sync(backend, project: Optional[str] = None, dry_run: bool = False, device: str = "", echo=print,
         project_dir: Optional[Path] = None, only_synced: bool = True, down: bool = False) -> dict:
    """
    UPLOAD this machine's memory (default) — never downloads. Per file: new or
    changed here -> uploaded; changed on both sides -> the server keeps its
    version and stores this one as a conflict copy (nothing local changes).
    down=True ("Pull Memory", explicit only): download the files of this
    machine's server copy that are MISSING here; an existing local file is
    never touched. Returns {"up", "down", "conflicts", "skipped", "projects", "server_newer"}.
    """
    all_state = load_state()
    state = all_state.setdefault(_key(backend, device), {})
    remote, _others = _remote_projects(backend, device)
    ns = namespace_of(device)
    locals_ = _selected(backend, only_synced, project_dir)
    totals = {"up": 0, "down": 0, "conflicts": [], "skipped": [], "projects": 0, "server_newer": []}
    for name in sorted(locals_):
        if project and name != project:
            continue
        dirs = locals_[name]
        if len(dirs) > 1:
            totals["skipped"].append(f"{name}: several local folders ({', '.join(map(str, dirs))})")
            continue
        pdir = dirs[0]
        local = read_local_memory(pdir)
        rhash = remote.get(name, {})
        base = state.setdefault(name, {})
        plan = plan_project(local, rhash, base)
        for f, a in plan.items():
            if a == "ok":
                base[f] = rhash[f]
        if down:
            todo = {f: "down" for f in rhash if f not in local and plan.get(f) == "down"}
        else:
            todo = {f: a for f, a in plan.items() if a in ("up", "conflict")}
            totals["server_newer"] += [f"{name}/{f}" for f, a in plan.items() if a == "down"]
        if not todo:
            continue
        totals["projects"] += 1
        for f, a in sorted(todo.items()):
            echo(f"  {'WOULD ' if dry_run else ''}{a.upper():8} {name}/{f}")
        if dry_run:
            if down:
                totals["down"] += len(todo)
            else:
                totals["up"] += len(todo)
                totals["conflicts"] += [f"{name}/{f}" for f, a in todo.items() if a == "conflict"]
            continue
        if down:
            content = backend.get_memory(name, device=ns)
            mem = pdir / "memory"
            mem.mkdir(parents=True, exist_ok=True)
            for f in sorted(todo):
                target = mem / f
                if f not in content or target.exists():        # never overwrite (appeared meanwhile)
                    continue
                target.write_text(content[f], encoding="utf-8")
                base[f] = sha(content[f])
                totals["down"] += 1
            continue
        send = {f: local[f] for f in todo}
        batch, size = {}, 0
        for f, text in list(send.items()) + [(None, None)]:
            n = len(text.encode("utf-8")) if text is not None else 0
            if f is None or (batch and size + n > MAX_PUSH_BYTES):
                if batch:
                    res = backend.push_memory(name, batch, bases={k: base.get(k, "") for k in batch},
                                              device=device, namespace=ns) or {}
                    results = res.get("results", {}) if isinstance(res, dict) else {}
                    for k in batch:
                        r = str(results.get(k, "updated"))
                        if r.startswith("conflict"):
                            totals["conflicts"].append(f"{name}/{k} (server copy {r.split(':', 1)[-1]})")
                        else:
                            base[k] = sha(batch[k])
                            totals["up"] += 1
                batch, size = {}, 0
                if f is None:
                    break
            batch[f] = text
            size += n
    if not dry_run:
        save_state(all_state)
    return totals


def bring_session_memory(backend, project_dir: Path, project_name: str, source_device: str,
                         mode: str = "add", echo=print) -> dict:
    """
    After a session pull: if the local project folder has NO memory yet, copy the
    memory the session's SOURCE device saved for this project. If it already has
    any memory file, nothing is brought and nothing is touched (it says so).
    mode "none": nothing. Returns {"added", "had_local", "skipped_existing"}.
    """
    out = {"added": 0, "had_local": 0, "skipped_existing": False}
    if mode == "none" or not project_dir or not project_name:
        return out
    local = read_local_memory(project_dir)
    mem = Path(project_dir) / "memory"
    existing = [f for f in mem.iterdir() if not f.name.startswith(".")] if mem.is_dir() else []
    out["had_local"] = len(existing)
    if existing:
        out["skipped_existing"] = True
        echo(f"[!!] Memory: this folder already has {len(existing)} memory file(s) — the session's memory "
             f"(from {source_device or '?'}) was NOT brought and nothing was changed")
        return out
    key = backend.memory_key(project_name)
    files = backend.get_memory(key, device=namespace_of(source_device)) if source_device else {}
    if not files:
        return out
    mem.mkdir(parents=True, exist_ok=True)
    for name, text in sorted(files.items()):
        if "/" in name or "\\" in name or name.startswith("."):
            continue
        (mem / name).write_text(text, encoding="utf-8")
        out["added"] += 1
    echo(f"[OK] Memory: {out['added']} file(s) from {source_device} (the folder had no memory yet)")
    _ = local
    return out

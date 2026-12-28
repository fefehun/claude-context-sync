"""
memory_sync.py - Check and two-way sync of Claude Code project memory (0.9.0, per device since 0.10.0).

Claude Code keeps one `memory/` folder per project folder (all sessions of the
folder share it). The server (or the Git repo) stores it per project name AND
per device (0.10.0): every machine syncs only its own copy
(<project>/.devices/<device>/), so two machines that use a folder with the same
name never mix or overwrite each other's memory. Another machine's memory comes
only with a pull of one of its sessions (bring_session_memory): missing files
are added, nothing is overwritten.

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
        if name.startswith(".") or ".remote." in name or name.endswith(".remote"):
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


def check(backend, project: Optional[str] = None, device: str = "") -> List[dict]:
    """One row per project: name, status, counts, local folders, other devices (this device's memory only)."""
    state = load_state().get(_key(backend, device), {})
    remote, others = _remote_projects(backend, device)
    locals_ = local_projects(backend.memory_key)
    rows = []
    for name in sorted(set(remote) | set(locals_)):
        if project and name != project:
            continue
        dirs = locals_.get(name, [])
        row = {"project": name, "dirs": [str(d) for d in dirs], "up": 0, "down": 0, "conflict": 0, "ok": 0,
               "deleted": 0, "devices": others.get(name, [])}
        if len(dirs) > 1:
            row["status"] = "ambiguous"
            rows.append(row)
            continue
        local = read_local_memory(dirs[0]) if dirs else {}
        if not local and name not in remote:
            if row["devices"] and not dirs:
                row["status"] = "other devices only"
                rows.append(row)
            continue                                   # no memory of this device
        plan = plan_project(local, remote.get(name, {}), state.get(name, {}))
        if not dirs:
            row.update(status="server only (no local folder)", down=len(plan))
            rows.append(row)
            continue
        for action in plan.values():
            row[action] += 1
        row["status"] = ("conflict" if row["conflict"] else "differs" if row["up"] or row["down"]
                         else "ok")
        if name not in remote and local:
            row["status"] = "local only"
        rows.append(row)
    return rows


def _key(backend, device: str = "") -> str:
    return f"{backend.mode}:{backend.describe()}#{namespace_of(device)}"


def sync(backend, project: Optional[str] = None, up: bool = True, down: bool = True,
         dry_run: bool = False, device: str = "", echo=print, project_dir: Optional[Path] = None) -> dict:
    """
    Two-way sync of every project (or one: by name, or by local folder).
    Returns {"up": n, "down": n, "conflicts": [..], "skipped": [..], "projects": n}.
    """
    all_state = load_state()
    state = all_state.setdefault(_key(backend, device), {})
    remote, _others = _remote_projects(backend, device)
    ns = namespace_of(device)
    locals_ = local_projects(backend.memory_key)
    if project_dir is not None:
        pd = Path(project_dir)
        names = [n for n, ds in locals_.items() if any(Path(d) == pd for d in ds)]
        locals_ = {n: [pd] for n in names}
        remote = {n: remote.get(n, {}) for n in names}
    totals = {"up": 0, "down": 0, "conflicts": [], "skipped": [], "projects": 0}
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in sorted(set(remote) | set(locals_)):
        if project and name != project:
            continue
        dirs = locals_.get(name, [])
        if len(dirs) > 1:
            totals["skipped"].append(f"{name}: several local folders ({', '.join(map(str, dirs))})")
            continue
        if not dirs:
            continue                                   # server only: nowhere to put it
        pdir = dirs[0]
        local = read_local_memory(pdir)
        rhash = remote.get(name, {})
        base = state.setdefault(name, {})
        plan = plan_project(local, rhash, base)
        todo = {f: a for f, a in plan.items() if a not in ("ok", "deleted")}
        for f, a in plan.items():
            if a == "ok":
                base[f] = rhash[f]
        if not todo:
            continue
        totals["projects"] += 1
        send = {f: local[f] for f, a in todo.items() if up and a in ("up", "conflict")}
        fetch = [f for f, a in todo.items() if down and a in ("down", "conflict")]
        for f, a in sorted(todo.items()):
            echo(f"  {'WOULD ' if dry_run else ''}{a.upper():8} {name}/{f}")
        if dry_run:
            totals["up"] += len(send)
            totals["down"] += len(fetch)
            totals["conflicts"] += [f"{name}/{f}" for f, a in todo.items() if a == "conflict"]
            continue
        # up, in requests below the server's size limit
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
        # down
        if fetch:
            content = backend.get_memory(name, device=ns)
            mem = pdir / "memory"
            mem.mkdir(parents=True, exist_ok=True)
            for f in fetch:
                if f not in content:
                    continue
                text = content[f]
                if todo[f] == "conflict":
                    (mem / remote_name(f)).write_text(text, encoding="utf-8")
                    if f"{name}/{f}" not in " ".join(totals["conflicts"]):
                        totals["conflicts"].append(f"{name}/{f} (remote version: {remote_name(f)})")
                    continue
                target = mem / f
                if target.exists():
                    bdir = BACKUP_DIR / name / ts
                    bdir.mkdir(parents=True, exist_ok=True)
                    (bdir / f).write_text(target.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                target.write_text(text, encoding="utf-8")
                base[f] = sha(text)
                totals["down"] += 1
    if not dry_run:
        save_state(all_state)
    return totals


def bring_session_memory(backend, project_dir: Path, project_name: str, source_device: str,
                         mode: str = "add", echo=print) -> dict:
    """
    After a pull: bring the memory the session's SOURCE device saved for this project
    into the local project folder. Never overwrites: missing files are added, a file
    that differs is saved next to the local one as <name>.remote.<ext>.
    mode "none": nothing. Returns {"added", "same", "remote_copies", "had_local"}.
    """
    out = {"added": 0, "same": 0, "remote_copies": [], "had_local": 0}
    if mode == "none" or not project_dir or not project_name:
        return out
    key = backend.memory_key(project_name)
    files = backend.get_memory(key, device=namespace_of(source_device)) if source_device else {}
    mem = Path(project_dir) / "memory"
    local = read_local_memory(project_dir)
    out["had_local"] = len(local)
    if not files:
        return out
    mem.mkdir(parents=True, exist_ok=True)
    for name, text in sorted(files.items()):
        if "/" in name or "\\" in name or name.startswith("."):
            continue
        if name not in local:
            (mem / name).write_text(text, encoding="utf-8")
            out["added"] += 1
        elif local[name] == text:
            out["same"] += 1
        else:
            alt = remote_name(name)
            (mem / alt).write_text(text, encoding="utf-8")
            out["remote_copies"].append(alt)
    if out["had_local"]:
        echo(f"[!!] Memory: this folder already had {out['had_local']} memory file(s) — none was overwritten; "
             f"from {source_device}: {out['added']} added, {out['same']} identical, "
             f"{len(out['remote_copies'])} different (saved as *.remote.*)")
    elif out["added"]:
        echo(f"[OK] Memory: {out['added']} file(s) from {source_device}")
    return out

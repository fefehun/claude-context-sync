"""
watcher.py — File watcher daemon for automatic session sync.

Monitors ~/.claude/projects/*/*.jsonl for modifications.
A modified session is pushed only after it has been idle for IDLE seconds
(default 5 min), at most once per MIN_INTERVAL seconds per session (default
1 day), and only if it changed since its last push (`sync-push --if-changed`).
Active sessions of hundreds of MB would otherwise be re-uploaded constantly.

Usage:
    from .watcher import SessionWatcher
    watcher = SessionWatcher(repo_url, debounce_seconds=300, min_interval_seconds=86400)
    watcher.start()   # blocks
"""

import os
import sys
import json
import time
import signal
import threading
import subprocess
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict

try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler, FileModifiedEvent, FileCreatedEvent
    WATCHDOG_AVAILABLE = True
except ImportError:
    WATCHDOG_AVAILABLE = False


CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
PID_FILE = Path.home() / ".claude-context-sync" / "watch.pid"
LOG_FILE = Path.home() / ".claude-context-sync" / "logs" / "watch.log"
LAST_SYNC_FILE = Path.home() / ".claude-context-sync" / "watch-last-sync.json"


def _log(message: str):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"[{ts}] {message}\n"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(entry)


def _get_session_id_from_path(path: str) -> Optional[str]:
    """Extract session UUID from .jsonl file path."""
    p = Path(path)
    if p.suffix == ".jsonl":
        name = p.stem
        # basic UUID format check
        if len(name) == 36 and name.count("-") == 4:
            return name
    return None


def _get_memory_project_dir(path: str) -> Optional[str]:
    """<projects>/<project>/memory/<file> -> <projects>/<project> (None for anything else)."""
    p = Path(path)
    if p.parent.name == "memory" and not p.name.startswith(".") and ".remote." not in p.name \
            and ".conflict-" not in p.name:
        return str(p.parent.parent)
    return None


MEMORY_IDLE_SECONDS = 60          # upload a project's memory 1 min after its last change
DEFAULT_IDLE_SECONDS = 5 * 60
DEFAULT_MIN_INTERVAL_SECONDS = 24 * 60 * 60     # once a day (0.8.8; was 30 min)
PUSH_TIMEOUT_SECONDS = 30 * 60  # big sessions take a while


def _resolve_executable() -> str:
    """Find the claude-sync executable (same logic as hooks.py)."""
    # 0. Bundled single-file binary (PyInstaller): the executable is the CLI itself
    if getattr(sys, "frozen", False):
        return sys.executable
    # 1. Same directory as this script (bundled binary)
    candidate = Path(sys.executable).parent / "claude-sync"
    if candidate.exists():
        return str(candidate)
    candidate_exe = Path(sys.executable).parent / "claude-sync.exe"
    if candidate_exe.exists():
        return str(candidate_exe)

    # 2. Scripts directory (pip install)
    scripts = Path(sys.executable).parent / "Scripts"
    for name in ("claude-sync.exe", "claude-sync"):
        c = scripts / name
        if c.exists():
            return str(c)

    # 3. Fall back to PATH
    return "claude-sync"


def _record_last_sync(session_id: str, status: str):
    LAST_SYNC_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if LAST_SYNC_FILE.exists():
        try:
            data = json.loads(LAST_SYNC_FILE.read_text())
        except Exception:
            pass
    data["last_session"] = session_id
    data["last_status"] = status
    data["last_time"] = datetime.now().isoformat()
    LAST_SYNC_FILE.write_text(json.dumps(data, indent=2))


def _push_memory(project_dir: str, repo_url: Optional[str], all_projects: bool = False):
    """Upload one project's memory (upload only; only synced projects unless all_projects)."""
    exe = _resolve_executable()
    args = [exe, "memory-sync", "--auto", "--project-dir", project_dir]
    if all_projects:
        args.append("--all-projects")
    if repo_url:
        args += ["--repo", repo_url]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=600)
        _log(f"Memory {Path(project_dir).name}: {'OK' if r.returncode == 0 else 'FAIL ' + (r.stderr or r.stdout)[:200]}")
    except Exception as e:
        _log(f"Memory {Path(project_dir).name}: ERROR {e}")


def _push_session(session_id: str, repo_url: Optional[str], with_subagents: bool = False,
                  only_synced: bool = False):
    exe = _resolve_executable()
    args = [exe, "sync-push", "--session", session_id, "--auto", "--compress", "--if-changed"]
    if with_subagents:
        args.append("--with-subagents")
    if only_synced:
        args.append("--only-if-synced")
    if repo_url:
        args += ["--repo", repo_url]
    _log(f"Pushing session {session_id[:8]}...")
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=PUSH_TIMEOUT_SECONDS)
        if result.returncode == 0:
            _log(f"  OK — {session_id[:8]}")
            _record_last_sync(session_id, "ok")
        else:
            err = (result.stderr or result.stdout or "").strip()
            _log(f"  FAIL — {session_id[:8]}: {err[:200]}")
            _record_last_sync(session_id, f"error: {err[:100]}")
    except subprocess.TimeoutExpired:
        _log(f"  TIMEOUT — {session_id[:8]}")
        _record_last_sync(session_id, "timeout")
    except Exception as e:
        _log(f"  ERROR — {session_id[:8]}: {e}")
        _record_last_sync(session_id, f"error: {e}")


_BaseHandler = FileSystemEventHandler if WATCHDOG_AVAILABLE else object


class _DebounceHandler(_BaseHandler):
    """
    Debounces .jsonl file change events and triggers sync-push.

    A session is pushed when it has been idle for `debounce_seconds` AND at
    least `min_interval_seconds` have passed since its previous push; otherwise
    it stays pending, so its final state is still pushed later.
    """

    def __init__(self, repo_url: Optional[str], debounce_seconds: float,
                 min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
                 with_subagents: bool = False, only_synced: bool = False, sync_memory: bool = True,
                 memory_all_projects: bool = False):
        super().__init__()
        self.memory_all_projects = memory_all_projects
        self.with_subagents = with_subagents
        self.only_synced = only_synced
        self.sync_memory = sync_memory
        self._memory_pending: Dict[str, float] = {}   # project dir -> last memory change
        self.repo_url = repo_url
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self._pending: Dict[str, float] = {}    # session_id → last event time
        self._last_push: Dict[str, float] = {}  # session_id → monotonic time of last push
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._flush_loop, daemon=True)
        self._thread.start()

    def on_modified(self, event):
        self._handle(event)

    def on_created(self, event):
        self._handle(event)

    def _handle(self, event):
        if event.is_directory:
            return
        if self.sync_memory:
            mdir = _get_memory_project_dir(event.src_path)
            if mdir:
                with self._lock:
                    self._memory_pending[mdir] = time.monotonic()
                return
        session_id = _get_session_id_from_path(event.src_path)
        if session_id:
            with self._lock:
                self._pending[session_id] = time.monotonic()

    def _flush_loop(self):
        while True:
            time.sleep(5)
            now = time.monotonic()
            to_push = []
            with self._lock:
                for sid, last_t in list(self._pending.items()):
                    idle = now - last_t >= self.debounce_seconds
                    prev = self._last_push.get(sid)
                    spaced = prev is None or now - prev >= self.min_interval_seconds
                    if idle and spaced:
                        to_push.append(sid)
                        del self._pending[sid]
                mem = [d for d, t in self._memory_pending.items() if now - t >= MEMORY_IDLE_SECONDS]
                for d in mem:
                    del self._memory_pending[d]
            for d in mem:
                _push_memory(d, self.repo_url, self.memory_all_projects)
            for sid in to_push:
                self._last_push[sid] = time.monotonic()
                _push_session(sid, self.repo_url, self.with_subagents, self.only_synced)


class SessionWatcher:
    """
    Watches ~/.claude/projects/ for .jsonl changes and auto-pushes modified sessions.

    Args:
        repo_url: Git repo URL (None = use configured default)
        debounce_seconds: Idle time after the last change before pushing (default 5 min)
        min_interval_seconds: Minimum time between two pushes of the same session (default 1 day)
    """

    def __init__(self, repo_url: Optional[str] = None,
                 debounce_seconds: float = DEFAULT_IDLE_SECONDS,
                 min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
                 with_subagents: bool = False, only_synced: bool = False, sync_memory: bool = True,
                 memory_all_projects: bool = False):
        if not WATCHDOG_AVAILABLE:
            raise RuntimeError(
                "watchdog is not installed. Run: pip install watchdog"
            )
        self.repo_url = repo_url
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self.with_subagents = with_subagents
        self.only_synced = only_synced
        self.sync_memory = sync_memory
        self.memory_all_projects = memory_all_projects
        self._observer: Optional[Observer] = None

    def start(self, blocking: bool = True):
        """Start watching. If blocking=True, runs until Ctrl-C or stop()."""
        # Every configured Claude config dir; dirs whose projects/ is the same
        # real directory (symlinks) are watched once, so nothing is pushed twice
        from .claude_dirs import groups
        roots = []
        for g in groups():
            g.projects_dir.mkdir(parents=True, exist_ok=True)
            roots.append(g.projects_dir)

        handler = _DebounceHandler(self.repo_url, self.debounce_seconds, self.min_interval_seconds,
                                   self.with_subagents, self.only_synced, self.sync_memory,
                                   self.memory_all_projects)
        self._observer = Observer()
        for root in roots:
            self._observer.schedule(handler, str(root), recursive=True)
        self._observer.start()
        _log(f"Watch started — monitoring {', '.join(map(str, roots))} "
             f"(idle {self.debounce_seconds:.0f}s, min interval {self.min_interval_seconds:.0f}s per session)")

        if blocking:
            try:
                while self._observer.is_alive():
                    time.sleep(1)
            except (KeyboardInterrupt, SystemExit):
                self.stop()

    def stop(self):
        if self._observer:
            self._observer.stop()
            self._observer.join()
            _log("Watch stopped.")


# ---------------------------------------------------------------------------
# Daemon helpers (PID file management)
# ---------------------------------------------------------------------------

def write_pid():
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))


def read_pid() -> Optional[int]:
    if not PID_FILE.exists():
        return None
    try:
        return int(PID_FILE.read_text().strip())
    except Exception:
        return None


def clear_pid():
    if PID_FILE.exists():
        PID_FILE.unlink()


def is_running(pid: int) -> bool:
    """Check if a process with the given PID is running."""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def get_status() -> dict:
    """Return current watcher status dict."""
    pid = read_pid()
    running = pid is not None and is_running(pid)
    last_sync = {}
    if LAST_SYNC_FILE.exists():
        try:
            last_sync = json.loads(LAST_SYNC_FILE.read_text())
        except Exception:
            pass
    return {
        "running": running,
        "pid": pid if running else None,
        "last_session": last_sync.get("last_session"),
        "last_status": last_sync.get("last_status"),
        "last_time": last_sync.get("last_time"),
        "log_file": str(LOG_FILE),
    }

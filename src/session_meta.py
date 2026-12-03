"""
session_meta.py - Human-readable metadata sent alongside a pushed bundle.

The metadata is stored next to the bundle (server: `<bundle>.meta.json`,
git mode: `<bundle>.meta.json` in the sync repo) so listings can show which
device a session came from and a readable session name instead of a UUID.

It is purely additive: the bundle format itself is unchanged, and every
field is optional for readers.
"""

import json
import os
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

META_SCHEMA_VERSION = 1
META_SUFFIX = ".meta.json"
MAX_SESSION_NAME = 120

# Environment variable that overrides the device name (e.g. set by the VSCode extension)
DEVICE_ENV_VAR = "CLAUDE_SYNC_DEVICE"


def get_device_name() -> str:
    """
    Return the name of this device.

    Order: $CLAUDE_SYNC_DEVICE, then the device configured with
    `claude-sync config --device-id ... --set-current`, then the hostname.
    The built-in default device ("desktop", used when nothing is configured)
    is not treated as a real name.
    """
    env = os.environ.get(DEVICE_ENV_VAR, "").strip()
    if env:
        return env
    try:
        from .path_transformer import PathTransformer
        transformer = PathTransformer()
        if transformer.config_path.exists() and transformer.mappings.get("currentDevice"):
            return str(transformer.mappings["currentDevice"])
    except Exception:
        pass
    try:
        return socket.gethostname() or "unknown"
    except Exception:
        return "unknown"


def _clean(text: str) -> str:
    """Collapse whitespace and truncate to MAX_SESSION_NAME characters."""
    text = " ".join(str(text).split())
    if len(text) > MAX_SESSION_NAME:
        text = text[: MAX_SESSION_NAME - 3].rstrip() + "..."
    return text


_NAMED_RE = re.compile(r'The user named this session "([^"\n]{1,200})"')
_TAG_RE = re.compile(r"<[^>]{1,200}>")
_COMMAND_RE = re.compile(r"<command-name>\s*([^<]{1,100}?)\s*</command-name>")


def _entry_texts(entry: Dict) -> List[str]:
    content = entry.get("message", {}).get("content", "")
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"]
    return []


def _strip_tags(text: str) -> str:
    """Remove <tag>...</tag> wrapper blocks (system reminders, command caveats, IDE notes)."""
    text = re.sub(r"<([A-Za-z0-9_-]{1,60})[^>]*>.*?</\1>", " ", text, flags=re.S)
    return _TAG_RE.sub(" ", text).strip()


class SessionNameScanner:
    """
    Single-pass collector for a readable session name; feed it parsed JSONL entries.

    Priority: latest custom title (/rename) > latest AI title > latest summary >
    name quoted in a 'The user named this session "X"' reminder > first real
    user prompt > first user text with tags stripped > first assistant text >
    first slash command (e.g. "/exit") for sessions that only ran commands.
    """

    def __init__(self):
        self.custom = self.ai = self.summary = self.named = ""
        self.first = self.stripped = self.assistant = self.command = ""

    _FIELDS = ("custom", "ai", "summary", "named", "first", "stripped", "assistant", "command")

    def to_dict(self) -> Dict:
        """Serializable state (used to resume scanning a growing file)."""
        return {k: getattr(self, k) for k in self._FIELDS}

    @classmethod
    def from_dict(cls, data: Optional[Dict]) -> "SessionNameScanner":
        sc = cls()
        for k in cls._FIELDS:
            v = (data or {}).get(k)
            if isinstance(v, str):
                setattr(sc, k, v)
        return sc

    @staticmethod
    def wants(line: str) -> bool:
        """Cheap pre-filter on the raw line before json.loads."""
        return ('"custom-title"' in line or '"ai-title"' in line or '"summary"' in line
                or '"user"' in line or '"assistant"' in line)

    def feed(self, entry: Dict) -> None:
        kind = entry.get("type")
        if kind == "custom-title" and entry.get("customTitle"):
            self.custom = entry["customTitle"]
        elif kind == "ai-title" and entry.get("aiTitle"):
            self.ai = entry["aiTitle"]
        elif kind == "summary" and entry.get("summary"):
            self.summary = entry["summary"]
        elif kind == "user" and not (self.first and self.named):
            for t in _entry_texts(entry):
                if not self.named:
                    m = _NAMED_RE.search(t)
                    if m:
                        self.named = m.group(1)
                if not self.command:
                    m = _COMMAND_RE.search(t)
                    if m:
                        self.command = m.group(1)
                if entry.get("isMeta"):
                    continue
                t = t.strip()
                if not t:
                    continue
                if not self.first and not t.startswith("<"):
                    self.first = t
                elif not self.stripped:
                    cleaned = _strip_tags(t)
                    if cleaned:
                        self.stripped = cleaned
        elif kind == "assistant" and not self.assistant:
            for t in _entry_texts(entry):
                if t.strip():
                    self.assistant = t.strip()
                    break

    def name(self) -> str:
        for candidate in (self.custom, self.ai, self.summary, self.named,
                          self.first, self.stripped, self.assistant, self.command):
            if candidate and str(candidate).strip():
                return _clean(candidate)
        return ""


def derive_session_name(jsonl_path: Path) -> str:
    """Derive a readable session name from a Claude Code session JSONL file ("" if none)."""
    scanner = SessionNameScanner()
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if not scanner.wants(line):
                    continue
                try:
                    scanner.feed(json.loads(line))
                except Exception:
                    continue
    except OSError:
        return ""
    return scanner.name()


def find_session_cwd(jsonl_path: Path, max_lines: int = 200) -> str:
    """Return the working directory recorded in the session ("" if not found early on; max_lines=0: no limit)."""
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if max_lines and i >= max_lines:
                    break
                if '"cwd"' not in line:
                    continue
                try:
                    cwd = json.loads(line).get("cwd")
                except Exception:
                    continue
                if isinstance(cwd, str) and cwd.strip():
                    return cwd.strip()
    except OSError:
        pass
    return ""


def build_metadata(session_id: str, project_name: str, bundle_filename: str,
                   project_dir: Optional[Path] = None) -> Dict:
    """Build the metadata dict for a bundle that is about to be pushed."""
    session_name = ""
    project_path = ""
    if project_dir is not None:
        session_name = derive_session_name(Path(project_dir) / f"{session_id}.jsonl")
        # The session's original working folder (0.8.6): a pull on another
        # machine defaults to it when the same path exists there.
        # (no line limit: some sessions start with large entries without a cwd)
        project_path = find_session_cwd(Path(project_dir) / f"{session_id}.jsonl", max_lines=0)
    return {
        "schema": META_SCHEMA_VERSION,
        "session_id": session_id,
        "session_name": session_name,
        "device": get_device_name(),
        "project": project_name or "",
        "project_path": project_path,
        "filename": bundle_filename,
        "pushed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "client_version": _client_version(),
    }


def _client_version() -> str:
    try:
        from . import __version__
        return __version__
    except Exception:
        return ""


def is_meta_file(name: str) -> bool:
    """True for metadata sidecar files, which must never be treated as bundles."""
    return name.endswith(META_SUFFIX)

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
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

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


def _first_prompt_text(entry: Dict) -> str:
    """Extract the user's typed text from a 'user' JSONL entry, skipping wrappers."""
    if entry.get("isMeta"):
        return ""
    content = entry.get("message", {}).get("content", "")
    texts = []
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
    for t in texts:
        t = t.strip()
        # Skip tool results, slash-command wrappers, IDE/system reminders etc.
        if t and not t.startswith("<"):
            return t
    return ""


def derive_session_name(jsonl_path: Path) -> str:
    """
    Derive a readable session name from a Claude Code session JSONL file.

    Priority: the latest custom title (/rename), the latest AI-generated title,
    the latest summary, then the first user prompt. Returns "" if none found.
    """
    custom = ai = summary = first = ""
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                # Cheap pre-filter: only parse lines that can contain what we need
                if '"custom-title"' in line or '"ai-title"' in line or '"summary"' in line:
                    pass
                elif first or '"user"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                kind = entry.get("type")
                if kind == "custom-title" and entry.get("customTitle"):
                    custom = entry["customTitle"]
                elif kind == "ai-title" and entry.get("aiTitle"):
                    ai = entry["aiTitle"]
                elif kind == "summary" and entry.get("summary"):
                    summary = entry["summary"]
                elif kind == "user" and not first:
                    first = _first_prompt_text(entry)
    except OSError:
        return ""
    for candidate in (custom, ai, summary, first):
        if candidate and str(candidate).strip():
            return _clean(candidate)
    return ""


def build_metadata(session_id: str, project_name: str, bundle_filename: str,
                   project_dir: Optional[Path] = None) -> Dict:
    """Build the metadata dict for a bundle that is about to be pushed."""
    session_name = ""
    if project_dir is not None:
        session_name = derive_session_name(Path(project_dir) / f"{session_id}.jsonl")
    return {
        "schema": META_SCHEMA_VERSION,
        "session_id": session_id,
        "session_name": session_name,
        "device": get_device_name(),
        "project": project_name or "",
        "filename": bundle_filename,
        "pushed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def is_meta_file(name: str) -> bool:
    """True for metadata sidecar files, which must never be treated as bundles."""
    return name.endswith(META_SUFFIX)

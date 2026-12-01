"""
claude_dirs.py - Which Claude Code config directories to work with (0.8.1).

Claude Code keeps its data in ~/.claude, or in $CLAUDE_CONFIG_DIR (used e.g. to
run several subscriptions side by side). The tool works with a LIST of config
dirs:

  - if dirs are configured — CLI `--claude-dir` (repeatable) or the extension
    setting `claudeContextSync.claudeDirs` (-> env CLAUDE_SYNC_CLAUDE_DIRS,
    os.pathsep-separated) — ONLY those dirs are used, nothing else;
  - otherwise (nothing configured): $CLAUDE_CONFIG_DIR if set, else ~/.claude.

Dirs whose projects/ resolves (through symlinks) to the same real directory
form ONE group, so a setup like

    /config/.claude-alter/projects -> /config/.claude/projects

lists and pushes every session once, labelled ".claude (+ .claude-alter)".
"""

import os
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

ENV_DIRS = "CLAUDE_SYNC_CLAUDE_DIRS"


def configured_dirs() -> List[Path]:
    """The configured dirs only; if none are configured: $CLAUDE_CONFIG_DIR, else ~/.claude."""
    dirs: List[Path] = []
    for raw in os.environ.get(ENV_DIRS, "").split(os.pathsep):
        if raw.strip():
            dirs.append(Path(os.path.expanduser(raw.strip())))
    if not dirs:
        env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        dirs.append(Path(os.path.expanduser(env)) if env else Path.home() / ".claude")
    out, seen = [], set()
    for d in dirs:
        key = os.path.abspath(str(d))
        if key not in seen:
            seen.add(key)
            out.append(Path(key))
    return out


def _real(p: Path) -> str:
    try:
        return os.path.realpath(str(p))
    except OSError:
        return os.path.abspath(str(p))


class ConfigGroup:
    """One or more config dirs that share the same real projects/ directory."""

    def __init__(self, dirs: List[Path]):
        self.dirs = dirs
        self.primary = dirs[0]

    @property
    def projects_dir(self) -> Path:
        return self.primary / "projects"

    @property
    def key(self) -> str:
        return _real(self.projects_dir)

    @property
    def label(self) -> str:
        names = [str(d) for d in self.dirs]
        return names[0] + (f" (+ {', '.join(names[1:])})" if len(names) > 1 else "")

    def __repr__(self) -> str:  # pragma: no cover
        return f"ConfigGroup({self.label})"


def groups() -> List[ConfigGroup]:
    """Configured dirs grouped by the real path of their projects/ directory."""
    by_key: dict = {}
    order: List[str] = []
    for d in configured_dirs():
        k = _real(d / "projects")
        if k not in by_key:
            by_key[k] = []
            order.append(k)
        by_key[k].append(d)
    return [ConfigGroup(by_key[k]) for k in order]


def all_projects_dirs() -> Iterator[Tuple[ConfigGroup, Path]]:
    """(group, <projects>/<project-folder>) for every project folder of every group."""
    for g in groups():
        root = g.projects_dir
        if not root.is_dir():
            continue
        for p in sorted(root.iterdir()):
            if p.is_dir():
                yield g, p


def find_session(session_id: str) -> Tuple[Optional[ConfigGroup], Optional[Path]]:
    """(group, session .jsonl path) of a local session in any configured dir."""
    for g in groups():
        root = g.projects_dir
        if not root.is_dir():
            continue
        for f in root.glob(f"*/{session_id}.jsonl"):
            return g, f
    return None, None


def group_for(path_or_dir: Optional[str]) -> ConfigGroup:
    """The group a dir belongs to (or a new single-dir group for an unconfigured dir); default: first group."""
    if not path_or_dir:
        return groups()[0]
    k = _real(Path(os.path.expanduser(path_or_dir)) / "projects")
    for g in groups():
        if g.key == k or any(_real(d) == _real(Path(path_or_dir)) for d in g.dirs):
            return g
    return ConfigGroup([Path(os.path.abspath(os.path.expanduser(path_or_dir)))])


def settings_files() -> List[Path]:
    """settings.json of every configured dir (deduplicated by real path) — for hooks."""
    out, seen = [], set()
    for d in configured_dirs():
        f = d / "settings.json"
        k = _real(f)
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out

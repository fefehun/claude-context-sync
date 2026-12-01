"""
HooksManager - Installs and removes Claude Code lifecycle hooks

Reads and writes ~/.claude/settings.json to configure the SessionEnd hook that
automatically runs sync-push.

Since 0.7.0 there is NO automatic pull: the old SessionStart `sync-pull --latest
--auto` hook could overwrite local sessions and import sessions of other
projects, so install/uninstall remove it if present. Pull manually instead.

Hook identifier: all hooks added by this tool contain "claude-context-sync" in the
command string, which is used to detect and remove them without touching other hooks.
"""

import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"

HOOK_MARKER = "claude-context-sync"

# Events this tool has ever managed (SessionStart only to remove the legacy pull hook)
MANAGED_EVENTS = ("SessionEnd", "SessionStart")


def _is_our_hook(command: str) -> bool:
    """True for hooks added by this tool (marker, or a claude-sync sync-push/pull call)."""
    if HOOK_MARKER in command:
        return True
    return "claude-sync" in command and (" sync-push" in command or " sync-pull" in command)


def _resolve_executable() -> str:
    """
    Return the absolute path to the claude-sync executable.

    Uses the same Python Scripts directory as the currently running interpreter,
    so the hook works even when the Scripts dir is not in the system PATH.
    """
    # Bundled single-file binary (PyInstaller): the executable is the CLI itself
    if getattr(sys, "frozen", False):
        return sys.executable
    scripts_dir = Path(sys.executable).parent / "Scripts"
    for name in ("claude-sync.exe", "claude-sync"):
        candidate = scripts_dir / name
        if candidate.exists():
            return str(candidate)
    # Fallback: rely on PATH (may fail if not configured)
    return "claude-sync"


def _build_hooks() -> Dict[str, Any]:
    exe = _resolve_executable()
    return {
        "SessionEnd": {
            "hooks": [
                {
                    "type": "command",
                    "command": f"{exe} sync-push --session $CLAUDE_SESSION_ID --auto"
                }
            ]
        },
    }


class HooksManager:
    """Manages claude-context-sync hooks in a Claude config dir's settings.json"""

    def __init__(self, settings_path: Optional[Path] = None):
        # Default: ~/.claude/settings.json; the CLI passes each configured
        # config dir's settings.json (CLAUDE_CONFIG_DIR / --claude-dir)
        self.settings_path = Path(settings_path) if settings_path else CLAUDE_SETTINGS

    def _read_settings(self) -> Dict[str, Any]:
        """Read settings.json, returning empty dict if it doesn't exist."""
        if self.settings_path.exists():
            with open(self.settings_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def _write_settings(self, settings: Dict[str, Any]) -> None:
        """Write settings.json, creating parent directories if needed."""
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
            f.write("\n")

    def _backup_settings(self) -> Path:
        """Create a backup of settings.json before modifying it."""
        backup = self.settings_path.with_suffix(".json.bak")
        if self.settings_path.exists():
            shutil.copy2(self.settings_path, backup)
        return backup

    def _hook_already_installed(self, event_hooks: list) -> bool:
        """Check if any hook in the list was added by claude-context-sync."""
        for hook_group in event_hooks:
            for hook in hook_group.get("hooks", []):
                if _is_our_hook(hook.get("command", "")):
                    return True
        return False

    @staticmethod
    def _without_our_hooks(event_hooks: list) -> list:
        return [g for g in event_hooks
                if not any(_is_our_hook(h.get("command", "")) for h in g.get("hooks", []))]

    def install(self, force: bool = False) -> Dict[str, str]:
        """
        Install SessionEnd and SessionStart hooks into ~/.claude/settings.json.

        Args:
            force: If True, remove existing claude-context-sync hooks and reinstall
                   the current version. If False (default), skip events that already
                   have a hook installed.

        Returns:
            Dict mapping event name to status: "installed", "already_installed", or "updated"
        """
        backup = self._backup_settings()
        settings = self._read_settings()

        if "hooks" not in settings:
            settings["hooks"] = {}

        results = {}
        hooks_to_install = _build_hooks()

        for event, hook_config in hooks_to_install.items():
            existing = settings["hooks"].get(event, [])

            if force:
                # Remove old claude-context-sync hooks, then add fresh version
                existing = self._without_our_hooks(existing)
                settings["hooks"][event] = existing + [hook_config]
                results[event] = "updated"
            elif self._hook_already_installed(existing):
                results[event] = "already_installed"
            else:
                settings["hooks"][event] = existing + [hook_config]
                results[event] = "installed"

        # Remove the legacy automatic-pull hook (SessionStart) if an older version installed it
        legacy = settings["hooks"].get("SessionStart", [])
        cleaned = self._without_our_hooks(legacy)
        if len(cleaned) < len(legacy):
            results["SessionStart"] = "removed"
            if cleaned:
                settings["hooks"]["SessionStart"] = cleaned
            else:
                del settings["hooks"]["SessionStart"]

        self._write_settings(settings)
        return results

    def get_installed_commands(self) -> Dict[str, str]:
        """
        Return the command strings for currently installed claude-context-sync hooks.

        Returns:
            Dict mapping event name to command string, only for installed hooks.
            Example: {"SessionEnd": "claude-context-sync sync-push --session $CLAUDE_SESSION_ID --auto"}
        """
        settings = self._read_settings()
        result = {}
        for event in MANAGED_EVENTS:
            for group in settings.get("hooks", {}).get(event, []):
                for hook in group.get("hooks", []):
                    cmd = hook.get("command", "")
                    if _is_our_hook(cmd):
                        result[event] = cmd
        return result

    def uninstall(self) -> Dict[str, str]:
        """
        Remove all hooks added by claude-context-sync from ~/.claude/settings.json.

        Returns:
            Dict mapping event name to status: "removed" or "not_found"
        """
        if not self.settings_path.exists():
            return {event: "not_found" for event in MANAGED_EVENTS}

        self._backup_settings()
        settings = self._read_settings()

        if "hooks" not in settings:
            return {event: "not_found" for event in MANAGED_EVENTS}

        results = {}

        for event in MANAGED_EVENTS:
            existing = settings["hooks"].get(event, [])
            filtered = self._without_our_hooks(existing)

            if len(filtered) < len(existing):
                settings["hooks"][event] = filtered
                results[event] = "removed"
            else:
                results[event] = "not_found"

            # Clean up empty event lists
            if event in settings["hooks"] and not settings["hooks"][event]:
                del settings["hooks"][event]

        # Clean up empty hooks object
        if not settings["hooks"]:
            del settings["hooks"]

        self._write_settings(settings)
        return results

    def status(self) -> Dict[str, bool]:
        """
        Check whether hooks are currently installed.

        Returns:
            Dict mapping event name to True if installed, False otherwise
        """
        settings = self._read_settings()
        hooks = settings.get("hooks", {})

        result = {}
        for event in _build_hooks():
            existing = hooks.get(event, [])
            result[event] = self._hook_already_installed(existing)

        return result

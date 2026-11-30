"""
CLI - Command-line interface for Claude Context Sync

Available commands:
- config: Configure device path mappings
- list: List available sessions
- export: Export session to bundle file (--compress for gzip)
- import: Import session from bundle (supports .bundle and .bundle.gz)
- devices: List configured devices
- use: Set current device
- repo: Set default Git repository URL
- sync-push: Export session and push to Git repository
- sync-pull: Pull bundle from Git repository and import
- sync-list: List bundles available in Git repository
- hooks-install: Install the automatic SessionEnd push hook in Claude Code (no auto pull)
- hooks-uninstall: Remove automatic hooks from Claude Code
- crypto-setup: Configure encryption passphrase for automatic encrypted sync
- watch: File watcher daemon — auto-push sessions when .jsonl files change
"""

import builtins
import re
import sys
import click
from collections import defaultdict
from pathlib import Path
from typing import Optional

from .path_transformer import PathTransformer
from .exporter import SessionExporter
from .importer import SessionImporter
from .git_sync import GitSync, sanitize_project_name
from .hooks import HooksManager
from . import logger
from . import __version__


def _resolve_repo(repo_option: Optional[str]) -> str:
    """Retorna repo_option se fornecido, senão lê o repositório padrão configurado"""
    if repo_option:
        return repo_option
    transformer = PathTransformer()
    default = transformer.get_default_repo()
    if not default:
        raise click.UsageError(
            "No default repository configured.\n"
            "Pass --repo or set a default with:\n"
            "  claude-sync repo <url>"
        )
    return default


# ---------------------------------------------------------------------------
# Display helpers for grouped bundle list (sync-list / sync-pull)
# ---------------------------------------------------------------------------

def _format_timestamp(ts: str) -> str:
    """Convert '20260307-091500' → '2026-03-07 09:15', or return ts unchanged."""
    if len(ts) == 15 and ts[8] == "-":
        return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]} {ts[9:11]}:{ts[11:13]}"
    return ts


def _extract_first_prompt(label: str) -> str:
    """
    Strip the commit-message prefix from a bundle label.

    Input:  "sync: session 097f3474 | claude-session-sync | Fix the bug"
    Output: "Fix the bug"

    Or if already stripped (stored directly without "sync:" prefix):
    Input:  "claude-session-sync | Fix the bug"
    Output: "Fix the bug"
    """
    parts = label.split(" | ")
    if len(parts) >= 3 and parts[0].startswith("sync:"):
        return " | ".join(parts[2:])
    if len(parts) >= 2:
        return " | ".join(parts[1:])
    return label


def _group_bundles(bundles: list, labels: dict) -> list:
    """
    Group bundle dicts by session_id_prefix, sorted newest-first within each group.

    Returns a list of group dicts sorted by (project_folder, session_prefix):
    [
        {
            "session_prefix": "097f3474",
            "project_folder": "claude-session-sync",
            "label": "sync: session 097f3474 | ...",
            "versions": [   # newest first
                {filename, timestamp, relative, path, ...},
            ]
        },
        ...
    ]
    """
    # builtins.list: the `list` click command below shadows the builtin in this module
    groups: dict = defaultdict(builtins.list)
    for b in bundles:
        groups[b["session_id_prefix"]].append(b)

    result = []
    for prefix, versions in groups.items():
        versions.sort(key=lambda v: v["timestamp"], reverse=True)
        latest = versions[0]
        # Prefer label keyed by relative path, fall back to filename
        label = labels.get(latest["relative"], "") or labels.get(latest["filename"], "")
        project_folder = latest["project_folder"]

        result.append({
            "session_prefix": prefix,
            "project_folder": project_folder,
            "label": label,
            "versions": versions,
            # Metadata: newest version that has a name; device of the latest version
            "session_name": next((v.get("session_name") for v in versions if v.get("session_name")), ""),
            "device": latest.get("device", ""),
        })

    result.sort(key=lambda g: (g["project_folder"], g["session_prefix"]))
    return result


def _print_git_groups(groups: list) -> None:
    """Print grouped git bundles (used by sync-list and the sync-pull picker)."""
    for i, group in enumerate(groups, 1):
        project_display = group["project_folder"] or "(sem-projeto)"
        # Prefer the session name from metadata, fall back to the commit label
        name = group.get("session_name") or (
            _extract_first_prompt(group["label"]) if group["label"] else "")
        header = f"[{i}] {group['session_prefix']} — {project_display}"
        if group.get("device"):
            header += f"  [{group['device']}]"
        if name:
            header += f"  |  {name}"
        click.echo(header)

        for j, v in enumerate(group["versions"]):
            sub = chr(ord("a") + j)
            ts_display = _format_timestamp(v["timestamp"]) if v["timestamp"] else "(no date)"
            latest_tag = "  <- latest" if j == 0 else ""
            device = f"  [{v['device']}]" if v.get("device") else ""
            click.echo(f"    [{sub}] {ts_display}{device}  {v['filename']}{latest_tag}")
        click.echo()


def _format_server_bundle(b: dict) -> str:
    """One-line description of a server bundle, incl. device and session name when known."""
    device = b.get("device") or "-"
    name = b.get("session_name") or ""
    modified = (b.get("modified") or "")[:16].replace("T", " ")
    line = f"{b['session_prefix']}  {modified}  [{device}]  {b['project']}"
    if name:
        line += f"  |  {name}"
    return line


def _parse_picker_choice(raw: str, groups: list):
    """
    Parse interactive picker input.

    Accepts: "2", "2a", "2 a", "2B"
    Returns: (group_index_0based, version_index_0based) or (None, None) on error.
    """
    raw = raw.strip()
    match = re.fullmatch(r'(\d+)\s*([a-z])?', raw, re.I)
    if not match:
        return None, None

    group_num = int(match.group(1))
    version_letter = match.group(2)

    if group_num < 1 or group_num > len(groups):
        return None, None

    group = groups[group_num - 1]

    if version_letter is None:
        version_idx = 0  # default: latest
    else:
        version_idx = ord(version_letter.lower()) - ord("a")
        if version_idx < 0 or version_idx >= len(group["versions"]):
            return None, None

    return group_num - 1, version_idx


def _extract_project_from_bundle(bundle_path: str) -> str:
    """
    Read bundle metadata to extract the project name (last component of projectPath).

    Used to organise backups into per-project subfolders.
    Returns "" on any error.
    """
    try:
        imp = SessionImporter()
        data = imp.read_bundle(bundle_path)
        meta = data.get("session", {}).get("metadata", {})
        pp = meta.get("projectPath", "")
        if pp:
            clean = pp.replace("${PROJECTS}/", "").replace("${HOME}/", "")
            return Path(clean).name
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------

@click.group()
@click.version_option(version=__version__)
def cli():
    """Claude Context Sync - Transfer Claude Code sessions between devices"""
    pass


@cli.command()
@click.option('--device-id', required=True, help='Device identifier (e.g., laptop, desktop)')
@click.option('--user', help='Windows username (defaults to current user)')
@click.option('--home', help='Home directory path (defaults to current home)')
@click.option('--projects-path', required=True, help='Path to projects directory')
@click.option('--claude-dir', help='Path to .claude directory (optional)')
@click.option('--set-current', is_flag=True, help='Set this device as current')
def config(device_id, user, home, projects_path, claude_dir, set_current):
    """Configure path mappings for a device"""
    try:
        transformer = PathTransformer()

        if user is None:
            import os
            user = os.environ.get('USERNAME', 'user')

        if home is None:
            home = str(Path.home())

        transformer.add_device(
            device_id=device_id,
            user=user,
            home=home,
            projects=projects_path,
            claude_dir=claude_dir
        )

        click.echo(f"[OK] Device '{device_id}' configured successfully")
        click.echo(f"   User: {user}")
        click.echo(f"   Home: {home}")
        click.echo(f"   Projects: {projects_path}")
        click.echo(f"   Claude Dir: {claude_dir or Path(home) / '.claude'}")

        if set_current:
            transformer.set_current_device(device_id)
            click.echo(f"[OK] '{device_id}' set as current device")

        valid, errors = transformer.validate_mappings()
        if not valid:
            click.echo("\n[WARNING] Configuration warnings:")
            for error in errors:
                click.echo(f"   - {error}")

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command()
@click.option('--project', help='Filter by project path')
@click.option('--limit', default=20, help='Maximum number of sessions to show')
def list(project, limit):
    """List available sessions"""
    try:
        exporter = SessionExporter()
        sessions = exporter.list_sessions(project_path=project)

        if not sessions:
            click.echo("No sessions found")
            return

        sessions = sessions[:limit]

        click.echo(f"\nFound {len(sessions)} session(s):\n")

        for session in sessions:
            session_id = session.get('sessionId', 'unknown')
            first_prompt = session.get('firstPrompt', '')
            message_count = session.get('messageCount', 0)
            created = session.get('created', '')
            modified = session.get('modified', '')
            project_dir = session.get('_projectDir', '')

            first_prompt = " ".join(first_prompt.split())
            if len(first_prompt) > 60:
                first_prompt = first_prompt[:57] + "..."

            click.echo(f"Session ID: {session_id}")
            if session.get('sessionName'):
                click.echo(f"  Name: {session['sessionName']}")
            click.echo(f"  First prompt: {first_prompt}")
            click.echo(f"  Messages: {message_count}")
            click.echo(f"  Created: {created}")
            click.echo(f"  Modified: {modified}")
            if project_dir:
                click.echo(f"  Project: {project_dir}")
            if session.get('projectName'):
                click.echo(f"  Project name: {session['projectName']}")
            click.echo()

        if len(sessions) >= limit:
            click.echo(f"(Showing first {limit} sessions. Use --limit to see more)")

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command()
@click.argument('session_id')
@click.option('--output', default='session.bundle', help='Output bundle file path')
@click.option('--compress', is_flag=True, default=False, help='Compress bundle with gzip (.gz)')
def export(session_id, output, compress):
    """Export a session to bundle file"""
    try:
        click.echo(f"Exporting session: {session_id}")
        click.echo(f"Output file: {output}")
        if compress:
            click.echo("Compression: enabled (gzip)\n")
        else:
            click.echo()

        exporter = SessionExporter()
        success = exporter.export_session(session_id, output, compress=compress)

        if success:
            # Calcular nome real do arquivo (pode ter .gz adicionado)
            final_output = output
            if compress and not output.endswith('.gz'):
                final_output = output + '.gz'

            click.echo(f"\n[SUCCESS] Export completed successfully!")
            click.echo(f"\nNext steps:")
            click.echo(f"1. Transfer '{final_output}' to your other device")
            click.echo(f"2. Run: claude-sync import {final_output}")

    except FileNotFoundError as e:
        click.echo(f"[ERROR] {e}", err=True)
        click.echo(f"\nTip: Use 'claude-sync list' to see available sessions")
        raise click.Abort()

    except Exception as e:
        click.echo(f"[ERROR] Error during export: {e}", err=True)
        raise click.Abort()


@cli.command(name='import')
@click.argument('bundle_path')
@click.option('--force', is_flag=True, help='Overwrite existing session')
@click.option('--project-path', default=None,
              help='Local project path on this device (default: current directory)')
def import_cmd(bundle_path, force, project_path):
    """Import a session from bundle file (.bundle, .bundle.gz, or .bundle.gz.enc)"""
    try:
        resolved = project_path or str(Path.cwd())
        click.echo(f"Importing session from: {bundle_path}")
        click.echo(f"Using project path: {resolved}")
        if not project_path:
            click.echo(f"  (use --project-path to change)\n")
        else:
            click.echo()

        # Decrypt if bundle is encrypted
        if bundle_path.endswith(".enc"):
            from .crypto import decrypt_bundle, load_passphrase, PassphraseNotFound

            try:
                passphrase = load_passphrase()
            except PassphraseNotFound:
                passphrase = click.prompt("Bundle is encrypted. Enter passphrase", hide_input=True)

            with open(bundle_path, "rb") as f:
                encrypted_data = f.read()
            decrypted = decrypt_bundle(encrypted_data, passphrase=passphrase)

            # Write decrypted bytes to a temp file (strip .enc) and import normally
            decrypted_path = bundle_path[:-4]
            with open(decrypted_path, "wb") as f:
                f.write(decrypted)
            bundle_path = decrypted_path
            click.echo(f"[OK] Bundle decrypted: {Path(bundle_path).name}\n")

        # Save local backup if a default repo is configured
        try:
            transformer = PathTransformer()
            default_repo = transformer.get_default_repo()
            if default_repo:
                gs = GitSync(repo_url=default_repo)
                backup_project = _extract_project_from_bundle(bundle_path)
                bp = gs.save_local_backup(
                    bundle_path, Path(bundle_path).name[:8],
                    project_name=backup_project
                )
                if bp:
                    click.echo(f"[OK] Local backup saved: {Path(bp).name}\n")
        except Exception:
            pass  # Backup failure must never block the import

        importer = SessionImporter()
        success = importer.import_session(bundle_path, force=force, project_path_override=resolved)

        if success:
            click.echo(f"\n[SUCCESS] Import completed successfully!")
            click.echo(f"\nYou can now resume this session in Claude Code")

    except FileNotFoundError as e:
        click.echo(f"[ERROR] {e}", err=True)
        raise click.Abort()

    except FileExistsError as e:
        click.echo(f"[ERROR] {e}", err=True)
        click.echo(f"\nTip: Use --force to overwrite the existing session")
        raise click.Abort()

    except ValueError as e:
        click.echo(f"[ERROR] {e}", err=True)
        raise click.Abort()

    except Exception as e:
        import json as _json
        if isinstance(e, _json.JSONDecodeError):
            click.echo("[ERROR] Failed to read bundle — the file may be corrupted or decryption used the wrong key/passphrase.", err=True)
        else:
            click.echo(f"[ERROR] Error during import: {e}", err=True)
        raise click.Abort()


@cli.command()
def devices():
    """List configured devices"""
    try:
        transformer = PathTransformer()
        devs = transformer.list_devices()
        current = transformer.current_device

        if not devs:
            click.echo("No devices configured")
            click.echo("\nUse 'claude-sync config' to add a device")
            return

        click.echo(f"\nConfigured devices:\n")

        for device_id, mapping in devs.items():
            marker = "* CURRENT" if device_id == current else ""
            click.echo(f"{device_id} {marker}")
            click.echo(f"  User: {mapping.get('USER')}")
            click.echo(f"  Home: {mapping.get('HOME')}")
            click.echo(f"  Projects: {mapping.get('PROJECTS')}")
            click.echo(f"  Claude Dir: {mapping.get('CLAUDE_DIR')}")
            click.echo()

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command()
@click.argument('device_id')
def use(device_id):
    """Set current device"""
    try:
        transformer = PathTransformer()
        transformer.set_current_device(device_id)

        click.echo(f"[OK] Current device set to: {device_id}")

    except ValueError as e:
        click.echo(f"[ERROR] {e}", err=True)
        click.echo(f"\nUse 'claude-sync devices' to see available devices")
        raise click.Abort()

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command()
@click.argument('url', required=False, default=None)
def repo(url):
    """Set or show default Git repository URL for sync commands.

    Without arguments, shows the currently configured repository.
    With a URL argument, sets it as the new default.
    """
    try:
        transformer = PathTransformer()
        if url:
            transformer.set_default_repo(url)
            click.echo(f"[OK] Default repository set to: {url}")
            click.echo(f"     You can now run sync-push/pull/list without --repo")
        else:
            current = transformer.get_default_repo()
            if current:
                click.echo(f"[OK] Default repository: {current}")
            else:
                click.echo("[INFO] No default repository configured.")
                click.echo("       Run: claude-sync repo <url>")

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command('server-url')
@click.argument('url', required=False, default=None)
@click.option('--clear', is_flag=True, default=False, help='Remove the server URL (back to Git mode; token kept)')
def server_url(url, clear):
    """Set or show the central sync server URL.

    Without arguments, shows the currently configured server URL.
    With a URL argument, sets it as the new default.

    When a server URL is configured, sync-push/pull/list use HTTP
    instead of Git. Git remains as fallback.
    """
    from .server_client import get_server_url, set_server_url, clear_server_url
    if clear:
        clear_server_url()
        click.echo("[OK] Server URL removed — using Git mode")
        return
    if url:
        set_server_url(url)
        click.echo(f"[OK] Server URL set to: {url}")
        click.echo(f"     Run: claude-sync token --save TOKEN  to configure your access token")
    else:
        current = get_server_url()
        if current:
            click.echo(f"[OK] Server URL: {current}")
        else:
            click.echo("[INFO] No server URL configured (using Git mode).")
            click.echo("       Run: claude-sync server-url <url>")


@cli.command('token')
@click.option('--save', 'save_token', default=None, metavar='TOKEN', help='Save your access token')
@click.option('--show', is_flag=True, help='Show if a token is configured (masked)')
@click.option('--create-user', 'create_user', default=None, metavar='USERNAME', help='Admin: create a new user and print their token')
@click.option('--admin', is_flag=True, default=False, help='Grant admin role to the new user (use with --create-user)')
def token_cmd(save_token, show, create_user, admin):
    """Manage server access tokens.

    \b
    Examples:
      claude-sync token --save TOKEN          # save your token locally
      claude-sync token --show                # check if token is configured
      claude-sync token --create-user bob     # admin: create user and get token
    """
    from .server_client import get_token, set_token, create_admin_user, get_server_url

    if save_token:
        set_token(save_token)
        click.echo("[OK] Token saved.")
        return

    if show:
        t = get_token()
        if t:
            click.echo(f"[OK] Token configured: {t[:6]}{'*' * (len(t) - 6)}")
        else:
            click.echo("[INFO] No token configured.")
        return

    if create_user:
        if not get_server_url():
            click.echo("[ERROR] No server URL configured. Run: claude-sync server-url <url>", err=True)
            raise click.Abort()
        try:
            result = create_admin_user(create_user, is_admin=admin)
            click.echo(f"[OK] User '{create_user}' created.")
            click.echo(f"     Token: {result['token']}")
            click.echo(f"     {result['warning']}")
        except Exception as e:
            click.echo(f"[ERROR] {e}", err=True)
            raise click.Abort()
        return

    click.echo("Use --save, --show, or --create-user. See --help.")


def _project_name_from_session(exporter, project_dir: Path, session_id: str) -> str:
    """
    Readable project name for a session without sessions-index metadata:
    the last folder of the session's recorded cwd, else the decoded dir name.
    """
    from .session_meta import find_session_cwd
    cwd = find_session_cwd(Path(project_dir) / f"{session_id}.jsonl")
    if cwd:
        name = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
        if name:
            return name
    return exporter._decode_project_name(Path(project_dir).name)


# --- Per-project Claude memory (~/.claude/projects/<dir>/memory/) -----------------

MAX_MEMORY_FILE = 1024 * 1024


def _read_local_memory(project_dir: Path) -> dict:
    mem = Path(project_dir) / "memory"
    files = {}
    if mem.is_dir():
        for f in sorted(mem.iterdir()):
            if f.is_file() and not f.name.startswith(".") and ".remote." not in f.name \
                    and f.stat().st_size <= MAX_MEMORY_FILE:
                files[f.name] = f.read_text(encoding="utf-8", errors="replace")
    return files


_memory_synced: set = set()


def _sync_memory_up(project_dir: Optional[Path], project_name: str, resolved_repo: Optional[str]) -> int:
    """Upload a project's memory files once per run (best effort; never fails the push)."""
    if not project_dir or not project_name or str(project_dir) in _memory_synced:
        return 0
    _memory_synced.add(str(project_dir))
    try:
        files = _read_local_memory(project_dir)
        if not files:
            return 0
        from .server_client import get_server_url, push_memory
        if get_server_url():
            push_memory(project_name, files)
        else:
            GitSync(repo_url=resolved_repo or _resolve_repo(None)).push_memory(project_name, files)
        logger.log_app(f"Memory synced up: {project_name} ({len(files)} file(s))")
        return len(files)
    except Exception as e:
        logger.log_app(f"Memory sync up skipped for {project_name}: {e}")
        return 0


def _sync_memory_down(project_dir: Optional[Path], project_name: str, resolved_repo: Optional[str] = None) -> None:
    """
    Merge remote memory into the local project WITHOUT overwriting: missing files
    are added; a differing file keeps the local version and the remote one is
    saved next to it as <name>.remote<ext>.
    """
    if not project_dir or not project_name:
        return
    try:
        from .server_client import get_server_url, get_memory
        if get_server_url():
            remote = get_memory(project_name)
        else:
            remote = GitSync(repo_url=resolved_repo or _resolve_repo(None)).get_memory(project_name)
    except Exception as e:
        logger.log_app(f"Memory sync down skipped for {project_name}: {e}")
        return
    if not remote:
        return
    mem = Path(project_dir) / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    added, conflicts = 0, []
    for name, content in remote.items():
        if "/" in name or "\\" in name or name.startswith("."):
            continue
        local = mem / name
        if not local.exists():
            local.write_text(content, encoding="utf-8")
            added += 1
        elif local.read_text(encoding="utf-8", errors="replace") != content:
            stem, dot, ext = name.rpartition(".")
            alt = mem / (f"{stem}.remote.{ext}" if dot else f"{name}.remote")
            alt.write_text(content, encoding="utf-8")
            conflicts.append(alt.name)
    if added:
        click.echo(f"[OK] Memory: added {added} file(s) from the remote project memory")
    if conflicts:
        click.echo(f"[!!] Memory: {len(conflicts)} file(s) differ — remote version saved next to yours: "
                   + ", ".join(conflicts))


# --- Push state: lets bulk pushes skip sessions unchanged since their last push ---

def _push_state_file() -> Path:
    return Path.home() / ".claude-context-sync" / "push-state.json"


def _push_target() -> str:
    """Identify where pushes go (server URL or git repo), so a new target re-pushes everything."""
    from .server_client import get_server_url
    url = get_server_url()
    if url:
        return f"server:{url}"
    try:
        return f"git:{_resolve_repo(None)}"
    except Exception:
        return "git:"


def _load_push_state() -> dict:
    import json as _json
    try:
        data = _json.loads(_push_state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _session_fingerprint(jsonl: Path) -> dict:
    st = jsonl.stat()
    return {"mtime": st.st_mtime, "size": st.st_size}


def _session_unchanged_since_push(exporter, session_id: str) -> bool:
    """True if the session file has the same size/mtime as at its last push to the current target."""
    project_dir = exporter.find_project_by_session(session_id)
    if not project_dir:
        return False
    prev = _load_push_state().get(_push_target(), {}).get(session_id)
    try:
        fp = _session_fingerprint(Path(project_dir) / f"{session_id}.jsonl")
    except OSError:
        return False
    return bool(prev) and prev.get("size") == fp["size"] and prev.get("mtime") == fp["mtime"]


def _record_push(session_id: str, project_dir: Optional[Path]) -> None:
    """Remember the session file's size/mtime after a successful push (best effort)."""
    import json as _json
    from datetime import datetime as _dt
    if not project_dir:
        return
    try:
        jsonl = Path(project_dir) / f"{session_id}.jsonl"
        state = _load_push_state()
        entry = _session_fingerprint(jsonl)
        entry["pushed_at"] = _dt.now().isoformat(timespec="seconds")
        state.setdefault(_push_target(), {})[session_id] = entry
        f = _push_state_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(_json.dumps(state, indent=1), encoding="utf-8")
        tmp.replace(f)
    except Exception:
        pass


def _push_single(session_id: str, resolved_repo: str, compress: bool, encrypt: bool,
                 auto: bool = False, verbose: bool = False, with_subagents: bool = False) -> str:
    """
    Push a single session to the git repo. Returns the destination bundle path.
    Raises on failure. Extracted so --all can reuse it.
    """
    import tempfile, shutil
    from datetime import datetime

    exporter = SessionExporter()

    _tmp_dir = tempfile.mkdtemp(prefix="claude-sync-")
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = str(Path(_tmp_dir) / f"{session_id}_{ts}.bundle")

    label = ""
    project_name = ""
    project_dir = exporter.find_project_by_session(session_id)
    if project_dir:
        index = exporter.read_sessions_index(project_dir)
        meta = exporter.find_session_metadata(index, session_id)
        project_path_meta = (meta or {}).get('projectPath') or (meta or {}).get('fullPath', '')
        if project_path_meta:
            clean = project_path_meta.replace('${PROJECTS}/', '').replace('${HOME}/', '')
            project_name = Path(clean).name or _project_name_from_session(exporter, project_dir, session_id)
        else:
            project_name = _project_name_from_session(exporter, project_dir, session_id)
        first_prompt = (meta or {}).get('firstPrompt', '')[:50]
        if not first_prompt:
            for s in exporter._scan_jsonl_sessions(project_dir):
                if s.get('sessionId') == session_id:
                    first_prompt = s.get('firstPrompt', '')[:50]
                    break
        label = f"{project_name} | {first_prompt}"

    if not auto:
        click.echo(f"  Exporting {session_id[:8]}  {project_name}...")
    exporter.export_session(session_id, output, compress=compress, include_subagents=with_subagents)

    final_output = output
    if compress and not output.endswith('.gz'):
        final_output = output + '.gz'

    if encrypt:
        from .crypto import encrypt_bundle, load_passphrase, PassphraseNotFound
        try:
            passphrase = load_passphrase()
            encrypted_output = final_output + ".enc"
            with open(final_output, "rb") as f:
                data = f.read()
            encrypted = encrypt_bundle(data, passphrase=passphrase)
            with open(encrypted_output, "wb") as f:
                f.write(encrypted)
            import os
            os.remove(final_output)
            final_output = encrypted_output
        except PassphraseNotFound:
            pass  # skip encryption silently if no passphrase saved

    from .server_client import get_server_url, push_bundle as server_push_bundle

    from .session_meta import build_metadata
    bundle_meta = build_metadata(session_id, project_name, Path(final_output).name, project_dir)

    server_url = get_server_url()
    if server_url:
        # Server mode: upload via HTTP
        result = server_push_bundle(Path(final_output), project_name or "default", metadata=bundle_meta)
        dest = f"{server_url}/sessions/{result.get('filename', Path(final_output).name)}"
    else:
        # Git mode
        git_sync = GitSync(repo_url=resolved_repo)
        dest = git_sync.push_bundle(final_output, session_id, label=label, project_name=project_name,
                                    metadata=bundle_meta)
        try:
            git_sync.save_local_backup(final_output, session_id[:8], project_name=project_name)
        except Exception:
            pass

    try:
        shutil.rmtree(_tmp_dir, ignore_errors=True)
    except Exception:
        pass

    _record_push(session_id, project_dir)
    _sync_memory_up(project_dir, project_name, resolved_repo)
    return dest


def _push_all_projects(repo, compress: bool, encrypt: bool, verbose: bool,
                       only_project_dir: Optional[str], force_all: bool,
                       with_subagents: bool = False) -> None:
    """Push the sessions of all projects; continue on errors and print a summary."""
    from .server_client import get_server_url as _get_server_url
    server_url = _get_server_url()
    try:
        resolved_repo = None if server_url else _resolve_repo(repo)
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        raise click.Abort()

    projects_dir = Path.home() / ".claude" / "projects"
    if not projects_dir.exists():
        click.echo("[ERROR] No Claude projects directory found (~/.claude/projects).", err=True)
        raise click.Abort()

    candidates = []
    for project_dir in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
        if only_project_dir and project_dir.name != only_project_dir:
            continue
        for jsonl in project_dir.glob("*.jsonl"):
            if jsonl.is_file():
                candidates.append((project_dir, jsonl))
    if not candidates:
        click.echo("[ERROR] No sessions found" + (f" in project '{only_project_dir}'." if only_project_dir else "."), err=True)
        raise click.Abort()

    state = {} if force_all else _load_push_state().get(_push_target(), {})
    todo, unchanged = [], 0
    for project_dir, jsonl in candidates:
        sid = jsonl.stem
        prev = state.get(sid)
        try:
            fp = _session_fingerprint(jsonl)
        except OSError:
            continue
        if prev and prev.get("size") == fp["size"] and prev.get("mtime") == fp["mtime"]:
            unchanged += 1
            continue
        todo.append((project_dir, jsonl, fp["size"]))
    todo.sort(key=lambda t: t[2])  # small sessions first

    target = server_url or resolved_repo
    click.echo(f"Pushing {len(todo)} session(s) to {target}"
               + (f" ({unchanged} unchanged, skipped)" if unchanged else "") + "\n")

    ok, failed = 0, []
    for i, (project_dir, jsonl, size) in enumerate(todo, 1):
        sid = jsonl.stem
        click.echo(f"[{i}/{len(todo)}] {sid[:8]}  {project_dir.name}  ({size / 1048576:.1f} MB)")
        try:
            _push_single(sid, resolved_repo, compress, encrypt, auto=False, verbose=verbose,
                         with_subagents=with_subagents)
            ok += 1
        except Exception as e:
            click.echo(f"  [ERROR] {sid[:8]}: {e}", err=True)
            failed.append(sid)

    click.echo(f"\n[SUMMARY] pushed: {ok}, unchanged: {unchanged}, failed: {len(failed)}")
    if failed:
        click.echo("  failed: " + ", ".join(f[:8] for f in failed), err=True)
        sys.exit(1)


@cli.command('sync-push')
@click.argument('session_id', required=False, default=None)
@click.option('--session', 'session_opt', default=None, help='Session UUID (alternative to positional argument)')
@click.option('--repo', default=None, help='Git repository URL (SSH or HTTPS, or set default with: claude-sync repo <url>)')
@click.option('--output', default=None, help='Bundle filename (default: <session-id>.bundle)')
@click.option('--compress', is_flag=True, default=False, help='Compress bundle with gzip')
@click.option('--encrypt', is_flag=True, default=False, help='Encrypt bundle with AES-256-GCM (requires crypto-setup or prompts for passphrase)')
@click.option('--auto', is_flag=True, default=False, help='Non-interactive mode for hooks: no prompts, errors go to log file')
@click.option('--verbose', is_flag=True, default=False, help='Write detailed output to ~/.claude-context-sync/logs/app.log')
@click.option('--all', 'push_all', is_flag=True, default=False, help='Push all sessions from the current project directory')
@click.option('--all-projects', 'push_all_projects', is_flag=True, default=False,
              help='Push sessions of ALL projects (only sessions changed since their last push, unless --force-all)')
@click.option('--project-dir', 'only_project_dir', default=None,
              help='With --all-projects: only this Claude project folder (as shown by `list` under "Project:")')
@click.option('--force-all', is_flag=True, default=False,
              help='With --all-projects: also push sessions that are unchanged since their last push')
@click.option('--with-subagents', is_flag=True, default=False,
              help='Also include subagent transcripts (<session>/subagents/*; can be large)')
@click.option('--if-changed', is_flag=True, default=False,
              help='Single session: skip the push if the session is unchanged since its last push (used by watch)')
def sync_push(session_id, session_opt, repo, output, compress, encrypt, auto, verbose, push_all,
              push_all_projects, only_project_dir, force_all, with_subagents, if_changed):
    """Export session and push to Git repository.

    If SESSION_ID is omitted, lists sessions in the current project directory
    and prompts you to choose one.

    Use --all to push every session found in the current project at once.
    Use --auto for hook mode (non-interactive, logs errors to hook.log).
    Use --session UUID to specify a session directly (used by SessionEnd hooks).
    """
    if verbose:
        logger.set_verbose(True)

    # --session option takes precedence over positional argument
    if session_opt:
        session_id = session_opt

    # On Windows, $CLAUDE_SESSION_ID is not expanded by the shell — read from env directly
    import os as _os
    if session_id and session_id.startswith("$"):
        env_var = session_id.lstrip("$")
        session_id = _os.environ.get(env_var) or _os.environ.get(env_var.upper()) or None

    def _abort(message: str, error: Exception = None):
        """Handle errors differently in auto vs interactive mode."""
        if auto:
            logger.log_hook("sync-push", session_id or "", "ERROR", error or Exception(message))
            sys.exit(1)
        else:
            click.echo(f"[ERROR] {message}", err=True)
            raise click.Abort()

    # --all-projects: push every (changed) session of every project
    if push_all_projects:
        _push_all_projects(repo, compress, encrypt, verbose, only_project_dir, force_all, with_subagents)
        return

    # --all: push every session in the current project directory
    if push_all:
        try:
            from .server_client import get_server_url as _get_server_url
            resolved_repo = None if _get_server_url() else _resolve_repo(repo)
            exporter = SessionExporter()
            sessions = exporter.list_sessions(project_path=str(Path.cwd()))
            if not sessions:
                click.echo("[ERROR] No sessions found for the current directory.", err=True)
                raise click.Abort()
            click.echo(f"Pushing all {len(sessions)} session(s) from {Path.cwd().name}:\n")
            ok = 0
            fail = 0
            for s in sessions:
                sid = s['sessionId']
                try:
                    # Invoke sync_push logic recursively via the standalone helper
                    _push_single(sid, resolved_repo, compress, encrypt, auto=False, verbose=verbose,
                                 with_subagents=with_subagents)
                    ok += 1
                except Exception as e:
                    click.echo(f"  [ERROR] {sid[:8]}: {e}", err=True)
                    fail += 1
            click.echo(f"\n[OK] Pushed {ok} session(s)" + (f", {fail} failed" if fail else "") + ".")
        except click.Abort:
            raise
        except Exception as e:
            click.echo(f"[ERROR] {e}", err=True)
            raise click.Abort()
        return

    try:
        from .server_client import get_server_url as _get_server_url
        resolved_repo = None if _get_server_url() else _resolve_repo(repo)
        exporter = SessionExporter()

        # No session_id in auto mode: cannot use interactive picker
        if session_id is None and auto:
            _abort("--auto requires --session SESSION_ID")
            return

        # No session_id in interactive mode: show picker
        if session_id is None:
            sessions = exporter.list_sessions(project_path=str(Path.cwd()))

            if not sessions:
                click.echo("[ERROR] No sessions found for the current directory.", err=True)
                click.echo("  Run from inside a project folder, or pass a session ID explicitly.")
                click.echo("  Example: claude-sync sync-push 097f3474-...")
                raise click.Abort()

            click.echo(f"Sessions in current project ({Path.cwd().name}):\n")
            for i, s in enumerate(sessions):
                prompt = s.get('firstPrompt', '')[:60]
                modified = s.get('modified', '')[:10]
                click.echo(f"  [{i + 1}] {s['sessionId'][:8]}  {modified}  {prompt}")

            choice = click.prompt("\nChoose session number", type=int)
            if choice < 1 or choice > len(sessions):
                click.echo(f"[ERROR] Invalid choice: {choice}. Must be between 1 and {len(sessions)}.", err=True)
                raise click.Abort()

            session_id = sessions[choice - 1]['sessionId']
            click.echo()

        if if_changed and _session_unchanged_since_push(exporter, session_id):
            if auto:
                logger.log_hook("sync-push", session_id, "SKIPPED (unchanged)")
            else:
                click.echo(f"[--] {session_id[:8]} unchanged since its last push — skipped")
            return

        # Default output name includes session-id + timestamp to avoid collisions
        # Bundle is written to a temp directory to avoid polluting the project folder
        import tempfile
        _tmp_dir = tempfile.mkdtemp(prefix="claude-sync-")
        if output is None:
            from datetime import datetime
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            output = str(Path(_tmp_dir) / f"{session_id}_{ts}.bundle")
        else:
            # User specified a custom output — respect it but still use tmp as base if relative
            if not Path(output).is_absolute():
                output = str(Path(_tmp_dir) / output)

        # 1. Gather metadata for descriptive commit label and project folder
        label = ""
        project_name = ""
        project_dir = exporter.find_project_by_session(session_id)
        if project_dir:
            index = exporter.read_sessions_index(project_dir)
            meta = exporter.find_session_metadata(index, session_id)
            # Derive project name from metadata or from the encoded directory name
            project_path_meta = (meta or {}).get('projectPath') or (meta or {}).get('fullPath', '')
            if project_path_meta:
                clean = project_path_meta.replace('${PROJECTS}/', '').replace('${HOME}/', '')
                project_name = Path(clean).name or _project_name_from_session(exporter, project_dir, session_id)
            else:
                project_name = _project_name_from_session(exporter, project_dir, session_id)
            first_prompt = (meta or {}).get('firstPrompt', '')[:50]
            if not first_prompt:
                # Try scanning file for first prompt if not in index
                scanned = exporter._scan_jsonl_sessions(project_dir)
                for s in scanned:
                    if s.get('sessionId') == session_id:
                        first_prompt = s.get('firstPrompt', '')[:50]
                        break
            label = f"{project_name} | {first_prompt}"

        # 2. Export session locally
        if not auto:
            click.echo(f"Exporting session: {session_id}\n")
        logger.log_app(f"Exporting session {session_id[:8]}...")
        exporter.export_session(session_id, output, compress=compress, include_subagents=with_subagents)

        final_output = output
        if compress and not output.endswith('.gz'):
            final_output = output + '.gz'

        logger.log_app(f"Bundle written: {final_output}")

        # 3. Optionally encrypt the bundle
        if encrypt:
            from .crypto import encrypt_bundle, load_passphrase, PassphraseNotFound

            try:
                passphrase = load_passphrase()
            except PassphraseNotFound:
                if auto:
                    # In auto mode, no saved passphrase means skip encryption silently
                    encrypt = False
                    passphrase = None
                else:
                    passphrase = click.prompt("Encryption passphrase", hide_input=True)

            if encrypt:
                encrypted_output = final_output + ".enc"
                with open(final_output, "rb") as f:
                    data = f.read()
                encrypted = encrypt_bundle(data, passphrase=passphrase)
                with open(encrypted_output, "wb") as f:
                    f.write(encrypted)
                import os
                os.remove(final_output)
                final_output = encrypted_output
                logger.log_app(f"Bundle encrypted: {final_output}")

        # 4. Push to server or Git repo
        from .server_client import get_server_url, push_bundle as server_push_bundle
        from .session_meta import build_metadata
        bundle_meta = build_metadata(session_id, project_name, Path(final_output).name, project_dir)
        _server_url = get_server_url()
        if _server_url:
            if not auto:
                click.echo(f"\nPushing to server: {_server_url}")
            logger.log_app(f"Pushing to server {_server_url}...")
            result = server_push_bundle(Path(final_output), project_name or "default", metadata=bundle_meta)
            dest = f"{_server_url}/sessions/{result.get('filename', Path(final_output).name)}"
            logger.log_app(f"Server push OK: {result.get('filename')}")
        else:
            if not auto:
                click.echo(f"\nPushing to Git repository: {resolved_repo}")
            logger.log_app(f"Pushing to {resolved_repo}...")
            git_sync = GitSync(repo_url=resolved_repo)
            dest = git_sync.push_bundle(final_output, session_id, label=label, project_name=project_name,
                                    metadata=bundle_meta)
            logger.log_app(f"Git push OK: {Path(dest).name}")
            # Save local backup (silent — does not affect the main flow on failure)
            try:
                backup_path = git_sync.save_local_backup(final_output, session_id[:8], project_name=project_name)
                if backup_path:
                    logger.log_app(f"Local backup saved: {Path(backup_path).name}")
            except Exception:
                pass

        # Clean up temp bundle files
        try:
            import shutil
            if '_tmp_dir' in locals():
                shutil.rmtree(_tmp_dir, ignore_errors=True)
        except Exception:
            pass

        _record_push(session_id, project_dir)
        _sync_memory_up(project_dir, project_name, resolved_repo)

        if auto:
            logger.log_hook("sync-push", session_id, "OK")
        elif _server_url:
            click.echo(f"[OK] Bundle uploaded to server: {Path(dest).name}")
            click.echo(f"\n[SUCCESS] Session synced to the server successfully!")
            click.echo(f"\nOn another device, run:")
        else:
            click.echo(f"[OK] Bundle pushed to repository: {Path(dest).name}")
            click.echo(f"\n[SUCCESS] Session synced to Git successfully!")
            click.echo(f"\nOn another device, run:")
            click.echo(f"  claude-sync sync-pull {session_id[:8]}")

    except FileNotFoundError as e:
        if auto:
            logger.log_hook("sync-push", session_id or "", "ERROR", e)
            sys.exit(1)
        else:
            click.echo(f"[ERROR] {e}", err=True)
            click.echo(f"\nTip: Use 'claude-sync list' to see available sessions")
            raise click.Abort()

    except Exception as e:
        if auto:
            logger.log_hook("sync-push", session_id or "", "ERROR", e)
            sys.exit(1)
        else:
            click.echo(f"[ERROR] Error during sync-push: {e}", err=True)
            raise click.Abort()


@cli.command('sync-pull')
@click.argument('session_id_prefix', required=False, default=None)
@click.option('--repo', default=None, help='Git repository URL (SSH or HTTPS, or set default with: claude-sync repo <url>)')
@click.option('--force', is_flag=True, help='Overwrite existing session')
@click.option('--project-path', default=None,
              help='Local project path on this device (default: current directory)')
@click.option('--latest', is_flag=True, default=False, help='Pull the most recently pushed bundle')
@click.option('--auto', is_flag=True, default=False, help='Non-interactive mode for hooks: no prompts, errors go to log file')
@click.option('--verbose', is_flag=True, default=False, help='Write detailed output to ~/.claude-context-sync/logs/app.log')
@click.option('--all', 'pull_all', is_flag=True, default=False, help='Pull all available bundles from the repository (latest version of each session)')
@click.option('--bundle-file', default=None, help='Exact bundle filename to pull (used by extension to pull a specific version)')
@click.option('--no-overwrite', is_flag=True, default=False,
              help='Never overwrite: fail if the session already exists locally in any project (ignored with --force)')
@click.option('--as-copy', is_flag=True, default=False,
              help='Import under a NEW session id (local copy untouched); title gets the source label appended')
@click.option('--copy-label', default=None, help='With --as-copy: label for the title, e.g. the source device')
def sync_pull(session_id_prefix, repo, force, project_path, latest, auto, verbose, pull_all, bundle_file,
              no_overwrite, as_copy, copy_label):
    """Pull bundle from Git repository and import session.

    If SESSION_ID_PREFIX is omitted, shows an interactive grouped picker.
    Choose a session with [N] (latest version) or [Na] / [Nb] (specific version).

    Use --all to pull every session available in the repository at once.
    Use --latest to pull the most recently pushed bundle.
    Use --auto for hook mode (non-interactive, logs errors to hook.log).
    """
    if verbose:
        logger.set_verbose(True)

    from .server_client import get_server_url, pull_bundle as server_pull_bundle, list_sessions as server_list_sessions
    import tempfile as _tmpmod

    server_url = get_server_url()

    # Server mode: intercept before git logic
    if server_url and not pull_all:
        try:
            resolved = project_path or str(Path.cwd())
            tmp_dir = Path(_tmpmod.mkdtemp(prefix="claude-sync-pull-"))
            if session_id_prefix:
                bundle_path = str(server_pull_bundle(session_id_prefix, tmp_dir, filename=bundle_file))
            elif latest:
                bundles = server_list_sessions()
                if not bundles:
                    if auto:
                        sys.exit(0)
                    click.echo("[INFO] No bundles found on server. Nothing to pull.")
                    return
                bundles.sort(key=lambda b: b["modified"], reverse=True)
                bundle_path = str(server_pull_bundle(bundles[0]["session_prefix"], tmp_dir))
            else:
                # Interactive picker from server
                bundles = server_list_sessions()
                if not bundles:
                    click.echo("[ERROR] No bundles found on server.", err=True)
                    raise click.Abort()
                click.echo(f"Available sessions on server:\n")
                bundles.sort(key=lambda b: b.get("modified", ""), reverse=True)
                for i, b in enumerate(bundles, 1):
                    click.echo(f"  [{i}] {_format_server_bundle(b)}")
                raw = click.prompt("Choose session [number]")
                try:
                    chosen = bundles[int(raw) - 1]
                except (ValueError, IndexError):
                    click.echo(f"[ERROR] Invalid choice.", err=True)
                    raise click.Abort()
                bundle_path = str(server_pull_bundle(chosen["session_prefix"], tmp_dir, filename=chosen["filename"]))

            if not auto:
                click.echo(f"Importing session from server bundle...")
            importer = SessionImporter()
            importer.import_session(bundle_path, force=force, project_path_override=resolved,
                                    no_overwrite=no_overwrite, as_copy=as_copy, copy_label=copy_label)
            click.echo(f"[OK] Session imported to: {resolved}")
            _sync_memory_down(getattr(importer, "last_project_dir", None),
                              getattr(importer, "last_project_name", ""))
            return
        except click.Abort:
            raise
        except FileExistsError as e:
            # Not a server problem: don't fall back to git, just report it
            click.echo(f"[ERROR] {e}", err=True)
            sys.exit(3)
        except Exception as e:
            click.echo(f"  [WARN] Server pull failed ({e}), falling back to git...", err=True)

    # --all: pull the latest version of every session in the repository
    if pull_all:
        try:
            resolved_repo = _resolve_repo(repo)
            resolved = project_path or str(Path.cwd())
            git_sync = GitSync(repo_url=resolved_repo)
            bundles = git_sync.list_bundles()
            if not bundles:
                click.echo("[ERROR] No bundles found in repository.", err=True)
                raise click.Abort()

            # Group by session prefix and pick the latest (highest timestamp) of each
            from collections import defaultdict as _dd
            groups: dict = _dd(builtins.list)
            for b in bundles:
                groups[b["session_id_prefix"]].append(b)

            click.echo(f"Pulling all {len(groups)} session(s) from repository:\n")
            ok = 0
            fail = 0
            importer = SessionImporter()
            for prefix, versions in groups.items():
                versions.sort(key=lambda v: v["timestamp"], reverse=True)
                bundle_path = versions[0]["path"]
                try:
                    if bundle_path.endswith(".enc"):
                        click.echo(f"  [SKIP] {prefix} — encrypted bundle (use manual sync-pull)", err=True)
                        continue
                    importer.import_session(bundle_path, force=force or True, project_path_override=resolved)
                    click.echo(f"  [OK] {prefix}")
                    ok += 1
                except Exception as e:
                    click.echo(f"  [ERROR] {prefix}: {e}", err=True)
                    fail += 1

            click.echo(f"\n[OK] Pulled {ok} session(s)" + (f", {fail} failed" if fail else "") + ".")
        except click.Abort:
            raise
        except Exception as e:
            click.echo(f"[ERROR] {e}", err=True)
            raise click.Abort()
        return

    try:
        resolved_repo = _resolve_repo(repo)
        resolved = project_path or str(Path.cwd())

        if not auto:
            click.echo(f"Pulling from Git repository: {resolved_repo}")
            click.echo(f"Using project path: {resolved}")
            if not project_path:
                click.echo(f"  (use --project-path to change)\n")
            else:
                click.echo()

        logger.log_app(f"Pulling from {resolved_repo}...")
        git_sync = GitSync(repo_url=resolved_repo)

        # --latest: pull the most recently pushed bundle (used by SessionStart hook)
        if latest:
            bundle_path = git_sync.get_latest_bundle()
            if bundle_path is None:
                if auto:
                    logger.log_hook("sync-pull", "", "OK")
                    sys.exit(0)
                else:
                    click.echo("[INFO] No bundles found in repository. Nothing to pull.")
                    return
        elif session_id_prefix is None:
            # Interactive grouped picker
            bundles = git_sync.list_bundles()

            if not bundles:
                click.echo("[ERROR] No bundles found in repository.", err=True)
                click.echo("  Push a session first with: claude-sync sync-push")
                raise click.Abort()

            labels = git_sync.get_bundle_labels()
            groups = _group_bundles(bundles, labels)

            click.echo(f"Available sessions in repository:\n")
            _print_git_groups(groups)

            raw_choice = click.prompt(
                "Choose session [number] or [number+letter] for specific version (e.g. 1, 2a, 2b)"
            )
            group_idx, version_idx = _parse_picker_choice(raw_choice, groups)
            if group_idx is None:
                click.echo(f"[ERROR] Invalid choice: {raw_choice!r}", err=True)
                raise click.Abort()

            chosen_group = groups[group_idx]
            chosen_version = chosen_group["versions"][version_idx]
            session_id_prefix = chosen_group["session_prefix"]
            bundle_path = chosen_version["path"]
            click.echo()
        elif bundle_file:
            bundle_path = git_sync.pull_bundle_by_filename(bundle_file)
            if bundle_path is None:
                click.echo(f"[ERROR] Bundle file not found: {bundle_file}", err=True)
                raise click.Abort()
        else:
            bundle_path = git_sync.pull_bundle(session_id_prefix)

        if bundle_path is None:
            msg = f"No bundle found for session prefix '{session_id_prefix}'"
            if auto:
                logger.log_hook("sync-pull", session_id_prefix or "", "ERROR", Exception(msg))
                sys.exit(1)
            else:
                click.echo(f"[ERROR] {msg}", err=True)
                click.echo(f"\nRun 'claude-sync sync-list' to see available bundles.")
                raise click.Abort()

        logger.log_app(f"Found bundle: {Path(bundle_path).name}")

        if not auto:
            click.echo(f"[OK] Found bundle: {Path(bundle_path).name}\n")

        # Decrypt if bundle is encrypted
        if bundle_path.endswith(".enc"):
            from .crypto import decrypt_bundle, load_passphrase, PassphraseNotFound

            try:
                passphrase = load_passphrase()
            except PassphraseNotFound:
                if auto:
                    err = Exception("Bundle is encrypted but no passphrase saved. Run 'claude-sync crypto-setup' first.")
                    logger.log_hook("sync-pull", "", "ERROR", err)
                    sys.exit(1)
                else:
                    passphrase = click.prompt("Bundle is encrypted. Enter passphrase", hide_input=True)

            with open(bundle_path, "rb") as f:
                encrypted_data = f.read()
            decrypted = decrypt_bundle(encrypted_data, passphrase=passphrase)

            decrypted_path = bundle_path[:-4]
            with open(decrypted_path, "wb") as f:
                f.write(decrypted)
            bundle_path = decrypted_path
            logger.log_app(f"Bundle decrypted: {Path(bundle_path).name}")

        # Save local backup before importing
        try:
            backup_project = _extract_project_from_bundle(bundle_path)
            backup_path = git_sync.save_local_backup(
                bundle_path, session_id_prefix or Path(bundle_path).name[:8],
                project_name=backup_project
            )
            if backup_path:
                logger.log_app(f"Local backup saved: {Path(backup_path).name}")
        except Exception:
            pass  # Backup failure must never block the import

        # Import session — in auto mode always force-overwrite (hook must stay up to date)
        importer = SessionImporter()
        success = importer.import_session(bundle_path, force=force or auto, project_path_override=resolved,
                                          no_overwrite=no_overwrite, as_copy=as_copy, copy_label=copy_label)
        if success:
            _sync_memory_down(getattr(importer, "last_project_dir", None),
                              getattr(importer, "last_project_name", ""), resolved_repo)

        if success:
            if auto:
                logger.log_hook("sync-pull", "", "OK")
            else:
                click.echo(f"\n[SUCCESS] Session synced from Git successfully!")
                click.echo(f"\nYou can now resume this session in Claude Code")

    except FileExistsError as e:
        if auto:
            logger.log_hook("sync-pull", "", "ERROR", e)
            sys.exit(1)
        else:
            click.echo(f"[ERROR] {e}", err=True)
            click.echo(f"\nTip: Use --force to overwrite the existing session")
            raise click.Abort()

    except ValueError as e:
        if auto:
            logger.log_hook("sync-pull", "", "ERROR", e)
            sys.exit(1)
        else:
            click.echo(f"[ERROR] {e}", err=True)
            raise click.Abort()

    except Exception as e:
        if auto:
            # In auto (SessionStart hook) mode, network/git errors are non-critical:
            # the user may be offline or the repo may be temporarily unavailable.
            # Always log to hook.log, but exit 0 for transient errors so the IDE
            # does not show a scary error notification on every startup.
            import subprocess as _sp
            is_transient = isinstance(e, _sp.CalledProcessError) or any(
                kw in str(e).lower() for kw in ("git", "ssh", "network", "connection", "timeout", "remote")
            )
            logger.log_hook("sync-pull", "", "ERROR", e)
            sys.exit(0 if is_transient else 1)
        else:
            click.echo(f"[ERROR] Error during sync-pull: {e}", err=True)
            raise click.Abort()


@cli.command('sync-list')
@click.option('--repo', default=None, help='Git repository URL (SSH or HTTPS, or set default with: claude-sync repo <url>)')
def sync_list(repo):
    """List bundles available in Git repository or server, grouped by session."""
    from .server_client import get_server_url, list_sessions as server_list_sessions

    server_url = get_server_url()
    if server_url:
        try:
            bundles = server_list_sessions()
            if not bundles:
                click.echo("No bundles found on server")
                return
            click.echo(f"Fetching bundle list from server: {server_url}\n")
            click.echo(f"Found {len(bundles)} bundle(s):\n")
            bundles.sort(key=lambda b: b.get("modified", ""), reverse=True)
            for b in bundles:
                click.echo(f"  {_format_server_bundle(b)}")
                click.echo(f"      {b['filename']}  ({b['size']} bytes)")
            return
        except Exception as e:
            click.echo(f"  [WARN] Server list failed ({e}), falling back to git...", err=True)

    try:
        resolved_repo = _resolve_repo(repo)
        click.echo(f"Fetching bundle list from: {resolved_repo}\n")
        git_sync = GitSync(repo_url=resolved_repo)
        bundles = git_sync.list_bundles()

        if not bundles:
            click.echo("No bundles found in repository")
            return

        labels = git_sync.get_bundle_labels()
        groups = _group_bundles(bundles, labels)

        click.echo(f"Found {len(bundles)} bundle(s) in {len(groups)} session(s):\n")

        _print_git_groups(groups)

        click.echo(f"To import a session:")
        click.echo(f"  claude-sync sync-pull <session-prefix>")
        click.echo(f"  claude-sync sync-pull  (interactive picker)")

    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()


@cli.command('sync-delete')
@click.argument('session_prefix')
@click.option('--bundle-file', default=None, help='Delete only this version (exact bundle filename)')
@click.option('--repo', default=None, help='Git repository URL (git mode)')
@click.option('--yes', is_flag=True, default=False, help='Do not ask for confirmation')
def sync_delete(session_prefix, bundle_file, repo, yes):
    """Delete a session (all versions) or one version from the server / Git repo.

    Local sessions on this machine are never touched.
    """
    import re as _re
    if not _re.fullmatch(r"[0-9A-Fa-f-]{8,36}", session_prefix):
        click.echo("[ERROR] Give at least the first 8 characters of the session ID.", err=True)
        raise click.Abort()
    what = f"version {bundle_file}" if bundle_file else f"ALL versions of session {session_prefix[:8]}"
    from .server_client import get_server_url, delete_session
    server_url = get_server_url()
    where = server_url or "the Git repository"
    if not yes and not click.confirm(f"Delete {what} from {where}?", default=False):
        click.echo("Cancelled.")
        return
    try:
        if server_url:
            count = delete_session(session_prefix, filename=bundle_file).get("deleted", 0)
        else:
            count = GitSync(repo_url=_resolve_repo(repo)).delete_bundles(session_prefix, filename=bundle_file)
    except Exception as e:
        click.echo(f"[ERROR] Delete failed: {e}", err=True)
        sys.exit(1)
    if count:
        click.echo(f"[OK] Deleted {count} bundle(s) from {where}")
    else:
        click.echo(f"[--] Nothing found for {session_prefix[:8]}", err=True)
        sys.exit(1)


@cli.command('share')
@click.argument('session_prefix')
@click.option('--with', 'share_with', required=True, help='Username to share with (or * for everyone)')
@click.option('--message', default='', help='Optional message to the recipient')
def share_cmd(session_prefix, share_with, message):
    """Share a session with another user on the server.

    \b
    Examples:
      claude-sync share 097f3474 --with maria
      claude-sync share 097f3474 --with '*'
    """
    from .server_client import get_server_url, share_session, list_sessions as server_list_sessions

    if not get_server_url():
        click.echo("[ERROR] No server configured. Run: claude-sync server-url <url>", err=True)
        raise click.Abort()

    # Find the project name for this session
    exporter = SessionExporter()
    project = "default"
    project_dir = exporter.find_project_by_session(session_prefix)
    if project_dir:
        project = exporter._decode_project_name(project_dir.name)

    try:
        result = share_session(session_prefix, project, share_with, message)
        click.echo(f"[OK] Session {session_prefix[:8]} shared with '{share_with}'")
        click.echo(f"     Share ID: {result['share_id']}")
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        raise click.Abort()


@cli.command('inbox')
@click.option('--pull', 'pull_share_id', default=None, metavar='SHARE_ID', help='Download a shared session by share ID')
@click.option('--project-path', default=None, help='Where to import the session (default: current directory)')
def inbox_cmd(pull_share_id, project_path):
    """List or download sessions shared with you.

    \b
    Examples:
      claude-sync inbox                          # list shared sessions
      claude-sync inbox --pull SHARE_ID          # download a shared session
    """
    from .server_client import get_server_url, get_inbox, download_shared_bundle

    if not get_server_url():
        click.echo("[ERROR] No server configured. Run: claude-sync server-url <url>", err=True)
        raise click.Abort()

    if pull_share_id:
        # Download and import the shared bundle
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix="claude-sync-inbox-")) / f"{pull_share_id}.bundle.gz"
        try:
            download_shared_bundle(pull_share_id, tmp)
            resolved = project_path or str(Path.cwd())
            importer = SessionImporter()
            importer.import_session(str(tmp), force=True, project_path_override=resolved)
            click.echo(f"[OK] Session imported into: {resolved}")
        except Exception as e:
            click.echo(f"[ERROR] {e}", err=True)
            raise click.Abort()
        finally:
            try:
                import shutil
                shutil.rmtree(tmp.parent, ignore_errors=True)
            except Exception:
                pass
        return

    # List inbox
    try:
        shares = get_inbox()
        if not shares:
            click.echo("[--] No sessions shared with you.")
            return
        click.echo(f"Sessions shared with you ({len(shares)}):\n")
        for s in shares:
            created = s.get("created_at", "")[:10]
            msg = f"  — {s['message']}" if s.get("message") else ""
            click.echo(f"  {s['share_id'][:8]}  {s['shared_by']:12}  {s['project']:20}  {created}{msg}")
            click.echo(f"           Session: {s['session_prefix']}")
            click.echo(f"           Pull:    claude-sync inbox --pull {s['share_id']}")
            click.echo()
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        raise click.Abort()


@cli.command('hooks-install')
@click.option('--force', is_flag=True, default=False,
              help='Overwrite existing hooks with the current version')
def hooks_install(force):
    """Install the automatic push hook in Claude Code (SessionEnd).

    After running this command, sessions are pushed automatically when you close
    a Claude conversation. There is no automatic pull (it could overwrite local
    sessions); an old SessionStart pull hook is removed. Pull manually instead.

    If hooks are already installed, shows their current commands without modifying
    anything. Use --force to update them to the current version.

    Run 'hooks-uninstall' to remove the hooks.
    """
    try:
        manager = HooksManager()
        results = manager.install(force=force)

        installed = [e for e, s in results.items() if s == "installed"]
        updated = [e for e, s in results.items() if s == "updated"]
        already = [e for e, s in results.items() if s == "already_installed"]

        if results.get("SessionStart") == "removed":
            click.echo("[OK] Removed the old automatic pull hook (SessionStart) — pull manually from now on")

        # Case 1: all already installed, no --force
        if already and not installed and not updated:
            cmds = manager.get_installed_commands()
            click.echo("[--] Hooks already installed:")
            for event in already:
                cmd = cmds.get(event, "(command not found)")
                click.echo(f"     {event:<14}: {cmd}")
            click.echo()
            click.echo("To update hooks to the current version, run:")
            click.echo("  claude-sync hooks-install --force")
            return

        # Case 2: --force update
        if updated:
            click.echo(f"[OK] Hooks updated (force reinstall):")
            for event in updated:
                click.echo(f"     {event}: updated")
        # Case 3: fresh install
        if installed:
            click.echo(f"[OK] Hooks installed: {', '.join(installed)}")

        click.echo(f"\nHooks configured in: ~/.claude/settings.json")
        click.echo(f"Backup saved to:      ~/.claude/settings.json.bak")
        click.echo(f"\nFrom now on:")
        click.echo(f"  - When you close a Claude session: sync-push runs automatically")
        click.echo(f"  - Pulling is manual (extension or: claude-sync sync-pull)")
        click.echo(f"\nTo remove hooks, run: claude-sync hooks-uninstall")

    except Exception as e:
        click.echo(f"[ERROR] Error installing hooks: {e}", err=True)
        raise click.Abort()


@cli.command('hooks-uninstall')
def hooks_uninstall():
    """Remove automatic sync hooks from Claude Code settings."""
    try:
        manager = HooksManager()
        results = manager.uninstall()

        removed = [e for e, s in results.items() if s == "removed"]
        not_found = [e for e, s in results.items() if s == "not_found"]

        if removed:
            click.echo(f"[OK] Hooks removed: {', '.join(removed)}")
        if not_found:
            click.echo(f"[--] Not found (already removed): {', '.join(not_found)}")

        click.echo(f"\nBackup saved to: ~/.claude/settings.json.bak")

    except Exception as e:
        click.echo(f"[ERROR] Error removing hooks: {e}", err=True)
        raise click.Abort()


@cli.command('crypto-setup')
def crypto_setup():
    """Save an encryption passphrase for automatic encrypted sync.

    The passphrase is saved locally and used to encrypt/decrypt bundles.
    Run this command with the SAME passphrase on every machine you use —
    bundles encrypted on one machine will then be decryptable on any other.

    To use encryption without saving the passphrase, pass --encrypt to
    sync-push and enter the passphrase each time when prompted.
    """
    try:
        from .crypto import setup_key
    except ImportError:
        click.echo("Error: the 'cryptography' package is required for encryption.", err=True)
        click.echo("Install it with:\n  pip install cryptography", err=True)
        raise click.Abort()

    try:
        passphrase = click.prompt("Enter passphrase", hide_input=True)
        confirm = click.prompt("Confirm passphrase", hide_input=True)

        if passphrase != confirm:
            click.echo("[ERROR] Passphrases do not match.", err=True)
            raise click.Abort()

        if len(passphrase) < 8:
            click.echo("[ERROR] Passphrase must be at least 8 characters.", err=True)
            raise click.Abort()

        saved_path = setup_key(passphrase)
        click.echo(f"\n[OK] Passphrase saved to: {saved_path}")
        click.echo(f"\nRun this command with the same passphrase on every machine.")
        click.echo(f"sync-push will now encrypt bundles automatically when using --encrypt or --auto.")

    except click.Abort:
        raise
    except Exception as e:
        click.echo(f"[ERROR] Error setting up encryption: {e}", err=True)
        raise click.Abort()


@cli.command('watch')
@click.option('--daemon', is_flag=True, default=False, help='Run in background (saves PID to ~/.claude-context-sync/watch.pid)')
@click.option('--stop', is_flag=True, default=False, help='Stop the background daemon')
@click.option('--status', is_flag=True, default=False, help='Show watcher status')
@click.option('--repo', default=None, help='Git repository URL (or use configured default)')
@click.option('--idle-minutes', default=5.0, show_default=True,
              help='Push a session only after it has been idle this long')
@click.option('--min-interval-minutes', default=30.0, show_default=True,
              help='Push the same session at most once per this many minutes')
@click.option('--debounce', default=None, type=float, help='Deprecated: idle time in seconds (overrides --idle-minutes)')
@click.option('--with-subagents', is_flag=True, default=False, help='Include subagent transcripts in pushes')
def watch(daemon, stop, status, repo, idle_minutes, min_interval_minutes, debounce, with_subagents):
    """Watch for session changes and auto-push them.

    Monitors ~/.claude/projects/*/*.jsonl for modifications. A changed session
    is pushed after IDLE minutes without changes, at most once per MIN-INTERVAL
    minutes per session, and only if it changed since its last push.

    \b
    Examples:
      claude-sync watch                # run in foreground (Ctrl-C to stop)
      claude-sync watch --daemon       # run in background
      claude-sync watch --status       # check if daemon is running
      claude-sync watch --stop         # stop the background daemon
    """
    from .watcher import (
        WATCHDOG_AVAILABLE, SessionWatcher,
        get_status, read_pid, is_running, clear_pid, write_pid, _log,
        PID_FILE, LOG_FILE,
    )

    if not WATCHDOG_AVAILABLE:
        click.echo("[ERROR] watchdog is not installed.", err=True)
        click.echo("Install it with:\n  pip install watchdog", err=True)
        raise click.Abort()

    # --status
    if status:
        s = get_status()
        if s["running"]:
            click.echo(f"[OK] Watcher is running (PID {s['pid']})")
        else:
            click.echo("[--] Watcher is not running")
        if s["last_time"]:
            click.echo(f"     Last sync : {s['last_time'][:19]} — {s.get('last_session', '')[:8]} ({s.get('last_status', '')})")
        click.echo(f"     Log file  : {s['log_file']}")
        return

    # --stop
    if stop:
        pid = read_pid()
        if pid is None or not is_running(pid):
            click.echo("[--] Watcher is not running")
            clear_pid()
            return
        import signal as _sig
        try:
            import os as _os
            _os.kill(pid, _sig.SIGTERM)
            click.echo(f"[OK] Stopped watcher (PID {pid})")
        except Exception as e:
            click.echo(f"[ERROR] Could not stop process {pid}: {e}", err=True)
        clear_pid()
        return

    # Check if already running
    existing_pid = read_pid()
    if existing_pid and is_running(existing_pid):
        click.echo(f"[--] Watcher already running (PID {existing_pid})")
        click.echo(f"     Use --stop to stop it, or --status to check.")
        return

    repo_url = None
    if repo:
        repo_url = repo
    else:
        try:
            repo_url = _resolve_repo(None)
        except click.UsageError:
            repo_url = None  # will use default configured at push time

    if daemon:
        # Fork a background process
        import subprocess as _sp
        from .watcher import _resolve_executable as _rex
        exe = _rex()
        args = [exe, "watch", "--idle-minutes", str(idle_minutes),
                "--min-interval-minutes", str(min_interval_minutes)]
        if debounce is not None:
            args += ["--debounce", str(debounce)]
        if with_subagents:
            args += ["--with-subagents"]
        if repo_url:
            args += ["--repo", repo_url]
        proc = _sp.Popen(args, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                         start_new_session=True)
        click.echo(f"[OK] Watcher started in background (PID {proc.pid})")
        click.echo(f"     Monitoring: ~/.claude/projects/")
        click.echo(f"     Log file  : {LOG_FILE}")
        click.echo(f"     Stop with : claude-sync watch --stop")
        # Write PID from the parent so --status works immediately
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(proc.pid))
        return

    # Foreground mode
    write_pid()
    idle_seconds = debounce if debounce is not None else idle_minutes * 60
    click.echo(f"[OK] Watching ~/.claude/projects/ (idle {idle_seconds:.0f}s, "
               f"min interval {min_interval_minutes:g} min per session)")
    click.echo(f"     Ctrl-C to stop")
    if repo_url:
        click.echo(f"     Repo: {repo_url}")
    click.echo()
    try:
        watcher = SessionWatcher(repo_url=repo_url, debounce_seconds=idle_seconds,
                                 min_interval_seconds=min_interval_minutes * 60,
                                 with_subagents=with_subagents)
        watcher.start(blocking=True)
    finally:
        clear_pid()


if __name__ == '__main__':
    cli()

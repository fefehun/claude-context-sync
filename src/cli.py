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

import re
import sys
import click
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
        # default: the latest version (backups saved before an overwrite don't count)
        version_idx = next((i for i, v in enumerate(group["versions"]) if v.get("is_latest")), 0)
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
@click.option('--claude-dir', 'claude_dirs', multiple=True, metavar='DIR',
              help='Claude config dir(s) to use (repeatable). If given, ONLY these are used; '
                   'default: $CLAUDE_CONFIG_DIR, else ~/.claude')
def cli(claude_dirs):
    """Claude Context Sync - Transfer Claude Code sessions between devices"""
    if claude_dirs:
        import os as _os
        from .claude_dirs import ENV_DIRS
        _os.environ[ENV_DIRS] = _os.pathsep.join(claude_dirs)


@cli.command('claude-dirs')
def claude_dirs_cmd():
    """Show the Claude config dirs in use (dirs sharing the same projects/ are one group)."""
    from .claude_dirs import groups
    for i, g in enumerate(groups(), 1):
        exists = "" if g.projects_dir.is_dir() else "  (no projects/ yet)"
        click.echo(f"[{i}] {g.label}{exists}")
        click.echo(f"    projects: {g.key}")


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
        import time as _time
        _t0 = _time.monotonic()
        exporter = SessionExporter()
        sessions = exporter.list_sessions(project_path=project)
        from .exporter import _ScanCache
        _st = _ScanCache.get().stats
        click.echo(f"[stats] list: {len(sessions)} sessions, {_st['rescanned']} re-read fully, "
                   f"{_st['incremental']} read incrementally ({_st['bytes_read'] / 1048576:.1f} MB), "
                   f"{_time.monotonic() - _t0:.1f} s", err=True)

        if not sessions:
            click.echo("No sessions found")
            return

        sessions = sessions[:limit]

        # Sync state against the configured remote (local data only, no network)
        from .sync_core import get_backend, local_sync_status, load_state
        try:
            _backend = get_backend()
        except Exception:
            _backend = None
        _state = load_state()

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
            if session.get('_configGroup'):
                click.echo(f"  Config: {session['_configGroup']}")
            if session.get('_projectPath'):
                _pdir = Path(session['_projectPath'])
                try:
                    click.echo(f"  Size: {(_pdir / f'{session_id}.jsonl').stat().st_size}")
                except OSError:
                    pass
                _st = local_sync_status(_backend, session_id, _pdir, _state)
                click.echo(f"  Sync: {_st['state']} | {_st['filename']} | {_st['synced_at']}")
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


# --- Shared sync core (identical behaviour in git and server mode, since 0.8.0) ---

def _backend(repo: Optional[str]):
    """Server backend if configured (never a silent git fallback), else the git repo."""
    from .sync_core import get_backend
    try:
        return get_backend(repo)
    except ValueError as e:
        raise click.UsageError(str(e))


def _passphrase_prompt():
    return click.prompt("Encryption passphrase", hide_input=True)


def _push_single(session_id: str, resolved_repo: Optional[str], compress: bool, encrypt: bool,
                 auto: bool = False, verbose: bool = False, with_subagents: bool = False,
                 tag: Optional[str] = None, backend=None, versions=None) -> dict:
    """Push one session (used by --all / --all-projects). Raises on failure."""
    from .sync_core import push_session
    backend = backend or _backend(resolved_repo)
    if not auto:
        click.echo(f"  Exporting {session_id[:8]}...")
    return push_session(backend, session_id, compress=compress, encrypt=encrypt,
                        with_subagents=with_subagents, tag=tag, versions=versions, echo=click.echo)


def _push_all_projects(repo, compress: bool, encrypt: bool, verbose: bool,
                       only_project_dir: Optional[str], force_all: bool,
                       with_subagents: bool = False) -> None:
    """Push the (changed) sessions of all projects; continue on errors and print a summary."""
    from .sync_core import unchanged_since_sync
    from .server_client import ServerUnavailable
    backend = _backend(repo)
    from .claude_dirs import all_projects_dirs, groups
    if not any(g.projects_dir.is_dir() for g in groups()):
        click.echo("[ERROR] No Claude projects directory found in: "
                   + ", ".join(g.label for g in groups()), err=True)
        raise click.Abort()

    # Every configured config dir; dirs sharing one projects/ (symlinks) count once
    candidates = []
    for _group, project_dir in all_projects_dirs():
        if only_project_dir and project_dir.name != only_project_dir:
            continue
        for jsonl in project_dir.glob("*.jsonl"):
            if jsonl.is_file():
                candidates.append((project_dir, jsonl))
    if not candidates:
        click.echo("[ERROR] No sessions found" + (f" in project '{only_project_dir}'." if only_project_dir else "."), err=True)
        raise click.Abort()

    todo, unchanged = [], 0
    for project_dir, jsonl in candidates:
        if not force_all and unchanged_since_sync(backend, jsonl.stem, project_dir):
            unchanged += 1
            continue
        todo.append((project_dir, jsonl, jsonl.stat().st_size))
    todo.sort(key=lambda t: t[2])  # small sessions first

    click.echo(f"Pushing {len(todo)} session(s) to {backend.describe()}"
               + (f" ({unchanged} unchanged, skipped)" if unchanged else "") + "\n")
    try:
        versions = backend.list_versions() if todo else []
    except ServerUnavailable as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)

    ok, failed, diverged = 0, [], []
    for i, (project_dir, jsonl, size) in enumerate(todo, 1):
        sid = jsonl.stem
        click.echo(f"[{i}/{len(todo)}] {sid[:8]}  {project_dir.name}  ({size / 1048576:.1f} MB)")
        try:
            r = _push_single(sid, None, compress, encrypt, verbose=verbose, with_subagents=with_subagents,
                             backend=backend, versions=versions)
            ok += 1
            if r.get("diverged"):
                diverged.append(sid)
                click.echo(f"  [⑂] {sid[:8]} diverged: another device pushed a newer version meanwhile")
        except Exception as e:
            click.echo(f"  [ERROR] {sid[:8]}: {e}", err=True)
            failed.append(sid)

    click.echo(f"\n[SUMMARY] pushed: {ok}, unchanged: {unchanged}, failed: {len(failed)}"
               + (f", diverged: {len(diverged)}" if diverged else ""))
    if diverged:
        click.echo("  diverged (⑂): " + ", ".join(d[:8] for d in diverged))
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
@click.option('--only-if-synced', is_flag=True, default=False,
              help='Single session: skip it unless this machine pushed or pulled it before (used by watch --only-synced)')
@click.option('--tag', default=None, help='Single session: tag (and keep) the pushed version, e.g. --tag "working login"')
@click.option('--check-divergence', is_flag=True, default=False,
              help='Fail with exit code 4 (no push) if another device pushed a newer version meanwhile')
@click.option('--allow-diverged', is_flag=True, default=False,
              help='Push even if another device pushed a newer version meanwhile (creates a parallel version ⑂)')
def sync_push(session_id, session_opt, repo, output, compress, encrypt, auto, verbose, push_all,
              push_all_projects, only_project_dir, force_all, with_subagents, if_changed, only_if_synced, tag,
              check_divergence, allow_diverged):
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

    from .sync_core import DivergedError, unchanged_since_sync, push_session, find_local_session
    from .server_client import ServerUnavailable

    # --all: push every session in the current project directory
    if push_all:
        backend = _backend(repo)
        sessions = SessionExporter().list_sessions(project_path=str(Path.cwd()))
        if not sessions:
            click.echo("[ERROR] No sessions found for the current directory.", err=True)
            raise click.Abort()
        click.echo(f"Pushing all {len(sessions)} session(s) from {Path.cwd().name}:\n")
        ok = fail = 0
        for s_ in sessions:
            try:
                _push_single(s_['sessionId'], None, compress, encrypt, verbose=verbose,
                             with_subagents=with_subagents, backend=backend)
                ok += 1
            except Exception as e:
                click.echo(f"  [ERROR] {s_['sessionId'][:8]}: {e}", err=True)
                fail += 1
        click.echo(f"\n[OK] Pushed {ok} session(s)" + (f", {fail} failed" if fail else "") + ".")
        return

    if session_id is None and auto:
        _abort("--auto requires --session SESSION_ID")
        return

    if session_id is None:
        sessions = SessionExporter().list_sessions(project_path=str(Path.cwd()))
        if not sessions:
            click.echo("[ERROR] No sessions found for the current directory.", err=True)
            click.echo("  Run from inside a project folder, or pass a session ID explicitly.")
            raise click.Abort()
        click.echo(f"Sessions in current project ({Path.cwd().name}):\n")
        for i, s_ in enumerate(sessions):
            name = s_.get('sessionName') or " ".join(s_.get('firstPrompt', '').split())[:60]
            click.echo(f"  [{i + 1}] {s_['sessionId'][:8]}  {s_.get('modified', '')[:10]}  {name}")
        choice = click.prompt("\nChoose session number", type=int)
        if choice < 1 or choice > len(sessions):
            click.echo(f"[ERROR] Invalid choice: {choice}.", err=True)
            raise click.Abort()
        session_id = sessions[choice - 1]['sessionId']
        click.echo()

    try:
        backend = _backend(repo)
        local = find_local_session(session_id)
        if only_if_synced:
            from .sync_core import session_state
            if not session_state(backend, session_id):
                if auto:
                    logger.log_hook("sync-push", session_id, "SKIPPED (never synced from this machine)")
                else:
                    click.echo(f"[--] {session_id[:8]} was never pushed or pulled on this machine — skipped")
                return
        if if_changed and local and unchanged_since_sync(backend, session_id, local.parent):
            if auto:
                logger.log_hook("sync-push", session_id, "SKIPPED (unchanged)")
            else:
                click.echo(f"[--] {session_id[:8]} unchanged since its last sync — skipped")
            return
        if not auto:
            click.echo(f"Exporting session: {session_id}\n")
            click.echo(f"Pushing to {'server' if backend.mode == 'server' else 'Git repository'}: {backend.describe()}")
        interactive_check = not auto and sys.stdin.isatty() and not check_divergence and not allow_diverged
        try:
            r = push_session(backend, session_id, compress=compress, encrypt=encrypt,
                             passphrase_prompt=None if auto else _passphrase_prompt,
                             with_subagents=with_subagents, tag=tag,
                             check_divergence=check_divergence or interactive_check,
                             allow_diverged=allow_diverged, echo=click.echo)
        except DivergedError as e:
            if interactive_check and click.confirm(f"[⑂] {e}. Push anyway (parallel version)?", default=False):
                r = push_session(backend, session_id, compress=compress, encrypt=encrypt,
                                 passphrase_prompt=_passphrase_prompt, with_subagents=with_subagents,
                                 tag=tag, allow_diverged=True, echo=click.echo)
            else:
                click.echo(f"[⑂] DIVERGED: {e}", err=True)
                click.echo(f"    latest: {e.latest.get('filename')} [{e.latest.get('device') or '?'}]", err=True)
                sys.exit(4)

        if auto:
            logger.log_hook("sync-push", session_id, "OK")
            return
        where = "the server" if backend.mode == "server" else "Git"
        click.echo(f"[OK] Bundle pushed: {r['filename']}" + (f"  (tag: {tag})" if tag else ""))
        if r.get("parent"):
            click.echo(f"     based on: {r['parent']}")
        if r.get("diverged"):
            click.echo("[⑂] This version is a parallel branch (another device pushed meanwhile).")
        click.echo(f"\n[SUCCESS] Session synced to {where} successfully!")
        click.echo(f"\nOn another device, run:\n  claude-sync sync-pull {session_id[:8]}")
    except ServerUnavailable as e:
        _abort(str(e), e)
    except FileNotFoundError as e:
        if auto:
            logger.log_hook("sync-push", session_id or "", "ERROR", e)
            sys.exit(1)
        click.echo(f"[ERROR] {e}", err=True)
        click.echo("\nTip: Use 'claude-sync list' to see available sessions")
        raise click.Abort()
    except click.Abort:
        raise
    except SystemExit:
        raise
    except Exception as e:
        if auto:
            logger.log_hook("sync-push", session_id or "", "ERROR", e)
            sys.exit(1)
        click.echo(f"[ERROR] Error during sync-push: {e}", err=True)
        raise click.Abort()


@cli.command('sync-pull')
@click.argument('session_id_prefix', required=False, default=None)
@click.option('--repo', default=None, help='Git repository URL (SSH or HTTPS, or set default with: claude-sync repo <url>)')
@click.option('--force', is_flag=True, help='Overwrite the local session if it exists (a local backup is kept)')
@click.option('--project-path', default=None,
              help='Local project path on this device (default: current directory)')
@click.option('--latest', is_flag=True, default=False, help='Pull the most recently pushed version (any session)')
@click.option('--auto', is_flag=True, default=False, help='Non-interactive mode: no prompts, errors go to log file')
@click.option('--verbose', is_flag=True, default=False, help='Write detailed output to ~/.claude-context-sync/logs/app.log')
@click.option('--all', 'pull_all', is_flag=True, default=False,
              help='Pull the latest version of every session (sessions that exist locally are skipped unless --force / --as-copy)')
@click.option('--bundle-file', default=None, help='Exact version (bundle filename) to pull')
@click.option('--tag', 'tag_name', default=None, help='Pull the version with this tag')
@click.option('--no-overwrite', is_flag=True, default=False,
              help='(default since 0.8.0) Never overwrite: fail if the session exists locally')
@click.option('--as-copy', is_flag=True, default=False,
              help='Import under a NEW session id (local copy untouched); title gets the tag/device appended')
@click.option('--copy-label', default=None, help='With --as-copy: label for the title')
@click.option('--save-local-first', is_flag=True, default=False,
              help='If the session exists locally: push the local state as a tagged (kept) version first, then overwrite')
@click.option('--memory', 'memory_mode', type=click.Choice(['add', 'none']), default='add', show_default=True,
              help="Memory of the session's source device: add = copy it only if this folder has NO memory yet "
                   "(an existing memory is never touched), none = never bring memory")
@click.option('--target-dir', default=None,
              help='Claude config dir to import NEW sessions into when several are configured '
                   '(a session that already exists stays in its dir; default: the first configured dir)')
def sync_pull(session_id_prefix, repo, force, project_path, latest, auto, verbose, pull_all, bundle_file,
              tag_name, no_overwrite, as_copy, copy_label, save_local_first, memory_mode, target_dir):
    """Pull a session version and import it (same behaviour in git and server mode).

    Without SESSION_ID_PREFIX an interactive grouped picker is shown: choose
    [N] (latest version) or [Na] / [Nb] (specific version).

    Never overwrites a local session unless --force or --save-local-first;
    --as-copy imports the remote version next to it under a new session id.
    """
    if verbose:
        logger.set_verbose(True)
    from .sync_core import group_versions, select_version, pull_version, find_local_session, NotFound
    from .server_client import ServerUnavailable

    resolved = project_path or str(Path.cwd())

    def fail(msg, code=1):
        if auto:
            logger.log_hook("sync-pull", session_id_prefix or "", "ERROR", Exception(msg))
            sys.exit(code)
        click.echo(f"[ERROR] {msg}", err=True)
        sys.exit(code)

    try:
        backend = _backend(repo)
        if not auto:
            click.echo(f"Pulling from {'server' if backend.mode == 'server' else 'Git repository'}: {backend.describe()}")
            click.echo(f"Using project path: {resolved}\n")
        versions = backend.list_versions()
        if not versions:
            if auto:
                sys.exit(0)
            click.echo("[INFO] No sessions found on the remote. Nothing to pull.")
            return

        # --all: latest version of every session
        if pull_all:
            ok, skipped, failed = 0, [], 0
            for g in group_versions(versions):
                v = g["latest"]
                if v["filename"].endswith(".enc"):
                    click.echo(f"  [SKIP] {g['session_prefix']} — encrypted (pull it individually)", err=True)
                    continue
                if find_local_session(g["session_id"]) and not force and not as_copy:
                    skipped.append(g["session_prefix"])
                    continue
                try:
                    pull_version(backend, v, project_path=resolved, force=force, as_copy=as_copy,
                                 copy_label=copy_label, target_dir=target_dir, memory=memory_mode, echo=click.echo)
                    click.echo(f"  [OK] {g['session_prefix']}  {g['session_name']}")
                    ok += 1
                except Exception as e:
                    click.echo(f"  [ERROR] {g['session_prefix']}: {e}", err=True)
                    failed += 1
            click.echo(f"\n[OK] Pulled {ok} session(s)"
                       + (f", skipped {len(skipped)} existing locally (use --force or --as-copy)" if skipped else "")
                       + (f", {failed} failed" if failed else "") + ".")
            if skipped:
                click.echo("  skipped: " + ", ".join(skipped))
            return

        if latest:
            version = max((v for v in versions if not v.get("backup")) or versions,
                          key=lambda v: (v["modified"], v["filename"]))
        elif session_id_prefix or bundle_file or tag_name:
            version = select_version(versions, prefix=session_id_prefix, filename=bundle_file, tag=tag_name)
        else:
            if auto:
                fail("--auto requires a session id")
            groups = group_versions(versions)
            _print_groups(groups)
            raw = click.prompt("Choose session [number] or [number+letter] for a specific version (e.g. 1, 2a, 2b)")
            gi, vi = _parse_picker_choice(raw, groups)
            if gi is None:
                fail(f"Invalid choice: {raw!r}")
            version = groups[gi]["versions"][vi]
            click.echo()

        if not auto:
            label = f"  tag: {version['tag']}" if version.get("tag") else ""
            click.echo(f"[OK] Version: {version['filename']}  [{version.get('device') or '?'}]{label}\n")
        r = pull_version(backend, version, project_path=resolved, force=force, as_copy=as_copy,
                         copy_label=copy_label, save_local_first=save_local_first, target_dir=target_dir,
                         memory=memory_mode,
                         passphrase_prompt=None if auto else
                         (lambda: click.prompt("Bundle is encrypted. Enter passphrase", hide_input=True)),
                         echo=click.echo)
        if auto:
            logger.log_hook("sync-pull", version["session_id"], "OK")
        else:
            where = "the server" if backend.mode == "server" else "Git"
            click.echo(f"\n[SUCCESS] Session synced from {where} successfully!")
            if r["session_id"] != version["session_id"]:
                click.echo(f"   Imported as a copy: {r['session_id']}")
            click.echo("\nYou can now resume this session in Claude Code")
    except FileExistsError as e:
        fail(f"{e} (or use --as-copy / --save-local-first)", code=3)
    except NotFound as e:
        fail(f"{e}. Run 'claude-sync sync-list' to see available sessions.")
    except ServerUnavailable as e:
        fail(str(e))
    except click.Abort:
        raise
    except SystemExit:
        raise
    except Exception as e:
        fail(f"Error during sync-pull: {e}")


def _print_groups(groups: list) -> None:
    """Grouped session list — the same in git and server mode."""
    for i, g in enumerate(groups, 1):
        header = f"[{i}] {g['session_prefix']} — {g['project'] or '(no project)'}"
        if g.get("device"):
            header += f"  [{g['device']}]"
        if g.get("session_name"):
            header += f"  |  {g['session_name']}"
        if g.get("tagged"):
            header += f"  ·  {g['tagged']} tagged ({g['tagged_size'] / 1048576:.1f} MB)"
        click.echo(header)
        if g.get("project_path"):
            click.echo(f"    path: {g['project_path']}")
        for j, v in enumerate(g["versions"]):
            sub = chr(ord("a") + j) if j < 26 else "?"
            when = (v.get("modified") or "")[:16].replace("T", " ") or "(no date)"
            dev = f"  [{v['device']}]" if v.get("device") else ""
            tag = f"  📌 {v['tag']}" if v.get("tag") else ""
            div = "  ⑂" if v.get("diverged") else ""
            bak = "  (saved before overwrite)" if v.get("backup") else ""
            latest = "  <- latest" if v.get("is_latest") else ""
            click.echo(f"    [{sub}] {when}{dev}{tag}{div}{bak}  {v['filename']}{latest}")
            if v.get("parent"):
                click.echo(f"         based on {v['parent']}")
        click.echo()


@cli.command('sync-list')
@click.option('--repo', default=None, help='Git repository URL (SSH or HTTPS, or set default with: claude-sync repo <url>)')
def sync_list(repo):
    """List sessions on the server / in the Git repository, grouped with their versions."""
    from .sync_core import group_versions
    from .server_client import ServerUnavailable
    try:
        backend = _backend(repo)
        click.echo(f"Fetching session list from: {backend.describe()}\n")
        versions = backend.list_versions()
    except ServerUnavailable as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)
    except click.UsageError:
        raise
    except Exception as e:
        click.echo(f"[ERROR] Error: {e}", err=True)
        raise click.Abort()
    if not versions:
        click.echo("No sessions found")
        return
    groups = group_versions(versions)
    click.echo(f"Found {len(versions)} bundle(s) in {len(groups)} session(s):\n")
    _print_groups(groups)
    click.echo("To import a session:")
    click.echo("  claude-sync sync-pull <session-prefix>")
    click.echo("  claude-sync sync-pull  (interactive picker)")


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
    backend = _backend(repo)
    what = f"version {bundle_file}" if bundle_file else f"ALL versions of session {session_prefix[:8]}"
    if not yes and not click.confirm(f"Delete {what} from {backend.describe()}?", default=False):
        click.echo("Cancelled.")
        return
    try:
        count = backend.delete(session_prefix, bundle_file)
    except Exception as e:
        click.echo(f"[ERROR] Delete failed: {e}", err=True)
        sys.exit(1)
    if count:
        click.echo(f"[OK] Deleted {count} bundle(s) from {backend.describe()}")
    else:
        click.echo(f"[--] Nothing found for {session_prefix[:8]}", err=True)
        sys.exit(1)


@cli.command('sync-tag')
@click.argument('session_prefix')
@click.option('--bundle-file', default=None, help='Version to tag (default: the latest version of the session)')
@click.option('--tag', 'tag_text', default=None, help='Tag text; a tagged version is kept (never auto-deleted)')
@click.option('--untag', is_flag=True, default=False, help='Remove the tag (version returns to normal retention)')
@click.option('--repo', default=None, help='Git repository URL (git mode)')
def sync_tag(session_prefix, bundle_file, tag_text, untag, repo):
    """Tag (= keep) a version, or remove its tag. Works in git and server mode."""
    from .sync_core import select_version, NotFound
    if not untag and not (tag_text and tag_text.strip()):
        click.echo("[ERROR] Give --tag \"text\" or --untag", err=True)
        sys.exit(1)
    backend = _backend(repo)
    try:
        version = select_version(backend.list_versions(), prefix=session_prefix, filename=bundle_file)
        backend.set_tag(version, None if untag else tag_text.strip())
    except NotFound as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)
    except Exception as e:
        click.echo(f"[ERROR] Tagging failed: {e}", err=True)
        sys.exit(1)
    if untag:
        click.echo(f"[OK] Tag removed: {version['filename']}")
    else:
        click.echo(f"[OK] Tagged and kept: {version['filename']}  📌 {tag_text.strip()}  "
                   f"({version.get('size', 0) / 1048576:.1f} MB)")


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
@click.option('--force', is_flag=True, default=False, help='Overwrite the local session if it exists')
@click.option('--as-copy', is_flag=True, default=False, help='Import under a new session id (local copy untouched)')
def inbox_cmd(pull_share_id, project_path, force, as_copy):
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
            # Same policy as sync-pull: never overwrite a local session by default
            importer.import_session(str(tmp), force=force, project_path_override=resolved,
                                    no_overwrite=not force, as_copy=as_copy,
                                    copy_label=f"shared {pull_share_id}")
            click.echo(f"[OK] Session imported into: {resolved}")
        except FileExistsError as e:
            click.echo(f"[ERROR] {e} (or use --as-copy)", err=True)
            sys.exit(3)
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
@click.option('--force', is_flag=True, default=False, help='Remove existing hooks and reinstall the current version')
def hooks_install(force):
    """Install the automatic push hook in Claude Code (SessionEnd).

    The hook goes into the settings.json of EVERY configured Claude config dir
    (--claude-dir / $CLAUDE_CONFIG_DIR / ~/.claude). Sessions are pushed when a
    Claude conversation ends. There is no automatic pull (it could overwrite
    local sessions); an old SessionStart pull hook is removed.
    """
    from .claude_dirs import settings_files
    try:
        for path in settings_files():
            manager = HooksManager(path)
            results = manager.install(force=force)
            click.echo(f"{path}:")
            if results.get("SessionStart") == "removed":
                click.echo("  [OK] Removed the old automatic pull hook (SessionStart)")
            for event, status in results.items():
                if event == "SessionStart":
                    continue
                if status == "already_installed":
                    cmd = manager.get_installed_commands().get(event, "")
                    click.echo(f"  [--] {event} hook already installed: {cmd}")
                else:
                    click.echo(f"  [OK] {event} hook {status}")
        click.echo("\nFrom now on:")
        click.echo("  - When you close a Claude session: sync-push runs automatically")
        click.echo("  - Pulling is manual (extension or: claude-sync sync-pull)")
        click.echo("A backup of each settings file is saved as settings.json.bak.")
        click.echo("To update hooks: claude-sync hooks-install --force   To remove: claude-sync hooks-uninstall")
    except Exception as e:
        click.echo(f"[ERROR] Error installing hooks: {e}", err=True)
        raise click.Abort()


@cli.command('hooks-uninstall')
def hooks_uninstall():
    """Remove the automatic sync hooks from every configured Claude config dir (other hooks untouched)."""
    from .claude_dirs import settings_files
    try:
        for path in settings_files():
            results = HooksManager(path).uninstall()
            removed = [e for e, st in results.items() if st == "removed"]
            click.echo(f"{path}: " + (f"[OK] removed {', '.join(removed)}" if removed else "[--] no hooks found"))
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


@cli.command('memory-check')
@click.option('--repo', default=None, help='Git repository URL (or use configured default)')
@click.option('--project', default=None, help='Only this project (name as on the server)')
@click.option('--all-projects', is_flag=True, default=False,
              help='Also projects without a session this machine pushed or pulled')
def memory_check(repo, project, all_projects):
    """Compare this machine's Claude memory folders with its copy on the server / in Git (read only).

    Only projects with a session this machine pushed or pulled (unless --all-projects).
    Status: ok | needs upload | conflict | server has more (Pull Memory) | ambiguous.
    """
    from .memory_sync import check
    from .session_meta import get_device_name
    from .server_client import ServerUnavailable
    try:
        rows = check(_backend(repo), project=project, device=get_device_name(), only_synced=not all_projects)
    except ServerUnavailable as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)
    upload = 0
    for r in rows:
        if r["status"] in ("needs upload", "conflict"):
            upload += 1
        click.echo(f"Memory: {r['project']} | {r['status']} | ok {r['ok']} | up {r['up']} | down {r['down']} | "
                   f"conflict {r['conflict']} | {', '.join(r['dirs']) or '-'} | other devices: "
                   f"{', '.join(r.get('devices', [])) or '-'}")
    click.echo(f"\n{len(rows)} project(s), {upload} need an upload" + (" — run: claude-sync memory-sync" if upload else ""))


@cli.command('memory-sync')
@click.option('--repo', default=None, help='Git repository URL (or use configured default)')
@click.option('--project', default=None, help='Only this project (name as on the server)')
@click.option('--project-dir', default=None, help='Only this local Claude project folder')
@click.option('--down', is_flag=True, default=False,
              help='"Pull Memory": download files of this machine\'s server copy that are MISSING here (never overwrites)')
@click.option('--all-projects', is_flag=True, default=False,
              help='Also projects without a session this machine pushed or pulled')
@click.option('--dry-run', is_flag=True, default=False, help='Only show what would be done')
@click.option('--auto', is_flag=True, default=False, help='Non-interactive (used by watch): log instead of printing')
def memory_sync_cmd(repo, project, project_dir, down, all_projects, dry_run, auto):
    """Upload this machine's Claude memory folders (never downloads unless --down).

    Uploads what is new or changed here into this machine's own copy on the
    server. A file changed on both sides: the server keeps its version and
    stores this one as a conflict copy; nothing here changes. Only projects with
    a session this machine pushed or pulled (unless --all-projects).

    --down ("Pull Memory"): downloads only files that are missing here, e.g.
    after a reinstall; an existing local file is never overwritten.
    """
    from .memory_sync import sync
    from .session_meta import get_device_name
    from .server_client import ServerUnavailable
    echo = (lambda *_: None) if auto else click.echo
    try:
        r = sync(_backend(repo), project=project, dry_run=dry_run, device=get_device_name(), echo=echo,
                 project_dir=Path(project_dir) if project_dir else None, only_synced=not all_projects, down=down)
    except (ServerUnavailable, Exception) as e:
        if auto:
            logger.log_hook("memory-sync", project or project_dir or "", "ERROR", e)
            sys.exit(1)
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)
    if auto:
        logger.log_hook("memory-sync", project or project_dir or "all", "OK")
        return
    if down:
        click.echo(f"{'[DRY RUN] would download' if dry_run else '[OK] downloaded'} {r['down']} missing file(s) "
                   f"in {r['projects']} project(s)")
    else:
        click.echo(f"{'[DRY RUN] would upload' if dry_run else '[OK] uploaded'} {r['up']} file(s) "
                   f"in {r['projects']} project(s)")
        if r["server_newer"]:
            click.echo(f"[--] {len(r['server_newer'])} file(s) are only or newer on the server — not downloaded "
                       "(Pull Memory / memory-sync --down brings missing ones)")
    if r["conflicts"]:
        click.echo(f"[!!] {len(r['conflicts'])} conflict(s) — both versions kept on the server:")
        for c in r["conflicts"]:
            click.echo(f"     {c}")
    for sk in r["skipped"]:
        click.echo(f"[--] skipped {sk}")


@cli.command('watch')
@click.option('--daemon', is_flag=True, default=False, help='Run in background (saves PID to ~/.claude-context-sync/watch.pid)')
@click.option('--stop', is_flag=True, default=False, help='Stop the background daemon')
@click.option('--status', is_flag=True, default=False, help='Show watcher status')
@click.option('--repo', default=None, help='Git repository URL (or use configured default)')
@click.option('--idle-minutes', default=5.0, show_default=True,
              help='Push a session only after it has been idle this long')
@click.option('--min-interval-minutes', default=1440.0, show_default=True,
              help='Push the same session at most once per this many minutes (1440 = once a day)')
@click.option('--only-synced', is_flag=True, default=False,
              help='Push only sessions this machine pushed or pulled before (new sessions stay local until pushed by hand)')
@click.option('--sync-memory/--no-sync-memory', default=True, show_default=True,
              help="Upload a project's memory folder 1 min after it changes (upload only, conflict-aware)")
@click.option('--memory-all-projects', is_flag=True, default=False,
              help='Memory of all projects, not only ones with a session this machine pushed or pulled')
@click.option('--debounce', default=None, type=float, help='Deprecated: idle time in seconds (overrides --idle-minutes)')
@click.option('--with-subagents', is_flag=True, default=False, help='Include subagent transcripts in pushes')
def watch(daemon, stop, status, repo, idle_minutes, min_interval_minutes, debounce, with_subagents, only_synced,
          sync_memory, memory_all_projects):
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
        if only_synced:
            args += ["--only-synced"]
        if not sync_memory:
            args += ["--no-sync-memory"]
        if memory_all_projects:
            args += ["--memory-all-projects"]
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
               f"min interval {min_interval_minutes:g} min per session"
               f"{', only sessions synced before' if only_synced else ''})")
    click.echo(f"     Ctrl-C to stop")
    if repo_url:
        click.echo(f"     Repo: {repo_url}")
    click.echo()
    try:
        watcher = SessionWatcher(repo_url=repo_url, debounce_seconds=idle_seconds,
                                 min_interval_seconds=min_interval_minutes * 60,
                                 with_subagents=with_subagents, only_synced=only_synced,
                                 sync_memory=sync_memory, memory_all_projects=memory_all_projects)
        watcher.start(blocking=True)
    finally:
        clear_pid()


if __name__ == '__main__':
    cli()

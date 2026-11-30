"""
git_backup.py — Auto-commit bundles to a backup git repo.

When SYNC_GIT_BACKUP_REPO is set in environment, every new bundle upload
is committed and pushed to that repo automatically.
"""

import os
import threading
from pathlib import Path
from typing import Optional

BACKUP_REPO_URL = os.environ.get("SYNC_GIT_BACKUP_REPO", "")
BACKUP_REPO_DIR = Path(os.environ.get("SYNC_DATA_DIR", "/data")) / "git-backup"

BACKUP_BRANCH = "main"

_lock = threading.Lock()


def _get_repo():
    try:
        import git
    except ImportError:
        return None

    if not BACKUP_REPO_URL:
        return None

    if not (BACKUP_REPO_DIR / ".git").exists():
        BACKUP_REPO_DIR.mkdir(parents=True, exist_ok=True)
        repo = git.Repo.init(BACKUP_REPO_DIR, initial_branch=BACKUP_BRANCH)
        repo.create_remote("origin", BACKUP_REPO_URL)
        try:
            repo.remotes.origin.pull(BACKUP_BRANCH)
        except Exception:
            pass
        return repo

    return git.Repo(BACKUP_REPO_DIR)


def backup_bundle(bundle_path: Path, username: str):
    """Copy bundle to git backup repo and commit+push. Non-blocking."""
    if not BACKUP_REPO_URL:
        return
    threading.Thread(target=_do_backup, args=(bundle_path, username), daemon=True).start()


def _do_backup(bundle_path: Path, username: str):
    with _lock:
        try:
            import shutil
            repo = _get_repo()
            if repo is None:
                return

            # Mirror the same relative path inside the backup repo
            rel = bundle_path.relative_to(Path(os.environ.get("SYNC_DATA_DIR", "/data")) / "sessions")
            dest = BACKUP_REPO_DIR / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bundle_path, dest)
            to_add = [str(dest.relative_to(BACKUP_REPO_DIR))]

            # Also back up the optional metadata sidecar ({bundle}.meta.json)
            meta_src = bundle_path.with_name(bundle_path.name + ".meta.json")
            if meta_src.exists():
                meta_dest = dest.with_name(dest.name + ".meta.json")
                shutil.copy2(meta_src, meta_dest)
                to_add.append(str(meta_dest.relative_to(BACKUP_REPO_DIR)))

            repo.index.add(to_add)
            repo.index.commit(f"backup: {username}/{bundle_path.name}")

            # Integrate commits pushed meanwhile (fails harmlessly on an empty remote),
            # then push explicitly to the backup branch. A plain `push()` failed with
            # "no upstream branch", so backups were never pushed.
            try:
                repo.git.pull("--rebase", "origin", BACKUP_BRANCH)
            except Exception:
                pass
            repo.git.push("-u", "origin", f"HEAD:{BACKUP_BRANCH}")
        except Exception as e:
            # Never crash the main server for a backup failure
            print(f"[git-backup] WARNING: {e}")

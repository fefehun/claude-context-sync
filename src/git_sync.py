"""
GitSync - Synchronizes session bundles via a Git repository

Allows exporting sessions directly to a Git repo and importing them
from a Git repo on another device.

v0.5.0: Bundles are organized in per-project subfolders inside the repo.
        Local backups are saved to ~/.claude-sync-git/backups/ (never committed).
"""

import gzip
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


def sanitize_project_name(name: str) -> str:
    """
    Convert a project name into a safe folder name.

    Rules:
    - lowercase
    - spaces → hyphens
    - keep only a-z, 0-9, hyphen, underscore
    - strip leading/trailing hyphens/underscores
    - empty result → "sem-projeto"

    Examples:
        "My App"              → "my-app"
        "claude-session-sync" → "claude-session-sync"
        "Projeto! Final"      → "projeto-final"
        ""                    → "sem-projeto"
    """
    name = name.lower().strip()
    name = name.replace(" ", "-")
    name = re.sub(r"[^a-z0-9\-_]", "", name)
    name = name.strip("-_")
    return name or "sem-projeto"


def readable_folder_name(name: str) -> str:
    """
    Folder name for a project — the SAME rule in git and server mode (0.8.0):
    keep the readable name (case, spaces, accents) and only replace characters
    that are unsafe in a path component. Empty -> "no-project".
    """
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", (name or "").strip())
    name = name.strip(" .")
    return name[:200] or "no-project"


def _looks_encoded(project: str) -> bool:
    """Project names sent by clients < 0.6.2 were Claude's encoded paths."""
    return project.startswith("-") or bool(re.match(r"^[A-Za-z]--", project))


# Regex helpers used by multiple methods
_UUID_RE = re.compile(
    r'([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I
)
_TS_RE = re.compile(r'(\d{8}-\d{6}(?:-\d{3})?)')


def _is_bundle(name: str) -> bool:
    """Return True if the filename looks like a session bundle."""
    return (
        name.endswith(".bundle")
        or name.endswith(".bundle.gz")
        or name.endswith(".bundle.gz.enc")
    )


META_SUFFIX = ".meta.json"


def _read_meta(bundle_path: Path) -> Dict:
    """Return a bundle's metadata sidecar ({bundle}.meta.json), or {} if missing/invalid."""
    try:
        data = json.loads(bundle_path.with_name(bundle_path.name + META_SUFFIX).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class GitSync:
    """Manages bundle synchronization via a Git repository"""

    def __init__(self, repo_url: str, local_dir: Optional[str] = None):
        """
        Initialize GitSync.

        Args:
            repo_url: Git repository URL (SSH or HTTPS)
            local_dir: Local directory for the repo clone (default: ~/.claude-sync-git)
        """
        self.repo_url = repo_url
        self.local_dir = Path(local_dir) if local_dir else Path.home() / ".claude-sync-git"

    def _run(self, cmd: List[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
        """Run a git command."""
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=cwd or self.local_dir,
            check=True
        )

    def _push(self, attempts: int = 3) -> None:
        """git push; if rejected because another machine pushed meanwhile, rebase and retry."""
        for i in range(attempts):
            try:
                self._run(["git", "push"])
                return
            except subprocess.CalledProcessError as e:
                err = (e.stderr or "") + (e.stdout or "")
                retryable = any(k in err for k in ("rejected", "fetch first", "non-fast-forward", "failed to push"))
                if not retryable or i == attempts - 1:
                    raise
                self._run(["git", "pull", "--rebase"])

    def _has_remote_commits(self) -> bool:
        """Check whether the remote has any commits (i.e., the repo is not empty)."""
        try:
            result = self._run(["git", "ls-remote", "--heads", "origin"])
            return bool(result.stdout.strip())
        except subprocess.CalledProcessError:
            return False

    def _ensure_gitignore(self) -> None:
        """
        Ensure that backups/ is listed in .gitignore inside the sync repo.
        Creates .gitignore if it doesn't exist; appends the entry if missing.
        Commits and pushes the change so it propagates to other machines.
        """
        gitignore = self.local_dir / ".gitignore"
        entry = "backups/"

        if gitignore.exists():
            current_lines = gitignore.read_text(encoding="utf-8").splitlines()
            if entry in current_lines:
                return
            with open(gitignore, "a", encoding="utf-8") as f:
                f.write(f"\n{entry}\n")
        else:
            gitignore.write_text(f"{entry}\n", encoding="utf-8")

        try:
            self._run(["git", "add", ".gitignore"])
            self._run(["git", "commit", "-m", "chore: add backups/ to .gitignore"])
            self._run(["git", "push"])
        except subprocess.CalledProcessError:
            pass  # Nothing to commit, or push failed — not critical

    def ensure_repo(self):
        """
        Ensure the local repository exists and is up to date.
        Clones if it doesn't exist; pulls if it does and the remote has commits.
        Also ensures backups/ is in .gitignore.
        """
        git_dir = self.local_dir / ".git"

        if not git_dir.exists():
            self.local_dir.mkdir(parents=True, exist_ok=True)
            print(f"Cloning repository to {self.local_dir}...")
            self._run(["git", "clone", self.repo_url, str(self.local_dir)], cwd=Path.home())
        else:
            if self._has_remote_commits():
                print(f"Updating local repository at {self.local_dir}...")
                self._run(["git", "pull", "--rebase"])
            else:
                print(f"Repository ready at {self.local_dir} (empty remote, skipping pull)")

        self._ensure_gitignore()

    def push_bundle(
        self,
        bundle_path: str,
        session_id: str,
        label: str = "",
        project_name: str = "",
        metadata: Optional[Dict] = None
    ) -> str:
        """
        Copy a bundle to the repository (in a per-project subfolder) and commit + push.

        On the first push for a session, any old flat-root bundles with the same
        session_id are lazily migrated into the project subfolder in the same commit.

        Args:
            bundle_path: Local bundle file path
            session_id: Session UUID (used in the commit message)
            label: Optional descriptive text for the commit message
            project_name: Human-readable project name (will be sanitized into a folder name)
            metadata: Optional device / session name metadata, written next to the
                      bundle as {bundle}.meta.json (ignored by older clients)

        Returns:
            Absolute path to the bundle in the repository
        """
        src = Path(bundle_path)
        if not src.exists():
            raise FileNotFoundError(f"Bundle not found: {bundle_path}")

        self.ensure_repo()

        folder = readable_folder_name(project_name)
        # One folder per session (same rule as the server): a legacy encoded name
        # reuses the folder the session already lives in; a readable name wins and
        # the session's older versions are moved there.
        existing = {Path(b["path"]).parent.name for b in self._list_local()
                    if b["filename"].split("_", 1)[0] == session_id}
        existing.discard("")
        if existing and folder not in existing:
            if _looks_encoded(folder):
                folder = sorted(existing)[0]
            else:
                self._move_session_versions(session_id, folder)
        dest_dir = self.local_dir / folder
        dest_dir.mkdir(parents=True, exist_ok=True)

        dest = dest_dir / src.name
        shutil.copy2(src, dest)

        # Files to stage with plain git add (new/untracked files)
        files_to_add = [f"{folder}/{src.name}"]

        if metadata:
            meta_dest = dest_dir / (src.name + META_SUFFIX)
            meta_dest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            files_to_add.append(f"{folder}/{meta_dest.name}")

        # Lazy migration: move old flat-root bundles for this session into the project folder
        for old_file in list(self.local_dir.iterdir()):
            if not old_file.is_file():
                continue
            if not _is_bundle(old_file.name):
                continue
            if session_id[:8] not in old_file.name and session_id not in old_file.name:
                continue
            # Don't move the file we just copied
            if old_file.name == src.name and old_file.parent == dest_dir:
                continue

            new_loc = dest_dir / old_file.name
            rel_old = old_file.name
            rel_new = f"{folder}/{old_file.name}"
            try:
                # git mv handles the rename atomically in the index
                self._run(["git", "mv", rel_old, rel_new])
            except subprocess.CalledProcessError:
                # File not tracked by git yet — move manually and add
                shutil.move(str(old_file), new_loc)
                files_to_add.append(rel_new)

        commit_msg = f"sync: session {session_id[:8]}"
        if label:
            commit_msg += f" | {label}"

        # Device / session name go into the commit body, so the subject line
        # (parsed by older clients for labels) keeps its original format.
        commit_cmd = ["git", "commit", "-m", commit_msg]
        body = []
        if metadata and metadata.get("device"):
            body.append(f"Device: {metadata['device']}")
        if metadata and metadata.get("session_name"):
            body.append(f"Session: {metadata['session_name']}")
        if body:
            commit_cmd += ["-m", "\n".join(body)]

        self._run(["git", "add", "--"] + files_to_add)
        self._run(commit_cmd)
        self._push()

        return str(dest)

    def _list_local(self) -> List[Dict]:
        """list_bundles() without fetching first (repo already up to date)."""
        return self.list_bundles(fetch=False)

    def _move_session_versions(self, session_id: str, folder: str) -> None:
        """git mv all versions (+ sidecars) of a session into `folder`."""
        target = self.local_dir / folder
        target.mkdir(parents=True, exist_ok=True)
        for b in self._list_local():
            if b["filename"].split("_", 1)[0] != session_id or b["project_folder"] == folder:
                continue
            src_rel = b["relative"]
            names = [Path(src_rel)]
            sidecar = Path(b["path"]).with_name(b["filename"] + META_SUFFIX)
            if sidecar.exists():
                names.append(sidecar.relative_to(self.local_dir))
            for rel in names:
                dst = f"{folder}/{Path(rel).name}"
                try:
                    self._run(["git", "mv", str(rel).replace("\\", "/"), dst])
                except subprocess.CalledProcessError:
                    shutil.move(str(self.local_dir / rel), str(self.local_dir / dst))
                    self._run(["git", "add", "-A", "--", str(rel).replace("\\", "/"), dst])

    MEMORY_ROOT = "_memory"

    DEVICES_DIR = ".devices"

    @staticmethod
    def _safe_device(device: str) -> str:
        d = re.sub(r"[^A-Za-z0-9._-]+", "-", device or "unknown").strip("-.")[:100]
        return d or "unknown"

    def push_memory(self, project_name: str, files: Dict[str, str], bases: Optional[Dict[str, str]] = None,
                    device: str = "", namespace: Optional[str] = None) -> Dict[str, str]:
        """
        Upsert a project's Claude memory files under _memory/<project>/ and commit + push if changed.
        Same rules as the server (0.9.0): with `bases` a file changed meanwhile by another machine
        is written as a conflict copy instead of being overwritten (git history keeps old versions).
        Returns {name: created|updated|unchanged|conflict:<copy>}.
        """
        if not files:
            return {}
        self.ensure_repo()
        folder = readable_folder_name(project_name)
        root = self.local_dir / self.MEMORY_ROOT / folder
        if namespace:                                   # 0.10.0: this device's own memory
            root = root / self.DEVICES_DIR / self._safe_device(namespace)
        root.mkdir(parents=True, exist_ok=True)
        import hashlib
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dev = re.sub(r"[^A-Za-z0-9_-]+", "-", device or "unknown").strip("-")[:40] or "unknown"
        results = {}
        for name, content in files.items():
            if "/" in name or "\\" in name or name.startswith("."):
                continue
            dest = root / name
            current = dest.read_text(encoding="utf-8", errors="replace") if dest.is_file() else None
            if current == content:
                results[name] = "unchanged"
            elif current is None:
                dest.write_text(content, encoding="utf-8")
                results[name] = "created"
            elif bases is not None and str(bases.get(name, "")) != hashlib.sha256(current.encode("utf-8")).hexdigest():
                stem, dot, ext = name.rpartition(".")
                copy = f"{stem}.conflict-{dev}-{ts}.{ext}" if dot else f"{name}.conflict-{dev}-{ts}"
                (root / copy).write_text(content, encoding="utf-8")
                results[name] = f"conflict:{copy}"
            else:
                dest.write_text(content, encoding="utf-8")
                results[name] = "updated"
        rel = f"{self.MEMORY_ROOT}/{folder}"
        self._run(["git", "add", "--", rel])
        if self._run(["git", "status", "--porcelain", "--", rel]).stdout.strip():
            self._run(["git", "commit", "-m", f"memory: {project_name} ({len(files)} file(s))"])
            self._push()
        return results

    def list_memory(self) -> Dict[str, Dict[str, Dict[str, str]]]:
        """{project folder: {"": shared hashes, "<device>": hashes}} of all memory folders in the repo."""
        import hashlib

        def hashes(d: Path) -> Dict[str, str]:
            return {f.name: hashlib.sha256(f.read_text(encoding="utf-8", errors="replace").encode("utf-8")).hexdigest()
                    for f in sorted(d.iterdir()) if f.is_file() and not f.name.startswith(".")}
        root = self.local_dir / self.MEMORY_ROOT
        out = {}
        if root.is_dir():
            for d in sorted(root.iterdir()):
                if d.is_dir() and not d.name.startswith("."):
                    entry = {"": hashes(d)}
                    devs = d / self.DEVICES_DIR
                    if devs.is_dir():
                        for dev in sorted(devs.iterdir()):
                            if dev.is_dir() and not dev.name.startswith("."):
                                entry[dev.name] = hashes(dev)
                    out[d.name] = entry
        return out

    def get_memory(self, project_name: str, device: Optional[str] = None) -> Dict[str, str]:
        """Return {filename: content} of a project's memory stored in the repo (device: that machine's own)."""
        root = self.local_dir / self.MEMORY_ROOT / readable_folder_name(project_name)
        if not root.is_dir() and not device:
            root = self.local_dir / self.MEMORY_ROOT / sanitize_project_name(project_name)  # pre-0.8.0
        if device:
            root = root / self.DEVICES_DIR / self._safe_device(device)
        if not root.is_dir():
            return {}
        return {f.name: f.read_text(encoding="utf-8", errors="replace")
                for f in sorted(root.iterdir()) if f.is_file() and not f.name.startswith(".")}

    def set_tag(self, filename: str, tag: Optional[str], who: str = "") -> bool:
        """
        Tag (keep) a version, or remove its tag (tag=None), by editing its
        metadata sidecar in the repo, then commit + push. Returns False if not found.
        """
        self.ensure_repo()
        match = next((b for b in self.list_bundles(fetch=False) if b["filename"] == filename), None)
        if not match:
            return False
        sidecar = Path(match["path"]).with_name(filename + META_SUFFIX)
        meta = _read_meta(Path(match["path"])) or {"session_id": filename.split("_", 1)[0]}
        if tag:
            meta["tag"] = " ".join(tag.split())[:100]
            meta["tagged_at"] = datetime.now().isoformat(timespec="seconds")
            if who:
                meta["tagged_by"] = who
        else:
            for k in ("tag", "tagged_at", "tagged_by"):
                meta.pop(k, None)
        sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        rel = str(sidecar.relative_to(self.local_dir)).replace("\\", "/")
        self._run(["git", "add", "--", rel])
        if not self._run(["git", "status", "--porcelain", "--", rel]).stdout.strip():
            return True
        msg = f'tag: {filename[:8]} "{meta.get("tag")}"' if tag else f"untag: {filename[:8]}"
        self._run(["git", "commit", "-m", msg])
        self._push()
        return True

    def delete_bundles(self, session_id_prefix: str, filename: Optional[str] = None) -> int:
        """
        Delete all versions of a session from the repo (or only `filename`), with
        their metadata sidecars, then commit + push. Returns the number of bundles removed.
        """
        self.ensure_repo()
        targets = [b for b in self.list_bundles()
                   if b["filename"].startswith(session_id_prefix)
                   and (filename is None or b["filename"] == filename)]
        if not targets:
            return 0
        paths = []
        for b in targets:
            paths.append(b["relative"])
            sidecar = Path(b["path"]).with_name(b["filename"] + META_SUFFIX)
            if sidecar.exists():
                paths.append(str(sidecar.relative_to(self.local_dir)).replace("\\", "/"))
        self._run(["git", "rm", "-q", "--"] + paths)
        what = filename or f"all versions of {session_id_prefix[:8]}"
        self._run(["git", "commit", "-m", f"delete: session {session_id_prefix[:8]} | {what}"])
        self._push()
        return len(targets)

    def pull_bundle(self, session_id_prefix: str) -> Optional[str]:
        """
        Pull the repository and find a bundle by session ID prefix.

        Searches project subfolders first, then the flat root for backward
        compatibility with bundles pushed before v0.5.0.

        Args:
            session_id_prefix: Session UUID prefix (minimum 8 chars)

        Returns:
            Absolute path to the found bundle, or None if not found
        """
        # The LATEST version of the session (same as server mode); it used to
        # return the first match found on disk, which could be an old version.
        matches = [b for b in self.list_bundles() if b["filename"].startswith(session_id_prefix)]
        if not matches:
            return None
        return max(matches, key=lambda b: (b["timestamp"], b["filename"]))["path"]

    def pull_bundle_by_filename(self, filename: str) -> Optional[str]:
        """Find a bundle by its exact filename (searches project subfolders then root)."""
        self.ensure_repo()

        for subdir in self.local_dir.iterdir():
            if not subdir.is_dir():
                continue
            if subdir.name.startswith(".") or subdir.name == "backups":
                continue
            candidate = subdir / filename
            if candidate.is_file():
                return str(candidate)

        # Backward compat: flat root
        candidate = self.local_dir / filename
        if candidate.is_file():
            return str(candidate)

        return None

    def list_bundles(self, fetch: bool = True) -> List[Dict]:
        """
        List all bundles available in the repository.

        Returns a list of dicts (one per bundle file) with fields:
            path            - absolute path to the file
            relative        - path relative to local_dir
            filename        - basename only
            project_folder  - subfolder name, "" if in the flat root
            session_id_prefix - first 8 hex chars of the UUID in the filename
            timestamp       - "YYYYMMDD-HHMMSS" or "" if not present
            device          - device the bundle was pushed from ("" if unknown)
            session_name    - readable session name ("" if unknown)

        Sorted by (project_folder, session_id_prefix, timestamp).
        """
        if fetch:
            self.ensure_repo()

        bundles = []

        def _make_entry(f: Path, project_folder: str) -> None:
            if not _is_bundle(f.name):
                return
            uuid_match = _UUID_RE.search(f.name)
            ts_match = _TS_RE.search(f.name)
            meta = _read_meta(f)
            bundles.append({
                "path": str(f),
                "relative": str(f.relative_to(self.local_dir)).replace("\\", "/"),
                "filename": f.name,
                "project_folder": project_folder,
                "session_id_prefix": uuid_match.group(1)[:8] if uuid_match else f.name[:8],
                "timestamp": ts_match.group(1) if ts_match else "",
                # Optional metadata ("" for bundles pushed by older clients)
                "device": meta.get("device", ""),
                "session_name": meta.get("session_name", ""),
            })

        # Flat root (backward compat)
        for f in self.local_dir.iterdir():
            if f.is_file():
                _make_entry(f, "")

        # Project subfolders
        for subdir in self.local_dir.iterdir():
            if not subdir.is_dir():
                continue
            if subdir.name.startswith(".") or subdir.name == "backups":
                continue
            for f in subdir.iterdir():
                if f.is_file():
                    _make_entry(f, subdir.name)

        return sorted(bundles, key=lambda b: (b["project_folder"], b["session_id_prefix"], b["timestamp"]))

    def get_latest_bundle(self) -> Optional[str]:
        """
        Return the path to the most recently pushed bundle, based on Git commit order.

        Used by sync-pull --latest (SessionStart hook): pulls only the newest bundle
        so the user gets the latest session from another machine without interaction.

        Returns:
            Absolute path to the most recent bundle file, or None if the repo is empty.
        """
        self.ensure_repo()

        try:
            result = self._run([
                "git", "log",
                "--pretty=format:",
                "--name-only",
                "--diff-filter=A"
            ])
            for line in result.stdout.splitlines():
                name = line.strip()
                if not name:
                    continue
                if _is_bundle(name):
                    # name may be "project-folder/filename.bundle.gz" — Path handles it
                    candidate = self.local_dir / name
                    if candidate.exists():
                        return str(candidate)
        except subprocess.CalledProcessError:
            pass

        return None

    def get_bundle_labels(self) -> dict:
        """
        Read the Git log and return a dict mapping relative_path -> commit message.

        Keys are the relative paths returned by git log (e.g.
        "claude-session-sync/097f3474_....bundle.gz"), matching the "relative"
        field from list_bundles().

        Returns:
            Dict of {relative_path: commit_message}
        """
        self.ensure_repo()

        labels = {}
        try:
            result = self._run([
                "git", "log",
                "--pretty=format:COMMIT:%s",
                "--name-only",
                "--diff-filter=A"
            ])
            current_msg = ""
            for line in result.stdout.splitlines():
                if line.startswith("COMMIT:"):
                    current_msg = line[7:]
                elif line.strip():
                    relative = line.strip().replace("\\", "/")
                    filename = relative.split("/")[-1]
                    if _is_bundle(filename):
                        labels[relative] = current_msg
                        # Also index by bare filename for backward compat
                        labels[filename] = current_msg
        except subprocess.CalledProcessError:
            pass

        return labels

    def save_local_backup(
        self,
        bundle_path: str,
        session_id_prefix: str,
        project_name: str = ""
    ) -> str:
        """
        Save a local backup of the bundle to ~/.claude-sync-git/backups/{project}/.

        Backups are never committed to git (backups/ is in .gitignore).
        Always saves as .gz (compresses plain .bundle files on the fly).

        Args:
            bundle_path: Absolute path to the bundle file (decrypted)
            session_id_prefix: First 8 chars of the session UUID (used in filename)
            project_name: Human-readable project name (will be sanitized)

        Returns:
            Absolute path to the saved backup, or "" if saving was not possible
        """
        src = Path(bundle_path)
        if not src.exists():
            return ""

        # Skip encrypted files — backup only decrypted content
        if src.name.endswith(".enc"):
            return ""

        folder = sanitize_project_name(project_name) if project_name else "sem-projeto"
        backup_dir = self.local_dir / "backups" / folder
        backup_dir.mkdir(parents=True, exist_ok=True)

        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_name = f"{session_id_prefix}_{ts}.bundle.gz"
        backup_path = backup_dir / backup_name

        try:
            if src.name.endswith(".bundle.gz"):
                shutil.copy2(src, backup_path)
            else:
                # Plain .bundle → compress
                with open(src, "rb") as f_in:
                    with gzip.open(backup_path, "wb") as f_out:
                        shutil.copyfileobj(f_in, f_out)
        except Exception:
            return ""

        try:
            from .sync_core import prune_local_backups
            prune_local_backups(backup_dir, session_id_prefix)
        except Exception:
            pass
        return str(backup_path)

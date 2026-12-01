"""
Exporter - Exports Claude Code sessions to a portable bundle file

Responsibilities:
1. Locate sessions in the .claude directory structure
2. Read JSONL messages
3. Normalize paths using PathTransformer
4. Export file-history and todos for the session
5. Generate a JSON bundle with SHA256 checksum (with optional gzip compression)
"""

import gzip
import json
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False

from .path_transformer import PathTransformer


class SessionExporter:
    """Exports Claude Code sessions to portable bundles"""

    def __init__(self, transformer: Optional[PathTransformer] = None, claude_dir: Optional[Path] = None):
        """
        Initialize the exporter.

        Args:
            transformer: PathTransformer for path normalization
            claude_dir: a specific Claude config dir; by default all configured
                dirs are searched (CLAUDE_CONFIG_DIR / --claude-dir, see claude_dirs)
        """
        from .claude_dirs import groups
        self.transformer = transformer or PathTransformer()
        self._fixed_dir = Path(claude_dir) if claude_dir else None
        self.claude_dir = self._fixed_dir or groups()[0].primary

    def find_project_by_session(self, session_id: str) -> Optional[Path]:
        """
        Find the project directory that contains the given session.

        Args:
            session_id: Session UUID

        Returns:
            Path to the project directory, or None if not found
        """
        if self._fixed_dir is None:
            # Search every configured config dir; remember where it lives so
            # file-history / todos are read from the same dir
            from .claude_dirs import find_session
            group, path = find_session(session_id)
            if group is None:
                return None
            self.claude_dir = group.primary
            return path.parent

        projects_dir = self.claude_dir / "projects"
        if not projects_dir.exists():
            return None
        for project_dir in projects_dir.iterdir():
            if project_dir.is_dir() and (project_dir / f"{session_id}.jsonl").exists():
                return project_dir
        return None

    def read_sessions_index(self, project_dir: Path) -> Dict:
        """Read the sessions-index.json file for a project directory."""
        index_file = project_dir / "sessions-index.json"

        if not index_file.exists():
            return {"version": 1, "entries": []}

        with open(index_file, 'r', encoding='utf-8') as f:
            return json.load(f)

    def find_session_metadata(self, index: Dict, session_id: str) -> Optional[Dict]:
        """Find session metadata in the sessions index."""
        for entry in index.get("entries", []):
            if entry.get("sessionId") == session_id:
                return entry
        return None

    def read_jsonl(self, file_path: Path, show_progress: bool = False) -> List[Dict]:
        """
        Read a JSONL (newline-delimited JSON) file.

        Args:
            file_path: Path to the .jsonl file
            show_progress: Show a progress bar

        Returns:
            List of parsed message dicts
        """
        messages = []
        # Stream line by line: session files can be hundreds of MB, and holding
        # the whole text plus its split lines would double the memory peak.
        with open(file_path, 'r', encoding='utf-8') as fh:
            if show_progress and TQDM_AVAILABLE:
                iterator = tqdm(fh, desc="Reading messages", unit="msg")
            else:
                iterator = fh

            for line in iterator:
                line = line.strip()
                if line:
                    try:
                        messages.append(json.loads(line))
                    except json.JSONDecodeError as e:
                        print(f"Warning: Failed to parse line: {e}")

        return messages

    def normalize_paths_in_messages(self, messages: List[Dict], show_progress: bool = False) -> List[Dict]:
        """
        Normalize all paths in session messages to template variables.

        Args:
            messages: List of session messages
            show_progress: Show a progress bar

        Returns:
            Messages with normalized paths
        """
        if show_progress and TQDM_AVAILABLE:
            iterator = tqdm(messages, desc="Normalizing paths", unit="msg")
        else:
            iterator = messages

        for msg in iterator:
            if 'cwd' in msg and msg['cwd']:
                try:
                    msg['cwd'] = self.transformer.normalize(msg['cwd'])
                except Exception as e:
                    print(f"Warning: Failed to normalize cwd '{msg['cwd']}': {e}")

            if 'projectPath' in msg and msg['projectPath']:
                try:
                    msg['projectPath'] = self.transformer.normalize(msg['projectPath'])
                except Exception:
                    pass

        return messages

    def normalize_metadata(self, metadata: Dict) -> Dict:
        """Normalize paths in session metadata to template variables."""
        if 'projectPath' in metadata and metadata['projectPath']:
            try:
                metadata['projectPath'] = self.transformer.normalize(metadata['projectPath'])
            except Exception:
                pass

        if 'fullPath' in metadata and metadata['fullPath']:
            try:
                metadata['fullPath'] = self.transformer.normalize(metadata['fullPath'])
            except Exception:
                pass

        return metadata

    def export_file_history(self, session_id: str) -> Dict[str, str]:
        """
        Export all file-history entries for the session.

        Args:
            session_id: Session UUID

        Returns:
            Dict of {filename: content}, or {} if no file-history exists
        """
        fh_dir = self.claude_dir / "file-history" / session_id
        if not fh_dir.exists():
            return {}

        files = {}
        for f in fh_dir.iterdir():
            if f.is_file():
                try:
                    files[f.name] = f.read_text(encoding='utf-8', errors='replace')
                except Exception as e:
                    print(f"Warning: Failed to read file-history entry '{f.name}': {e}")

        return files

    def export_todos(self, session_id: str) -> List:
        """
        Export the todo list for the session.

        Args:
            session_id: Session UUID

        Returns:
            List of todo items, or [] if none exist
        """
        todos_file = self.claude_dir / "todos" / f"{session_id}-agent-{session_id}.json"
        if not todos_file.exists():
            return []

        try:
            with open(todos_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Failed to read todos: {e}")
            return []

    def export_subagents(self, project_dir: Path, session_id: str) -> Dict[str, str]:
        """Return {filename: text} of the session's subagent transcripts ({} if none)."""
        sub_dir = Path(project_dir) / session_id / "subagents"
        if not sub_dir.is_dir():
            return {}
        return {f.name: f.read_text(encoding="utf-8", errors="replace")
                for f in sorted(sub_dir.iterdir()) if f.is_file()}

    def calculate_checksum(self, data: Dict) -> str:
        """
        Calculate a SHA256 checksum for the session data.

        Args:
            data: Session data dict

        Returns:
            SHA256 hash as a hex string
        """
        # Hash the JSON incrementally: identical bytes to
        # json.dumps(data, sort_keys=True, ensure_ascii=False), without building
        # one huge string (big sessions would need several hundred MB extra).
        h = hashlib.sha256()
        encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=False)
        for chunk in encoder.iterencode(data):
            h.update(chunk.encode('utf-8'))
        return h.hexdigest()

    def export_session(self, session_id: str, output_path: str, compress: bool = False,
                       include_subagents: bool = False) -> bool:
        """
        Export a session to a bundle file.

        Args:
            session_id: UUID of the session to export
            output_path: Output bundle file path
            compress: If True, compress the bundle with gzip (.gz)
            include_subagents: Also include the subagent transcripts
                (<project>/<session>/subagents/*); optional, can be large

        Returns:
            True if the export succeeded

        Raises:
            FileNotFoundError: If the session is not found
            ValueError: If the session data is corrupted
        """
        # 1. Locate session
        project_dir = self.find_project_by_session(session_id)

        if project_dir is None:
            raise FileNotFoundError(f"Session '{session_id}' not found in Claude projects")

        print(f"Found session in: {project_dir}")

        # 2. Read metadata
        index = self.read_sessions_index(project_dir)
        session_meta = self.find_session_metadata(index, session_id)

        if session_meta is None:
            session_meta = {
                "sessionId": session_id,
                "projectPath": str(project_dir)
            }

        # 3. Read JSONL messages
        session_file = project_dir / f"{session_id}.jsonl"
        show_progress = True
        messages = self.read_jsonl(session_file, show_progress=show_progress)

        print(f"Read {len(messages)} messages from session")

        # 4. Normalize paths
        messages = self.normalize_paths_in_messages(messages, show_progress=show_progress)
        session_meta = self.normalize_metadata(session_meta)

        # 5. Export file-history and todos
        print("Exporting file-history and todos...")
        file_history = self.export_file_history(session_id)
        todos = self.export_todos(session_id)

        # 6. Build bundle
        bundle = {
            "version": "1.1.0",
            "exportedAt": datetime.now().isoformat(),
            "sourceDevice": self.transformer.current_device,
            "session": {
                "sessionId": session_id,
                "messages": messages,
                "metadata": session_meta,
                "fileHistory": file_history,
                "todos": todos,
            }
        }
        if include_subagents:
            subagents = self.export_subagents(project_dir, session_id)
            if subagents:
                # Optional field: older importers ignore it (checksum covers it)
                bundle["session"]["subagents"] = subagents
                print(f"Including {len(subagents)} subagent file(s)")

        # 7. Calculate checksum
        bundle['checksum'] = self.calculate_checksum(bundle['session'])

        # 8. Save bundle (with or without compression)
        output = Path(output_path)
        if compress and output.suffix != '.gz':
            output = Path(str(output) + '.gz')

        output.parent.mkdir(parents=True, exist_ok=True)

        if compress:
            with gzip.open(output, 'wt', encoding='utf-8') as f:
                json.dump(bundle, f, indent=2, ensure_ascii=False)
        else:
            with open(output, 'w', encoding='utf-8') as f:
                json.dump(bundle, f, indent=2, ensure_ascii=False)

        suffix = " (compressed)" if compress else ""
        print(f"[OK] Exported {len(messages)} messages to {output}{suffix}")
        print(f"   Checksum: {bundle['checksum']}")
        if file_history:
            print(f"   File-history: {len(file_history)} entries")
        if todos:
            print(f"   Todos: {len(todos)} items")

        return True

    def _decode_project_name(self, encoded_dir_name: str) -> str:
        """
        Extract a human-readable project name from a Claude-encoded directory name.

        Claude Code encodes the full absolute path, replacing each path separator
        and the drive colon with '-'. Example:
          C:/Users/fsf/Documents/projetos/claude-session-sync
          → c--Users-fsf-Documents-projetos-claude-session-sync

        We strip well-known OS breadcrumbs (users/{name}/documents/projetos/…)
        and return the remainder, which corresponds to the project path relative
        to the user's projects root.

        Returns the project path as a string (hyphens where path separators were).
        Falls back to the raw encoded name if no pattern matches.
        """
        import re as _re
        lower = encoded_dir_name.lower()

        patterns = [
            # Windows: drive--users/{name}/documents/projetos|projects|…/{project}
            r'^[a-z]--users-[^-]+-documents-(?:projetos|projects|dev|workspace|repos|code|src)-(.+)$',
            # Windows: drive--users/{name}/documents/{project}
            r'^[a-z]--users-[^-]+-documents-(.+)$',
            # Windows: drive--users/{name}/{project}
            r'^[a-z]--users-[^-]+-(.+)$',
            # Linux/Mac: home/{name}/projetos|projects|…/{project}
            r'^home-[^-]+-(?:projetos|projects|dev|workspace|repos|code|src)-(.+)$',
            # Linux/Mac: home/{name}/{project}
            r'^home-[^-]+-(.+)$',
            # Strip drive prefix only
            r'^[a-z]--(.+)$',
        ]

        for pat in patterns:
            m = _re.match(pat, lower)
            if m:
                start = len(encoded_dir_name) - len(m.group(1))
                return encoded_dir_name[start:]

        return encoded_dir_name

    def _scan_jsonl_sessions(self, project_dir: Path) -> List[Dict]:
        """
        Scan a project directory for .jsonl files and build minimal session entries
        for any session not already present in the sessions-index.json.

        Returns a list of dicts with at minimum {sessionId, _projectDir}.
        """
        index = self.read_sessions_index(project_dir)
        indexed_ids = {e.get("sessionId") for e in index.get("entries", [])}
        cache = _ScanCache.get()

        extra = []
        for f in project_dir.iterdir():
            if not f.is_file() or f.suffix != ".jsonl":
                continue
            session_id = f.stem
            if session_id in indexed_ids:
                continue  # already covered by the index

            cached = cache.lookup(f)
            if cached is not None:
                cached = dict(cached)
                cached["_projectDir"] = project_dir.name
                extra.append(cached)
                continue

            # Build a minimal entry by peeking at the first human turn
            entry: Dict = {
                "sessionId": session_id,
                "_projectDir": project_dir.name,
                "_fromScan": True,
            }
            try:
                stat = f.stat()
                entry["modified"] = datetime.fromtimestamp(stat.st_mtime).isoformat()
                entry["created"] = datetime.fromtimestamp(stat.st_ctime).isoformat()
            except Exception:
                pass

            # Read first prompt, message count and a readable session name in one
            # streaming pass (session files can be hundreds of MB, so avoid
            # loading them whole or json-parsing every line).
            try:
                from .session_meta import SessionNameScanner
                scanner = SessionNameScanner()
                count = 0
                first_prompt = ""
                cwd = ""
                with open(f, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        count += 1
                        if not cwd and '"cwd"' in line:
                            try:
                                value = json.loads(line).get("cwd")
                                if isinstance(value, str) and value.strip():
                                    cwd = value.strip()
                            except Exception:
                                pass
                        if not scanner.wants(line):
                            continue
                        try:
                            msg = json.loads(line)
                        except Exception:
                            continue
                        scanner.feed(msg)
                        if msg.get("type") == "user" and not first_prompt:
                            content = msg.get("message", {}).get("content", "")
                            if isinstance(content, str):
                                first_prompt = content[:200]
                            elif isinstance(content, list):
                                for block in content:
                                    if isinstance(block, dict) and block.get("type") == "text":
                                        first_prompt = block.get("text", "")[:200]
                                        break
                entry["messageCount"] = count
                if first_prompt:
                    entry["firstPrompt"] = first_prompt
                name = scanner.name()
                if name:
                    entry["sessionName"] = name
                if cwd:
                    # Readable project name = last folder of the session's working dir
                    entry["projectName"] = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
            except Exception:
                pass

            cache.store(f, entry)
            extra.append(entry)

        cache.save()
        return extra

    def list_sessions(self, project_path: Optional[str] = None) -> List[Dict]:
        """
        List all available sessions.

        Combines entries from sessions-index.json with a direct scan of .jsonl
        files so sessions that were never indexed are also discoverable.

        Args:
            project_path: Filter by project path (optional, lists all if None)

        Returns:
            List of dicts with session information
        """
        from .claude_dirs import groups, ConfigGroup
        sessions = []
        cfg_groups = [ConfigGroup([self._fixed_dir])] if self._fixed_dir else groups()
        for group in cfg_groups:
            projects_dir = group.projects_dir
            if not projects_dir.exists():
                continue
            if project_path:
                dirs = [projects_dir / self._encode_path(project_path)]
            else:
                dirs = [p for p in sorted(projects_dir.iterdir()) if p.is_dir()]
            for project_dir in dirs:
                if not project_dir.exists():
                    continue
                index = self.read_sessions_index(project_dir)
                found = []
                for entry in index.get("entries", []):
                    entry['_projectDir'] = str(project_dir.name)
                    found.append(entry)
                # Also pick up sessions not in the index
                found.extend(self._scan_jsonl_sessions(project_dir))
                for entry in found:
                    entry['_configGroup'] = group.label
                sessions.extend(found)
        return sessions

    def _encode_path(self, path: str) -> str:
        """
        Encode a project path to a directory name (Claude Code's format).

        Args:
            path: Project path

        Returns:
            Encoded name (e.g. c--users-alice-documents-projects-my-app)
        """
        encoded = path.replace("\\", "-").replace("/", "-").replace(":", "-")
        if encoded and encoded[0].isupper():
            encoded = encoded[0].lower() + encoded[1:]
        return encoded


class _ScanCache:
    """
    Per-file cache of the expensive scan results (name, message count, first
    prompt, project name), keyed by path + size + mtime, so a listing only
    re-reads session files that changed. Stored in
    ~/.claude-context-sync/cache/session-scan.json.
    """

    _instance = None
    VERSION = 1

    def __init__(self):
        self.path = Path.home() / ".claude-context-sync" / "cache" / "session-scan.json"
        self.data: Dict = {}
        self.dirty = False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if raw.get("version") == self.VERSION:
                self.data = raw.get("files", {})
        except Exception:
            self.data = {}

    @classmethod
    def get(cls) -> "_ScanCache":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @staticmethod
    def _key(f: Path) -> str:
        import os
        return os.path.realpath(str(f))

    def lookup(self, f: Path) -> Optional[Dict]:
        try:
            st = f.stat()
        except OSError:
            return None
        hit = self.data.get(self._key(f))
        if hit and hit.get("size") == st.st_size and hit.get("mtime") == st.st_mtime:
            return hit.get("entry")
        return None

    def store(self, f: Path, entry: Dict) -> None:
        try:
            st = f.stat()
        except OSError:
            return
        keep = {k: v for k, v in entry.items() if not k.startswith("_") or k == "_fromScan"}
        self.data[self._key(f)] = {"size": st.st_size, "mtime": st.st_mtime, "entry": keep}
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        try:
            import os
            # forget files that no longer exist
            self.data = {k: v for k, v in self.data.items() if os.path.exists(k)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": self.VERSION, "files": self.data}), encoding="utf-8")
            tmp.replace(self.path)
            self.dirty = False
        except Exception:
            pass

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

    def iter_jsonl(self, file_path: Path, show_progress: bool = False):
        """Yield the parsed messages of a JSONL file one by one (same rules as read_jsonl)."""
        with open(file_path, 'r', encoding='utf-8') as fh:
            iterator = tqdm(fh, desc="Reading messages", unit="msg") if (show_progress and TQDM_AVAILABLE) else fh
            for line in iterator:
                line = line.strip()
                if line:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError as e:
                        print(f"Warning: Failed to parse line: {e}")

    def _normalize_message(self, msg: Dict) -> Dict:
        """Same per-message rules as normalize_paths_in_messages."""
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
        return msg

    def _write_bundle_stream(self, f, *, session_id: str, session_file: Path, metadata: Dict,
                             file_history: Dict, todos: List, subagents: Optional[Dict],
                             exported_at: str, source_device: str):
        """
        Write the bundle to text stream `f`, streaming the messages.

        Produces exactly the text of
            json.dump({"version", "exportedAt", "sourceDevice",
                       "session": {"sessionId", "messages", "metadata", "fileHistory",
                                   "todos"[, "subagents"]},
                       "checksum"}, f, indent=2, ensure_ascii=False)
        (with indent the default separators are ',' and ': '; a value nested at
        depth d is json.dumps(value, indent=2) with every newline followed by
        2*d extra spaces). The checksum is sha256 of
        json.dumps(session, sort_keys=True, ensure_ascii=False) — keys in sorted
        order: fileHistory, messages, metadata, sessionId[, subagents], todos —
        fed incrementally. Returns (message count, checksum).
        """
        def dump(value) -> str:
            return json.dumps(value, ensure_ascii=False)

        def nested(value, depth: int) -> str:
            return json.dumps(value, indent=2, ensure_ascii=False).replace("\n", "\n" + "  " * depth)

        sorted_enc = json.JSONEncoder(sort_keys=True, ensure_ascii=False)
        h = hashlib.sha256()

        def hash_text(text: str) -> None:
            h.update(text.encode('utf-8'))

        def hash_value(value) -> None:
            for chunk in sorted_enc.iterencode(value):
                hash_text(chunk)

        hash_text('{"fileHistory": ')
        hash_value(file_history)
        hash_text(', "messages": [')

        f.write('{\n  "version": ' + dump("1.1.0") +
                ',\n  "exportedAt": ' + dump(exported_at) +
                ',\n  "sourceDevice": ' + dump(source_device) +
                ',\n  "session": {\n    "sessionId": ' + dump(session_id) +
                ',\n    "messages": ')
        count = 0
        for msg in self.iter_jsonl(session_file, show_progress=True):
            msg = self._normalize_message(msg)
            if count == 0:
                f.write('[\n      ')
            else:
                f.write(',\n      ')
                hash_text(', ')
            f.write(nested(msg, 3))
            hash_value(msg)
            count += 1
        f.write('[]' if count == 0 else '\n    ]')
        hash_text(']')

        f.write(',\n    "metadata": ' + nested(metadata, 2))
        f.write(',\n    "fileHistory": ' + nested(file_history, 2))
        f.write(',\n    "todos": ' + nested(todos, 2))
        if subagents:
            f.write(',\n    "subagents": ' + nested(subagents, 2))
        f.write('\n  }')

        hash_text(', "metadata": ')
        hash_value(metadata)
        hash_text(', "sessionId": ')
        hash_value(session_id)
        if subagents:
            hash_text(', "subagents": ')
            hash_value(subagents)
        hash_text(', "todos": ')
        hash_value(todos)
        hash_text('}')
        checksum = h.hexdigest()

        f.write(',\n  "checksum": ' + dump(checksum) + '\n}')
        return count, checksum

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

        # 3-8. Stream the session into the bundle (0.8.3).
        # The messages are read, normalized and written one by one, and the
        # checksum is computed on the fly, so memory stays small even for
        # sessions of several GB. The output is byte-for-byte what
        # json.dump(bundle, indent=2, ensure_ascii=False) produced before, and
        # the checksum equals sha256(json.dumps(session, sort_keys=True,
        # ensure_ascii=False)) — see _write_bundle_stream.
        session_file = project_dir / f"{session_id}.jsonl"
        session_meta = self.normalize_metadata(session_meta)

        print("Exporting file-history and todos...")
        file_history = self.export_file_history(session_id)
        todos = self.export_todos(session_id)
        subagents = None
        if include_subagents:
            subagents = self.export_subagents(project_dir, session_id) or None
            if subagents:
                # Optional field: older importers ignore it (checksum covers it)
                print(f"Including {len(subagents)} subagent file(s)")

        output = Path(output_path)
        if compress and output.suffix != '.gz':
            output = Path(str(output) + '.gz')
        output.parent.mkdir(parents=True, exist_ok=True)

        opener = (lambda: gzip.open(output, 'wt', encoding='utf-8')) if compress else \
            (lambda: open(output, 'w', encoding='utf-8'))
        with opener() as f:
            count, checksum = self._write_bundle_stream(
                f, session_id=session_id, session_file=session_file, metadata=session_meta,
                file_history=file_history, todos=todos, subagents=subagents,
                exported_at=datetime.now().isoformat(), source_device=self.transformer.current_device)
        messages = range(count)          # only len() is used below
        bundle = {"checksum": checksum}
        print(f"Read {count} messages from session")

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

    def _session_info(self, f: Path) -> Dict:
        """messageCount / firstPrompt / sessionName / projectName of a session file (cached, incremental)."""
        return _ScanCache.get().info(f)

    def _scan_jsonl_sessions(self, project_dir: Path) -> List[Dict]:
        """
        Build entries for the .jsonl sessions of a project folder that are not
        in its sessions-index.json. The expensive part (name, message count,
        project name) comes from the incremental scan cache: unchanged files are
        not read at all, growing files (active sessions) only from where the
        previous scan stopped.
        """
        index = self.read_sessions_index(project_dir)
        indexed_ids = {e.get("sessionId") for e in index.get("entries", [])}

        extra = []
        for f in project_dir.iterdir():
            if not f.is_file() or f.suffix != ".jsonl":
                continue
            session_id = f.stem
            if session_id in indexed_ids:
                continue  # covered by the index (see list_sessions)
            entry: Dict = {"sessionId": session_id, "_projectDir": project_dir.name, "_fromScan": True}
            try:
                stat = f.stat()
                entry["modified"] = datetime.fromtimestamp(stat.st_mtime).isoformat()
                entry["created"] = datetime.fromtimestamp(stat.st_ctime).isoformat()
            except Exception:
                pass
            try:
                entry.update(self._session_info(f))
            except Exception:
                pass
            extra.append(entry)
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
                    sid = entry.get("sessionId")
                    f = project_dir / f"{sid}.jsonl"
                    if not sid or not f.is_file():
                        continue  # stale index entry: the session file no longer exists
                    entry['_projectDir'] = str(project_dir.name)
                    try:
                        info = self._session_info(f)
                        for k in ("sessionName", "projectName", "messageCount"):
                            if info.get(k):
                                entry[k] = info[k]
                        if not entry.get("firstPrompt") and info.get("firstPrompt"):
                            entry["firstPrompt"] = info["firstPrompt"]
                    except Exception:
                        pass
                    found.append(entry)
                # Also pick up sessions not in the index
                found.extend(self._scan_jsonl_sessions(project_dir))
                for entry in found:
                    entry['_configGroup'] = group.label
                    entry['_projectPath'] = str(project_dir)
                sessions.extend(found)
        _ScanCache.get().save()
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
    Cache of the expensive per-session scan (message count, first prompt,
    readable name, project name), stored in
    ~/.claude-context-sync/cache/session-scan.json.

    Session files are append-only JSONL, often hundreds of MB and still growing
    while a session runs. So besides "unchanged -> reuse" the cache keeps the
    byte offset reached and the scanner state: a grown file is read only from
    that offset (after checking that the bytes just before it are unchanged);
    anything else (shrunk / rewritten) triggers a full rescan.
    """

    _instance = None
    VERSION = 2
    TAIL = 256

    def __init__(self):
        self.path = Path.home() / ".claude-context-sync" / "cache" / "session-scan.json"
        self.data: Dict = {}
        self.dirty = False
        self.stats = {"files": 0, "rescanned": 0, "incremental": 0, "bytes_read": 0}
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

    @classmethod
    def _tail_hash(cls, fh, offset: int) -> str:
        start = max(0, offset - cls.TAIL)
        fh.seek(start)
        return hashlib.sha1(fh.read(offset - start)).hexdigest()

    def info(self, f: Path) -> Dict:
        st = f.stat()
        key = self._key(f)
        hit = self.data.get(key)
        self.stats["files"] += 1
        if hit and hit.get("size") == st.st_size and hit.get("mtime") == st.st_mtime:
            return dict(hit["info"])

        with open(f, "rb") as fh:
            start, state = 0, None
            if hit and 0 < hit.get("offset", 0) <= st.st_size and hit.get("size", 0) <= st.st_size:
                if self._tail_hash(fh, hit["offset"]) == hit.get("tail"):
                    start, state = hit["offset"], hit.get("state")
            info, state, offset = self._scan(fh, start, state)
            tail = self._tail_hash(fh, offset) if offset else ""
        self.stats["incremental" if start else "rescanned"] += 1
        self.stats["bytes_read"] += max(0, st.st_size - start)
        self.data[key] = {"size": st.st_size, "mtime": st.st_mtime, "offset": offset,
                          "tail": tail, "state": state, "info": info}
        self.dirty = True
        return dict(info)

    @staticmethod
    def _scan(fh, start: int, state: Optional[Dict]):
        """Scan complete lines from `start`; returns (info, state, offset after the last complete line)."""
        from .session_meta import SessionNameScanner
        state = state or {}
        scanner = SessionNameScanner.from_dict(state.get("scanner"))
        count = int(state.get("count", 0))
        first_prompt = state.get("first_prompt", "")
        cwd = state.get("cwd", "")
        fh.seek(start)
        offset = start
        for raw in fh:
            if not raw.endswith(b"\n"):
                break  # incomplete last line (still being written): pick it up next time
            offset += len(raw)
            line = raw.decode("utf-8", errors="replace")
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
        info: Dict = {"messageCount": count}
        if first_prompt:
            info["firstPrompt"] = first_prompt
        name = scanner.name()
        if name:
            info["sessionName"] = name
        if cwd:
            info["projectName"] = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
        new_state = {"scanner": scanner.to_dict(), "count": count, "first_prompt": first_prompt, "cwd": cwd}
        return info, new_state, offset

    def save(self) -> None:
        if not self.dirty:
            return
        try:
            import os
            self.data = {k: v for k, v in self.data.items() if os.path.exists(k)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": self.VERSION, "files": self.data}), encoding="utf-8")
            tmp.replace(self.path)
            self.dirty = False
        except Exception:
            pass

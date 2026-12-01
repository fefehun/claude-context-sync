"""
Importer - Imports session bundles into Claude Code

Responsibilities:
1. Read and validate JSON bundle (supports .gz)
2. Denormalize paths for the local device
3. Create directory structure
4. Write messages to JSONL
5. Restore file-history and todos
6. Update sessions-index.json
"""

import gzip
import json
import hashlib
from pathlib import Path
from typing import Dict, List, Optional

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False

from .path_transformer import PathTransformer


class _UnsupportedLayout(Exception):
    """Bundle layout the streaming importer can't handle (falls back to in-memory)."""


class SessionImporter:
    """Imports session bundles into Claude Code"""

    def __init__(self, transformer: Optional[PathTransformer] = None):
        """
        Initialize the importer.

        Args:
            transformer: PathTransformer for path denormalization
        """
        from .claude_dirs import groups
        self.transformer = transformer or PathTransformer()
        # Default target; import_session() picks the right configured dir
        self.claude_dir = groups()[0].primary

    def read_bundle(self, bundle_path: str) -> Dict:
        """
        Read a bundle JSON file (auto-detects gzip by extension).

        Args:
            bundle_path: Path to the bundle file (.bundle or .bundle.gz)

        Returns:
            Dict with bundle data

        Raises:
            FileNotFoundError: If the bundle file does not exist
            json.JSONDecodeError: If the bundle is corrupted
        """
        bundle_file = Path(bundle_path)

        if not bundle_file.exists():
            raise FileNotFoundError(f"Bundle file not found: {bundle_path}")

        if bundle_file.suffix == '.gz':
            with gzip.open(bundle_file, 'rt', encoding='utf-8') as f:
                return json.load(f)
        else:
            with open(bundle_file, 'r', encoding='utf-8') as f:
                return json.load(f)

    def calculate_checksum(self, data: Dict) -> str:
        """
        Calculate a SHA256 checksum for the given data.

        Args:
            data: Session data dict

        Returns:
            SHA256 hash as a hex string
        """
        json_str = json.dumps(data, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(json_str.encode('utf-8')).hexdigest()

    def validate_bundle(self, bundle: Dict) -> tuple[bool, list[str]]:
        """
        Validate bundle integrity (required fields + checksum).

        Args:
            bundle: Bundle data dict

        Returns:
            Tuple of (is_valid, list_of_errors)
        """
        errors = []

        required_fields = ['version', 'checksum', 'session']
        for field in required_fields:
            if field not in bundle:
                errors.append(f"Missing required field: {field}")

        if errors:
            return False, errors

        expected = bundle['checksum']
        actual = self.calculate_checksum(bundle['session'])

        if expected != actual:
            errors.append(f"Checksum mismatch! Expected {expected}, got {actual}")
            errors.append("Bundle may be corrupted or tampered with")

        session = bundle['session']
        required_session_fields = ['sessionId', 'messages']
        for field in required_session_fields:
            if field not in session:
                errors.append(f"Missing required session field: {field}")

        return len(errors) == 0, errors

    def denormalize_paths_in_messages(self, messages: List[Dict], show_progress: bool = False) -> List[Dict]:
        """
        Denormalize template-variable paths in messages to absolute local paths.

        Args:
            messages: List of session messages
            show_progress: Show a progress bar

        Returns:
            Messages with denormalized paths
        """
        if show_progress and TQDM_AVAILABLE:
            iterator = tqdm(messages, desc="Denormalizing paths", unit="msg")
        else:
            iterator = messages

        for msg in iterator:
            if 'cwd' in msg and msg['cwd']:
                try:
                    msg['cwd'] = self.transformer.denormalize(msg['cwd'])
                except Exception as e:
                    print(f"Warning: Failed to denormalize cwd '{msg['cwd']}': {e}")

            if 'projectPath' in msg and msg['projectPath']:
                try:
                    msg['projectPath'] = self.transformer.denormalize(msg['projectPath'])
                except Exception:
                    pass

        return messages

    def denormalize_metadata(self, metadata: Dict) -> Dict:
        """Denormalize template-variable paths in session metadata to absolute local paths."""
        if 'projectPath' in metadata and metadata['projectPath']:
            try:
                metadata['projectPath'] = self.transformer.denormalize(metadata['projectPath'])
            except Exception:
                pass

        if 'fullPath' in metadata and metadata['fullPath']:
            try:
                session_id = metadata.get('sessionId')
                if session_id:
                    project_path = metadata.get('projectPath', '')
                    project_hash = self._encode_path(project_path)
                    projects_dir = self.claude_dir / "projects"
                    metadata['fullPath'] = str(projects_dir / project_hash / f"{session_id}.jsonl")
            except Exception:
                pass

        return metadata

    def write_jsonl(self, file_path: Path, messages: List[Dict], show_progress: bool = False):
        """
        Write messages to a JSONL (newline-delimited JSON) file.

        Args:
            file_path: Output file path
            messages: List of messages to write
            show_progress: Show a progress bar
        """
        if show_progress and TQDM_AVAILABLE:
            iterator = tqdm(messages, desc="Writing messages", unit="msg")
        else:
            iterator = messages

        with open(file_path, 'w', encoding='utf-8') as f:
            for msg in iterator:
                f.write(json.dumps(msg, ensure_ascii=False) + '\n')

    def import_file_history(self, session_id: str, file_history: Dict[str, str], show_progress: bool = False):
        """
        Restore the file-history for the session.

        Args:
            session_id: Session UUID
            file_history: Dict of {filename: content}
            show_progress: Show a progress bar
        """
        if not file_history:
            return

        fh_dir = self.claude_dir / "file-history" / session_id
        fh_dir.mkdir(parents=True, exist_ok=True)

        if show_progress and TQDM_AVAILABLE:
            iterator = tqdm(file_history.items(), desc="Restoring file-history", unit="file")
        else:
            iterator = file_history.items()

        for filename, content in iterator:
            try:
                (fh_dir / filename).write_text(content, encoding='utf-8')
            except Exception as e:
                print(f"Warning: Failed to write file-history entry '{filename}': {e}")

    def import_todos(self, session_id: str, todos: List):
        """
        Restore the todo list for the session.

        Args:
            session_id: Session UUID
            todos: List of todo items
        """
        if not todos:
            return

        todos_dir = self.claude_dir / "todos"
        todos_dir.mkdir(parents=True, exist_ok=True)
        todos_file = todos_dir / f"{session_id}-agent-{session_id}.json"

        try:
            with open(todos_file, 'w', encoding='utf-8') as f:
                json.dump(todos, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Warning: Failed to write todos: {e}")

    def update_sessions_index(self, project_dir: Path, session_meta: Dict):
        """
        Update or create the sessions-index.json file for the project.

        Args:
            project_dir: Project directory path
            session_meta: Session metadata dict
        """
        index_file = project_dir / "sessions-index.json"

        if index_file.exists():
            with open(index_file, 'r', encoding='utf-8') as f:
                index = json.load(f)
        else:
            index = {
                "version": 1,
                "entries": [],
                "originalPath": session_meta.get('projectPath', str(project_dir))
            }

        session_id = session_meta['sessionId']
        existing_idx = None

        for idx, entry in enumerate(index['entries']):
            if entry.get('sessionId') == session_id:
                existing_idx = idx
                break

        if existing_idx is not None:
            index['entries'][existing_idx] = session_meta
        else:
            index['entries'].append(session_meta)

        with open(index_file, 'w', encoding='utf-8') as f:
            json.dump(index, f, indent=2, ensure_ascii=False)

    def import_session(self, bundle_path: str, force: bool = False,
                       project_path_override: Optional[str] = None,
                       no_overwrite: bool = False,
                       as_copy: bool = False,
                       copy_label: Optional[str] = None,
                       target_dir: Optional[str] = None) -> bool:
        """
        Import a session from a bundle file (streaming, 0.8.3).

        The bundle is read incrementally (src/bundle_stream.py) and the messages
        are written to a temporary file one by one, so memory stays small even
        for sessions of several GB. The checksum is verified before the local
        session is touched, and the written .jsonl is byte-for-byte what the
        previous in-memory importer wrote. Bundles with an unexpected layout
        (messages before sessionId) fall back to the in-memory importer.
        Arguments: see _import_in_memory.
        """
        import os
        kwargs = dict(force=force, project_path_override=project_path_override, no_overwrite=no_overwrite,
                      as_copy=as_copy, copy_label=copy_label, target_dir=target_dir)
        if os.environ.get("CLAUDE_SYNC_LEGACY_IMPORT"):
            return self._import_in_memory(bundle_path, **kwargs)
        try:
            return self._import_streaming(bundle_path, **kwargs)
        except _UnsupportedLayout:
            return self._import_in_memory(bundle_path, **kwargs)

    def _import_in_memory(self, bundle_path: str, force: bool = False,
                          project_path_override: Optional[str] = None,
                          no_overwrite: bool = False,
                          as_copy: bool = False,
                          copy_label: Optional[str] = None,
                          target_dir: Optional[str] = None) -> bool:
        """
        Import a session from a bundle file, loading it fully into memory
        (the pre-0.8.3 importer; used as a fallback).

        Args:
            bundle_path: Path to the bundle file (.bundle or .bundle.gz)
            force: If True, overwrite an existing session
            project_path_override: Local project path on this device.
                If None, defaults to the current working directory.
            as_copy: Import under a NEW session id so an existing local copy of the
                session stays untouched; the copy is titled "<name> (<copy_label>)".
            copy_label: Label for the copy's title (e.g. the source device);
                defaults to the bundle's sourceDevice.
            target_dir: Claude config dir to import into (when several are
                configured). The dir where the session already exists always
                wins; default: the first configured dir.
            no_overwrite: If True (and not force), refuse to import when the
                session already exists locally in ANY project (raises
                FileExistsError) instead of backing it up and overwriting it.

        Returns:
            True if the import succeeded

        Raises:
            FileNotFoundError: If the bundle file does not exist
            ValueError: If the bundle is invalid
        """
        # 1. Read bundle (auto-detects gzip by extension)
        bundle = self.read_bundle(bundle_path)

        compressed = Path(bundle_path).suffix == '.gz'
        print(f"Read bundle from: {bundle_path}{' (compressed)' if compressed else ''}")
        print(f"  Version: {bundle.get('version')}")
        print(f"  Exported at: {bundle.get('exportedAt')}")
        print(f"  Source device: {bundle.get('sourceDevice')}")

        # 2. Validate bundle
        valid, errors = self.validate_bundle(bundle)

        if not valid:
            raise ValueError(f"Invalid bundle:\n" + "\n".join(f"  - {e}" for e in errors))

        print("[OK] Bundle validation passed")

        # 3. Extract data
        session = bundle['session']
        session_id = session['sessionId']
        messages = session['messages']
        metadata = session.get('metadata', {})
        file_history = session.get('fileHistory', {})
        todos = session.get('todos', [])

        if 'sessionId' not in metadata:
            metadata['sessionId'] = session_id

        # Which configured Claude config dir to import into (0.8.1)
        from .claude_dirs import find_session, group_for
        existing_group, _ = find_session(session_id)
        target_group = existing_group or group_for(target_dir)
        self.claude_dir = target_group.primary
        print(f"Claude config dir: {target_group.label}")

        if as_copy:
            session_id, messages = self._as_copy(session_id, messages,
                                                 copy_label or bundle.get('sourceDevice') or 'copy')
            metadata['sessionId'] = session_id
            force = False
            no_overwrite = True  # a fresh id can't collide; guard anyway

        show_progress = len(messages) > 200

        # 4. Denormalize paths
        messages = self.denormalize_paths_in_messages(messages, show_progress=show_progress)
        metadata = self.denormalize_metadata(metadata)

        # 5a. Determine project_path: override > cwd
        if project_path_override:
            project_path = str(Path(project_path_override).resolve())
            metadata['projectPath'] = project_path
            print(f"Target project path: {project_path} (overridden)")
        else:
            project_path = metadata.get('projectPath', str(Path.cwd()))
            print(f"Target project path: {project_path}")
            print(f"  (run from inside the project folder or use --project-path to change)")

        # 5b. Create directory structure
        project_hash = self._encode_path(project_path)
        project_dir = self.claude_dir / "projects" / project_hash
        project_dir.mkdir(parents=True, exist_ok=True)

        # Always update fullPath to reflect the actual local path (not the source machine's path)
        metadata['fullPath'] = str(project_dir / f"{session_id}.jsonl")

        print(f"Project directory: {project_dir}")
        # Remembered for follow-up steps (e.g. memory sync) by the caller
        self.last_project_dir = project_dir
        self.last_session_id = session_id
        self.last_project_name = self._project_name_from_messages(messages) or Path(project_path).name

        # 6. Check if session already exists
        session_file = project_dir / f"{session_id}.jsonl"

        if no_overwrite and not force:
            existing = [session_file] if session_file.exists() else []
            from .claude_dirs import groups as _groups
            for g in _groups():
                if g.projects_dir.exists():
                    existing += [p for p in g.projects_dir.glob(f"*/{session_id}.jsonl")
                                 if p.resolve() != session_file.resolve()]
            if existing:
                raise FileExistsError(
                    f"Session {session_id} already exists locally ({existing[0].parent.name}); "
                    f"not overwriting it. Use --force to overwrite."
                )

        if session_file.exists() and not force:
            # Auto-backup existing session before overwriting instead of aborting
            import shutil as _shutil
            from datetime import datetime as _dt
            backup_dir = project_dir / "backups"
            backup_dir.mkdir(exist_ok=True)
            ts = _dt.now().strftime("%Y%m%d-%H%M%S")
            backup_file = backup_dir / f"{session_id}_{ts}.jsonl"
            _shutil.copy2(session_file, backup_file)
            print(f"[OK] Existing session backed up to: {backup_file.name}")
            # Proceed as if --force was passed

        # 7. Write JSONL
        self.write_jsonl(session_file, messages, show_progress=show_progress)
        print(f"[OK] Wrote {len(messages)} messages to {session_file}")

        # 7b. Restore subagent transcripts (optional bundle field)
        subagents = session.get('subagents') or {}
        if isinstance(subagents, dict) and subagents:
            sub_dir = project_dir / session_id / "subagents"
            sub_dir.mkdir(parents=True, exist_ok=True)
            written = 0
            for name, text in subagents.items():
                if not isinstance(name, str) or "/" in name or "\\" in name or name.startswith("."):
                    continue
                (sub_dir / name).write_text(text if isinstance(text, str) else "", encoding="utf-8")
                written += 1
            print(f"[OK] Restored {written} subagent file(s)")

        # 8. Restore file-history
        if file_history:
            self.import_file_history(session_id, file_history, show_progress=show_progress)
            print(f"[OK] Restored {len(file_history)} file-history entries")

        # 9. Restore todos
        if todos:
            self.import_todos(session_id, todos)
            print(f"[OK] Restored {len(todos)} todo items")

        # 10. Update sessions index
        self.update_sessions_index(project_dir, metadata)
        print("[OK] Updated sessions index")

        print(f"\n[SUCCESS] Session '{session_id}' imported successfully!")
        print(f"   Messages: {len(messages)}")
        if file_history:
            print(f"   File-history: {len(file_history)} entries")
        if todos:
            print(f"   Todos: {len(todos)} items")
        print(f"   Location: {session_file}")

        return True

    def _denormalize_message(self, msg: Dict) -> Dict:
        """Same per-message rules as denormalize_paths_in_messages."""
        if 'cwd' in msg and msg['cwd']:
            try:
                msg['cwd'] = self.transformer.denormalize(msg['cwd'])
            except Exception as e:
                print(f"Warning: Failed to denormalize cwd '{msg['cwd']}': {e}")
        if 'projectPath' in msg and msg['projectPath']:
            try:
                msg['projectPath'] = self.transformer.denormalize(msg['projectPath'])
            except Exception:
                pass
        return msg

    def _import_streaming(self, bundle_path: str, force: bool = False,
                          project_path_override: Optional[str] = None,
                          no_overwrite: bool = False,
                          as_copy: bool = False,
                          copy_label: Optional[str] = None,
                          target_dir: Optional[str] = None) -> bool:
        import os
        import shutil
        import tempfile
        import uuid as _uuid
        from .bundle_stream import parse_bundle
        from .session_meta import SessionNameScanner

        bundle_file = Path(bundle_path)
        if not bundle_file.exists():
            raise FileNotFoundError(f"Bundle file not found: {bundle_path}")
        compressed = bundle_file.suffix == '.gz'

        tmp_dir = Path(tempfile.mkdtemp(prefix="claude-sync-import-"))
        hash_path = tmp_dir / "messages.sorted.json"   # canonical messages, for the checksum
        out_path = tmp_dir / "session.jsonl"           # final .jsonl lines
        sorted_enc = json.JSONEncoder(sort_keys=True, ensure_ascii=False)
        state = {"sid": None, "count": 0, "project_name": ""}
        new_id = str(_uuid.uuid4()) if as_copy else None
        scanner = SessionNameScanner() if as_copy else None
        try:
            with open(hash_path, "w", encoding="utf-8") as hash_f, \
                    open(out_path, "w", encoding="utf-8") as out_f:

                def on_session_key(key, value):
                    if key == "sessionId":
                        state["sid"] = value

                def on_message(msg):
                    if state["sid"] is None:
                        raise _UnsupportedLayout("messages before sessionId")
                    # 1) canonical form of the bundle's message (checksum input)
                    if state["count"]:
                        hash_f.write(", ")
                    for chunk in sorted_enc.iterencode(msg):
                        hash_f.write(chunk)
                    # 2) the same transformations as the in-memory importer
                    if as_copy and isinstance(msg, dict):
                        scanner.feed(msg)
                        if msg.get('sessionId') == state["sid"]:
                            msg['sessionId'] = new_id
                    if isinstance(msg, dict):
                        self._denormalize_message(msg)
                        if state["count"] < 200 and not state["project_name"]:
                            cwd = msg.get('cwd')
                            if isinstance(cwd, str) and cwd.strip():
                                state["project_name"] = cwd.replace('\\', '/').rstrip('/').split('/')[-1]
                    out_f.write(json.dumps(msg, ensure_ascii=False) + '\n')
                    state["count"] += 1

                opener = (lambda: gzip.open(bundle_file, 'rt', encoding='utf-8')) if compressed else \
                    (lambda: open(bundle_file, 'r', encoding='utf-8'))
                with opener() as stream:
                    bundle = parse_bundle(stream, on_message, on_session_key)

            print(f"Read bundle from: {bundle_path}{' (compressed)' if compressed else ''}")
            print(f"  Version: {bundle.get('version')}")
            print(f"  Exported at: {bundle.get('exportedAt')}")
            print(f"  Source device: {bundle.get('sourceDevice')}")

            # 2. Validate (same checks and messages as validate_bundle)
            errors = [f"Missing required field: {f}" for f in ('version', 'checksum', 'session') if f not in bundle]
            if errors:
                raise ValueError("Invalid bundle:\n" + "\n".join(f"  - {e}" for e in errors))
            session = bundle['session']
            expected = bundle['checksum']
            actual = self._streamed_checksum(session, hash_path)
            if expected != actual:
                errors.append(f"Checksum mismatch! Expected {expected}, got {actual}")
                errors.append("Bundle may be corrupted or tampered with")
            for field in ('sessionId', 'messages'):
                present = session.get('_has_messages') if field == 'messages' else field in session
                if not present:
                    errors.append(f"Missing required session field: {field}")
            if errors:
                raise ValueError("Invalid bundle:\n" + "\n".join(f"  - {e}" for e in errors))
            print("[OK] Bundle validation passed")

            # 3. Extract data
            session_id = session['sessionId']
            count = session['_message_count']
            metadata = session.get('metadata', {})
            file_history = session.get('fileHistory', {})
            todos = session.get('todos', [])
            if 'sessionId' not in metadata:
                metadata['sessionId'] = session_id

            from .claude_dirs import find_session, group_for
            existing_group, _ = find_session(session_id)
            target_group = existing_group or group_for(target_dir)
            self.claude_dir = target_group.primary
            print(f"Claude config dir: {target_group.label}")

            if as_copy:
                label = copy_label or bundle.get('sourceDevice') or 'copy'
                base = scanner.name() or session_id[:8]
                title = {"type": "custom-title", "customTitle": f"{base} ({label})", "sessionId": new_id}
                print(f"[OK] Importing as a copy: new session id {new_id} (title: {base} ({label}))")
                with open(out_path, "a", encoding="utf-8") as out_f:
                    out_f.write(json.dumps(self._denormalize_message(title), ensure_ascii=False) + '\n')
                count += 1
                session_id = new_id
                metadata['sessionId'] = session_id
                force = False
                no_overwrite = True

            metadata = self.denormalize_metadata(metadata)

            # 5a. Determine project_path: override > cwd
            if project_path_override:
                project_path = str(Path(project_path_override).resolve())
                metadata['projectPath'] = project_path
                print(f"Target project path: {project_path} (overridden)")
            else:
                project_path = metadata.get('projectPath', str(Path.cwd()))
                print(f"Target project path: {project_path}")
                print(f"  (run from inside the project folder or use --project-path to change)")

            # 5b. Create directory structure
            project_hash = self._encode_path(project_path)
            project_dir = self.claude_dir / "projects" / project_hash
            project_dir.mkdir(parents=True, exist_ok=True)
            metadata['fullPath'] = str(project_dir / f"{session_id}.jsonl")
            print(f"Project directory: {project_dir}")
            self.last_project_dir = project_dir
            self.last_session_id = session_id
            self.last_project_name = state["project_name"] or Path(project_path).name

            # 6. Existing session checks (identical to the in-memory importer)
            session_file = project_dir / f"{session_id}.jsonl"
            if no_overwrite and not force:
                existing = [session_file] if session_file.exists() else []
                from .claude_dirs import groups as _groups
                for g in _groups():
                    if g.projects_dir.exists():
                        existing += [p for p in g.projects_dir.glob(f"*/{session_id}.jsonl")
                                     if p.resolve() != session_file.resolve()]
                if existing:
                    raise FileExistsError(
                        f"Session {session_id} already exists locally ({existing[0].parent.name}); "
                        f"not overwriting it. Use --force to overwrite."
                    )
            if session_file.exists() and not force:
                from datetime import datetime as _dt
                backup_dir = project_dir / "backups"
                backup_dir.mkdir(exist_ok=True)
                ts = _dt.now().strftime("%Y%m%d-%H%M%S")
                backup_file = backup_dir / f"{session_id}_{ts}.jsonl"
                shutil.copy2(session_file, backup_file)
                print(f"[OK] Existing session backed up to: {backup_file.name}")

            # 7. Put the verified .jsonl in place
            shutil.move(str(out_path), str(session_file))
            print(f"[OK] Wrote {count} messages to {session_file}")

            # 7b. Subagents
            subagents = session.get('subagents') or {}
            if isinstance(subagents, dict) and subagents:
                sub_dir = project_dir / session_id / "subagents"
                sub_dir.mkdir(parents=True, exist_ok=True)
                written = 0
                for name, text in subagents.items():
                    if not isinstance(name, str) or "/" in name or "\\" in name or name.startswith("."):
                        continue
                    (sub_dir / name).write_text(text if isinstance(text, str) else "", encoding="utf-8")
                    written += 1
                print(f"[OK] Restored {written} subagent file(s)")

            if file_history:
                self.import_file_history(session_id, file_history, show_progress=count > 200)
                print(f"[OK] Restored {len(file_history)} file-history entries")
            if todos:
                self.import_todos(session_id, todos)
                print(f"[OK] Restored {len(todos)} todo items")
            self.update_sessions_index(project_dir, metadata)
            print("[OK] Updated sessions index")

            print(f"\n[SUCCESS] Session '{session_id}' imported successfully!")
            print(f"   Messages: {count}")
            if file_history:
                print(f"   File-history: {len(file_history)} entries")
            if todos:
                print(f"   Todos: {len(todos)} items")
            print(f"   Location: {session_file}")
            return True
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @staticmethod
    def _streamed_checksum(session: Dict, messages_canonical: Path) -> str:
        """
        sha256(json.dumps(session, sort_keys=True, ensure_ascii=False)) where the
        messages array is taken from the canonical file written while streaming.
        """
        enc = json.JSONEncoder(sort_keys=True, ensure_ascii=False)
        h = hashlib.sha256()
        keys = sorted([k for k in session if not k.startswith("_")] +
                      (["messages"] if session.get("_has_messages") else []))
        h.update(b"{")
        for i, key in enumerate(keys):
            if i:
                h.update(b", ")
            h.update((json.dumps(key, ensure_ascii=False) + ": ").encode("utf-8"))
            if key == "messages":
                h.update(b"[")
                with open(messages_canonical, "rb") as fh:
                    for block in iter(lambda: fh.read(1 << 20), b""):
                        h.update(block)
                h.update(b"]")
            else:
                for chunk in enc.iterencode(session[key]):
                    h.update(chunk.encode("utf-8"))
        h.update(b"}")
        return h.hexdigest()

    @staticmethod
    def _project_name_from_messages(messages: List[Dict]) -> str:
        """Last folder of the session's recorded working directory ('' if none)."""
        for msg in messages[:200]:
            cwd = msg.get('cwd')
            if isinstance(cwd, str) and cwd.strip():
                return cwd.replace('\\', '/').rstrip('/').split('/')[-1]
        return ""

    @staticmethod
    def _as_copy(old_id: str, messages: List[Dict], label: str):
        """Give the session a new id and a custom title marking it as a copy."""
        import uuid as _uuid
        from .session_meta import SessionNameScanner
        new_id = str(_uuid.uuid4())
        scanner = SessionNameScanner()
        for msg in messages:
            scanner.feed(msg)
            if msg.get('sessionId') == old_id:
                msg['sessionId'] = new_id
        base = scanner.name() or old_id[:8]
        messages.append({"type": "custom-title", "customTitle": f"{base} ({label})", "sessionId": new_id})
        print(f"[OK] Importing as a copy: new session id {new_id} (title: {base} ({label}))")
        return new_id, messages

    def _encode_path(self, path: str) -> str:
        """
        Encode a project path to a directory name (Claude Code's format).

        Claude Code only lowercases the drive letter (e.g. C -> c), preserving
        the case of the rest of the path.

        Args:
            path: Project path

        Returns:
            Encoded directory name (e.g. c--Users-alice-Documents-projects-my-app)
        """
        encoded = path.replace("\\", "-").replace("/", "-").replace(":", "-")
        if encoded and encoded[0].isupper():
            encoded = encoded[0].lower() + encoded[1:]
        return encoded

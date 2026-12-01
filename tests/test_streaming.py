"""
0.8.3: streamed export/import must produce exactly what the in-memory code
produced: json.dump(bundle, indent=2, ensure_ascii=False) for the bundle, the
documented checksum, and json.dumps(msg, ensure_ascii=False) lines on import.
"""
import gzip
import hashlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SID = "aaaaaaaa-0000-0000-0000-000000000001"
MSGS = [
    {"type": "user", "sessionId": SID, "message": {"content": "Árvíz 🚀   \"q\" \\ tab\t"}},
    {"type": "assistant", "sessionId": SID, "message": {"content": [{"type": "text", "text": "x",
                                                                      "n": [1, 2.5, -0.0, 1e300, True, None, {}]}]}},
    {"type": "custom-title", "customTitle": "Streamed", "sessionId": SID, "z": {"b": [], "a": 1}},
]


def _setup(tmp_path, monkeypatch, msgs):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_SYNC_CLAUDE_DIRS", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    proj = tmp_path / ".claude" / "projects" / "-x"
    proj.mkdir(parents=True)
    with open(proj / f"{SID}.jsonl", "w", encoding="utf-8") as f:
        for m in msgs:
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
    return proj


def _reference_bundle(exported_at, device, msgs, meta, fh, todos):
    session = {"sessionId": SID, "messages": msgs, "metadata": meta, "fileHistory": fh, "todos": todos}
    checksum = hashlib.sha256(json.dumps(session, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    bundle = {"version": "1.1.0", "exportedAt": exported_at, "sourceDevice": device, "session": session,
              "checksum": checksum}
    buf = io.StringIO()
    json.dump(bundle, buf, indent=2, ensure_ascii=False)
    return buf.getvalue()


def test_streamed_export_is_byte_identical(tmp_path, monkeypatch):
    for msgs in (MSGS, []):
        sub = tmp_path / ("full" if msgs else "empty")
        sub.mkdir()
        _setup(sub, monkeypatch, msgs)
        from src.exporter import SessionExporter
        ex = SessionExporter()
        out = io.StringIO()
        meta = {"sessionId": SID, "projectPath": "${HOME}/x"}
        ex._write_bundle_stream(out, session_id=SID, session_file=sub / ".claude/projects/-x" / f"{SID}.jsonl",
                                metadata=meta, file_history={"f@v1": "ő"}, todos=[{"t": 1}], subagents=None,
                                exported_at="2026-12-01T12:00:00", source_device="dev")
        assert out.getvalue() == _reference_bundle("2026-12-01T12:00:00", "dev", msgs, meta, {"f@v1": "ő"}, [{"t": 1}])


def test_streamed_import_writes_the_same_lines_and_rejects_tampering(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, MSGS)
    from src.exporter import SessionExporter
    from src.importer import SessionImporter
    bundle = tmp_path / "b.bundle"
    SessionExporter().export_session(SID, str(bundle), compress=True)
    bundle = Path(str(bundle) + ".gz")
    target = tmp_path / "w"
    target.mkdir()
    SessionImporter().import_session(str(bundle), force=True, project_path_override=str(target))
    written = (tmp_path / ".claude" / "projects" / str(target.resolve()).replace("/", "-") / f"{SID}.jsonl").read_text(encoding="utf-8")
    assert written == "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in MSGS)

    bad = tmp_path / "bad.bundle.gz"
    bad.write_bytes(gzip.compress(gzip.decompress(bundle.read_bytes()).replace("Streamed".encode(), b"Tampered")))
    import pytest
    with pytest.raises(ValueError, match="Checksum mismatch"):
        SessionImporter().import_session(str(bad), force=True, project_path_override=str(target))
    assert "Streamed" in (tmp_path / ".claude" / "projects" / str(target.resolve()).replace("/", "-") / f"{SID}.jsonl").read_text()


def test_bundle_parser_handles_compact_and_reordered_json():
    from src.bundle_stream import parse_bundle
    text = json.dumps({"checksum": "c", "session": {"todos": [], "sessionId": SID, "messages": MSGS * 3}, "version": "1"})
    seen = []
    top = parse_bundle(io.StringIO(text), seen.append)
    assert seen == MSGS * 3 and top["session"]["_message_count"] == 9 and top["checksum"] == "c"

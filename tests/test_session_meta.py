"""Session name / device / cwd derivation (unit tests)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import session_meta as sm  # noqa: E402


def write(tmp_path, entries, name="s.jsonl"):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    return p


def u(t):
    return {"type": "user", "message": {"content": t}}


def test_priority_custom_ai_summary_prompt(tmp_path):
    assert sm.derive_session_name(write(tmp_path, [u("p"), {"type": "ai-title", "aiTitle": "AI"},
                                                   {"type": "custom-title", "customTitle": "old"},
                                                   {"type": "custom-title", "customTitle": "Renamed"}])) == "Renamed"
    assert sm.derive_session_name(write(tmp_path, [u("p"), {"type": "summary", "summary": "S"},
                                                   {"type": "ai-title", "aiTitle": "AI"}])) == "AI"
    assert sm.derive_session_name(write(tmp_path, [u("p"), {"type": "summary", "summary": "S"}])) == "S"


def test_fallbacks_for_tagged_prompts(tmp_path):
    named = u([{"type": "text", "text": '<system-reminder>\nThe user named this session "my-sess".\n</system-reminder>'}])
    assert sm.derive_session_name(write(tmp_path, [named])) == "my-sess"
    only_cmd = [u("<local-command-caveat>x</local-command-caveat>"),
                u("<command-name>/exit</command-name>"), u("<local-command-stdout>bye</local-command-stdout>")]
    assert sm.derive_session_name(write(tmp_path, only_cmd)) == "/exit"
    assistant = [u("<ide_opened_file>a</ide_opened_file>"),
                 {"type": "assistant", "message": {"content": [{"type": "text", "text": "Hello"}]}}]
    assert sm.derive_session_name(write(tmp_path, assistant)) == "Hello"


def test_cleanup_truncation_and_garbage(tmp_path):
    n = sm.derive_session_name(write(tmp_path, [u("Fix   the\nbug " + "x" * 300)]))
    assert n.startswith("Fix the bug") and len(n) == 120 and n.endswith("...")
    (tmp_path / "g.jsonl").write_text("not json\n{broken\n")
    assert sm.derive_session_name(tmp_path / "g.jsonl") == ""
    assert sm.derive_session_name(tmp_path / "missing.jsonl") == ""


def test_device_and_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv(sm.DEVICE_ENV_VAR, "laptop-x")
    assert sm.get_device_name() == "laptop-x"
    p = write(tmp_path, [{"type": "mode"}, {"type": "user", "cwd": "/home/u/proj", "message": {"content": "x"}}])
    assert sm.find_session_cwd(p) == "/home/u/proj"
    m = sm.build_metadata("sid", "proj", "sid_x.bundle.gz", tmp_path)
    assert m["session_id"] == "sid" and m["client_version"] and m["schema"] == 1


def test_build_metadata_project_path_beyond_200_lines(tmp_path):
    """0.8.6: the original folder is found even when the first cwd comes late."""
    import json as _json
    from src import session_meta as sm2
    lines = [_json.dumps({"type": "file-history-snapshot", "n": i}) for i in range(500)]
    lines.append(_json.dumps({"type": "user", "cwd": "/home/u/late", "message": {"content": "hi"}}))
    (tmp_path / "sid.jsonl").write_text("\n".join(lines) + "\n")
    assert sm2.build_metadata("sid", "proj", "sid_x.bundle.gz", tmp_path)["project_path"] == "/home/u/late"

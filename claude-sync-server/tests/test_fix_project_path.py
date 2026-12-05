"""tools/fix_project_path.py: pick the session's real folder from the bundle, repair project_path."""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fix_project_path as fpp  # noqa: E402

SID = "52ea96aa-1111-2222-3333-444455556666"


def bundle(cwds, project_dir, pad=0):
    msgs = [{"type": "user", "cwd": c, "message": {"content": "x"}} for c in cwds]
    if pad:
        msgs.insert(1, {"type": "file-history-snapshot", "blob": "p" * pad})
    d = {"version": "1.1.0", "session": {"sessionId": SID, "messages": msgs,
                                         "metadata": {"sessionId": SID,
                                                      "projectPath": f"${{CLAUDE_DIR}}/projects/{project_dir}"}}}
    return gzip.compress(json.dumps(d, indent=2, ensure_ascii=False).encode())


def put(data, folder, name, content, meta=None):
    d = data / "sessions" / "u" / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(content)
    if meta is not None:
        (d / (name + ".meta.json")).write_text(json.dumps(meta))
    return d / name


def quiet(*_):
    pass


def test_encoding_and_matching():
    assert fpp.encode_dir("D:\\workspaces\\code-servers-ws") == "D--workspaces-code-servers-ws"
    assert fpp.encode_dir("/home/code/workspaces/x") == "-home-code-workspaces-x"
    assert fpp.matches("${PROJECTS}/code-servers-ws", "D--workspaces-code-servers-ws")
    assert not fpp.matches("${PROJECTS}/servers-ws", "D--workspaces-code-servers-wsX")
    assert fpp.project_dir_name("${CLAUDE_DIR}/projects/D--a") == "D--a"
    assert fpp.project_dir_name("C:\\Users\\u\\.claude\\projects\\D--a") == "D--a"
    assert fpp.project_dir_name("/home/u/app") == ""
    assert fpp.folder_name("D:\\workspaces\\code-servers-ws") == "code-servers-ws"


def test_scratch_session_moved_later_dry_run_then_apply_and_move(tmp_path):
    data = tmp_path / "data"
    scratch = "C:\\Users\\u\\AppData\\Local\\Temp\\scratch-2026-09-17-52ea96"
    real = "D:\\workspaces\\code-servers-ws"
    b1 = put(data, "scratch-2026-09-17-52ea96", f"{SID}_20261201-000000.bundle.gz",
             bundle([scratch, scratch, real, real], "D--workspaces-code-servers-ws"),
             {"session_id": SID, "device": "win11", "project_path": scratch})
    b2 = put(data, "scratch-2026-09-17-52ea96", f"{SID}_20261202-000000.bundle.gz",
             bundle([scratch, real], "D--workspaces-code-servers-ws"), None)          # old client: no sidecar
    other = put(data, "other", "bbbbbbbb-0000-0000-0000-000000000000_20261201-000000.bundle.gz",
                bundle(["/home/u/other"], "-home-u-other"), {"project_path": "/home/u/other"})

    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    s = fpp.run(data, SID[:8], apply=False, move_folder=True, out=quiet)                # dry run
    assert s["fixed"] == 2 and s["moved"] == 2
    assert {p: p.read_bytes() for p in data.rglob("*") if p.is_file()} == before          # nothing written

    s = fpp.run(data, SID[:8], apply=True, move_folder=True, out=quiet)
    assert s == {"bundles": 2, "fixed": 2, "unchanged": 0, "no_match": 0, "encrypted": 0, "moved": 2}
    new = data / "sessions" / "u" / "code-servers-ws"
    for b in (b1, b2):
        assert not b.exists()
        meta = json.loads((new / (b.name + ".meta.json")).read_text())
        assert meta["project_path"] == real and meta["project_path_fixed"] == "1"
        assert (new / b.name).read_bytes() == before[b]                                  # bundle unchanged
    assert json.loads((new / (b1.name + ".meta.json")).read_text())["device"] == "win11"  # other fields kept
    assert not (data / "sessions" / "u" / "scratch-2026-09-17-52ea96").exists()          # empty folder removed
    assert other.read_bytes() == before[other]                                            # other session untouched

    s = fpp.run(data, SID[:8], apply=True, move_folder=True, out=quiet)                 # idempotent
    assert s["fixed"] == 0 and s["unchanged"] == 2 and s["moved"] == 0


def test_normalized_cwd_no_match_encrypted_and_server_list(tmp_path, monkeypatch):
    data = tmp_path / "data"
    put(data, "scratch", f"{SID}_20261201-000000.bundle.gz",
        bundle(["${HOME}/scratch-1", "${PROJECTS}/code-servers-ws"], "D--workspaces-code-servers-ws"), {})
    nomatch = put(data, "x", "cccccccc-0000-0000-0000-000000000000_20261201-000000.bundle.gz",
                  bundle(["/a/one", "/a/two"], "-somewhere-else"), {"project_path": "/a/one"})
    put(data, "x", "dddddddd-0000-0000-0000-000000000000_20261201-000000.bundle.gz.enc", b"ENCRYPTED", {})
    s = fpp.run(data, None, apply=True, out=quiet)
    assert s["fixed"] == 1 and s["no_match"] == 1 and s["encrypted"] == 1
    assert json.loads((nomatch.parent / (nomatch.name + ".meta.json")).read_text())["project_path"] == "/a/one"

    # the server lists the repaired path (it is not rescanned from the first cwd)
    from server import storage
    monkeypatch.setattr(storage, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(storage, "_user_dir", lambda u: data / "sessions" / u)
    rows = {r["session_prefix"]: r for r in storage.list_bundles("u")}
    assert rows[SID[:8]]["project_path"] == "${PROJECTS}/code-servers-ws"


def test_cwd_across_read_chunks_and_far_in(tmp_path):
    data = tmp_path / "data"
    real = "D:\\workspaces\\code-servers-ws"
    for pad in (fpp.CHUNK - 300, fpp.CHUNK - 40, 3 * fpp.CHUNK + 7):
        f = put(data, "s", f"{SID}_20261201-{pad:06d}.bundle.gz",
                bundle(["C:\\tmp\\scratch", real], "D--workspaces-code-servers-ws", pad=pad), {})
        cwds, pp = fpp.scan_bundle(f)
        assert cwds == ["C:\\tmp\\scratch", real] and pp.endswith("D--workspaces-code-servers-ws"), pad


def test_correct_client_path_is_kept(tmp_path):
    """A raw path the client sent that already matches the project folder is not replaced by a ${...} form."""
    data = tmp_path / "data"
    f = put(data, "code-servers-ws", f"{SID}_20261201-000000.bundle.gz",
            bundle(["${PROJECTS}/code-servers-ws"], "D--workspaces-code-servers-ws"),
            {"project_path": "D:\\workspaces\\code-servers-ws"})
    s = fpp.run(data, None, apply=True, move_folder=True, out=quiet)
    assert s["fixed"] == 0 and s["unchanged"] == 1 and s["moved"] == 0
    assert json.loads((f.parent / (f.name + ".meta.json")).read_text())["project_path"] == "D:\\workspaces\\code-servers-ws"


def test_set_var_turns_a_normalized_path_into_the_real_one(tmp_path):
    assert fpp.expand("${PROJECTS}/code-servers-ws", {"PROJECTS": "D:\\workspaces"}) == "D:\\workspaces\\code-servers-ws"
    assert fpp.expand("${PROJECTS}/a/b", {"PROJECTS": "D:\\workspaces\\"}) == "D:\\workspaces\\a\\b"
    assert fpp.expand("${PROJECTS}/a", {"PROJECTS": "/home/u/ws"}) == "/home/u/ws/a"
    assert fpp.expand("${HOME}/a", {"PROJECTS": "D:\\x"}) == "${HOME}/a"                    # other variable: kept
    assert fpp.expand("/plain/path", {"PROJECTS": "D:\\x"}) == "/plain/path"

    data = tmp_path / "data"
    f = put(data, "scratch-2026-09-17-52ea96", f"{SID}_20261201-000000.bundle.gz",
            bundle(["C:\\Users\\u\\scratch-2026-09-17-52ea96", "${PROJECTS}/code-servers-ws"],
                   "D--workspaces-code-servers-ws"),
            {"project_path": "C:\\Users\\u\\scratch-2026-09-17-52ea96"})
    lines = []
    s = fpp.run(data, None, apply=False, move_folder=True, out=lines.append, variables={"PROJECTS": "D:\\workspaces"})
    assert s["fixed"] == 1 and s["moved"] == 1
    assert any("-> D:\\workspaces\\code-servers-ws" in l for l in lines)
    fpp.run(data, None, apply=True, move_folder=True, out=quiet, variables={"PROJECTS": "D:\\workspaces"})
    meta = json.loads((data / "sessions/u/code-servers-ws" / (f.name + ".meta.json")).read_text())
    assert meta["project_path"] == "D:\\workspaces\\code-servers-ws"


def test_cli_rejects_a_bad_set_var(tmp_path):
    import pytest
    with pytest.raises(SystemExit):
        fpp.main([str(tmp_path), "--all", "--set-var", "projects=D:\\x"])
    with pytest.raises(SystemExit):
        fpp.main([str(tmp_path), "--all", "--set-var", "PROJECTS"])

"""Push / list / download / metadata / retention / folders / delete."""
import gzip
import json
import os

from conftest import DATA_DIR
from server import storage

SID = "aaaaaaaa-1111-2222-3333-444455556666"


def bundle(cwd="/home/u/projx", text="hello"):
    d = {"version": "1.1.0", "session": {"sessionId": SID, "messages": [
        {"type": "user", "cwd": cwd, "message": {"content": text}}]}}
    return gzip.compress(json.dumps(d, indent=2).encode())


def push(client, h, project, ts, data=None, **meta):
    return client.post("/api/sessions/push", headers=h,
                       data={"project": project, "filename": f"{SID}_{ts}.bundle.gz", **meta},
                       files={"file": ("x", bundle() if data is None else data, "application/octet-stream")})


def test_metadata_roundtrip_and_old_clients(client, make_user):
    bob = make_user("bob")
    assert push(client, bob, "p", "20260101-000001").status_code == 200        # old client: no metadata
    assert not list(DATA_DIR.rglob("*.meta.json"))
    r = push(client, bob, "p", "20260101-000002", device="laptop", session_name="Fix\nlogin " + "y" * 500,
             session_id=SID, client_version="0.7.0", evil="x")
    assert r.status_code == 200 and r.json()["device"] == "laptop"
    meta = json.loads(next(DATA_DIR.rglob("*.meta.json")).read_text())
    assert meta["session_name"].startswith("Fix login") and len(meta["session_name"]) == 200
    assert meta["client_version"] == "0.7.0" and "evil" not in meta
    rows = {b["filename"]: b for b in client.get("/api/sessions", headers=bob).json()["bundles"]}
    assert len(rows) == 2
    new = rows[f"{SID}_20260101-000002.bundle.gz"]
    assert new["device"] == "laptop" and new["session_id"] == SID


def test_streaming_size_limit_and_no_partials(client, make_user):
    bob = make_user("bob")
    assert push(client, bob, "p", "20260101-000001", data=os.urandom(1_500_000)).status_code == 200
    assert push(client, bob, "p", "20260101-000002", data=os.urandom(2_200_000)).status_code == 413
    assert push(client, bob, "p", "20260101-000003", data=b"").status_code == 400
    assert not [p for p in DATA_DIR.rglob("*") if p.name.startswith(".upload-")]
    assert not list(DATA_DIR.rglob("*20260101-000002*"))


def test_retention_keeps_newest_three(client, make_user):
    bob = make_user("bob")
    for i in range(1, 7):
        push(client, bob, "p", f"20260101-00000{i}", device="d")
    v = client.get(f"/api/sessions/{SID[:8]}/versions", headers=bob).json()["versions"]
    assert sorted(x["filename"][37:52] for x in v) == ["20260101-000004", "20260101-000005", "20260101-000006"]
    for meta in DATA_DIR.rglob("*.meta.json"):
        assert meta.with_name(meta.name[:-len(".meta.json")]).exists()


def test_one_folder_per_session(client, make_user):
    bob = make_user("bob")
    push(client, bob, "projx", "20260101-000001")
    push(client, bob, "-home-u-projx", "20260101-000002")          # legacy encoded name -> existing folder
    assert {p.parent.name for p in (DATA_DIR / "sessions/bob").rglob("*.bundle.gz")} == {"projx"}
    push(client, bob, "renamed", "20260101-000003")                 # readable name wins, versions move
    assert {p.parent.name for p in (DATA_DIR / "sessions/bob").rglob("*.bundle.gz")} == {"renamed"}


def test_migration_merges_and_renames_legacy_folders():
    base = DATA_DIR / "sessions" / "bob"
    legacy = base / "-home-code-workspaces-legacy"
    legacy.mkdir(parents=True)
    (legacy / "cccccccc-0000-0000-0000-000000000000_20260101-000000.bundle.gz").write_bytes(
        bundle(cwd="${HOME}/code/workspaces/legacy-proj"))
    (base / "-home-x-split").mkdir()
    (base / "-home-x-split" / "dddddddd-0000-0000-0000-000000000000_20260101-000000.bundle.gz").write_bytes(b"x")
    (base / "split").mkdir()
    (base / "split" / "dddddddd-0000-0000-0000-000000000000_20260102-000000.bundle.gz").write_bytes(b"y")
    assert storage.migrate_session_folders() == 2
    assert (base / "legacy-proj").is_dir() and not legacy.exists()
    assert len(list((base / "split").glob("dddddddd*"))) == 2


def test_delete_version_session_and_admin(client, make_user, admin_headers):
    bob, eve = make_user("bob"), make_user("eve")
    push(client, bob, "p", "20260101-000001")
    push(client, bob, "p", "20260101-000002")
    fn = f"{SID}_20260101-000001.bundle.gz"
    assert client.delete(f"/api/sessions/{SID[:8]}", headers=bob, params={"filename": fn}).json()["deleted"] == 1
    assert client.delete("/api/sessions/aaaa", headers=bob).status_code == 400
    assert client.delete(f"/api/sessions/{SID[:8]}", headers=bob,
                         params={"filename": "bbbbbbbb_x.bundle.gz"}).status_code == 400
    push(client, eve, "p", "20260101-000003")
    assert client.delete(f"/api/admin/sessions/eve/{SID[:8]}", headers=bob).status_code == 403
    assert client.delete(f"/api/admin/sessions/eve/{SID[:8]}", headers=admin_headers).json()["deleted"] == 1
    assert client.delete(f"/api/sessions/{SID[:8]}", headers=bob).json()["deleted"] == 1
    assert not list(DATA_DIR.rglob("*.meta.json"))


def test_memory_roundtrip_per_user(client, make_user):
    bob, eve = make_user("bob"), make_user("eve")
    assert client.post("/api/memory/proj", headers=bob, json={"files": {"MEMORY.md": "- a"}}).json()["files"] == 1
    assert client.get("/api/memory/proj", headers=bob).json()["files"] == {"MEMORY.md": "- a"}
    assert client.get("/api/memory/proj", headers=eve).json()["files"] == {}


def test_sharing_context_reads_user_prompts(client, make_user):
    bob, eve = make_user("bob"), make_user("eve")
    push(client, bob, "p", "20260101-000001", data=bundle(text="Fix the login bug please"))
    sid = client.post("/api/sharing/share", headers=bob,
                      data={"session_prefix": SID[:8], "project": "p", "share_with": "eve"}).json()["share_id"]
    out = client.post(f"/api/sharing/{sid}/apply", headers=eve).json()["claude_md_content"]
    assert "Fix the login bug please" in out


def test_project_path_sent_and_backfilled(client, make_user):
    """0.8.6: original working folder per version — sent by new clients, read once from old bundles."""
    bob = make_user("bob")
    push(client, bob, "p", "20260101-000001", data=bundle(cwd="/home/u/old proj"))           # old client
    push(client, bob, "p", "20260101-000002", project_path="/home/u/My  Proj\n", device="lap")
    enc = client.post("/api/sessions/push", headers=bob,
                      data={"project": "p", "filename": f"{SID}_20260101-000003.bundle.gz.enc"},
                      files={"file": ("x", b"ENCRYPTED", "application/octet-stream")})
    assert enc.status_code == 200
    rows = {b["filename"][37:52]: b for b in client.get("/api/sessions", headers=bob).json()["bundles"]}
    assert rows["20260101-000001"]["project_path"] == "/home/u/old proj"
    assert rows["20260101-000002"]["project_path"] == "/home/u/My  Proj"   # spaces kept, newline dropped
    assert rows["20260101-000003"]["project_path"] == ""                   # encrypted: unknown
    # The scan result is cached in the sidecar (not rescanned on every list)
    old = next(p for p in DATA_DIR.rglob("*000001.bundle.gz.meta.json"))
    cached = json.loads(old.read_text())
    assert cached["project_path"] == "/home/u/old proj" and cached["project_path_scanned"] == "64MB"
    old.write_text(json.dumps({**cached, "project_path": "/cached"}))
    rows = {b["filename"][37:52]: b for b in client.get("/api/sessions", headers=bob).json()["bundles"]}
    assert rows["20260101-000001"]["project_path"] == "/cached"


def test_scan_project_path_unescapes_windows_paths(tmp_path):
    f = tmp_path / f"{SID}_20260101-000001.bundle.gz"
    f.write_bytes(bundle(cwd="C:\\Users\\u\\proj"))
    assert storage.scan_project_path(f) == "C:\\Users\\u\\proj"


def test_scan_project_path_far_in_and_across_chunks(tmp_path):
    """The first cwd may come after tens of MB (big file-history entries) and span two read chunks."""
    f = tmp_path / f"{SID}_20260101-000001.bundle.gz"
    pad = 1024 * 1024 - 19          # '"cwd"' starts 5 bytes before the 6 MB chunk border
    head = '{"x": "' + "a" * pad + '", "cwd": "/home/u/far away"}'
    body = ("[" + '"' + "b" * (5 * 1024 * 1024) + '",' + head + "]").encode()
    assert body.index(b'"cwd"') == 6 * 1024 * 1024 - 5
    f.write_bytes(gzip.compress(body))
    assert storage.scan_project_path(f) == "/home/u/far away"


def test_project_path_rescanned_when_the_scan_limit_grew(client, make_user):
    bob = make_user("bob")
    push(client, bob, "p", "20260101-000001", data=bundle(cwd="/home/u/late"))
    side = DATA_DIR / "sessions" / "bob" / "p" / f"{SID}_20260101-000001.bundle.gz.meta.json"
    side.write_text(json.dumps({"project_path": "", "project_path_scanned": "1"}))   # missed by an older scan
    assert client.get("/api/sessions", headers=bob).json()["bundles"][0]["project_path"] == "/home/u/late"

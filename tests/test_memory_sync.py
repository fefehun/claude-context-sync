"""0.9.0 memory check + two-way sync: two machines, never losing a change."""
import sys
from pathlib import Path

from conftest import connect, make_session, run_cli, user

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import memory_sync as ms  # noqa: E402

SA = "aaaaaaaa-0000-0000-0000-00000000000a"
SB = "bbbbbbbb-0000-0000-0000-00000000000b"


def test_plan_three_way():
    h = ms.sha
    local = {"same.md": "x", "mine.md": "new", "theirs.md": "old", "both.md": "L", "new_here.md": "n"}
    remote = {"same.md": h("x"), "mine.md": h("old"), "theirs.md": h("new"), "both.md": h("R"),
              "new_there.md": h("t")}
    base = {"mine.md": h("old"), "theirs.md": h("old"), "both.md": h("B")}
    assert ms.plan_project(local, remote, base) == {
        "same.md": "ok", "mine.md": "up", "theirs.md": "down", "both.md": "conflict",
        "new_here.md": "up", "new_there.md": "down"}
    # deleted here after a sync: not downloaded again
    assert ms.plan_project({}, {"gone.md": h("g")}, {"gone.md": h("g")}) == {"gone.md": "deleted"}
    assert ms.namespace_of("lap top/1") == "lap-top-1" and ms.namespace_of("") == "unknown"
    # no base: a file that differs is a conflict, never an overwrite
    assert ms.plan_project({"a.md": "1"}, {"a.md": h("2")}, {}) == {"a.md": "conflict"}
    # .remote. / hidden files are never synced
    assert ms.plan_project({"a.remote.md": "x", ".h": "y"}, {}, {}) == {}
    assert ms.remote_name("MEMORY.md") == "MEMORY.remote.md"


def mem(home, folder, name, text=None):
    d = home / ".claude" / "projects" / folder / "memory"
    d.mkdir(parents=True, exist_ok=True)
    if text is not None:
        (d / name).write_text(text)
    return d / name


def test_sync_only_uploads_only_synced_projects_and_pull_memory_is_explicit(tmp_path, server_user):
    """0.10.1: upload only, own namespace, only projects with a synced session; Pull Memory adds missing only."""
    url, tok = server_user
    A, B = tmp_path / "A", tmp_path / "B"
    for h, sid in ((A, SA), (B, SB)):
        h.mkdir()
        make_session(h, "-home-u-proj", sid, [user("hi", cwd="/home/u/proj", sid=sid)])
        connect(h, url, tok)
    mem(A, "-home-u-proj", "MEMORY.md", "- developer index")
    mem(A, "-home-u-proj", "dev.md", "d1")
    mem(B, "-home-u-proj", "MEMORY.md", "- integrator index")
    make_session(A, "-home-u-other", "cccccccc-0000-0000-0000-00000000000c", [user("o", cwd="/home/u/other")])
    mem(A, "-home-u-other", "x.md", "never synced project")
    EA, EB = {"CLAUDE_SYNC_DEVICE": "A"}, {"CLAUDE_SYNC_DEVICE": "B"}

    # nothing synced yet on A -> nothing to do (only projects with a synced session)
    assert "0 project(s)" in run_cli(A, "memory-check", env=EA).stdout
    assert "uploaded 0" in run_cli(A, "memory-sync", env=EA).stdout
    # push one session of proj from each machine -> their memory goes up (own namespace)
    assert run_cli(A, "sync-push", "--session", SA, "--compress", env=EA).returncode == 0
    assert run_cli(B, "sync-push", "--session", SB, "--compress", env=EB).returncode == 0
    import requests
    H = {"Authorization": f"Bearer {tok}"}
    get = lambda dev: requests.get(f"{url}/api/memory/proj", headers=H, params={"device": dev}).json()["files"]
    assert get("A") == {"MEMORY.md": "- developer index", "dev.md": "d1"}
    assert get("B") == {"MEMORY.md": "- integrator index"}
    assert requests.get(f"{url}/api/memory/other", headers=H, params={"device": "A"}).json()["files"] == {}
    out = run_cli(A, "memory-check", env=EA).stdout
    assert "Memory: proj | ok | ok 2" in out and "other devices: B" in out and "other |" not in out
    assert "Memory: other" in run_cli(A, "memory-check", "--all-projects", env=EA).stdout

    # a change here -> uploaded; the sync never downloads
    mem(A, "-home-u-proj", "dev.md", "d2")
    assert "uploaded 1" in run_cli(A, "memory-sync", env=EA).stdout and get("A")["dev.md"] == "d2"
    mem(A, "-home-u-proj", "dev.md").unlink()
    r = run_cli(A, "memory-sync", env=EA)
    assert "uploaded 0" in r.stdout and not mem(A, "-home-u-proj", "dev.md").exists()

    # reinstall: state lost, MEMORY.md lost -> the sync does NOT bring it; Pull Memory does (missing only)
    (A / ".claude-context-sync/memory-state.json").unlink()
    mem(A, "-home-u-proj", "MEMORY.md").unlink()
    mem(A, "-home-u-proj", "dev.md", "local, newer")
    r = run_cli(A, "memory-sync", env=EA)
    assert not mem(A, "-home-u-proj", "MEMORY.md").exists() and "not downloaded" in r.stdout, r.stdout
    assert "WOULD DOWN" in run_cli(A, "memory-sync", "--down", "--dry-run", env=EA).stdout
    r = run_cli(A, "memory-sync", "--down", env=EA)
    assert "downloaded 1 missing" in r.stdout, r.stdout
    assert mem(A, "-home-u-proj", "MEMORY.md").read_text() == "- developer index"
    assert mem(A, "-home-u-proj", "dev.md").read_text() == "local, newer"                # never overwritten
    assert not list((A / ".claude/projects/-home-u-proj/memory").glob("*.remote*"))


def test_pull_brings_memory_only_into_a_folder_without_memory(tmp_path, server_user):
    url, tok = server_user
    A, C, D = tmp_path / "A", tmp_path / "C", tmp_path / "D"
    for h in (A, C, D):
        h.mkdir()
        connect(h, url, tok)
    make_session(A, "-home-u-demo", SA, [user("developer", cwd="/home/u/demo", sid=SA)])
    mem(A, "-home-u-demo", "MEMORY.md", "- developer index")
    mem(A, "-home-u-demo", "dev-only.md", "developer note")
    assert run_cli(A, "sync-push", "--session", SA, "--compress", env={"CLAUDE_SYNC_DEVICE": "win"}).returncode == 0
    # C: the folder already has another session's memory -> nothing brought, nothing touched, said so
    make_session(C, "-home-u-demo", SB, [user("integrator", cwd="/home/u/demo", sid=SB)])
    mem(C, "-home-u-demo", "MEMORY.md", "- integrator index")
    r = run_cli(C, "sync-pull", SA[:8], "--project-path", "/home/u/demo", env={"CLAUDE_SYNC_DEVICE": "hyperv"})
    assert r.returncode == 0 and "was NOT brought and nothing was changed" in r.stdout, r.stdout + r.stderr
    assert sorted(p.name for p in (C / ".claude/projects/-home-u-demo/memory").iterdir()) == ["MEMORY.md"]
    assert mem(C, "-home-u-demo", "MEMORY.md").read_text() == "- integrator index"
    # D: no memory there yet -> the session machine's memory is copied
    r = run_cli(D, "sync-pull", SA[:8], "--project-path", "/home/u/demo", env={"CLAUDE_SYNC_DEVICE": "d"})
    assert "2 file(s) from win" in r.stdout, r.stdout
    assert mem(D, "-home-u-demo", "MEMORY.md").read_text() == "- developer index"
    # --memory none: never
    E = tmp_path / "E"; E.mkdir(); connect(E, url, tok)
    r = run_cli(E, "sync-pull", SA[:8], "--project-path", "/home/u/demo", "--memory", "none")
    assert r.returncode == 0 and not (E / ".claude/projects/-home-u-demo/memory").exists()


def test_push_uploads_memory_conflict_aware_and_watch_detects_memory(tmp_path, server_user):
    url, tok = server_user
    h = tmp_path / "H"
    h.mkdir()
    make_session(h, "-home-u-p2", SA, [user("x", cwd="/home/u/p2", sid=SA)])
    mem(h, "-home-u-p2", "MEMORY.md", "pushed with the session")
    connect(h, url, tok)
    assert run_cli(h, "sync-push", "--session", SA, "--compress", env={"CLAUDE_SYNC_DEVICE": "H"}).returncode == 0
    assert "Memory: p2 | ok | ok 1" in run_cli(h, "memory-check", env={"CLAUDE_SYNC_DEVICE": "H"}).stdout
    from src import watcher
    p = str(h / ".claude/projects/-home-u-p2/memory/MEMORY.md")
    assert watcher._get_memory_project_dir(p) == str(h / ".claude/projects/-home-u-p2")
    assert watcher._get_memory_project_dir(p.replace("MEMORY.md", "MEMORY.remote.md")) is None
    assert watcher._get_memory_project_dir(str(h / ".claude/projects/-home-u-p2/x.jsonl")) is None

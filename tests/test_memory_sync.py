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


def test_each_machine_syncs_only_its_own_memory(tmp_path, server_user):
    """0.10.0: two machines with the same folder name never mix or overwrite each other's memory."""
    url, tok = server_user
    A, B = tmp_path / "A", tmp_path / "B"
    for h, sid in ((A, SA), (B, SB)):
        h.mkdir()
        make_session(h, "-home-u-proj", sid, [user("hi", cwd="/home/u/proj", sid=sid)])
        connect(h, url, tok)
    mem(A, "-home-u-proj", "MEMORY.md", "- developer index")
    mem(A, "-home-u-proj", "dev.md", "d1")
    mem(B, "-home-u-proj", "MEMORY.md", "- integrator index")
    mem(A, "-home-u-onlymem", "x.md", "memory without sessions")      # a project with memory only

    out = run_cli(A, "memory-check", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    assert "Memory: proj | local only | ok 0 | up 2" in out
    assert "WOULD UP" in run_cli(A, "memory-sync", "--dry-run", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    r = run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"})
    assert r.returncode == 0 and "uploaded 3" in r.stdout, r.stdout + r.stderr
    r = run_cli(B, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "B"})
    assert "uploaded 1" in r.stdout and "conflict" not in r.stdout, r.stdout     # no conflict: own namespace
    import requests
    H = {"Authorization": f"Bearer {tok}"}
    get = lambda dev: requests.get(f"{url}/api/memory/proj", headers=H, params={"device": dev}).json()["files"]
    assert get("A") == {"MEMORY.md": "- developer index", "dev.md": "d1"}
    assert get("B") == {"MEMORY.md": "- integrator index"}
    # B never gets A's memory by a sync, and A's check shows B as another device
    assert mem(B, "-home-u-proj", "MEMORY.md").read_text() == "- integrator index"
    assert not mem(B, "-home-u-proj", "dev.md").exists()
    assert "other devices: B" in run_cli(A, "memory-check", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    assert "Memory: proj | ok | ok 2" in run_cli(A, "memory-check", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout

    # A changes a file -> up; deletes one -> it is NOT downloaded again; restore after a lost file
    mem(A, "-home-u-proj", "dev.md", "d2")
    assert "uploaded 1" in run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    assert get("A")["dev.md"] == "d2"
    mem(A, "-home-u-proj", "dev.md").unlink()
    assert "downloaded 0" in run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    assert not mem(A, "-home-u-proj", "dev.md").exists()

    # a machine re-installed (state lost): its own memory comes back from its namespace
    (A / ".claude-context-sync/memory-state.json").unlink()
    mem(A, "-home-u-proj", "MEMORY.md").unlink()
    r = run_cli(A, "memory-sync", "--down", env={"CLAUDE_SYNC_DEVICE": "A"})
    assert mem(A, "-home-u-proj", "MEMORY.md").read_text() == "- developer index", r.stdout


def test_pull_brings_the_source_devices_memory_and_never_overwrites(tmp_path, server_user):
    """A pull into a folder that already has memory (another session's) adds only and says so."""
    url, tok = server_user
    A, C = tmp_path / "A", tmp_path / "C"
    A.mkdir(); C.mkdir()
    make_session(A, "-home-u-demo", SA, [user("developer", cwd="/home/u/demo", sid=SA)])
    mem(A, "-home-u-demo", "MEMORY.md", "- developer index")
    mem(A, "-home-u-demo", "dev-only.md", "developer note")
    connect(A, url, tok); connect(C, url, tok)
    assert run_cli(A, "sync-push", "--session", SA, "--compress", env={"CLAUDE_SYNC_DEVICE": "win"}).returncode == 0
    # C already has another session in that folder, with its own memory
    make_session(C, "-home-u-demo", SB, [user("integrator", cwd="/home/u/demo", sid=SB)])
    mem(C, "-home-u-demo", "MEMORY.md", "- integrator index")
    r = run_cli(C, "sync-pull", SA[:8], "--project-path", "/home/u/demo", env={"CLAUDE_SYNC_DEVICE": "hyperv"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already had 1 memory file(s)" in r.stdout and "none was overwritten" in r.stdout, r.stdout
    assert mem(C, "-home-u-demo", "MEMORY.md").read_text() == "- integrator index"          # kept
    assert mem(C, "-home-u-demo", "MEMORY.remote.md").read_text() == "- developer index"     # next to it
    assert mem(C, "-home-u-demo", "dev-only.md").read_text() == "developer note"             # added
    # --memory none leaves the folder alone
    D = tmp_path / "D"; D.mkdir(); connect(D, url, tok)
    r = run_cli(D, "sync-pull", SA[:8], "--project-path", "/home/u/demo", "--memory", "none")
    assert r.returncode == 0 and not (D / ".claude/projects/-home-u-demo/memory").exists()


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

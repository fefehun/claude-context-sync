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


def test_two_machines_check_sync_and_conflict(tmp_path, server_user):
    url, tok = server_user
    A, B = tmp_path / "A", tmp_path / "B"
    for h, sid in ((A, SA), (B, SB)):
        h.mkdir()
        make_session(h, "-home-u-proj", sid, [user("hi", cwd="/home/u/proj", sid=sid)])
        connect(h, url, tok)
    mem(A, "-home-u-proj", "MEMORY.md", "- rule A")
    mem(A, "-home-u-proj", "notes.md", "n1")
    mem(A, "-home-u-onlymem", "x.md", "memory without sessions")      # a project with memory only

    out = run_cli(A, "memory-check").stdout
    assert "Memory: proj | local only | ok 0 | up 2" in out
    r = run_cli(A, "memory-sync", "--dry-run")
    assert "WOULD UP" in r.stdout and run_cli(A, "memory-check").stdout.count("local only") >= 1
    r = run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"})
    assert r.returncode == 0 and "uploaded 3" in r.stdout, r.stdout + r.stderr
    assert "Memory: proj | ok | ok 2" in run_cli(A, "memory-check").stdout

    # B has the project folder (session pulled earlier) but no memory yet -> down
    assert "Memory: proj | differs | ok 0 | up 0 | down 2" in run_cli(B, "memory-check").stdout
    r = run_cli(B, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "B"})
    assert "downloaded 2" in r.stdout, r.stdout + r.stderr
    assert mem(B, "-home-u-proj", "MEMORY.md").read_text() == "- rule A"
    assert "onlymem" not in run_cli(B, "memory-sync").stdout                # no local folder: nothing written
    assert not (B / ".claude/projects/-home-u-onlymem").exists()

    # B changes notes.md -> up; A sees it as down and gets it (A's copy saved first)
    mem(B, "-home-u-proj", "notes.md", "n2 from B")
    assert "uploaded 1" in run_cli(B, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "B"}).stdout
    assert "downloaded 1" in run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"}).stdout
    assert mem(A, "-home-u-proj", "notes.md").read_text() == "n2 from B"
    assert list((A / ".claude-context-sync/memory-backups").rglob("notes.md"))[0].read_text() == "n1"

    # both change MEMORY.md: B first, then A -> conflict, nothing lost
    mem(B, "-home-u-proj", "MEMORY.md", "- rule B")
    run_cli(B, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "B"})
    mem(A, "-home-u-proj", "MEMORY.md", "- rule A2")
    r = run_cli(A, "memory-sync", env={"CLAUDE_SYNC_DEVICE": "A"})
    assert "conflict" in r.stdout and "both versions kept" in r.stdout, r.stdout
    assert mem(A, "-home-u-proj", "MEMORY.md").read_text() == "- rule A2"              # A's own version stays
    assert mem(A, "-home-u-proj", "MEMORY.remote.md").read_text() == "- rule B"        # B's next to it
    import requests
    srv = requests.get(f"{url}/api/memory/proj", headers={"Authorization": f"Bearer {tok}"}).json()["files"]
    assert srv["MEMORY.md"] == "- rule B"                                             # server not overwritten
    assert any(k.startswith("MEMORY.conflict-A-") and v == "- rule A2" for k, v in srv.items())


def test_push_uploads_memory_conflict_aware_and_watch_detects_memory(tmp_path, server_user):
    url, tok = server_user
    h = tmp_path / "H"
    h.mkdir()
    make_session(h, "-home-u-p2", SA, [user("x", cwd="/home/u/p2", sid=SA)])
    mem(h, "-home-u-p2", "MEMORY.md", "pushed with the session")
    connect(h, url, tok)
    assert run_cli(h, "sync-push", "--session", SA, "--compress").returncode == 0
    assert "Memory: p2 | ok | ok 1" in run_cli(h, "memory-check").stdout
    from src import watcher
    p = str(h / ".claude/projects/-home-u-p2/memory/MEMORY.md")
    assert watcher._get_memory_project_dir(p) == str(h / ".claude/projects/-home-u-p2")
    assert watcher._get_memory_project_dir(p.replace("MEMORY.md", "MEMORY.remote.md")) is None
    assert watcher._get_memory_project_dir(str(h / ".claude/projects/-home-u-p2/x.jsonl")) is None

"""CLI against a real server: bulk push, names, skip-unchanged, pull safety, copy, memory, delete."""
import requests

from conftest import connect, make_session, run_cli, user

SID1 = "11111111-0000-0000-0000-000000000001"
SID2 = "22222222-0000-0000-0000-000000000002"


def bundles(url, token):
    return requests.get(f"{url}/api/sessions", headers={"Authorization": f"Bearer {token}"}).json()["bundles"]


def test_bulk_push_names_and_skip_unchanged(home, server_user):
    url, tok = server_user
    make_session(home, "-home-u-alpha", SID1, [user("<local-command-caveat>x</local-command-caveat>", cwd="/home/u/alpha"),
                                              {"type": "custom-title", "customTitle": "Alpha one"}])
    make_session(home, "-home-u-beta", SID2, [user("Real prompt beta", cwd="/home/u/beta")])
    connect(home, url, tok)
    r = run_cli(home, "sync-push", "--all-projects", "--compress", env={"CLAUDE_SYNC_DEVICE": "dev1"})
    assert r.returncode == 0 and "pushed: 2, unchanged: 0, failed: 0" in r.stdout
    assert "synced to Git" not in r.stdout
    rows = {b["session_prefix"]: b for b in bundles(url, tok)}
    assert rows["11111111"]["session_name"] == "Alpha one" and rows["11111111"]["device"] == "dev1"
    assert rows["11111111"]["project"] == "alpha" and rows["22222222"]["project"] == "beta"
    assert rows["22222222"]["client_version"]
    assert rows["11111111"]["project_path"] == "/home/u/alpha"          # 0.8.6: original folder
    listing = run_cli(home, "sync-list").stdout
    assert "alpha  [dev1]  |  Alpha one" in listing
    assert "    path: /home/u/alpha" in listing
    r = run_cli(home, "sync-push", "--all-projects", "--compress")
    assert "pushed: 0, unchanged: 2" in r.stdout
    r = run_cli(home, "sync-push", "--session", SID1, "--compress", "--if-changed")
    assert "unchanged" in r.stdout
    local = run_cli(home, "list").stdout
    assert "Name: Alpha one" in local and "Project name: alpha" in local


def test_pull_never_overwrites_by_default_and_copy(home, tmp_path, server_user):
    url, tok = server_user
    a = home
    make_session(a, "-home-u-p", SID1, [user("Original", cwd="/home/u/p", sid=SID1),
                                       {"type": "custom-title", "customTitle": "Seven", "sessionId": SID1}])
    mem = a / ".claude/projects/-home-u-p/memory"
    mem.mkdir()
    (mem / "MEMORY.md").write_text("- rule A")
    (mem / "same.md").write_text("same")
    sub = a / ".claude/projects/-home-u-p" / SID1 / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text('{"type":"user"}\n')
    connect(a, url, tok)
    assert run_cli(a, "sync-push", "--session", SID1, "--compress", "--with-subagents",
                   env={"CLAUDE_SYNC_DEVICE": "devA"}).returncode == 0

    b = tmp_path / "homeB"
    b.mkdir()
    work = tmp_path / "w"
    work.mkdir()
    local = make_session(b, "-other", SID1, [user("LOCAL B", sid=SID1)])
    bmem = b / ".claude/projects" / str(work).replace("/", "-") / "memory"
    bmem.mkdir(parents=True)
    (bmem / "MEMORY.md").write_text("- rule B")
    (bmem / "same.md").write_text("same")
    connect(b, url, tok)
    r = run_cli(b, "sync-pull", "11111111", "--no-overwrite", "--project-path", work)
    assert r.returncode == 3 and "already exists locally" in r.stderr
    assert "LOCAL B" in local.read_text()

    r = run_cli(b, "sync-pull", "11111111", "--as-copy", "--copy-label", "devA", "--project-path", work)
    assert r.returncode == 0, r.stdout + r.stderr
    proj = b / ".claude/projects" / str(work).replace("/", "-")
    copies = [f for f in proj.glob("*.jsonl") if f.stem != SID1]
    assert len(copies) == 1 and "Seven (devA)" in copies[0].read_text()
    assert "LOCAL B" in local.read_text()
    assert (proj / copies[0].stem / "subagents" / "agent-1.jsonl").exists()
    assert (bmem / "MEMORY.md").read_text() == "- rule B"                  # local memory kept
    assert not (bmem / "MEMORY.remote.md").exists()                     # 0.10.1: folder had memory -> nothing brought
    assert not (bmem / "same.remote.md").exists()


def test_delete_and_clear(home, server_user):
    url, tok = server_user
    make_session(home, "-home-u-d", SID2, [user("x", cwd="/home/u/d")])
    connect(home, url, tok)
    run_cli(home, "sync-push", "--session", SID2, "--compress", check=True)
    assert run_cli(home, "sync-delete", "2222", "--yes").returncode != 0           # too short
    r = run_cli(home, "sync-delete", "22222222", "--yes")
    assert r.returncode == 0 and "Deleted 1" in r.stdout and not bundles(url, tok)
    run_cli(home, "server-url", "--clear", check=True)
    assert "No server URL" in run_cli(home, "server-url").stdout


def test_list_reports_size_and_sync_state(home, server_user):
    """0.8.4: `list` prints Size and the sync state vs. this machine's last push/pull (no network)."""
    import re
    url, tok = server_user
    f = make_session(home, "-home-u-s", SID1, [user("Status", cwd="/home/u/s", sid=SID1)])
    connect(home, url, tok)

    def sync_line():
        out = run_cli(home, "list").stdout
        assert f"Size: {f.stat().st_size}" in out
        return re.search(r"Sync: (\w+) \| (\S*) \| (\S*)", out).groups()

    assert sync_line()[0] == "never"
    assert run_cli(home, "sync-push", "--session", SID1, "--compress").returncode == 0
    state, filename, at = sync_line()
    assert state == "unchanged" and filename == bundles(url, tok)[0]["filename"] and at
    with open(f, "a") as fh:
        fh.write('{"type":"user","message":{"content":"more"}}\n')
    assert sync_line()[0] == "changed"


def test_only_if_synced_and_local_backup_limit(home, server_user):
    """0.8.8: Auto Sync pushes only sessions synced before; local copies are limited per session."""
    url, tok = server_user
    f1 = make_session(home, "-home-u-a", SID1, [user("A", cwd="/home/u/a", sid=SID1)])
    make_session(home, "-home-u-b", SID2, [user("B", cwd="/home/u/b", sid=SID2)])
    connect(home, url, tok)
    # never synced -> skipped, nothing on the server
    r = run_cli(home, "sync-push", "--session", SID2, "--compress", "--only-if-synced")
    assert r.returncode == 0 and "never pushed or pulled" in r.stdout and bundles(url, tok) == []
    # synced once by hand -> later automatic pushes go through
    assert run_cli(home, "sync-push", "--session", SID1, "--compress").returncode == 0
    backups = home / ".claude-context-sync" / "backups"
    for i in range(3):
        with open(f1, "a") as fh:
            fh.write('{"type":"user","message":{"content":"more %d"}}\n' % i)
        import time
        time.sleep(1.1)                                       # local copies are named per second
        r = run_cli(home, "sync-push", "--session", SID1, "--compress", "--only-if-synced", "--if-changed",
                    env={"CLAUDE_SYNC_KEEP_LOCAL_BACKUPS": "2"})
        assert r.returncode == 0 and "skipped" not in r.stdout and "SUCCESS" in r.stdout, r.stdout + r.stderr
    copies = sorted(p.name for p in backups.rglob(f"{SID1[:8]}_*.bundle.gz"))
    assert len(copies) == 2                                    # only the newest two kept
    # without the setting nothing is deleted (previous behaviour)
    with open(f1, "a") as fh:
        fh.write('{"type":"user","message":{"content":"last"}}\n')
    import time
    time.sleep(1.1)
    assert run_cli(home, "sync-push", "--session", SID1, "--compress").returncode == 0
    assert len(list(backups.rglob(f"{SID1[:8]}_*.bundle.gz"))) == 3


def test_watch_defaults_once_a_day_and_only_synced_flag(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    monkeypatch.setenv("HOME", str(tmp_path))
    import src.cli as cli_mod
    from src import watcher
    assert watcher.DEFAULT_MIN_INTERVAL_SECONDS == 86400
    opts = {o.name: o for o in cli_mod.watch.params}
    assert opts["min_interval_minutes"].default == 1440.0 and "only_synced" in opts
    seen = []
    orig = watcher.subprocess.run
    watcher.subprocess.run = lambda args, **k: seen.append(args) or type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    try:
        watcher._push_session("s1", None, only_synced=True)
        watcher._push_session("s2", None)
    finally:
        watcher.subprocess.run = orig
    assert "--only-if-synced" in seen[0] and "--only-if-synced" not in seen[1]

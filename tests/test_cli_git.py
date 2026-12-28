"""Git mode, hooks, config persistence, watcher throttling, upstream compatibility."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import GIT_ENV, REPO, make_session, run_cli, user

SID = "097f3474-8974-4405-98c0-b70d4bf920d5"


def clone(remote, dest):
    subprocess.run(["git", "clone", "-q", remote, str(dest)], check=True, capture_output=True)
    return dest


def test_git_push_list_pull_memory_delete(home, tmp_path, git_remote):
    make_session(home, "-home-u-projA", SID, [user("Fix the login bug", cwd="/home/u/projA"),
                                             {"type": "custom-title", "customTitle": "Login bug fix"}])
    mem = home / ".claude/projects/-home-u-projA/memory"
    mem.mkdir()
    (mem / "MEMORY.md").write_text("- rule")
    r = run_cli(home, "sync-push", SID, "--repo", git_remote, "--compress", env={"CLAUDE_SYNC_DEVICE": "laptop"})
    assert "SUCCESS" in r.stdout, r.stdout + r.stderr
    insp = clone(git_remote, tmp_path / "insp")
    meta = json.loads(next((insp / "projA").glob("*.meta.json")).read_text())
    assert meta["device"] == "laptop" and meta["session_name"] == "Login bug fix" and meta["client_version"]
    assert meta["project_path"] == "/home/u/projA"      # 0.8.6: original folder, git parity
    subject = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=insp, capture_output=True, text=True).stdout
    body = subprocess.run(["git", "log", "-1", "--format=%b"], cwd=insp, capture_output=True, text=True).stdout
    log_all = subprocess.run(["git", "log", "--format=%s"], cwd=insp, capture_output=True, text=True).stdout
    assert any(l.startswith("sync: session 097f3474 | ") for l in log_all.splitlines())
    assert (insp / "_memory" / "projA" / ".devices" / "laptop" / "MEMORY.md").exists()   # 0.10.0: per device
    listing = run_cli(home, "sync-list", "--repo", git_remote).stdout
    assert "Found 1 bundle" in listing and "[laptop]" in listing and "Login bug fix" in listing
    assert "— projA" in listing
    assert "    path: /home/u/projA" in listing

    other = tmp_path / "homeB"
    other.mkdir()
    r = run_cli(other, "sync-pull", "097f3474", "--repo", git_remote, "--project-path", tmp_path)
    assert "imported successfully" in r.stdout
    assert run_cli(other, "sync-pull", "--all", "--repo", git_remote, "--project-path", tmp_path).returncode == 0

    r = run_cli(home, "sync-delete", "097f3474", "--repo", git_remote, "--yes")
    assert "Deleted 1" in r.stdout
    subprocess.run(["git", "pull", "-q"], cwd=insp, capture_output=True)
    assert not list((insp / "projA").glob("*.bundle.gz")) if (insp / "projA").exists() else True


def test_hooks_no_auto_pull(home):
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "/x/claude-sync sync-pull --latest --auto"}]},
                         {"hooks": [{"type": "command", "command": "echo other-tool"}]}],
        "SessionEnd": [{"hooks": [{"type": "command", "command": "echo keep-me"}]}]}}))
    r = run_cli(home, "hooks-install")
    assert "Removed the old automatic pull hook" in r.stdout
    h = json.loads(settings.read_text())["hooks"]
    assert "sync-pull" not in json.dumps(h.get("SessionStart", [])) and "other-tool" in json.dumps(h["SessionStart"])
    assert "keep-me" in json.dumps(h["SessionEnd"]) and "sync-push" in json.dumps(h["SessionEnd"])
    run_cli(home, "hooks-uninstall", check=True)
    s = json.dumps(json.loads(settings.read_text()))
    assert "sync-push" not in s and "keep-me" in s and "other-tool" in s


def test_config_persists_in_user_dir(home):
    run_cli(home, "config", "--device-id", "laptop-x", "--projects-path", str(home), "--set-current", check=True)
    assert "laptop-x * CURRENT" in run_cli(home, "devices").stdout
    assert (home / ".claude-context-sync" / "path_mappings.json").exists()


def test_watcher_idle_and_min_interval(monkeypatch):
    pytest.importorskip("watchdog")
    sys.path.insert(0, str(REPO))
    import src.watcher as w
    pushed = []
    monkeypatch.setattr(w, "_push_session", lambda sid, *a: pushed.append(sid))
    h = w._DebounceHandler(None, debounce_seconds=1, min_interval_seconds=8)

    class E:
        is_directory = False
        src_path = "/x/11111111-1111-1111-1111-111111111111.jsonl"
    h._handle(E()); time.sleep(6.5)
    assert len(pushed) == 1
    h._handle(E()); time.sleep(5.5)
    assert len(pushed) == 1            # idle, but inside the min interval
    time.sleep(6)
    assert len(pushed) == 2            # pending change pushed once the interval passed


@pytest.mark.skipif(not os.environ.get("UPSTREAM_DIR"), reason="set UPSTREAM_DIR to an upstream checkout")
def test_upstream_client_reads_repo_with_metadata(home, tmp_path, git_remote):
    make_session(home, "-home-u-p", SID, [user("x", cwd="/home/u/p")])
    run_cli(home, "sync-push", SID, "--repo", git_remote, "--compress", check=True)
    up = [sys.executable, str(Path(os.environ["UPSTREAM_DIR"]) / "claude-sync.py")]
    other = tmp_path / "up"
    other.mkdir()
    r = run_cli(other, "sync-pull", "097f3474", "--repo", git_remote, "--project-path", tmp_path, cli=up)
    assert "imported successfully" in r.stdout

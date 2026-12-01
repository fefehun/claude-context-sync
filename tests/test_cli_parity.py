"""
The same scenarios in BOTH modes (server and git): every behaviour must match
(0.8.0 parity). Each test gets a `remote` fixture that configures a machine
for either mode.
"""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import connect, make_session, run_cli, user

SID = "abcdef12-0000-0000-0000-000000000001"


@pytest.fixture(params=["server", "git"])
def remote(request, server_user, git_remote):
    """Returns setup(home) -> extra CLI args for the chosen mode."""
    mode = request.param
    url, tok = server_user

    def setup(home: Path):
        if mode == "server":
            connect(home, url, tok)
            return []
        run_cli(home, "repo", git_remote, check=True)
        return []
    setup.mode = mode
    return setup


def machine(tmp_path, name, remote):
    h = tmp_path / name
    h.mkdir()
    remote(h)
    return h


def proj(home, work):
    return home / ".claude" / "projects" / str(work).replace("/", "-")


def test_handoff_workflow_tags_lineage(tmp_path, remote):
    """The user's workflow: A pushes, B pulls + continues + pushes, A tags the start, A continues from B."""
    work = tmp_path / "B-projects" / "Proj"          # B has the same project folder name, elsewhere
    work.mkdir(parents=True)
    a = machine(tmp_path, "A", remote)
    make_session(a, "-home-u-Proj", SID, [user("Start on A", cwd="/home/u/Proj", sid=SID),
                                         {"type": "custom-title", "customTitle": "Handoff", "sessionId": SID}])
    r = run_cli(a, "sync-push", "--session", SID, "--compress", env={"CLAUDE_SYNC_DEVICE": "devA"})
    assert r.returncode == 0, r.stdout + r.stderr
    v1 = r.stdout.split("Bundle pushed: ")[1].split()[0]

    b = machine(tmp_path, "B", remote)
    r = run_cli(b, "sync-pull", SID[:8], "--project-path", work)
    assert r.returncode == 0 and "imported successfully" in r.stdout, r.stdout + r.stderr
    # untouched pulled copy is not re-pushed
    assert "unchanged" in run_cli(b, "sync-push", "--all-projects", "--compress").stdout
    # B continues and pushes: parent = v1, device devB, not diverged
    f = proj(b, work) / f"{SID}.jsonl"
    f.write_text(f.read_text() + json.dumps(user("More on B")) + "\n")
    r = run_cli(b, "sync-push", "--session", SID, "--compress", "--check-divergence", env={"CLAUDE_SYNC_DEVICE": "devB"})
    assert r.returncode == 0 and f"based on: {v1}" in r.stdout, r.stdout + r.stderr
    v2 = r.stdout.split("Bundle pushed: ")[1].split()[0]

    # A tags v1 (the start of B) -> kept
    r = run_cli(a, "sync-tag", SID[:8], "--bundle-file", v1, "--tag", "start of B")
    assert r.returncode == 0 and "Tagged and kept" in r.stdout, r.stdout + r.stderr
    listing = run_cli(a, "sync-list").stdout
    assert "📌 start of B" in listing and f"based on {v1}" in listing and "1 tagged" in listing
    assert "[1] abcdef12 — Proj" in listing                      # readable project name in both modes

    # A pushing its stale copy now would diverge -> exit 4 with --check-divergence
    fa = a / ".claude/projects/-home-u-Proj" / f"{SID}.jsonl"
    fa.write_text(fa.read_text() + json.dumps(user("Stale work on A")) + "\n")
    r = run_cli(a, "sync-push", "--session", SID, "--compress", "--check-divergence", env={"CLAUDE_SYNC_DEVICE": "devA"})
    assert r.returncode == 4 and "DIVERGED" in r.stderr

    # A continues from B's version: save local first (tagged), then overwrite
    r = run_cli(a, "sync-pull", SID[:8], "--save-local-first", "--project-path", "/home/u/Proj")
    assert r.returncode == 0 and "Saved your local state first" in r.stdout, r.stdout + r.stderr
    assert "More on B" in fa.read_text() and "Stale work on A" not in fa.read_text()
    listing = run_cli(a, "sync-list").stdout
    assert "state before overwrite" in listing and listing.count("📌") == 2
    lines = listing.splitlines()
    saved_line = next(l for l in lines if "state before overwrite" in l)
    assert "<- latest" not in saved_line and "(saved before overwrite)" in saved_line
    assert "<- latest" in next(l for l in lines if v2 in l)          # B's version stays the latest
    # A continues (now based on B's version): no false divergence
    fa.write_text(fa.read_text() + json.dumps(user("A continues from B")) + "\n")
    r = run_cli(a, "sync-push", "--session", SID, "--compress", "--check-divergence", env={"CLAUDE_SYNC_DEVICE": "devA"})
    assert r.returncode == 0 and f"based on: {v2}" in r.stdout, r.stdout + r.stderr

    # pull a tagged version as a copy -> title carries the tag
    r = run_cli(b, "sync-pull", SID[:8], "--tag", "start of B", "--as-copy", "--project-path", work)
    assert r.returncode == 0, r.stdout + r.stderr
    copies = [p for p in proj(b, work).glob("*.jsonl") if p.stem != SID]
    assert copies and "Handoff (start of B)" in copies[0].read_text()

    # untag
    assert run_cli(a, "sync-tag", SID[:8], "--bundle-file", v1, "--untag").returncode == 0
    assert "start of B" not in run_cli(a, "sync-list").stdout


def test_pull_latest_and_all_never_overwrite(tmp_path, remote):
    work = tmp_path / "w"
    work.mkdir()
    a = machine(tmp_path, "A", remote)
    f = make_session(a, "-home-u-x", SID, [user("v1", cwd="/home/u/x")])
    run_cli(a, "sync-push", "--session", SID, "--compress", check=True)
    f.write_text(f.read_text() + json.dumps(user("v2 content")) + "\n")
    import time
    time.sleep(1.1)                                    # distinct bundle timestamps
    run_cli(a, "sync-push", "--session", SID, "--compress", check=True)

    b = machine(tmp_path, "B", remote)
    local = make_session(b, "-other", SID, [user("LOCAL B")])
    r = run_cli(b, "sync-pull", "--all", "--project-path", work)
    assert r.returncode == 0 and "skipped 1 existing" in r.stdout and "LOCAL B" in local.read_text()
    r = run_cli(b, "sync-pull", SID[:8], "--project-path", work)
    assert r.returncode == 3 and "LOCAL B" in local.read_text()
    c = machine(tmp_path, "C", remote)
    run_cli(c, "sync-pull", SID[:8], "--project-path", work, check=True)
    assert "v2 content" in (proj(c, work) / f"{SID}.jsonl").read_text()     # latest version


def test_local_backups_in_both_modes(tmp_path, remote):
    a = machine(tmp_path, "A", remote)
    make_session(a, "-home-u-bk", SID, [user("x", cwd="/home/u/bk")])
    run_cli(a, "sync-push", "--session", SID, "--compress", check=True)
    assert list((a / ".claude-context-sync" / "backups" / "bk").glob(f"{SID[:8]}_*.bundle.gz"))


def test_no_silent_fallback_when_server_down(tmp_path, git_remote):
    h = tmp_path / "h"
    h.mkdir()
    run_cli(h, "repo", git_remote, check=True)
    run_cli(h, "server-url", "http://127.0.0.1:9", check=True)
    run_cli(h, "token", "--save", "x" * 30, check=True)
    r = run_cli(h, "sync-list")
    assert r.returncode != 0 and "not reachable" in r.stderr and git_remote not in r.stdout

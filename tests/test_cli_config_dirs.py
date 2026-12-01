"""0.8.1: several Claude config dirs (CLAUDE_CONFIG_DIR / --claude-dir) and the listing cache."""
import json
import os
import time

from conftest import connect, run_cli, user

S1 = "c0ffee01-0000-0000-0000-000000000001"
S2 = "c0ffee02-0000-0000-0000-000000000002"


def session(cfg_dir, project, sid, text):
    d = cfg_dir / "projects" / project
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    f.write_text(json.dumps(user(text, cwd="/home/u/" + project.split("-")[-1])) + "\n")
    return f


def test_separate_dirs_list_push_pull_target(home, tmp_path, server_user):
    url, tok = server_user
    main, alt = tmp_path / ".claude", tmp_path / ".claude-other"
    session(main, "-home-u-alpha", S1, "in main")
    session(alt, "-home-u-beta", S2, "in other")
    dirs = ["--claude-dir", main, "--claude-dir", alt]
    out = run_cli(home, *dirs, "list").stdout
    assert f"Config: {main}" in out and f"Config: {alt}" in out and S1 in out and S2 in out
    connect(home, url, tok)
    r = run_cli(home, *dirs, "sync-push", "--all-projects", "--compress")
    assert "pushed: 2" in r.stdout, r.stdout + r.stderr

    # another machine with two separate dirs: new sessions go to --target-dir
    other = tmp_path / "m2"
    other.mkdir()
    m_main, m_alt = tmp_path / "m2-claude", tmp_path / "m2-claude-other"
    m_main.mkdir()
    m_alt.mkdir()
    connect(other, url, tok)
    r = run_cli(other, "--claude-dir", m_main, "--claude-dir", m_alt, "sync-pull", S2[:8],
                "--target-dir", m_alt, "--project-path", tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert list((m_alt / "projects").glob(f"*/{S2}.jsonl")) and not (m_main / "projects").exists()
    # an existing session stays in its dir (even with another --target-dir)
    r = run_cli(other, "--claude-dir", m_main, "--claude-dir", m_alt, "sync-pull", S2[:8], "--force",
                "--target-dir", m_main, "--project-path", tmp_path)
    assert r.returncode == 0 and not (m_main / "projects").exists()


def test_symlinked_dirs_count_once(home, tmp_path, server_user):
    url, tok = server_user
    main, alter = tmp_path / ".claude", tmp_path / ".claude-alter"
    session(main, "-home-u-shared", S1, "shared")
    alter.mkdir()
    for name in ("projects", "file-history"):
        (main / name).mkdir(exist_ok=True)
        os.symlink(main / name, alter / name)
    dirs = ["--claude-dir", main, "--claude-dir", alter]
    out = run_cli(home, *dirs, "list").stdout
    assert out.count(f"Session ID: {S1}") == 1 and f"Config: {main} (+ {alter})" in out
    assert "(+" in run_cli(home, *dirs, "claude-dirs").stdout
    connect(home, url, tok)
    r = run_cli(home, *dirs, "sync-push", "--all-projects", "--compress")
    assert "pushed: 1" in r.stdout, r.stdout


def test_only_configured_dirs_are_used(home, tmp_path):
    session(home / ".claude", "-home-u-default", S1, "default dir")
    cfg = tmp_path / ".claude-cfg"
    session(cfg, "-home-u-cfg", S2, "config dir")
    # nothing configured -> ~/.claude
    assert S1 in run_cli(home, "list").stdout
    # CLAUDE_CONFIG_DIR, nothing configured -> only it
    out = run_cli(home, "list", env={"CLAUDE_CONFIG_DIR": str(cfg)}).stdout
    assert S2 in out and S1 not in out
    # explicit list -> ONLY the list (neither ~/.claude nor CLAUDE_CONFIG_DIR added)
    other = tmp_path / ".claude-x"
    session(other, "-home-u-x", "c0ffee03-0000-0000-0000-000000000003", "x")
    out = run_cli(home, "list", env={"CLAUDE_SYNC_CLAUDE_DIRS": str(other), "CLAUDE_CONFIG_DIR": str(cfg)}).stdout
    assert "c0ffee03" in out and S1 not in out and S2 not in out


def test_hooks_go_into_every_config_dir(home, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    r = run_cli(home, "--claude-dir", a, "--claude-dir", b, "hooks-install")
    assert r.returncode == 0, r.stdout + r.stderr
    for d in (a, b):
        assert "sync-push" in (d / "settings.json").read_text()
    run_cli(home, "--claude-dir", a, "--claude-dir", b, "hooks-uninstall", check=True)
    for d in (a, b):
        assert "sync-push" not in (d / "settings.json").read_text()


def test_listing_cache_reuses_and_invalidates(home):
    f = session(home / ".claude", "-home-u-cache", S1, "first prompt for cache")
    assert "Name: first prompt for cache" in run_cli(home, "list").stdout
    cache_file = home / ".claude-context-sync" / "cache" / "session-scan.json"
    data = json.loads(cache_file.read_text())
    key = next(iter(data["files"]))
    data["files"][key]["info"]["sessionName"] = "FROM CACHE"
    cache_file.write_text(json.dumps(data))
    assert "Name: FROM CACHE" in run_cli(home, "list").stdout          # unchanged file -> cache used
    time.sleep(0.01)
    f.write_text(f.read_text() + json.dumps(user("more")) + "\n")
    assert "Name: first prompt for cache" in run_cli(home, "list").stdout   # changed file -> rescanned


def test_incremental_scan_of_growing_session(home):
    big = home / ".claude" / "projects" / "-home-u-big"
    big.mkdir(parents=True)
    f = big / f"{S1}.jsonl"
    lines = [json.dumps(user(f"prompt {i} " + "x" * 2000, cwd="/home/u/big")) for i in range(3000)]
    f.write_text("\n".join(lines) + "\n")                       # ~6 MB
    r = run_cli(home, "list")
    assert "Messages: 3000" in r.stdout and "re-read fully" in r.stderr
    # the session keeps growing (active), last line still being written
    with open(f, "a") as fh:
        fh.write(json.dumps(user("new prompt")) + "\n" + '{"type":"user","mess')
    r = run_cli(home, "list")
    assert "Messages: 3001" in r.stdout, r.stdout
    assert "0 re-read fully, 1 read incrementally (0.0 MB)" in r.stderr, r.stderr
    with open(f, "a") as fh:                                       # line completed
        fh.write('age":{"content":"done"}}\n')
    assert "Messages: 3002" in run_cli(home, "list").stdout
    # rewritten (shrunk) file -> full rescan
    f.write_text(json.dumps(user("only one")) + "\n")
    r = run_cli(home, "list")
    assert "Messages: 1" in r.stdout and "1 re-read fully" in r.stderr


def test_index_sessions_get_names_and_stale_entries_are_dropped(home):
    proj = home / ".claude" / "projects" / "-home-u-idx"
    proj.mkdir(parents=True)
    (proj / f"{S1}.jsonl").write_text(json.dumps(user("indexed prompt", cwd="/home/u/idx")) + "\n"
                                      + json.dumps({"type": "custom-title", "customTitle": "Indexed name"}) + "\n")
    (proj / "sessions-index.json").write_text(json.dumps({"entries": [
        {"sessionId": S1, "firstPrompt": "Warmup", "messageCount": 2},
        {"sessionId": S2, "firstPrompt": "gone"}]}))                    # S2 has no .jsonl
    out = run_cli(home, "list").stdout
    assert "Name: Indexed name" in out and "Project name: idx" in out
    assert S2 not in out and "Found 1 session" in out

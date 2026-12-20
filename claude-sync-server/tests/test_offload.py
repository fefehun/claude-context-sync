"""tools/offload-to-drive.sh: older bundles move to Drive and stay readable through a symlink.

Needs the rclone binary (skipped without it). Drive is simulated with an rclone
local remote whose folder also acts as the FUSE mount.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "offload-to-drive.sh"
pytestmark = pytest.mark.skipif(shutil.which("rclone") is None, reason="rclone not installed")


def run(tmp, *args):
    env = {**os.environ, "DATA_DIR": str(tmp / "data"), "MOUNT_DIR": str(tmp / "remote"),
           "REMOTE": f":local:{tmp / 'remote'}/", "OFFLOAD_TEST_NO_FUSE": "1", "VISIBLE_TIMEOUT": "5"}
    r = subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True)
    return r


def make(tmp):
    d = tmp / "data" / "sessions" / "u" / "p"
    d.mkdir(parents=True)
    (tmp / "remote").mkdir()
    old, new = d / "aaaaaaaa-1_20261101-000000.bundle.gz", d / "aaaaaaaa-1_20261219-000000.bundle.gz"
    old.write_bytes(os.urandom(300_000))
    new.write_bytes(b"NEW")
    (d / (old.name + ".meta.json")).write_text('{"device": "x"}')
    (d / ".upload-123").write_bytes(b"partial")
    ten_days = time.time() - 10 * 86400
    for p in (old, d / (old.name + ".meta.json"), d / ".upload-123"):
        os.utime(p, (ten_days, ten_days))
    return d, old, new


def test_dry_run_changes_nothing(tmp_path):
    d, old, new = make(tmp_path)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "WOULD MOVE  sessions/u/p/" + old.name in r.stdout and new.name not in r.stdout
    assert not old.is_symlink() and not any((tmp_path / "remote").iterdir())


def test_apply_moves_old_bundles_verified_and_keeps_them_readable(tmp_path):
    d, old, new = make(tmp_path)
    content, mtime = old.read_bytes(), old.stat().st_mtime
    r = run(tmp_path, "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    summary = json.loads(r.stdout.strip().splitlines()[-1].split("SUMMARY ", 1)[1])
    assert summary["moved"] == 1 and summary["failed"] == 0 and summary["applied"] is True
    assert old.is_symlink() and os.readlink(old) == str(tmp_path / "remote" / "sessions/u/p" / old.name)
    assert old.read_bytes() == content                           # same bytes through the link
    assert abs(old.stat().st_mtime - mtime) < 2                  # modification time kept (server lists it)
    assert not new.is_symlink() and new.read_bytes() == b"NEW"   # newer than 7 days: stays local
    assert not (d / (old.name + ".meta.json")).is_symlink()      # sidecars stay local
    assert (d / ".upload-123").exists() and not any(p.name.startswith(".offload-") for p in d.iterdir())
    again = run(tmp_path, "--apply")                             # idempotent: links are not moved again
    assert '"candidates": 0' in again.stdout


def test_server_lists_and_serves_an_offloaded_bundle(tmp_path, monkeypatch, client, make_user):
    from server import storage
    bob = make_user("bob")
    sid = "bbbbbbbb-0000-0000-0000-000000000000"
    data = Path(storage.DATA_DIR)
    d = data / "sessions" / "bob" / "p"
    d.mkdir(parents=True)
    drive = tmp_path / "drive"
    drive.mkdir()
    (drive / f"{sid}_20261101-000000.bundle.gz").write_bytes(b"BUNDLE")
    (d / f"{sid}_20261101-000000.bundle.gz").symlink_to(drive / f"{sid}_20261101-000000.bundle.gz")
    rows = client.get("/api/sessions", headers=bob).json()["bundles"]
    assert [r["filename"] for r in rows] == [f"{sid}_20261101-000000.bundle.gz"] and rows[0]["size"] == 6
    r = client.get(f"/api/sessions/{sid[:8]}", headers=bob, params={"filename": rows[0]["filename"]})
    assert r.status_code == 200 and r.content == b"BUNDLE"


def test_minutes_age_moves_recent_bundles_too(tmp_path):
    d, old, new = make(tmp_path)
    five_min = time.time() - 300
    os.utime(new, (five_min, five_min))
    r = run(tmp_path, "--apply", "--min-age-minutes", "2")
    assert r.returncode == 0, r.stdout + r.stderr
    assert old.is_symlink() and new.is_symlink() and new.read_bytes() == b"NEW"
    assert '"min_age": "2m"' in r.stdout
    fresh = d / "aaaaaaaa-1_20261220-000000.bundle.gz"
    fresh.write_bytes(b"JUST UPLOADED")                          # younger than 2 minutes: stays local
    r = run(tmp_path, "--apply", "--min-age-minutes", "2")
    assert '"candidates": 0' in r.stdout and not fresh.is_symlink()


def test_loop_mode_keeps_moving_new_bundles(tmp_path):
    d, old, new = make(tmp_path)
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "MOUNT_DIR": str(tmp_path / "remote"),
           "REMOTE": f":local:{tmp_path / 'remote'}/", "OFFLOAD_TEST_NO_FUSE": "1", "VISIBLE_TIMEOUT": "5"}
    p = subprocess.Popen(["sh", str(SCRIPT), "--apply", "--min-age-minutes", "0", "--loop", "1"],
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not (old.is_symlink() and new.is_symlink()):
            time.sleep(0.5)
        assert old.is_symlink() and new.is_symlink()
        later = d / "aaaaaaaa-1_20261220-120000.bundle.gz"       # a new upload while the service runs
        later.write_bytes(b"LATER")
        os.utime(later, (time.time() - 120, time.time() - 120))
        deadline = time.time() + 20
        while time.time() < deadline and not later.is_symlink():
            time.sleep(0.5)
        assert later.is_symlink() and later.read_bytes() == b"LATER"
    finally:
        p.terminate()
        out = p.communicate(timeout=10)[0]
    assert "service mode" in out and "FAILED" not in out

"""Bootstrap, manage CLI and the admin dashboard."""
import os
import subprocess
import sys
from pathlib import Path

from server import auth

SERVER_ROOT = Path(__file__).resolve().parent.parent


def _run(code, env):
    return subprocess.run([sys.executable, "-c", code], env={**os.environ, **env, "PYTHONPATH": str(SERVER_ROOT)},
                          capture_output=True, text=True)


def test_bootstrap_admin(tmp_path):
    env = {"SYNC_DATA_DIR": str(tmp_path / "a")}
    assert "None" in _run("from server import auth; print(auth.bootstrap_admin())", env).stdout
    env = {"SYNC_DATA_DIR": str(tmp_path / "b"), "SYNC_ADMIN_USER": "root", "SYNC_ADMIN_TOKEN": "T" * 32}
    out = _run("from server import auth; auth.bootstrap_admin(); print(auth._resolve_user('" + "T" * 32 + "'));"
               "print(auth.bootstrap_admin())", env).stdout
    assert "('root', True)" in out and out.strip().endswith("None")      # second start is a no-op
    env = {"SYNC_DATA_DIR": str(tmp_path / "c"), "SYNC_ADMIN_USER": "x", "SYNC_ADMIN_TOKEN": "short"}
    assert _run("from server import auth; auth.bootstrap_admin()", env).returncode != 0


def test_manage_cli(tmp_path):
    env = {**os.environ, "SYNC_DATA_DIR": str(tmp_path), "PYTHONPATH": str(SERVER_ROOT)}
    m = lambda *a: subprocess.run([sys.executable, "-m", "server.manage", *a], env=env,
                                  capture_output=True, text=True, cwd=SERVER_ROOT)
    assert m("create-user", "alice", "--admin").returncode == 0
    assert m("create-user", "alice").returncode == 1
    assert m("create-user", "../x").returncode == 1
    assert "alice" in m("list-users").stdout
    assert m("delete-user", "alice").returncode == 0


def test_dashboard_pages_and_delete(client, make_user):
    admin = auth.generate_token("admin", is_admin=True)
    bob = make_user("bob")
    for prefix, dev, name in [("aaaaaaaa", "laptop", "Login <b>bug</b>"), ("bbbbbbbb", "desktop", "Other")]:
        client.post("/api/sessions/push", headers=bob,
                    data={"project": "proj", "filename": f"{prefix}-0000-0000-0000-000000000000_1.bundle.gz",
                          "device": dev, "session_name": name},
                    files={"file": ("x", b"B", "application/octet-stream")})
    assert client.get("/admin/sessions", follow_redirects=False).status_code == 302
    client.cookies.set("admin_token", admin)
    h = client.get("/admin/sessions").text
    assert "Sessions (2)" in h and "Login &lt;b&gt;bug&lt;/b&gt;" in h and "<b>bug</b>" not in h
    assert "Sessions (1)" in client.get("/admin/sessions?device=desktop").text
    assert "Sessions (1)" in client.get("/admin/sessions?q=login").text
    assert "laptop" in client.get("/admin/devices").text
    r = client.post("/admin/sessions/delete", data={"username": "bob", "prefix": "aaaaaaaa-0000-0000-0000-000000000000",
                                                    "back": "https://evil"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/admin/sessions")
    assert "Sessions (1)" in client.get("/admin/sessions").text


def test_dashboard_backup_status(client, tmp_path, monkeypatch):
    """The NAS backup status (a file written by the backup container) is shown on the dashboard."""
    import json
    from datetime import datetime, timedelta
    from server import dashboard
    client.cookies.set("admin_token", auth.generate_token("admin", is_admin=True))
    monkeypatch.setattr(dashboard, "BACKUP_STATUS_FILE", "")
    assert "NAS Backup" not in client.get("/admin/").text                 # not configured: no section
    f = tmp_path / "status.json"
    monkeypatch.setattr(dashboard, "BACKUP_STATUS_FILE", str(f))
    assert "No backup has run yet" in client.get("/admin/").text
    now = datetime.now()
    ok = {"ok": True, "day": "2026-12-03", "finished": now.isoformat(timespec="seconds"), "seconds": 9.2,
          "files": 1424, "sent_files": 0, "linked_files": 1424, "backup_bytes": 3 * 1024 ** 3,
          "kept_days": ["2026-12-03"], "share_free_bytes": 10 ** 12}
    f.write_text(json.dumps(ok))
    h = client.get("/admin/").text
    assert "2026-12-03" in h and "3.0 GB" not in h and ">3.0<" in h.replace(" ", "") and "failed" not in h
    f.write_text(json.dumps({**ok, "finished": (now - timedelta(hours=40)).isoformat(timespec="seconds")}))
    assert "Last backup is 40 hours old" in client.get("/admin/").text
    f.write_text(json.dumps({"ok": False, "finished": now.isoformat(), "error": "OSError: NAS unreachable"}))
    assert "Backup failed: OSError: NAS unreachable" in client.get("/admin/").text
    aware = datetime.now().astimezone() - timedelta(hours=2)          # time zone in the timestamp
    f.write_text(json.dumps({**ok, "finished": aware.isoformat(timespec="seconds")}))
    h = client.get("/admin/").text
    assert "hours old" not in h and "2026-12-03" in h

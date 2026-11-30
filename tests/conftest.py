"""
CLI test helpers. Every test runs the CLI as a subprocess with its own
temporary HOME, so the real ~/.claude and ~/.claude-context-sync are never
touched. Server tests start the real FastAPI server (claude-sync-server/) on a
free local port with a temporary data directory.

Run (needs CLI + server requirements, pytest, git):
    python -m pytest tests -q
Optional upstream-compatibility test: set UPSTREAM_DIR to a checkout of the
original project.
"""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLI = [sys.executable, str(REPO / "claude-sync.py")]
SERVER_ROOT = REPO / "claude-sync-server"


def run_cli(home: Path, *args, cwd=None, env=None, cli=None, check=False):
    e = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), **GIT_ENV, **(env or {})}
    if "CLAUDE_SYNC_DEVICE" not in (env or {}):
        e.pop("CLAUDE_SYNC_DEVICE", None)
    r = subprocess.run((cli or CLI) + [str(a) for a in args], capture_output=True, text=True,
                       cwd=str(cwd or home), env=e, timeout=600)
    if check and r.returncode != 0:
        raise AssertionError(f"CLI failed: {args}\n{r.stdout}\n{r.stderr}")
    return r


def make_session(home: Path, project_dir: str, sid: str, entries: list) -> Path:
    d = home / ".claude" / "projects" / project_dir
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    f.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return f


def user(text, cwd=None, sid=None):
    e = {"type": "user", "message": {"role": "user", "content": text}}
    if cwd:
        e["cwd"] = cwd
    if sid:
        e["sessionId"] = sid
    return e


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """Start the real server; yields (url, admin_token)."""
    data = tmp_path_factory.mktemp("server-data")
    port = _free_port()
    token = "test-admin-token-0123456789abcdef"
    env = {**os.environ, "SYNC_DATA_DIR": str(data), "SYNC_ADMIN_USER": "admin", "SYNC_ADMIN_TOKEN": token,
           "SYNC_KEEP_VERSIONS": "3", "PYTHONPATH": str(SERVER_ROOT)}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.main:app", "--host", "127.0.0.1",
                             "--port", str(port)], cwd=str(SERVER_ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    import requests
    for _ in range(100):
        try:
            if requests.get(f"{url}/health", timeout=1).ok:
                break
        except Exception:
            time.sleep(0.1)
    yield url, token
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture
def server_user(server):
    """A fresh server user; yields (url, token)."""
    import requests
    import uuid
    url, admin = server
    name = f"u{uuid.uuid4().hex[:10]}"
    tok = requests.post(f"{url}/api/admin/users", headers={"Authorization": f"Bearer {admin}"},
                        data={"username": name}).json()["token"]
    return url, tok


def connect(home: Path, url: str, token: str):
    run_cli(home, "server-url", url, check=True)
    run_cli(home, "token", "--save", token, check=True)


@pytest.fixture
def git_remote(tmp_path):
    """A bare git repo with one initial commit on main; yields its file:// URL."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    (seed / "README").write_text("x")
    for cmd in (["git", "add", "."], ["git", "commit", "-qm", "init"], ["git", "push", "-q", "origin", "HEAD:main"]):
        subprocess.run(cmd, cwd=seed, check=True, env=env, capture_output=True)
    return f"file://{bare}"


GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

"""
Test setup for the central server.

The server modules read SYNC_DATA_DIR at import time, so it is pointed at a
temporary directory before anything is imported; each test starts with an
empty data directory.

Run (needs the server requirements + httpx + pytest):
    cd claude-sync-server && python -m pytest tests -q
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

DATA_DIR = Path(tempfile.mkdtemp(prefix="ccsync-test-data-"))
os.environ["SYNC_DATA_DIR"] = str(DATA_DIR)
os.environ.setdefault("SYNC_KEEP_VERSIONS", "3")
os.environ.setdefault("SYNC_MAX_UPLOAD_MB", "2")
os.environ.pop("SYNC_GIT_BACKUP_REPO", None)
os.environ.pop("SYNC_ADMIN_USER", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import auth, main  # noqa: E402


@pytest.fixture(autouse=True)
def clean_data_dir():
    for child in DATA_DIR.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def admin_headers():
    return {"Authorization": f"Bearer {auth.generate_token('admin', is_admin=True)}"}


@pytest.fixture
def make_user():
    def _make(name):
        return {"Authorization": f"Bearer {auth.generate_token(name)}"}
    return _make

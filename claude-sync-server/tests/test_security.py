"""Path traversal and input validation."""
import pytest
from conftest import DATA_DIR


def _push(client, headers, project, filename, data=b"B"):
    return client.post("/api/sessions/push", headers=headers, data={"project": project, "filename": filename},
                       files={"file": ("x", data, "application/octet-stream")})


@pytest.mark.parametrize("project,filename", [
    ("../..", "users.json"), ("..", "x"), ("p", "../../../users.json"), ("p", "..\\x"),
    (".", "x"), ("p", ".hidden"), ("a/b", "x"), ("p", "a\x00b"), ("p", "x" * 300),
    ("p", "x.bundle.gz.meta.json"),
])
def test_push_rejects_unsafe_names(client, make_user, project, filename):
    bob = make_user("bob")
    before = (DATA_DIR / "users.json").read_text()
    r = _push(client, bob, project, filename)
    assert r.status_code in (400, 422)
    assert (DATA_DIR / "users.json").read_text() == before


def test_download_and_list_reject_traversal(client, make_user):
    bob = make_user("bob")
    assert _push(client, bob, "My Projekt áé", "097f3474-aaaa_20260101-000000.bundle.gz").status_code == 200
    assert client.get("/api/sessions/097f3474", headers=bob,
                      params={"filename": "../../users.json"}).status_code == 400
    assert client.get("/api/sessions", headers=bob, params={"project": "../../"}).status_code == 400


@pytest.mark.parametrize("name", ["../x", ".x", "a/b", "", "x" * 65])
def test_bad_usernames(client, admin_headers, name):
    r = client.post("/api/admin/users", headers=admin_headers, data={"username": name})
    assert r.status_code in (400, 422)


def test_memory_rejects_traversal(client, make_user):
    bob = make_user("bob")
    assert client.post("/api/memory/p", headers=bob, json={"files": {"../x.md": "bad"}}).status_code == 400

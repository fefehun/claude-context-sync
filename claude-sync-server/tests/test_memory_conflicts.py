"""0.9.0 memory: per-file base hashes, conflict copies, history, project list."""
import hashlib

from conftest import DATA_DIR


def sha(t):
    return hashlib.sha256(t.encode()).hexdigest()


def test_conflicts_never_overwrite_and_history_keeps_every_version(client, make_user):
    bob = make_user("bob")
    post = lambda body: client.post("/api/memory/proj", headers=bob, json=body).json()
    # machine A creates the file (it never saw one: base "")
    r = post({"files": {"MEMORY.md": "v1"}, "bases": {"MEMORY.md": ""}, "device": "A"})
    assert r["results"] == {"MEMORY.md": "created"}
    # machine B synced v1, changes it -> updated (base matches)
    r = post({"files": {"MEMORY.md": "v2-B"}, "bases": {"MEMORY.md": sha("v1")}, "device": "B"})
    assert r["results"] == {"MEMORY.md": "updated"}
    # machine A still thinks v1 is current and pushes its own change -> conflict copy, v2-B kept
    r = post({"files": {"MEMORY.md": "v2-A"}, "bases": {"MEMORY.md": sha("v1")}, "device": "lap top!"})
    copy = r["conflicts"]["MEMORY.md"]
    assert copy.startswith("MEMORY.conflict-lap-top-") and copy.endswith(".md")
    got = client.get("/api/memory/proj", headers=bob).json()
    assert got["files"]["MEMORY.md"] == "v2-B" and got["files"][copy] == "v2-A"
    assert got["hashes"]["MEMORY.md"] == sha("v2-B")
    # a client that never saw the server file (base "") cannot overwrite it either
    r = post({"files": {"MEMORY.md": "other"}, "bases": {}, "device": "C"})
    assert r["results"]["MEMORY.md"].startswith("conflict:")
    # same content -> unchanged, nothing written
    assert post({"files": {"MEMORY.md": "v2-B"}, "bases": {}, "device": "C"})["results"] == {"MEMORY.md": "unchanged"}
    # history holds the overwritten v1; hidden files are not served
    hist = list((DATA_DIR / "memory/bob/proj/.history").iterdir())
    assert [h.read_text() for h in hist] == ["v1"]
    assert not any(n.startswith(".") for n in got["files"])


def test_old_clients_overwrite_but_history_keeps_the_old_version(client, make_user):
    bob = make_user("bob")
    client.post("/api/memory/p", headers=bob, json={"files": {"a.md": "old"}})
    r = client.post("/api/memory/p", headers=bob, json={"files": {"a.md": "new"}}).json()
    assert r["files"] == 1 and r["results"] == {"a.md": "updated"}
    assert client.get("/api/memory/p", headers=bob).json()["files"] == {"a.md": "new"}
    assert [h.read_text() for h in (DATA_DIR / "memory/bob/p/.history").iterdir()] == ["old"]


def test_list_projects_and_hidden_names_rejected(client, make_user):
    bob, eve = make_user("bob"), make_user("eve")
    client.post("/api/memory/p1", headers=bob, json={"files": {"a.md": "x"}})
    client.post("/api/memory/p2", headers=bob, json={"files": {"b.md": "y"}})
    assert client.get("/api/memory", headers=bob).json()["projects"] == {"p1": {"a.md": sha("x")}, "p2": {"b.md": sha("y")}}
    assert client.get("/api/memory", headers=eve).json()["projects"] == {}
    assert client.post("/api/memory/p1", headers=bob, json={"files": {".history": "x"}}).status_code == 400


def test_per_device_namespaces_never_touch_each_other_or_the_shared_memory(client, make_user):
    bob = make_user("bob")
    client.post("/api/memory/demo", headers=bob, json={"files": {"MEMORY.md": "shared (old clients)"}})
    for dev, text in (("win-wsl2-minipc", "developer index"), ("linux-minipc", "integrator index")):
        r = client.post("/api/memory/demo", headers=bob,
                        json={"files": {"MEMORY.md": text}, "bases": {}, "device": dev, "namespace": dev}).json()
        assert r["results"] == {"MEMORY.md": "created"}
    get = lambda q="": client.get(f"/api/memory/demo{q}", headers=bob).json()["files"]
    assert get("?device=win-wsl2-minipc") == {"MEMORY.md": "developer index"}
    assert get("?device=linux-minipc") == {"MEMORY.md": "integrator index"}
    assert get() == {"MEMORY.md": "shared (old clients)"}                      # legacy untouched
    lst = client.get("/api/memory?by_device=1", headers=bob).json()["projects"]["demo"]
    assert set(lst) == {"", "win-wsl2-minipc", "linux-minipc"}
    assert lst["linux-minipc"]["MEMORY.md"] == sha("integrator index")
    assert client.get("/api/memory", headers=bob).json()["projects"]["demo"] == {"MEMORY.md": sha("shared (old clients)")}
    bad = client.post("/api/memory/demo", headers=bob, json={"files": {"a.md": "x"}, "namespace": "../x"})
    assert bad.status_code == 400

"""Tags (= keep), lineage fields, retention exemption, dashboard tagging."""
from conftest import DATA_DIR
from server import auth

SID = "eeeeeeee-1111-2222-3333-444455556666"


def push(client, h, ts, **meta):
    return client.post("/api/sessions/push", headers=h,
                       data={"project": "p", "filename": f"{SID}_{ts}.bundle.gz", **meta},
                       files={"file": ("x", b"BUNDLE", "application/octet-stream")})


def versions(client, h):
    return {b["filename"][37:52]: b for b in client.get("/api/sessions", headers=h).json()["bundles"]}


def test_push_with_tag_parent_diverged(client, make_user):
    bob = make_user("bob")
    push(client, bob, "20260101-000001", device="A")
    push(client, bob, "20260101-000002", device="B", tag="start of B", parent=f"{SID}_20260101-000001.bundle.gz",
         diverged="1")
    v = versions(client, bob)["20260101-000002"]
    assert v["tag"] == "start of B" and v["tagged_at"] and v["tagged_by"] == "B"
    assert v["parent"].endswith("000001.bundle.gz") and v["diverged"] is True
    assert versions(client, bob)["20260101-000001"]["diverged"] is False
    push(client, bob, "20260101-000003", device="A", tag="A before overwrite", backup="1")
    assert versions(client, bob)["20260101-000003"]["backup"] is True
    assert versions(client, bob)["20260101-000002"]["backup"] is False


def test_tagged_versions_survive_retention_and_untag_prunes(client, make_user):
    bob = make_user("bob")
    push(client, bob, "20260101-000001")
    r = client.post(f"/api/sessions/{SID[:8]}/tag", headers=bob,
                    data={"filename": f"{SID}_20260101-000001.bundle.gz", "tag": "keep me"})
    assert r.status_code == 200
    for i in range(2, 7):
        push(client, bob, f"20260101-00000{i}")
    v = versions(client, bob)
    assert "20260101-000001" in v and v["20260101-000001"]["tag"] == "keep me"
    assert sorted(k for k in v if not v[k]["tag"]) == ["20260101-000004", "20260101-000005", "20260101-000006"]
    r = client.delete(f"/api/sessions/{SID[:8]}/tag", headers=bob,
                      params={"filename": f"{SID}_20260101-000001.bundle.gz"})
    assert r.status_code == 200
    assert "20260101-000001" not in versions(client, bob)          # untagged -> pruned (oldest of 4)


def test_tag_validation_and_admin(client, make_user, admin_headers):
    bob, eve = make_user("bob"), make_user("eve")
    push(client, bob, "20260101-000001")
    fn = f"{SID}_20260101-000001.bundle.gz"
    assert client.post(f"/api/sessions/{SID[:8]}/tag", headers=bob, data={"filename": fn, "tag": "  "}).status_code == 400
    assert client.post(f"/api/sessions/{SID[:8]}/tag", headers=eve, data={"filename": fn, "tag": "x"}).status_code == 404
    assert client.post("/api/sessions/eeee/tag", headers=bob, data={"filename": fn, "tag": "x"}).status_code == 400
    assert client.post(f"/api/admin/sessions/bob/{SID[:8]}/tag", headers=bob, data={"filename": fn, "tag": "x"}).status_code == 403
    assert client.post(f"/api/admin/sessions/bob/{SID[:8]}/tag", headers=admin_headers,
                       data={"filename": fn, "tag": "admin tag"}).status_code == 200
    assert versions(client, bob)["20260101-000001"]["tag"] == "admin tag"


def test_dashboard_tag_untag_and_kept(client, make_user):
    admin = auth.generate_token("admin", is_admin=True)
    bob = make_user("bob")
    push(client, bob, "20260101-000001", device="lap", session_name="Login")
    client.cookies.set("admin_token", admin)
    fn = f"{SID}_20260101-000001.bundle.gz"
    r = client.post("/admin/sessions/tag", data={"username": "bob", "prefix": SID, "filename": fn,
                                                 "tag": "working login"}, follow_redirects=False)
    assert r.status_code == 302
    h = client.get("/admin/sessions").text
    assert "📌 working login" in h and "Remove tag" in h and "Kept (tagged) versions" in h
    assert "Sessions (1)" in client.get("/admin/sessions?q=working").text
    client.post("/admin/sessions/tag", data={"username": "bob", "prefix": SID, "filename": fn, "untag": "1"})
    assert "📌 working login" not in client.get("/admin/sessions").text

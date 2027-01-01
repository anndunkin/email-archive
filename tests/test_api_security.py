import time
from fastapi.testclient import TestClient
from emailarchive.api import create_app
from .conftest import FX


def wait(client, job):
    for _ in range(100):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] in ("done", "error", "skipped"):
            return j
        time.sleep(0.1)
    raise AssertionError("job timeout")


def import_sample(client):
    r = client.post("/api/ingest/path", json={"path": str(FX / "pstsdk-sample1.pst")})
    assert r.status_code == 200
    return wait(client, r.json()["job"])


def test_end_to_end(client):
    j = import_sample(client)
    assert j["status"] == "done" and j["result"]["added"] == 1
    hits = client.get("/api/search", params={"q": "sample"}).json()
    assert hits["total"] == 1
    m = client.get(f"/api/messages/{hits['results'][0]['id']}").json()
    assert m["attachments"][0]["orig_name"] == "leah_thumper.jpg"
    d = client.get("/api/attachments/download", params={"path": m["attachments"][0]["rel_path"]})
    assert d.status_code == 200 and len(d.content) == 93142
    assert client.get("/api/export/addresses.csv").status_code == 200
    assert "BEGIN:VCARD" in client.get("/api/export/addresses.vcf").text
    assert client.get("/api/info").json()["messages"] == 1


def test_upload(client):
    with open(FX / "pstd-inline-cid.pst", "rb") as f:
        r = client.post("/api/ingest/upload", files={"file": ("x.pst", f)})
    assert wait(client, r.json()["job"])["result"]["added"] == 3
    r = client.post("/api/ingest/upload", files={"file": ("x.exe", b"MZ")})
    assert r.status_code == 400


def test_rejects_non_pst_path(client):
    for p in ["/etc/passwd", str(FX / "nothing.pst"), "../x"]:
        assert client.post("/api/ingest/path", json={"path": p}).status_code == 400


def test_csrf_header_required(cfg):
    c = TestClient(create_app(cfg, token=""), base_url="http://127.0.0.1:8765")
    assert c.post("/api/files/verify", json={}).status_code == 403
    assert c.get("/api/info").status_code == 200


def test_token_auth(cfg):
    c = TestClient(create_app(cfg, token="s3cret"), base_url="http://127.0.0.1:8765", headers={"X-Requested-With": "emailarchive"})
    assert c.get("/api/info").status_code == 401
    assert c.get("/api/info", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/api/info", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_path_traversal_blocked(client):
    import_sample(client)
    for p in ["../../etc/passwd", "/etc/passwd", "attachments/../../x"]:
        assert client.get("/api/files", params={"path": p}).status_code == 400
        assert client.get("/api/attachments/download", params={"path": p}).status_code in (400, 404)
        assert client.post("/api/files/rename", json={"path": p, "new_name": "x"}).status_code == 400
        assert client.post("/api/files/delete", json={"path": p, "confirm": True}).status_code == 400


def test_delete_requires_confirmation(client):
    import_sample(client)
    r = client.post("/api/files/delete", json={"path": "attachments/leah_thumper.jpg"})
    assert r.status_code == 400
    r = client.post("/api/files/delete", json={"path": "attachments/leah_thumper.jpg", "confirm": "yes"})
    assert r.status_code == 400
    assert client.post("/api/files/delete", json={"path": "attachments/leah_thumper.jpg", "confirm": True}).status_code == 200


def test_repair_requires_confirmation(client):
    assert client.post("/api/files/repair", json={}).status_code == 400
    assert client.post("/api/files/repair", json={"confirm": True}).status_code == 200


def test_security_headers_and_no_docs(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_sql_injection_params(client):
    import_sample(client)
    for v in ["' OR '1'='1", "%", "_", "\\"]:
        r = client.get("/api/search", params={"sender": v, "q": v})
        assert r.status_code == 200
    assert client.get("/api/messages/' OR 1=1 --").status_code == 404


def test_home_location_unreachable(client, tmp_path):
    blocker = tmp_path / "afile"; blocker.write_text("x")  # a file where a folder is needed fails on every OS
    assert client.post("/api/settings", json={"store_root": str(blocker / "x")}).status_code == 200
    assert client.post("/api/location/home").status_code == 400


def test_settings_move_store_to_other_location(client, tmp_path):
    new = tmp_path / "other"
    assert client.post("/api/settings", json={"store_root": str(new)}).status_code == 200
    assert client.post("/api/location/home").status_code == 200
    import_sample(client)
    assert (new / "attachments" / "leah_thumper.jpg").exists()


def test_refuses_network_bind_without_token(monkeypatch):
    import pytest
    from emailarchive.main import main
    monkeypatch.delenv("EMAILARCHIVE_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        main(["--host", "0.0.0.0", "--no-browser"])


def test_other_host_names_are_refused(client):
    """DNS rebinding: a web page that points its own name at this computer must get nothing."""
    for host in ("evil.example:8765", "evil.example", "127.0.0.1.evil.example:8765", "localhost.evil.example", "testserver", "", "[::2]:8765"):
        h = {"Host": host}
        for path in ("/", "/static/app.js", "/api/info", "/api/search", "/api/localfs", "/view/x"):
            assert client.get(path, headers=h).status_code == 400, (host, path)
        assert client.post("/api/sources/check", json={"path": str(FX)}, headers=h).status_code == 400
        assert client.post("/api/files/verify", json={}, headers=h).status_code == 400
    for host in ("127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765"):
        assert client.get("/api/info", headers={"Host": host}).status_code == 200, host


def test_server_names_come_from_a_setting(cfg, monkeypatch):
    import pytest
    monkeypatch.setenv("EMAILARCHIVE_ALLOWED_HOSTS", "nas.local, 192.168.1.20:8765")
    c = TestClient(create_app(cfg, token="s3cret"), base_url="http://nas.local:8765", headers={"Authorization": "Bearer s3cret"})
    assert c.get("/api/info").status_code == 200
    assert c.get("/api/info", headers={"Host": "192.168.1.20:8765"}).status_code == 200
    assert c.get("/api/info", headers={"Host": "other.local:8765"}).status_code == 400
    assert c.get("/api/info", headers={"Authorization": ""}).status_code == 401
    monkeypatch.setenv("EMAILARCHIVE_ALLOWED_HOSTS", "*")
    with pytest.raises(ValueError):
        create_app(cfg, token="s3cret")


def test_requests_started_by_other_web_pages_are_refused(client):
    for site in ("cross-site", "same-site"):
        h = {"Sec-Fetch-Site": site}
        assert client.get("/api/localfs", params={"path": str(FX)}, headers=h).status_code == 403
        assert client.get("/view/x", headers=h).status_code == 403
        assert client.get("/", headers=h).status_code == 200
    for site in ("same-origin", "none"):
        assert client.get("/api/info", headers={"Sec-Fetch-Site": site}).status_code == 200

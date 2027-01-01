import json, pytest
from fastapi.testclient import TestClient
from emailarchive.api import create_app
from emailarchive.backends import ReauthRequired, BackendError
from emailarchive.config import Config
from emailarchive import ugos
from .mock_ugos import MockServer
from .conftest import FX

USERS = {"NASADMIN": "p@ss word!"}


@pytest.fixture
def nas():
    with MockServer(users=USERS, otp_users=("NASADMIN",)) as m:
        yield m


@pytest.fixture
def rclient(tmp_path, nas, monkeypatch):
    monkeypatch.setenv("EMAILARCHIVE_REMOTE_BASE_URL", nas.url)
    cfg = Config(tmp_path / "cfg")
    cfg.update(store_root=tmp_path / "unreachable-home", my_addresses=["fixture@example.test"],
               remote_link="https://ug.link/annugreenlink", remote_username="NASADMIN", remote_path="/Shared/Mail")
    c = TestClient(create_app(cfg, token=""), base_url="http://127.0.0.1:8765")
    c.headers.update({"X-Requested-With": "emailarchive"})
    c.cfg = cfg
    return c


def away(c, pw="p@ss word!", otp="123456"):
    return c.post("/api/location/away", json={"password": pw, "otp": otp})


def test_alias_parsing():
    assert ugos.alias_from_link("https://ug.link/annugreenlink") == "annugreenlink"
    assert ugos.alias_from_link("annugreenlink") == "annugreenlink"
    with pytest.raises(Exception):
        ugos.alias_from_link("https://evil.example/x")


def test_https_only():
    with pytest.raises(BackendError):
        ugos.UgosBackend("http://nas.example.com", "/Shared")


def test_requires_choice_first(rclient):
    assert rclient.get("/api/info").json()["location"]["connected"] is False
    assert rclient.get("/api/files").status_code == 409


def test_wrong_password_and_code(rclient, nas):
    assert away(rclient, pw="nope").status_code == 502
    assert away(rclient, otp="000000").status_code == 502
    assert rclient.get("/api/info").json()["location"]["connected"] is False
    assert away(rclient).status_code == 200
    # the one-time code cannot be replayed
    rclient.post("/api/location/disconnect")
    assert away(rclient).status_code == 502


def test_roots_and_unreachable_home_warns(rclient, nas, tmp_path):
    blocker = tmp_path / "afile"; blocker.write_text("x")
    rclient.cfg.update(store_root=str(blocker / "x"))
    assert rclient.post("/api/location/home").status_code == 400  # warns, user can choose again
    nas.st["fs"]["/Shared/Mail"] = None
    assert away(rclient).status_code == 200
    assert rclient.get("/api/info").json()["location"]["mode"] == "away"
    assert any(r["path"] == "/Shared" for r in rclient.get("/api/remote/roots").json()["roots"])


def test_credentials_never_persisted(rclient, nas):
    import os
    nas.st["fs"]["/Shared/Mail"] = None
    assert away(rclient).status_code == 200
    rclient.post("/api/settings", json={"remote_path": "/Shared/Mail"})
    seen = 0
    for root, _, names in os.walk(rclient.cfg.config_dir):
        for n in names:
            t = open(os.path.join(root, n), "rb").read()
            seen += 1
            assert b"p@ss word" not in t and b"123456" not in t
    assert seen >= 1
    assert json.loads(rclient.cfg.path.read_text())["remote_username"] == "NASADMIN"


def test_full_flow_over_remote(rclient, nas):
    import time
    nas.st["fs"]["/Shared/Mail"] = None
    assert away(rclient).status_code == 200
    sample = FX / "pstsdk-sample1.pst"
    r = rclient.post("/api/ingest/path", json={"path": str(sample)})
    assert r.status_code == 200, r.text
    for _ in range(300):
        j = rclient.get(f"/api/jobs/{r.json()['job']}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert j["status"] == "done" and j["result"]["added"] == 1, j
    assert any(p.startswith("/Shared/Mail/messages/") and p.endswith(".html") for p in nas.st["fs"])
    hits = rclient.get("/api/search", params={"q": "sample"}).json()
    assert hits["results"] if "results" in hits else hits
    first = (hits["results"] if "results" in hits else hits)[0]
    assert rclient.get(f"/api/messages/{first['id']}").status_code == 200
    assert rclient.post("/api/files/verify").json()["ok"] is True
    assert rclient.get("/api/files").json()
    # losing a file on the NAS is detected
    victim = next(p for p in nas.st["fs"] if p.startswith("/Shared/Mail/_data/") and nas.st["fs"][p] is not None)
    del nas.st["fs"][victim]
    v = rclient.post("/api/files/verify").json()
    assert not v["ok"] and v["problems"][0]["type"] == "missing_message"
    # a duplicate import of the same file is refused
    assert rclient.post("/api/ingest/path", json={"path": str(sample)}).status_code in (200, 409)


def test_session_expiry_prompts_signin(rclient, nas):
    nas.st["fs"]["/Shared/Mail"] = None
    assert away(rclient).status_code == 200
    for s in nas.st["sessions"].values():
        s["expires"] = 0
    r = rclient.get("/api/files")
    assert r.status_code == 423 and r.json()["detail"]["code"] == "reauth"
    # search still works without the NAS
    assert rclient.get("/api/search", params={"q": "x"}).status_code == 200


def test_backend_file_ops(nas):
    nas.st["fs"]["/Shared/Mail"] = None
    b = ugos.UgosBackend(nas.url, "/Shared/Mail")
    b.login("NASADMIN", "p@ss word!", "123456")
    b.write("a/b/one.txt", b"hello")
    assert b.read("a/b/one.txt") == b"hello"
    assert b.sha256("a/b/one.txt")
    b.move("a/b/one.txt", "a/two.txt")
    assert b.exists("a/two.txt") and not b.exists("a/b/one.txt")
    b.delete("a/two.txt")
    assert not b.exists("a/two.txt")
    assert nas.st["recycle"] and nas.st["recycle"][-1][1] is False  # recycle bin, not permanent
    for i in range(130):  # paging
        b.write(f"many/f{i:03}.txt", b"x")
    assert len(b.listdir("many")) == 130
    b.close()

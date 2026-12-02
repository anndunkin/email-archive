import threading, time, socket, pytest
from fastapi.testclient import TestClient
from wsgidav.wsgidav_app import WsgiDAVApp
from cheroot import wsgi
from emailarchive.api import create_app
from emailarchive.backends import ReauthRequired, BackendError
from emailarchive.config import Config
from emailarchive.webdav import WebDavBackend, WebDavError
from .conftest import FX


@pytest.fixture
def dav(tmp_path):
    root = tmp_path / "davroot"; root.mkdir()
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    app = WsgiDAVApp({"host": "127.0.0.1", "port": port, "provider_mapping": {"/": str(root)},
                      "simple_dc": {"user_mapping": {"*": {"archive": {"password": "s3cret pw"}}}},
                      "http_authenticator": {"domain_controller": None, "accept_basic": True, "accept_digest": False,
                                             "default_to_digest": False},
                      "verbose": 0, "logging": {"enable": False}})
    srv = wsgi.Server(("127.0.0.1", port), app)
    t = threading.Thread(target=srv.start, daemon=True); t.start()
    time.sleep(0.5)
    yield {"url": f"http://127.0.0.1:{port}/", "root": root}
    srv.stop()


def backend(dav, pw="s3cret pw"):
    return WebDavBackend(dav["url"], "Mail/Archive", "archive", pw)


def test_https_required():
    with pytest.raises(WebDavError):
        WebDavBackend("http://nas.example.com/", "x", "u", "p")
    WebDavBackend("https://nas.example.com:5006/", "x", "u", "p")


def test_wrong_password_asks_again(dav):
    with pytest.raises(ReauthRequired):
        backend(dav, "bad").check()


def test_backend_ops(dav):
    b = backend(dav); b.check()
    b.write("a/b/one name.txt", b"hello")
    assert b.read("a/b/one name.txt") == b"hello"
    assert (dav["root"] / "Mail/Archive/a/b/one name.txt").read_bytes() == b"hello"
    assert not list((dav["root"] / "Mail/Archive").rglob("*.tmp"))
    assert b.exists("a/b/one name.txt") and b.is_dir("a/b") and not b.exists("a/zzz")
    b.write("a/b/one name.txt", b"replaced")  # overwrite
    assert b.read("a/b/one name.txt") == b"replaced"
    b.move("a/b/one name.txt", "c/two.txt")
    assert b.exists("c/two.txt") and not b.exists("a/b/one name.txt")
    assert [e.name for e in b.listdir("c")] == ["two.txt"] and b.listdir("c")[0].size == 8
    assert sorted(b.walk_files("")) == ["c/two.txt"]
    import hashlib
    assert b.sha256("c/two.txt") == hashlib.sha256(b"replaced").hexdigest()
    b.delete("c/two.txt")
    assert not b.exists("c/two.txt")
    for bad in ["../x", "a/../../x"]:
        with pytest.raises(BackendError):
            b.write(bad, b"x")


def test_full_flow_through_app(dav, tmp_path):
    cfg = Config(tmp_path / "cfg")
    cfg.update(webdav_url=dav["url"], webdav_username="archive", webdav_path="Mail/Archive")
    c = TestClient(create_app(cfg, token=""))
    c.headers.update({"X-Requested-With": "emailarchive"})
    assert c.post("/api/location/webdav", json={"password": "wrong"}).status_code == 423
    assert c.get("/api/info").json()["location"]["connected"] is False
    assert c.post("/api/location/webdav", json={"password": "s3cret pw"}).status_code == 200
    r = c.post("/api/ingest/path", json={"path": str(FX / "pstsdk-sample1.pst")})
    for _ in range(300):
        j = c.get(f"/api/jobs/{r.json()['job']}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert j["status"] == "done" and j["result"]["added"] == 1
    assert list((dav["root"] / "Mail/Archive/messages").rglob("*.json"))
    assert c.post("/api/files/verify").json()["ok"] is True
    # password is never stored
    assert b"s3cret" not in cfg.path.read_bytes()
    # the same file again is refused, and files can be deleted only with confirmation
    f = next((dav["root"] / "Mail/Archive/attachments").rglob("*.*"), None)
    if f:
        rel = f.relative_to(dav["root"] / "Mail/Archive").as_posix()
        assert c.post("/api/files/delete", json={"path": rel}).status_code in (400, 422)
        assert c.post("/api/files/delete", json={"path": rel, "confirm": True}).status_code == 200
        assert not f.exists()
    # rejects insecure address in settings
    assert c.post("/api/settings", json={"webdav_url": "http://nas.example.com/"}).status_code in (400, 502)

"""The archive location: never this computer's disk unless chosen, and changes apply at once."""
from fastapi.testclient import TestClient
from emailarchive.api import create_app
from emailarchive.config import Config


def make(cfg):
    c = TestClient(create_app(cfg, token=""), base_url="http://127.0.0.1:8765")
    c.headers.update({"X-Requested-With": "emailarchive"})
    return c


def test_default_location_needs_a_choice(tmp_path):
    c = make(Config(tmp_path / "cfg"))
    assert c.get("/api/info").json()["location"]["setup_needed"] is True
    assert c.post("/api/location/home", json={}).status_code == 400
    assert not (tmp_path / "cfg" / "store").exists()
    assert c.post("/api/location/home", json={"allow_local": True}).status_code == 200
    again = make(Config(tmp_path / "cfg"))  # the choice is remembered
    assert again.post("/api/location/home", json={}).status_code == 200


def test_saving_a_location_switches_to_it(client, tmp_path):
    new = tmp_path / "share" / "EmailArchive"
    assert client.post("/api/settings", json={"store_root": str(new)}).json()["ok"]
    loc = client.get("/api/info").json()["location"]
    assert loc["connected"] and loc["where"] == str(new.resolve())


def test_unreachable_new_location_disconnects_and_warns(client, tmp_path):
    (tmp_path / "f").write_text("x")
    r = client.post("/api/settings", json={"store_root": str(tmp_path / "f" / "x")}).json()
    assert "not reachable" in r["warning"]
    assert client.get("/api/info").json()["location"]["connected"] is False

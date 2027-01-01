"""Saving settings, and keeping on trying when the connection to the NAS drops."""
import errno, json
import pytest
from emailarchive import ingest, ugos
from emailarchive.backends import BackendError
from emailarchive.config import Config


def test_old_webdav_settings_are_dropped_and_the_rest_is_kept(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"store_root": "x", "webdav_url": "https://n:5006", "remote_username": "me", "skip_folders": ["A"], "skip_list": 3}))
    Config(tmp_path).update(remote_path="/S")
    d = json.loads((tmp_path / "config.json").read_text())
    assert "webdav_url" not in d and (d["store_root"], d["remote_username"], d["remote_path"]) == ("x", "me", "/S")
    assert d["skip_folders"] == ["A", "GroupsMetadata", "MeContact", "Freebusy Data", "MSNConStream"]


def test_a_second_window_does_not_bring_old_values_back(tmp_path):
    a, b = Config(tmp_path), Config(tmp_path)
    a.update(remote_username="new")
    b.update(remote_path="/S")
    assert Config(tmp_path).data["remote_username"] == "new"


def test_failed_save_is_reported_and_nothing_is_lost(client, monkeypatch):
    client.post("/api/settings", json={"remote_username": "first"})

    def full(*a):
        raise OSError("disk full")
    monkeypatch.setattr("emailarchive.config.os.replace", full)
    r = client.post("/api/settings", json={"remote_username": "second"})
    assert r.status_code == 500 and "disk full" in r.json()["detail"]
    assert client.get("/api/settings").json()["remote_username"] == "first"


def test_empty_location_is_refused(client):
    before = client.get("/api/settings").json()["store_root"]
    r = client.post("/api/settings", json={"store_root": " ", "remote_username": "me"}).json()
    assert list(r["errors"]) == ["store_root"] and r["settings"]["store_root"] == before and r["settings"]["remote_username"] == "me"


def test_ugreenlink_addresses():
    for a in ("annugreenlink", "ug.link/annugreenlink", "https://ug.link/annugreenlink/", "https://annugreenlink.us3.ug.link/desktop/"):
        assert ugos.alias_from_link(a) == "annugreenlink"
    for a in ("https://evil.example/archive", "https://ug.link.evil.example/archive", "https://ug.link/", "my nas"):
        with pytest.raises(BackendError):
            ugos.alias_from_link(a)


class Store:
    backend = None

    def __init__(self, error, times):
        self.error, self.times, self.tries = error, times, 0

    def write(self, rel, data):
        self.tries += 1
        if self.tries <= self.times:
            raise self.error
        return rel


def winerror(n):
    e = OSError(errno.ENOENT, "x")
    e.winerror = n
    return e


@pytest.mark.parametrize("error,times,ok,tries", [
    (winerror(53), 8, True, 9), (winerror(64), 99, False, 10), (OSError(errno.ETIMEDOUT, "x"), 5, True, 6),
    (OSError(errno.EACCES, "x"), 2, True, 3), (OSError(errno.EACCES, "x"), 99, False, 3), (OSError(errno.ENOSPC, "x"), 99, False, 3)])
def test_long_tries_only_for_a_lost_connection(monkeypatch, error, times, ok, tries):
    waited = []
    monkeypatch.setattr(ingest.time, "sleep", waited.append)
    s = Store(error, times)
    if ok:
        assert ingest.GroupWriter(s)._write("a", b"") == "a"
    else:
        with pytest.raises(OSError):
            ingest.GroupWriter(s)._write("a", b"")
    assert s.tries == tries
    if tries == 10:
        assert 230 < sum(waited) < 260

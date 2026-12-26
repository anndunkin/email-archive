from emailarchive import api as api_mod


def test_open_unindexed_attachment_but_nothing_else(client, cfg, monkeypatch):
    opened = []
    monkeypatch.setattr(api_mod, "open_file", opened.append)
    (cfg.store_root / "attachments" / "loose.txt").write_text("x")
    (cfg.store_root / "_data").mkdir(exist_ok=True)
    (cfg.store_root / "_data" / "a.txt").write_text("x")
    op = lambda p: client.post("/api/attachments/open", json={"path": p}).status_code
    assert op("attachments/loose.txt") == 200 and len(opened) == 1
    assert op("_data/a.txt") == 404 and op("attachments/../_data/a.txt") == 404 and op("attachments") == 404
    assert len(opened) == 1


def test_file_message_unknown(client):
    assert client.get("/api/files/message", params={"path": "messages/x.html"}).status_code == 404


def test_listing_does_not_look_up_each_file(client, cfg, monkeypatch):
    from pathlib import Path
    for n in range(50):
        (cfg.store_root / "attachments" / f"{n}.txt").write_text("x")
    calls, real = [], Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **k: (calls.append(self), real(self, **k))[1])
    assert len(client.get("/api/files", params={"path": "attachments"}).json()["items"]) == 50
    assert len(calls) < 20

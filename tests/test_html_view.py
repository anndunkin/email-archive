import json
from emailarchive import api as api_mod, db, files, htmlclean, ingest
from emailarchive.store import Store
from .conftest import FX


def test_sanitize_keeps_formatting_removes_active_content():
    out = htmlclean.sanitize(
        '<p style="color:red" onclick="x()">Hi <b>there</b></p><script>alert(1)</script>'
        '<a href="javascript:alert(1)">bad</a><a href="https://example.com/">ok</a>'
        '<img src="https://tracker.example/p.gif"><iframe src="https://x"></iframe>'
        '<div style="background:url(http://x/y)">z</div><form action="http://x"><input name=a>t</form>'
        '<style>p{color:blue} @import url(http://x);</style>')
    assert 'style="color:red"' in out and "<b>there</b>" in out and 'href="https://example.com/"' in out
    for bad in ("script", "alert", "javascript", "onclick", "tracker", "iframe", "url(", "<form", "<input", "@import"):
        assert bad not in out.lower(), bad
    assert 'rel="noopener noreferrer"' in out


def test_sanitize_inline_cid_image_becomes_data_uri():
    cids = htmlclean.cid_map([("<logo@x>", "logo.png", b"\x89PNG\r\n\x1a\nabc")])
    out = htmlclean.sanitize('<img src="cid:logo@x" alt="l"><img src="data:text/html;base64,AAAA">', cids)
    assert 'src="data:image/png;base64,' in out and out.count("<img") == 1


def test_sanitize_unbalanced_markup_is_closed():
    assert htmlclean.sanitize("<table><tr><td><b>x").endswith("</b></td></tr></table>")


def _html_fixture(cfg):
    con = db.connect(cfg.index_path)
    store = Store(cfg.store_root)
    for name in ("tika-variousBodyTypes.pst", "pstd-inline-cid.pst", "pstsdk-sample1.pst"):
        ingest.ingest_pst(con, store, FX / name, cfg.my_addresses)
    return con, store


def test_html_bodies_are_stored_and_safe(cfg):
    con, store = _html_fixture(cfg)
    rows = con.execute("SELECT body_html, rel_path FROM messages WHERE body_html != ''").fetchall()
    assert rows, "fixtures contain at least one HTML message"
    for r in rows:
        low = r["body_html"].lower()
        assert "<script" not in low and "javascript:" not in low
        assert json.loads(store.read(r["rel_path"]))["body_html"] == r["body_html"]


def test_view_endpoint_is_sandboxed_and_served_with_strict_csp(client, cfg):
    con, store = _html_fixture(cfg)
    mid = con.execute("SELECT id FROM messages WHERE body_html != '' LIMIT 1").fetchone()[0]
    r = client.get(f"/view/{mid}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script" not in csp and "frame-ancestors 'self'" in csp
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    assert client.get("/view/doesnotexist").status_code == 404
    assert "frame-src 'self'" in client.get("/api/info").headers["content-security-policy"]


def test_open_attachment(client, cfg, monkeypatch):
    con, store = _html_fixture(cfg)
    opened = []
    monkeypatch.setattr(api_mod, "open_file", lambda p: opened.append(p))
    path = con.execute("SELECT rel_path FROM attachments WHERE rel_path LIKE '%.jpg' LIMIT 1").fetchone()[0]
    r = client.post("/api/attachments/open", json={"path": path})
    assert r.status_code == 200 and opened and opened[0].endswith(path.rsplit("/", 1)[1])
    assert open(opened[0], "rb").read() == store.read(path)
    # only indexed attachments can be opened
    assert client.post("/api/attachments/open", json={"path": "../../etc/passwd"}).status_code == 404
    assert client.post("/api/attachments/open", json={"path": "_data/x.json"}).status_code == 404
    # no header, no action
    client.headers.pop("X-Requested-With")
    assert client.post("/api/attachments/open", json={"path": path}).status_code == 403


def test_open_refuses_programs_and_scripts(client, cfg, monkeypatch):
    con, store = _html_fixture(cfg)
    opened = []
    monkeypatch.setattr(api_mod, "open_file", lambda p: opened.append(p))
    for ext in ("exe", "js", "bat", "html", "docm", "lnk"):
        store.write(f"attachments/evil.{ext}", b"x")
        con.execute("INSERT INTO attachments(msg_id, orig_name, rel_path, size, sha256) VALUES ('m', ?, ?, 1, 'x')",
                    (f"evil.{ext}", f"attachments/evil.{ext}"))
    con.commit()
    for ext in ("exe", "js", "bat", "html", "docm", "lnk"):
        assert client.post("/api/attachments/open", json={"path": f"attachments/evil.{ext}"}).status_code == 400
    assert not opened


def test_localfs_lists_folders_and_pst(client, tmp_path):
    tmp_path = tmp_path / "pick"
    tmp_path.mkdir()
    (tmp_path / "Mail").mkdir()
    (tmp_path / "a.pst").write_bytes(b"x")
    (tmp_path / "b.txt").write_bytes(b"x")
    j = client.get("/api/localfs", params={"path": str(tmp_path), "files_ext": "mail"}).json()
    assert [f["name"] for f in j["folders"]] == ["Mail"] and [f["name"] for f in j["files"]] == ["a.pst"]
    assert client.get("/api/localfs", params={"path": str(tmp_path)}).json()["files"] == []
    assert client.get("/api/localfs", params={"path": str(tmp_path / "nope")}).status_code == 400
    assert client.get("/api/localfs", params={"path": "relative/dir"}).status_code == 400
    assert client.get("/api/localfs").json()["folders"]


def test_old_index_is_replaced_and_kept_as_backup(cfg):
    import sqlite3
    cfg.index_path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(str(cfg.index_path))
    old.executescript("CREATE TABLE messages(id TEXT PRIMARY KEY, subject TEXT); INSERT INTO messages VALUES ('a','old');"
                      "CREATE TABLE sources(id INTEGER PRIMARY KEY, path TEXT);")
    old.commit(); old.close()
    con = db.connect(cfg.index_path)
    assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert (cfg.index_path.parent / (cfg.index_path.name + ".before-0.7")).exists()
    assert (cfg.index_path.parent / "index-reset-notice.txt").exists()
    con.close()
    db.connect(cfg.index_path).close()  # a current index is left alone
    assert not (cfg.index_path.parent / (cfg.index_path.name + ".before-0.7-2")).exists()


def test_api_notice_and_dismiss(client, cfg):
    (cfg.index_path.parent / "index-reset-notice.txt").write_text("replaced", encoding="utf-8")
    assert client.get("/api/info").json()["index_notice"] == "replaced"
    assert client.post("/api/notice/dismiss", json={}).status_code == 200
    assert client.get("/api/info").json()["index_notice"] == ""


def test_remove_old_format_only_when_new_copy_exists(cfg):
    con = db.connect(cfg.index_path)
    store = Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst", cfg.my_addresses)
    mid = con.execute("SELECT id FROM messages").fetchone()[0]
    store.write(f"messages/2011/{mid}.json", b"{}")
    store.write(f"messages/2011/2011-01-01 0000 - old - {mid[:8]}.txt", b"t")
    store.write("messages/2011/" + "f" * 32 + ".json", b"{}")  # a message that was never re-imported
    res = files.remove_old_format(con, store)
    assert res == {"removed": 2, "kept_not_in_new_format": 1}
    assert files.verify(con, store)["ok"]


def test_remove_old_format_requires_confirmation(client):
    assert client.post("/api/files/remove-old-format", json={}).status_code == 400
    assert client.post("/api/files/remove-old-format", json={"confirm": True}).status_code == 200


def test_sanitize_shows_a_page_whose_head_was_never_closed():
    out = htmlclean.sanitize("<html><head><xml><title>t</title><body><p>Hello</p><script>x()</script>")
    assert out == "<p>Hello</p>"

import json

from emailarchive import cleanup, db, files, ingest, search
from emailarchive.pst_reader import RawAttachment, RawMessage
from emailarchive.store import Store
from .conftest import FX
from .test_contacts import F, box, person  # noqa: F401 - box is a fixture


def mail(n, *atts, folder="/Inbox", **k):
    return RawMessage(folder, f"mail {n}", "", f"p{n}@x.test", "2015-02-03T04:05:06", f"<{n}@x>", body=f"word{n}", attachments=list(atts), message_class="IPM.Note", **k)


def wrap(m, name=""):
    return RawAttachment(name or m.subject, b"", embedded=True, message=m)


def one(con, sql, *a):
    return con.execute(sql, a).fetchone()[0]


def record(box, subject):
    return json.loads(box.store.read(one(box.con, "SELECT rel_path FROM messages WHERE subject=?", subject)))


def clean(box):
    v = files.verify(box.con, box.store)
    assert v["ok"] and not v["unindexed_files"], v


def test_real_file(tmp_path):
    con, store = db.connect(tmp_path / "index.db"), Store(tmp_path / "nas")
    r = ingest.ingest_pst(con, store, FX / "pstsdk-submessage.pst")
    assert r["added"] == 1 and r["attached_emails"] == 1
    child = con.execute("SELECT * FROM messages WHERE attached_only=1").fetchone()
    assert child["subject"] and child["body"].strip()
    parent = store.read(one(con, "SELECT readable_path FROM messages WHERE attached_only=0")).decode()
    assert "Attached emails:" in parent and child["id"][:8] in parent and "could not be read" not in parent
    assert "Attached to:" in store.read(child["readable_path"]).decode()


def test_nested_emails_keep_their_attachments_and_are_searchable(box):
    inner = mail(3, RawAttachment("deep.txt", b"deep"))
    r = box([mail(1, wrap(mail(2, wrap(inner))), RawAttachment("top.txt", b"top"))])
    assert (r["added"], r["attached_emails"], r["attachments"]) == (1, 2, 2)
    hit = search.search(box.con, "word3")["results"][0]
    assert hit["attached_only"] == 1 and hit["attachments"][0]["orig_name"] == "deep.txt"
    clean(box)
    before = [tuple(x) for x in box.con.execute("SELECT * FROM attached_emails ORDER BY parent_id")]
    files.repair(box.con, box.store)
    assert before == [tuple(x) for x in box.con.execute("SELECT * FROM attached_emails ORDER BY parent_id")] and len(before) == 2
    assert one(box.con, "SELECT COUNT(*) FROM messages WHERE attached_only=1") == 2


def test_attached_email_also_filed_on_its_own_is_stored_once(box):
    for order in ([mail(1, wrap(mail(2))), mail(2, folder="/Sent")], [mail(4, folder="/Sent"), mail(3, wrap(mail(4)))]):
        box(order)
    assert one(box.con, "SELECT COUNT(*) FROM messages") == 4 == one(box.con, "SELECT COUNT(*) FROM msg_fts")
    assert one(box.con, "SELECT COUNT(*) FROM messages WHERE attached_only=1") == 0
    assert one(box.con, "SELECT folder FROM messages WHERE subject='mail 2'") == "/Sent" == record(box, "mail 2")["folder"]
    box([mail(5, wrap(mail(6)))])
    box([mail(6, folder="/Later")])
    assert record(box, "mail 6")["folder"] == "/Later" and "attached_only" not in record(box, "mail 6")
    clean(box)


def test_items_with_nothing_to_identify_them_do_not_collide(box):
    blank = lambda name: wrap(RawMessage("/", "", "", "", "", "", attachments=[RawAttachment(name, name.encode())]), "untitled")
    r = box([mail(1, blank("a"), blank("b")), mail(2, blank("c")), mail(3, wrap(mail(3)))])
    assert r["attached_emails"] == 4 and one(box.con, "SELECT COUNT(*) FROM attachments") == 3
    clean(box)


def test_unreadable_attached_email_is_named_and_damage_is_listed(box):
    r = box([mail(1, RawAttachment("Lost", b"", embedded=True), problems=["attached email 1: bad block"])])
    assert r["damaged"] == 1 and record(box, "mail 1")["embedded_messages"] == ["Lost"]
    assert ingest.damaged_items(box.con, r["source_id"])[0]["subject"] == "mail 1"
    a, b = (RawMessage("/Inbox", "[unreadable message: x]", "", "", "", "", problems=["x"], place=p) for p in ("/Inbox#1", "/Inbox#2"))
    assert box([a, b])["added"] == 2


def test_attached_contact_goes_to_the_address_book_too(box):
    card = RawMessage("/", "Ann Lee", "", "", "2011-01-01T00:00:00", "", message_class="IPM.Contact", contact=person(F("phone", "404 555 0100", "Mobile"), first="Ann", last="Lee"))
    box([mail(1, wrap(card))])
    assert one(box.con, "SELECT COUNT(*) FROM contacts") == 1 and "Phone (Mobile): 404 555 0100" in record(box, "Ann Lee")["body"]


def test_older_import_gets_its_attached_emails(box):
    parent = mail(1, RawAttachment("mail 2", b"", embedded=True))
    box([parent])
    assert "embedded_messages" in record(box, "mail 1")
    r = box([mail(1, wrap(mail(2)))])
    assert (r["added"], r["duplicates"], r["attached_emails"]) == (0, 1, 1)
    assert record(box, "mail 1")["attached_emails"][0]["name"] == "mail 2" and "embedded_messages" not in record(box, "mail 1")
    assert one(box.con, "SELECT has_attachments FROM messages WHERE subject='mail 1'") == 1 and one(box.con, "SELECT COUNT(*) FROM msg_fts") == 2
    assert box([mail(1, wrap(mail(2)))])["attached_emails"] == 0
    clean(box)


def test_cleanup_removes_folders_but_nothing_shared(box):
    shared, own = RawAttachment("shared.txt", b"s"), RawAttachment("own.txt", b"o")
    box([mail(1, shared), mail(2, shared, own, wrap(mail(3)), wrap(mail(1)), folder="/Top/RSS Feeds/Latest"), mail(4, folder="/Deleted Items/MSNBC News"),
         mail(5, folder="/My RSS Feeds notes"), mail(6, wrap(mail(4)))])
    found = cleanup.in_folders(box.con, ["rss feeds", "MSNBC News"])
    assert len(found["ids"]) == 2 and set(found["folders"]) == {"/Top/RSS Feeds/Latest", "/Deleted Items/MSNBC News"}
    assert cleanup.remove_messages(box.con, box.store, found["ids"]) == 2  # mail 4 is still attached to mail 6
    cleanup.rebuild_addresses(box.con)
    assert {r[0] for r in box.con.execute("SELECT subject FROM messages")} == {"mail 1", "mail 4", "mail 5", "mail 6"}
    assert one(box.con, "SELECT COUNT(*) FROM msg_fts") == 4 and {p.name for p in (box.root / "attachments").iterdir()} == {"shared.txt"}
    assert {r[0]: r[1] for r in box.con.execute("SELECT email, count FROM addresses")} == {f"p{n}@x.test": 1 for n in (1, 4, 5, 6)}
    clean(box)


def test_skipped_folders_and_feeds_are_not_imported(cfg, tmp_path):
    con, store = db.connect(cfg.index_path), Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst")
    folder = con.execute("SELECT folder FROM messages").fetchone()[0].split("/")[-1]
    con2 = db.connect(tmp_path / "b.db")
    r = ingest.ingest_pst(con2, Store(tmp_path / "b"), FX / "pstsdk-sample1.pst", skip_folders=[folder.upper()])
    assert (r["total"], r["added"], r["feeds"]) == (1, 0, 1)


def test_cleanup_api(client, cfg):
    import time
    con = db.connect(cfg.index_path)
    ingest.ingest_pst(con, Store(cfg.store_root), FX / "pstsdk-sample1.pst")
    name = con.execute("SELECT folder FROM messages").fetchone()[0].split("/")[-1]
    assert client.get("/api/cleanup/folders").json()["total"] == 0
    assert client.post("/api/settings", json={"skip_folders": [name, " ", name]}).status_code == 200
    assert client.get("/api/info").json()["skip_folders"] == [name]
    assert client.get("/api/cleanup/folders").json()["total"] == 1
    assert client.post("/api/cleanup/folders", json={}).status_code == 400
    job = client.post("/api/cleanup/folders", json={"confirm": True}).json()["job"]
    for _ in range(100):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done" and j["removed"] == 1 and client.get("/api/info").json()["messages"] == 0


def test_message_api_links_both_ways(client, cfg):
    con = db.connect(cfg.index_path)
    ingest.ingest_pst(con, Store(cfg.store_root), FX / "pstsdk-submessage.pst")
    pid, cid = con.execute("SELECT parent_id, child_id FROM attached_emails").fetchone()
    assert client.get(f"/api/messages/{pid}").json()["attached_emails"][0]["id"] == cid
    child = client.get(f"/api/messages/{cid}").json()
    assert child["attached_to"][0]["id"] == pid and child["attached_only"]

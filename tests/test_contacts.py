import csv
import io
import json

import pytest

from emailarchive import addressbook, contacts, db, files, ingest, outlook_contacts
from emailarchive.pst_reader import RawAttachment, RawMessage
from emailarchive.store import Store
from .conftest import FX


def F(field, value, label="", **parts):
    return {"field": field, "label": label, "value": value, **({"parts": parts} if parts else {})}


def person(*fields, first="", last="", kind="person"):
    names = [F("full_name", f"{first} {last}".strip()), F("first_name", first), F("last_name", last)]
    return {"kind": kind, "fields": [f for f in names if f["value"]] + list(fields)}


def item(contact, n=0, atts=()):
    return RawMessage("/Contacts", contacts.display_name(contact), "", "", f"2010-01-01T00:00:{n:02d}", "", message_class="IPM.Contact",
                      contact=contact, attachments=list(atts))


@pytest.fixture
def box(tmp_path, monkeypatch):
    """run(items) imports them as one file."""
    con, store = db.connect(tmp_path / "index.db"), Store(tmp_path / "nas")
    count = [0]

    def run(items, **k):
        count[0] += 1
        pst = tmp_path / f"f{count[0]}.pst"
        pst.write_bytes(str(count[0]).encode())
        monkeypatch.setattr(ingest, "read_pst", lambda p, s=(): iter(items))
        monkeypatch.setattr(ingest, "count_messages", lambda p: len(items))
        return ingest.ingest_pst(con, store, pst, **k)
    run.con, run.store, run.root = con, store, tmp_path / "nas"
    return run


def everyone(box):
    return list(contacts.everyone(box.con))


def test_real_file_with_contact_and_group(tmp_path):
    con, store = db.connect(tmp_path / "index.db"), Store(tmp_path / "nas")
    r = ingest.ingest_pst(con, store, FX / "dist-list.pst")
    assert r["contacts_new"] == 2 and r["damaged"] == 0
    kinds = {c["kind"]: c for c in contacts.everyone(con)}
    assert contacts.values(kinds["person"], "email") and contacts.values(kinds["group"], "member")
    assert not con.execute("SELECT 1 FROM messages WHERE folder LIKE '%Contacts%'").fetchone()
    assert files.verify(con, store)["ok"] and not files.verify(con, store)["unindexed_files"]
    assert ingest.ingest_pst(con, store, FX / "dist-list.pst", force=True)["contacts_same"] == 2


def test_same_person_from_two_files_keeps_every_value(box):
    box([item(person(F("email", "jo@x.test"), F("phone", "(404) 555-0100", "Mobile"), F("address", "1 Elm\nAtlanta", "Home", street="1 Elm", city="Atlanta"), first="Jo", last="Lee"))])
    r = box([item(person(F("email", "JO@x.test"), F("phone", "+1 404.555.0100", "Business"), F("phone", "212-555-0111", "Mobile"), F("company", "Acme"), first="Joanne", last="Lee"))])
    assert r["contacts_merged"] == 1
    c, = everyone(box)
    assert contacts.values(c, "phone") == ["(404) 555-0100", "212-555-0111"] and c["fields"][4]["label"] == "Mobile / Business"
    assert contacts.values(c, "company") == ["Acme"] and contacts.values(c, "first_name") == ["Jo", "Joanne"] and len(c["sources"]) == 2
    assert len(list((box.root / "contacts").iterdir())) == 1 == len(list((box.root / "_data/contacts").iterdir()))


def test_couple_sharing_an_address_and_namesakes_stay_apart(box):
    box([item(person(F("email", "home@x.test"), first="Ann", last="Lee")), item(person(F("email", "home@x.test"), first="Bob", last="Lee"), 1),
         item(person(F("email", "a@one.test"), F("company", "One"), first="John", last="Smith"), 2),
         item(person(F("email", "b@two.test"), F("company", "Two"), first="John", last="Smith"), 3)])
    assert len(everyone(box)) == 4


def test_name_only_and_shared_phone_merge(box):
    box([item(person(first="Ann", last="Lee")), item(person(F("phone", "404-555-0100"), first="Ann", last="Lee"), 1),
         item(person(F("phone", "1 404 555 0100"), F("email", "ann@x.test"), first="Ann", last="Lee"), 2)])
    c, = everyone(box)
    assert contacts.values(c, "phone") == ["404-555-0100"] and contacts.values(c, "email") == ["ann@x.test"]


def test_a_contact_that_links_two_entries_joins_them_and_removes_the_files(box):
    box([item(person(F("email", "a@x.test"), first="Ann", last="Lee")), item(person(F("email", "b@x.test"), first="Ann", last="Lee"), 1)])
    assert len(everyone(box)) == 2
    box([item(person(F("email", "a@x.test"), F("email", "b@x.test"), first="Ann", last="Lee"))])
    c, = everyone(box)
    assert contacts.values(c, "email") == ["a@x.test", "b@x.test"]
    assert files.verify(box.con, box.store)["unindexed_files"] == [] and files.verify(box.con, box.store)["ok"]


def test_blank_contacts_are_counted_and_groups_merge_by_name(box):
    g = lambda *m: {"kind": "group", "fields": [F("full_name", "Team")] + [F("member", x) for x in m]}
    r = box([item({"kind": "person", "fields": []}), item(g("a@x.test")), item(g("a@x.test", "b@x.test"), 1), item(person(F("email", "t@x.test"), first="Team"), 2)])
    assert r["contacts_blank"] == 1 and sorted(c["kind"] for c in everyone(box)) == ["group", "person"]
    assert contacts.search(box.con, "", "group")["results"][0]["members"] == 2


def test_photo_repair_rename_and_delete(box):
    box([item(person(F("email", "a@x.test"), first="Ann", last="Lee"), atts=[RawAttachment("ContactPicture.jpg", b"\xff\xd8\xffx")])])
    con, store = box.con, box.store
    files.rename(con, store, "attachments/ContactPicture.jpg", "ann.jpg")
    r = files.repair(con, store)
    assert r["contacts_rebuilt"] == 1 and r["messages_rebuilt"] == 0 and not r["unreadable"]
    c, = everyone(box)
    assert c["attachments"][0]["rel_path"] == "attachments/ann.jpg" and files.verify(con, store)["ok"]
    assert contacts.delete(con, store, c["id"]) and not contacts.delete(con, store, c["id"])
    assert not [p for p in box.root.rglob("*") if p.is_file()] and files.verify(con, store)["ok"]


def test_search_finds_phone_however_written_and_escapes_wildcards(box):
    box([item(person(F("phone", "(404) 555-0100"), F("notes", "met at 100% club"), first="Ann", last="Lee")), item(person(F("phone", "212 555 9999"), first="Bo", last="Ray"), 1)])
    n = lambda q: contacts.search(box.con, q)["total"]
    assert (n("404-555"), n("4045550100"), n("ann lee"), n("100%"), n("_"), n("%%"), n("")) == (1, 1, 1, 1, 0, 0, 2)
    assert [x["name"] for x in contacts.search(box.con)["results"]] == ["Ann Lee", "Bo Ray"]


def test_exports_keep_everything(box):
    box([item(person(F("company", "Acme, Inc"), F("company", "Beta"), F("job_title", "CTO"), F("email", "a@x.test"), F("email", "b@x.test"), F("email", "c@x.test"),
                     F("phone", "+1 404 555 0100", "Mobile"), F("phone", "404 555 0101", "Business fax"),
                     F("address", "1 Elm\nRome GA", "Home", street="1 Elm", city="Rome", state="GA", zip="30161"), F("manager", "Kim"),
                     F("notes", "=cmd\nline two; and é" + "x" * 100), first="Ann", last="Lee"))])
    row, = csv.DictReader(io.StringIO(contacts.to_csv(everyone(box)).lstrip("\ufeff")))
    assert (row["email_1"], row["email_2"], row["phone_mobile"], row["home_city"], row["title"]) == ("a@x.test", "b@x.test", "+1 404 555 0100", "Rome", "CTO")
    assert row["notes"].startswith("'=cmd") and all(x in row["notes"] for x in ("c@x.test", "Business fax", "Manager: Kim", "Beta"))
    assert set(json.loads(contacts.to_json(everyone(box)))[0]) == set(contacts.FLAT)
    card = contacts.to_vcard(everyone(box))
    assert all(len(x.encode()) <= 75 for x in card.split("\r\n"))
    card = card.replace("\r\n ", "")
    assert "N:Lee;Ann;;;" in card and "ORG:Acme\\, Inc;" in card and "ADR;TYPE=HOME:;;1 Elm;Rome;GA;30161;" in card and "TEL;TYPE=WORK,FAX:404 555 0101" in card
    assert "Manager: Kim" in card and "Beta" in card and "line two\\; and é" in card and card.count("EMAIL") == 3


def test_odd_names_make_safe_files(box):
    box([item(person(F("email", "x@x.test"), first="A/B\\..", last=":*?\n<b>")), item(person(F("company", "CON")), 1), item(person(F("phone", "5550100")), 2)])
    assert files.verify(box.con, box.store)["ok"] and len(list((box.root / "contacts").iterdir())) == 3


def test_older_import_is_brought_up_to_date(box, monkeypatch):
    m = item(person(F("email", "a@x.test"), first="Ann", last="Lee"))
    mail = RawMessage("/Inbox", "hello", "", "b@x.test", "2010-01-01T00:00:00", "<1@x>", body="hi", message_class="IPM.Note")
    old = RawMessage(**{**m.__dict__, "contact": None})
    bad = RawMessage("/Inbox", "[unreadable message: no transport_headers]", "", "", "", "")
    rss = RawMessage("/News", "story", "", "", "2010-01-01T00:00:00", "", body="news", message_class="IPM.Post.Rss")
    with monkeypatch.context() as x:
        x.setattr(RawMessage, "is_rss", False)
        box([old, mail, bad, rss])
    box.con.execute("UPDATE sources SET reader=NULL")
    assert box.con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 4 and ingest.list_sources(box.con)[0]["import_again"]
    pst = box.root.parent / "f1.pst"
    monkeypatch.setattr(ingest, "read_pst", lambda p, s=(): iter([m, mail, rss]))
    assert ingest.check_files(box.con, [pst])[0]["import_again"]
    r = ingest.ingest_pst(box.con, box.store, pst)
    assert r["contacts_new"] == 1 and r["duplicates"] == 1 and r["feeds"] == 1
    assert [x[0] for x in box.con.execute("SELECT subject FROM messages")] == ["hello"]
    assert box.con.execute("SELECT COUNT(*) FROM msg_fts").fetchone()[0] == 1
    v = files.verify(box.con, box.store)
    assert v["ok"] and not v["unindexed_files"] and not any(s["import_again"] for s in ingest.list_sources(box.con))


def test_contact_api(client, cfg):
    con = db.connect(cfg.index_path)
    ingest.ingest_pst(con, Store(cfg.store_root), FX / "dist-list.pst")
    found = client.get("/api/contacts").json()
    assert found["total"] == 2 and client.get("/api/info").json()["contacts"] == 2
    cid = found["results"][0]["id"]
    c = client.get(f"/api/contacts/{cid}").json()
    assert client.get("/api/files/message", params={"path": c["vcf_path"]}).json() == {"contact": cid}
    for fmt in ("csv", "vcf", "json"):
        assert client.get(f"/api/export/contacts.{fmt}").status_code == 200
    assert client.get("/api/export/contacts.exe").status_code == 404 == client.get("/api/contacts/nope").status_code
    assert client.post("/api/contacts/delete", json={"id": cid}).status_code == 400
    assert client.post("/api/contacts/delete", json={"id": cid, "confirm": True}).status_code == 200
    assert client.get("/api/contacts").json()["total"] == 1
    assert client.get("/api/addresses", params={"q": "%"}).json()["total"] == 0 and client.get("/api/addresses").status_code == 200


def test_birthday_and_broken_values():
    import datetime as dt
    ticks = lambda *a: int((dt.datetime(*a) - dt.datetime(1601, 1, 1)).total_seconds() * 10**7).to_bytes(8, "little")
    assert outlook_contacts._day(ticks(1970, 5, 1, 5)) == "1970-05-01" == outlook_contacts._day(ticks(1970, 4, 30, 23))
    assert outlook_contacts._day(ticks(4501, 1, 1)) == "" == outlook_contacts._day(b"\xff" * 8) == outlook_contacts._day(b"")
    for raw in (b"", b"\xff\xff\xff\xff", b"\x02\0\0\0\x01", b"\x01\0\0\0\xff\xff\xff\xff"):
        assert isinstance(outlook_contacts._multi(raw, 0x101F), list)
    assert outlook_contacts._one_off(b"short") == ("", "")

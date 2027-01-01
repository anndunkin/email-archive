"""Loose .msg files: reading them, and importing a file or a folder of them."""
import datetime as dt
import json
import os
import struct

import pytest
from fastapi.testclient import TestClient

from emailarchive import db, files, ingest, msg_reader, ole
from emailarchive.api import create_app, list_local
from emailarchive.config import Config
from emailarchive.pst_reader import RawMessage
from emailarchive.rtf import rtf_to_html
from emailarchive.store import Store

H = {"X-Requested-With": "emailarchive"}
SENT = dt.datetime(2006, 4, 3, 15, 30)


def storage(head, text=(), fixed=(), binary=(), **parts):
    s, rows = ole.Storage(), b""
    for key, value in dict(text).items():
        data = value.encode("utf-16-le")
        s[f"__substg1.0_{key:04X}001F"] = data
        rows += struct.pack("<HHIII", 0x1F, key, 6, len(data) + 2, 0)
    for key, data in dict(binary).items():
        s[f"__substg1.0_{key:04X}0102"] = data
        rows += struct.pack("<HHIII", 0x102, key, 6, len(data), 0)
    for key, value in dict(fixed).items():
        if isinstance(value, dt.datetime):
            ticks = int((value - dt.datetime(1601, 1, 1)).total_seconds()) * 10_000_000
            rows += struct.pack("<HHIQ", 0x40, key, 6, ticks)
        else:
            rows += struct.pack("<HHIQ", 3, key, 6, value)
    s[msg_reader.PROPERTIES] = bytes(head) + rows
    s.update(parts)
    return s


def person(name, address, kind=1):
    return storage(8, {0x3001: name, 0x39FE: address}, {0x0C15: kind})


def message(subject="Hello", body="Some text for this email", sent=SENT, sender="Pat Doe", address="pat@example.com", cls="IPM.Note",
            headers="", files=(), text=(), binary=(), head=32, own_id=""):
    t = {0x001A: cls, 0x0037: subject, 0x1000: body, 0x0C1A: sender, 0x0C1F: address, **dict(text)}
    if headers:
        t[0x007D] = headers
    if own_id:
        t[0x1035] = own_id
    s = storage(head, t, {0x0E06: sent, 0x0039: sent} if sent else {}, binary)
    s["__recip_version1.0_#00000000"] = person("Ann", "ann@example.com")
    for i, f in enumerate(files):
        s[f"__attach_version1.0_#{i:08X}"] = f
    return s


def attached_file(name, data):
    return storage(8, {0x3707: name}, {0x3705: 1}, {0x3701: data})


def attached_storage(name, inner, method):
    s = storage(8, {0x3001: name}, {0x3705: method})
    s["__substg1.0_3701000D"] = inner
    return s


def save(path, root):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ole.write_tree(root))
    return path


def read(path):
    return list(msg_reader.read_msg(path))


@pytest.fixture
def archive(tmp_path):
    con = db.connect(tmp_path / "i.db")
    yield con, Store(tmp_path / "store")
    con.close()


def test_a_compound_file_survives_writing_and_reading():
    root = ole.Storage({"small": b"x" * 70, "empty": b"", "big": os.urandom(9_000_000), "edge": b"e" * 4096})
    root["folder"] = inner = ole.Storage({f"s{i}": bytes([i]) * (i * 40) for i in range(120)})
    inner.clsid = bytes(range(16))
    back = ole.read_tree(ole.write_tree(root))
    assert back == root and back["folder"].clsid == inner.clsid
    assert "folder" not in ole._root_streams(ole.write_tree(root))


def test_reading_everything_in_an_email(tmp_path):
    inner = message("Inner", "Inside", head=24, own_id="<in@x>")
    m = read(save(tmp_path / "a.msg", message(files=[attached_file("report.pdf", b"%PDF-1.4 x"), attached_storage("Inner", inner, 5)], own_id="<one@x>")))[0]
    assert (m.subject, m.body, m.sender_name, m.sender_email, m.message_id) == ("Hello", "Some text for this email", "Pat Doe", "pat@example.com", "<one@x>")
    assert m.date == SENT.isoformat() and not m.date_approximate and not m.problems
    assert m.recipients == [("to", "Ann", "ann@example.com")]
    assert m.attachments[0].name == "report.pdf" and m.attachments[0].data == b"%PDF-1.4 x"
    assert m.attachments[1].message.subject == "Inner" and m.attachments[1].message.message_id == "<in@x>"


def test_text_in_an_older_code_page(tmp_path):
    root = message()
    del root["__substg1.0_1000001F"]
    root["__substg1.0_1000001E"] = "Příliš žluťoučký".encode("cp1250")
    root[msg_reader.PROPERTIES] += struct.pack("<HHIQ", 3, 0x3FFD, 6, 1250)
    assert read(save(tmp_path / "a.msg", root))[0].body == "Příliš žluťoučký"


def test_formatting_packed_into_rich_text(tmp_path):
    rtf = rb"{\rtf1\ansi\ansicpg1252\fromhtml1 {\*\htmltag64 <p>}\htmlrtf {\htmlrtf0 It\rquote s {\*\htmltag84 <b>}\htmlrtf \b\htmlrtf0 bold{\*\htmltag92 </b>}{\*\htmltag72 </p>}}"
    assert rtf_to_html(rtf) == "<p>It\u2019s <b>bold</b></p>"
    raw = struct.pack("<III", len(rtf) + 12, len(rtf), 0x414C454D) + bytes(4) + rtf
    m = read(save(tmp_path / "a.msg", message(binary={0x1009: raw})))[0]
    assert "<b>bold</b>" in m.body_html and m.body == "Some text for this email"


def test_compressed_rich_text():
    # the example of the published format description (MS-OXRTFCP 3.1)
    raw = bytes.fromhex("2d0000002b0000004c5a4675f1c5c7a703000a007263706731323542320af32068656c090020627705b06c647d0a800fa0")
    assert msg_reader.decompress_rtf(raw) == b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world}\r\n"
    assert msg_reader.decompress_rtf(raw[:20]) and msg_reader.decompress_rtf(b"short") == b""


def test_dates(tmp_path):
    headed = read(save(tmp_path / "h.msg", message(sent=None, headers="Date: Mon, 03 Apr 2006 08:30:00 -0700\r\n\r\n")))[0]
    assert headed.date == "2006-04-03T15:30:00" and not headed.date_approximate
    p = save(tmp_path / "n.msg", message(sent=None))
    os.utime(p, (1181000000, 1181000000))
    bare = read(p)[0]
    assert bare.date.startswith("2007-06-04") and bare.date_approximate


def test_import_of_a_folder(tmp_path, archive):
    con, store = archive
    top = tmp_path / "Mail 2006"
    save(top / "April" / "one.msg", message("One", own_id="<1@x>"))
    save(top / "April" / "copy (1).msg", message("One", own_id="<1@x>"))
    save(top / "May" / "two.msg", message("Two", sent=None))
    save(top / "May" / "invite.msg", message("Invite", "Room 4", cls="IPM.Schedule.Meeting.Request"))
    save(top / "May" / "calendar.msg", message("Dentist", cls="IPM.Appointment"))
    save(top / "May" / "bounce.msg", message("Undeliverable: One", cls="REPORT.IPM.Note.NDR"))
    save(top / "May" / "full.msg", message("Your mailbox is over its size limit", cls="IPM.Note.StorageQuotaWarning"))
    (top / "May" / "broken.msg").write_bytes(b"not an email")
    (top / "notes.txt").write_text("not mail")
    steps = []
    res = ingest.ingest_pst(con, store, top, progress=steps.append)
    assert (res["total"], res["added"], res["duplicates"], res["skipped"], res["notices"], res["damaged"]) == (8, 4, 1, 1, 2, 1)
    assert steps[-1]["expected"] == 8
    rows = {r["subject"]: r for r in con.execute("SELECT * FROM messages")}
    assert rows["One"]["folder"] == "/Mail 2006/April" and rows["Invite"]["folder"] == "/Mail 2006/May"
    assert rows["Two"]["date_approximate"] == 1 and rows["One"]["date_approximate"] == 0
    assert b"(approximate)" in store.read(rows["Two"]["readable_path"])
    files.repair(con, store)
    assert con.execute("SELECT date_approximate FROM messages WHERE subject='Two'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1
    with pytest.raises(ingest.AlreadyIngested):
        ingest.ingest_pst(con, store, top)
    os.rename(top, tmp_path / "Renamed")
    with pytest.raises(ingest.AlreadyIngested):
        ingest.ingest_pst(con, store, tmp_path / "Renamed")
    again = ingest.ingest_pst(con, store, tmp_path / "Renamed", force=True)
    assert again["added"] == 0 and again["completed"] == 0


def pst_copy(con, store, **kw):
    """The same email as it would come from a .pst file."""
    base = dict(folder="/Inbox", subject="Budget", sender_name="Doe, Pat", sender_email="", date="2006-04-03T15:30:20", message_id="<b@x>",
                body="The numbers for next year are attached. Please look.", message_class="IPM.Note")
    run = ingest.Importer(con, store, 1, "x.pst", "d", set())
    m = RawMessage(**{**base, **kw})
    run.save_email(m, run.id_of(m))
    run.commit()
    run.writer.close()


@pytest.mark.parametrize("changes, added", [
    ({}, 0), ({"sent": SENT + dt.timedelta(hours=7)}, 0),  # another idea of the time zone
    ({"sent": SENT + dt.timedelta(minutes=20)}, 1), ({"sender": "Lee Roe"}, 1), ({"body": "Never mind, all is well."}, 1), ({"subject": "Budget 2"}, 1)])
def test_an_email_from_a_pst_file_is_recognised_without_its_message_id(tmp_path, archive, changes, added):
    con, store = archive
    pst_copy(con, store)
    p = save(tmp_path / "b.msg", message(**{"subject": "Budget", "body": "The numbers for next year are attached. Please look.", "address": "/O=HP/CN=PAT", **changes}))
    res = ingest.ingest_pst(con, store, p)
    assert (res["added"], res["duplicates"]) == (added, 1 - added)


def test_an_email_that_was_deleted_stays_deleted(tmp_path, archive):
    con, store = archive
    con.execute("INSERT INTO deleted VALUES ('gone', 'Old log', '2006-04-03T15:30:00')")
    con.commit()
    res = ingest.ingest_pst(con, store, save(tmp_path / "b.msg", message("Old log")))
    assert (res["added"], res["deleted"]) == (0, 1)


def test_a_pasted_object_is_a_file_again(tmp_path, archive):
    con, store = archive
    picture = b"BM" + struct.pack("<IHHI", 58, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0) + bytes(4)
    pasted = ole.Storage({"\x01Ole10Native": struct.pack("<I", len(picture)) + picture})
    p = save(tmp_path / "b.msg", message(files=[attached_storage("Picture", pasted, 6)]))
    m = read(p)[0]
    assert ole.read_tree(m.attachments[0].data) == pasted and m.attachments[1].data == picture
    ingest.ingest_pst(con, store, p)
    assert ingest.ingest_pst(con, store, p, force=True)["completed"] == 0


@pytest.mark.skipif(os.name != "nt", reason="the limit is a Windows one")
def test_names_longer_than_windows_normally_allows(tmp_path, archive):
    con, store = archive
    folder = tmp_path / "Long"
    folder.mkdir()
    full = msg_reader.long_path(folder / ("x" * 240 + ".msg"))
    with open(full, "wb") as f:
        f.write(ole.write_tree(message()))
    try:
        assert ingest.ingest_pst(con, store, folder)["added"] == 1
    finally:
        os.remove(full)


@pytest.mark.parametrize("cut", [0, 8, 511, 600, 1500, 3000])
def test_a_cut_off_file_does_not_stop_the_import(tmp_path, archive, cut):
    con, store = archive
    save(tmp_path / "m" / "good.msg", message("Good"))
    (tmp_path / "m" / "bad.msg").write_bytes(ole.write_tree(message(body="y" * 9000))[:cut])
    ingest.ingest_pst(con, store, tmp_path / "m")
    assert con.execute("SELECT COUNT(*) FROM messages WHERE subject='Good'").fetchone()[0] == 1


def test_a_folder_inside_itself_does_not_loop():
    raw = bytearray(ole.write_tree(ole.Storage({"a": ole.Storage({"b": b"1"})})))
    first_dir = struct.unpack_from("<I", raw, 48)[0]
    struct.pack_into("<I", raw, (first_dir + 1) * 512 + 128 + 76, 1)
    assert list(ole.read_tree(bytes(raw))) == ["a"]


def test_screens(tmp_path):
    import time
    mail = tmp_path / "mail"
    p = save(mail / "sub" / "one.msg", message())
    (tmp_path / "none").mkdir()
    cfg = Config(tmp_path / "cfg")
    cfg.update(store_root=tmp_path / "s")
    c = TestClient(create_app(cfg, token=""), base_url="http://127.0.0.1:8765")
    assert c.post("/api/location/home", json={"allow_local": True}, headers=H).status_code == 200

    def run(path, body):
        r = c.post(path, json=body, headers=H)
        assert r.status_code == 200, r.text
        for _ in range(200):
            j = c.get("/api/jobs/" + r.json()["job"]).json()
            if j["status"] in ("done", "error", "skipped"):
                return j
            time.sleep(0.05)
    assert [f["name"] for f in list_local(str(mail / "sub"), True)["files"]] == ["one.msg"]
    assert run("/api/sources/check", {"path": str(mail)})["files"][0]["already_ingested"] is False
    assert run("/api/ingest/path", {"path": str(mail)})["result"]["added"] == 1
    assert run("/api/sources/check", {"path": str(mail)})["files"][0]["already_ingested"] is True
    assert run("/api/ingest/path", {"path": str(mail)})["status"] == "skipped"
    assert run("/api/ingest/path", {"path": str(p)})["result"]["duplicates"] == 1
    for bad in ("", str(tmp_path / "none"), str(tmp_path / "missing.msg")):
        assert c.post("/api/ingest/path", json={"path": bad}, headers=H).status_code == 400
    r = c.post("/api/ingest/upload", files={"file": ("one.msg", p.read_bytes())}, headers=H)
    assert r.status_code == 200
    assert json.dumps(r.json())


@pytest.mark.parametrize("shown, expected", [("word " * 51, True), ("word \u2013 word\u2026 " * 15 + "wo", True), ("Another text", False), ("", True)])
def test_a_signed_email_is_not_cut_off(tmp_path, shown, expected):
    full = "word " * 200 + "the end"
    whole = ("MIME-Version: 1.0\r\nContent-Type: multipart/signed; protocol=\"application/pkcs7-signature\"; micalg=sha1; boundary=\"b\"\r\n\r\n"
             "--b\r\nContent-Type: text/plain\r\n\r\n" + full + "\r\n--b\r\nContent-Type: application/pkcs7-signature\r\n\r\nx\r\n--b--\r\n").encode()
    p = save(tmp_path / "s.msg", message(body=shown, cls="IPM.Note.SMIME.MultipartSigned", files=[attached_file("smime.p7m", whole)]))
    m = read(p)[0]
    assert m.body.strip().endswith("the end") is expected and (expected or m.body.strip() == shown)

def test_an_offline_mailbox_is_imported_like_a_pst_file(tmp_path, client):
    import shutil
    import time
    p = tmp_path / "mail" / "box.ost"
    p.parent.mkdir()
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures", "pstsdk-sample1.pst"), p)
    assert [f["name"] for f in list_local(str(p.parent), True)["files"]] == ["box.ost"]
    results = []
    for path, body in (("/api/sources/check", p.parent), ("/api/ingest/path", p)):
        job = client.post(path, json={"path": str(body)}).json()["job"]
        for _ in range(200):
            j = client.get("/api/jobs/" + job).json()
            if j["status"] in ("done", "error"):
                break
            time.sleep(0.05)
        results.append(j)
    assert results[0]["files"][0]["already_ingested"] is False
    assert results[1]["status"] == "done" and results[1]["result"]["added"] >= 1

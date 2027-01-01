"""1.3.0: categories, pasted objects, signed emails, links to online files, completing saved emails, busy database."""
import base64
import json
import sqlite3
import struct
import threading
import time
from email.message import EmailMessage

import pytest

from emailarchive import db, files, ingest, ole, search, signed, update
from emailarchive.config import OUTLOOK_RECORDS, Config
from emailarchive.pst_reader import RawAttachment, RawMessage
from .test_attached_emails import clean, mail, one, record, wrap
from .test_contacts import box  # noqa: F401 - a fixture

DIB = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 24, 0, 16, 0, 0, 0, 0) + bytes(range(16))
BMP = ole.dib_to_bmp(DIB)


def compound(streams: dict) -> bytes:
    """A small compound file: every stream is padded to 4096 bytes, so no mini stream is needed."""
    names, body, fat, entries = list(streams), b"", [0xFFFFFFFD], []
    dir_sectors = (len(names) + 1 + 3) // 4
    fat += [i + 2 for i in range(dir_sectors - 1)] + [0xFFFFFFFE]
    for n in names:
        data = streams[n].ljust(4096, b"\0")
        data += b"\0" * (-len(data) % 512)
        first, count = len(fat), len(data) // 512
        fat += [first + k + 1 for k in range(count - 1)] + [0xFFFFFFFE]
        entries.append((n, 2, first, max(4096, len(streams[n]))))
        body += data

    def entry(name, kind, right, child, start, size):
        raw = name.encode("utf-16-le") + b"\0\0"
        return raw.ljust(64, b"\0") + struct.pack("<HBBIII", len(raw), kind, 1, 0xFFFFFFFF, right, child) + bytes(36) + struct.pack("<IQ", start, size)
    folder = entry("Root Entry", 5, 0xFFFFFFFF, 1, 0xFFFFFFFE, 0)
    for i, (n, kind, start, size) in enumerate(entries, 1):
        folder += entry(n, kind, i + 1 if i < len(entries) else 0xFFFFFFFF, 0xFFFFFFFF, start, size)
    folder = folder.ljust(dir_sectors * 512, b"\0")
    head = ole.SIGNATURE + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(10)
    head += struct.pack("<IIIIIIIII", 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0, 0) + struct.pack("<108I", *[0xFFFFFFFF] * 108)
    assert len(fat) <= 128
    return head + struct.pack("<128I", *(fat + [0xFFFFFFFF] * (128 - len(fat)))) + folder + body


def native(name: bytes, content: bytes) -> bytes:
    inner = struct.pack("<H", 2) + name + b"\0C:\\x\\" + name + b"\0" + struct.pack("<II", 3, 4) + b"tmp\0" + struct.pack("<I", len(content)) + content
    return struct.pack("<I", len(inner)) + inner


def preview(fmt: int, data: bytes) -> bytes:
    return struct.pack("<IIIIIIIIII", 0xFFFFFFFF, fmt, 4, 1, 0xFFFFFFFF, 2, 0, 500, 500, len(data)) + data


def metafile(dib: bytes) -> bytes:
    rec = struct.pack("<IH", (6 + 22 + len(dib)) // 2, 0x0F43) + bytes(22) + dib
    return struct.pack("<HHHIHIH", 1, 9, 0x300, 9 + len(rec) // 2 + 3, 0, len(rec) // 2, 0) + rec + struct.pack("<IH", 3, 0)


def test_pictures_and_files_inside_pasted_objects():
    name, data = ole.extract("ATT00001", compound({"\x01Ole": b"x", "CONTENTS": DIB}))
    assert name == "ATT00001.bmp" and data[:2] == b"BM" and data[14:14 + len(DIB)] == DIB
    assert ole.extract("a.ole", compound({"\x01Ole10Native": native(b"plan.txt", b"hello")})) == ("plan.txt", b"hello")
    assert ole.extract("a", compound({"\x01Ole10Native": struct.pack("<I", len(BMP)) + BMP})) == ("a.bmp", BMP)
    assert ole.extract("a", compound({"\x02OlePres000": preview(8, DIB)})) == ("a.bmp", BMP)
    big = struct.pack("<IiiHHIIiiII", 40, 10, 10, 1, 24, 0, 320, 0, 0, 0, 0) + bytes(320)
    assert ole.extract("a", compound({"\x02OlePres000": preview(3, metafile(big))})) == ("a.bmp", ole.dib_to_bmp(big))
    name, data = ole.extract("a", compound({"\x02OlePres000": preview(3, metafile(b"")[:18] + struct.pack("<IH", 3, 0))}))
    assert name == "a.wmf" and data[:4] == b"\xd7\xcd\xc6\x9a"
    assert ole.extract("b", compound({"CONTENTS": data}))[0] == "b.wmf"
    emf = struct.pack("<II", 1, 108) + bytes(32) + b" EMF" + bytes(64)
    for before in (b"", b"\x6c\0\0\0"):
        name, data = ole.extract("c", compound({"CONTENTS": before + emf}))
        assert name == "c.emf" and data.startswith(emf)
    assert ole.extract("shot", BMP) == ("shot.bmp", BMP)


def test_documents_and_damaged_objects_are_left_alone():
    assert ole.extract("a", compound({"WordDocument": b"x", "CONTENTS": DIB})) is None
    assert ole.document_extension(compound({"PowerPoint Document": b"x"})) == ".ppt"
    good = compound({"\x01Ole10Native": native(b"plan.txt", b"hello"), "\x02OlePres000": preview(3, metafile(DIB))})
    for data in (b"", b"BM", ole.SIGNATURE, good[:700], good[:1500], ole.SIGNATURE + b"\xff" * 3000):
        assert ole.extract("a", data) is None
    for i in range(0, len(good), 37):  # any damaged byte may lose the picture, but never stops an import
        ole.extract("a", good[:i] + b"\xff" + good[i + 1:])


def der(tag, *parts):
    body = b"".join(parts)
    n = len(body)
    size = bytes([n]) if n < 128 else bytes([0x82]) + n.to_bytes(2, "big")
    return bytes([tag]) + size + body


def signed_block(content: bytes, oid=signed.SIGNED_DATA, pieces=False) -> bytes:
    octets = b"\x24\x80" + der(4, content[:50]) + der(4, content[50:]) + b"\0\0" if pieces else der(4, content)
    inner = der(0x30, der(6, b"\x2a\x86\x48\x86\xf7\x0d\x01\x07\x01"), der(0xA0, octets))
    return der(0x30, der(6, oid), der(0xA0, der(0x30, der(2, b"\1"), der(0x31), inner, der(0x31))))


def message(html=False) -> bytes:
    m = EmailMessage()
    m.set_content("Signed words here")
    if html:
        m = EmailMessage()
        m.set_content("<p>Signed <b>markup</b></p>", subtype="html")
    m.add_attachment(b"%PDF-1", maintype="application", subtype="pdf", filename="deal.pdf")
    return m.as_bytes()


def test_signed_emails_are_read():
    for block in (signed_block(message()), signed_block(message(), pieces=True), base64.encodebytes(signed_block(message())), message()):
        c = signed.read(block)
        assert "Signed words here" in c.text and c.files == [("deal.pdf", b"%PDF-1", "")]
    outer = EmailMessage()
    outer.add_attachment(signed_block(message(True)), maintype="application", subtype="pkcs7-mime", filename="smime.p7m")
    assert "<b>markup</b>" in signed.read(outer.as_bytes()).html
    inner = EmailMessage()
    inner["Subject"] = "Forwarded one"
    inner.set_content("inside")
    outer = EmailMessage()
    outer.set_content("see attached")
    outer.add_attachment(inner)
    assert signed.read(outer.as_bytes()).files[0][0] == "Forwarded one.eml"


def test_encrypted_and_damaged_blocks_are_refused():
    good = signed_block(message())
    for data in (b"", b"0", b"\x30\x80", signed_block(message(), oid=b"\x2a\x86\x48\x86\xf7\x0d\x01\x07\x03"), good[:60], b"\x30\x80" * 5000, b"plain text"):
        assert signed.read(data) is None
    for i in range(0, 120):
        signed.read(good[:i] + b"\xff" + good[i + 1:])


def typed(n, cls, **k):
    m = mail(n, **k)
    m.message_class = cls
    return m


def test_categories(box, client, cfg):
    box([mail(1), typed(2, "IPM.StickyNote"), typed(3, "IPM.Note.Microsoft.Conversation"), typed(4, "IPM.Activity")])
    found = lambda k, q="": {(r["subject"], r["kind"]) for r in search.search(box.con, q, kind=k)["results"]}
    assert found("note") == {("mail 2", "note")} and found("chat") == {("mail 3", "chat")} and found("journal") == {("mail 4", "journal")}
    assert found("email") == {("mail 1", "email")} and len(found("")) == 4 and found("note", "word1") == set()
    files.repair(box.con, box.store)
    assert found("chat") == {("mail 3", "chat")}
    assert client.get("/api/search?kind=note").json()["total"] == 0


def test_links_to_online_files(box):
    m = mail(1, RawAttachment("plan.docx", b"", link="https://x.test/plan.docx"), RawAttachment("odd", b"", link="javascript:alert(1)"))
    r = box([m])
    assert r["damaged"] == 0 and r["attachments"] == 0 and one(box.con, "SELECT COUNT(*) FROM web_links") == 2
    page = box.store.read(one(box.con, "SELECT readable_path FROM messages")).decode()
    assert 'href="https://x.test/plan.docx"' in page and 'href="javascript' not in page
    files.repair(box.con, box.store)
    assert one(box.con, "SELECT COUNT(*) FROM web_links") == 2
    clean(box)


def test_link_replaces_damage_noted_by_an_earlier_version(box):
    box([mail(1, problems=["attachment plan.docx: no size"])])
    assert box([mail(1, RawAttachment("plan.docx", b"", link="https://x.test/p"))])["completed"] == 1
    assert "problems" not in record(box, "mail 1") and one(box.con, "SELECT url FROM web_links") == "https://x.test/p"


@pytest.mark.parametrize("together", [False, True])
def test_fuller_copy_completes_the_saved_one(box, together):
    short = mail(1, RawAttachment("a.txt", b"a"), RawAttachment("image001.png", b"low"))
    full = mail(1, RawAttachment("a.txt", b"a"), RawAttachment("b.pdf", b"b"), RawAttachment("image001.png", b"high"), wrap(mail(2)))
    full.body = "word1 and a good deal more text, write to new@x.test"
    full.body_html = "<p>word1 <b>and</b> a good deal more text, write to new@x.test</p>"
    if together:
        r = box([short, full])
    else:
        box([short])
        r = box([full])
    assert r["completed"] == 1 and r["duplicates"] == 1 and box([full, short])["completed"] == 0
    rec = record(box, "mail 1")
    assert [a["orig_name"] for a in rec["attachments"]] == ["a.txt", "image001.png", "b.pdf"] and rec["attached_emails"][0]["name"] == "mail 2"
    assert "<b>and</b>" in rec["body_html"] and search.search(box.con, "good deal")["total"] == 1 == search.search(box.con, "word1")["total"]
    assert one(box.con, "SELECT COUNT(*) FROM msg_fts") == 2 and one(box.con, "SELECT COUNT(*) FROM addresses WHERE email='new@x.test'") == 1
    clean(box)
    before = [tuple(x) for x in box.con.execute("SELECT msg_id, orig_name FROM attachments ORDER BY 1, 2")]
    files.repair(box.con, box.store)
    assert before == [tuple(x) for x in box.con.execute("SELECT msg_id, orig_name FROM attachments ORDER BY 1, 2")]


def series(subject, *atts):
    m = mail(1, *atts)
    m.subject = subject
    return m


def test_meetings_of_a_series_are_kept_apart(box):
    january, june = series("ARC Meeting - 1/9"), series("ARC Meeting - 6/5", RawAttachment("packet.pdf", b"p"))
    box([mail(2, wrap(january))])
    parent = box.con.execute("SELECT id FROM messages WHERE subject='mail 2'").fetchone()[0]
    r = box([mail(2, wrap(june)), series("RE: [list] arc meeting -  1/9")])
    assert r["added"] == 0
    assert [a["orig_name"] for a in record(box, "ARC Meeting - 6/5")["attachments"]] == ["packet.pdf"]
    assert record(box, "ARC Meeting - 1/9")["attachments"] == []
    linked = [x[0] for x in box.con.execute("SELECT m.subject FROM attached_emails a JOIN messages m ON m.id=a.child_id WHERE parent_id=?", (parent,))]
    assert linked == ["ARC Meeting - 6/5"]
    assert box([mail(2, wrap(june)), june, january])["completed"] == 0 and one(box.con, "SELECT COUNT(*) FROM messages") == 3
    clean(box)


def test_header_text_behind_the_subject_does_not_make_a_second_copy(box):
    junk = "\tboundary=\"----=_Part_1_2.3\""
    box([series("Lunch menu")])
    assert box([series("Lunch menu" + junk)])["added"] == 0 and one(box.con, "SELECT COUNT(*) FROM messages") == 1
    box([series("Board notes" + junk)])
    assert box([series("Board notes")])["added"] == 0 and one(box.con, "SELECT COUNT(*) FROM messages") == 2
    assert box([series("Boundary = \"north fence\" survey")])["added"] == 1
    clean(box)

def trip(date, body, *atts):
    m = series("Your trip", *atts)
    m.date, m.body = date, body
    return m


def test_different_emails_with_one_id_and_subject_are_kept_apart(box):
    trips = [trip("2010-07-23T15:58:00", "Seattle to San Jose"), trip("2010-09-01T20:57:00", "Portland to Lihue", RawAttachment("pass.pdf", b"p")),
             trip("2010-10-07T00:06:00", "Phoenix to Seattle")]
    r = box(trips)
    assert r["added"] == 3 and one(box.con, "SELECT COUNT(*) FROM messages") == 3
    assert box(trips)["added"] == 0 == box(trips)["completed"]
    an_hour_off = trip("2010-09-01T19:57:00", "Portland to Lihue")
    same_text_later = trip("2010-12-24T10:00:00", "Seattle to San Jose")
    assert box([an_hour_off, same_text_later])["added"] == 0
    assert box([mail(9, wrap(trip("2011-01-18T02:58:00", "Boston to Denver"))), mail(8, wrap(trips[2]))])["attached_emails"] == 1
    assert one(box.con, "SELECT COUNT(*) FROM messages WHERE subject='Your trip'") == 4
    clean(box)


def test_addresses_behind_links_do_not_hide_a_fuller_copy(box):
    a, b = mail(1), mail(1)
    a.body = "Your order https://shop.test/gp/r.html?C=3D1&K=2&M=urn:x has shipped"
    b.body = "Your order has shipped. It arrives on Monday and contains one book about stamps."
    b.body_html = '<p>Your <a href="https://shop.test/gp/r.html?C=1&amp;K=2&amp;M=urn:x">order</a> has shipped. It arrives on Monday.</p>'
    box([a])
    assert box([b])["completed"] == 1 and record(box, "mail 1")["body"] == b.body
    clean(box)

def test_saved_attached_emails_are_completed_too(box):
    box([mail(1, wrap(mail(2)))])
    r = box([mail(1, wrap(mail(2, RawAttachment("late.pdf", b"l"), wrap(mail(3)))))])
    assert r["completed"] == 1 and [a["orig_name"] for a in record(box, "mail 2")["attachments"]] == ["late.pdf"]
    assert record(box, "mail 2")["attached_only"] and record(box, "mail 2")["attached_emails"][0]["name"] == "mail 3"
    box([mail(4, wrap(mail(4)))])
    assert box([mail(4, wrap(mail(4)))])["completed"] == 0
    clean(box)


def test_different_text_does_not_replace_the_saved_one(box):
    a, b = mail(1), mail(1)
    a.body, b.body = "one two three four", "completely other words that go on for rather longer than the first"
    box([a])
    assert box([b])["completed"] == 0 and record(box, "mail 1")["body"] == a.body


def test_free_busy_is_skipped(box):
    r = box([typed(1, "IPM.Microsoft.ScheduleData.FreeBusy"), mail(2)])
    assert (r["added"], r["skipped"]) == (1, 1)


def test_failed_tries_disappear_once_the_file_is_in(box):
    def add(status, name, size, sha):
        box.con.execute("INSERT INTO sources(path,name,size,sha256,status,total,reader) VALUES ('p',?,?,?,?,1,2)", (name, size, sha, status))
    add("failed", "a.pst", 5, "s1"); add("interrupted", "a.pst", 6, None); add("stopped", "b.pst", 7, "s2")
    assert len(ingest.list_sources(box.con)) == 3
    add("complete", "other.pst", 5, "s1"); add("complete", "a.pst", 6, "s3")
    assert [(r["name"], r["status"]) for r in ingest.list_sources(box.con)] == [("a.pst", "complete"), ("other.pst", "complete"), ("b.pst", "stopped")]


def test_system_access_is_added_to_the_saved_list_once(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"skip_folders": ["RSS Feeds"]}))
    assert Config(tmp_path).data["skip_folders"] == ["RSS Feeds", "System Access", "Dell Calendar", *OUTLOOK_RECORDS]
    Config(tmp_path).update(skip_folders=["RSS Feeds"])
    assert Config(tmp_path).data["skip_folders"] == ["RSS Feeds"]


def test_update_of_an_older_archive(box, monkeypatch):
    obj, block = compound({"CONTENTS": DIB}), signed_block(message())
    a, b = mail(1, RawAttachment("ATT1", obj)), mail(2, RawAttachment("smime.p7m", block))
    b.body = ""
    box([a, b, typed(3, "IPM.StickyNote", folder="/Notes"), mail(4)])
    box.con.execute("DELETE FROM item_kinds")
    box.con.commit()
    assert update.is_needed(box.con)
    r = update.run(box.con, box.store, should_stop=lambda: True)
    assert r["stopped"] and update.is_needed(box.con)
    r = update.run(box.con, box.store)
    assert (r["categories"], r["pictures"], r["signed_text"], r["signed_files"]) == (1, 1, 1, 1) and not update.is_needed(box.con)
    assert [x["orig_name"] for x in record(box, "mail 1")["attachments"]] == ["ATT1", "ATT1.bmp"]
    assert "Signed words here" in record(box, "mail 2")["body"] and search.search(box.con, "signed words")["total"] == 1
    r = update.run(box.con, box.store)
    assert (r["pictures"], r["signed_text"], r["signed_files"]) == (0, 0, 0)
    clean(box)


def test_update_api(client, cfg):
    assert client.get("/api/info").json()["update_needed"] is False
    job = client.post("/api/update").json()["job"]
    for _ in range(100):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done" and j["updated"]["pictures"] == 0


def test_import_waits_for_a_busy_database(box, tmp_path):
    other = sqlite3.connect(tmp_path / "index.db", check_same_thread=False)
    box.con.execute("PRAGMA busy_timeout=10")
    other.execute("BEGIN IMMEDIATE")
    t = threading.Timer(1.2, other.commit)
    t.start()
    assert box([mail(1)])["added"] == 1
    t.join()
    other.close()


def test_opening_the_database_does_not_need_to_write(box, tmp_path):
    other = sqlite3.connect(tmp_path / "index.db")
    other.execute("BEGIN IMMEDIATE")
    start = time.monotonic()
    db.connect(tmp_path / "index.db").close()
    assert time.monotonic() - start < 2
    other.rollback()
    other.close()


def test_voice_note_audio():
    from types import SimpleNamespace as S
    from emailarchive.pst_reader import _voice_note
    wav = b"RIFF\x04\0\0\0WAVEdata"
    item = S(number_of_record_sets=1, get_record_set=lambda i: S(entries=[S(data=b"x" * 80), S(data=None), S(data=wav)]))
    assert [(a.name, a.data) for a in _voice_note(item, "Memo")] == [("Memo.wav", wav)]


def test_a_text_is_not_replaced_by_one_without_its_web_addresses(box):
    a, b = mail(1), mail(1)
    a.body = "Please read the report at https://agency.test/report.pdf."
    b.body = "Please read the report at the usual place and tell me what you think before Monday."
    box([a])
    box([b])
    assert record(box, "mail 1")["body"] == a.body
    assert ingest.is_fuller(b.body + " (HTTPS://agency.test/report.pdf)", a.body)
    assert ingest.is_fuller("words", "") and not ingest.is_fuller("", "")

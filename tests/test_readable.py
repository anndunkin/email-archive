import json
import shutil
from emailarchive import db, files, ingest, readable
from emailarchive.filetypes import sniff_extension, with_extension
from emailarchive.store import Store
from .conftest import FX


def _load(cfg, name="pstsdk-sample1.pst", progress=None):
    con = db.connect(cfg.index_path)
    store = Store(cfg.store_root)
    return con, store, ingest.ingest_pst(con, store, FX / name, cfg.my_addresses, progress=progress)


def test_readable_text_file_has_subject_and_body(cfg):
    con, store, _ = _load(cfg)
    row = con.execute("SELECT subject, readable_path, rel_path FROM messages").fetchone()
    assert row["rel_path"].startswith("_data/") and row["readable_path"].startswith("messages/")
    assert row["readable_path"].endswith(".txt")
    raw = store.read(row["readable_path"])
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM so Windows tools detect UTF-8
    text = raw.decode("utf-8-sig")
    assert text.startswith("Subject: ") and "From: " in text and "Attachments:" in text and "leah_thumper.jpg" in text
    assert (row["subject"] or "(no subject)")[:20] in row["readable_path"] or row["subject"] == ""
    assert json.loads(store.read(row["rel_path"]))["id"]


def test_readable_name_is_safe_and_short():
    rec = {"id": "a" * 32, "date": "2011-02-03T04:05:06", "subject": 'Re: a/b\\c:d*?"<>|' + "x" * 300}
    p = readable.readable_path(rec)
    assert p.startswith("messages/2011/02/2011-02-03 0405 - ") and p.endswith("aaaaaaaa.txt")
    assert len(p.rsplit("/", 1)[1]) < 120 and not any(c in p.rsplit("/", 1)[1] for c in '\\:*?"<>|')
    assert readable.readable_path({"id": "b" * 32, "date": "", "subject": ""}).startswith("messages/unknown/undated - (no subject)")


def test_progress_reports_phases_and_total(cfg):
    seen = []
    _load(cfg, progress=seen.append)
    phases = [i["phase"] for i in seen]
    assert phases[0] == "hashing" and "counting" in phases and phases[-1] == "importing"
    assert seen[-1]["processed"] == seen[-1]["expected"] == 1
    assert any(i["phase"] == "hashing" and i["bytes_done"] == i["bytes_total"] for i in seen)


def test_embedded_message_not_saved_as_unusable_file(cfg):
    con, store, res = _load(cfg, "pstsdk-submessage.pst")
    row = con.execute("SELECT rel_path, readable_path FROM messages").fetchone()
    rec = json.loads(store.read(row["rel_path"]))
    assert rec["embedded_messages"] and not rec["attachments"]
    assert "Embedded messages" in store.read(row["readable_path"]).decode("utf-8-sig")
    assert not list((store.root / "attachments").glob("*")) if (store.root / "attachments").exists() else True


def test_extension_sniffing():
    assert sniff_extension(b"\xff\xd8\xff\xe0abc") == ".jpg"
    assert sniff_extension(b"%PDF-1.4") == ".pdf"
    assert sniff_extension(b"PK\x03\x04....word/document.xml") == ".docx"
    assert with_extension("image001", b"\x89PNG\r\n\x1a\n") == "image001.png"
    assert with_extension("report.pdf", b"x") == "report.pdf"
    assert with_extension("noext", b"random") == "noext"


def test_verify_flags_missing_readable_file(cfg):
    con, store, _ = _load(cfg)
    rp = con.execute("SELECT readable_path FROM messages").fetchone()[0]
    (store.root / rp).unlink()
    v = files.verify(con, store)
    assert not v["ok"] and v["problems"][0]["type"] == "missing_readable"


def test_repair_restores_readable_path(cfg):
    con, store, _ = _load(cfg)
    files.repair(con, store, cfg.my_addresses)
    rp = con.execute("SELECT readable_path FROM messages").fetchone()[0]
    assert rp and store.exists(rp) and files.verify(con, store)["ok"]


def test_upgrade_old_layout(cfg):
    con, store, _ = _load(cfg)
    row = con.execute("SELECT id, rel_path, readable_path FROM messages").fetchone()
    # recreate a 0.5.x archive: JSON in messages/YYYY/<id>.json, no readable file, extensionless attachment
    rec = json.loads(store.read(row["rel_path"]))
    old = f"messages/2011/{row['id']}.json"
    store.write(old, store.read(row["rel_path"]))
    (store.root / row["rel_path"]).unlink(); (store.root / row["readable_path"]).unlink()
    att = rec["attachments"][0]["rel_path"]
    shutil.move(store.root / att, store.root / "attachments" / "photo")
    rec["attachments"][0]["rel_path"] = "attachments/photo"
    rec["attachments"][0]["orig_name"] = "photo"
    store.write(old, json.dumps(rec).encode())
    con.execute("UPDATE messages SET rel_path=?, readable_path='' WHERE id=?", (old, row["id"]))
    con.execute("UPDATE attachments SET rel_path='attachments/photo'")
    con.commit()
    seen = []
    res = files.upgrade_layout(con, store, progress=seen.append)
    assert res["messages_converted"] == 1 and res["attachments_renamed"] == 1 and not res["failed"]
    assert seen[-1]["phase"] == "converting"
    assert (store.root / "attachments" / "photo.jpg").exists() and not (store.root / old).exists()
    assert files.verify(con, store)["ok"]
    # running it again is harmless
    assert files.upgrade_layout(con, store)["messages_converted"] == 0


def test_api_upgrade_requires_confirmation_and_job_has_elapsed(client):
    assert client.post("/api/files/upgrade-layout", json={}).status_code == 400
    r = client.post("/api/files/upgrade-layout", json={"confirm": True}).json()
    j = client.get(f"/api/jobs/{r['job']}").json()
    assert "elapsed" in j

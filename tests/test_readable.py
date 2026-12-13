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
    assert row["readable_path"].endswith(".html")
    raw = store.read(row["readable_path"])
    text = raw.decode("utf-8")
    assert text.startswith("<!DOCTYPE html>") and "From:" in text and "Attachments:" in text and "leah_thumper.jpg" in text
    assert "Content-Security-Policy" in text and "<script" not in text.lower()
    assert 'href="../../../attachments/leah_thumper.jpg"' in text
    assert json.loads(store.read(row["rel_path"]))["id"]


def test_readable_name_is_safe_and_short():
    rec = {"id": "a" * 32, "date": "2011-02-03T04:05:06", "subject": 'Re: a/b\\c:d*?"<>|' + "x" * 300}
    p = readable.readable_path(rec)
    assert p.startswith("messages/2011/02/2011-02-03 0405 - ") and p.endswith("aaaaaaaa.html")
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
    assert "Attached emails" in store.read(row["readable_path"]).decode("utf-8")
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

import shutil
import pytest
from emailarchive import db, ingest
from emailarchive.rtf import rtf_to_text, is_rtf
from emailarchive.store import Store
from .conftest import FX


def test_rtf_basic():
    r = rb"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Arial;}}{\colortbl;\red0\green0\blue0;}\f0 Hello \b world\b0\par Line two \'e9 \u8364? \emdash x\par}"
    t = rtf_to_text(r)
    assert t == "Hello world\nLine two \u00e9 \u20ac \u2014x"


def test_rtf_skips_destinations_and_escapes():
    r = rb"{\rtf1{\*\generator Foo;}{\info{\title Secret}}a \{b\} \\c}"
    assert rtf_to_text(r) == "a {b} \\c"


def test_rtf_encapsulated_html():
    r = (rb"{\rtf1\ansi\fromhtml1 {\*\htmltag19 <html>}{\*\htmltag64 <p>}\htmlrtf {\b \htmlrtf0 Hi there"
         rb"\htmlrtf }\htmlrtf0 {\*\htmltag72 </p>}{\*\htmltag27 </html>}}")
    assert rtf_to_text(r) == "Hi there"


def test_rtf_hostile_input():
    assert rtf_to_text(b"not rtf") == ""
    assert not is_rtf(b"")
    with pytest.raises(ValueError):
        rtf_to_text(b"{\\rtf1" + b"{" * 1000 + b"x" + b"}" * 1000)
    rtf_to_text(b"{\\rtf1 \\u99999999999 \\'zz \\par")  # must not crash
    rtf_to_text(b"{\\rtf1" + b"\\b" * 100000 + b"}")


def test_real_pst_rtf_body_is_converted(cfg):
    con = db.connect(cfg.index_path); store = Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "tika-variousBodyTypes.pst", cfg.my_addresses)
    rows = con.execute("SELECT body FROM messages WHERE subject='FW: original email'").fetchall()
    assert rows and all(r[0].strip() and "{\\rtf" not in r[0] and "\\fonttbl" not in r[0] for r in rows)


def test_reingest_same_content_refused_even_if_renamed(cfg, tmp_path):
    con = db.connect(cfg.index_path); store = Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst", cfg.my_addresses)
    copy = tmp_path / "renamed_copy.pst"; shutil.copy(FX / "pstsdk-sample1.pst", copy)
    with pytest.raises(ingest.AlreadyIngested):
        ingest.ingest_pst(con, store, copy, cfg.my_addresses)
    assert len(ingest.list_sources(con)) == 1
    chk = ingest.check_files(con, [copy, FX / "pstd-inline-cid.pst"])
    assert chk[0]["already_ingested"] and chk[0]["ingested_as"] == "pstsdk-sample1.pst"
    assert not chk[1]["already_ingested"]


def test_failed_import_does_not_block_retry(cfg, tmp_path):
    con = db.connect(cfg.index_path); store = Store(cfg.store_root)
    bad = tmp_path / "bad.pst"; bad.write_bytes(b"not a pst")
    with pytest.raises(Exception):
        ingest.ingest_pst(con, store, bad, cfg.my_addresses)
    assert ingest.list_sources(con)[0]["status"] == "failed"
    assert ingest.find_source(con, ingest.file_sha256(bad)) is None


def test_upgrade_from_010_schema(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sources(id INTEGER PRIMARY KEY, path TEXT, imported_at TEXT, total INTEGER, added INTEGER, duplicates INTEGER)")
    c.execute("INSERT INTO sources(path,imported_at,total,added,duplicates) VALUES ('C:/old/a.pst','2026-12-02',5,5,0)")
    c.commit(); c.close()
    con = db.connect(path)
    r = ingest.list_sources(con)[0]
    assert r["status"] == "complete" and r["name"] == "C:/old/a.pst" and r["sha256"] is None


def test_api_sources_and_skip(client, tmp_path):
    from .test_api_security import wait
    pst = str(FX / "pstsdk-sample1.pst")
    assert wait(client, client.post("/api/ingest/path", json={"path": pst}).json()["job"])["status"] == "done"
    j = wait(client, client.post("/api/ingest/path", json={"path": pst}).json()["job"])
    assert j["status"] == "skipped" and j["previously"]["name"] == "pstsdk-sample1.pst"
    j = wait(client, client.post("/api/ingest/path", json={"path": pst, "force": True}).json()["job"])
    assert j["status"] == "done" and j["result"]["added"] == 0
    s = client.get("/api/sources").json()["sources"]
    assert len(s) == 2 and s[-1]["added"] == 1 and len(s[-1]["sha256"]) == 64
    j = wait(client, client.post("/api/sources/check", json={"path": str(FX)}).json()["job"])
    by = {f["name"]: f["already_ingested"] for f in j["files"]}
    assert by["pstsdk-sample1.pst"] is True and by["pstd-inline-cid.pst"] is False
    assert client.post("/api/sources/check", json={"path": "/etc/passwd"}).status_code == 400

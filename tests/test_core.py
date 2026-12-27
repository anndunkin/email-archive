import json, time
from pathlib import Path
import pytest
from emailarchive import addressbook, db, extract, files, ingest, search, style
from emailarchive.store import Store, StoreError, safe_filename
from .conftest import FX


@pytest.fixture
def loaded(cfg):
    con = db.connect(cfg.index_path)
    store = Store(cfg.store_root)
    res = ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst", cfg.my_addresses)
    return con, store, res


def test_ingest_attachment_original_name(loaded):
    con, store, res = loaded
    assert res["added"] == 1 and res["attachments"] == 1
    assert (store.root / "attachments" / "leah_thumper.jpg").stat().st_size == 93142
    assert con.execute("SELECT orig_name FROM attachments").fetchone()[0] == "leah_thumper.jpg"


def test_duplicates_skipped_on_reimport_and_across_files(loaded, cfg):
    con, store, _ = loaded
    again = ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst", cfg.my_addresses, force=True)
    assert again["added"] == 0 and again["duplicates"] == 1
    other = ingest.ingest_pst(con, store, FX / "pstsdk-submessage.pst", cfg.my_addresses)
    assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1 + other["added"] + other["attached_emails"]


def test_multiple_message_types(cfg):
    con = db.connect(cfg.index_path); store = Store(cfg.store_root)
    r = ingest.ingest_pst(con, store, FX / "tika-variousBodyTypes.pst", cfg.my_addresses)
    assert r["added"] == 4
    r = ingest.ingest_pst(con, store, FX / "pstd-inline-cid.pst", cfg.my_addresses)
    assert r["added"] == 3
    assert con.execute("SELECT COUNT(*) FROM messages WHERE body=''").fetchone()[0] == 0


def test_search(loaded):
    con, *_ = loaded
    assert search.search(con, "sample")["total"] == 1
    assert search.search(con, "sample", sender="mahaffey")["total"] == 1
    assert search.search(con, "nonexistentword")["total"] == 0
    assert search.search(con, has_attachment=True)["total"] == 1
    # hostile input must not break FTS syntax
    for q in ['"', "AND OR NOT", "a*(", "x' OR 1=1 --", "NEAR("]:
        search.search(con, q)


def test_addresses_no_duplicates_and_export(cfg):
    con = db.connect(cfg.index_path); store = Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "pstd-inline-cid.pst", cfg.my_addresses)
    ingest.ingest_pst(con, store, FX / "pstd-inline-cid.pst", cfg.my_addresses, force=True)
    emails = [r[0] for r in con.execute("SELECT email FROM addresses")]
    assert len(emails) == len(set(emails)) and "reader@example.test" in emails
    csv_text = addressbook.to_csv(con)
    assert csv_text.splitlines()[0].startswith("first_name,last_name") and "email_1" in csv_text.splitlines()[0]
    assert addressbook.to_vcard(con).count("BEGIN:VCARD") == len(addressbook.contacts(con))
    json.loads(addressbook.to_json(con))


def test_extract():
    assert extract.find_emails("Mail Bob <Bob@Example.com>, or x.y+z@a.b.org.") == ["bob@example.com", "x.y+z@a.b.org"]
    p = extract.find_postal("Send to 1000 Independence Ave SW,\nWashington, DC 20585 please")
    assert p and p[0]["zip"] == "20585" and p[0]["street"].startswith("1000 Independence")
    assert extract.find_postal("no address here") == []


def test_csv_formula_injection_neutralised(cfg):
    con = db.connect(cfg.index_path)
    ingest.add_address(con, "a@b.com", "=HYPERLINK(evil)", "2020")
    assert "'=HYPERLINK" in addressbook.to_csv(con)


def test_style_corpus_trims_quotes(loaded):
    con, *_ = loaded
    con.execute("UPDATE messages SET is_mine=1, body='Hello there.\nOn Mon, X wrote:\n> old' ")
    assert style.corpus(con).strip().endswith("Hello there.")


def test_safe_filename():
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("a:b?c.txt") == "a_b_c.txt"
    assert safe_filename("CON.txt").startswith("_")
    assert safe_filename("") == "attachment"


def test_attachment_name_collision(cfg):
    s = Store(cfg.store_root)
    a, _ = s.write_attachment("r.pdf", b"one"); b, _ = s.write_attachment("r.pdf", b"two"); c, _ = s.write_attachment("r.pdf", b"one")
    assert (a, b, c) == ("attachments/r.pdf", "attachments/r (2).pdf", "attachments/r.pdf")


def test_store_blocks_traversal(cfg):
    s = Store(cfg.store_root)
    for bad in ["../x", "/etc/passwd", "attachments/../../x", "", "C:\\x\\..\\..\\y"]:
        with pytest.raises(StoreError):
            s.norm(bad)


def test_file_management(loaded):
    con, store, _ = loaded
    p = files.rename(con, store, "attachments/leah_thumper.jpg", "puppy.jpg")
    assert p == "attachments/puppy.jpg" and (store.root / p).exists()
    p = files.move(con, store, p, "attachments/family")
    assert p == "attachments/family/puppy.jpg"
    assert con.execute("SELECT rel_path FROM attachments").fetchone()[0] == p
    with pytest.raises(StoreError):
        files.delete(con, store, p)  # unconfirmed
    with pytest.raises(StoreError):
        files.rename(con, store, "messages/2010/x.json", "y")
    with pytest.raises(StoreError):
        files.move(con, store, p, "attachments/../messages")
    assert files.verify(con, store)["ok"]
    files.delete(con, store, p, confirm=True)
    assert not (store.root / p).exists()


def test_verify_detects_corruption_and_repair_rebuilds(loaded, cfg):
    con, store, _ = loaded
    (store.root / "attachments" / "leah_thumper.jpg").write_bytes(b"corrupt")
    types = {x["type"] for x in files.verify(con, store)["problems"]}
    assert "checksum_mismatch" in types
    con.execute("DELETE FROM messages"); con.execute("DELETE FROM addresses"); con.commit()
    r = files.repair(con, store, cfg.my_addresses)
    assert r["messages_rebuilt"] == 1
    assert search.search(con, "sample")["total"] == 1
    assert con.execute("SELECT COUNT(*) FROM addresses").fetchone()[0] > 0

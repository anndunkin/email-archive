from emailarchive import db, ingest
from emailarchive.pst_reader import RawAttachment, RawMessage
from emailarchive.store import Store


def _items():
    return [RawMessage("/Inbox", f"s{i}", "", "a@example.test", "2017-01-01T00:00:00", f"<{i}@x>", body=f"word{i}",
                       attachments=[RawAttachment("image001.png", bytes([i % 5]))], message_class="IPM.Note") for i in range(20)]


def test_interrupted_import_resumes_without_scans_or_rereads(monkeypatch, tmp_path):
    pst = tmp_path / "x.pst"
    pst.write_bytes(b"x")
    con, store = db.connect(tmp_path / "index.db"), Store(tmp_path / "nas")

    def stops():
        yield from _items()[:12]
        raise RuntimeError("stopped")
    monkeypatch.setattr(ingest, "read_pst", lambda p: stops())
    try:
        ingest.ingest_pst(con, store, pst)
    except RuntimeError:
        pass
    sql, reads = [], []
    con.set_trace_callback(sql.append)
    monkeypatch.setattr(store.backend, "sha256", lambda rel: reads.append(rel))
    monkeypatch.setattr(ingest, "read_pst", lambda p: iter(_items()))
    r = ingest.ingest_pst(con, store, pst)
    assert (r["added"], r["duplicates"]) == (8, 12)
    assert not [s for s in sql if s.startswith("DELETE FROM msg_fts")] and not reads
    assert len(list((tmp_path / "nas" / "attachments").iterdir())) == 5
    assert con.execute("SELECT COUNT(*) FROM msg_fts").fetchone()[0] == 20


def test_reindexing_a_message_replaces_its_search_entry(tmp_path):
    con = db.connect(tmp_path / "index.db")
    r = {"id": "a", "message_id": "", "subject": "", "sender_name": "", "sender_email": "", "date": "", "folder": "",
         "body": "old", "recipients": [], "attachments": []}
    ingest.index_record(con, r, "j")
    ingest.index_record(con, {**r, "body": "new"}, "j")
    assert [x[0] for x in con.execute("SELECT body FROM msg_fts")] == ["new"]


def test_missing_attachment_file_is_saved_again(tmp_path):
    store, saved = Store(tmp_path), {}
    rel, _ = store.write_attachment("a.txt", b"x", saved)
    (tmp_path / rel).unlink()
    assert store.write_attachment("a.txt", b"x", saved)[0] == rel and (tmp_path / rel).read_bytes() == b"x"

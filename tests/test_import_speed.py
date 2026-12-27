from emailarchive import db, ingest
from emailarchive.pst_reader import RawAttachment, RawMessage
from emailarchive.store import Store


def _items():
    return [RawMessage("/Inbox", f"s{i}", "", "a@example.test", "2017-01-01T00:00:00", f"<{i}@x>", body=f"word{i}",
                       attachments=[RawAttachment("image001.png", bytes([i % 5]))], message_class="IPM.Note") for i in range(20)]


def test_interrupted_import_resumes_without_scans_or_rereads(monkeypatch, tmp_path):
    monkeypatch.setattr(ingest, "GROUP_MESSAGES", 4)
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


def _setup(tmp_path, monkeypatch, items):
    pst = tmp_path / "x.pst"
    pst.write_bytes(b"x")
    monkeypatch.setattr(ingest, "read_pst", lambda p: iter(items))
    monkeypatch.setattr(ingest, "count_messages", lambda p: len(items))
    return db.connect(tmp_path / "index.db"), Store(tmp_path / "nas"), pst


def _consistent(con, root):
    rows = con.execute("SELECT rel_path, readable_path FROM messages").fetchall()
    return all((root / p).is_file() for r in rows for p in r) and \
        all((root / r[0]).is_file() for r in con.execute("SELECT rel_path FROM attachments")) and \
        con.execute("SELECT COUNT(*) FROM msg_fts").fetchone()[0] == len(rows)


def test_writes_overlap(tmp_path, monkeypatch):
    import threading
    import time
    con, store, pst = _setup(tmp_path, monkeypatch, _items())
    real, lock, now, peak = store.backend.write, threading.Lock(), [0], [0]

    def slow(rel, data):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        time.sleep(0.01)
        real(rel, data)
        with lock:
            now[0] -= 1
    monkeypatch.setattr(store.backend, "write", slow)
    assert ingest.ingest_pst(con, store, pst)["added"] == 20
    assert 2 <= peak[0] <= 8 and _consistent(con, tmp_path / "nas")


def test_failed_write_leaves_only_complete_groups(tmp_path, monkeypatch):
    con, store, pst = _setup(tmp_path, monkeypatch, _items())
    monkeypatch.setattr(ingest, "GROUP_MESSAGES", 5)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    real, bad = store.backend.write, [True]

    def flaky(rel, data):
        if bad[0] and " s12 " in rel:
            raise OSError("NAS gone")
        real(rel, data)
    monkeypatch.setattr(store.backend, "write", flaky)
    try:
        ingest.ingest_pst(con, store, pst)
        raise AssertionError("should fail")
    except OSError:
        pass
    assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 10 and _consistent(con, tmp_path / "nas")
    assert tuple(con.execute("SELECT status, added FROM sources").fetchone()) == ("failed", 10)
    bad[0] = False
    r = ingest.ingest_pst(con, store, pst)
    assert (r["added"], r["duplicates"]) == (10, 10) and _consistent(con, tmp_path / "nas")


def test_short_hiccup_is_retried(tmp_path, monkeypatch):
    con, store, pst = _setup(tmp_path, monkeypatch, _items())
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    real, failed = store.backend.write, set()

    def once(rel, data):
        if rel not in failed:
            failed.add(rel)
            raise OSError("hiccup")
        real(rel, data)
    monkeypatch.setattr(store.backend, "write", once)
    assert ingest.ingest_pst(con, store, pst)["added"] == 20 and _consistent(con, tmp_path / "nas")


def test_stop_and_continue_and_duplicates_within_a_group(tmp_path, monkeypatch):
    items = _items() + _items()[:3]
    con, store, pst = _setup(tmp_path, monkeypatch, items)
    calls = iter(range(100))
    r = ingest.ingest_pst(con, store, pst, should_stop=lambda: next(calls) >= 7)
    assert r["stopped"] and r["added"] == 7 and _consistent(con, tmp_path / "nas")
    r = ingest.ingest_pst(con, store, pst)
    assert not r["stopped"] and (r["added"], r["duplicates"]) == (13, 10)
    assert [x[0] for x in con.execute("SELECT status FROM sources ORDER BY id")] == ["stopped", "complete"]


def test_time_left_ignores_skipped(tmp_path, monkeypatch):
    con, store, pst = _setup(tmp_path, monkeypatch, _items())
    monkeypatch.setattr(ingest, "GROUP_MESSAGES", 5)
    calls, seen = iter(range(100)), []
    ingest.ingest_pst(con, store, pst, should_stop=lambda: next(calls) >= 8)
    ingest.ingest_pst(con, store, pst, progress=seen.append)
    left = [s["seconds_left"] for s in seen if s["phase"] == "importing"]
    assert left[:8] == [None] * 8 and left[14] is not None


def test_stop_api_and_interrupted_label(client, cfg):
    assert client.post("/api/jobs/nope/stop", json={}).status_code == 404
    con = db.connect(cfg.index_path)
    con.execute("INSERT INTO sources(name, status) VALUES ('a.pst', 'running')")
    con.commit()
    ingest.mark_interrupted(con)
    assert con.execute("SELECT status FROM sources").fetchone()[0] == "interrupted"


def test_files_left_by_an_unindexed_group_are_reused(tmp_path, monkeypatch):
    con, store, pst = _setup(tmp_path, monkeypatch, _items())

    def cut_off(p):
        yield from _items()[:12]
        raise RuntimeError("cut off")
    monkeypatch.setattr(ingest, "read_pst", cut_off)
    try:
        ingest.ingest_pst(con, store, pst)
    except RuntimeError:
        pass
    assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    folder = tmp_path / "nas" / "attachments"
    before = {f.name for f in folder.iterdir()}
    monkeypatch.setattr(ingest, "read_pst", lambda p: iter(_items()))
    assert ingest.ingest_pst(con, store, pst)["added"] == 20 and _consistent(con, tmp_path / "nas")
    used = {r[0].split("/")[-1] for r in con.execute("SELECT rel_path FROM attachments")}
    assert before and {f.name for f in folder.iterdir()} == used
    assert not list((tmp_path / "nas").rglob("*.tmp"))


def test_direct_write_cannot_leave_the_archive(tmp_path):
    store = Store(tmp_path / "nas")
    for bad in ("../x.txt", "messages/../../x.txt", "..", "messages/..", "/etc/x", "messages\\..\\..\\x.txt", "C:\\x.txt"):
        try:
            store.write(bad, b"x")
        except Exception:
            pass
    assert [p.name for p in tmp_path.iterdir()] == ["nas"]


def test_many_threads_can_create_the_same_new_folders(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = Store(tmp_path / "nas")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: store.write(f"messages/{n // 8}/a/{n}.txt", b"x"), range(1600)))
    assert len(list((tmp_path / "nas").rglob("*.txt"))) == 1600


def test_long_path_prefix_is_dropped():
    from emailarchive.backends import plain_path
    assert plain_path("\\\\?\\C:\\a") == "C:\\a"
    assert plain_path("\\\\?\\UNC\\nas\\share\\a") == "\\\\nas\\share\\a"
    assert plain_path("\\\\nas\\share") == "\\\\nas\\share" and plain_path("/x") == "/x"

"""Backup to a drive: complete, checked, continued after an interruption, never losing anything, and readable on its own."""
import os, shutil, time
from pathlib import Path
import pytest
from emailarchive import backup, contacts, db
from emailarchive.backends import BackendError, LocalBackend
from emailarchive.store import Store, StoreError
from .conftest import FX


def wait(client, r):
    assert r.status_code == 200, r.text
    for _ in range(600):
        j = client.get("/api/jobs/" + r.json()["job"]).json()
        if j["status"] not in ("queued", "hashing", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("did not finish")


@pytest.fixture
def full(client, cfg, tmp_path):
    for f in ("pstsdk-submessage.pst", "dist-list.pst", "tika-variousBodyTypes.pst"):
        assert wait(client, client.post("/api/ingest/path", json={"path": str(FX / f)}))["status"] == "done"
    store = Store(cfg.store_root)
    store.write("attachments/report.txt", b"first")
    con = db.connect(cfg.index_path)
    mid = con.execute("SELECT id FROM messages LIMIT 1").fetchone()[0]
    con.execute("INSERT INTO attachments(msg_id,orig_name,rel_path,size,sha256) VALUES (?,?,?,?,?)",
                (mid, "report.txt", "attachments/report.txt", 5, store.sha256("attachments/report.txt")))
    con.commit()
    con.close()
    (tmp_path / "drive").mkdir()
    return tmp_path / "drive"


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def run(client, drive):
    j = wait(client, client.post("/api/backup/run", json={"path": str(drive), "not_encrypted": True}))
    assert j["status"] == "done", j
    return j["backup"]


def test_copies_everything_then_only_changes(client, cfg, full):
    before = tree(cfg.store_root)
    r = run(client, full)
    here = full / backup.FOLDER
    assert tree(here / "files") == before == tree(cfg.store_root)
    assert r["copied"] == r["total"] == len(before) and r["problems"] == 0, r
    assert (here / "index.db").is_file() and "password" not in (here / "settings.json").read_text().lower()
    assert run(client, full)["copied"] == 0
    Store(cfg.store_root).write("attachments/new.txt", b"new")
    assert run(client, full)["copied"] == 1
    s = client.post("/api/backup/status", json={"path": str(full)}).json()
    assert s["files"] == len(before) + 1 and s["last"] and not s["unfinished"] and s["removed"] == 0


def test_deleted_and_changed_files_are_kept_until_clean_up(client, cfg, full):
    run(client, full)
    files = full / backup.FOLDER / "files"
    store = Store(cfg.store_root)
    store.write("attachments/extra.txt", b"extra")
    run(client, full)
    store.delete("attachments/extra.txt")
    store.write("messages/2001/01/x.html", b"one")
    run(client, full)
    store.write("messages/2001/01/x.html", b"two!")
    r = run(client, full)
    assert r["removed_kept"] == 1 and (files / "attachments/extra.txt").read_bytes() == b"extra"
    assert (files / "messages/2001/01/x.html").read_bytes() == b"two!"
    old = [p for p in (full / backup.FOLDER / backup.OLDER).rglob("*") if p.is_file()]
    assert [p.read_bytes() for p in old] == [b"one"]
    assert client.post("/api/backup/clean", json={"path": str(full)}).status_code == 400  # must be confirmed
    before = tree(cfg.store_root)
    j = wait(client, client.post("/api/backup/clean", json={"path": str(full), "confirm": True}))
    assert j["backup"]["deleted"] == 2, j
    assert tree(files) == tree(cfg.store_root) == before and not (full / backup.FOLDER / backup.OLDER).exists()


def test_a_file_that_comes_back_is_no_longer_marked_deleted(client, cfg, full):
    store = Store(cfg.store_root)
    store.write("attachments/a.txt", b"a")
    run(client, full)
    os.rename(cfg.store_root / "attachments/a.txt", cfg.store_root.parent / "a.txt")
    assert run(client, full)["removed_kept"] == 1
    os.rename(cfg.store_root.parent / "a.txt", cfg.store_root / "attachments/a.txt")
    assert run(client, full)["removed_kept"] == 0


def test_clean_up_keeps_what_the_archive_still_uses(client, cfg, full):
    run(client, full)
    (cfg.store_root / "attachments/report.txt").unlink()  # lost, but the index still lists it
    r = run(client, full)
    assert r["problems"] == 1 and r["problem_list"][0]["path"] == "attachments/report.txt"
    j = wait(client, client.post("/api/backup/clean", json={"path": str(full), "confirm": True}))
    assert j["backup"] == {"kind": "clean", "stopped": False, "deleted": 0, "bytes": 0, "kept": 1}
    assert (full / backup.FOLDER / "files/attachments/report.txt").read_bytes() == b"first"


def test_an_empty_or_unreachable_archive_changes_nothing(client, cfg, full, tmp_path):
    run(client, full)
    before = tree(full / backup.FOLDER / "files")
    os.rename(cfg.store_root, tmp_path / "away")
    for root in (False, True):
        if root:
            for d in ("_data", "messages", "attachments"):
                (cfg.store_root / d).mkdir(parents=True)
        j = wait(client, client.post("/api/backup/run", json={"path": str(full), "not_encrypted": True}))
        assert j["status"] == "error", j
    c = wait(client, client.post("/api/backup/clean", json={"path": str(full), "confirm": True}))
    assert c["backup"]["deleted"] == 0
    assert tree(full / backup.FOLDER / "files") == before


def test_connection_lost_while_listing_is_not_a_deletion(cfg, client, full, monkeypatch):
    run(client, full)
    real = os.scandir

    def lost(path="."):
        if str(path).startswith(backup.lp(cfg.store_root / "attachments")):
            e = FileNotFoundError(2, "The network path was not found")
            e.winerror = 53
            raise e
        return real(path)
    monkeypatch.setattr(backup.os, "scandir", lost)
    monkeypatch.setattr(backup.time, "sleep", lambda s: None)
    with pytest.raises(backup.BackupError):
        backup.Run(cfg.store_root, full / backup.FOLDER, cfg.index_path, cfg.path, wait=0).go()
    monkeypatch.undo()
    assert client.post("/api/backup/status", json={"path": str(full)}).json()["removed"] == 0


def test_a_stopped_backup_continues_and_rechecks_the_last_files(client, cfg, full, monkeypatch):
    monkeypatch.setattr(backup, "GROUP", 3)
    seen = []

    def note(**kw):
        if kw["step"] == "copy" and kw["done"] >= 3:
            seen.append(1)
    dest = full / backup.FOLDER
    first = backup.Run(cfg.store_root, dest, cfg.index_path, cfg.path, note, lambda: bool(seen)).go()
    assert first["stopped"] and 0 < first["copied"] < first["total"]
    s = backup.status(full)
    assert s["unfinished"] and not s["can_open"]
    assert client.post("/api/backup/open", json={"path": str(full)}).status_code == 400
    done = [p for p in (dest / "files").rglob("*") if p.is_file()]
    size = done[0].stat().st_size
    done[0].write_bytes(b"\0" * size)  # unplugged before the data reached the drive
    second = run(client, full)
    assert second["copied"] == second["total"] - first["copied"] + 1
    assert tree(dest / "files") == tree(cfg.store_root)


def test_check_finds_damage_and_the_next_backup_repairs_it(client, cfg, full):
    run(client, full)
    f = full / backup.FOLDER / "files/attachments/report.txt"
    st = f.stat()
    assert wait(client, client.post("/api/backup/check", json={"path": str(full)}))["backup"]["problems"] == 0
    assert backup.status(full)["checked"]
    f.write_bytes(b"fXrst")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    j = wait(client, client.post("/api/backup/check", json={"path": str(full)}))["backup"]
    assert [p["path"] for p in j["problem_list"]] == ["files/attachments/report.txt"] and not backup.status(full)["checked"]
    assert run(client, full)["copied"] == 1 and f.read_bytes() == b"first"
    with open(full / backup.FOLDER / "index.db", "ab") as g:
        g.write(b"x")
    assert wait(client, client.post("/api/backup/check", json={"path": str(full)}))["backup"]["problem_list"][0]["path"] == "index.db"


def test_reports_an_archive_file_that_is_not_what_was_imported(client, cfg, full):
    (cfg.store_root / "attachments/report.txt").write_bytes(b"other")
    r = run(client, full)
    assert r["problems"] == 1 and "not the one" in r["problem_list"][0]["error"]


def test_opens_without_the_nas_and_cannot_be_changed(client, cfg, full, tmp_path):
    total = client.get("/api/info").json()["messages"]
    run(client, full)
    os.rename(cfg.store_root, tmp_path / "gone")
    before = tree(full)
    r = client.post("/api/backup/open", json={"path": str(full)})
    assert r.status_code == 200, r.text
    i = client.get("/api/info").json()
    assert i["messages"] == total and i["location"]["mode"] == "backup" and i["backup_view"]["made"]
    hit = client.get("/api/search?limit=200").json()["results"]
    assert len(hit) == total and client.get("/view/" + hit[0]["id"]).status_code == 200
    assert client.get("/api/attachments/download", params={"path": "attachments/report.txt"}).content == b"first"
    assert client.get("/api/files").status_code == 200 and client.get("/api/contacts").json()["total"]
    for url, body in (("files/delete", {"path": "attachments/report.txt", "confirm": True}), ("files/repair", {"confirm": True}),
                      ("ingest/path", {"path": str(FX / "dist-list.pst")}), ("contacts/delete", {"id": "x", "confirm": True}),
                      ("settings", {"my_addresses": []}), ("location/home", {}), ("backup/run", {"path": str(full)})):
        assert client.post("/api/" + url, json=body).status_code == 409, url
    b = backup.open_backup(full)["backend"]
    for fn, a in ((b.write, ("attachments/x", b"")), (b.delete, ("attachments/report.txt",)), (b.move, ("attachments/report.txt", "attachments/y"))):
        with pytest.raises(BackendError):
            fn(*a)
    assert tree(full) == before
    assert client.post("/api/backup/close").status_code == 200
    assert client.get("/api/info").json()["backup_view"] is None


def test_places_that_are_refused(client, cfg, full):
    for path in ("", "relative", str(cfg.store_root), str(cfg.store_root / "attachments"), str(cfg.config_dir), str(full / "missing" / "deeper")):
        r = client.post("/api/backup/run", json={"path": path, "not_encrypted": True})
        assert r.status_code == 400, path
    assert "encrypted" in client.post("/api/backup/run", json={"path": str(full)}).text
    assert not (full / backup.FOLDER).exists()


def test_too_little_room_and_fat32(cfg, client, full, monkeypatch):
    go = lambda: backup.Run(cfg.store_root, full / backup.FOLDER, cfg.index_path, cfg.path).go()
    monkeypatch.setattr(backup, "volume", lambda p: {"free": 1000, "block": 4096, "filesystem": "NTFS"})
    with pytest.raises(backup.BackupError, match="not enough room"):
        go()
    monkeypatch.setattr(backup, "volume", lambda p: {"free": 1 << 50, "block": 4096, "filesystem": "FAT32"})
    with pytest.raises(backup.BackupError, match="FAT32"):
        go()
    assert not tree(full / backup.FOLDER / "files")


def test_nothing_else_changes_the_archive_during_a_backup(client, cfg, full, monkeypatch):
    hold = []
    monkeypatch.setattr(backup.Run, "go", lambda self: (hold.append(1), [time.sleep(0.02) for _ in range(500) if not self.stop()], {"stopped": True})[-1])
    job = client.post("/api/backup/run", json={"path": str(full), "not_encrypted": True}).json()["job"]
    for url, body in (("files/delete", {"path": "attachments/report.txt", "confirm": True}), ("files/rename", {"path": "attachments/report.txt", "new_name": "b.txt"}),
                      ("ingest/path", {"path": str(FX / "dist-list.pst")}), ("contacts/delete", {"id": "x", "confirm": True}), ("files/repair", {"confirm": True}),
                      ("backup/run", {"path": str(full), "not_encrypted": True}), ("backup/open", {"path": str(full)})):
        assert client.post("/api/" + url, json=body).status_code == 409, url
    client.post(f"/api/jobs/{job}/stop")


def gone(number):
    e = FileNotFoundError(2, "x")
    e.winerror = number
    return e


@pytest.mark.parametrize("number", [53, 67, 64])
def test_a_lost_connection_is_not_taken_for_a_deleted_file(client, cfg, full, monkeypatch, number):
    con = db.connect(cfg.index_path)
    cid = con.execute("SELECT id FROM contacts LIMIT 1").fetchone()[0]

    def lost(self, rel):
        raise gone(number)
    monkeypatch.setattr(LocalBackend, "delete", lost)
    with pytest.raises(StoreError):
        contacts.delete(con, Store(cfg.store_root), cid)
    assert con.execute("SELECT 1 FROM contacts WHERE id=?", (cid,)).fetchone()
    con.close()


def test_a_file_that_is_really_gone_is_fine(cfg, tmp_path):
    s = Store(tmp_path / "s")
    s.delete_if_there("attachments/none.txt")
    shutil.rmtree(tmp_path / "s")
    with pytest.raises(StoreError):
        s.delete_if_there("attachments/none.txt")
    with pytest.raises((StoreError, BackendError)):
        s.delete("attachments/..")


def test_long_names(client, cfg, full):
    Store(cfg.store_root).write("attachments/" + "n" * 200 + ".txt", b"long")
    assert run(client, full)["problems"] == 0
    assert wait(client, client.post("/api/backup/check", json={"path": str(full)}))["backup"]["problems"] == 0


def test_asks_windows_about_encryption_only_for_a_drive_letter():
    assert backup.encryption(Path("/mnt/x")) in ("on", "off", "unknown")

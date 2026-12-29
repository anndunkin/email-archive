"""Remove emails from the archive: their files, the attachments nothing else uses, and their index entries."""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from . import db, extract
from .pst_reader import folder_is_left_out

BATCH = 5000


def _marks(ids):
    return ",".join("?" * len(ids))


def _parts(ids, n=500):
    ids = list(ids)
    return (ids[i:i + n] for i in range(0, len(ids), n))


def in_folders(con, names) -> dict:
    """What would be removed for these folder names: ids, and the number of emails in each folder."""
    folders = [r[0] for r in con.execute("SELECT DISTINCT folder FROM messages") if folder_is_left_out(r[0] or "", names)]
    ids, counts = [], {}
    for f in folders:
        found = [r[0] for r in con.execute("SELECT id FROM messages WHERE folder=?", (f,))]
        counts[f] = len(found)
        ids += found
    return {"ids": ids, "folders": dict(sorted(counts.items(), key=lambda x: -x[1]))}


def with_attached(con, ids) -> list:
    """These emails plus the emails that exist only as attachments of them."""
    gone, new = set(ids), set(ids)
    while new:
        children = {r[0] for part in _parts(new) for r in con.execute(
            f"SELECT child_id FROM attached_emails JOIN messages m ON m.id=child_id WHERE m.attached_only=1 AND parent_id IN ({_marks(part)})", part)}  # nosec B608 - only placeholders
        new = {c for c in children - gone if not any(r[0] not in gone for r in con.execute(
            "SELECT parent_id FROM attached_emails WHERE child_id=?", (c,)))}
        gone |= new
    return sorted(gone)


def unused_files(con, ids) -> list:
    """Attachment files that nothing outside ids refers to."""
    gone = set(ids)
    paths = {r[0] for part in _parts(gone) for r in con.execute(
        f"SELECT rel_path FROM attachments WHERE msg_id IN ({_marks(part)})", part)}  # nosec B608 - only placeholders
    return [p for p in sorted(paths) if not any(r[0] not in gone for r in con.execute("SELECT msg_id FROM attachments WHERE rel_path=?", (p,)))]


def _delete_files(store, paths, progress):
    n = getattr(store.backend, "parallel_writes", 1)
    with ThreadPoolExecutor(n) as pool:
        for i, _ in enumerate(pool.map(store.delete_if_there, paths), 1):
            if i % 200 == 0 or i == len(paths):
                progress(i, len(paths))
    root = getattr(store.backend, "root", None)
    if root is None:
        return
    folders = {(root / p).parent for p in paths}
    for f in sorted(folders | {f.parent for f in folders}, key=lambda p: -len(p.parts)):
        if root in f.parents and f.parent != root:  # empty month and year folders only
            try:
                os.rmdir(f)  # only succeeds when empty
            except OSError:
                continue


def remove_messages(con, store, ids, progress=None, remember=False) -> int:
    """Files go first and the index last, so an interrupted run can simply be repeated.
    remember: imports skip these emails from now on."""
    progress = progress or (lambda phase, done, total: None)
    ids = set(ids)
    # an email that a remaining email has attached stays, so that link keeps working
    ids -= {c for c in ids if any(r[0] not in ids for r in con.execute("SELECT parent_id FROM attached_emails WHERE child_id=?", (c,)))}
    if remember:
        con.executemany("INSERT OR REPLACE INTO deleted(id, subject, date) SELECT id, subject, date FROM messages WHERE id=?", [(i,) for i in ids])
        con.commit()
    ids = with_attached(con, ids)
    if not ids:
        return 0
    paths = [p for part in _parts(ids) for r in con.execute(
        f"SELECT readable_path, rel_path FROM messages WHERE id IN ({_marks(part)})", part) for p in r if p]  # nosec B608 - only placeholders
    if any(not p.startswith(("messages/", "_data/")) for p in paths):
        raise ValueError("Unexpected path in the index")
    _delete_files(store, paths + unused_files(con, ids), lambda i, n: progress("files", i, n))
    progress("index", 0, len(ids))
    # finding an entry of the search table by email id reads the whole table, so that is done once for all of them
    gone = set(ids)
    entries = [r[0] for r in con.execute("SELECT rowid, msg_id FROM msg_fts") if r[1] in gone]
    for part in _parts(entries, BATCH):
        con.executemany("DELETE FROM msg_fts WHERE rowid=?", [(x,) for x in part])
        con.commit()  # in steps, so the journal stays small
    for i, part in enumerate(_parts(ids, BATCH)):
        rows = [(x,) for x in part]
        for sql in ("DELETE FROM recipients WHERE msg_id=?", "DELETE FROM attachments WHERE msg_id=?",
                    "DELETE FROM attached_emails WHERE parent_id=?", "DELETE FROM attached_emails WHERE child_id=?",
                    "DELETE FROM item_kinds WHERE msg_id=?", "DELETE FROM web_links WHERE msg_id=?",
                    "DELETE FROM messages WHERE id=?"):
            con.executemany(sql, rows)
        con.commit()
        progress("index", min(len(ids), (i + 1) * BATCH), len(ids))
    return len(ids)


def rebuild_addresses(con, progress=None):
    """The addresses seen in emails, as they are without the emails that were removed."""
    from .ingest import add_address
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.executescript(db.SCHEMA)
    total = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    for n, m in enumerate(con.execute("SELECT id, sender_name, sender_email, date, body FROM messages ORDER BY rowid"), 1):
        people = [(r[0], r[1]) for r in con.execute("SELECT name, email FROM recipients WHERE msg_id=? ORDER BY rowid", (m["id"],))]
        for name, addr in [(m["sender_name"], m["sender_email"])] + people:
            if addr and "@" in addr:
                add_address(mem, addr, name, m["date"])
        for addr in extract.find_emails(m["body"]):
            add_address(mem, addr, "", m["date"])
        for p in extract.find_postal(m["body"]):
            mem.execute("INSERT OR IGNORE INTO postal(address, msg_id) VALUES (?,?)",
                        (f'{p["street"]}, {p["city"]}, {p["state"]} {p["zip"]}', m["id"]))
        if progress and n % 1000 == 0:
            progress("addresses", n, total)
    con.execute("DELETE FROM addresses")
    con.execute("DELETE FROM postal")
    con.executemany("INSERT INTO addresses(email, name, first_seen, count) VALUES (?,?,?,?)",
                    [tuple(r) for r in mem.execute("SELECT email, name, first_seen, count FROM addresses")])
    con.executemany("INSERT INTO postal(address, msg_id) VALUES (?,?)", [tuple(r) for r in mem.execute("SELECT address, msg_id FROM postal ORDER BY id")])
    con.commit()
    mem.close()

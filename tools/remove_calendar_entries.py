"""Remove calendar entries without attachments that versions before 0.9.0 imported from a .pst.

    python tools/remove_calendar_entries.py <file.pst> [--config <settings folder>] [--apply]

Reports only, unless --apply is given. The .pst is read, never changed. Files go first and the index last, so an
interrupted run can simply be repeated."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from emailarchive import db, extract, ingest  # noqa: E402
from emailarchive.pst_reader import read_pst  # noqa: E402


def plan(con, pst) -> dict:
    """Ids to remove, and counts. An id is kept if any copy of it in the .pst has something attached."""
    plain, keep = set(), set()
    calendar_with = set()
    for m in read_pst(str(pst)):
        mid = ingest.msg_id_for(m)
        if m.is_plain_calendar_entry:
            plain.add(mid)
        else:
            keep.add(mid)
            if m.message_class.upper().startswith("IPM.APPOINTMENT"):
                calendar_with.add(mid)
    digest = ingest.file_sha256(pst)
    rows = {r["id"]: r for r in con.execute(
        "SELECT id, rel_path, readable_path, has_attachments FROM messages WHERE source_id IN "
        "(SELECT id FROM sources WHERE sha256=?)", (digest,))}
    remove = [r for i, r in rows.items() if i in plain - keep and not r["has_attachments"]]
    return {"remove": remove, "imported_from_file": len(rows), "calendar_kept": len(calendar_with & set(rows)),
            "kept_but_attachment_not_saved": sum(1 for i in calendar_with if i in rows and not rows[i]["has_attachments"]),
            "ids_not_in_file": len(set(rows) - plain - keep)}


def _delete_files(root: Path, rows, log):
    folders = set()
    for n, r in enumerate(rows, 1):
        for rel in (r["readable_path"], r["rel_path"]):
            if not rel:
                continue
            if not rel.startswith(("messages/", "_data/")) or ".." in rel.split("/"):
                raise SystemExit("Unexpected path in the index: " + rel)
            (root / rel).unlink(missing_ok=True)
            folders.add((root / rel).parent)
        if n % 1000 == 0:
            log(f"{n} of {len(rows)} entries: files deleted")
    for f in sorted(folders | {f.parent for f in folders}, key=lambda p: -len(p.parts)):
        if f != root and f.name not in ("messages", "_data"):
            try:
                os.rmdir(f)  # only succeeds when empty
            except OSError:
                continue


def _addresses(con, removed: set):
    """The address lists as they would be without the removed messages."""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.executescript(db.SCHEMA)
    people = {}
    for r in con.execute("SELECT msg_id, name, email FROM recipients ORDER BY rowid"):
        if r["msg_id"] not in removed:
            people.setdefault(r["msg_id"], []).append((r["name"], r["email"]))
    for m in con.execute("SELECT id, sender_name, sender_email, date, body FROM messages ORDER BY rowid"):
        if m["id"] in removed:
            continue
        for name, addr in [(m["sender_name"], m["sender_email"])] + people.get(m["id"], []):
            if addr and "@" in addr:
                ingest.add_address(mem, addr, name, m["date"])
        for addr in extract.find_emails(m["body"]):
            ingest.add_address(mem, addr, "", m["date"])
        for p in extract.find_postal(m["body"]):
            mem.execute("INSERT OR IGNORE INTO postal(address, msg_id) VALUES (?,?)",
                        (f'{p["street"]}, {p["city"]}, {p["state"]} {p["zip"]}', m["id"]))
    return ([tuple(r) for r in mem.execute("SELECT email, name, first_seen, count FROM addresses")],
            [tuple(r) for r in mem.execute("SELECT address, msg_id FROM postal ORDER BY id")])


def apply(con, root: Path, rows, log=print):
    ids = {r["id"] for r in rows}
    addresses, postal = _addresses(con, ids)
    con.commit()
    con.execute("BEGIN IMMEDIATE")  # fail now, before touching files, if the app is busy writing
    con.rollback()
    _delete_files(root, rows, log)
    con.execute("CREATE TEMP TABLE gone(id TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO gone VALUES (?)", [(i,) for i in ids])
    con.execute("DELETE FROM msg_fts WHERE msg_id IN (SELECT id FROM gone)")
    con.execute("DELETE FROM recipients WHERE msg_id IN (SELECT id FROM gone)")
    con.execute("DELETE FROM messages WHERE id IN (SELECT id FROM gone)")
    con.execute("DELETE FROM addresses")
    con.execute("DELETE FROM postal")
    con.executemany("INSERT INTO addresses(email, name, first_seen, count) VALUES (?,?,?,?)", addresses)
    con.executemany("INSERT INTO postal(address, msg_id) VALUES (?,?)", postal)
    con.commit()
    con.execute("DROP TABLE gone")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pst", type=Path)
    ap.add_argument("--config", type=Path, default=Path(os.environ.get("APPDATA", ".")) / "EmailArchive")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    root = Path(json.loads((a.config / "config.json").read_text(encoding="utf-8-sig"))["store_root"])
    if not (root / "messages").is_dir():
        raise SystemExit("The archive location cannot be reached")
    con = sqlite3.connect(str(a.config / "index.db"), timeout=60)
    con.row_factory = sqlite3.Row
    count = lambda: con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    p = plan(con, a.pst)
    rows = p.pop("remove")
    print(json.dumps({**p, "to_remove": len(rows), "messages_before": count()}), flush=True)
    if a.apply and rows:
        apply(con, root, rows, lambda s: print(s, flush=True))
        left = sum((root / r[k]).exists() for r in rows[:: max(1, len(rows) // 300)] for k in ("rel_path", "readable_path"))
        print(json.dumps({"removed": len(rows), "messages_after": count(), "sampled_files_still_there": left,
                          "index_check": con.execute("PRAGMA quick_check").fetchone()[0]}))


if __name__ == "__main__":
    main()

"""File management for the store: browse, rename, move, delete, verify, repair."""
import json

from . import filetypes, ingest, readable
from .store import Store, StoreError, safe_filename


def browse(store: Store, rel: str = "") -> dict:
    rel = store.norm(rel) if rel else ""
    if rel and not store.is_dir(rel):
        raise StoreError("Not a folder")
    items = []
    for e in sorted(store.listdir(rel), key=lambda x: (not x.is_dir, x.name.lower())):
        items.append({"name": e.name, "path": f"{rel}/{e.name}" if rel else e.name, "is_dir": e.is_dir,
                      "size": 0 if e.is_dir else e.size, "modified": e.mtime})
    return {"path": rel, "items": items}


def _guard_attachment(rel: str):
    if not rel.startswith("attachments/"):
        raise StoreError("Only files under attachments/ can be changed here")


def rename(con, store: Store, rel: str, new_name: str) -> str:
    rel = store.norm(rel)
    _guard_attachment(rel)
    if not store.exists(rel) or store.is_dir(rel):
        raise StoreError("File not found")
    dst = rel.rsplit("/", 1)[0] + "/" + safe_filename(new_name)
    if store.exists(dst):
        raise StoreError("A file with that name already exists")
    store.move(rel, dst)
    con.execute("UPDATE attachments SET rel_path=? WHERE rel_path=?", (dst, rel))
    con.commit()
    return dst


def move(con, store: Store, rel: str, dest_folder: str) -> str:
    """Move an attachment into another folder inside attachments/ (created if needed)."""
    rel = store.norm(rel)
    _guard_attachment(rel)
    dest_folder = store.norm(dest_folder.strip("/\\"))
    if not (dest_folder == "attachments" or dest_folder.startswith("attachments/")):
        raise StoreError("Destination must be inside attachments/")
    if not store.exists(rel) or store.is_dir(rel):
        raise StoreError("File not found")
    dst = dest_folder + "/" + rel.rsplit("/", 1)[1]
    if store.exists(dst):
        raise StoreError("A file with that name already exists in the destination")
    store.move(rel, dst)
    con.execute("UPDATE attachments SET rel_path=? WHERE rel_path=?", (dst, rel))
    con.commit()
    return dst


def delete(con, store: Store, rel: str, confirm: bool = False) -> dict:
    """Delete an attachment file. Requires explicit confirmation."""
    if not confirm:
        raise StoreError("Deletion must be confirmed")
    rel = store.norm(rel)
    _guard_attachment(rel)
    if not store.exists(rel) or store.is_dir(rel):
        raise StoreError("File not found")
    store.delete(rel)
    n = con.execute("DELETE FROM attachments WHERE rel_path=?", (rel,)).rowcount
    con.commit()
    return {"deleted": rel, "index_rows_removed": n}


def verify(con, store: Store) -> dict:
    """Check every indexed message and attachment against the files on the store."""
    store.refresh()  # never trust a cached folder listing for a verification
    problems = []
    checked = 0
    for r in con.execute("SELECT id, rel_path, readable_path FROM messages"):
        checked += 1
        if r["readable_path"]:
            try:
                if not store.exists(r["readable_path"]):
                    problems.append({"type": "missing_readable", "path": r["readable_path"]})
            except StoreError:
                problems.append({"type": "bad_path", "path": r["readable_path"]})
        try:
            if not store.exists(r["rel_path"]):
                problems.append({"type": "missing_message", "path": r["rel_path"]})
            else:
                json.loads(store.read(r["rel_path"]).decode("utf-8"))
        except StoreError:
            problems.append({"type": "bad_path", "path": r["rel_path"]})
        except Exception:
            problems.append({"type": "corrupt_message", "path": r["rel_path"]})
    for a in con.execute("SELECT rel_path, sha256, size FROM attachments"):
        checked += 1
        try:
            if not store.exists(a["rel_path"]):
                problems.append({"type": "missing_attachment", "path": a["rel_path"]})
            elif store.sha256(a["rel_path"]) != a["sha256"]:
                problems.append({"type": "checksum_mismatch", "path": a["rel_path"]})
        except StoreError:
            problems.append({"type": "bad_path", "path": a["rel_path"]})
    known = {r[0] for r in con.execute("SELECT rel_path FROM messages")} | \
            {r[0] for r in con.execute("SELECT readable_path FROM messages")} | \
            {r[0] for r in con.execute("SELECT rel_path FROM attachments")}
    orphans = [p for p in store.walk_files("") if p not in known]
    return {"checked": checked, "problems": problems, "unindexed_files": orphans, "ok": not problems}


def repair(con, store: Store, my_addresses=()) -> dict:
    """Rebuild the index from the message records on the store (the files are the source of truth).
    Reads _data/ and, for archives made before 0.6, the old messages/**/*.json records."""
    mine = {a.lower() for a in my_addresses}
    for t in ("messages", "recipients", "attachments", "addresses", "postal", "msg_fts"):
        con.execute(f"DELETE FROM {t}")  # nosec B608 - fixed table names
    rebuilt, bad, missing = 0, [], []
    recs = sorted(p for d in ("_data", "messages") for p in store.walk_files(d) if p.endswith(".json"))
    for rel in recs:
        try:
            r = json.loads(store.read(rel).decode("utf-8"))
            r.setdefault("is_mine", 0)
            if r.get("sender_email") in mine:
                r["is_mine"] = 1
            for a in r["attachments"]:
                if not store.exists(a["rel_path"]):
                    missing.append(a["rel_path"])
            trel = readable.readable_path(r)
            ingest.index_record(con, r, rel, None, trel if store.exists(trel) else "")
            rebuilt += 1
        except Exception as exc:
            bad.append({"path": rel, "error": str(exc)})
    con.commit()
    return {"messages_rebuilt": rebuilt, "unreadable": bad, "missing_attachments": sorted(set(missing))}


def upgrade_layout(con, store: Store, progress=None) -> dict:
    """Convert an archive made before 0.6 to the readable layout: a text file per message, the machine record
    moved to _data/, and attachments without an extension given one that matches their content."""
    report = progress or (lambda info: None)
    rows = con.execute("SELECT id, rel_path FROM messages WHERE rel_path LIKE 'messages/%' "
                       "OR readable_path IS NULL OR readable_path=''").fetchall()
    done = converted = renamed = 0
    failed = []
    for row in rows:
        done += 1
        try:
            rec = json.loads(store.read(row["rel_path"]).decode("utf-8"))
            changed = False
            for a in rec["attachments"]:
                if "." in a["orig_name"].rsplit("/", 1)[-1] and a["rel_path"].rsplit(".", 1)[-1] != a["rel_path"]:
                    continue
                if not store.exists(a["rel_path"]):
                    continue
                new_name = filetypes.with_extension(a["rel_path"].rsplit("/", 1)[1], store.read(a["rel_path"]))
                dst = a["rel_path"].rsplit("/", 1)[0] + "/" + new_name
                if new_name != a["rel_path"].rsplit("/", 1)[1]:
                    n = 2
                    base, dot, ext = dst.rpartition(".")
                    while store.exists(dst):
                        dst = f"{base} ({n}).{ext}"
                        n += 1
                    store.move(a["rel_path"], dst)
                    con.execute("UPDATE attachments SET rel_path=? WHERE rel_path=?", (dst, a["rel_path"]))
                    a["rel_path"] = dst
                    renamed += 1
                    changed = True
            jrel, trel = store.write_message(rec)
            if row["rel_path"] != jrel and store.exists(row["rel_path"]):
                store.delete(row["rel_path"])
            con.execute("UPDATE messages SET rel_path=?, readable_path=? WHERE id=?", (jrel, trel, row["id"]))
            converted += 1
        except Exception as exc:
            failed.append({"path": row["rel_path"], "error": str(exc)})
        if done % 20 == 0:
            con.commit()
        report({"phase": "converting", "processed": done, "expected": len(rows), "added": converted})
    con.commit()
    return {"messages_converted": converted, "attachments_renamed": renamed, "failed": failed}

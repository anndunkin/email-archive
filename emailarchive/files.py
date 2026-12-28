"""File management for the store: browse, rename, move, delete, verify, repair."""
import json

from . import contacts, ingest, readable
from .search import attachments_for
from .store import Store, StoreError, safe_filename


def browse(store: Store, rel: str = "", con=None) -> dict:
    rel = store.norm(rel) if rel else ""
    if rel and not store.is_dir(rel):
        raise StoreError("Not a folder")
    items = []
    for e in sorted(store.listdir(rel), key=lambda x: (not x.is_dir, x.name.lower())):
        items.append({"name": e.name, "path": f"{rel}/{e.name}" if rel else e.name, "is_dir": e.is_dir,
                      "size": 0 if e.is_dir else e.size, "modified": e.mtime})
    if con is not None and rel.split("/")[0] in ("messages", "_data"):
        # attachment names come from the local index, so the saved emails need not be opened one by one
        col = "readable_path" if rel.startswith("messages") else "rel_path"
        ids = {r[0]: r[1] for r in con.execute(
            f"SELECT {col}, id FROM messages WHERE has_attachments=1 AND {col} >= ? AND {col} < ?",  # nosec B608 - fixed column names
            (rel + "/", rel + "0"))}  # "0" is the character after "/"
        wanted = [ids[i["path"]] for i in items if i["path"] in ids]
        att = attachments_for(con, wanted)
        for i in items:
            if i["path"] in ids:
                i["attachments"] = att.get(ids[i["path"]], [])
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
    contacts.attachment_changed(con, store, rel, dst)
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
    contacts.attachment_changed(con, store, rel, dst)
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
    n = con.execute("SELECT COUNT(*) FROM attachments WHERE rel_path=?", (rel,)).fetchone()[0]
    contacts.attachment_changed(con, store, rel)
    con.execute("DELETE FROM attachments WHERE rel_path=?", (rel,))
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
    for c in con.execute("SELECT rel_path, vcf_path FROM contacts"):
        checked += 1
        try:
            if json.loads(store.read(c["rel_path"]).decode("utf-8"))["id"] not in c["rel_path"] or not store.exists(c["vcf_path"]):
                problems.append({"type": "missing_contact_card", "path": c["vcf_path"]})
        except Exception:
            problems.append({"type": "missing_or_corrupt_contact", "path": c["rel_path"]})
    for a in con.execute("SELECT DISTINCT rel_path, sha256, size FROM attachments"):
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
            {r[0] for r in con.execute("SELECT rel_path FROM attachments")} | \
            {p for r in con.execute("SELECT rel_path, vcf_path FROM contacts") for p in r}
    orphans = [p for p in store.walk_files("") if p not in known]
    return {"checked": checked, "problems": problems, "unindexed_files": orphans, "ok": not problems}


def repair(con, store: Store, my_addresses=()) -> dict:
    """Rebuild the index from the message records on the store (the files are the source of truth).
    Reads _data/ and, for archives made before 0.6, the old messages/**/*.json records."""
    mine = {a.lower() for a in my_addresses}
    for t in ("messages", "recipients", "attachments", "addresses", "postal", "msg_fts", "attached_emails", "contacts", "item_kinds", "web_links"):
        con.execute(f"DELETE FROM {t}")  # nosec B608 - fixed table names
    rebuilt, bad, missing = 0, [], []
    recs = [p for d in ("messages", "_data") for p in sorted(store.walk_files(d)) if p.endswith(".json") and not p.startswith("_data/contacts/")]  # newest layout last, so it wins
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
    people = 0
    for rel in store.walk_files("_data/contacts") if store.is_dir("_data/contacts") else []:
        try:
            contacts.index_contact(con, json.loads(store.read(rel).decode("utf-8")))
            people += 1
        except Exception as exc:
            bad.append({"path": rel, "error": str(exc)})
    con.commit()
    return {"messages_rebuilt": rebuilt, "contacts_rebuilt": people, "unreadable": bad, "missing_attachments": sorted(set(missing))}


def remove_old_format(con, store: Store) -> dict:
    """Delete message files left by versions before 0.7 (.json records and .txt copies under messages/), but only
    when the same message is now in the archive in the new format. Anything else is kept and counted."""
    html_ids = {r[0]: True for r in con.execute("SELECT id FROM messages WHERE readable_path LIKE '%.html'")}
    short = {i[:8] for i in html_ids}
    removed = kept = 0
    for rel in store.walk_files("messages"):
        name = rel.rsplit("/", 1)[-1]
        if name.endswith(".json"):
            ok = name[:-5] in html_ids
        elif name.endswith(".txt"):
            ok = name[:-4].rsplit(" - ", 1)[-1] in short
        else:
            continue
        if ok:
            store.delete(rel)
            removed += 1
        else:
            kept += 1
    return {"removed": removed, "kept_not_in_new_format": kept}

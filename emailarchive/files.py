"""File management for the store: browse, rename, move, delete, verify, repair."""
import json, os, shutil
from pathlib import Path

from . import ingest
from .store import Store, StoreError, safe_filename, sha256_file


def browse(store: Store, rel: str = "") -> dict:
    base = store.root if not rel else store.resolve(rel)
    if not base.is_dir():
        raise StoreError("Not a folder")
    items = []
    for p in sorted(base.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        if p.name.endswith(".tmp"):
            continue
        st = p.stat()
        items.append({"name": p.name, "path": store.rel(p), "is_dir": p.is_dir(),
                      "size": 0 if p.is_dir() else st.st_size, "modified": st.st_mtime})
    return {"path": "" if base == store.root else store.rel(base), "items": items}


def _guard_attachment(rel: str):
    if not rel.startswith("attachments/"):
        raise StoreError("Only files under attachments/ can be changed here")


def rename(con, store: Store, rel: str, new_name: str) -> str:
    _guard_attachment(rel)
    src = store.resolve(rel)
    if not src.is_file():
        raise StoreError("File not found")
    dst = src.with_name(safe_filename(new_name))
    if dst.exists():
        raise StoreError("A file with that name already exists")
    os.replace(src, dst)
    new_rel = store.rel(dst)
    con.execute("UPDATE attachments SET rel_path=? WHERE rel_path=?", (new_rel, rel))
    con.commit()
    return new_rel


def move(con, store: Store, rel: str, dest_folder: str) -> str:
    """Move an attachment into another folder inside attachments/ (created if needed)."""
    _guard_attachment(rel)
    src = store.resolve(rel)
    if not src.is_file():
        raise StoreError("File not found")
    dest_dir = store.resolve(dest_folder.strip("/\\"))
    if not dest_folder.strip("/\\").startswith("attachments"):
        raise StoreError("Destination must be inside attachments/")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / src.name
    if dst.exists():
        raise StoreError("A file with that name already exists in the destination")
    shutil.move(str(src), str(dst))
    con.execute("UPDATE attachments SET rel_path=? WHERE rel_path=?", (store.rel(dst), rel))
    con.commit()
    return store.rel(dst)


def delete(con, store: Store, rel: str, confirm: bool = False) -> dict:
    """Delete an attachment file. Requires explicit confirmation."""
    if not confirm:
        raise StoreError("Deletion must be confirmed")
    _guard_attachment(rel)
    p = store.resolve(rel)
    if not p.is_file():
        raise StoreError("File not found")
    p.unlink()
    n = con.execute("DELETE FROM attachments WHERE rel_path=?", (rel,)).rowcount
    con.commit()
    return {"deleted": rel, "index_rows_removed": n}


def verify(con, store: Store) -> dict:
    """Check every indexed message and attachment against the files on disk."""
    problems = []
    checked = 0
    for r in con.execute("SELECT id, rel_path FROM messages"):
        checked += 1
        try:
            p = store.resolve(r["rel_path"])
        except StoreError:
            problems.append({"type": "bad_path", "path": r["rel_path"]})
            continue
        if not p.is_file():
            problems.append({"type": "missing_message", "path": r["rel_path"]})
        else:
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                problems.append({"type": "corrupt_message", "path": r["rel_path"]})
    for a in con.execute("SELECT rel_path, sha256, size FROM attachments"):
        checked += 1
        try:
            p = store.resolve(a["rel_path"])
        except StoreError:
            problems.append({"type": "bad_path", "path": a["rel_path"]})
            continue
        if not p.is_file():
            problems.append({"type": "missing_attachment", "path": a["rel_path"]})
        elif sha256_file(p) != a["sha256"]:
            problems.append({"type": "checksum_mismatch", "path": a["rel_path"]})
    known = {r[0] for r in con.execute("SELECT rel_path FROM messages")} | \
            {r[0] for r in con.execute("SELECT rel_path FROM attachments")}
    orphans = []
    for p in store.root.rglob("*"):
        if p.is_file() and not p.name.endswith(".tmp") and store.rel(p) not in known:
            orphans.append(store.rel(p))
    return {"checked": checked, "problems": problems, "unindexed_files": orphans, "ok": not problems}


def repair(con, store: Store, my_addresses=()) -> dict:
    """Rebuild the index from the message files on the store (the files are the source of truth).
    Attachment files are re-checksummed; entries for missing files are dropped and reported."""
    mine = {a.lower() for a in my_addresses}
    for t in ("messages", "recipients", "attachments", "addresses", "postal", "msg_fts"):
        con.execute(f"DELETE FROM {t}")  # nosec B608 - fixed table names
    rebuilt, bad, missing = 0, [], []
    for p in sorted((store.root / "messages").rglob("*.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
            r.setdefault("is_mine", 0)
            if r.get("sender_email") in mine:
                r["is_mine"] = 1
            for a in r["attachments"]:
                ap = store.resolve(a["rel_path"])
                if not ap.is_file():
                    missing.append(a["rel_path"])
            ingest.index_record(con, r, store.rel(p))
            rebuilt += 1
        except Exception as exc:
            bad.append({"path": store.rel(p), "error": str(exc)})
    con.commit()
    return {"messages_rebuilt": rebuilt, "unreadable": bad, "missing_attachments": sorted(set(missing))}

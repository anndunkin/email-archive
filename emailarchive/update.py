"""Bring an archive made by an earlier version up to date, once: categories for notes, chats and journal entries, normal
files for pasted pictures, and the text of signed emails. Nothing is removed, and an interrupted run can be repeated."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import db, ole, signed
from .htmltext import html_to_text
from .kinds import kind_of
from .pst_reader import RawAttachment
from .store import StoreError

DONE = "updated_for"
CURRENT = "3"
_NAMED = re.compile(r"\.[A-Za-z0-9]{1,6}$")
_OBJECT = re.compile(r"\.(ole|bin|dat|obj)$", re.I)


def is_needed(con) -> bool:
    if con.execute("SELECT 1 FROM meta WHERE key=? AND value>=?", (DONE, CURRENT)).fetchone():
        return False
    return con.execute("SELECT 1 FROM messages LIMIT 1").fetchone() is not None


def mark_done(con):
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (DONE, CURRENT))
    db.wait(con.commit)


def _read(store, rel):
    try:
        return store.read(rel)
    except (OSError, StoreError):  # a missing file is reported by Verify; it does not stop the update
        return None


def _each(store, items, path):
    """(item, file content) for each item, reading several files at a time."""
    n = getattr(store.backend, "parallel_writes", 1)
    with ThreadPoolExecutor(n) as pool:
        for i in range(0, len(items), 64):  # a few at a time, so memory stays small
            part = items[i:i + 64]
            yield from zip(part, pool.map(lambda x: _read(store, path(x)), part))


def _categories(con, store, note) -> int:
    """The index does not say what an item is, but its record does. Only likely items are looked at."""
    rows = [tuple(r) for r in con.execute(
        "SELECT id, rel_path FROM messages WHERE (COALESCE(sender_email,'')='' AND COALESCE(sender_name,'')='') OR folder LIKE '%Conversation History%' "
        "OR folder LIKE '%note%' OR folder LIKE '%journal%' OR subject LIKE 'Conversation with %'")]
    found = []
    for n, (row, data) in enumerate(_each(store, rows, lambda r: r[1]), 1):
        try:
            kind = kind_of(json.loads(data.decode("utf-8")).get("message_class", "")) if data else "email"
        except ValueError:
            kind = "email"
        if kind != "email":
            found.append((row[0], kind))
        if n % 50 == 0 or n == len(rows):
            note("categories", n, len(rows))
    con.executemany("INSERT OR REPLACE INTO item_kinds(msg_id, kind) VALUES (?,?)", found)
    db.wait(con.commit)
    return len(found)


def _files(con, wanted) -> list:
    """[(path, name, [ids])] of the attachments whose name is wanted."""
    out = {}
    for name, rel, mid in con.execute("SELECT orig_name, rel_path, msg_id FROM attachments"):
        if wanted(name or ""):
            out.setdefault(rel, (rel, name or "", []))[2].append(mid)
    return list(out.values())


def run(con, store, progress=None, should_stop=None) -> dict:
    from .ingest import GROUP_BYTES, Importer
    note = progress or (lambda step, done, total: None)
    stop = should_stop or (lambda: False)
    result = {"categories": _categories(con, store, note), "pictures": 0, "signed_text": 0, "signed_files": 0, "stopped": False}
    work = Importer(con, store, None, "", "", set())
    try:
        for step, wanted in (("pictures", lambda n: not _NAMED.search(n) or _OBJECT.search(n)), ("signed", signed.is_signed_file)):
            items = _files(con, wanted)
            for n, ((_, name, ids), data) in enumerate(_each(store, items, lambda x: x[0]), 1):
                if stop():
                    result["stopped"] = True
                    break
                if data:
                    for mid in ids:
                        if step == "pictures":
                            result["pictures"] += _picture(work, mid, name, data)
                        else:
                            _signed(work, mid, data, result)
                if work.pending() >= 100 or work.writer.bytes >= GROUP_BYTES:
                    work.commit()
                if n % 10 == 0 or n == len(items):
                    note(step, n, len(items))
            work.commit()
            if result["stopped"]:
                break
    except Exception:
        con.rollback()
        raise
    finally:
        work.writer.close()
    if not result["stopped"]:
        mark_done(con)
    return result


def _picture(work, mid, name, data) -> int:
    found = ole.extract(name, data)
    return int(bool(found) and work.amend(mid, files=[RawAttachment(*found)]))


def _signed(work, mid, data, result):
    content = signed.read(data)
    if content is None:
        return
    row = work.con.execute("SELECT length(trim(body, ' ' || char(9,10,13,160))) FROM messages WHERE id=?", (mid,)).fetchone()
    files = [RawAttachment(n, d, content_id=c) for n, d, c in content.files]
    body = content.text if content.text.strip() else html_to_text(content.html)
    blank = row is not None and not row[0] and bool(body.strip())
    if not files and not blank:
        return
    before = work.attachments
    changed = work.amend(mid, files=files, text=(body, content.html) if blank else None)
    result["signed_files"] += work.attachments - before
    result["signed_text"] += int(blank and changed)

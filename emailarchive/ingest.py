import datetime as dt
import hashlib
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import extract
from . import htmlclean
from .pst_reader import RawMessage, count_messages, read_pst
from .store import Store


def message_key(m: RawMessage) -> str:
    if m.message_id:
        return "mid:" + m.message_id.lower()
    h = hashlib.sha256("|".join([m.date, m.sender_email or m.sender_name, m.subject, m.body[:4000]]).encode("utf-8", "replace"))
    return "hash:" + h.hexdigest()


def msg_id_for(m: RawMessage) -> str:
    return hashlib.sha256(message_key(m).encode("utf-8", "replace")).hexdigest()[:32]


class AlreadyIngested(Exception):
    def __init__(self, source):
        super().__init__("This file has already been ingested")
        self.source = source


def file_sha256(path, progress=None) -> str:
    h = hashlib.sha256()
    done = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(done)
    return h.hexdigest()


def find_source(con, sha256: str):
    """Return the completed import (as a dict) of a file with this content hash, if any."""
    r = con.execute("SELECT * FROM sources WHERE sha256=? AND status='complete' ORDER BY id LIMIT 1", (sha256,)).fetchone()
    return dict(r) if r else None


GROUP_MESSAGES, GROUP_BYTES, GROUP_SECONDS = 200, 64_000_000, 10


class GroupWriter:
    """Saves files several at a time. wait() returns when every file handed over so far is on the store."""

    def __init__(self, store: Store):
        n = getattr(store.backend, "parallel_writes", 1)  # web-based locations take one request at a time
        self.store, self.bytes, self.jobs = store, 0, []
        self.pool = ThreadPoolExecutor(n, thread_name_prefix="nas-write") if n > 1 else None

    def _write(self, rel, data):
        for pause in (0.5, 2, None):
            try:
                return self.store.write(rel, data)
            except OSError:  # a short network hiccup or a file briefly locked by a virus scanner
                if pause is None:
                    raise
                time.sleep(pause)

    def put(self, rel, data):
        self.bytes += len(data)
        if self.pool:
            self.jobs.append(self.pool.submit(self._write, rel, data))
        else:
            self._write(rel, data)

    def wait(self):
        jobs, self.jobs, self.bytes = self.jobs, [], 0
        for j in jobs:
            j.result()

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)


def mark_interrupted(con):
    """At startup nothing is importing, so an import still listed as running was cut off."""
    con.execute("UPDATE sources SET status='interrupted' WHERE status='running'")
    con.commit()


def ingest_pst(con, store: Store, pst_path, my_addresses=(), progress=None, force=False, display_name=None,
               should_stop=None) -> dict:
    """Import one PST. A file whose content hash was already imported is refused unless force=True.
    Files are identified by content, so a renamed or copied PST is still recognised.
    progress(info) receives a dict: phase (hashing | counting | importing), plus counts for that phase.
    Files are saved in groups; a group enters the index only when all its files are on the store, so an import can be
    stopped (should_stop() returns True) or cut off at any point and continued by importing the same file again."""
    report = progress or (lambda info: None)
    p = Path(pst_path)
    size = p.stat().st_size
    report({"phase": "hashing", "bytes_done": 0, "bytes_total": size})
    digest = file_sha256(p, lambda done: report({"phase": "hashing", "bytes_done": done, "bytes_total": size}))
    prior = find_source(con, digest)
    if prior and not force:
        raise AlreadyIngested(prior)
    report({"phase": "counting"})
    try:
        expected = count_messages(str(p))
    except Exception:  # a damaged folder tree: carry on without a total
        expected = 0
    mine = {a.lower() for a in my_addresses}
    total = added = dup = attached = skipped = 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    cur = con.execute("INSERT INTO sources(path, name, size, sha256, status, imported_at, total, added, duplicates) "
                      "VALUES (?,?,?,?,?,?,0,0,0)",
                      (str(p), display_name or p.name, size, digest, "running", now))
    source_id = cur.lastrowid
    con.commit()
    saved = {r[0].lower(): r[1] for r in con.execute("SELECT rel_path, sha256 FROM attachments")}
    names = {e.name.lower() for e in store.listdir("attachments")}
    writer = GroupWriter(store)
    group, group_ids, committed, began, stopped = [], set(), 0, None, False
    pace = deque(maxlen=30)  # (seconds, messages) of recent groups: skipped messages would distort the time left

    def save_group():
        nonlocal committed, began
        writer.wait()
        for rec, jrel, trel in group:
            index_record(con, rec, jrel, source_id, trel)
        con.commit()
        committed += len(group)
        if began:
            pace.append((time.monotonic() - began[0], total - began[1]))
        group.clear()
        group_ids.clear()
        began = None

    try:
        for m in read_pst(str(p)):
            if should_stop and should_stop():
                stopped = True
                break
            total += 1
            mid = msg_id_for(m)
            if m.is_left_out:
                skipped += 1
            elif mid in group_ids or con.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone():
                dup += 1
            else:
                began = began or (time.monotonic(), total - 1)
                atts, embedded = [], []
                for a in m.attachments:
                    if a.embedded:
                        embedded.append(a.name)
                        continue
                    rel, h = store.write_attachment(a.name, a.data, saved, writer.put, names)
                    atts.append({"orig_name": a.name, "rel_path": rel, "size": len(a.data), "sha256": h})
                attached += len(atts)
                body_html = htmlclean.sanitize(m.body_html, htmlclean.cid_map(
                    (a.content_id, a.name, a.data) for a in m.attachments if not a.embedded)) if m.body_html.strip() else ""
                is_mine = int(m.sender_email in mine) if m.sender_email else 0
                record = {"id": mid, "message_id": m.message_id, "subject": m.subject, "sender_name": m.sender_name,
                          "sender_email": m.sender_email, "date": m.date, "folder": m.folder, "message_class": m.message_class, "body": m.body,
                          "body_format": m.body_format, **({"body_html": body_html} if body_html else {}), **({"body_rtf": m.body_rtf} if m.body_rtf else {}),
                          "recipients": [{"kind": k, "name": n, "email": e} for k, n, e in m.recipients],
                          "attachments": atts, **({"embedded_messages": embedded} if embedded else {}),
                          "is_mine": is_mine, "source": p.name}
                group.append((record, *store.write_message(record, writer.put)))
                group_ids.add(mid)
                added += 1
            if group and (len(group) >= GROUP_MESSAGES or writer.bytes >= GROUP_BYTES or time.monotonic() - began[0] >= GROUP_SECONDS):
                save_group()
            spent, seen = sum(x[0] for x in pace), sum(x[1] for x in pace)
            report({"phase": "importing", "processed": total, "expected": expected, "added": added,
                    "duplicates": dup, "attachments": attached, "skipped": skipped, "folder": m.folder,
                    "seconds_left": round((expected - total) * spent / seen) if seen and expected > total else None})
        save_group()
    except Exception:
        con.rollback()
        con.execute("UPDATE sources SET status='failed', total=?, added=?, duplicates=? WHERE id=?",
                    (total, committed, dup, source_id))
        con.commit()
        raise
    finally:
        writer.close()
    con.execute("UPDATE sources SET status=?, total=?, added=?, duplicates=? WHERE id=?",
                ("stopped" if stopped else "complete", total, added, dup, source_id))
    con.commit()
    return {"source_id": source_id, "sha256": digest, "total": total, "added": added, "duplicates": dup,
            "attachments": attached, "skipped": skipped, "stopped": stopped}


def list_sources(con):
    return [dict(r) for r in con.execute(
        "SELECT id, name, path, size, sha256, status, imported_at, total, added, duplicates FROM sources ORDER BY id DESC")]


def check_files(con, paths, progress=None):
    """Report, for each PST path, whether identical content was already ingested."""
    out = []
    for i, p in enumerate(paths):
        p = Path(p)
        try:
            d = file_sha256(p)
        except OSError as e:
            out.append({"name": p.name, "path": str(p), "error": str(e)}); continue
        prior = find_source(con, d)
        out.append({"name": p.name, "path": str(p), "size": p.stat().st_size, "sha256": d,
                    "already_ingested": bool(prior),
                    "ingested_as": prior["name"] if prior else None,
                    "ingested_at": prior["imported_at"] if prior else None})
        if progress:
            progress(i + 1)
    return out


def index_record(con, r: dict, rel_path: str, source_id=None, readable_path: str = ""):
    """Insert one stored message record into the index (used by ingest and rebuild)."""
    # Removing an old search entry reads the whole search table, so it is only done when there is one to remove.
    known = con.execute("SELECT 1 FROM messages WHERE id=?", (r["id"],)).fetchone()
    con.execute("INSERT OR REPLACE INTO messages(id,message_id,subject,sender_name,sender_email,date,folder,body,"
                "has_attachments,is_mine,source_id,rel_path,readable_path,body_html) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["message_id"], r["subject"], r["sender_name"], r["sender_email"], r["date"], r["folder"],
                 r["body"], int(bool(r["attachments"])), r.get("is_mine", 0), source_id, rel_path, readable_path, r.get("body_html", "")))
    if known:
        con.execute("DELETE FROM msg_fts WHERE msg_id=?", (r["id"],))
    con.execute("INSERT INTO msg_fts(msg_id,subject,sender,body) VALUES (?,?,?,?)",
                (r["id"], r["subject"], f'{r["sender_name"]} {r["sender_email"]}', r["body"]))
    con.execute("DELETE FROM recipients WHERE msg_id=?", (r["id"],))
    con.execute("DELETE FROM attachments WHERE msg_id=?", (r["id"],))
    for x in r["recipients"]:
        con.execute("INSERT INTO recipients VALUES (?,?,?,?)", (r["id"], x["kind"], x["name"], x["email"]))
    for a in r["attachments"]:
        con.execute("INSERT INTO attachments(msg_id,orig_name,rel_path,size,sha256) VALUES (?,?,?,?,?)",
                    (r["id"], a["orig_name"], a["rel_path"], a["size"], a["sha256"]))
    # address collection (no duplicates: email is the primary key)
    people = [(r["sender_name"], r["sender_email"])] + [(x["name"], x["email"]) for x in r["recipients"]]
    for name, addr in people:
        if addr and "@" in addr:
            add_address(con, addr, name, r["date"])
    for addr in extract.find_emails(r["body"]):
        add_address(con, addr, "", r["date"])
    for p in extract.find_postal(r["body"]):
        s = f'{p["street"]}, {p["city"]}, {p["state"]} {p["zip"]}'
        con.execute("INSERT OR IGNORE INTO postal(address, msg_id) VALUES (?,?)", (s, r["id"]))


def add_address(con, email, name, date):
    email = email.lower().strip()
    row = con.execute("SELECT name FROM addresses WHERE email=?", (email,)).fetchone()
    if row is None:
        con.execute("INSERT INTO addresses(email,name,first_seen,count) VALUES (?,?,?,1)", (email, name or "", date))
    else:
        con.execute("UPDATE addresses SET count=count+1, name=CASE WHEN name='' THEN ? ELSE name END WHERE email=?",
                    (name or "", email))

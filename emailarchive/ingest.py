import datetime as dt
import hashlib
import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import contacts, extract, htmlclean, readable
from .outlook_contacts import is_contact
from .pst_reader import RawMessage, count_messages, read_pst
from .store import Store, StoreError

READER = 2  # what an import captures: 2 = 1.2.0, full contact details and attached emails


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
    """Return the completed import (as a dict) of a file with this content hash, if any. An import by a version that did
    not save contact details and attached emails does not count: importing the file again adds them."""
    r = con.execute("SELECT * FROM sources WHERE sha256=? AND status='complete' AND reader>=? ORDER BY id LIMIT 1", (sha256, READER)).fetchone()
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


class Importer:
    """One import run: saves emails (with the emails attached to them) and contacts, a group at a time."""

    def __init__(self, con, store: Store, source_id: int, file_name: str, digest: str, mine: set):
        self.con, self.store, self.source_id, self.file_name, self.digest, self.mine = con, store, source_id, file_name, digest, mine
        self.saved = {r[0].lower(): r[1] for r in con.execute("SELECT rel_path, sha256 FROM attachments")}
        self.names = {e.name.lower() for e in store.listdir("attachments")}
        self.writer = GroupWriter(store)
        self.book = contacts.ContactBook(con)
        self.group, self.pages, self.updated = [], {}, []  # pages: {id: page} of the emails in this group
        self.outdated = set()  # contacts and feed items that earlier versions saved as if they were emails
        self.committed = self.attachments = self.attached_emails = 0
        self.damaged, self.damaged_list = 0, []

    def note_damage(self, m, problems):
        self.damaged += 1
        if len(self.damaged_list) < 500:
            self.damaged_list.append({"folder": m.folder, "subject": m.subject[:200], "date": m.date, "problems": problems[:10]})

    def id_of(self, m) -> str:
        """The usual id. Something with nothing to tell it apart gets one from its position in the file."""
        if m.place:
            return hashlib.sha256(f"damaged:{self.digest}:{m.place}".encode("utf-8", "replace")).hexdigest()[:32]
        return msg_id_for(m)

    def page_of(self, mid: str):
        """Page of a saved email, or None when it is not in the archive yet."""
        if mid in self.pages:
            return self.pages[mid]
        r = self.con.execute("SELECT readable_path FROM messages WHERE id=?", (mid,)).fetchone()
        return (r[0] or "") if r else None

    def save_files(self, m) -> list:
        out = []
        for a in m.attachments:
            if not a.embedded:
                rel, h = self.store.write_attachment(a.name, a.data, self.saved, self.writer.put, self.names)
                out.append({"orig_name": a.name, "rel_path": rel, "size": len(a.data), "sha256": h})
        self.attachments += len(out)
        return out

    def save_attached(self, m, parent: dict) -> tuple:
        """Save the emails attached to m as emails of their own. Returns (links to them, names of unreadable ones)."""
        links, unreadable = [], []
        for n, a in enumerate(m.attachments):
            if not a.embedded:
                continue
            inner = a.message
            if inner is None:
                unreadable.append(a.name)
                continue
            mid = msg_id_for(inner)
            if mid == parent["id"] or not (inner.message_id or (inner.date and (inner.subject or inner.body))):
                mid = hashlib.sha256(f"attached:{parent['id']}:{n}".encode()).hexdigest()[:32]
            page = self.page_of(mid)
            if page is None:
                page = self.save_email(inner, mid, parent)
                self.attached_emails += 1
            if inner.contact and inner.contact["fields"]:
                self.book.add(dict(inner.contact), self.file_name, m.folder)
            if not any(x["id"] == mid for x in links):
                links.append({"id": mid, "name": a.name or inner.subject or "(no subject)", "path": page})
        return links, unreadable

    def save_email(self, m, mid: str, parent: dict = None) -> str:
        files = self.save_files(m)
        body_html = htmlclean.sanitize(m.body_html, htmlclean.cid_map(
            (a.content_id, a.name, a.data) for a in m.attachments if not a.embedded)) if m.body_html.strip() else ""
        body = m.body
        if parent and m.contact:
            body = contacts.as_text(m.contact)
        record = {"id": mid, "message_id": m.message_id, "subject": m.subject, "sender_name": m.sender_name,
                  "sender_email": m.sender_email, "date": m.date, "folder": m.folder, "message_class": m.message_class, "body": body,
                  "body_format": m.body_format, **({"body_html": body_html} if body_html else {}), **({"body_rtf": m.body_rtf} if m.body_rtf else {}),
                  "recipients": [{"kind": k, "name": n, "email": e} for k, n, e in m.recipients],
                  "attachments": files, "is_mine": int(m.sender_email in self.mine) if m.sender_email else 0, "source": self.file_name}
        if m.problems:
            record["problems"] = m.problems
        if parent:
            record.update(attached_only=True, attached_to=[{"id": parent["id"], "name": parent["subject"] or "(no subject)", "path": parent["path"]}])
        self.pages[mid] = page = readable.readable_path(record)  # known before the attached emails are saved: they link back to it
        links, unreadable = self.save_attached(m, {"id": mid, "subject": m.subject, "path": page})
        if links:
            record["attached_emails"] = links
        if unreadable:
            record["embedded_messages"] = unreadable
        self.group.append((record, *self.store.write_message(record, self.writer.put)))
        return page

    def complete_existing(self, m, mid: str):
        """An email that is already in the archive: add what an earlier version left out, or note that an email known
        only as an attachment also exists on its own."""
        row = self.con.execute("SELECT rel_path, attached_only FROM messages WHERE id=?", (mid,)).fetchone()
        inner = [a for a in m.attachments if a.embedded and a.message is not None]
        have = self.con.execute("SELECT COUNT(*) FROM attached_emails WHERE parent_id=?", (mid,)).fetchone()[0]
        add_links = bool(inner) and not have
        if not add_links and not row["attached_only"]:
            return
        record = json.loads(self.store.read(row["rel_path"]).decode("utf-8"))
        if row["attached_only"]:
            record.pop("attached_only", None)
            record["folder"] = m.folder
        if add_links:
            links, unreadable = self.save_attached(m, {"id": mid, "subject": record["subject"], "path": readable.readable_path(record)})
            record["attached_emails"] = links
            record.pop("embedded_messages", None)
            if unreadable:
                record["embedded_messages"] = unreadable
        self.store.write_message(record, self.writer.put)
        self.updated.append(record)
        self.pages[mid] = readable.readable_path(record)

    def save_contact(self, m) -> str:
        """Returns new, merged, same or blank."""
        files = self.save_files(m)
        if not m.contact["fields"] and not files:
            return "blank"
        c = dict(m.contact)
        result = self.book.add(c, self.file_name, m.folder)
        for f in files:
            self.book.add_attachment(c["merged_into"], f)
        for a in m.attachments:  # an email filed with a contact is kept as an email
            if a.embedded and a.message is not None and self.page_of(msg_id_for(a.message)) is None:
                self.save_email(a.message, msg_id_for(a.message))
        return result

    def pending(self) -> int:
        return len(self.group) + len(self.updated) + len(self.book.dirty)

    def commit(self):
        """Files first; the index only when all of them are on the store."""
        self.book.write(self.writer.put)
        self.writer.wait()
        for rec, jrel, trel in self.group:
            index_record(self.con, rec, jrel, self.source_id, trel)
        for rec in self.updated:
            self.con.execute("UPDATE messages SET folder=?, attached_only=?, has_attachments=? WHERE id=?",
                             (rec["folder"], int(bool(rec.get("attached_only"))), _has_attachments(rec), rec["id"]))
            index_links(self.con, rec)
        unused = self.book.commit()
        self.con.commit()
        for rel in unused:
            self.store.delete_if_there(rel)
        self.committed += len(self.group)
        self.group, self.updated, self.pages = [], [], {}


def ingest_pst(con, store: Store, pst_path, my_addresses=(), progress=None, force=False, display_name=None,
               should_stop=None, skip_folders=()) -> dict:
    """Import one PST. A file whose content hash was already imported is refused unless force=True.
    Files are identified by content, so a renamed or copied PST is still recognised.
    progress(info) receives a dict: phase (hashing | counting | importing), plus counts for that phase.
    Files are saved in groups; a group enters the index only when all its files are on the store, so an import can be
    stopped (should_stop() returns True) or cut off at any point and continued by importing the same file again.
    skip_folders: names of Outlook folders to leave out, with everything inside them."""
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
    n = {k: 0 for k in ("total", "added", "duplicates", "skipped", "feeds", "contacts_new", "contacts_merged", "contacts_same", "contacts_blank")}
    now = dt.datetime.now().isoformat(timespec="seconds")
    cur = con.execute("INSERT INTO sources(path, name, size, sha256, status, imported_at, total, added, duplicates, reader) "
                      "VALUES (?,?,?,?,?,?,0,0,0,?)", (str(p), display_name or p.name, size, digest, "running", now, READER))
    source_id = cur.lastrowid
    con.commit()
    run = Importer(con, store, source_id, display_name or p.name, digest, {a.lower() for a in my_addresses})
    began, stopped = None, False
    pace = deque(maxlen=30)  # (seconds, messages) of recent groups: skipped messages would distort the time left

    def in_index(mid):
        return con.execute("SELECT attached_only FROM messages WHERE id=?", (mid,)).fetchone()

    def commit():
        nonlocal began
        run.commit()
        if began:
            pace.append((time.monotonic() - began[0], n["total"] - began[1]))
        began = None

    def finish(status, added):
        found = n["contacts_new"] + n["contacts_merged"] + n["contacts_same"]
        con.execute("UPDATE sources SET status=?, total=?, added=?, duplicates=?, contacts=?, damaged=?, damaged_list=? WHERE id=?",
                    (status, n["total"], added, n["duplicates"], found, run.damaged, json.dumps(run.damaged_list, ensure_ascii=False), source_id))
        con.commit()

    try:
        for m in read_pst(str(p), skip_folders) if skip_folders else read_pst(str(p)):
            if should_stop and should_stop():
                stopped = True
                break
            n["total"] += 1
            before = time.monotonic(), n["total"] - 1
            if m.message_class == "LEFT.OUT" or m.is_rss:
                n["feeds"] += 1
                if m.is_rss and in_index(msg_id_for(m)):
                    run.outdated.add(msg_id_for(m))
            elif m.is_left_out:
                n["skipped"] += 1
            elif m.contact is not None:
                n["contacts_" + run.save_contact(m)] += 1
                if in_index(msg_id_for(m)):
                    run.outdated.add(msg_id_for(m))
            else:
                mid = run.id_of(m)
                if mid in run.pages and any(r[0]["id"] == mid and r[0].get("attached_only") for r in run.group):
                    commit()  # so far known only as an attachment
                if mid in run.pages:
                    n["duplicates"] += 1
                elif in_index(mid):
                    n["duplicates"] += 1
                    run.complete_existing(m, mid)
                else:
                    run.save_email(m, mid)
                    n["added"] += 1
            if m.problems:
                run.note_damage(m, m.problems)
            if run.pending():
                began = began or before
                if run.pending() >= GROUP_MESSAGES or run.writer.bytes >= GROUP_BYTES or time.monotonic() - began[0] >= GROUP_SECONDS:
                    commit()
            spent, seen = sum(x[0] for x in pace), sum(x[1] for x in pace)
            report({"phase": "importing", "processed": n["total"], "expected": expected, **{k: v for k, v in n.items() if k != "total"},
                    "attachments": run.attachments, "attached_emails": run.attached_emails, "damaged": run.damaged, "folder": m.folder,
                    "seconds_left": round((expected - n["total"]) * spent / seen) if seen and expected > n["total"] else None})
        commit()
        report({"phase": "finishing", "processed": n["total"], "expected": expected})
        if not stopped:  # placeholders an earlier version made for items it could not read; they have been read again now
            run.outdated |= {r[0] for r in con.execute(
                "SELECT id FROM messages WHERE subject LIKE '[unreadable message:%' AND source_id IN (SELECT id FROM sources WHERE sha256=? AND COALESCE(reader,1)<2)",
                (digest,))}
        remove_outdated(con, store, run.outdated)
    except Exception:
        con.rollback()
        finish("failed", run.committed)
        raise
    finally:
        run.writer.close()
    finish("stopped" if stopped else "complete", n["added"])
    return {"source_id": source_id, "sha256": digest, **n, "attachments": run.attachments, "attached_emails": run.attached_emails,
            "damaged": run.damaged, "stopped": stopped}


def remove_outdated(con, store: Store, ids):
    """Remove contacts and feed items from the emails. The saved record is checked first, so an email is never removed."""
    from . import cleanup
    sure = []
    for mid in ids:
        r = con.execute("SELECT rel_path, subject FROM messages WHERE id=?", (mid,)).fetchone()
        if not r:
            continue
        try:
            cls = json.loads(store.read(r["rel_path"]).decode("utf-8")).get("message_class", "")
        except (OSError, ValueError, StoreError):
            continue
        if is_contact(cls) or (cls.upper() + ".").startswith("IPM.POST.RSS.") or r["subject"].startswith("[unreadable message:"):
            sure.append(mid)
    cleanup.remove_messages(con, store, sure)


def list_sources(con):
    rows = [dict(r) for r in con.execute(
        "SELECT id, name, path, size, sha256, status, imported_at, total, added, duplicates, contacts, damaged, COALESCE(reader,1) AS reader FROM sources ORDER BY id DESC")]
    current = {r["sha256"] for r in rows if r["reader"] >= READER and r["status"] == "complete"}
    for r in rows:
        r["import_again"] = r["reader"] < READER and r["status"] == "complete" and r["sha256"] not in current
    return rows


def damaged_items(con, source_id: int) -> list:
    r = con.execute("SELECT damaged_list FROM sources WHERE id=?", (source_id,)).fetchone()
    return json.loads(r[0]) if r and r[0] else []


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
        older = None if prior else con.execute("SELECT name FROM sources WHERE sha256=? AND status='complete' LIMIT 1", (d,)).fetchone()
        out.append({"name": p.name, "path": str(p), "size": p.stat().st_size, "sha256": d,
                    "already_ingested": bool(prior), "import_again": bool(older),
                    "ingested_as": prior["name"] if prior else None,
                    "ingested_at": prior["imported_at"] if prior else None})
        if progress:
            progress(i + 1)
    return out


def _has_attachments(r: dict) -> int:
    return int(bool(r["attachments"] or r.get("attached_emails")))


def index_links(con, r: dict):
    con.execute("DELETE FROM attached_emails WHERE parent_id=?", (r["id"],))
    con.executemany("INSERT INTO attached_emails(parent_id, child_id, name, pos) VALUES (?,?,?,?)",
                    [(r["id"], x["id"], x["name"], i) for i, x in enumerate(r.get("attached_emails", []))])


def index_record(con, r: dict, rel_path: str, source_id=None, readable_path: str = ""):
    """Insert one stored message record into the index (used by ingest and rebuild)."""
    # Removing an old search entry reads the whole search table, so it is only done when there is one to remove.
    known = con.execute("SELECT 1 FROM messages WHERE id=?", (r["id"],)).fetchone()
    con.execute("INSERT OR REPLACE INTO messages(id,message_id,subject,sender_name,sender_email,date,folder,body,"
                "has_attachments,is_mine,source_id,rel_path,readable_path,body_html,attached_only) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["message_id"], r["subject"], r["sender_name"], r["sender_email"], r["date"], r["folder"],
                 r["body"], _has_attachments(r), r.get("is_mine", 0), source_id, rel_path, readable_path, r.get("body_html", ""),
                 int(bool(r.get("attached_only")))))
    index_links(con, r)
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

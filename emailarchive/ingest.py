import datetime as dt
import errno
import hashlib
import html
import json
import re
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import contacts, db, extract, htmlclean, readable
from .kinds import kind_of
from .msg_reader import find_files, long_path, read_msg
from .outlook_contacts import is_contact
from .pst_reader import RawMessage, count_messages, is_calendar_or_task, read_pst, was_misread
from .store import Store, StoreError, sha256_bytes

# What an import captures: 2 = 1.2.0, full contact details and attached emails; 3 = 1.3.0, pictures from pasted objects,
# signed emails, voice notes, links to online files, and parts that another copy of an email lacks.
READER = 3
FULL_CONTACTS = 2
_IMAGE = re.compile(r"\.(png|jpe?g|gif|bmp|emf|wmf|tiff?)$", re.I)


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


def is_loose(path) -> bool:
    """A .msg file, or a folder with .msg files in it."""
    return Path(path).suffix.lower() == ".msg" or Path(path).is_dir()


def source_size(path) -> int:
    return sum(Path(f).stat().st_size for _, f in find_files(path)) if is_loose(path) else Path(path).stat().st_size


def source_sha256(path, progress=None) -> str:
    """What identifies a source: the content of the file, or the names and content of all .msg files in a folder."""
    if not Path(path).is_dir():
        return file_sha256(long_path(path), progress)
    h, done = hashlib.sha256(b"folder of .msg files\n"), 0
    for name, full in find_files(path):
        h.update(f"{name}\0{file_sha256(full)}\n".encode("utf-8", "surrogatepass"))
        done += Path(full).stat().st_size
        if progress:
            progress(done)
    return h.hexdigest()


def find_source(con, sha256: str):
    """Return the completed import (as a dict) of a file with this content hash, if any. An import by an earlier version
    that saved less does not count: importing the file again adds what is missing."""
    r = con.execute("SELECT * FROM sources WHERE sha256=? AND status='complete' AND reader>=? ORDER BY id LIMIT 1", (sha256, READER)).fetchone()
    return dict(r) if r else None


GROUP_MESSAGES, GROUP_BYTES, GROUP_SECONDS = 200, 64_000_000, 10


# Seconds between tries to save a file. The long ones, four minutes together, are only for a lost connection.
WRITE_PAUSES = ((0.5, False), (2, False), (5, True), (10, True), (20, True), (30, True), (45, True), (60, True), (70, True))
LOST_WINERROR = {51, 53, 54, 55, 59, 64, 67, 121, 1203, 1222, 1225, 1231, 1232, 1236, 1237, 1256}
LOST_ERRNO = {getattr(errno, n) for n in ("ENETDOWN", "ENETUNREACH", "ENETRESET", "ECONNRESET", "ECONNABORTED", "ETIMEDOUT", "EHOSTDOWN",
                                          "EHOSTUNREACH") if hasattr(errno, n)}


def connection_lost(e: OSError) -> bool:
    """True for errors that mean the NAS cannot be reached right now, such as Wi-Fi that drops."""
    return getattr(e, "winerror", None) in LOST_WINERROR or e.errno in LOST_ERRNO


class GroupWriter:
    """Saves files several at a time. wait() returns when every file handed over so far is on the store."""

    def __init__(self, store: Store):
        n = getattr(store.backend, "parallel_writes", 1)  # web-based locations take one request at a time
        self.store, self.bytes, self.jobs = store, 0, []
        self.pool = ThreadPoolExecutor(n, thread_name_prefix="nas-write") if n > 1 else None

    def _write(self, rel, data):
        for pause, lost_only in WRITE_PAUSES:
            try:
                return self.store.write(rel, data)
            except OSError as e:  # a file briefly locked by a virus scanner, or the connection to the NAS is gone for a while
                if lost_only and not connection_lost(e):
                    raise
            time.sleep(pause)
        return self.store.write(rel, data)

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
    db.begin(con)
    con.execute("UPDATE sources SET status='interrupted' WHERE status='running'")
    db.wait(con.commit)


def _words(text: str) -> list:
    return re.findall(r"\w+", (text or "").lower())


def _topic(subject: str) -> str:
    """Subject without RE:, FW:, a [list name] and the like, and without differences in case, spaces and punctuation."""
    subject = re.sub(r"(?is)\s+boundary=\"[^\"]*(\".*)?$", "", subject or "")  # mail header text some senders leave behind the subject
    return " ".join(_words(re.sub(r"(?i)^(\s*((re|fwd?|copy|accepted|declined|tentative|updated|canceled|cancelled)\s*:|\[[^\[\]]*\]))+", "",
                                  subject or "")))


_WEB = re.compile(r"(?i)\b(https?://|mailto:|tel:|cid:)[^\s<>\"]+")  # one copy can spell out the addresses behind its links


def _apart(a: str, b: str) -> bool:
    """Dates more than a day apart. Copies of one email can differ by hours, because of time zones and summer time."""
    try:
        x, y = (dt.datetime.fromisoformat(s[:19]) for s in (a, b))
    except (TypeError, ValueError):
        return False
    return abs((x - y).total_seconds()) > 25 * 3600


def _addresses(text: str) -> set:
    """Web addresses in a text or page, without differences in how mail programs write them."""
    text = html.unescape((text or "").replace("=3D", "="))
    return {m.group().rstrip(".,;:!?)]}'*").lower() for m in _WEB.finditer(text) if not m.group().lower().startswith("cid:")}


def is_fuller(new: str, old: str, new_html: str = "") -> bool:
    """True when new has all of old and clearly more, besides web addresses. Two copies that merely differ are left as they
    are, and so is a text with web addresses that the new copy has neither in its text nor behind its links."""
    a, b = _words(_WEB.sub(" ", new or "")), _words(_WEB.sub(" ", old or ""))
    if b and not (len(a) >= len(b) + 5 and sum((Counter(a) & Counter(b)).values()) >= 0.95 * len(b)):
        return False
    return bool(a) and _addresses(old) <= _addresses(new) | _addresses(new_html)


def _same_moment(a: str, b: str) -> bool:
    """The same time, give or take whole hours: programs did not agree on time zones and summer time."""
    try:
        x, y = (dt.datetime.fromisoformat(s[:19]) for s in (a, b))
    except (TypeError, ValueError):
        return False
    gap = abs((x - y).total_seconds())
    return gap <= 14 * 3600 + 120 and min(gap % 3600, 3600 - gap % 3600) <= 120


def _same_second(a: str, b: str) -> bool:
    try:
        x, y = (dt.datetime.fromisoformat(s[:19]) for s in (a, b))
    except (TypeError, ValueError):
        return False
    return abs((x - y).total_seconds()) <= 2


def _same_text(a: str, b: str) -> bool:
    a, b = (Counter(_words(_WEB.sub(" ", x or ""))) for x in (a, b))
    return sum((a & b).values()) >= 0.95 * max(sum(a.values()), sum(b.values()))


def _plain(subject: str) -> str:
    """Subject without the "Copy:" of a copied calendar entry. RE: and FW: stay: both can be sent within a minute."""
    return re.sub(r"(?i)^\s*(copy:\s*)+", "", subject or "").strip()


def _holds(a: str, b: str, start: bool) -> bool:
    """True when one text has nearly all of the other. Only for emails of the same time: one copy can lack the older emails
    below it, or run words of a table together. start: they must also begin the same way, where a reply has its own words."""
    a, b = (_words(_WEB.sub(" ", x or "")) for x in (a, b))
    n = min(len(a), len(b))
    if not n or start and a[:min(n, 12)] != b[:min(n, 12)]:
        return a == b
    return sum((Counter(a) & Counter(b)).values()) >= 0.75 * n


def _is_chat(m) -> bool:
    return m.message_class.upper().startswith("IPM.NOTE.MICROSOFT.CONVERSATION")


def _to_the_minute(m) -> bool:
    """Many sent emails have no seconds in their time. Parts of a chat can be saved a second apart."""
    return m.date[17:19] in ("", "00") or _is_chat(m)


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
        self.deleted = {r[0] for r in con.execute("SELECT id FROM deleted")}  # deleted on purpose, so not saved again
        self.committed = self.attachments = self.attached_emails = 0
        self.damaged, self.damaged_list = 0, []
        self.new_text = set()  # emails in updated whose text changed
        self.busy = set()  # emails being completed right now
        self.by_subject = None  # {subject without Copy: : [(id, date, was deleted, is from this import)]}, read when the first loose .msg file needs it
        self.search_rows = None  # {id: row of the search table}, read when first needed

    def note_damage(self, m, problems):
        self.damaged += 1
        if len(self.damaged_list) < 500:
            self.damaged_list.append({"folder": m.folder, "subject": m.subject[:200], "date": m.date, "problems": problems[:10]})

    def id_of(self, m) -> str:
        """The usual id. Something with nothing to tell it apart gets one from its position in the file."""
        if m.place:
            return hashlib.sha256(f"damaged:{self.digest}:{m.place}".encode("utf-8", "replace")).hexdigest()[:32]
        mid = self.distinct(m, msg_id_for(m))
        return self.copy_of(m, mid) if m.loose or not m.message_id else mid

    def copy_of(self, m, mid: str) -> str:
        """The id of the same email from another file. A loose .msg file often lacks the message id that a .pst file has, and sent
        emails have none at all, so these are recognised by their subject, time, sender and text. Otherwise mid. In a mailbox the
        time must be the same to the second: a reply can hold all of the email it answers."""
        same_time = _same_moment if m.loose else _same_second
        if self.by_subject is None:
            self.by_subject = {}
            for sql, gone in (("SELECT id, subject, date FROM messages", False), ("SELECT id, subject, date FROM deleted WHERE subject IS NOT NULL", True)):
                for r in self.con.execute(sql):
                    self.by_subject.setdefault(_plain(r[1]), []).append((r[0], r[2], gone, False))
        if mid not in self.deleted and self.page_of(mid) is None:
            for other, date, gone, here in self.by_subject.get(_plain(m.subject), []):
                if same_time(m.date, date) and (gone or self._same_email(m, other, here)):
                    return other
            self.by_subject.setdefault(_plain(m.subject), []).append((mid, m.date, False, True))
        return mid

    def _same_email(self, m, mid: str, here: bool = False) -> bool:
        """Rather a second copy than a lost email: when in doubt the answer is no."""
        sql = "SELECT sender_name, sender_email, body, folder FROM messages WHERE id=?"
        r = next((g[0] for g in self.group if g[0]["id"] == mid), None) or self.con.execute(sql, (mid,)).fetchone()
        if r is not None and not m.loose and (here or _is_chat(m)) and _words(m.body) != _words(r["body"]):
            return False  # one file has the same text for both copies, and a chat is saved again when it goes on
        rough = not m.loose and _to_the_minute(m)
        if r is None or not (_same_text(m.body, r["body"]) if m.loose else _holds(m.body, r["body"], rough)):
            return False
        if rough and not is_calendar_or_task(m.message_class):  # the same words can go to several people within a minute
            theirs = [x["name"] for x in r["recipients"]] if "recipients" in r.keys() else \
                [x[0] for x in self.con.execute("SELECT name FROM recipients WHERE msg_id=?", (mid,))]
            theirs = [next((x[1] for x in m.recipients if was_misread(name, x[1])), name) for name in theirs]
            if {" ".join(sorted(_words(x[1]))) for x in m.recipients} != {" ".join(sorted(_words(x))) for x in theirs}:
                return False
        if not m.loose and is_calendar_or_task(m.message_class) != ("calendar" in (r["folder"] or "").lower().rsplit("/", 1)[-1]):
            return False  # an invitation and the calendar entry made from it are two things
        if m.sender_email and r["sender_email"]:
            return m.sender_email == r["sender_email"] or set(_words(m.sender_name)) == set(_words(r["sender_name"])) != set()
        a, b = (set(_words(x)) for x in (m.sender_name, r["sender_name"]))
        return not a or not b or a <= b or b <= a

    def distinct(self, m, mid: str) -> str:
        """mid, or another id when mid belongs to a different email. Every meeting of a series has the same message id, but each
        can have its own agenda and files. Some senders (airlines, shops) use one message id for all their emails, and often the
        same subject too: those were sent more than a day apart and say something else."""
        row = self._known(mid)
        if row is not None and _topic(row["subject"]) != _topic(m.subject):
            mid = hashlib.sha256(f"other:{mid}:{_topic(m.subject)}".encode("utf-8", "replace")).hexdigest()[:32]
            row = self._known(mid)
        if row is None or not _apart(m.date, row["date"]) or not sum((Counter(_words(m.body)) - Counter(_words(row["body"]))).values()):
            return mid
        sent = dt.datetime.fromisoformat(m.date[:19])
        ids = [hashlib.sha256(f"other:{mid}:{(sent + dt.timedelta(hours=h)).isoformat()[:16]}".encode()).hexdigest()[:32] for h in (0, 1, -1)]
        return next((i for i in ids if self._known(i) is not None), ids[0])  # an hour more or less: a copy saved in summer time

    def is_leftover(self, m, mid: str) -> bool:
        """A calendar entry without a date, whose files are all in the archive already."""
        if m.date or not is_calendar_or_task(m.message_class) or self.page_of(mid) is not None:
            return False
        have = set(self.saved.values())
        return all(not a.embedded and not a.link and (not a.data or sha256_bytes(a.data) in have) for a in m.attachments)

    def _known(self, mid: str):
        """Subject, date and text of an email that is saved, waiting to be saved with this group, or deleted on purpose (without its text)."""
        rec = next((x for x in [g[0] for g in self.group] + self.updated if x["id"] == mid), None) if mid in self.pages else None
        return rec or self.con.execute("SELECT subject, date, body FROM messages WHERE id=?", (mid,)).fetchone() or \
            self.con.execute("SELECT subject, date, '' AS body FROM deleted WHERE id=? AND subject IS NOT NULL", (mid,)).fetchone()

    def page_of(self, mid: str):
        """Page of a saved email, or None when it is not in the archive yet."""
        if mid in self.pages:
            return self.pages[mid]
        r = self.con.execute("SELECT readable_path FROM messages WHERE id=?", (mid,)).fetchone()
        return (r[0] or "") if r else None

    def save_files(self, atts) -> list:
        out = []
        for a in atts:
            if not a.embedded and not a.link:
                rel, h = self.store.write_attachment(a.name, a.data, self.saved, self.writer.put, self.names)
                out.append({"orig_name": a.name, "rel_path": rel, "size": len(a.data), "sha256": h})
        self.attachments += len(out)
        return out

    def attached_id(self, inner, parent_id: str, n: int) -> str:
        mid = msg_id_for(inner)
        if mid == parent_id or not (inner.message_id or (inner.date and (inner.subject or inner.body))):
            return hashlib.sha256(f"attached:{parent_id}:{n}".encode()).hexdigest()[:32]
        return self.distinct(inner, mid)

    def save_attached(self, m, parent: dict, known=()) -> tuple:
        """Save the emails attached to m as emails of their own. Returns (links to them, names of unreadable ones).
        known: links the parent already has; an email with the same subject and date is not linked twice."""
        wrong = {msg_id_for(a.message) for a in m.attachments if a.message is not None}  # linked before ids were told apart
        wrong -= {self.attached_id(a.message, parent["id"], n) for n, a in enumerate(m.attachments) if a.message is not None}
        links, unreadable = [x for x in known if x["id"] not in wrong], []
        seen = self._children(x["id"] for x in links)
        for n, a in enumerate(m.attachments):
            if not a.embedded:
                continue
            inner = a.message
            if inner is None:
                unreadable.append(a.name)
                continue
            mid = self.attached_id(inner, parent["id"], n)
            if (inner.subject, inner.date) in seen:
                continue
            page = self.page_of(mid)
            if page is None:
                page = self.save_email(inner, mid, parent)
                self.attached_emails += 1
            elif inner.contact is None:
                self.complete_existing(inner, mid, nested=True)
            if inner.contact and inner.contact["fields"]:
                self.book.add(dict(inner.contact), self.file_name, m.folder)
            if not any(x["id"] == mid for x in links):
                links.append({"id": mid, "name": a.name or inner.subject or "(no subject)", "path": page})
        return links, unreadable

    def _children(self, ids) -> set:
        """(subject, date) of saved emails."""
        found = (self.con.execute("SELECT subject, date FROM messages WHERE id=?", (i,)).fetchone() for i in list(ids))
        return {(r[0], r[1]) for r in found if r}

    @staticmethod
    def clean_html(markup, atts) -> str:
        if not markup.strip():
            return ""
        return htmlclean.sanitize(markup, htmlclean.cid_map((a.content_id, a.name, a.data) for a in atts if not a.embedded and not a.link))

    def save_email(self, m, mid: str, parent: dict = None) -> str:
        files = self.save_files(m.attachments)
        body_html = self.clean_html(m.body_html, m.attachments)
        body = m.body
        if parent and m.contact:
            body = contacts.as_text(m.contact)
        record = {"id": mid, "message_id": m.message_id, "subject": m.subject, "sender_name": m.sender_name,
                  "sender_email": m.sender_email, "date": m.date, "folder": m.folder, "message_class": m.message_class, "body": body,
                  "body_format": m.body_format, **({"body_html": body_html} if body_html else {}), **({"body_rtf": m.body_rtf} if m.body_rtf else {}),
                  "recipients": [{"kind": k, "name": n, "email": e} for k, n, e in m.recipients],
                  "attachments": files, "is_mine": int(m.sender_email in self.mine) if m.sender_email else 0, "source": self.file_name}
        links = _web_links(m)
        if links:
            record["web_links"] = links
        if m.problems:
            record["problems"] = m.problems
        if m.date_approximate:
            record["date_approximate"] = True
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

    def _saved(self, mid: str) -> dict:
        """What the archive has of an email, including one that is waiting to be saved with this group."""
        rec = next((r for r in [g[0] for g in self.group] + self.updated if r["id"] == mid), None)
        if rec:
            return {"files": {a["sha256"] for a in rec["attachments"]}, "names": {a["orig_name"].lower() for a in rec["attachments"]},
                    "links": {x["url"] for x in rec.get("web_links", [])}, "children": {x["id"] for x in rec.get("attached_emails", [])},
                    "people": [(x["name"], x["email"]) for x in rec["recipients"]], "body": rec["body"], "html": bool(rec.get("body_html")), "attached_only": bool(rec.get("attached_only"))}
        row = self.con.execute("SELECT body, length(body_html) AS html, attached_only FROM messages WHERE id=?", (mid,)).fetchone()
        files = self.con.execute("SELECT sha256, orig_name FROM attachments WHERE msg_id=?", (mid,)).fetchall()
        return {"files": {r[0] for r in files}, "names": {(r[1] or "").lower() for r in files},
                "links": {r[0] for r in self.con.execute("SELECT url FROM web_links WHERE msg_id=?", (mid,))},
                "children": {r[0] for r in self.con.execute("SELECT child_id FROM attached_emails WHERE parent_id=?", (mid,))},
                "people": [tuple(r) for r in self.con.execute("SELECT name, email FROM recipients WHERE msg_id=? ORDER BY rowid", (mid,))],
                "body": row["body"] or "", "html": bool(row["html"]), "attached_only": bool(row["attached_only"])}

    def gaps(self, m, mid: str, nested: bool = False) -> dict:
        """What this copy of an email has that the saved one lacks. Several emails can share one id (Outlook does this when an
        item is forwarded or edited), and an earlier copy may have been damaged. A picture with a name that is already there
        is the same picture in another quality, so it is not added."""
        have, out = self._saved(mid), {}
        out["files"] = [a for a in m.attachments if a.data and not a.embedded and not a.link and sha256_bytes(a.data) not in have["files"]
                        and not (a.name.lower() in have["names"] and (a.pasted or _IMAGE.search(a.name)))]
        out["links"] = [x for x in _web_links(m) if x["url"] not in have["links"]]
        inner = [(self.attached_id(a.message, mid, n), a.message) for n, a in enumerate(m.attachments) if a.embedded and a.message is not None]
        inner = [x for x in inner if x[0] not in have["children"]]
        if inner:
            seen = self._children(have["children"])
            out["attached"] = [x for x in inner if (x[1].subject, x[1].date) not in seen]
        if is_fuller(m.body, have["body"], m.body_html):
            out["text"] = (m.body, m.body_html, m.body_format)
        elif not have["html"] and m.body_html.strip() and _words(m.body) == _words(have["body"]):
            out["text"] = (have["body"], m.body_html, None)
        if len(have["people"]) == len(m.recipients) and any(was_misread(a or "", b) for old, new in zip(have["people"], m.recipients) for a, b in zip(old, new[1:])):
            out["recipients"] = m.recipients
        if have["attached_only"] and not nested:
            out["folder"] = m.folder
        return {k: v for k, v in out.items() if v or k == "folder"}

    def complete_existing(self, m, mid: str, nested: bool = False) -> bool:
        """An email that is already in the archive: add what the saved copy lacks, and note when an email known only as an
        attachment also exists on its own."""
        if mid in self.busy:  # an email that is attached to itself
            return False
        self.busy.add(mid)
        try:
            changed = self._complete_attached(m, mid)
            found = self.gaps(m, mid, nested)
            if found and mid in self.pages:  # saved a moment ago: finish that first, then look again
                self.commit()
                found = self.gaps(m, mid, nested)
            return bool(found) and self.amend(mid, m, **found) and set(found) != {"folder"} or changed
        finally:
            self.busy.discard(mid)

    def _complete_attached(self, m, mid: str) -> bool:
        """Complete the emails attached to m that are in the archive already."""
        changed = False
        for n, a in enumerate(m.attachments):
            if a.embedded and a.message is not None and a.message.contact is None:
                inner = self.attached_id(a.message, mid, n)
                if self.page_of(inner) is not None:
                    changed |= self.complete_existing(a.message, inner, nested=True)
        return changed

    def amend(self, mid: str, m=None, files=(), links=(), attached=(), text=None, folder=None, recipients=()) -> bool:
        """Add to an email that is already saved: its record, its page and (with commit) the index."""
        if mid in self.pages:
            self.commit()
        row = self.con.execute("SELECT rel_path FROM messages WHERE id=?", (mid,)).fetchone()
        try:
            record = json.loads(self.store.read(row["rel_path"]).decode("utf-8")) if row else None
        except FileNotFoundError:  # reported by Verify
            record = None
        if record is None:
            return False
        before = json.dumps(record, sort_keys=True)
        have = {a["sha256"] for a in record["attachments"]}
        record["attachments"] += self.save_files([a for a in files if sha256_bytes(a.data) not in have])
        if links:
            record["web_links"] = record.get("web_links", []) + list(links)
        if text:
            body, markup, fmt = (*text, None)[:3]
            if _words(body) != _words(record["body"]):
                self.new_text.add(mid)
            record["body"] = body
            if fmt:
                record["body_format"] = fmt
                record.pop("body_rtf", None)
            if markup.strip():
                record["body_html"] = self.clean_html(markup, m.attachments if m else files)
        if recipients:
            record["recipients"] = [{"kind": k, "name": n, "email": e} for k, n, e in recipients]
        if folder is not None:
            record.pop("attached_only", None)
            record["folder"] = folder
        if attached:
            parent = {"id": mid, "subject": record["subject"], "path": readable.readable_path(record)}
            record["attached_emails"], unreadable = self.save_attached(m, parent, record.get("attached_emails", []))
            record.pop("embedded_messages", None)
            if unreadable:
                record["embedded_messages"] = unreadable
        if m is not None and (links or text) and record.get("problems"):
            record.pop("problems")
            if m.problems:
                record["problems"] = m.problems
        if json.dumps(record, sort_keys=True) == before:
            self.new_text.discard(mid)
            return False
        self.store.write_message(record, self.writer.put)
        self.updated.append(record)
        self.pages[mid] = readable.readable_path(record)
        return True

    def save_contact(self, m) -> str:
        """Returns new, merged, same or blank."""
        files = self.save_files(m.attachments)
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
        if self.new_text and self.search_rows is None:  # finding one entry reads the whole search table, so all are read once
            self.search_rows = {r[1]: r[0] for r in self.con.execute("SELECT rowid, msg_id FROM msg_fts")}
        db.begin(self.con)
        for rec, jrel, trel in self.group:
            row = index_record(self.con, rec, jrel, self.source_id, trel)
            if self.search_rows is not None:
                self.search_rows[rec["id"]] = row
        for rec in self.updated:
            update_record(self.con, rec)
            if rec["id"] in self.new_text:
                self.search_rows[rec["id"]] = update_text(self.con, rec, self.search_rows.get(rec["id"]))
        unused = self.book.commit()
        db.wait(self.con.commit)
        for rel in unused:
            self.store.delete_if_there(rel)
        self.committed += len(self.group)
        self.group, self.updated, self.pages, self.new_text = [], [], {}, set()


def ingest_pst(con, store: Store, pst_path, my_addresses=(), progress=None, force=False, display_name=None,
               should_stop=None, skip_folders=()) -> dict:
    """Import one .pst file, one .msg file, or a folder of .msg files with its subfolders. A file whose content hash was already imported is refused unless force=True.
    Files are identified by content, so a renamed or copied PST is still recognised.
    progress(info) receives a dict: phase (hashing | counting | importing), plus counts for that phase.
    Files are saved in groups; a group enters the index only when all its files are on the store, so an import can be
    stopped (should_stop() returns True) or cut off at any point and continued by importing the same file again.
    skip_folders: names of Outlook folders to leave out, with everything inside them."""
    report = progress or (lambda info: None)
    p = Path(pst_path)
    loose = is_loose(p)
    size = source_size(p)
    report({"phase": "hashing", "bytes_done": 0, "bytes_total": size})
    digest = source_sha256(p, lambda done: report({"phase": "hashing", "bytes_done": done, "bytes_total": size}))
    prior = find_source(con, digest)
    if prior and not force:
        raise AlreadyIngested(prior)
    report({"phase": "counting"})
    try:
        expected = len(find_files(p)) if loose else count_messages(str(p))
    except Exception:  # a damaged folder tree: carry on without a total
        expected = 0
    n = {k: 0 for k in ("total", "added", "duplicates", "completed", "skipped", "feeds", "notices", "deleted", "contacts_new", "contacts_merged", "contacts_same", "contacts_blank")}
    now = dt.datetime.now().isoformat(timespec="seconds")
    db.begin(con)
    cur = con.execute("INSERT INTO sources(path, name, size, sha256, status, imported_at, total, added, duplicates, reader) "
                      "VALUES (?,?,?,?,?,?,0,0,0,?)", (str(p), display_name or p.name, size, digest, "running", now, READER))
    source_id = cur.lastrowid
    db.wait(con.commit)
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
        db.begin(con)
        con.execute("UPDATE sources SET status=?, total=?, added=?, duplicates=?, contacts=?, damaged=?, damaged_list=? WHERE id=?",
                    (status, n["total"], added, n["duplicates"], found, run.damaged, json.dumps(run.damaged_list, ensure_ascii=False), source_id))
        db.wait(con.commit)

    try:
        for m in read_msg(p, skip_folders) if loose else read_pst(str(p), skip_folders) if skip_folders else read_pst(str(p)):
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
            elif m.is_system_notice:
                n["notices"] += 1
            elif m.contact is not None and contacts.is_only_address(m):
                n["skipped"] += 1
            elif m.contact is not None:
                n["contacts_" + run.save_contact(m)] += 1
                if in_index(msg_id_for(m)):
                    run.outdated.add(msg_id_for(m))
            else:
                mid = run.id_of(m)
                if mid in run.deleted:
                    n["deleted"] += 1
                elif mid in run.pages or in_index(mid):
                    n["duplicates"] += 1
                    n["completed"] += run.complete_existing(m, mid)
                elif run.is_leftover(m, mid):
                    n["skipped"] += 1
                else:
                    if not m.date and m.made:
                        m.date, m.date_approximate = m.made, True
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


def _is_replaced(row, done) -> bool:
    """A failed, stopped or interrupted import of a file that has been imported completely since."""
    return row["status"] in ("failed", "stopped", "interrupted") and any(
        d["id"] > row["id"] and ((row["sha256"] and row["sha256"] == d["sha256"]) or (row["size"] and (row["name"], row["size"]) == (d["name"], d["size"])))
        for d in done)


def list_sources(con):
    rows = [dict(r) for r in con.execute(
        "SELECT id, name, path, size, sha256, status, imported_at, total, added, duplicates, contacts, damaged, COALESCE(reader,1) AS reader FROM sources ORDER BY id DESC")]
    done = [r for r in rows if r["status"] == "complete"]
    rows = [r for r in rows if not _is_replaced(r, done)]
    current = {r["sha256"] for r in done if r["reader"] >= FULL_CONTACTS}
    for r in rows:
        r["import_again"] = r["reader"] < FULL_CONTACTS and r["status"] == "complete" and r["sha256"] not in current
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
            d, size = source_sha256(p), source_size(p)
        except OSError as e:
            out.append({"name": p.name, "path": str(p), "error": str(e)}); continue
        prior = find_source(con, d)
        older = None if prior else con.execute("SELECT name FROM sources WHERE sha256=? AND status='complete' LIMIT 1", (d,)).fetchone()
        out.append({"name": p.name, "path": str(p), "size": size, "sha256": d,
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


def _web_links(m) -> list:
    return [{"name": a.name, "url": a.link} for a in m.attachments if a.link]


def index_extras(con, r: dict):
    """Category and links to online files."""
    kind = kind_of(r.get("message_class", ""))
    con.execute("DELETE FROM item_kinds WHERE msg_id=?", (r["id"],))
    if kind != "email":
        con.execute("INSERT INTO item_kinds(msg_id, kind) VALUES (?,?)", (r["id"], kind))
    con.execute("DELETE FROM web_links WHERE msg_id=?", (r["id"],))
    con.executemany("INSERT INTO web_links(msg_id, name, url, pos) VALUES (?,?,?,?)",
                    [(r["id"], x["name"], x["url"], i) for i, x in enumerate(r.get("web_links", []))])


def index_files(con, r: dict):
    con.execute("DELETE FROM attachments WHERE msg_id=?", (r["id"],))
    con.executemany("INSERT INTO attachments(msg_id,orig_name,rel_path,size,sha256) VALUES (?,?,?,?,?)",
                    [(r["id"], a["orig_name"], a["rel_path"], a["size"], a["sha256"]) for a in r["attachments"]])


def update_record(con, r: dict):
    """Everything of a completed email except its text."""
    con.execute("UPDATE messages SET folder=?, attached_only=?, has_attachments=?, body_html=? WHERE id=?",
                (r["folder"], int(bool(r.get("attached_only"))), _has_attachments(r), r.get("body_html", ""), r["id"]))
    before = [tuple(x) for x in con.execute("SELECT kind, name, email FROM recipients WHERE msg_id=? ORDER BY rowid", (r["id"],))]
    after = [(x["kind"], x["name"], x["email"]) for x in r["recipients"]]
    if before != after:
        con.execute("DELETE FROM recipients WHERE msg_id=?", (r["id"],))
        con.executemany("INSERT INTO recipients VALUES (?,?,?,?)", [(r["id"], *x) for x in after])
        for _, name, addr in after:
            if "@" in (addr or "") and addr not in {x[2] for x in before}:
                add_address(con, addr, name, r["date"])
    index_files(con, r)
    index_links(con, r)
    index_extras(con, r)


def update_text(con, r: dict, row) -> int:
    """New text of an email. row is its place in the search table; returns the new one."""
    old = con.execute("SELECT body FROM messages WHERE id=?", (r["id"],)).fetchone()[0] or ""
    con.execute("UPDATE messages SET body=? WHERE id=?", (r["body"], r["id"]))
    if row is not None:
        con.execute("DELETE FROM msg_fts WHERE rowid=? AND msg_id=?", (row, r["id"]))
    for addr in set(extract.find_emails(r["body"])) - set(extract.find_emails(old)):
        add_address(con, addr, "", r["date"])
    _add_postal(con, r)
    return con.execute("INSERT INTO msg_fts(msg_id,subject,sender,body) VALUES (?,?,?,?)",
                       (r["id"], r["subject"], f'{r["sender_name"]} {r["sender_email"]}', r["body"])).lastrowid


def _add_postal(con, r: dict):
    for p in extract.find_postal(r["body"]):
        s = f'{p["street"]}, {p["city"]}, {p["state"]} {p["zip"]}'
        con.execute("INSERT OR IGNORE INTO postal(address, msg_id) VALUES (?,?)", (s, r["id"]))


def index_record(con, r: dict, rel_path: str, source_id=None, readable_path: str = "") -> int:
    """Insert one stored message record into the index (used by ingest and rebuild). Returns its row in the search table."""
    # Removing an old search entry reads the whole search table, so it is only done when there is one to remove.
    known = con.execute("SELECT 1 FROM messages WHERE id=?", (r["id"],)).fetchone()
    con.execute("INSERT OR REPLACE INTO messages(id,message_id,subject,sender_name,sender_email,date,folder,body,"
                "has_attachments,is_mine,source_id,rel_path,readable_path,body_html,attached_only,date_approximate) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["message_id"], r["subject"], r["sender_name"], r["sender_email"], r["date"], r["folder"],
                 r["body"], _has_attachments(r), r.get("is_mine", 0), source_id, rel_path, readable_path, r.get("body_html", ""),
                 int(bool(r.get("attached_only"))), int(bool(r.get("date_approximate")))))
    index_links(con, r)
    index_extras(con, r)
    if known:
        con.execute("DELETE FROM msg_fts WHERE msg_id=?", (r["id"],))
    row = con.execute("INSERT INTO msg_fts(msg_id,subject,sender,body) VALUES (?,?,?,?)",
                      (r["id"], r["subject"], f'{r["sender_name"]} {r["sender_email"]}', r["body"])).lastrowid
    con.execute("DELETE FROM recipients WHERE msg_id=?", (r["id"],))
    for x in r["recipients"]:
        con.execute("INSERT INTO recipients VALUES (?,?,?,?)", (r["id"], x["kind"], x["name"], x["email"]))
    index_files(con, r)
    # address collection (no duplicates: email is the primary key)
    people = [(r["sender_name"], r["sender_email"])] + [(x["name"], x["email"]) for x in r["recipients"]]
    for name, addr in people:
        if addr and "@" in addr:
            add_address(con, addr, name, r["date"])
    for addr in extract.find_emails(r["body"]):
        add_address(con, addr, "", r["date"])
    _add_postal(con, r)
    return row


def add_address(con, email, name, date):
    email = email.lower().strip()
    row = con.execute("SELECT name FROM addresses WHERE email=?", (email,)).fetchone()
    if row is None:
        con.execute("INSERT INTO addresses(email,name,first_seen,count) VALUES (?,?,?,1)", (email, name or "", date))
    else:
        con.execute("UPDATE addresses SET count=count+1, name=CASE WHEN name='' THEN ? ELSE name END WHERE email=?",
                    (name or "", email))

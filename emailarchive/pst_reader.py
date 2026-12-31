"""Read messages from .pst files using libpff (pypff). Read-only."""
import email.utils
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from email.parser import BytesHeaderParser
from email.policy import default as default_policy
from typing import Iterator, List, Optional

import pypff

from . import ole, signed
from .filetypes import with_extension
from .htmltext import html_to_text
from .outlook_contacts import is_contact, read_contact
from .rtf import is_rtf, rtf_to_text


@dataclass
class RawAttachment:
    name: str
    data: bytes
    content_id: str = ""  # for inline images referenced as cid: in the HTML body
    embedded: bool = False  # an attached email or other Outlook item, not a file
    message: Optional["RawMessage"] = None  # that item, when it could be read
    pasted: bool = False  # an object from a loose .msg file, put together again: not byte for byte what a .pst file has
    link: str = ""  # address of a file that was kept online (OneDrive, SharePoint): only the link was in the email


@dataclass
class RawMessage:
    folder: str
    subject: str
    sender_name: str
    sender_email: str
    date: str  # ISO-8601
    message_id: str
    recipients: List[tuple] = field(default_factory=list)  # (kind, name, email)
    body: str = ""
    body_format: str = "plain"  # plain | html | rtf
    body_html: str = ""  # original HTML body (sanitised before it is stored)
    body_rtf: str = ""  # original RTF, kept only when the text came from it
    attachments: List[RawAttachment] = field(default_factory=list)
    message_class: str = ""  # Outlook item type, such as IPM.Note or IPM.Appointment
    contact: Optional[dict] = None  # details of a contact or contact group (see outlook_contacts)
    problems: List[str] = field(default_factory=list)  # parts of a damaged item that could not be read
    loose: bool = False  # read from a .msg file
    date_approximate: bool = False  # the email has no date of its own; this is when its file was made
    place: str = ""  # position in the file, set only when nothing else tells this item apart
    made: str = ""  # when an item without a date was created

    @property
    def is_rss(self) -> bool:
        return (self.message_class.upper() + ".").startswith("IPM.POST.RSS.")

    @property
    def is_sync_log(self) -> bool:
        """A log that Outlook wrote itself. It was never sent, so it has no message id and no sender address."""
        own = self.subject.startswith("Synchronization Log:") or \
            self.subject.strip() == "Modification Resolution" and "sync issues" in self.folder.lower().split("/")
        return own and not self.message_id and not self.sender_email

    @property
    def is_system_notice(self) -> bool:
        """A notice that an email could not be delivered or that the mailbox is full, saved as a loose file."""
        cls = self.message_class.upper()
        return self.loose and (cls.startswith("REPORT.") and cls.endswith(".NDR") or cls == "IPM.NOTE.STORAGEQUOTAWARNING")

    @property
    def is_left_out(self) -> bool:
        """Outlook's own free/busy data and logs, or a calendar entry or task with nothing attached. Meeting invitations (IPM.Schedule.*) and task requests
        (IPM.TaskRequest*) are emails, so they are kept."""
        return (self.message_class.upper() + ".").startswith(("IPM.MICROSOFT.SCHEDULEDATA.", "IPM.NOTE.EXCHANGE.ACTIVESYNC.MAILBOXLOG.")) or self.is_sync_log or \
            is_calendar_or_task(self.message_class) and not self.attachments


def _u16(b) -> str:
    return b.decode("utf-16-le", "replace").rstrip("\x00") if b else ""


def _text(b) -> str:
    if not b:
        return ""
    for enc in ("utf-8", "cp1252"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def _entry_text(e) -> str:
    """Text of a property. Outlook files from before 2003 hold plain text (type 0x1E), later ones UTF-16."""
    return _text(e.data).rstrip("\x00") if e.value_type == 0x1E else _u16(e.data)


def was_misread(saved: str, real: str) -> bool:
    """Versions before 1.4.2 read the plain text of old files as UTF-16, which turns "Ann" into other characters and can lose the last one."""
    if not saved or saved == real:
        return False
    back = saved.rstrip("\ufffd\x00").encode("utf-16-le", "surrogatepass").decode("cp1252", "replace").rstrip("\x00")
    return bool(back) and real.startswith(back) and len(real) - len(back) <= 1


def _recipients(m) -> list:
    out = []
    rec = m.recipients
    if rec is None:
        return out
    kinds = {1: "to", 2: "cc", 3: "bcc"}
    for i in range(rec.number_of_record_sets):
        name = addr = ""
        kind = "to"
        for e in rec.get_record_set(i).entries:
            if e.entry_type == 0x3001:
                name = _entry_text(e)
            elif e.entry_type == 0x39FE:
                addr = _entry_text(e)
            elif e.entry_type == 0x3003 and not addr:
                v = _entry_text(e)
                if "@" in v:
                    addr = v
            elif e.entry_type == 0x0C15 and e.data:
                kind = kinds.get(int.from_bytes(e.data[:4], "little"), "to")
        out.append((kind, name, addr.strip().lower()))
    return out


def is_calendar_or_task(message_class: str) -> bool:
    return (message_class.upper() + ".").startswith(("IPM.APPOINTMENT.", "IPM.TASK."))


def _message_class(m) -> str:
    for i in range(m.number_of_record_sets):
        for e in m.get_record_set(i).entries:
            if e.entry_type == 0x001A and e.data:
                return _u16(e.data) if b"\x00" in e.data else _text(e.data)
    return ""


def _own_message_id(m) -> str:
    for i in range(m.number_of_record_sets):
        for e in m.get_record_set(i).entries:
            if e.entry_type == 0x1035 and e.data:
                return (_u16(e.data) if b"\x00" in e.data else _text(e.data)).strip()
    return ""


def _sender_address(m) -> str:
    found = {}
    for i in range(m.number_of_record_sets):
        for e in m.get_record_set(i).entries:
            if e.entry_type in (0x5D01, 0x5D02, 0x0C1F, 0x0065) and e.data:
                found.setdefault(e.entry_type, _u16(e.data) if b"\x00" in e.data else _text(e.data))
    return next((found[k].strip() for k in (0x5D01, 0x5D02, 0x0C1F, 0x0065) if "@" in found.get(k, "")), "")


def _is_recurrence_change(entries: dict) -> bool:
    """Outlook keeps each changed date of a recurring meeting as an embedded item. It is not an attachment:
    newer files mark it hidden or as an exception, older ones just leave it without any name."""
    def number(key):
        return int.from_bytes((entries.get(key) or b"")[:4], "little")
    if number(0x3705) != 5:
        return False
    if (entries.get(0x7FFE) or b"\0")[0] or number(0x7FFD) & 2:
        return True
    names = [_u16(entries.get(k)) if b"\x00" in (entries.get(k) or b"") else _text(entries.get(k)) for k in (0x3707, 0x3704, 0x3001)]
    return not any(n.strip() and n.strip().lower() != "untitled" for n in names)


MAX_DEPTH = 20  # emails attached to emails attached to emails...


def _attachments(m, calendar: bool = False, folder: str = "", depth: int = 0, problems: list = None) -> list:
    out = []
    problems = problems if problems is not None else []
    for i in range(m.number_of_attachments):
        try:
            a = m.get_attachment(i)
            entries = {}
            if a.number_of_record_sets:
                for e in a.get_record_set(0).entries:
                    if e.entry_type in (0x3705, 0x3707, 0x3704, 0x3001, 0x3712, 0x7FFE, 0x7FFD, 0x370D):
                        entries.setdefault(e.entry_type, e.data)
        except Exception as exc:
            problems.append(f"attachment {i + 1}: {exc}")
            continue
        if calendar and _is_recurrence_change(entries):
            continue
        method = int.from_bytes((entries.get(0x3705) or b"")[:4], "little")
        try:
            name = a.long_filename or ""
        except Exception:
            name = ""
        name = name or _u16(entries.get(0x3707)) or _u16(entries.get(0x3704))
        cid = entries.get(0x3712) or b""
        cid = _u16(cid) if len(cid) % 2 == 0 and b"\x00" in cid else _text(cid)
        if method == 5:  # another Outlook item: an email, contact, appointment...
            inner = None
            try:
                item = a.get_item() if hasattr(a, "get_item") and depth < MAX_DEPTH else None
                if item is not None:
                    inner = _convert(item, folder, depth + 1)
            except Exception as exc:
                problems.append(f"attached email {i + 1}: {exc}")
            title = _u16(entries.get(0x3001)) if b"\x00" in (entries.get(0x3001) or b"") else _text(entries.get(0x3001))
            out.append(RawAttachment(name or (inner and inner.subject) or title or f"attachment_{i + 1}", b"", embedded=True, message=inner))
            continue
        name = name or f"attachment_{i + 1}"
        link = entries.get(0x370D) or b""
        link = (_u16(link) if b"\x00" in link else _text(link)).strip()
        if method == 7 and link:
            out.append(RawAttachment(name, b"", link=link))
            continue
        try:
            size = a.size or 0
            data = (a.read_buffer(size) if size else b"") or b""
        except Exception as exc:
            problems.append(f"attachment {name}: {exc}")
            continue
        out.append(RawAttachment(with_extension(name, data), data, content_id=cid.strip(), pasted=method == 6 and getattr(m, "loose", False)))
        inside = ole.extract(name, data) if out[-1].data[:8] == ole.SIGNATURE and (method == 6 or out[-1].name == name) else None
        if inside:  # a pasted picture or document: the original stays, next to a file that opens normally
            out.append(RawAttachment(*inside))
    return out


def _voice_note(m, subject: str) -> list:
    """The sound of an Outlook voice note is a property of the item, not an attachment."""
    for i in range(m.number_of_record_sets):
        for e in m.get_record_set(i).entries:
            data = e.data or b""
            start = data.find(b"RIFF", 0, 64)
            if start >= 0 and data[start + 8:start + 12] == b"WAVE":
                return [RawAttachment((subject.strip() or "Voice note") + ".wav", data[start:])]
    return []


def _is_cut_off(body: str, full: str) -> bool:
    """True when body is only the start of full: Outlook shows the first 255 characters of some signed emails. The two are
    written differently (links, dashes, lines), so their words are compared."""
    a, b = (re.findall(r"[^\W_]+", x.lower()) for x in (body, full))
    a = a[:-1]  # the last word can be cut off as well
    return len(body) <= 256 and len(b) > len(a) + 1 and sum((Counter(a) & Counter(b)).values()) >= 0.9 * len(a) > 0


def _convert(m, folder: str, depth: int = 0) -> RawMessage:
    """Read one item. A damaged part is noted in problems, and the rest of the item is still kept."""
    loose = getattr(m, "loose", False)  # a .msg file
    problems = []

    def get(what, fn, default=None):
        try:
            return fn()
        except Exception as exc:
            problems.append(f"{what}: {exc}")
            return default

    headers = {}
    raw_h = get("headers", lambda: m.transport_headers)
    if raw_h:
        try:
            headers = BytesHeaderParser(policy=default_policy).parsebytes(
                raw_h if isinstance(raw_h, bytes) else raw_h.encode("utf-8", "replace"))
        except Exception:
            headers = {}

    def hdr(k):
        try:
            return str(headers.get(k, "") or "")
        except Exception:
            return ""

    s_name, s_email = email.utils.parseaddr(hdr("From"))
    s_name = s_name or (get("sender", lambda: m.sender_name) or "")
    dt = get("date", lambda: m.delivery_time) or get("date", lambda: m.client_submit_time)
    date = dt.isoformat() if dt else ""
    made = None if dt or loose else get("date", lambda: m.creation_time)
    body, fmt, rtf_src = _text(get("text", lambda: m.plain_text_body)), "plain", ""
    raw_html = get("formatted text", lambda: m.html_body)
    if not body.strip():
        body, fmt = html_to_text(_text(raw_html)), "html"
    if not body.strip():
        raw_rtf = get("rich text", lambda: m.rtf_body)
        if is_rtf(raw_rtf):
            try:
                body, fmt = rtf_to_text(raw_rtf), "rtf"
                rtf_src = raw_rtf.decode("latin-1")  # lossless round trip of the original bytes
            except ValueError:
                body, fmt, rtf_src = "", "plain", ""
    recs = get("recipients", lambda: _recipients(m), [])
    cls = get("item type", lambda: _message_class(m), "")
    subject = get("subject", lambda: m.subject) or ""
    if not s_email and (depth or problems or loose):  # an attached email has no internet headers; its sender is a property
        s_email = get("sender", lambda: _sender_address(m), "")
    message_id = hdr("Message-ID").strip()
    if not message_id and (depth or loose):
        message_id = get("message id", lambda: _own_message_id(m), "")
    if not recs and headers:
        for kind in ("to", "cc"):
            for n, a in email.utils.getaddresses([hdr(kind)]):
                recs.append((kind, n, a.lower()))
    contact = get("contact details", lambda: read_contact(m, cls, body)) if is_contact(cls) else None
    atts = get("attachments", lambda: _attachments(m, cls.upper().startswith("IPM.APPOINTMENT"), folder, depth, problems), [])
    if cls.upper().startswith("IPM.VOICE") and not any(a.data for a in atts):
        atts += get("voice note", lambda: _voice_note(m, subject), [])
    html_text = _text(raw_html)
    for a in [a for a in atts if signed.is_signed_file(a.name)]:
        content = signed.read(a.data)
        if content is None:
            continue
        full, kind = (content.text, "plain") if content.text.strip() else (html_to_text(content.html), "html")
        if not body.strip() or _is_cut_off(body, full):
            body, fmt = full, kind
            html_text = html_text or content.html
        atts += [RawAttachment(with_extension(n, d), d, content_id=c) for n, d, c in content.files if not any(d == x.data for x in atts)]
    return RawMessage(folder=folder, subject=subject, sender_name=s_name,
                      sender_email=s_email.lower(), date=date,
                      message_id=message_id, recipients=recs,
                      body=body, body_format=fmt, body_html=html_text, body_rtf=rtf_src, message_class=cls,
                      attachments=atts, contact=contact, problems=problems, loose=loose, made=made.isoformat() if made else "")


def count_messages(path: str) -> int:
    """Number of messages in the file (a quick folder walk), used to show real progress."""
    f = pypff.file()
    f.open(str(path))
    try:
        def n(fo):
            return fo.number_of_sub_messages + sum(n(fo.get_sub_folder(j)) for j in range(fo.number_of_sub_folders))
        return n(f.get_root_folder())
    finally:
        f.close()


def folder_is_left_out(folder: str, names) -> bool:
    """True when any part of the folder path is one of the names, such as RSS Feeds and everything inside it."""
    wanted = {n.strip().lower() for n in names if n.strip()}
    return any(part.strip().lower() in wanted for part in folder.split("/"))


def is_shared(folder: str) -> bool:
    """A folder next to the mailbox itself, where Outlook keeps other people's calendars and team sites in an .ost file."""
    return [x.lower() for x in folder.split("/")[2:3]] == ["shared data"]


def read_pst(path: str, skip_folders=()) -> Iterator[RawMessage]:
    """Every item of the file. Items in skip_folders are counted but not opened: only folder and type are set."""
    offline = str(path).lower().endswith(".ost")
    f = pypff.file()
    f.open(str(path))
    try:
        def walk(fo, prefix):
            name = prefix + "/" + (fo.name or "") if prefix or fo.name else ""
            left_out = folder_is_left_out(name, skip_folders) or offline and is_shared(name)
            for i in range(fo.number_of_sub_messages):
                if left_out:
                    yield RawMessage(name, "", "", "", "", "", message_class="LEFT.OUT")
                    continue
                try:
                    item = _convert(fo.get_sub_message(i), name)
                    if item.problems and not (item.message_id or item.date or item.subject or item.body):
                        item.place = f"{name}#{i}"
                    yield item
                except Exception as exc:  # keep going on a damaged message
                    yield RawMessage(name, f"[unreadable message: {exc}]", "", "", "", "", problems=[str(exc)], place=f"{name}#{i}")
            for j in range(fo.number_of_sub_folders):
                try:
                    sub = fo.get_sub_folder(j)
                except Exception as exc:
                    yield RawMessage(name, f"[unreadable folder: {exc}]", "", "", "", "", problems=[f"folder: {exc}"], place=f"{name}/#{j}")
                    continue
                yield from walk(sub, name)
        yield from walk(f.get_root_folder(), "")
    finally:
        f.close()

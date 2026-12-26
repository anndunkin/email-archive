"""Read messages from .pst files using libpff (pypff). Read-only."""
import email.utils
import html
import re
from dataclasses import dataclass, field
from email.parser import BytesHeaderParser
from email.policy import default as default_policy
from typing import Iterator, List, Optional

import pypff

from .filetypes import with_extension
from .htmltext import html_to_text
from .rtf import is_rtf, rtf_to_text


@dataclass
class RawAttachment:
    name: str
    data: bytes
    content_id: str = ""  # for inline images referenced as cid: in the HTML body
    embedded: bool = False  # an attached message; libpff cannot hand it over as a file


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

    @property
    def is_left_out(self) -> bool:
        """A calendar entry or task with nothing attached. Meeting invitations (IPM.Schedule.*) and task requests
        (IPM.TaskRequest*) are emails, so they are kept."""
        return is_calendar_or_task(self.message_class) and not self.attachments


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
                name = _u16(e.data)
            elif e.entry_type == 0x39FE:
                addr = _u16(e.data)
            elif e.entry_type == 0x3003 and not addr:
                v = _u16(e.data)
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


def _attachments(m, calendar: bool = False) -> list:
    out = []
    for i in range(m.number_of_attachments):
        a = m.get_attachment(i)
        if calendar and a.number_of_record_sets and _is_recurrence_change(
                {e.entry_type: e.data for e in a.get_record_set(0).entries}):
            continue
        name = a.long_filename or ""
        if not name and a.number_of_record_sets:
            for e in a.get_record_set(0).entries:
                if e.entry_type in (0x3707, 0x3704):
                    name = _u16(e.data)
                    break
        method, cid = 0, ""
        if a.number_of_record_sets:
            for e in a.get_record_set(0).entries:
                if e.entry_type == 0x3705 and e.data:
                    method = int.from_bytes(e.data[:4], "little")
                elif e.entry_type == 0x3712 and e.data:
                    cid = _u16(e.data) if len(e.data) % 2 == 0 and b"\x00" in e.data else _text(e.data)
        name = name or f"attachment_{i + 1}"
        if method == 5:  # embedded message
            out.append(RawAttachment(name, b"", embedded=True))
            continue
        size = a.size or 0
        data = a.read_buffer(size) if size else b""
        out.append(RawAttachment(with_extension(name, data or b""), data or b"", content_id=cid.strip()))
    return out


def _convert(m, folder: str) -> RawMessage:
    headers = {}
    raw_h = m.transport_headers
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
    s_name = s_name or (m.sender_name or "")
    dt = m.delivery_time or m.client_submit_time
    date = dt.isoformat() if dt else ""
    body, fmt, rtf_src = _text(m.plain_text_body), "plain", ""
    if not body.strip():
        body, fmt = html_to_text(_text(m.html_body)), "html"
    if not body.strip():
        raw_rtf = m.rtf_body
        if is_rtf(raw_rtf):
            try:
                body, fmt = rtf_to_text(raw_rtf), "rtf"
                rtf_src = raw_rtf.decode("latin-1")  # lossless round trip of the original bytes
            except ValueError:
                body, fmt, rtf_src = "", "plain", ""
    html_src = _text(m.html_body)
    recs = _recipients(m)
    cls = _message_class(m)
    if not recs and headers:
        for kind in ("to", "cc"):
            for n, a in email.utils.getaddresses([hdr(kind)]):
                recs.append((kind, n, a.lower()))
    return RawMessage(folder=folder, subject=m.subject or "", sender_name=s_name,
                      sender_email=s_email.lower(), date=date,
                      message_id=hdr("Message-ID").strip(), recipients=recs,
                      body=body, body_format=fmt, body_html=html_src, body_rtf=rtf_src, message_class=cls,
                      attachments=_attachments(m, cls.upper().startswith("IPM.APPOINTMENT")))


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


def read_pst(path: str) -> Iterator[RawMessage]:
    f = pypff.file()
    f.open(str(path))
    try:
        def walk(fo, prefix):
            name = prefix + "/" + (fo.name or "") if prefix or fo.name else ""
            for i in range(fo.number_of_sub_messages):
                try:
                    yield _convert(fo.get_sub_message(i), name)
                except Exception as exc:  # keep going on a damaged message
                    yield RawMessage(name, f"[unreadable message: {exc}]", "", "", "", "")
            for j in range(fo.number_of_sub_folders):
                yield from walk(fo.get_sub_folder(j), name)
        yield from walk(f.get_root_folder(), "")
    finally:
        f.close()

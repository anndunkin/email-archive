"""Read emails that were saved as loose .msg files. Read-only.

A .msg file is a compound file with one Outlook item in it. Item shows it the way pypff shows an item of a .pst file, so
both kinds go through the same conversion (pst_reader._convert)."""
import datetime as dt
import email.utils
import os
import re
import struct
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Iterator

from . import ole
from .rtf import rtf_to_html

PROPERTIES = "__properties_version1.0"
_STREAM = re.compile(r"__substg1\.0_([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})$")
_FIXED = {0x0002: 2, 0x0003: 4, 0x0004: 4, 0x000A: 4, 0x000B: 1, 0x0005: 8, 0x0006: 8, 0x0007: 8, 0x0014: 8, 0x0040: 8}
_LZ_START = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript \\fdecor MS Sans SerifSymbol"
             b"ArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")
MAX_RTF = 200_000_000


def decompress_rtf(data: bytes) -> bytes:
    """The rich text of an email, which Outlook keeps compressed."""
    if len(data) < 16:
        return b""
    packed, size, kind = struct.unpack_from("<III", data)
    if kind == 0x414C454D:  # stored as it is
        return data[16:16 + size]
    if kind != 0x75465A4C or size > MAX_RTF:
        return b""
    window, at = bytearray(4096), len(_LZ_START)
    window[:at] = _LZ_START
    out, pos, end = bytearray(), 16, min(len(data), packed + 4)
    while pos < end and len(out) < size:
        flags = data[pos]
        pos += 1
        for bit in range(8):
            if pos >= end:
                break
            if not flags >> bit & 1:
                chunk = data[pos:pos + 1]
                pos += 1
            else:
                if pos + 2 > end:
                    return bytes(out[:size])
                ref = data[pos] << 8 | data[pos + 1]
                pos += 2
                start, length = ref >> 4, (ref & 15) + 2
                if start == at:
                    return bytes(out[:size])
                for i in range(length):
                    b = window[(start + i) & 4095]
                    window[at] = b
                    at = (at + 1) & 4095
                    out.append(b)
                continue
            window[at] = chunk[0]
            at = (at + 1) & 4095
            out += chunk
    return bytes(out[:size])


def _codec(number: int) -> str:
    name = {65001: "utf-8", 20127: "cp1252", 28591: "cp1252", 1200: "utf-16-le", 50220: "iso2022_jp", 50221: "iso2022_jp", 50222: "iso2022_jp",
            51932: "euc_jp", 51949: "euc_kr", 20866: "koi8_r", 21866: "koi8_u"}.get(number)
    if not name:
        name = f"iso8859_{number - 28590}" if 28592 <= number <= 28605 else f"cp{number}" if number else "cp1252"
    try:
        b"".decode(name)
        "x".encode(name)
    except LookupError:
        return "cp1252"
    return name


class Entry:
    def __init__(self, entry_type: int, value_type: int, data: bytes):
        self.entry_type, self.value_type, self.data = entry_type, value_type, data


class RecordSet:
    """The properties of an item, a recipient or an attachment. Text is given as UTF-16, as in a .pst file."""

    def __init__(self, storage, header: int, codec: str = ""):
        self.fixed, self.streams = {}, {}
        raw = storage.get(PROPERTIES, b"")
        raw = raw if isinstance(raw, bytes) else b""
        for pos in range(header, len(raw) - 15, 16):
            kind, number = struct.unpack_from("<HH", raw, pos)
            if kind in _FIXED:
                self.fixed[number] = (kind, raw[pos + 8:pos + 8 + _FIXED[kind]])
        for name, value in storage.items():
            m = _STREAM.match(name)
            if m:
                self.streams[int(m[1], 16)] = (int(m[2], 16), value)
        # the code page of the item (0x3FFD), or the one of the internet message
        self.codec = codec or _codec(self.number(0x3FFD) or self.number(0x3FDE))
        self.entries = [Entry(k, t, d) for k, (t, d) in self.fixed.items()]
        for k, (t, d) in self.streams.items():
            if isinstance(d, bytes):
                text = t in (0x1E, 0x1F)
                self.entries.append(Entry(k, 0x1F if text else t, self.text(k).encode("utf-16-le", "surrogatepass") if text else d))

    def number(self, key: int) -> int:
        return int.from_bytes(self.fixed.get(key, (0, b""))[1], "little")

    def raw(self, key: int) -> bytes:
        value = self.streams.get(key, (0, b""))[1]
        return value if isinstance(value, bytes) else b""

    def text(self, key: int) -> str:
        kind, value = self.streams.get(key, (0, b""))
        if not isinstance(value, bytes):
            return ""
        if kind == 0x1F:
            return value.decode("utf-16-le", "replace").rstrip("\0")
        return value.decode(self.codec, "replace").rstrip("\0")

    def time(self, key: int):
        value = int.from_bytes(self.fixed.get(key, (0, b""))[1], "little")
        try:
            return dt.datetime(1601, 1, 1) + dt.timedelta(microseconds=value // 10) if value else None
        except OverflowError:
            return None


class _Sets:
    """Several sets of properties: the recipients, or the only set of an item."""

    def __init__(self, sets):
        self.sets = sets

    @property
    def number_of_record_sets(self):
        return len(self.sets)

    def get_record_set(self, i):
        return self.sets[i]


class Attachment(_Sets):
    def __init__(self, storage, codec):
        super().__init__([RecordSet(storage, 8, codec)])
        self.props, self.storage = self.sets[0], storage
        self.data = self.props.raw(0x3701)
        self.inner = self.props.streams.get(0x3701, (0, b""))[1]
        if isinstance(self.inner, ole.Storage) and PROPERTIES not in self.inner:
            self.data = ole.write_tree(self.inner)  # an object that was pasted into the email

    @property
    def long_filename(self):
        return self.props.text(0x3707) or self.props.text(0x3704)

    @property
    def size(self):
        return len(self.data)

    def read_buffer(self, size):
        return self.data[:size]

    def get_item(self):
        return Item(self.inner, 24) if isinstance(self.inner, ole.Storage) and PROPERTIES in self.inner else None


def _numbered(storage, prefix: str) -> list:
    return [storage[k] for k in sorted(k for k in storage if k.lower().startswith(prefix)) if isinstance(storage[k], ole.Storage)]


class Item(_Sets):
    loose = True  # there may be no internet headers: the sender and the message id are then properties

    def __init__(self, storage, header: int = 32):
        super().__init__([RecordSet(storage, header)])
        self.props = p = self.sets[0]
        self.recipients = _Sets([RecordSet(s, 8, p.codec) for s in _numbered(storage, "__recip_version1.0_#")])
        self.files = _numbered(storage, "__attach_version1.0_#")
        self.subject = p.text(0x0037) or p.text(0x003D) + p.text(0x0E1D)
        self.sender_name = p.text(0x0C1A) or p.text(0x0042)
        self.transport_headers = p.text(0x007D)
        self.delivery_time, self.client_submit_time = p.time(0x0E06), p.time(0x0039)
        self._rtf = None

    @property
    def number_of_attachments(self):
        return len(self.files)

    def get_attachment(self, i):
        return Attachment(self.files[i], self.props.codec)

    @property
    def plain_text_body(self):
        return self.props.text(0x1000).encode("utf-8", "replace")

    @property
    def rtf_body(self):
        if self._rtf is None:
            self._rtf = decompress_rtf(self.props.raw(0x1009))
        return self._rtf

    @property
    def html_body(self):
        kind = self.props.streams.get(0x1013, (0, b""))[0]
        if kind in (0x1E, 0x1F):
            return self.props.text(0x1013).encode("utf-8", "replace")
        raw = self.props.raw(0x1013)
        if raw:
            return raw.decode(_codec(self.props.number(0x3FDE)), "replace").encode("utf-8", "replace")
        return rtf_to_html(self.rtf_body).encode("utf-8", "replace")


def header_date(headers: str):
    """When the email was sent, as UTC, from its internet headers."""
    try:
        value = BytesHeaderParser().parsebytes((headers or "").encode("utf-8", "replace")).get("Date")
        found = email.utils.parsedate_to_datetime(str(value)) if value else None
        return found.astimezone(dt.timezone.utc).replace(tzinfo=None) if found and found.tzinfo else found
    except (TypeError, ValueError, OverflowError):
        return None


def long_path(path) -> str:
    """Windows opens paths of more than 260 characters only in this form. Saved emails often have such long names."""
    p = os.path.abspath(str(path))
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def find_files(path) -> list:
    """(name with its folders, full path) of the .msg files: one file, or every one in a folder and its subfolders."""
    root = long_path(path)
    if os.path.isfile(root):
        return [(os.path.basename(root), root)]
    out = []

    def failed(exc):
        raise exc  # an unreadable folder must not look like an empty one
    for folder, folders, names in os.walk(root, onerror=failed):
        folders.sort(key=str.lower)
        for n in sorted(names, key=str.lower):
            if n.lower().endswith(".msg"):
                full = os.path.join(folder, n)
                out.append((os.path.relpath(full, root).replace("\\", "/"), full))
    return out


def read_msg(path, skip_folders=()) -> Iterator:
    """Every email of a .msg file or a folder of them, with the names of the folders."""
    from .pst_reader import RawMessage, _convert, folder_is_left_out
    top = Path(path).name if os.path.isdir(long_path(path)) else ""
    for name, full in find_files(path):
        folder = "/" + "/".join(x for x in (top, *name.split("/")[:-1]) if x)
        if folder_is_left_out(folder, skip_folders):
            yield RawMessage(folder, "", "", "", "", "", message_class="LEFT.OUT")
            continue
        try:
            with open(full, "rb") as f:
                item = Item(ole.read_tree(f.read()))
            m = _convert(item, folder)
            if not m.date:
                sent = header_date(item.transport_headers)
                if sent:
                    m.date = sent.isoformat()
                else:
                    m.date = dt.datetime.fromtimestamp(os.path.getmtime(full), dt.timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()
                    m.date_approximate = True
            if m.problems and not (m.message_id or m.subject or m.body):
                m.place = name
        except Exception as exc:  # keep going on a damaged file
            m = RawMessage(folder, f"[unreadable message: {name.rsplit('/', 1)[-1]}: {exc}]", "", "", "", "", problems=[str(exc)], place=name, loose=True)
        yield m

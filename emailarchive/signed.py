"""Read the text and files of a digitally signed email. Outlook keeps such an email as one attachment, smime.p7m.
The signature is not checked. An encrypted email cannot be read without its key and is left alone."""
import base64
import binascii
import re
from dataclasses import dataclass, field
from email import message_from_bytes
from email.policy import default as default_policy

SIGNED_DATA = b"\x2a\x86\x48\x86\xf7\x0d\x01\x07\x02"
MAX_LAYERS = 5
MAX_DEPTH = 50


@dataclass
class Content:
    text: str = ""
    html: str = ""
    files: list = field(default_factory=list)  # (name, data, content id)


def _header(data, pos):
    """(tag, start, end) of the ASN.1 value at pos; end is None when its length is not given."""
    tag, pos = data[pos], pos + 1
    n, pos = data[pos], pos + 1
    if n == 0x80:
        return tag, pos, None
    if n & 0x80:
        count = n & 0x7F
        if count > 6:
            raise ValueError("length")
        n, pos = int.from_bytes(data[pos:pos + count], "big"), pos + count
    return tag, pos, pos + n


def _end(data, pos, depth=0):
    """Position after the value at pos."""
    if depth > MAX_DEPTH:
        raise ValueError("too deep")
    _, start, end = _header(data, pos)
    if end is not None:
        if end > len(data):
            raise ValueError("cut off")
        return end
    while data[start:start + 2] != b"\0\0":
        start = _end(data, start, depth + 1)
    return start + 2


def _children(data, pos):
    _, start, end = _header(data, pos)
    while (start < end) if end is not None else data[start:start + 2] != b"\0\0":
        yield start
        start = _end(data, start)


def _octets(data, pos, depth=0) -> bytes:
    """An octet string, which may be sent in pieces."""
    if depth > MAX_DEPTH:
        raise ValueError("too deep")
    tag, start, end = _header(data, pos)
    if tag == 0x04 and end is not None:
        return data[start:end]
    if tag == 0x24:
        return b"".join(_octets(data, p, depth + 1) for p in _children(data, pos))
    raise ValueError("not an octet string")


def _unwrap(data: bytes) -> bytes:
    """The email inside a signed block, or b"" when there is none (encrypted, damaged, or something else)."""
    try:
        kind, content = list(_children(data, 0))[:2]
        _, a, b = _header(data, kind)
        if data[a:b] != SIGNED_DATA:
            return b""
        signed = next(_children(data, content))
        inner = list(_children(data, signed))[2]  # version, algorithms, content
        wrapped = list(_children(data, inner))
        return _octets(data, next(_children(data, wrapped[1]))) if len(wrapped) > 1 else b""
    except (ValueError, IndexError, StopIteration):
        return b""


def _collect(part, out: Content, depth=0):
    if depth > MAX_DEPTH:
        return
    kind = part.get_content_type()
    name = part.get_filename() or ""
    if kind == "message/rfc822":  # an attached email, saved as a file that Outlook opens
        inner = part.get_payload()
        inner = inner[0] if isinstance(inner, list) and inner else None
        if inner is not None:
            subject = re.sub(r"\s+", " ", str(inner.get("Subject", "") or "")).strip()
            out.files.append((name or (subject or "attached email") + ".eml", inner.as_bytes(), ""))
        return
    if part.is_multipart():
        for p in part.iter_parts():
            _collect(p, out, depth + 1)
        return
    data = part.get_payload(decode=True) or b""
    if kind in ("application/pkcs7-mime", "application/x-pkcs7-mime"):
        inner = read(data, depth + 1)
        if inner:
            out.text, out.html = out.text or inner.text, out.html or inner.html
            out.files += inner.files
            return
    if kind in ("application/pkcs7-signature", "application/x-pkcs7-signature"):
        return
    if kind in ("text/plain", "text/html") and not name and part.get_content_disposition() != "attachment":
        try:
            text = data.decode(part.get_content_charset() or "utf-8")
        except (LookupError, UnicodeDecodeError):
            text = data.decode("cp1252", "replace")
        if kind == "text/html":
            out.html = out.html or text
        else:
            out.text += ("\n" if out.text else "") + text
        return
    if data:
        out.files.append((name or "attachment", data, str(part.get("Content-ID", "") or "").strip().strip("<>")))


def read(data: bytes, depth: int = 0):
    """Content of an smime.p7m attachment, or None when nothing can be read from it."""
    for _ in range(MAX_LAYERS):
        if data[:1] == b"\x30":
            data = _unwrap(data)
            if not data:
                return None
            continue
        if data[:2] == b"MI" and data[:5].upper() != b"MIME-":  # the same block written as text
            try:
                data = base64.b64decode(re.sub(rb"\s+", b"", data), validate=True)
                continue
            except (binascii.Error, ValueError):
                return None
        break
    if depth > MAX_LAYERS or not re.search(rb"(?im)^(content-type|mime-version):", data[:20000]):
        return None
    try:
        out = Content()
        _collect(message_from_bytes(data, policy=default_policy), out, depth)
    except Exception:  # headers in emails break the rules in many ways; the original attachment is kept anyway
        return None
    return out if out.text.strip() or out.html.strip() or out.files else None


def is_signed_file(name: str) -> bool:
    return (name or "").lower().endswith(".p7m")

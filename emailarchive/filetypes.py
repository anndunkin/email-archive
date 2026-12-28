"""Give attachments a usable extension when the original name has none (common for inline images)."""
import re

from . import ole

_MAGIC = [(b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"), (b"GIF8", ".gif"), (b"%PDF", ".pdf"),
          (b"BM", None), (b"II*\x00", ".tif"), (b"MM\x00*", ".tif"), (b"{\\rtf", ".rtf"), (b"Rar!", ".rar"),
          (b"7z\xbc\xaf", ".7z"), (b"\x1f\x8b", ".gz")]
_EXT = re.compile(r"\.[A-Za-z0-9]{1,6}$")


def sniff_extension(data: bytes) -> str:
    head = data[:2048]
    for magic, ext in _MAGIC:
        if ext and head.startswith(magic):
            return ext
    if head.startswith(b"PK\x03\x04"):
        if b"word/" in data[:65536]:
            return ".docx"
        if b"xl/" in data[:65536]:
            return ".xlsx"
        if b"ppt/" in data[:65536]:
            return ".pptx"
        return ".zip"
    if ole.is_bmp(data):
        return ".bmp"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return ".doc" if b"W\x00o\x00r\x00d\x00" in data[:8192] else (".xls" if b"W\x00o\x00r\x00k\x00b" in data[:8192] else ole.document_extension(data))
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return ".wav"
    return ""


def with_extension(name: str, data: bytes) -> str:
    if _EXT.search(name or ""):
        return name
    return (name or "attachment") + sniff_extension(data)

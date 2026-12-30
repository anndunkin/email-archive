"""Small, dependency-free RTF to text converter, including RTF with encapsulated HTML
(\\fromhtml1, as written by Outlook). Input is untrusted: parsing is iterative, bounded in nesting."""
import re

from .htmltext import html_to_text

SKIP_DESTINATIONS = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "footnote",
                     "themedata", "colorschememapping", "latentstyles", "datastore", "listtable", "listoverridetable",
                     "rsidtbl", "generator", "xmlnstbl", "fldinst", "bkmkstart", "bkmkend", "panose", "falt",
                     "mmathPr", "wgrffmtfilter", "private", "revtbl", "pgptbl", "listtext", "pntext", "blipuid"}
SYMBOLS = {"par": "\n", "line": "\n", "tab": "\t", "emdash": "\u2014", "endash": "\u2013", "emspace": " ",
           "enspace": " ", "bullet": "\u2022", "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c",
           "rdblquote": "\u201d", "~": "\u00a0", "_": "-", "sect": "\n\n", "page": "\n\n"}
TOKEN = re.compile(rb"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}]+)")
MAX_DEPTH = 200
MAX_OUT = 50_000_000


def _decode(b: bytes, cp: str) -> str:
    try:
        return b.decode(cp)
    except (LookupError, UnicodeDecodeError):
        return b.decode("cp1252", "replace")


def is_rtf(data) -> bool:
    return bool(data) and data.lstrip()[:5] == b"{\\rtf"


def rtf_to_html(data: bytes) -> str:
    """The page that Outlook packed into this RTF, or nothing when it was not made from a page."""
    if not is_rtf(data) or b"\\fromhtml" not in data[:2000]:
        return ""
    return _read(data, True)


def rtf_to_text(data: bytes) -> str:
    if not is_rtf(data):
        return ""
    result = _read(data)
    if b"\\fromhtml" in data[:2000]:
        result = html_to_text(result)
    return re.sub(r"\n{3,}", "\n\n", result).strip()


def _read(data: bytes, symbols: bool = False) -> str:
    """symbols: also give the characters that RTF writes as words, such as curly quotes, when the text is a page."""
    from_html = b"\\fromhtml" in data[:2000]
    cp = "cp1252"
    m = re.search(rb"\\ansicpg(\d+)", data[:2000])
    if m:
        cp = "cp" + m.group(1).decode()
    out = []
    size = 0
    # group stack entries: [skip, htmlrtf, uc, in_htmltag]
    stack = []
    skip, htmlrtf, uc, htmltag = False, False, 1, False
    skip_next = 0
    pending_star = False
    pending_bytes = bytearray()

    def flush_bytes():
        nonlocal size
        if pending_bytes:
            s = _decode(bytes(pending_bytes), cp)
            pending_bytes.clear()
            out.append(s); size += len(s)

    def emit(s):
        nonlocal size
        if skip or size > MAX_OUT:
            return
        if from_html and htmlrtf and not htmltag:
            return
        out.append(s); size += len(s)

    for mt in TOKEN.finditer(data):
        word, num, hexv, sym, brace, text = mt.groups()
        if hexv is not None:
            if skip_next:
                skip_next -= 1
                continue
            if not skip and not (from_html and htmlrtf and not htmltag):
                pending_bytes.append(int(hexv, 16))
            continue
        flush_bytes()
        if brace == b"{":
            if len(stack) >= MAX_DEPTH:
                raise ValueError("RTF nesting too deep")
            stack.append((skip, htmlrtf, uc, htmltag))
            pending_star = False
        elif brace == b"}":
            if stack:
                skip, htmlrtf, uc, htmltag = stack.pop()
        elif sym is not None:
            s = sym.decode("latin-1")
            if s == "*":
                pending_star = True
                continue
            if s in ("{", "}", "\\"):
                emit(s)
            elif s in SYMBOLS and (symbols or not from_html):
                emit(SYMBOLS[s])
            elif s == "-":
                pass
        elif word is not None:
            w = word.decode("ascii")
            n = int(num) if num is not None else None
            if pending_star:
                pending_star = False
                if w.startswith("htmltag") and from_html:
                    htmltag = True
                elif w not in ("htmltag",):
                    skip = True
                continue
            if w in SKIP_DESTINATIONS:
                skip = True
            elif w == "htmlrtf":
                htmlrtf = (n != 0)
            elif w == "uc":
                uc = n if n is not None else 1
            elif w == "u" and n is not None:
                n = n + 65536 if n < 0 else n
                emit(chr(n) if 0 <= n <= 0x10FFFF and not 0xD800 <= n <= 0xDFFF else "\ufffd")
                skip_next = uc
            elif w in SYMBOLS and (symbols or not from_html):
                emit(SYMBOLS[w])
        elif text is not None:
            t = text
            if skip_next:
                # unicode fallback characters are skipped one char at a time
                drop = min(skip_next, len(t)); t = t[drop:]; skip_next -= drop
            if t and not skip and not (from_html and htmlrtf and not htmltag):
                emit(_decode(t.replace(b"\r", b"").replace(b"\n", b"") if not from_html else t.replace(b"\r", b""), cp))
    flush_bytes()
    return "".join(out)

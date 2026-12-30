"""Get the picture or file out of an object that was pasted into an email (an OLE object). Such an attachment has no
usable name and opens in no ordinary program, although it usually holds a plain picture or document."""
import re
import struct

SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_END = 0xFFFFFFFA  # sector numbers from here on are markers, not sectors
MAX_OUTPUT = 500_000_000
MAX_NESTING = 60


class Storage(dict):
    """A folder inside a compound file: {name: bytes or Storage}."""
    clsid = b"\0" * 16


def _root_streams(data: bytes) -> dict:
    """{name: bytes} of the streams directly in the root storage of a compound file."""
    return {k: v for k, v in read_tree(data, False).items() if not isinstance(v, Storage)}


def read_tree(data: bytes, deep: bool = True) -> Storage:
    """Everything in a compound file. deep=False leaves out what is inside the folders."""
    if data[:8] != SIGNATURE or len(data) < 512:
        raise ValueError("not a compound file")
    shift, mini_shift = struct.unpack_from("<HH", data, 30)
    if shift not in (9, 12) or mini_shift != 6:
        raise ValueError("unusual sector size")
    size = 1 << shift
    first_dir, cutoff, first_mini, n_mini, first_difat, n_difat = struct.unpack_from("<I4xIIIII", data, 48)
    count = len(data) // size

    def sector(n):
        start = (n + 1) * size
        return data[start:start + size]

    fat_sectors = [s for s in struct.unpack_from("<109I", data, 76) if s < _END]
    seen = set()
    while first_difat < _END and first_difat not in seen and len(seen) <= n_difat:
        seen.add(first_difat)
        part = sector(first_difat)
        if len(part) < size:
            break
        numbers = struct.unpack(f"<{size // 4}I", part)
        fat_sectors += [s for s in numbers[:-1] if s < _END]
        first_difat = numbers[-1]
    fat = []
    for s in fat_sectors[:count + 1]:
        part = sector(s)
        fat += struct.unpack(f"<{len(part) // 4}I", part[:len(part) // 4 * 4])

    def chain(start, table, read, limit):
        out, used, n = [], set(), start
        while n < _END and n not in used and n < len(table) and len(used) <= limit:
            used.add(n)
            out.append(read(n))
            n = table[n]
        return b"".join(out)

    directory = chain(first_dir, fat, sector, count)
    entries = []
    for i in range(0, len(directory) - 127, 128):
        e = directory[i:i + 128]
        length = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, min(length, 64) - 2)].decode("utf-16-le", "replace")
        left, right, child = struct.unpack_from("<III", e, 68)
        start, total = struct.unpack_from("<IQ", e, 116)
        entries.append((name, e[66], left, right, child, start, total & 0xFFFFFFFF if shift == 9 else total))
    if not entries or entries[0][1] != 5:
        raise ValueError("no root folder")
    mini_data = chain(entries[0][5], fat, sector, count)
    mini_raw = chain(first_mini, fat, sector, max(n_mini, 1))
    mini_fat = struct.unpack(f"<{len(mini_raw) // 4}I", mini_raw[:len(mini_raw) // 4 * 4])

    root, visited = Storage(), set()
    todo = [(root, entries[0][4], 0)]
    while todo:
        folder, n, depth = todo.pop()
        if n >= len(entries) or n in visited:
            continue
        visited.add(n)
        name, kind, left, right, child, start, total = entries[n]
        todo += [(folder, left, depth), (folder, right, depth)]
        if kind == 1:
            folder[name] = inner = Storage()
            inner.clsid = directory[n * 128 + 80:n * 128 + 96]
            if deep and depth < MAX_NESTING:
                todo.append((inner, child, depth + 1))
            continue
        if kind != 2 or total > len(data):
            continue
        if total < cutoff:
            raw = chain(start, mini_fat, lambda k: mini_data[k * 64:k * 64 + 64], len(mini_fat))
        else:
            raw = chain(start, fat, sector, count)
        folder[name] = raw[:total]
    return root


def write_tree(root: Storage) -> bytes:
    """A compound file with the content of root. An object pasted into a loose .msg file is a folder inside that file;
    this makes it a file of its own again."""
    free, end = 0xFFFFFFFF, 0xFFFFFFFE
    rows, streams = [["Root Entry", 5, free, free, free, root.clsid, end, 0]], []

    def add(folder) -> int:
        names = sorted(folder, key=lambda n: (len(n.encode("utf-16-le")), n.upper()))
        first = len(rows)
        for name in names:
            v = folder[name]
            inner = isinstance(v, Storage)
            rows.append([name, 1 if inner else 2, free, free, free, v.clsid if inner else bytes(16), 0 if inner else end, 0 if inner else len(v)])
            if not inner:
                streams.append((len(rows) - 1, v))
        for i, name in enumerate(names):
            if isinstance(folder[name], Storage):
                rows[first + i][4] = add(folder[name])

        def balance(low, high):  # the names form a search tree
            if low >= high:
                return free
            mid = (low + high) // 2
            rows[first + mid][2], rows[first + mid][3] = balance(low, mid), balance(mid + 1, high)
            return first + mid
        return balance(0, len(names))
    rows[0][4] = add(root)

    fat, body, mini, mini_fat = [], bytearray(), bytearray(), []

    def place(raw) -> int:
        if not raw:
            return end
        first, n = len(fat), -(-len(raw) // 512)
        fat.extend([*range(first + 1, first + n), end])
        body.extend(bytes(raw).ljust(n * 512, b"\0"))
        return first
    for i, raw in streams:
        if len(raw) >= 4096:
            rows[i][6] = place(raw)
        elif raw:
            first, n = len(mini_fat), -(-len(raw) // 64)
            mini_fat.extend([*range(first + 1, first + n), end])
            mini.extend(raw.ljust(n * 64, b"\0"))
            rows[i][6] = first
    rows[0][6], rows[0][7] = place(mini), len(mini)
    raw = struct.pack(f"<{len(mini_fat)}I", *mini_fat)
    first_mini, n_mini = place(raw.ljust(-(-len(raw) // 512) * 512, b"\xff")), -(-len(raw) // 512)
    directory = b"".join(name.encode("utf-16-le")[:62].ljust(64, b"\0") + struct.pack("<HBBIII", min(len(name.encode("utf-16-le")), 62) + 2, kind, 1, left, right, child)
                         + clsid + bytes(20) + struct.pack("<IQ", start, size) for name, kind, left, right, child, clsid, start, size in rows)
    blank = bytes(66) + b"\0\0" + struct.pack("<III", free, free, free) + bytes(48)
    first_dir = place(directory + blank * (-len(rows) % 4))
    n_fat = n_difat = 0
    while True:
        need = -(-(len(fat) + n_fat + n_difat) // 128)
        more = max(0, -(-(need - 109) // 127))
        if (need, more) == (n_fat, n_difat):
            break
        n_fat, n_difat = need, more
    at = len(fat)
    numbers = [*range(at, at + n_fat)]
    fat += [0xFFFFFFFD] * n_fat + [0xFFFFFFFC] * n_difat
    fat += [free] * (n_fat * 128 - len(fat))
    body += struct.pack(f"<{len(fat)}I", *fat)
    for i in range(n_difat):
        part = numbers[109 + i * 127:109 + (i + 1) * 127]
        body += struct.pack("<128I", *part, *[free] * (127 - len(part)), at + n_fat + i + 1 if i + 1 < n_difat else end)
    head = SIGNATURE + bytes(16) + struct.pack("<HHHHH6xIIIIIIIIII", 0x3E, 3, 0xFFFE, 9, 6, 0, n_fat, first_dir, 0, 4096, first_mini, n_mini,
                                               at + n_fat if n_difat else end, n_difat, numbers[0])
    return head[:76] + struct.pack("<109I", *numbers[:109], *[free] * (109 - len(numbers[:109]))) + bytes(body)

def dib_to_bmp(dib: bytes) -> bytes:
    """A picture as Windows keeps it in memory, as a normal .bmp file. Empty when it is not one."""
    if len(dib) < 40:
        return b""
    header = struct.unpack_from("<I", dib)[0]
    if header not in (40, 52, 56, 108, 124):
        return b""
    width, height, planes, bits, compression = struct.unpack_from("<iiHHI", dib, 4)
    used = struct.unpack_from("<I", dib, 32)[0]
    if planes != 1 or bits not in (1, 4, 8, 16, 24, 32) or not 0 < width < 100_000 or not 0 < abs(height) < 100_000:
        return b""
    colours = (used if 0 < used <= 256 else 1 << bits) * 4 if bits <= 8 else (used * 4 if used <= 256 else 0)
    masks = 12 if header == 40 and compression == 3 else 0
    start = 14 + header + masks + colours
    if start - 14 >= len(dib):
        return b""
    return b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, start) + dib


def is_bmp(data: bytes) -> bool:
    return data[:2] == b"BM" and len(data) > 54 and struct.unpack_from("<I", data, 14)[0] in (12, 40, 52, 56, 108, 124) \
        and struct.unpack_from("<I", data, 10)[0] < len(data)


def _metafile(data: bytes, width: int, height: int):
    """(extension, bytes) of a Windows metafile. One that only wraps a bitmap becomes that bitmap."""
    if data[:4] == b"\xd7\xcd\xc6\x9a":
        data = data[22:]
    if len(data) < 18 or struct.unpack_from("<HH", data) not in ((1, 9), (2, 9)):
        return None
    pos, best = 18, b""
    while pos + 6 <= len(data):
        words, function = struct.unpack_from("<IH", data, pos)
        if words < 3 or function == 0:
            break
        skip = {0x0F43: 22, 0x0B41: 20, 0x0940: 16}.get(function)  # the three records that draw a bitmap
        if skip:
            bmp = dib_to_bmp(data[pos + 6 + skip:pos + words * 2])
            best = max(best, bmp, key=len)
        pos += words * 2
    if len(best) > len(data) // 2:
        return ".bmp", best
    w, h = (max(1, min(32767, abs(v))) for v in (width or 1000, height or 1000))
    head = struct.pack("<IHhhhhHI", 0x9AC6CDD7, 0, 0, 0, w, h, 2540, 0)  # sizes are in 1/100 mm, 2540 to the inch
    check = 0
    for word in struct.unpack("<10H", head):
        check ^= word
    return ".wmf", head + struct.pack("<H", check) + data


def _plain(data: bytes):
    """(extension, bytes) when data is an ordinary file or picture."""
    from .filetypes import sniff_extension
    if is_bmp(data):
        return ".bmp", data
    for skip in (0, 4):  # some programs put the header size in front
        if data[skip + 40:skip + 44] == b" EMF" and data[skip:skip + 4] == b"\x01\x00\x00\x00":
            return ".emf", data[skip:]
    if data[:4] == b"\xd7\xcd\xc6\x9a":
        found = _metafile(data, 0, 0)
        return found if found and found[0] == ".bmp" else (".wmf", data)
    ext = sniff_extension(data)
    if ext:
        return ext, data
    bmp = dib_to_bmp(data)
    return (".bmp", bmp) if bmp else None


def _native(data: bytes):
    """(file name, bytes) from an Ole10Native stream: a bitmap, or a whole file with its name."""
    if len(data) < 8:
        return None
    total = struct.unpack_from("<I", data)[0]
    body = data[4:4 + total]
    found = _plain(body)
    if found:
        return found
    try:  # Packager: 2, label, original path, flags, temporary path, size, file
        if struct.unpack_from("<H", body)[0] != 2:
            return None
        end = body.index(b"\0", 2)
        label = body[2:end].decode("cp1252", "replace")
        pos = body.index(b"\0", end + 1) + 1 + 4
        length = struct.unpack_from("<I", body, pos)[0]
        pos += 4 + length
        size = struct.unpack_from("<I", body, pos)[0]
        content = body[pos + 4:pos + 4 + size]
    except (ValueError, struct.error):
        return None
    label = re.split(r"[\\/]", label)[-1].strip()
    return (label, content) if label and content and len(content) == size else None


def _presentation(data: bytes):
    """(extension, bytes) from the preview picture that an object carries."""
    try:
        marker = struct.unpack_from("<I", data)[0]
        if marker in (0xFFFFFFFF, 0xFFFFFFFE):
            fmt, pos = struct.unpack_from("<I", data, 4)[0], 8
        else:
            return None
        device = struct.unpack_from("<I", data, pos)[0]
        pos += max(4, device)
        width, height, size = struct.unpack_from("<III", data, pos + 16)
        body = data[pos + 28:pos + 28 + size]
    except struct.error:
        return None
    if fmt == 3:
        return _metafile(body, width, height)
    if fmt in (8, 14):
        return _plain(body)
    return None


def extract(name: str, data: bytes):
    """(new name, bytes) of the picture or file inside, or None when there is nothing better than the original."""
    stem = re.sub(r"\.(ole|bin|dat|obj)$", "", name or "", flags=re.I) or "picture"
    if is_bmp(data):
        return None if stem.lower().endswith(".bmp") else (stem + ".bmp", data)
    if data[:8] != SIGNATURE:
        return None
    try:
        streams = _root_streams(data)
    except (ValueError, struct.error, IndexError):
        return None
    if any(s in streams for s in ("WordDocument", "Workbook", "Book", "PowerPoint Document", "__properties_version1.0")):
        return None  # a document of its own
    found = None
    if "Package" in streams:
        found = _plain(streams["Package"])
    if not found and "\x01Ole10Native" in streams:
        found = _native(streams["\x01Ole10Native"])
    if not found:
        found = next((x for x in (_plain(v) for k, v in streams.items() if k.upper() == "CONTENTS") if x), None)
    if not found:
        pictures = (_presentation(v) for k, v in sorted(streams.items()) if k.startswith("\x02OlePres"))
        found = next((x for x in pictures if x), None)
    if not found or len(found[1]) > MAX_OUTPUT:
        return None
    label, content = found
    return (stem + label if label.startswith(".") else label), content


def document_extension(data: bytes) -> str:
    """.doc, .xls or .ppt for a document saved without an extension."""
    try:
        streams = _root_streams(data)
    except (ValueError, struct.error, IndexError):
        return ""
    for stream, ext in (("WordDocument", ".doc"), ("Workbook", ".xls"), ("Book", ".xls"), ("PowerPoint Document", ".ppt"),
                        ("__properties_version1.0", ".msg")):
        if stream in streams:
            return ext
    return ""

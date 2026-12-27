"""Read the details of an Outlook contact or contact group (distribution list) from its raw properties.

The result is a plain dict: {"kind": "person" | "group", "fields": [{"field", "label", "value", "parts"?}, ...]}.
A list of fields, not fixed columns, because one person can have any number of phones, emails and addresses."""
import datetime as dt
import re
import struct

ADDRESS_SET = bytes.fromhex("0420060000000000c000000000000046")  # PSETID_Address
COMMON_SET = bytes.fromhex("0820060000000000c000000000000046")  # PSETID_Common
PUBLIC_STRINGS = bytes.fromhex("2903020000000000c000000000000046")  # PS_PUBLIC_STRINGS

# MAPI property -> (field, label)
STANDARD = {
    0x3A45: ("name_prefix", ""), 0x3A06: ("first_name", ""), 0x3A44: ("middle_name", ""), 0x3A11: ("last_name", ""),
    0x3A05: ("name_suffix", ""), 0x3A4F: ("nickname", ""), 0x3A16: ("company", ""), 0x3A17: ("job_title", ""),
    0x3A18: ("department", ""), 0x3A19: ("office", ""), 0x3A46: ("profession", ""), 0x3A4E: ("manager", ""),
    0x3A30: ("assistant", ""), 0x3A48: ("spouse", ""), 0x3A58: ("children", ""), 0x3A43: ("hobbies", ""),
    0x3A42: ("birthday", ""), 0x3A41: ("anniversary", ""), 0x3A50: ("website", "Personal"), 0x3A51: ("website", "Business"),
    0x3A0C: ("language", ""), 0x3A0D: ("location", ""), 0x3A47: ("referred_by", ""),
    0x3A07: ("government_id", ""), 0x3A10: ("employee_id", ""), 0x3A09: ("phone", "Home"), 0x3A2F: ("phone", "Home 2"),
    0x3A08: ("phone", "Business"), 0x3A1B: ("phone", "Business 2"), 0x3A1C: ("phone", "Mobile"), 0x3A1D: ("phone", "Radio"),
    0x3A1E: ("phone", "Car"), 0x3A1F: ("phone", "Other"), 0x3A1A: ("phone", "Primary"), 0x3A02: ("phone", "Callback"),
    0x3A21: ("phone", "Pager"), 0x3A24: ("phone", "Business fax"), 0x3A25: ("phone", "Home fax"), 0x3A23: ("phone", "Other fax"),
    0x3A2E: ("phone", "Assistant"), 0x3A57: ("phone", "Company main"), 0x3A4B: ("phone", "TTY"), 0x3A2C: ("phone", "Telex"),
    0x3A2D: ("phone", "ISDN"), 0x3A4A: ("customer_id", ""), 0x3A49: ("computer", ""), 0x3A4C: ("website", "FTP"),
}
NAMED = {0x8062: ("im", ""), 0x802B: ("website", "Contact page"), 0x80D8: ("website", "Free/busy")}
# street, city, state, postal code, country, post office box
HOME = (0x3A5D, 0x3A59, 0x3A5C, 0x3A5B, 0x3A5A, 0x3A5E)
OTHER = (0x3A63, 0x3A5F, 0x3A62, 0x3A61, 0x3A60, 0x3A64)
PLAIN = (0x3A29, 0x3A27, 0x3A28, 0x3A2A, 0x3A26, 0x3A2B)
WORK = (0x8045, 0x8046, 0x8047, 0x8048, 0x8049, 0x804A)
PARTS = ("street", "city", "state", "zip", "country", "po_box")


def _string(raw, value_type) -> str:
    if not raw:
        return ""
    if value_type == 0x1F:
        text = raw.decode("utf-16-le", "replace")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
    return text.replace("\r\n", "\n").strip("\x00 \t\n")


def _multi(raw, value_type) -> list:
    """Values of a multiple-value text or binary property: a count, offsets from the start, then the data."""
    if not raw or len(raw) < 4:
        return []
    n = struct.unpack_from("<I", raw)[0]
    if n > 10000 or len(raw) < 4 + 4 * n:
        return []
    offsets = list(struct.unpack_from(f"<{n}I", raw, 4)) + [len(raw)]
    parts = [raw[a:b] for a, b in zip(offsets, offsets[1:])]
    return parts if value_type == 0x1102 else [_string(p, 0x1F if value_type == 0x101F else 0x1E) for p in parts]


def _day(raw) -> str:
    """The date of a birthday or anniversary. Outlook saves midnight local time as UTC, so half a day is allowed for."""
    if not raw or len(raw) < 8:
        return ""
    ticks = struct.unpack("<Q", raw[:8])[0]
    try:
        when = dt.datetime(1601, 1, 1) + dt.timedelta(microseconds=ticks // 10)
    except OverflowError:
        return ""
    if when.year >= 4500 or when.year < 1700:  # Outlook's "no date"
        return ""
    if when.hour > 12:  # east of Greenwich the local day has already begun
        when += dt.timedelta(days=1)
    return when.date().isoformat()


def _one_off(raw):
    """(name, email) from a group member saved as a one-off entry."""
    if len(raw) < 24:
        return "", ""
    wide = struct.unpack_from("<H", raw, 22)[0] & 0x8000
    if wide:
        text = raw[24:len(raw) - len(raw) % 2].decode("utf-16-le", "replace")
    else:
        text = raw[24:].decode("cp1252", "replace")
    name, _, rest = text.partition("\x00")
    kind, _, rest = rest.partition("\x00")
    address = rest.partition("\x00")[0]
    return name.strip(), address.strip() if "@" in address else ""


def _props(item):
    plain, named, words = {}, {}, {}
    for i in range(item.number_of_record_sets):
        for e in item.get_record_set(i).entries:
            try:
                raw, vt, name = e.data, e.value_type, None
                if not raw:
                    continue
                entry = e.name_to_id_map_entry if e.entry_type >= 0x8000 else None
                if entry is not None and hasattr(entry, "get_name"):
                    name = entry.get_name()
            except (OSError, ValueError):
                continue
            if name is None:
                plain.setdefault(e.entry_type, (raw, vt))
            elif isinstance(name[1], str):
                words.setdefault(name[1].lower(), (name[0], raw, vt))
            else:
                named.setdefault((name[0], name[1]), (raw, vt))
    return plain, named, words


def is_contact(message_class: str) -> bool:
    return (message_class.upper() + ".").startswith(("IPM.CONTACT.", "IPM.DISTLIST.", "IPM.ABCHPERSON."))


def read_contact(item, message_class: str, notes: str = "") -> dict:
    plain, named, words = _props(item)
    fields = []

    def add(field, label, value, parts=None):
        value = (value or "").strip()
        if value:
            fields.append({"field": field, "label": label, "value": value, **({"parts": parts} if parts else {})})

    def text(key):
        raw, vt = named.get((ADDRESS_SET, key), (None, 0)) if key >= 0x8000 else plain.get(key, (None, 0))
        if vt in (0x101E, 0x101F):
            return "; ".join(x for x in _multi(raw, vt) if x)
        return _string(raw, vt) if vt in (0x1E, 0x1F) else ""

    group = (message_class.upper() + ".").startswith("IPM.DISTLIST.")
    add("full_name", "", (text(0x8053) if group else "") or text(0x3001) or re.sub(r"^\x01.", "", text(0x0037)))
    if group:
        # each member is listed twice: a link to a contact (only its name survives) and a full copy; the copy is used
        raw, vt = named.get((ADDRESS_SET, 0x8054), (None, 0))
        for member in _multi(raw, vt) if vt == 0x1102 else []:
            name, address = _one_off(member)
            if name or address:
                add("member", "", f"{name} <{address}>" if name and address and name.lower() != address.lower() else address or name,
                    {"name": name, "email": address.lower()})
    else:
        for key, (field, label) in STANDARD.items():
            if field in ("birthday", "anniversary"):
                add(field, label, _day(plain.get(key, (b"", 0))[0]))
            else:
                add(field, label, text(key))
        for key, (field, label) in NAMED.items():
            add(field, label, text(key))
        for n, base in enumerate((0x8080, 0x8090, 0x80A0), 1):
            kind, address, shown, original = (text(base + k) for k in (2, 3, 0, 4))
            if "@" not in address or kind.upper() == "EX":  # an address inside Exchange: use the internet form if saved
                address = next((x for x in (original, address) if "@" in x), address)
            add("email", "" if n == 1 else f"Email {n}", address.lower() if "@" in address else address,
                {"shown": shown} if shown and address.lower() not in shown.lower() else None)
        for base in (0x80B0, 0x80C0, 0x80D0):
            number = text(base + 3)
            fax = re.sub(r"^.*@", "", number) if "@+" in number else number
            if sum(c.isdigit() for c in fax) >= 7:
                add("phone", {0x80B0: "Business fax", 0x80C0: "Home fax", 0x80D0: "Other fax"}[base], fax)
        seen = set()
        for label, keys, whole in (("Business", WORK, 0x801B), ("Home", HOME, 0x801A), ("Other", OTHER, 0x801C), ("Mailing", PLAIN, 0x3A15)):
            parts = {k: text(p) for k, p in zip(PARTS, keys)}
            parts = {k: v for k, v in parts.items() if v}
            full = text(whole)
            line = " ".join(x for x in (parts.get("state"), parts.get("zip")) if x)
            made = "\n".join(x for x in (parts.get("street"), parts.get("po_box"), ", ".join(
                x for x in (parts.get("city"), line) if x), parts.get("country")) if x)
            value = full or made
            key = re.sub(r"\W+", "", (made or full).lower())
            if key and not (label == "Mailing" and key in seen):  # Outlook copies the chosen address to "Mailing"
                add("address", label, value, parts)
            seen |= {key, re.sub(r"\W+", "", full.lower())}
        add("file_as", "", text(0x8005))
        for n in range(4):
            add("custom", f"User field {n + 1}", text(0x804F + n))
    if "keywords" in words:
        guid, raw, vt = words["keywords"]
        for c in _multi(raw, vt):
            add("category", "", c)
    add("notes", "", notes.replace("\r\n", "\n"))
    return {"kind": "group" if group else "person", "fields": fields}

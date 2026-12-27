"""Export collected addresses in the schema of the Address Book app
(https://github.com/anndunkin/address-book): Contact field keys for CSV/JSON, plus vCard 3.0."""
import csv, io, json, re

FIELDS = ["first_name", "last_name", "company", "title", "email_1", "email_2", "address_street", "address_city",
          "address_state", "address_zip", "address_country", "notes", "tags"]


def split_name(name: str):
    name = re.sub(r"\s+", " ", (name or "").strip().strip("'\""))
    if not name or "@" in name:
        return "", ""
    if "," in name:
        last, _, first = name.partition(",")
        return first.strip(), last.strip()
    parts = name.split(" ")
    return (parts[0], " ".join(parts[1:])) if len(parts) > 1 else (parts[0], "")


def contacts(con):
    out = []
    for r in con.execute("SELECT email, name FROM addresses ORDER BY email"):
        first, last = split_name(r["name"])
        out.append({**{k: "" for k in FIELDS}, "first_name": first, "last_name": last, "email_1": r["email"],
                    "tags": "email-archive"})
    for r in con.execute("SELECT address FROM postal ORDER BY address"):
        street, city, rest = (x.strip() for x in r["address"].rsplit(", ", 2))
        st, _, zp = rest.partition(" ")
        out.append({**{k: "" for k in FIELDS}, "address_street": street, "address_city": city, "address_state": st,
                    "address_zip": zp, "notes": "Mailing address found in an email body", "tags": "email-archive"})
    return out


def search(con, q: str = "", limit: int = 100, offset: int = 0) -> dict:
    """Addresses seen in emails, the most frequent first."""
    cond, args = "", []
    for word in q.split():
        cond += (" AND " if cond else " WHERE ") + "(email LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')"
        args += ["%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"] * 2
    total = con.execute("SELECT COUNT(*) FROM addresses" + cond, args).fetchone()[0]  # nosec B608 - fragments are constants
    rows = con.execute("SELECT email, name, count FROM addresses" + cond + " ORDER BY count DESC, email LIMIT ? OFFSET ?",  # nosec B608 - fragments are constants
                       args + [max(1, min(int(limit), 500)), max(0, int(offset))])
    return {"total": total, "results": [dict(r) for r in rows]}


def to_csv(con) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator="\r\n")
    w.writeheader()
    for c in contacts(con):
        # neutralise spreadsheet formula injection
        w.writerow({k: ("'" + v if v[:1] in "=+-@" and v else v) for k, v in c.items()})
    return buf.getvalue()


def to_json(con) -> str:
    return json.dumps(contacts(con), indent=2, ensure_ascii=False)


def _esc(s):
    return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def to_vcard(con) -> str:
    cards = []
    for c in contacts(con):
        lines = ["BEGIN:VCARD", "VERSION:3.0",
                 f"N:{_esc(c['last_name'])};{_esc(c['first_name'])};;;",
                 f"FN:{_esc((c['first_name'] + ' ' + c['last_name']).strip() or c['email_1'] or 'Mailing address')}"]
        if c["email_1"]:
            lines.append(f"EMAIL;TYPE=INTERNET:{_esc(c['email_1'])}")
        if c["address_street"]:
            lines.append(f"ADR;TYPE=WORK:;;{_esc(c['address_street'])};{_esc(c['address_city'])};"
                         f"{_esc(c['address_state'])};{_esc(c['address_zip'])};")
        if c["notes"]:
            lines.append(f"NOTE:{_esc(c['notes'])}")
        lines.append("END:VCARD")
        cards.append("\r\n".join(lines))
    return "\r\n".join(cards) + "\r\n"

"""The address book: full contact details from Outlook, one record per person.

Each contact is saved on the archive location twice: _data/contacts/<id>.json (complete, used to rebuild the index) and
contacts/<name> - <id>.vcf (opens in Outlook and most address books). The same person found in several files becomes one
contact that keeps every different value."""
import csv
import hashlib
import io
import json
import re

from .outlook_contacts import PARTS

SINGLE = ("full_name", "name_prefix", "first_name", "middle_name", "last_name", "name_suffix")
WEAK = {"file_as", "language", "category", *SINGLE}  # these alone do not make two people the same


def _words(s: str) -> str:
    return re.sub(r"[\W_]+", " ", (s or "").lower()).strip()


def phone_key(value: str) -> str:
    base = re.split(r"(?i)\s*(?:ext\.?|x)\s*(?=\d)", value)
    digits = re.sub(r"\D", "", base[0])
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits + ("x" + re.sub(r"\D", "", base[1]) if len(base) > 1 else "")


def value_key(f: dict) -> tuple:
    kind, value = f["field"], f["value"]
    if kind == "phone":
        return kind, phone_key(value) or _words(value)
    if kind in ("email", "im", "website"):
        return kind, value.lower().strip().rstrip("/")
    return kind, _words(value) or value


def values(c: dict, field: str) -> list:
    return [f["value"] for f in c["fields"] if f["field"] == field]


def first(c: dict, field: str) -> str:
    return next(iter(values(c, field)), "")


def display_name(c: dict) -> str:
    made = " ".join(x for x in (first(c, "first_name"), first(c, "middle_name"), first(c, "last_name")) if x)
    name = first(c, "full_name")
    if made and ("@" in name or not name):
        name = made
    return name or first(c, "company") or first(c, "email") or first(c, "file_as") or first(c, "phone") or "(no name)"


def person_name(c: dict) -> tuple:
    """(first, last) in lower case, or ("", "") when there is no real name."""
    a, b = _words(first(c, "first_name")), _words(first(c, "last_name"))
    if a or b:
        return a, b
    name = first(c, "full_name")
    if not name or "@" in name:
        return "", ""
    if "," in name:
        last, _, rest = name.partition(",")
        return _words(rest), _words(last)
    parts = _words(name).split(" ")
    return (parts[0], " ".join(parts[1:])) if len(parts) > 1 else (parts[0], "")


def _different_people(a: dict, b: dict) -> bool:
    """A shared mailbox or phone does not make a couple one person: their first names tell them apart."""
    (fa, la), (fb, lb) = person_name(a), person_name(b)
    if not fa or not fb:
        return bool(la and lb and la != lb)
    return fa[0] != fb[0]


def is_blank(c: dict) -> bool:
    return not c["fields"]


def is_only_address(m) -> bool:
    """An entry of Outlook's autocomplete list without anything besides a name and an address."""
    return "recipient cache" in m.folder.lower().split("/") and not m.attachments and \
        not any(f["field"] not in WEAK | {"email", "im"} for f in m.contact["fields"])


class ContactBook:
    """All contacts in memory during an import, so each new one can be matched at once."""

    def __init__(self, con):
        self.con, self.items, self.by_key, self.dirty, self.gone = con, {}, {}, {}, []
        for r in con.execute("SELECT record FROM contacts ORDER BY rowid"):
            self._remember(json.loads(r[0]))

    @staticmethod
    def _keys(c):
        kind = c["kind"]
        if kind == "group":
            return {(kind, "name", _words(display_name(c)))}
        keys = {(kind, "email", v.lower()) for v in values(c, "email")}
        a, b = person_name(c)
        if a or b:
            keys.add((kind, "name", a, b))
        elif not keys:
            keys.add((kind, "shown", _words(display_name(c))))
        return keys

    def _remember(self, c):
        self.items[c["id"]] = c
        for k in self._keys(c):
            self.by_key.setdefault(k, set()).add(c["id"])

    def _forget(self, c):
        self.items.pop(c["id"], None)
        self.dirty.pop(c["id"], None)
        for ids in self.by_key.values():
            ids.discard(c["id"])

    def _same(self, new, old, key) -> bool:
        if key[1] == "email":
            return not _different_people(new, old)
        if new["kind"] == "group" or key[1] == "shown":
            return True
        mine = {value_key(f) for f in new["fields"] if f["field"] not in WEAK}
        theirs = {value_key(f) for f in old["fields"] if f["field"] not in WEAK}
        if mine & theirs:
            return True
        full = bool(key[2] and key[3])  # first and last name: an entry with nothing else belongs with it
        return full and (not mine or not theirs)

    def add(self, c: dict, source: str, folder: str) -> str:
        """Add or merge one contact. Returns "new", "merged" (something was added) or "same"."""
        found = []
        for key in sorted(self._keys(c), key=str):
            for i in sorted(self.by_key.get(key, ())):
                old = self.items.get(i)
                if old and old not in found and self._same(c, old, key):
                    found.append(old)
        origin = {"file": source, "folder": folder}
        if not found:
            seed = json.dumps([c["kind"], sorted(value_key(f) for f in c["fields"])])
            cid = hashlib.sha256(seed.encode("utf-8", "replace")).hexdigest()[:32]
            if cid in self.items:  # identical in every way
                found = [self.items[cid]]
            else:
                new = {"id": cid, "kind": c["kind"], "fields": [], "sources": [origin], "attachments": []}
                self._merge(new, c)
                self._remember(new)
                self.dirty[cid] = new
                c["merged_into"] = cid
                return "new"
        target, changed = found[0], False
        for other in found[1:]:  # the new one links two entries that turn out to be the same person
            if _different_people(target, other):
                continue
            self._forget(other)
            self.gone.append(other)
            self._merge(target, other)
            target["sources"] += [s for s in other["sources"] if s not in target["sources"]]
            target["attachments"] += [a for a in other["attachments"] if a not in target["attachments"]]
            changed = True
        added = self._merge(target, c)
        if origin not in target["sources"]:
            target["sources"].append(origin)
            changed = True
        self._remember(target)
        if added or changed:
            self.dirty[target["id"]] = target
        c["merged_into"] = target["id"]
        return "merged" if added else "same"

    @staticmethod
    def _merge(target, c) -> bool:
        known = {value_key(f): f for f in target["fields"]}
        changed = False
        for f in c["fields"]:
            old = known.get(value_key(f))
            if old is None:
                f = dict(f)
                target["fields"].append(f)
                known[value_key(f)] = f
                changed = True
                continue
            labels = [x for x in old.get("label", "").split(" / ") if x]
            for x in f.get("label", "").split(" / "):
                if x and x not in labels and f["field"] in ("phone", "address", "website"):
                    labels.append(x)
                    changed = True
            old["label"] = " / ".join(labels)
            if f.get("parts") and not old.get("parts"):
                old["parts"] = f["parts"]
                changed = True
        return changed

    def add_attachment(self, contact_id: str, att: dict):
        c = self.items[contact_id]
        if not any(a["sha256"] == att["sha256"] for a in c["attachments"]):
            c["attachments"].append(att)
            self.dirty[contact_id] = c

    def write(self, put) -> list:
        """Hand the files of every changed contact to put(). commit() then updates the index."""
        for c in self.dirty.values():
            c.setdefault("vcf_path", vcf_path(c))
            put(json_path(c["id"]), json.dumps(c, ensure_ascii=False, indent=1).encode("utf-8"))
            put(c["vcf_path"], to_vcard([c]).encode("utf-8"))

    def commit(self):
        """Update the index. Returns the files that are no longer used; delete them after the database commit."""
        for c in self.dirty.values():
            index_contact(self.con, c)
        files = []
        for c in self.gone:
            remove_from_index(self.con, c["id"])
            files += [json_path(c["id"])] + ([c["vcf_path"]] if c.get("vcf_path") else [])
        self.dirty, self.gone = {}, []
        return files


def json_path(cid: str) -> str:
    return f"_data/contacts/{cid}.json"


def vcf_path(c: dict) -> str:
    from .store import safe_filename
    name = safe_filename(re.sub(r"[/\\\s]+", " ", display_name(c)), "contact")[:80].strip(" .") or "contact"
    return f"contacts/{name} - {c['id'][:8]}.vcf"


def index_contact(con, c: dict):
    text = " ".join(f["value"] + " " + " ".join(str(v) for v in (f.get("parts") or {}).values()) for f in c["fields"])
    digits = " ".join(phone_key(v) for v in values(c, "phone"))
    last = person_name(c)
    con.execute("INSERT INTO contacts(id, kind, name, sort_name, company, search, record, rel_path, vcf_path) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, name=excluded.name, sort_name=excluded.sort_name, "
                "company=excluded.company, search=excluded.search, record=excluded.record, rel_path=excluded.rel_path, vcf_path=excluded.vcf_path",
                (c["id"], c["kind"], display_name(c), " ".join(x for x in reversed(last) if x) or display_name(c).lower(),
                 first(c, "company"), (text + " " + digits).lower(), json.dumps(c, ensure_ascii=False), json_path(c["id"]), c.get("vcf_path", "")))
    con.execute("DELETE FROM attachments WHERE msg_id=?", (c["id"],))
    con.executemany("INSERT INTO attachments(msg_id,orig_name,rel_path,size,sha256) VALUES (?,?,?,?,?)",
                    [(c["id"], a["orig_name"], a["rel_path"], a["size"], a["sha256"]) for a in c.get("attachments", [])])


def remove_from_index(con, cid: str):
    con.execute("DELETE FROM contacts WHERE id=?", (cid,))
    con.execute("DELETE FROM attachments WHERE msg_id=?", (cid,))


def search(con, q: str = "", kind: str = "", limit: int = 100, offset: int = 0) -> dict:
    where, args = [], []
    for word in q.lower().split():
        like = "search LIKE ? ESCAPE '\\'"
        esc = lambda s: "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        digits = re.sub(r"\D", "", word)
        if len(digits) >= 3 and not re.search(r"[a-z@]", word):  # phone numbers match however they are written
            where.append(f"({like} OR {like})")
            args += [esc(word), esc(digits)]
        else:
            where.append(like)
            args.append(esc(word))
    if kind:
        where.append("kind=?")
        args.append(kind)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    total = con.execute("SELECT COUNT(*) FROM contacts" + cond, args).fetchone()[0]  # nosec B608 - fragments are constants
    out = []
    for r in con.execute("SELECT id, kind, name, company, record FROM contacts" + cond +  # nosec B608 - fragments are constants
                         " ORDER BY sort_name, name LIMIT ? OFFSET ?", args + [max(1, min(int(limit), 500)), max(0, int(offset))]):
        c = json.loads(r["record"])
        out.append({"id": r["id"], "kind": r["kind"], "name": r["name"], "company": r["company"], "emails": values(c, "email")[:2],
                    "phones": values(c, "phone")[:2], "members": len(values(c, "member"))})
    return {"total": total, "results": out}


def get(con, cid: str):
    r = con.execute("SELECT record FROM contacts WHERE id=?", (cid,)).fetchone()
    return {**json.loads(r[0]), "name": display_name(json.loads(r[0]))} if r else None


def everyone(con):
    for r in con.execute("SELECT record FROM contacts ORDER BY sort_name, name"):
        yield json.loads(r[0])


# ---- export -----------------------------------------------------------------------------
def _esc(s) -> str:
    return str(s).replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """vCard lines hold at most 75 bytes; longer ones continue on the next line after a space."""
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode("utf-8", "replace"))
        if size + n > 74:
            out.append(cur)
            cur, size = " ", 1
        cur += ch
        size += n
    return "\r\n".join(out + [cur])


PHONE_TYPES = (("mobile", "CELL"), ("business fax", "WORK,FAX"), ("home fax", "HOME,FAX"), ("fax", "FAX"), ("home", "HOME,VOICE"),
               ("business", "WORK,VOICE"), ("company", "WORK,VOICE"), ("pager", "PAGER"), ("car", "CAR"), ("primary", "PREF,VOICE"))
SHOWN = {"name_prefix", "first_name", "middle_name", "last_name", "name_suffix", "full_name", "nickname", "company", "department",
         "job_title", "email", "phone", "address", "website", "birthday", "category", "notes"}
TITLES = {"office": "Office", "profession": "Profession", "manager": "Manager", "assistant": "Assistant", "spouse": "Spouse",
          "children": "Children", "hobbies": "Hobbies", "anniversary": "Anniversary", "im": "Instant messaging", "referred_by": "Referred by",
          "government_id": "Government ID", "employee_id": "Employee ID", "customer_id": "Customer ID", "computer": "Computer",
          "location": "Location", "language": "Language", "custom": "User field", "member": "Member", "full_name": "Also known as",
          "company": "Other company", "job_title": "Other job title", "department": "Other department", "first_name": "Other first name",
          "last_name": "Other last name", "middle_name": "Other middle name", "name_prefix": "Other title", "name_suffix": "Other suffix",
          "nickname": "Other nickname", "birthday": "Other birthday", "file_as": "Filed as", "phone": "Phone", "email": "Email",
          "address": "Address", "website": "Website"}


def extra_lines(c: dict, used) -> list:
    """Every detail without a field of its own in the export format, as text for the notes. used(f) marks the others."""
    return [f"{TITLES.get(f['field'], f['field'])}{' (' + f['label'] + ')' if f.get('label') else ''}: " + f["value"].replace("\n", ", ")
            for f in c["fields"] if f["field"] not in ("notes", "category", "file_as") and not used(f)]


def as_text(c: dict) -> str:
    """All details as plain text, for a contact that was attached to an email."""
    return "\n".join(f"{TITLES.get(f['field'], f['field'].replace('_', ' ').capitalize())}{' (' + f['label'] + ')' if f.get('label') else ''}: {f['value']}"
                     for f in c["fields"] if f["field"] != "file_as")


def attachment_changed(con, store, old: str, new: str = ""):
    """A contact's attachment was renamed or moved (or deleted, when new is empty): keep its saved record right."""
    for r in con.execute("SELECT record FROM contacts WHERE id IN (SELECT msg_id FROM attachments WHERE rel_path=?)", (old,)).fetchall():
        c = json.loads(r[0])
        c["attachments"] = [{**a, "rel_path": new} if a["rel_path"] == old else a for a in c["attachments"] if new or a["rel_path"] != old]
        store.write(json_path(c["id"]), json.dumps(c, ensure_ascii=False, indent=1).encode("utf-8"))
        index_contact(con, c)


def delete(con, store, cid: str):
    """Delete one contact and its files. An attachment used by nothing else goes too."""
    from .cleanup import unused_files
    r = con.execute("SELECT rel_path, vcf_path FROM contacts WHERE id=?", (cid,)).fetchone()
    if not r:
        return False
    for rel in [r["rel_path"], r["vcf_path"], *unused_files(con, [cid])]:
        if rel:
            store.delete_if_there(rel)
    remove_from_index(con, cid)
    con.commit()
    return True


def to_vcard(items) -> str:
    cards = []
    for c in items:
        seen_single = set()

        def used(f):
            if f["field"] not in SHOWN:
                return False
            if f["field"] in ("email", "phone", "address", "website"):
                return True
            fresh = f["field"] not in seen_single
            seen_single.add(f["field"])
            return fresh
        one = lambda k: _esc(first(c, k))
        lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{c['id']}",
                 f"N:{one('last_name')};{one('first_name')};{one('middle_name')};{one('name_prefix')};{one('name_suffix')}",
                 f"FN:{_esc(display_name(c))}"]
        if first(c, "nickname"):
            lines.append("NICKNAME:" + one("nickname"))
        if first(c, "company") or first(c, "department"):
            lines.append(f"ORG:{one('company')};{one('department')}")
        if first(c, "job_title"):
            lines.append("TITLE:" + one("job_title"))
        for f in c["fields"]:
            label = f.get("label", "").lower()
            if f["field"] == "email":
                lines.append("EMAIL;TYPE=INTERNET:" + _esc(f["value"]))
            elif f["field"] == "phone":
                lines.append(f"TEL;TYPE={next((t for k, t in PHONE_TYPES if k in label), 'VOICE')}:" + _esc(f["value"]))
            elif f["field"] == "website":
                lines.append("URL:" + _esc(f["value"]))
            elif f["field"] == "address":
                p = f.get("parts") or {}
                p = p if any(p.get(k) for k in PARTS) else {"street": f["value"]}
                kind = "HOME" if "home" in label else "WORK" if "business" in label else "POSTAL"
                lines.append(f"ADR;TYPE={kind}:" + ";".join(_esc(p.get(k, "")) for k in ("po_box", "", "street", "city", "state", "zip", "country")))
        if first(c, "birthday"):
            lines.append("BDAY:" + one("birthday"))
        if values(c, "category"):
            lines.append("CATEGORIES:" + ",".join(_esc(v) for v in values(c, "category")))
        note = "\n".join(values(c, "notes") + extra_lines(c, used))
        if note:
            lines.append("NOTE:" + _esc(note))
        lines.append("END:VCARD")
        cards.append("\r\n".join(_fold(x) for x in lines))
    return "\r\n".join(cards) + "\r\n"


# The Address Book app's own field names: https://github.com/anndunkin/address-book
FLAT = ("first_name last_name company title title_prefix suffix department email_1 email_2 phone_mobile phone_work phone_home "
        "address_street address_city address_state address_zip address_country home_street home_city home_state home_zip home_country "
        "website birthday anniversary spouse children hobby assistant_name user_1 user_2 user_3 user_4 notes tags").split()
PLAIN = {"first_name": "first_name", "last_name": "last_name", "company": "company", "job_title": "title", "name_prefix": "title_prefix",
         "name_suffix": "suffix", "department": "department", "website": "website", "birthday": "birthday", "anniversary": "anniversary",
         "spouse": "spouse", "children": "children", "hobbies": "hobby", "assistant": "assistant_name"}


def flat(c: dict) -> dict:
    """One contact in the Address Book app's fields. Whatever has no field there goes into the notes."""
    out, done = {k: "" for k in FLAT}, set()

    def put(key, f):
        if out[key]:
            return False
        out[key] = f["value"]
        done.add(id(f))
        return True
    for f in c["fields"]:
        kind, label = f["field"], f.get("label", "").lower()
        if kind in PLAIN:
            put(PLAIN[kind], f)
        elif kind == "email":
            put("email_1", f) or put("email_2", f)
        elif kind == "phone" and "fax" not in label:
            spots = [k for word, k in (("mobile", "phone_mobile"), ("business", "phone_work"), ("home", "phone_home")) if word in label]
            for k in spots:
                if put(k, f):
                    break
        elif kind == "address":
            parts = f.get("parts") or {"street": f["value"]}
            for side, word in (("home", "home"), ("address", "")):
                if word in label and not any(out[f"{side}_{k}"] for k in PARTS[:5]):
                    street = "\n".join(x for x in (parts.get("street"), parts.get("po_box")) if x)
                    out.update({f"{side}_{k}": street if k == "street" else parts.get(k, "") for k in PARTS[:5]})
                    done.add(id(f))
                    break
        elif kind == "custom" and f.get("label", "")[-1:] in "1234":
            put("user_" + f["label"][-1], f)
    if not out["first_name"] and not out["last_name"]:
        name = display_name(c)
        if c["kind"] == "group" or name != first(c, "full_name"):
            out["first_name"] = "" if name in (out["company"], out["email_1"]) else name
        else:
            from .addressbook import split_name
            out["first_name"], out["last_name"] = split_name(name)
    shown = f"{out['first_name']} {out['last_name']}".strip().lower()
    for f in c["fields"]:
        if f["field"] == "full_name" and (f["value"].lower() == shown or f["value"] == display_name(c)):
            done.add(id(f))
    out["notes"] = "\n".join(values(c, "notes") + extra_lines(c, lambda f: id(f) in done))
    out["tags"] = ", ".join(["email-archive", *(["group"] if c["kind"] == "group" else []), *(v.replace(",", " ") for v in values(c, "category"))])
    return out


def to_csv(items) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FLAT, lineterminator="\r\n")
    w.writeheader()
    for c in items:
        # a leading = + - @ would run as a formula in a spreadsheet; a plain phone number is harmless and stays as it is
        w.writerow({k: ("'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"\+[\d\s().x-]+", v) else v) for k, v in flat(c).items()})
    return "\ufeff" + buf.getvalue()


def to_json(items) -> str:
    return json.dumps([flat(c) for c in items], indent=2, ensure_ascii=False)

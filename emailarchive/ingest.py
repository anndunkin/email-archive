import datetime as dt
import hashlib
from pathlib import Path

from . import extract
from .pst_reader import RawMessage, read_pst
from .store import Store


def message_key(m: RawMessage) -> str:
    if m.message_id:
        return "mid:" + m.message_id.lower()
    h = hashlib.sha256("|".join([m.date, m.sender_email or m.sender_name, m.subject, m.body[:4000]]).encode("utf-8", "replace"))
    return "hash:" + h.hexdigest()


def msg_id_for(m: RawMessage) -> str:
    return hashlib.sha256(message_key(m).encode("utf-8", "replace")).hexdigest()[:32]


def ingest_pst(con, store: Store, pst_path, my_addresses=(), progress=None) -> dict:
    pst_path = str(pst_path)
    mine = {a.lower() for a in my_addresses}
    total = added = dup = attached = 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    cur = con.execute("INSERT INTO sources(path, imported_at, total, added, duplicates) VALUES (?,?,0,0,0)", (pst_path, now))
    source_id = cur.lastrowid
    for m in read_pst(pst_path):
        total += 1
        mid = msg_id_for(m)
        if con.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone():
            dup += 1
            continue
        atts = []
        for a in m.attachments:
            rel, digest = store.write_attachment(a.name, a.data)
            atts.append({"orig_name": a.name, "rel_path": rel, "size": len(a.data), "sha256": digest})
        attached += len(atts)
        is_mine = int(m.sender_email in mine) if m.sender_email else 0
        record = {"id": mid, "message_id": m.message_id, "subject": m.subject, "sender_name": m.sender_name,
                  "sender_email": m.sender_email, "date": m.date, "folder": m.folder, "body": m.body,
                  "recipients": [{"kind": k, "name": n, "email": e} for k, n, e in m.recipients],
                  "attachments": atts, "is_mine": is_mine, "source": Path(pst_path).name}
        rel = store.write_message(mid, m.date[:4], record)
        index_record(con, record, rel, source_id)
        added += 1
        if progress:
            progress(total)
    con.execute("UPDATE sources SET total=?, added=?, duplicates=? WHERE id=?", (total, added, dup, source_id))
    con.commit()
    return {"source_id": source_id, "total": total, "added": added, "duplicates": dup, "attachments": attached}


def index_record(con, r: dict, rel_path: str, source_id=None):
    """Insert one stored message record into the index (used by ingest and rebuild)."""
    con.execute("INSERT OR REPLACE INTO messages(id,message_id,subject,sender_name,sender_email,date,folder,body,"
                "has_attachments,is_mine,source_id,rel_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["message_id"], r["subject"], r["sender_name"], r["sender_email"], r["date"], r["folder"],
                 r["body"], int(bool(r["attachments"])), r.get("is_mine", 0), source_id, rel_path))
    con.execute("DELETE FROM msg_fts WHERE msg_id=?", (r["id"],))
    con.execute("INSERT INTO msg_fts(msg_id,subject,sender,body) VALUES (?,?,?,?)",
                (r["id"], r["subject"], f'{r["sender_name"]} {r["sender_email"]}', r["body"]))
    con.execute("DELETE FROM recipients WHERE msg_id=?", (r["id"],))
    con.execute("DELETE FROM attachments WHERE msg_id=?", (r["id"],))
    for x in r["recipients"]:
        con.execute("INSERT INTO recipients VALUES (?,?,?,?)", (r["id"], x["kind"], x["name"], x["email"]))
    for a in r["attachments"]:
        con.execute("INSERT INTO attachments(msg_id,orig_name,rel_path,size,sha256) VALUES (?,?,?,?,?)",
                    (r["id"], a["orig_name"], a["rel_path"], a["size"], a["sha256"]))
    # address collection (no duplicates: email is the primary key)
    people = [(r["sender_name"], r["sender_email"])] + [(x["name"], x["email"]) for x in r["recipients"]]
    for name, addr in people:
        if addr and "@" in addr:
            add_address(con, addr, name, r["date"])
    for addr in extract.find_emails(r["body"]):
        add_address(con, addr, "", r["date"])
    for p in extract.find_postal(r["body"]):
        s = f'{p["street"]}, {p["city"]}, {p["state"]} {p["zip"]}'
        con.execute("INSERT OR IGNORE INTO postal(address, msg_id) VALUES (?,?)", (s, r["id"]))


def add_address(con, email, name, date):
    email = email.lower().strip()
    row = con.execute("SELECT name FROM addresses WHERE email=?", (email,)).fetchone()
    if row is None:
        con.execute("INSERT INTO addresses(email,name,first_seen,count) VALUES (?,?,?,1)", (email, name or "", date))
    else:
        con.execute("UPDATE addresses SET count=count+1, name=CASE WHEN name='' THEN ? ELSE name END WHERE email=?",
                    (name or "", email))

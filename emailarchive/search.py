import re


def _fts_query(q: str) -> str:
    """Turn free text into a safe FTS5 query (every term quoted, prefix match on the last)."""
    terms = re.findall(r"[\w@.\-]+", q, flags=re.UNICODE)
    if not terms:
        return ""
    parts = ['"' + t.replace('"', '') + '"' for t in terms]
    parts[-1] += "*"
    return " ".join(parts)


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def attachments_for(con, ids) -> dict:
    """{message id: [attachment, ...]} for a list of messages."""
    out, ids = {}, list(ids)
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        marks = ",".join("?" * len(part))
        for r in con.execute(f"SELECT msg_id, orig_name, rel_path, size FROM attachments WHERE msg_id IN ({marks}) ORDER BY id", part):  # nosec B608 - only placeholders
            out.setdefault(r["msg_id"], []).append({k: r[k] for k in ("orig_name", "rel_path", "size")})
    return out


def search(con, q="", sender="", date_from="", date_to="", has_attachment=False, limit=50, offset=0, attachment_name="", kind=""):
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where, args = [], []
    base = "SELECT m.id, m.subject, m.sender_name, m.sender_email, m.date, m.folder, m.has_attachments, m.attached_only, "
    fq = _fts_query(q)
    if fq:
        sql = base + "snippet(msg_fts, 3, '[', ']', '…', 12) AS snippet FROM msg_fts JOIN messages m ON m.id = msg_fts.msg_id"
        where.append("msg_fts MATCH ?")
        args.append(fq)
    else:
        sql = base + "substr(m.body,1,160) AS snippet FROM messages m"
    if sender:
        where.append("(m.sender_email LIKE ? ESCAPE '\\' OR m.sender_name LIKE ? ESCAPE '\\')")
        args += [_like(sender)] * 2
    if date_from:
        where.append("m.date >= ?"); args.append(date_from)
    if date_to:
        where.append("m.date <= ?"); args.append(date_to + "~")
    if has_attachment:
        where.append("m.has_attachments=1")
    if attachment_name:
        where.append("m.id IN (SELECT msg_id FROM attachments WHERE orig_name LIKE ? ESCAPE '\\')")
        args.append(_like(attachment_name))
    if kind == "email":
        where.append("m.id NOT IN (SELECT msg_id FROM item_kinds)")
    elif kind:
        where.append("m.id IN (SELECT msg_id FROM item_kinds WHERE kind=?)")
        args.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    count_sql = "SELECT COUNT(*) FROM (" + sql + ")"  # nosec B608 - fragments are constants; values are bound
    total = con.execute(count_sql, args).fetchone()[0]
    sql += " ORDER BY m.date DESC LIMIT ? OFFSET ?"
    rows = [dict(r) for r in con.execute(sql, args + [limit, offset])]
    att = attachments_for(con, [r["id"] for r in rows])
    for r in rows:
        r["attachments"] = att.get(r["id"], [])
        found = con.execute("SELECT kind FROM item_kinds WHERE msg_id=?", (r["id"],)).fetchone()
        r["kind"] = found[0] if found else "email"
    return {"total": total, "results": rows}

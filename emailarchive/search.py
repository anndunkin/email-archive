import re


def _fts_query(q: str) -> str:
    """Turn free text into a safe FTS5 query (every term quoted, prefix match on the last)."""
    terms = re.findall(r"[\w@.\-]+", q, flags=re.UNICODE)
    if not terms:
        return ""
    parts = ['"' + t.replace('"', '') + '"' for t in terms]
    parts[-1] += "*"
    return " ".join(parts)


def search(con, q="", sender="", date_from="", date_to="", has_attachment=False, limit=50, offset=0):
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where, args = [], []
    base = "SELECT m.id, m.subject, m.sender_name, m.sender_email, m.date, m.folder, m.has_attachments, "
    fq = _fts_query(q)
    if fq:
        sql = base + "snippet(msg_fts, 3, '[', ']', '…', 12) AS snippet FROM msg_fts JOIN messages m ON m.id = msg_fts.msg_id"
        where.append("msg_fts MATCH ?")
        args.append(fq)
    else:
        sql = base + "substr(m.body,1,160) AS snippet FROM messages m"
    if sender:
        where.append("(m.sender_email LIKE ? ESCAPE '\\' OR m.sender_name LIKE ? ESCAPE '\\')")
        like = "%" + sender.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        args += [like, like]
    if date_from:
        where.append("m.date >= ?"); args.append(date_from)
    if date_to:
        where.append("m.date <= ?"); args.append(date_to + "~")
    if has_attachment:
        where.append("m.has_attachments=1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    count_sql = "SELECT COUNT(*) FROM (" + sql + ")"  # nosec B608 - fragments are constants; values are bound
    total = con.execute(count_sql, args).fetchone()[0]
    sql += " ORDER BY m.date DESC LIMIT ? OFFSET ?"
    rows = [dict(r) for r in con.execute(sql, args + [limit, offset])]
    return {"total": total, "results": rows}

"""Human-readable copy of each message: a plain text file named by date and subject, so the archive can be
browsed and opened in any program. The full machine record (JSON) is kept separately in _data/."""
import re

from .store import safe_filename

_SPACE = re.compile(r"\s+")


def _stamp(date: str):
    """('2010', '03', '2010-03-04 1530') from an ISO date, or ('unknown', '', 'undated')."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", date or "")
    if m:
        y, mo, d, h, mi = m.groups()
        return y, mo, f"{y}-{mo}-{d} {h}{mi}"
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", date or "")
    if m:
        y, mo, d = m.groups()
        return y, mo, f"{y}-{mo}-{d}"
    return "unknown", "", "undated"


def json_path(msg_id: str, date: str) -> str:
    return f"_data/{_stamp(date)[0]}/{msg_id}.json"


def readable_path(record: dict) -> str:
    year, month, stamp = _stamp(record.get("date", ""))
    subject = _SPACE.sub(" ", record.get("subject") or "").strip() or "(no subject)"
    subject = safe_filename(subject, "(no subject)")[:70].strip(" .") or "(no subject)"
    folder = f"messages/{year}/{month}" if month else f"messages/{year}"
    return f"{folder}/{stamp} - {subject} - {record['id'][:8]}.txt"


def _people(rs, kind):
    return ", ".join(f'{r["name"]} <{r["email"]}>' if r.get("name") and r.get("email") else (r.get("email") or r.get("name") or "")
                     for r in rs if r["kind"] == kind)


def render_text(record: dict) -> bytes:
    sender = record.get("sender_email", "")
    if record.get("sender_name"):
        sender = f'{record["sender_name"]} <{sender}>' if sender else record["sender_name"]
    lines = [f'Subject: {record.get("subject") or "(no subject)"}', f"From: {sender}",
             f'To: {_people(record["recipients"], "to")}']
    cc = _people(record["recipients"], "cc")
    if cc:
        lines.append(f"Cc: {cc}")
    lines += [f'Date: {record.get("date") or "unknown"}', f'Folder: {record.get("folder") or "/"}']
    if record.get("attachments"):
        lines.append("Attachments:")
        lines += [f'  - {a["orig_name"]} ({a["size"]} bytes) saved as {a["rel_path"]}' for a in record["attachments"]]
    if record.get("embedded_messages"):
        lines.append("Embedded messages (not extractable; they remain in the original .pst):")
        lines += [f"  - {n}" for n in record["embedded_messages"]]
    lines += [f'Source file: {record.get("source", "")}', "-" * 60, "", record.get("body") or ""]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")

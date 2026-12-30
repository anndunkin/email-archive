"""Readable copy of each message: an HTML page named by date and subject, showing the email as it was written
(fonts, colours, tables, inline images) with its header and attachment links. It opens in any browser; scripts and
remote content are blocked. The full machine record (JSON) is kept separately in _data/."""
import html
import re
from urllib.parse import quote

from .kinds import LABELS, kind_of
from .store import safe_filename

_SPACE = re.compile(r"\s+")
VIEW_CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'self'")
PAGE_CSS = ("body{font-family:Segoe UI,Arial,sans-serif;font-size:14px;margin:0;color:#1d2433}"
            ".hdr{background:#f3f5f8;border-bottom:1px solid #d5d9e0;padding:10px 14px}"
            ".hdr h1{font-size:18px;margin:0 0 6px}.hdr div{margin:2px 0}.hdr b{display:inline-block;min-width:4.5em}"
            ".att a{margin-right:12px}.body{padding:14px}.note{color:#6b7280;font-size:12px;padding:0 14px 10px}"
            "pre.plain{white-space:pre-wrap;word-wrap:break-word;font:inherit;margin:0}")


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
    return f"{folder}/{stamp} - {subject} - {record['id'][:8]}.html"


def _people(rs, kind):
    return ", ".join(f'{r["name"]} <{r["email"]}>' if r.get("name") and r.get("email") else (r.get("email") or r.get("name") or "")
                     for r in rs if r["kind"] == kind)


def _blank_note(record: dict) -> str:
    if any((a.get("orig_name") or "").lower().endswith(".p7m") for a in record.get("attachments") or []):
        return '<p style="color:#6b7280">This email is encrypted. Its text cannot be read without the key that it was sent with.</p>'
    kind = {"calendar": "calendar entry", "tasks": "task", "journal": "journal entry", "contacts": "contact"}.get(
        (record.get("folder") or "").rsplit("/", 1)[-1].lower(), LABELS[kind_of(record.get("message_class", ""))])
    return f'<p style="color:#6b7280">No text was found in this {kind} when it was imported.</p>'


def body_html(record: dict) -> str:
    markup = record.get("body_html") or ""
    if not (record.get("body") or "").strip() and "<img" not in markup and \
            not html.unescape(re.sub(r"(?is)<style.*?</style>|<[^>]+>", "", markup)).strip():
        return _blank_note(record)
    if markup:
        return markup
    return f'<pre class="plain">{html.escape(record.get("body") or "")}</pre>'


def render_page(record: dict, link_prefix=None, links: bool = True) -> str:
    """The full HTML page. link_prefix is the relative path from the page to the archive root (for the saved
    file); the in-app viewer passes links=False because attachments are opened by the app."""
    e = html.escape
    sender = record.get("sender_email", "")
    if record.get("sender_name"):
        sender = f'{record["sender_name"]} <{sender}>' if sender else record["sender_name"]
    rows = [("Subject", record.get("subject") or "(no subject)"), ("From", sender),
            ("To", _people(record["recipients"], "to"))]
    if _people(record["recipients"], "cc"):
        rows.append(("Cc", _people(record["recipients"], "cc")))
    rows += [("Date", (record.get("date") or "unknown") + (" (approximate)" if record.get("date_approximate") else "")), ("Folder", record.get("folder") or "/")]
    head = "".join(f"<div><b>{k}:</b> {e(v)}</div>" for k, v in rows[1:])
    att = ""
    if links and record.get("attachments"):  # the app shows its own clickable list above the message
        items = []
        for a in record["attachments"]:
            label = f'{e(a["orig_name"])} ({a["size"]:,} bytes)'
            if links and link_prefix is not None:
                items.append(f'<a href="{e(link_prefix + quote(a["rel_path"]))}">{label}</a>')
            else:
                items.append(f"<span>{label}</span>")
        att = f'<div class="att"><b>Attachments:</b> {" ".join(items)}</div>'
    emb = ""
    link = lambda x: f'<a href="{e(link_prefix + quote(x["path"]))}">{e(x["name"])}</a>' if link_prefix is not None and x.get("path") else e(x["name"])
    if links and record.get("attached_emails"):  # the app shows its own links
        emb += '<div class="att"><b>Attached emails:</b> ' + " ".join(link(x) for x in record["attached_emails"]) + "</div>"
    if links and record.get("web_links"):
        emb += '<div class="att"><b>Files that were kept online:</b> ' + " ".join(
            f'<a href="{e(x["url"])}" rel="noopener noreferrer">{e(x["name"])}</a>' if re.match(r"(?i)https?://", x["url"])
            else e(f'{x["name"]} ({x["url"]})') for x in record["web_links"]) + "</div>"
    if links and record.get("attached_to"):
        emb += '<div class="att"><b>Attached to:</b> ' + " ".join(link(x) for x in record["attached_to"]) + "</div>"
    if record.get("embedded_messages"):
        emb += ("<div><b>Attached emails that could not be read:</b> " + e(", ".join(record["embedded_messages"])) + "</div>")
    if record.get("problems"):
        emb += "<div><b>Damaged:</b> some parts of this item could not be read from the Outlook file.</div>"
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{VIEW_CSP.replace("frame-ancestors 'self'", "").rstrip("; ")}">'
            f'<title>{e(record.get("subject") or "(no subject)")}</title><style>{PAGE_CSS}</style></head><body>'
            f'<div class="hdr"><h1>{e(rows[0][1])}</h1>{head}{att}{emb}</div><div class="body">{body_html(record)}</div>'
            f'<div class="note">Archived copy. Scripts and remote images were removed.</div></body></html>')


def render_file(record: dict) -> bytes:
    depth = readable_path(record).count("/")
    return render_page(record, "../" * depth).encode("utf-8")

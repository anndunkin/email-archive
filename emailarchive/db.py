import re
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, path TEXT, imported_at TEXT,
  total INTEGER, added INTEGER, duplicates INTEGER, name TEXT, size INTEGER, sha256 TEXT, status TEXT,
  reader INTEGER, contacts INTEGER, damaged INTEGER, damaged_list TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY,            -- content hash, also the stored file name
  message_id TEXT, subject TEXT, sender_name TEXT, sender_email TEXT,
  date TEXT, folder TEXT, body TEXT, has_attachments INTEGER DEFAULT 0,
  is_mine INTEGER DEFAULT 0, source_id INTEGER, rel_path TEXT, readable_path TEXT, body_html TEXT,
  attached_only INTEGER DEFAULT 0,  -- 1 = known only as an attachment of another email
  date_approximate INTEGER DEFAULT 0);  -- 1 = the email had no date, this is the date of its file
CREATE INDEX IF NOT EXISTS idx_msg_date ON messages(date);
CREATE TABLE IF NOT EXISTS recipients(msg_id TEXT, kind TEXT, name TEXT, email TEXT);
CREATE INDEX IF NOT EXISTS idx_rec_msg ON recipients(msg_id);
CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY, msg_id TEXT, orig_name TEXT,
  rel_path TEXT, size INTEGER, sha256 TEXT);
CREATE INDEX IF NOT EXISTS idx_att_msg ON attachments(msg_id);
CREATE TABLE IF NOT EXISTS addresses(email TEXT PRIMARY KEY, name TEXT, first_seen TEXT, count INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS postal(id INTEGER PRIMARY KEY, address TEXT UNIQUE, msg_id TEXT);
CREATE TABLE IF NOT EXISTS attached_emails(parent_id TEXT, child_id TEXT, name TEXT, pos INTEGER);
CREATE INDEX IF NOT EXISTS idx_emb_parent ON attached_emails(parent_id);
CREATE INDEX IF NOT EXISTS idx_emb_child ON attached_emails(child_id);
CREATE TABLE IF NOT EXISTS contacts(id TEXT PRIMARY KEY, kind TEXT, name TEXT, sort_name TEXT, company TEXT,
  search TEXT, record TEXT, rel_path TEXT, vcf_path TEXT);
CREATE TABLE IF NOT EXISTS item_kinds(msg_id TEXT PRIMARY KEY, kind TEXT);  -- only what is not an email: note, chat, journal
CREATE TABLE IF NOT EXISTS web_links(msg_id TEXT, name TEXT, url TEXT, pos INTEGER);  -- attachments that were files kept online
CREATE INDEX IF NOT EXISTS idx_link_msg ON web_links(msg_id);
-- emails that were deleted on purpose: importing a file again does not bring them back
CREATE TABLE IF NOT EXISTS deleted(id TEXT PRIMARY KEY, subject TEXT, date TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(msg_id UNINDEXED, subject, sender, body);
"""


SCHEMA_VERSION = 3  # 3 = 0.7.0: messages carry the original HTML


def _reset_if_old(path: Path):
    """An index made before 0.7 has no original HTML and points at the old file layout. It is renamed (kept as a
    backup, never read again) and a fresh one is started, so the PST files can be imported again."""
    if not path.exists():
        return
    old = sqlite3.connect(str(path))
    try:
        version = old.execute("PRAGMA user_version").fetchone()[0]
        try:
            used = old.execute("SELECT (SELECT COUNT(*) FROM messages) + (SELECT COUNT(*) FROM sources)").fetchone()[0]
        except sqlite3.Error:
            used = 0
    finally:
        old.close()
    if version >= SCHEMA_VERSION or not used:
        return
    backup = path.with_name(path.name + ".before-0.7")
    n = 1
    while backup.exists():
        n += 1
        backup = path.with_name(f"{path.name}.before-0.7-{n}")
    path.rename(backup)
    for ext in ("-wal", "-shm"):
        side = path.with_name(path.name + ext)
        if side.exists():
            side.unlink()
    path.with_name("index-reset-notice.txt").write_text(
        f"The search index from an earlier version was replaced. The old one was kept as {backup.name}.", encoding="utf-8")


def wait(fn, seconds: float = 600):
    """Run fn, and try again while another program or window is using the database."""
    end = time.monotonic() + seconds
    while True:
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not re.search("locked|busy", str(exc)) or time.monotonic() > end:
                raise
            time.sleep(0.5)


def begin(con):
    """Start writing. Nothing has changed yet, so waiting for our turn here is safe."""
    if not con.in_transaction:
        wait(lambda: con.execute("BEGIN IMMEDIATE"))


def connect(path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _reset_if_old(Path(path))
    con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    wait(lambda: _prepare(con))
    return con


def _prepare(con):
    """Create or complete the tables. When there is nothing to do nothing is written, so opening the database never gets
    in the way of an import."""
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sources)")}
    for col, typ in (("name", "TEXT"), ("size", "INTEGER"), ("sha256", "TEXT"), ("status", "TEXT"),
                     ("reader", "INTEGER"), ("contacts", "INTEGER"), ("damaged", "INTEGER"), ("damaged_list", "TEXT")):
        if col not in cols:
            con.execute(f"ALTER TABLE sources ADD COLUMN {col} {typ}")  # nosec B608 - fixed column names
    mcols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
    for col, typ in (("readable_path", "TEXT"), ("body_html", "TEXT"), ("attached_only", "INTEGER DEFAULT 0"),
                     ("date_approximate", "INTEGER DEFAULT 0")):
        if col not in mcols:
            con.execute(f"ALTER TABLE messages ADD COLUMN {col} {typ}")  # nosec B608 - fixed column names
    con.execute("CREATE INDEX IF NOT EXISTS idx_att_path ON attachments(rel_path)")
    # which email a saved file belongs to is looked up for whole folders at a time (Files tab)
    con.execute("CREATE INDEX IF NOT EXISTS idx_msg_readable ON messages(readable_path)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_msg_rel ON messages(rel_path)")
    if con.execute("SELECT 1 FROM sources WHERE status IS NULL OR name IS NULL LIMIT 1").fetchone():
        con.execute("UPDATE sources SET status='complete' WHERE status IS NULL")
        con.execute("UPDATE sources SET name = path WHERE name IS NULL")
    if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")  # nosec B608 - constant
    con.commit()

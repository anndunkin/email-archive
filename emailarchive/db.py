import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, path TEXT, imported_at TEXT,
  total INTEGER, added INTEGER, duplicates INTEGER, name TEXT, size INTEGER, sha256 TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY,            -- content hash, also the stored file name
  message_id TEXT, subject TEXT, sender_name TEXT, sender_email TEXT,
  date TEXT, folder TEXT, body TEXT, has_attachments INTEGER DEFAULT 0,
  is_mine INTEGER DEFAULT 0, source_id INTEGER, rel_path TEXT);
CREATE INDEX IF NOT EXISTS idx_msg_date ON messages(date);
CREATE TABLE IF NOT EXISTS recipients(msg_id TEXT, kind TEXT, name TEXT, email TEXT);
CREATE INDEX IF NOT EXISTS idx_rec_msg ON recipients(msg_id);
CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY, msg_id TEXT, orig_name TEXT,
  rel_path TEXT, size INTEGER, sha256 TEXT);
CREATE INDEX IF NOT EXISTS idx_att_msg ON attachments(msg_id);
CREATE TABLE IF NOT EXISTS addresses(email TEXT PRIMARY KEY, name TEXT, first_seen TEXT, count INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS postal(id INTEGER PRIMARY KEY, address TEXT UNIQUE, msg_id TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(msg_id UNINDEXED, subject, sender, body);
"""


def connect(path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sources)")}
    for col, typ in (("name", "TEXT"), ("size", "INTEGER"), ("sha256", "TEXT"), ("status", "TEXT")):
        if col not in cols:  # upgrade from 0.1.0
            con.execute(f"ALTER TABLE sources ADD COLUMN {col} {typ}")  # nosec B608 - fixed column names
    if "readable_path" not in {r[1] for r in con.execute("PRAGMA table_info(messages)")}:  # upgrade from 0.5.x
        con.execute("ALTER TABLE messages ADD COLUMN readable_path TEXT")
    con.execute("UPDATE sources SET status='complete' WHERE status IS NULL")
    con.execute("UPDATE sources SET name = path WHERE name IS NULL")
    con.commit()
    return con

import importlib.util
import json
from pathlib import Path

from emailarchive import db, ingest, pst_reader
from emailarchive.pst_reader import RawAttachment, RawMessage
from emailarchive.store import Store

spec = importlib.util.spec_from_file_location("rce", Path(__file__).parent.parent / "tools" / "remove_calendar_and_tasks.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def _msg(subject, cls, atts=(), body="", **k):
    return RawMessage("/Calendar", subject, "", "", "2001-02-03T04:05:00", "", body=body, attachments=list(atts), message_class=cls, **k)


ITEMS = [_msg("plain", "IPM.Appointment", body="call bob@example.test"), _msg("file", "IPM.Appointment", [RawAttachment("a.txt", b"x")]),
         _msg("mail inside", "IPM.Appointment", [RawAttachment("Fwd", b"", embedded=True)]),
         _msg("invite", "IPM.Schedule.Meeting.Request", body="bob@example.test amy@example.test"), _msg("task", "IPM.Task"), _msg("task file", "IPM.Task", [RawAttachment("t.txt", b"y")]), _msg("task mail", "IPM.TaskRequest"), _msg("note", "IPM.Note")]


def _ingest(monkeypatch, tmp_path, items):
    pst = tmp_path / "x.pst"
    pst.write_bytes(b"x")
    con = db.connect(tmp_path / "cfg" / "index.db")
    for mod in (ingest, tool):
        monkeypatch.setattr(mod, "read_pst", lambda p: iter(items))
    return con, pst, Store(tmp_path / "nas")


def test_import_skips_only_plain_calendar_entries_and_tasks(monkeypatch, tmp_path):
    con, pst, store = _ingest(monkeypatch, tmp_path, ITEMS)
    r = ingest.ingest_pst(con, store, pst)
    assert (r["total"], r["added"], r["skipped"]) == (8, 6, 2)
    assert not {"plain", "task"} & {x[0] for x in con.execute("SELECT subject FROM messages")}


def test_recurrence_changes_are_not_attachments():
    f = pst_reader._is_recurrence_change
    five, u = b"\5\0\0\0", lambda s: s.encode("utf-16-le")
    assert f({0x3705: five, 0x7FFE: b"\1", 0x3001: u("Lunch")}) and f({0x3705: five, 0x7FFD: b"\2\0\0\0"})
    assert f({0x3705: five}) and f({0x3705: five, 0x3001: u("Untitled")})
    assert not f({0x3705: five, 0x3707: u("Agenda")}) and not f({0x3705: five, 0x3001: u("Agenda")})
    assert not f({0x3705: b"\1\0\0\0"}) and not f({0x3705: b"\6\0\0\0"})


def test_removal_tool(monkeypatch, tmp_path):
    con, pst, store = _ingest(monkeypatch, tmp_path, ITEMS)
    with monkeypatch.context() as m:
        m.setattr(RawMessage, "is_left_out", False)  # as versions before 0.9.0 did
        ingest.ingest_pst(con, store, pst)
    files = lambda: sum(p.is_file() for p in (tmp_path / "nas").rglob("*"))
    before = files()
    p = tool.plan(con, pst)
    assert {con.execute("SELECT subject FROM messages WHERE id=?", (r["id"],)).fetchone()[0] for r in p["remove"]} == {"plain", "task"}
    assert p["kept_with_attachment"] == 3 and files() == before
    tool.apply(con, tmp_path / "nas", p["remove"], lambda s: None)
    assert files() == before - 4 and con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 6
    assert con.execute("SELECT COUNT(*) FROM msg_fts").fetchone()[0] == 6
    assert dict(con.execute("SELECT email, count FROM addresses").fetchall()) == {"bob@example.test": 1, "amy@example.test": 1}
    assert tool.plan(con, pst)["remove"] == []

"""Recipients in Outlook files from before 2003, which hold plain text instead of UTF-16."""
import json
from types import SimpleNamespace as NS

import pytest

from emailarchive import msg_reader
from emailarchive.pst_reader import _recipients, was_misread
from .test_attached_emails import one
from .test_contacts import box  # noqa: F401 - box is a fixture
from .test_copies import LONG, sent
from .test_msg_files import person


def item(*sets):
    return NS(recipients=NS(number_of_record_sets=len(sets), get_record_set=lambda i: NS(entries=sets[i])))


def wrong(text):
    return text.encode("cp1252").decode("utf-16-le", "replace").rstrip("\x00")


def test_plain_and_utf16_text_are_both_read():
    entry = lambda k, t, d: NS(entry_type=k, value_type=t, data=d)  # noqa: E731
    old = [entry(0x3001, 0x1E, b"Ren\xe9e Doe\0"), entry(0x39FE, 0x1E, b"Renee@X.org"), entry(0x0C15, 3, b"\2\0\0\0")]
    new = [entry(0x3001, 0x1F, "Bob \u674e".encode("utf-16-le")), entry(0x3003, 0x1F, "bob@x.org".encode("utf-16-le"))]
    assert _recipients(item(old, new)) == [("cc", "Ren\xe9e Doe", "renee@x.org"), ("to", "Bob \u674e", "bob@x.org")]


def test_plain_text_of_a_msg_file_is_read():
    s = person("", "")
    s["__substg1.0_3001001E"], s["__substg1.0_39FE001E"] = b"Ann Lee", b"ann@x.org"
    for k in ("__substg1.0_3001001F", "__substg1.0_39FE001F"):
        del s[k]
    entries = msg_reader.RecordSet(s, 8, "cp1252").entries
    assert _recipients(item(entries)) == [("to", "Ann Lee", "ann@x.org")]


@pytest.mark.parametrize("name", ["Ann Dunkin", "Art Doucet!", "Ren\xe9e Doe"])
def test_misread_names_are_recognised(name):
    assert was_misread(wrong(name), name)
    assert not was_misread(name, name) and not was_misread("\u674e\u660e", name) and not was_misread("", name)


@pytest.mark.parametrize("date", ["1999-05-06T07:08:00", "1999-05-06T07:08:09"])
@pytest.mark.parametrize("mid", ["", "<a@x>"])
def test_importing_again_corrects_the_recipients(box, date, mid):
    real = [("to", "Ann Dunkin", "ann@x.org"), ("cc", "Bob Lee", "")]
    box([sent(date=date, mid=mid, recipients=[(k, wrong(n), wrong(e)) for k, n, e in real])])
    r = box([sent(date=date, mid=mid, recipients=real)])
    assert (r["added"], r["duplicates"], r["completed"]) == (0, 1, 1)
    assert [tuple(x) for x in box.con.execute("SELECT kind, name, email FROM recipients")] == real
    record = json.loads((box.root / one(box.con, "SELECT rel_path FROM messages")).read_text("utf-8"))
    assert [x["name"] for x in record["recipients"]] == ["Ann Dunkin", "Bob Lee"]
    assert "Ann Dunkin" in (box.root / one(box.con, "SELECT readable_path FROM messages")).read_text("utf-8")
    assert one(box.con, "SELECT name FROM addresses WHERE email='ann@x.org'") == "Ann Dunkin"
    assert box([sent(date=date, mid=mid, recipients=real)])["completed"] == 0


def test_other_recipients_are_left_alone(box):
    box([sent(mid="<a@x>", recipients=[("to", "\u674e\u660e", "li@x.org")])])
    assert box([sent(mid="<a@x>", recipients=[("to", "Li Ming", "li@x.org")], body=LONG)])["completed"] == 0
    assert one(box.con, "SELECT name FROM recipients") == "\u674e\u660e"

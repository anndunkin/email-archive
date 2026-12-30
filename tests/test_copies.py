import os
import shutil

from emailarchive import cleanup
from emailarchive.pst_reader import RawAttachment, RawMessage, is_shared, read_pst
from .conftest import FX
from .test_attached_emails import one
from .test_contacts import box  # noqa: F401 - box is a fixture

LONG = " ".join(f"word{n}" for n in range(60))


def sent(subject="Plan", date="2018-05-06T07:08:09", body=LONG, folder="/Sent Items", files=(), sender="Ann", cls="IPM.Note", mid="", **k):
    return RawMessage(folder, subject, sender, "", date, mid, body=body, attachments=list(files), message_class=cls, **k)


def test_a_sent_email_without_message_id_is_recognised_in_another_file(box):
    box([sent()])
    r = box([sent(date="2018-05-06T07:08:10.400000", body=LONG + " extra", files=[RawAttachment("a.txt", b"a")])])
    assert (r["added"], r["duplicates"], r["completed"]) == (0, 1, 1)
    assert one(box.con, "SELECT COUNT(*) FROM attachments") == 1


def test_the_same_email_twice_in_one_file_is_saved_once(box):
    r = box([sent(), sent(date="2018-05-06T07:08:10")])
    assert (r["added"], r["duplicates"]) == (1, 1)


def test_other_emails_are_not_taken_for_copies(box):
    box([sent()])
    others = [sent(date="2018-05-06T07:09:09"), sent(date="2018-05-06T08:08:09"), sent(subject="Plan B"), sent(body="Yes"), sent(sender="Bob"),
              sent(date="2018-05-06T07:09:30", body="Thanks. " * 60 + LONG), sent(mid="<own@x>"), sent(date="")]
    r = box(others)
    assert (r["added"], r["duplicates"]) == (len(others), 0)


def test_an_invitation_and_its_calendar_entry_are_two_things(box):
    f = [RawAttachment("agenda.txt", b"agenda")]
    box([sent(folder="/Calendar", cls="IPM.Appointment", files=f)])
    assert box([sent(date="2018-05-06T07:08:11", cls="IPM.Schedule.Meeting.Request", files=f)])["added"] == 1
    assert box([sent(date="2018-05-06T07:08:10", folder="/x/Calendar", cls="IPM.Appointment", files=f)])["duplicates"] == 1


def test_a_copy_that_is_named_or_written_slightly_differently_is_recognised(box):
    box([sent(), sent("Copy: Lunch", folder="/Calendar EPA/Calendar", cls="IPM.Appointment", files=[RawAttachment("a.txt", b"a")])])
    r = box([sent(date="2018-05-06T07:08:10", body=LONG + " From: Bob " + "older text " * 40),  # one copy lacks the older email
             sent("Lunch", "2018-05-06T07:08:10", folder="/Calendar", cls="IPM.Appointment", files=[RawAttachment("a.txt", b"a")])])
    assert (r["added"], r["duplicates"]) == (0, 2)


def test_emails_sent_within_one_minute_are_all_kept(box):
    """Many sent emails have a time without seconds, so all of these seem to be sent at the same moment."""
    at, to = "2019-10-03T18:05:00", lambda name: [("to", name, name.lower() + "@x.org")]
    first = sent("RE: Plan", at, "Yes, go ahead. " + LONG, recipients=to("Bob"))
    others = [sent("FW: Plan", at, "Yes, go ahead. " + LONG, recipients=to("Bob")), sent("RE: Plan", at, "No, please wait. " + LONG, recipients=to("Bob")),
              sent("RE: Plan", at, "Yes, go ahead. " + LONG + " more", recipients=to("Eve")), sent("RE: Plan", at, "", recipients=to("Bob"))]
    r = box([first, *others])
    assert (r["added"], r["duplicates"]) == (5, 0)
    r = box([sent("RE: Plan", at, "Yes, go ahead. " + LONG + " From: Bob " + "older text " * 40, recipients=to("Bob"))])
    assert (r["added"], r["duplicates"]) == (0, 1)


def test_every_stage_of_a_chat_is_kept(box):
    """Outlook can save a chat more than once at the same time, with more or other lines."""
    def chat(body, date="2018-11-02T23:13:41"):
        return sent("Conversation with Bob", date, body, "/Conversation History", cls="IPM.Note.Microsoft.Conversation")
    r = box([chat(LONG), chat(LONG + " and then more lines"), chat(LONG, "2018-11-02T23:13:42")])
    assert (r["added"], r["duplicates"]) == (2, 1)
    r = box([chat(LONG + " and then more lines", "2018-11-02T23:13:42"), chat(LONG + " and then more lines, with an end")])
    assert (r["added"], r["duplicates"]) == (1, 1)


def test_autocomplete_entries_need_more_than_a_name_and_address(box):
    def person(folder, **more):
        fields = [{"field": k, "label": "", "value": v} for k, v in {"full_name": "Jo Doe", "email": "jo@x.org", "im": "sip:jo@x.org", **more}.items()]
        return sent("Jo Doe", "", folder=folder, cls="IPM.Contact", contact={"kind": "person", "fields": fields})
    r = box([person("/Contacts/Recipient Cache")])
    assert (r["contacts_new"], r["skipped"]) == (0, 1)
    assert box([person("/Contacts/Recipient Cache", job_title="Analyst")])["contacts_new"] == 1
    r = box([person("/Contacts")])
    assert r["skipped"] == 0


def test_a_copy_of_a_deleted_email_does_not_come_back(box):
    box([sent()])
    cleanup.remove_messages(box.con, box.store, [one(box.con, "SELECT id FROM messages")], remember=True)
    assert box([sent(date="2018-05-06T07:08:10")])["deleted"] == 1


def test_undated_calendar_entries_only_come_in_for_a_new_file(box):
    box([sent(files=[RawAttachment("invite.ics", b"known")])])

    def entry(name, data, **k):
        return sent(name, "", folder="/Deleted Items/Dell Calendar", cls="IPM.Appointment", files=[RawAttachment("invite.ics", data)], **k)
    r = box([entry("old", b"known", made="2020-01-02T03:04:05"), entry("new", b"new", made="2020-01-02T03:04:05"), entry("no time", b"newer")])
    assert (r["added"], r["skipped"]) == (2, 1)
    assert [tuple(x) for x in box.con.execute("SELECT subject, date, date_approximate FROM messages WHERE folder LIKE '%Dell%' ORDER BY subject")] == \
        [("new", "2020-01-02T03:04:05", 1), ("no time", "", 0)]
    assert box([entry("new", b"new", made="2020-01-02T03:04:05")])["duplicates"] == 1


def test_shared_folders_of_an_offline_mailbox_are_left_out(tmp_path, monkeypatch):
    assert is_shared("/Root - Mailbox/Shared Data/Team Calendar") and is_shared("/Root - Mailbox/Shared Data")
    assert not is_shared("/Root - Mailbox/IPM_SUBTREE/Shared Data") and not is_shared("/Shared Data") and not is_shared("")
    offline = tmp_path / "box.OST"
    shutil.copy(os.path.join(FX, "pstsdk-sample1.pst"), offline)
    monkeypatch.setattr("emailarchive.pst_reader.is_shared", lambda folder: True)
    assert {m.message_class for m in read_pst(str(offline))} == {"LEFT.OUT"}
    assert "LEFT.OUT" not in {m.message_class for m in read_pst(str(FX / "pstsdk-sample1.pst"))}

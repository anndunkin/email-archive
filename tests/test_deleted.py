from emailarchive import cleanup, db, files, ingest
from emailarchive.pst_reader import RawMessage
from emailarchive.store import Store
from .conftest import FX
from .test_attached_emails import mail, one, wrap
from .test_contacts import box  # noqa: F401 - box is a fixture


def ident(box, subject):
    return one(box.con, "SELECT id FROM messages WHERE subject=?", subject)


def count(box):
    return one(box.con, "SELECT COUNT(*) FROM messages")


def test_deleted_email_does_not_come_back(box):
    box([mail(1), mail(2)])
    assert cleanup.remove_messages(box.con, box.store, [ident(box, "mail 1")], remember=True) == 1
    r = box([mail(1), mail(2), mail(3)])
    assert (r["deleted"], r["added"], r["duplicates"], count(box)) == (1, 1, 1, 2)
    files.repair(box.con, box.store)
    assert box([mail(1)])["deleted"] == 1 and count(box) == 2
    box.con.execute("DELETE FROM deleted")
    assert box([mail(1)])["added"] == 1


def test_removal_without_remember_can_be_undone_by_an_import(box):
    box([mail(1)])
    cleanup.remove_messages(box.con, box.store, [ident(box, "mail 1")])
    assert box([mail(1)])["added"] == 1


def test_deleted_email_stays_available_inside_a_kept_one(box):
    box([mail(1)])
    cleanup.remove_messages(box.con, box.store, [ident(box, "mail 1")], remember=True)
    r = box([mail(2, wrap(mail(1))), mail(1)])
    assert (r["added"], r["attached_emails"], r["deleted"]) == (1, 1, 1)
    assert one(box.con, "SELECT attached_only FROM messages WHERE subject='mail 1'") == 1
    assert files.verify(box.con, box.store)["ok"]


def test_another_email_with_the_id_of_a_deleted_one_is_saved(box):
    box([mail(1)])
    cleanup.remove_messages(box.con, box.store, [ident(box, "mail 1")], remember=True)
    other = mail(1)
    other.subject, other.body = "Something else", "different words"
    r = box([other, mail(1)])
    assert (r["added"], r["deleted"]) == (1, 1) and ident(box, "Something else")


def log(**k):
    return RawMessage(**{**dict(folder="/Top/Sync Issues", subject="Synchronization Log:", sender_name="A", sender_email="", date="2015-02-03T04:05:06",
                                message_id="", body="4:05:06 Synchronizer", message_class="IPM.Note"), **k})


def test_outlook_logs_are_skipped_and_real_emails_are_not(box):
    phone = mail(9)
    phone.message_class = "IPM.Note.Exchange.ActiveSync.MailboxLog"
    assert log().is_left_out and log(folder="/Top/Deleted Items").is_left_out and phone.is_left_out
    assert log(subject="Modification Resolution").is_left_out and not log(subject="Modification Resolution", folder="/Top/Inbox").is_left_out
    for k in ({"sender_email": "a@x.test"}, {"message_id": "<1@x>"}, {"subject": "RE: Synchronization Log:"}):
        assert not log(**k).is_left_out
    r = box([log(), phone, log(sender_email="a@x.test", message_id="<1@x>")])
    assert (r["skipped"], r["added"]) == (2, 1)


def test_deleted_api(client, cfg):
    con, store = db.connect(cfg.index_path), Store(cfg.store_root)
    ingest.ingest_pst(con, store, FX / "pstsdk-sample1.pst")
    cleanup.remove_messages(con, store, [one(con, "SELECT id FROM messages")], remember=True)
    assert client.get("/api/info").json()["deleted"] == 1
    assert client.post("/api/deleted/forget", json={}).status_code == 400
    assert client.post("/api/deleted/forget", json={"confirm": True}).json() == {"forgotten": 1}
    assert client.get("/api/info").json()["deleted"] == 0

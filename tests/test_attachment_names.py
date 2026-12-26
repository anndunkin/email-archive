import json

from emailarchive import db, readable
from emailarchive.ingest import index_record


def _add(cfg, mid, subject, names, folder="/Inbox"):
    con = db.connect(cfg.config_dir / "index.db")
    r = {"id": mid, "message_id": "", "subject": subject, "sender_name": "A", "sender_email": "a@example.test",
         "date": "2017-06-01T10:00:00", "folder": folder, "body": "hello", "recipients": [],
         "attachments": [{"orig_name": n, "rel_path": "attachments/" + n, "size": 1, "sha256": "x"} for n in names]}
    page = readable.readable_path(r)
    index_record(con, r, readable.json_path(mid, r["date"]), None, page)
    con.commit(); con.close()
    for rel in (page, readable.json_path(mid, r["date"])):
        f = cfg.store_root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(r))
    return page


def test_names_in_search_and_files(client, cfg):
    page = _add(cfg, "a" * 32, "With", ["100%_plan.pdf", "b.docx"])
    _add(cfg, "b" * 32, "Other", ["plan.txt"])
    _add(cfg, "c" * 32, "None", [])
    get = lambda **p: client.get("/api/search", params=p).json()
    by = {r["subject"]: [a["orig_name"] for a in r["attachments"]] for r in get()["results"]}
    assert by == {"With": ["100%_plan.pdf", "b.docx"], "Other": ["plan.txt"], "None": []}
    assert get(attachment_name="PLAN")["total"] == 2
    assert [r["subject"] for r in get(attachment_name="%_")["results"]] == ["With"]
    assert get(attachment_name="plan", q="hello")["total"] == 2
    for folder in (page.rsplit("/", 1)[0], "_data/2017"):
        items = client.get("/api/files", params={"path": folder}).json()["items"]
        assert sorted(len(i.get("attachments", [])) for i in items) == [0, 1, 2]


def test_blank_items_say_so():
    note = lambda **r: "No text was found" in readable.body_html({"folder": "/Inbox", **r})
    assert note(body="") and note(body="", body_html='<div><p class="x">&nbsp;</p></div>')
    assert not note(body="hi") and not note(body="", body_html="<p>hi</p>")
    assert not note(body="", body_html='<img src="data:image/png;base64,AA==">')
    assert "calendar entry" in readable.body_html({"folder": "/Top/Calendar", "body": ""})

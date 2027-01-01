"""The Backup tab in a real browser."""
from emailarchive import backup, db, ingest
from emailarchive.store import Store
from .conftest import FX
from .test_settings_page import browser, open_page, server, sync_api  # noqa: F401 - fixtures


def test_back_up_check_open_and_clean(browser, server, tmp_path):  # noqa: F811
    url = server()
    con = db.connect(tmp_path / "cfg" / "index.db")
    store = Store(tmp_path / "nas")
    ingest.ingest_pst(con, store, FX / "pstsdk-submessage.pst", [])
    con.close()
    store.write("attachments/old.txt", b"old")
    (tmp_path / "drive").mkdir()
    page, expect = open_page(browser, url), sync_api.expect
    page.set_viewport_size({"width": 400, "height": 700})
    page.click('#tabs button[data-tab="backup"]')
    page.fill("#bpath", str(tmp_path / "drive"))
    page.click("#bshow")
    expect(page.locator("#binfo")).to_contain_text("no backup here yet")
    expect(page.locator("#binfo .warnbox")).to_contain_text("encrypted")
    page.click("#brun")
    page.locator("dialog button", has_text="Cancel").click()
    assert not (tmp_path / "drive" / backup.FOLDER).exists()
    page.click("#brun")
    page.locator("dialog button.danger").click()
    expect(page.locator("#bstatus")).to_contain_text("Every copy matches its original")
    expect(page.locator("#bclean")).to_be_disabled()
    page.click("#bcheck")
    expect(page.locator("#bstatus")).to_contain_text("are good")
    store.delete("attachments/old.txt")
    page.click("#brun")
    page.locator("dialog button.danger").click()
    expect(page.locator("#bstatus")).to_contain_text("Kept although deleted from the archive: 1")
    page.click("#bclean")
    page.locator("dialog button.danger").click()
    expect(page.locator("#bstatus")).to_contain_text("Deleted from the backup: 1 file(s)")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(tmp_path / "small.png"), full_page=True)
    page.click("#bopen")
    expect(page.locator("#viewbox")).to_be_visible()
    page.click("#sform button")
    page.locator("#results li").first.click()
    expect(page.locator("#reader iframe")).to_be_visible()
    page.set_viewport_size({"width": 1200, "height": 800})
    page.screenshot(path=str(tmp_path / "view.png"))
    page.click("#viewclose")
    expect(page.locator("#viewbox")).to_be_hidden()
    page.click('#tabs button[data-tab="backup"]')
    expect(page.locator("#binfo")).to_contain_text("Last finished backup")
    page.screenshot(path=str(tmp_path / "wide.png"))
    page.close()


def test_a_late_saved_drive_does_not_replace_what_was_entered(browser, server, tmp_path):  # noqa: F811
    url = server()
    (tmp_path / "drive").mkdir()
    page, expect = open_page(browser, url), sync_api.expect
    held = []
    page.route("**/api/settings", lambda route: held.append(route))
    page.click('#tabs button[data-tab="backup"]')
    page.wait_for_timeout(300)
    assert held, "the tab did not ask for the saved drive"
    page.fill("#bpath", str(tmp_path / "drive"))
    with page.expect_response("**/api/settings"):
        held[0].continue_()
    page.wait_for_timeout(300)
    assert page.input_value("#bpath") == str(tmp_path / "drive")
    page.click("#bshow")
    expect(page.locator("#binfo")).to_contain_text("no backup here yet")
    page.close()

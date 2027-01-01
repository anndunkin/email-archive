"""The Settings page in a real browser. With a large archive the counts on the page take seconds, and a late reply must
never put old values back into the boxes. Skipped where no browser is installed."""
import json, os, socket, threading, time
import pytest
import uvicorn
from emailarchive.api import create_app
from emailarchive.config import Config
from .mock_ugos import MockServer

sync_api = pytest.importorskip("playwright.sync_api")
LINK, USER, FOLDER = "https://ug.link/annugreenlink", "NASADMIN", "/Shared/Mail"


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except sync_api.Error as e:
            if os.environ.get("CI"):
                raise  # the build must not skip this
            pytest.skip(f"no browser: {e}")
        yield b
        b.close()


@pytest.fixture
def server(tmp_path):
    """Starts the app as often as asked, always with the same settings folder."""
    running = []

    def start():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = uvicorn.Server(uvicorn.Config(create_app(Config(tmp_path / "cfg"), token=""), port=port, log_config=None))
        threading.Thread(target=srv.run, daemon=True).start()
        while not srv.started:
            time.sleep(0.05)
        running.append(srv)
        return f"http://127.0.0.1:{port}/"
    Config(tmp_path / "cfg").update(store_root=tmp_path / "nas")
    start.saved = lambda: json.loads((tmp_path / "cfg" / "config.json").read_text(encoding="utf-8"))
    yield start
    for s in running:
        s.should_exit = True


def open_page(browser, url, slow=0.0):
    page = browser.new_page()
    page.set_default_timeout(10000)
    if slow:  # the answer is made at once, as on a large archive, but arrives late
        page.add_init_script("""const real = window.fetch; window.fetch = async (u, o) => { const r = await real(u, o);
          if (String(u).startsWith("/api/info")) await new Promise(f => setTimeout(f, %d)); return r; };""" % (slow * 1000))
    page.goto(url)
    return page


def settings_tab(page):
    page.click('#tabs button[data-tab="settings"]')
    sync_api.expect(page.locator("#savesettings")).to_be_enabled()


def fill(page):
    page.fill("#remlink", LINK); page.fill("#remuser", USER); page.fill("#rempath", FOLDER)


def boxes(page):
    return [page.input_value(s) for s in ("#remlink", "#remuser", "#rempath")]


def test_saved_values_stay_when_an_old_answer_arrives_late(browser, server):
    page = open_page(browser, server(), slow=2)
    settings_tab(page)
    fill(page)
    page.click("#savesettings")
    sync_api.expect(page.locator("#settingsmsg")).to_have_text("Saved.")
    for _ in range(10):
        page.wait_for_timeout(500)
        assert boxes(page) == [LINK, USER, FOLDER]
    page.click("#savesettings")  # saving again must not store anything older
    page.wait_for_timeout(500)
    assert server.saved()["remote_link"] == LINK
    page.close()
    page = open_page(browser, server())  # the app is started again
    settings_tab(page)
    assert boxes(page) == [LINK, USER, FOLDER]
    page.close()


def test_what_is_being_typed_is_not_replaced(browser, server):
    page = open_page(browser, server(), slow=2)
    settings_tab(page)
    fill(page)
    page.wait_for_timeout(3500)
    assert boxes(page) == [LINK, USER, FOLDER]
    page.click('#tabs button[data-tab="search"]')
    settings_tab(page)  # also after looking at another tab
    page.wait_for_timeout(3000)
    assert boxes(page) == [LINK, USER, FOLDER]
    page.close()


def test_one_wrong_value_is_shown_and_the_rest_is_saved(browser, server):
    page = open_page(browser, server())
    settings_tab(page)
    fill(page)
    page.fill("#remlink", "https://evil.example/archive")
    page.click("#savesettings")
    sync_api.expect(page.locator(".fielderror")).to_contain_text("ug.link/yourid")
    assert boxes(page) == ["https://evil.example/archive", USER, FOLDER]
    saved = server.saved()
    assert (saved["remote_link"], saved["remote_username"], saved["remote_path"]) == ("", USER, FOLDER)
    page.fill("#remlink", LINK)
    page.click("#savesettings")
    sync_api.expect(page.locator("#settingsmsg")).to_have_text("Saved.")
    assert server.saved()["remote_link"] == LINK and not page.locator(".fielderror").count()
    page.close()


def test_sign_in_through_ugreenlink_uses_what_was_saved(browser, server, monkeypatch):
    with MockServer(users={USER: "p@ss word!"}, otp_users=(USER,)) as nas:
        nas.st["fs"][FOLDER] = None
        monkeypatch.setenv("EMAILARCHIVE_REMOTE_BASE_URL", nas.url)
        page = open_page(browser, server(), slow=1)
        settings_tab(page)
        fill(page)
        page.click("#savesettings")
        sync_api.expect(page.locator("#settingsmsg")).to_have_text("Saved.")
        page.click("#changeloc")
        page.click("dialog button:has-text(\"UGREENlink (backup)\")")
        page.fill("dialog input[type=password]", "p@ss word!")
        page.fill("dialog input[inputmode=numeric]", "123456")
        page.click("dialog button:has-text(\"Sign in\")")
        sync_api.expect(page.locator("#loc")).to_contain_text("Away: ")
        page.close()

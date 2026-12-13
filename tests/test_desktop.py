import subprocess, sys, time, urllib.request, socket
from emailarchive import desktop


class FakeWindow:
    def __init__(self, ret): self.ret, self.calls = ret, []
    def create_file_dialog(self, mode, **kw):
        self.calls.append((mode, kw)); return self.ret


def test_picker_returns_choice_or_empty(monkeypatch):
    import types
    fake = types.SimpleNamespace(FileDialog=types.SimpleNamespace(OPEN="open", FOLDER="folder"))
    monkeypatch.setitem(sys.modules, "webview", fake)
    api = desktop.PickerApi()
    api._window = FakeWindow(("C:\\mail\\a.pst",))
    assert api.pick_file() == "C:\\mail\\a.pst" and api._window.calls[0][0] == "open"
    api._window = FakeWindow(None)
    assert api.pick_folder() == ""


def test_window_failure_falls_back_and_logs(tmp_path, monkeypatch):
    import types
    def boom(*a, **k): raise RuntimeError("no webview2")
    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(create_window=boom, settings={}))
    assert desktop.run_window("http://127.0.0.1:1/", "t", None, str(tmp_path)) is False
    assert "no webview2" in (tmp_path / "error.log").read_text()


def test_server_only_mode_starts(tmp_path):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    import os
    env = {**os.environ, "EMAILARCHIVE_HOME": str(tmp_path)}  # keep SYSTEMROOT etc. so Windows sockets work
    p = subprocess.Popen([sys.executable, "-m", "emailarchive", "--no-browser", "--port", str(port)], env=env)
    try:
        for _ in range(60):
            try:
                r = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=1); break
            except Exception:
                time.sleep(0.5)
        else:
            raise AssertionError("server did not start")
        assert r.status == 200
    finally:
        p.terminate(); p.wait(10)


def test_only_the_two_pickers_are_exposed():
    # pywebview exposes every public attribute recursively; anything else (such as the window) breaks Browse
    api = desktop.PickerApi()
    api._window = FakeWindow(None)
    assert [n for n in dir(api) if not n.startswith("_")] == ["pick_file", "pick_folder"]

"""Native desktop window (Windows: the system Edge WebView2 control). The same local server and screens
run inside it, so there is no browser tab or address bar. File and folder pickers are exposed to the page."""
import os, sys, threading, time, traceback


class PickerApi:
    """Methods the page can call as window.pywebview.api.pick_file() etc. Only returns a path the user chose."""

    # Only pick_file and pick_folder may be public: pywebview walks every public attribute, so holding the
    # window in a public attribute made it try to expose the whole window object (and Browse did nothing).
    def __init__(self):
        self._window = None

    def _dialog(self, kind, **kw):
        import webview
        fd = getattr(webview, "FileDialog", None)
        mode = getattr(fd, kind) if fd else getattr(webview, kind + "_DIALOG")
        win = self._window or (webview.windows[0] if webview.windows else None)
        res = win.create_file_dialog(mode, **kw) if win else None
        return str(res[0]) if res else ""

    def pick_file(self):
        return self._dialog("OPEN", file_types=("Outlook files (*.pst;*.ost;*.msg)", "All files (*.*)"))

    def pick_folder(self):
        return self._dialog("FOLDER")


def log_problem(config_dir, text):
    try:
        os.makedirs(config_dir, exist_ok=True)
        with open(os.path.join(config_dir, "error.log"), "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def run_window(url, title, stop_server, config_dir):
    """Open the native window and block until it is closed. Returns False when no native window is possible."""
    try:
        import webview
    except Exception:
        log_problem(config_dir, "native window unavailable (import): " + traceback.format_exc())
        return False
    api = PickerApi()
    try:
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except (AttributeError, TypeError, KeyError):  # older versions have no settings table
            log_problem(config_dir, "note: this pywebview has no download setting")
        port = os.environ.get("EMAILARCHIVE_DEBUG_PORT", "")  # used only by the installer test in CI
        if port.isdigit():
            webview.settings["REMOTE_DEBUGGING_PORT"] = int(port)
        api._window = webview.create_window(title, url, js_api=api, width=1280, height=860, min_size=(480, 480))
        webview.start()
    except Exception:
        log_problem(config_dir, "native window unavailable (start): " + traceback.format_exc())
        return False
    return True

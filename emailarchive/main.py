import argparse, os, socket, sys, threading, time, webbrowser

import uvicorn

from . import __version__
from .api import create_app


def main(argv=None):
    ap = argparse.ArgumentParser(prog="emailarchive", description="Searchable archive for email from .pst, .ost and .msg files")
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 for NAS/Docker (requires EMAILARCHIVE_TOKEN)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="start the server only (no window, no browser)")
    ap.add_argument("--browser", action="store_true", help="use the system browser instead of the native window")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("EMAILARCHIVE_TOKEN"):
        sys.exit("Refusing to listen on a network address without EMAILARCHIVE_TOKEN set.")
    if getattr(sys, "frozen", False) and sys.stdout is None:  # windowed build has no console
        sys.stdout = sys.stderr = open(os.devnull, "w")
    url = f"http://127.0.0.1:{a.port}/"
    with socket.socket() as s:  # already running? show it instead of failing
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            if not a.no_browser:
                webbrowser.open(url)
            return
    from .config import default_config_dir
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host=a.host, port=a.port, log_config=None))
    if a.no_browser:
        server.run()
        return
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    if a.browser or a.host not in ("127.0.0.1", "localhost"):
        webbrowser.open(url)
        t.join()
        return
    from .desktop import run_window
    if run_window(url, f"Email Archive {__version__}", None, str(default_config_dir())):
        server.should_exit = True  # window closed: stop the server and exit
        t.join(5)
    else:
        webbrowser.open(url)  # no native window possible here; keep working in the browser
        t.join()


if __name__ == "__main__":
    main()

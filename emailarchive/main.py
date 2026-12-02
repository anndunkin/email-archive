import argparse, os, sys, threading, webbrowser

import uvicorn

from . import __version__
from .api import create_app


def main(argv=None):
    ap = argparse.ArgumentParser(prog="emailarchive", description="Searchable archive for email from .pst files")
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 for NAS/Docker (requires EMAILARCHIVE_TOKEN)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("EMAILARCHIVE_TOKEN"):
        sys.exit("Refusing to listen on a network address without EMAILARCHIVE_TOKEN set.")
    if not a.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{a.port}/")).start()
    uvicorn.run(create_app(), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()

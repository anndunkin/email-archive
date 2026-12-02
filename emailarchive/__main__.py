import os, sys, traceback
from pathlib import Path

try:
    from emailarchive.main import main
    main()
except SystemExit:
    raise
except BaseException:  # windowed builds have no console, so keep a crash log the user can send
    d = Path(os.environ.get("EMAILARCHIVE_HOME") or (Path(os.environ.get("APPDATA", Path.home())) / "EmailArchive"
             if sys.platform == "win32" else Path.home() / ".emailarchive"))
    d.mkdir(parents=True, exist_ok=True)
    (d / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
    raise

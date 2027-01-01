"""Settings: the search index lives locally; message/attachment files live in a
configurable store root (a local folder, a mapped drive, or a NAS/UNC path)."""
import json, os, sys, threading
from pathlib import Path


def default_config_dir() -> Path:
    if os.environ.get("EMAILARCHIVE_HOME"):
        return Path(os.environ["EMAILARCHIVE_HOME"])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "EmailArchive"
    return Path.home() / ".emailarchive"


# Folders in which Outlook keeps records of its own. They look like items but hold nothing.
OUTLOOK_RECORDS = ("GroupsMetadata", "MeContact", "Freebusy Data", "MSNConStream")


class Config:
    def __init__(self, config_dir=None):
        self.config_dir = Path(config_dir) if config_dir else default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.config_dir / "config.json"
        self._lock = threading.Lock()
        self.data = {
            "store_root": str(self.config_dir / "store"),
            "index_path": str(self.config_dir / "index.db"),
            "my_addresses": [],
            "skip_folders": ["RSS Feeds", "MSNBC News", "System Access", "Dell Calendar", *OUTLOOK_RECORDS],  # Outlook folders that are never imported
            "remote_link": "",       # UGREENlink ID or address, e.g. https://ug.link/yourid
            "remote_username": "",
            "backup_folder": "",     # where the last backup was made
            "remote_path": "",       # archive folder on the NAS as seen through the web file manager
        }
        if self.path.exists():
            self._take(json.loads(self.path.read_text(encoding="utf-8")))
        self.data["skip_list"] = 4

    def _take(self, saved: dict):
        self.data.update({k: v for k, v in saved.items() if not k.startswith("webdav_")})  # WebDAV was removed in 1.4.3
        if "skip_folders" in saved:  # names that were new in 1.3.0, 1.4.1 and 1.4.3 are added once
            added = ((2, ("System Access",)), (3, ("Dell Calendar",)), (4, OUTLOOK_RECORDS))
            new = [name for since, names in added if saved.get("skip_list", 1) < since for name in names]
            self.data["skip_folders"] = list(dict.fromkeys(saved["skip_folders"] + new))

    @property
    def store_root(self) -> Path:
        return Path(self.data["store_root"])

    @property
    def uses_default_store(self) -> bool:
        """True until a location is chosen: files would go to the settings folder on this computer's own disk."""
        return self.store_root == self.config_dir / "store"

    @property
    def index_path(self) -> Path:
        return Path(self.data["index_path"])

    @property
    def my_addresses(self):
        return [a.lower() for a in self.data.get("my_addresses", [])]

    def update(self, **kw):
        with self._lock:
            before = dict(self.data)
            try:
                self._write(kw)
            except OSError:
                self.data = before  # what is shown is always what is in the file
                raise

    def _write(self, kw):
        try:  # start from what is in the file, so that a second window never brings old values back
            self._take(json.loads(self.path.read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError):
            pass
        for k, v in kw.items():
            if k in ("store_root", "index_path"):
                v = str(v)
            elif k in ("remote_link", "remote_username", "remote_path", "backup_folder"):
                v = str(v).strip()
            elif k == "allow_local_store":
                v = bool(v)
            elif k == "skip_folders":
                v = list(dict.fromkeys(a.strip() for a in v if a.strip()))
            elif k == "my_addresses":
                v = sorted({a.strip().lower() for a in v if a.strip()})
            else:
                continue
            self.data[k] = v
        tmp = self.path.with_name("config.json.tmp")  # a crash while writing cannot damage the settings
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        if json.loads(self.path.read_text(encoding="utf-8")) != self.data:
            raise OSError("The settings file does not hold what was saved")

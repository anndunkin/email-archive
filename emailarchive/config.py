"""Settings: the search index lives locally; message/attachment files live in a
configurable store root (a local folder, a mapped drive, or a NAS/UNC path)."""
import json, os, sys
from pathlib import Path


def default_config_dir() -> Path:
    if os.environ.get("EMAILARCHIVE_HOME"):
        return Path(os.environ["EMAILARCHIVE_HOME"])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "EmailArchive"
    return Path.home() / ".emailarchive"


class Config:
    def __init__(self, config_dir=None):
        self.config_dir = Path(config_dir) if config_dir else default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.config_dir / "config.json"
        self.data = {
            "store_root": str(self.config_dir / "store"),
            "index_path": str(self.config_dir / "index.db"),
            "my_addresses": [],
            "skip_folders": ["RSS Feeds", "MSNBC News", "System Access", "Dell Calendar"],  # Outlook folders that are never imported
            "remote_link": "",       # UGREENlink ID or address, e.g. https://ug.link/yourid
            "remote_username": "",
            "remote_path": "",
            "webdav_url": "",        # e.g. https://nas.vpn.example:5006/ (reached over your VPN)
            "webdav_username": "",
            "webdav_path": "",       # archive folder below the WebDAV address, e.g. EmailArchive
            "webdav_verify_tls": True,       # archive folder on the NAS as seen through the web file manager
        }
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.data.update(saved)
            if "skip_folders" in saved:  # names that were new in 1.3.0 and 1.4.1 are added once
                new = [name for since, name in ((2, "System Access"), (3, "Dell Calendar")) if saved.get("skip_list", 1) < since]
                self.data["skip_folders"] = list(dict.fromkeys(saved["skip_folders"] + new))
        self.data["skip_list"] = 3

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
        for k, v in kw.items():
            if k in ("store_root", "index_path"):
                v = str(v)
            elif k in ("remote_link", "remote_username", "remote_path"):
                v = str(v).strip()
            elif k in ("webdav_url", "webdav_username", "webdav_path"):
                v = str(v).strip()
            elif k in ("webdav_verify_tls", "allow_local_store"):
                v = bool(v)
            elif k == "skip_folders":
                v = list(dict.fromkeys(a.strip() for a in v if a.strip()))
            elif k == "my_addresses":
                v = sorted({a.strip().lower() for a in v if a.strip()})
            else:
                continue
            self.data[k] = v
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

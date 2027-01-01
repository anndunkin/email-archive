"""Storage backends. Paths are store-relative POSIX strings such as 'attachments/report.pdf'.

LocalBackend: a folder, drive letter, UNC path (\\\\nas\\share\\mail) or mounted share.
The remote backend (UGOS web API) lives in ugos.py and implements the same interface."""
import hashlib, os
from dataclasses import dataclass
from pathlib import Path


class BackendError(Exception):
    pass


class ReauthRequired(BackendError):
    """The remote session expired; the user must sign in again (password + one-time code)."""


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0


def plain_path(p: str) -> str:
    """Drop the long-path prefix Windows leaves on a resolved path if the folder is created during the lookup."""
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    return p[4:] if p.startswith("\\\\?\\") else p


class LocalBackend:
    kind = "home"
    parallel_writes = 8  # most of a write to a NAS is waiting, so several are done at once

    def refresh(self):
        """Nothing is cached for a local folder."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root = Path(plain_path(str(self.root.resolve())))
        self._folders = {}  # checked folders: each check costs a NAS several requests

    def describe(self):
        return str(self.root)

    def _p(self, rel: str) -> Path:
        p = Path(plain_path(str((self.root / rel).resolve()))) if rel else self.root
        if p != self.root and self.root not in p.parents:
            raise BackendError("Path escapes the archive store")
        return p

    def check(self):
        probe = self.root / ".write_test"
        try:
            probe.write_text("ok")
            probe.unlink()
        except OSError as e:
            raise BackendError(f"Cannot write to {self.root}: {e}")

    def exists(self, rel): return self._p(rel).exists()
    def is_dir(self, rel): return self._p(rel).is_dir()

    def read(self, rel) -> bytes:
        return self._p(rel).read_bytes()

    def write(self, rel, data: bytes):
        p = self._in_folder(rel)
        tmp = p.with_name(p.name + ".tmp")
        try:
            f = open(tmp, "wb")
        except FileNotFoundError:  # first file in this folder
            p.parent.mkdir(parents=True, exist_ok=True)
            f = open(tmp, "wb")
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)

    def mkdir(self, rel):
        self._p(rel).mkdir(parents=True, exist_ok=True)

    def listdir(self, rel):
        out = []
        with os.scandir(self._p(rel)) as it:  # on Windows the listing already carries size and date: no request per file
            for e in it:
                if e.name.endswith(".tmp"):
                    continue
                try:
                    is_dir, st = e.is_dir(), e.stat()
                except OSError:  # removed or unreadable since the listing
                    continue
                out.append(Entry(e.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
        return out

    def reachable(self) -> bool:
        try:
            with os.scandir(self.root) as it:
                next(it, None)
            return True
        except OSError:
            return False

    def _in_folder(self, rel) -> Path:
        """The path of a file, with its folder checked once: each check costs a NAS several requests."""
        folder, _, name = rel.rpartition("/")
        if name in ("", ".", ".."):
            raise BackendError("Invalid file name")
        if folder not in self._folders:
            self._folders[folder] = self._p(folder)
        return self._folders[folder] / name

    def delete(self, rel):
        self._in_folder(rel).unlink()

    def move(self, src, dst):
        d = self._p(dst)
        d.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self._p(src), d)

    def walk_files(self, rel=""):
        base = self._p(rel)
        for p in base.rglob("*"):
            if p.is_file() and not p.name.endswith(".tmp"):
                yield p.relative_to(self.root).as_posix()

    def sha256(self, rel) -> str:
        h = hashlib.sha256()
        with open(self._p(rel), "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

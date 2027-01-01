"""File store: JSON per message plus a single attachments folder with original names.
Works on any backend (local/UNC folder or the remote UGOS API). Every relative path
handed in from outside is validated here before it reaches a backend."""
import hashlib, json, re
from pathlib import PurePosixPath

from .backends import BackendError, LocalBackend

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class StoreError(Exception):
    pass


def safe_filename(name: str, default="attachment") -> str:
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    if not name:
        name = default
    stem, dot, ext = name.rpartition(".")
    base = stem if dot else name
    if base.upper() in RESERVED:
        name = "_" + name
    if len(name) > 180:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:170] + "." + ext[:8]) if dot else name[:180]
    return name


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Store:
    def __init__(self, backend):
        if not hasattr(backend, "read"):  # a path was given: use a local folder
            backend = LocalBackend(backend)
        self.backend = backend
        self.backend.mkdir("messages")
        self.backend.mkdir("attachments")

    @property
    def root(self):  # local backends only (used by tests and diagnostics)
        return self.backend.root

    def norm(self, rel: str) -> str:
        """Validate a store-relative path; return it normalised."""
        if not rel or not isinstance(rel, str) or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
            raise StoreError("Invalid path")
        parts = PurePosixPath(rel.replace("\\", "/")).parts
        if ".." in parts or "" in parts or any("\x00" in p for p in parts):
            raise StoreError("Invalid path")
        return "/".join(parts)

    # thin wrappers that translate backend errors
    def _do(self, fn, *a):
        try:
            return fn(*a)
        except BackendError as e:
            if e.__class__.__name__ == "ReauthRequired":
                raise
            raise StoreError(str(e))

    def refresh(self):
        self.backend.refresh()

    def exists(self, rel): return self._do(self.backend.exists, self.norm(rel))
    def is_dir(self, rel): return self._do(self.backend.is_dir, self.norm(rel))
    def read(self, rel): return self._do(self.backend.read, self.norm(rel))
    def write(self, rel, data): return self._do(self.backend.write, self.norm(rel), data)
    def delete(self, rel): return self._do(self.backend.delete, self.norm(rel))
    def delete_if_there(self, rel):
        """Delete a file; one that is already gone is fine."""
        try:
            self.delete(rel)
        except FileNotFoundError as e:
            # Windows also reports a lost network connection this way (error 53). Only 2 and 3 mean that the file is not there.
            if getattr(e, "winerror", None) not in (None, 2, 3) or not self.backend.reachable():
                raise StoreError(f"The archive location cannot be reached. Nothing else was deleted. ({e.strerror or e})")
        except StoreError:
            if self.exists(rel):
                raise

    def move(self, src, dst): return self._do(self.backend.move, self.norm(src), self.norm(dst))
    def sha256(self, rel): return self._do(self.backend.sha256, self.norm(rel))
    def listdir(self, rel=""): return self._do(self.backend.listdir, self.norm(rel) if rel else "")
    def walk_files(self, rel=""): return self._do(lambda r: list(self.backend.walk_files(r)), self.norm(rel) if rel else "")

    def write_message(self, record: dict, put=None):
        """Write the machine record (_data/) and the readable text file (messages/). Returns (json_rel, text_rel).
        put(rel, data) replaces the direct write, so an import can save several files at once."""
        from . import readable
        jrel = readable.json_path(record["id"], record.get("date", ""))
        trel = readable.readable_path(record)
        put = put or self.write
        put(jrel, json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"))
        put(trel, readable.render_file(record))
        return jrel, trel

    def write_attachment(self, name: str, data: bytes, saved: dict = None, put=None, names=None):
        """Save with the original name; same name + same bytes reuses the file,
        same name + different bytes gets ' (2)', ' (3)'... Returns (rel_path, sha256).
        saved: {lower-case rel_path: sha256} of files already in the index. It avoids reading every same-named
        file (image001.png and so on) back from a NAS just to compare it.
        names: lower-case names present in attachments/, to avoid asking the NAS about each file."""
        put = put or self.write
        saved = {} if saved is None else saved
        digest = sha256_bytes(data)
        name = safe_filename(name)
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        n = 1
        while True:
            cand = name if n == 1 else f"{stem} ({n}){'.' + ext if ext else ''}"
            rel = f"attachments/{cand}"
            seen = saved.get(rel.lower())
            if seen and seen != digest:
                n += 1
                continue
            there = cand.lower() in names if names is not None else self._do(self.backend.exists, rel)
            if not there:
                put(rel, data)
                saved[rel.lower()] = digest
                if names is not None:
                    names.add(cand.lower())
                return rel, digest
            if seen:
                return rel, digest
            if self._do(self.backend.sha256, rel) == digest:
                return rel, digest
            n += 1

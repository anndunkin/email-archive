"""File store: JSON per message plus a single attachments folder with original names.
All paths handed in from outside are validated to stay inside the store root."""
import hashlib, json, os, re
from pathlib import Path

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


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root = self.root.resolve()
        (self.root / "messages").mkdir(exist_ok=True)
        (self.root / "attachments").mkdir(exist_ok=True)

    def resolve(self, rel: str) -> Path:
        """Resolve a store-relative path, refusing anything that escapes the root."""
        if not rel or os.path.isabs(rel) or ".." in Path(rel.replace("\\", "/")).parts:
            raise StoreError("Invalid path")
        p = (self.root / rel).resolve()
        if self.root != p and self.root not in p.parents:
            raise StoreError("Path escapes the archive store")
        return p

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.root).as_posix()

    def write_message(self, msg_id: str, year: str, record: dict) -> str:
        rel = f"messages/{year or 'unknown'}/{msg_id}.json"
        atomic_write(self.resolve(rel), json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"))
        return rel

    def write_attachment(self, name: str, data: bytes):
        """Save with the original name; same name + same bytes reuses the file,
        same name + different bytes gets ' (2)', ' (3)'... Returns (rel_path, sha256)."""
        digest = sha256_bytes(data)
        name = safe_filename(name)
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        n = 1
        while True:
            cand = name if n == 1 else f"{stem} ({n}){'.' + ext if ext else ''}"
            p = self.root / "attachments" / cand
            if not p.exists():
                atomic_write(p, data)
                return self.rel(p), digest
            if sha256_file(p) == digest:
                return self.rel(p), digest
            n += 1

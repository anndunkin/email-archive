"""Back up the archive to a drive, check the copy, and open it for reading without the NAS.

On the drive, in "Email Archive Backup":
  files/            the archive files, in the same folders as on the NAS
  older versions/   what a changed file looked like before, by date
  index.db          the search index; settings.json  the settings (no passwords)
  backup.db         the list of files with their checksums
Nothing is ever changed or deleted on the archive location. A file that is gone there stays in the backup until Clean up."""
import ctypes
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404 - one fixed command, see encryption()
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .backends import BackendError, LocalBackend

FOLDER = "Email Archive Backup"
FILES, OLDER, INDEX, LIST, SETTINGS = "files", "older versions", "index.db", "backup.db", "settings.json"
TOP = ("messages", "attachments", "_data", "contacts")  # everything the archive consists of
GROUP = 400          # files between two saves of the list
RECHECK = 5000       # files looked at again after a run that did not finish
WAIT = 240           # seconds to wait for a location that stopped answering
SPARE = 200 << 20    # free space that is always left
CHUNK = 1 << 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(folder TEXT, name TEXT, size INTEGER, mtime INTEGER, sha256 TEXT, run INTEGER, removed TEXT,
  PRIMARY KEY(folder, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS older(path TEXT PRIMARY KEY, size INTEGER, sha256 TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started TEXT, finished TEXT, source TEXT, copied INTEGER, bytes INTEGER, problems INTEGER);
CREATE TABLE IF NOT EXISTS facts(key TEXT PRIMARY KEY, value TEXT);
"""
README = """Email Archive backup

To open it: install Email Archive, start it, choose "Open a backup" and pick this folder. Nothing in the backup is changed.
Without the app: open any page in files\\messages with a browser. Attachments are in files\\attachments, contacts in files\\contacts.

To restore: copy the folders inside "files" to the new archive folder, set that folder in Settings, and copy index.db to
%APPDATA%\\EmailArchive while the app is closed (or use Files > Repair index instead).

Files that were deleted from the archive stay here until you use Clean up in the app.
Anyone who can read this drive can read all of it. Keep the drive encrypted, for example with BitLocker.
"""


class BackupError(Exception):
    """Something the user can act on; the text is shown as it is."""


class Unreachable(BackupError):
    """The archive or the drive stopped answering."""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def lp(path) -> str:
    """The path in the form in which Windows accepts more than 260 characters."""
    p = os.path.abspath(str(path))
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def is_gone(exc: OSError) -> bool:
    """True only when Windows says that the file or folder is not there. A lost network connection is reported as
    FileNotFoundError as well, with another number."""
    return isinstance(exc, FileNotFoundError) and getattr(exc, "winerror", None) in (None, 2, 3)


def location(path) -> Path:
    """The backup folder for what the user picked: the folder itself when it is a backup, otherwise one inside it."""
    text = str(path or "").strip()
    p = Path(text)
    if not text or not p.is_absolute():
        raise BackupError("Choose the drive or folder for the backup, such as E:\\")
    return p if p.name.lower() == FOLDER.lower() or (p / LIST).is_file() else p / FOLDER


def _inside(a: Path, b: Path) -> bool:
    a, b = (Path(os.path.normcase(os.path.realpath(x))) for x in (a, b))
    return a == b or b in a.parents


def check_place(dest: Path, root: Path, config_dir: Path):
    if not dest.parent.is_dir():
        raise BackupError(f"{dest.parent} cannot be reached. Connect the drive, unlock it, and try again.")
    if _inside(dest, root) or _inside(root, dest):
        raise BackupError("The backup cannot be inside the archive folder, or the other way around. Choose another drive.")
    if _inside(dest, config_dir) or _inside(config_dir, dest):
        raise BackupError("The backup cannot be in the app's own settings folder. Choose another drive.")


# ---- the drive --------------------------------------------------------------------------
def volume(path: Path) -> dict:
    """Free space, block size and file system of the drive that holds path."""
    while not path.exists() and path.parent != path:
        path = path.parent
    free, block, kind = shutil.disk_usage(path).free, 4096, ""
    if sys.platform == "win32":
        k, root = ctypes.windll.kernel32, ctypes.create_unicode_buffer(300)
        if k.GetVolumePathNameW(str(path), root, 300):
            a, b, c, d = (ctypes.c_ulong() for _ in range(4))
            if k.GetDiskFreeSpaceW(root.value, *(ctypes.byref(x) for x in (a, b, c, d))):
                block = a.value * b.value or block
            fs = ctypes.create_unicode_buffer(64)
            if k.GetVolumeInformationW(root.value, None, 0, None, None, None, fs, 64):
                kind = fs.value
    elif hasattr(os, "statvfs"):
        block = os.statvfs(path).f_frsize or block
    return {"free": free, "block": block, "filesystem": kind}


def encryption(path: Path) -> str:
    """"on", "off" or "unknown": what Windows says about BitLocker on this drive. Needs no administrator rights."""
    drive = path.drive
    if sys.platform != "win32" or not re.fullmatch(r"[A-Za-z]:", drive):
        return "unknown"
    ask = f"(New-Object -ComObject Shell.Application).NameSpace('{drive}\\').Self.ExtendedProperty('System.Volume.BitLockerProtection')"
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        out = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", ask], capture_output=True, text=True,  # nosec B603 - only a drive letter is filled in
                             timeout=30, stdin=subprocess.DEVNULL, creationflags=0x08000000).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return {"1": "on", "3": "on", "0": "off", "2": "off", "4": "off", "5": "off"}.get(out, "unknown")  # 5 = suspended: readable by anyone


# ---- the list of files ------------------------------------------------------------------
def _open_list(dest: Path):
    con = sqlite3.connect(str(dest / LIST), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(SCHEMA)
    except sqlite3.DatabaseError as e:
        con.close()
        raise BackupError(f"The backup's list of files ({LIST}) cannot be used: {e}")
    return con


def _uri(path: Path, options: str) -> str:
    p = quote(str(path).replace("\\", "/"), safe="/:")
    return ("file://" if p.startswith("/") else "file:///") + p + "?" + options


def open_readonly(path: Path):
    """Open a database without writing anything next to it, so a write-protected drive works too."""
    con = sqlite3.connect(_uri(path, "mode=ro&immutable=1"), uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def _fact(con, key):
    r = con.execute("SELECT value FROM facts WHERE key=?", (key,)).fetchone()
    return r[0] if r else ""


def _set_fact(con, key, value):
    con.execute("INSERT OR REPLACE INTO facts(key, value) VALUES (?,?)", (key, value))


def status(path) -> dict:
    """What is on the drive, for the Backup tab."""
    dest = location(path)
    if not dest.parent.is_dir():
        raise BackupError(f"{dest.parent} cannot be reached. Connect the drive, unlock it, and try again.")
    out = {"folder": str(dest), "exists": (dest / LIST).is_file(), "encryption": encryption(dest), **volume(dest),
           "last": "", "unfinished": False, "files": 0, "bytes": 0, "removed": 0, "removed_bytes": 0, "checked": "", "can_open": False}
    if not out["exists"]:
        return out
    con = _open_list(dest)
    try:
        for r in con.execute("SELECT removed IS NOT NULL gone, COUNT(*) n, COALESCE(SUM(size),0) b FROM files GROUP BY 1"):
            out.update({"removed": r["n"], "removed_bytes": r["b"]} if r["gone"] else {"files": r["n"], "bytes": r["b"]})
        n, b = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM older").fetchone()
        out["removed"] += n
        out["removed_bytes"] += b
        last = con.execute("SELECT finished FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        done = con.execute("SELECT finished FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        out.update(last=done[0] if done else "", unfinished=bool(last and not last[0]), checked=_fact(con, "checked"),
                   can_open=bool(done) and (dest / INDEX).is_file())
    finally:
        con.close()
    return out


# ---- making the backup ------------------------------------------------------------------
class Run:
    def __init__(self, root, dest: Path, index: Path, config_file: Path, progress=None, should_stop=None, wait=WAIT):
        self.root, self.dest, self.index, self.config_file = Path(root), dest, index, config_file
        self.note = progress or (lambda **kw: None)
        self.stop = should_stop or (lambda: False)
        self.wait, self.made = wait, set()
        self.problems, self.nproblems = [], 0
        self.stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")

    def problem(self, path, why):
        self.nproblems += 1
        if len(self.problems) < 200:
            self.problems.append({"path": path, "error": str(why)})

    def _up(self, where: Path) -> bool:
        try:
            with os.scandir(lp(where)) as it:
                next(it, None)
            return True
        except OSError:
            return False

    def _wait_for(self, where: Path, what: str):
        """Return when the location answers; give up after a few minutes."""
        end = time.monotonic() + self.wait
        while not self._up(where):
            if self.stop() or time.monotonic() > end:
                raise Unreachable(f"{what} stopped answering ({where}). What was copied so far is kept. Start the backup again to continue.")
            time.sleep(min(5, self.wait / 10 + 0.01))

    def _ready(self):
        self._wait_for(self.root, "The archive location")
        self._wait_for(self.dest, "The backup drive")

    # -- looking at both sides
    def _scan(self, base: Path, con, table: str, what: str) -> int:
        """List every file under base. Any folder that cannot be listed stops the run: a gap must never look like a deletion."""
        todo, n = [t for t in TOP], 0
        while todo:
            if self.stop():
                return n
            folder, rows, sub = todo.pop(), [], []
            for attempt in range(4):
                try:
                    rows, sub = [], []
                    with os.scandir(lp(base / folder)) as it:
                        for e in it:
                            if e.is_symlink():
                                continue
                            if e.is_dir():
                                sub.append(f"{folder}/{e.name}")
                            elif not e.name.endswith(".tmp"):
                                st = e.stat()
                                rows.append((folder, e.name, st.st_size, st.st_mtime_ns))
                    break
                except OSError as exc:
                    self._ready()
                    if is_gone(exc):  # the location answers and the folder is not there
                        rows, sub = [], []
                        break
                    if attempt == 3:
                        raise BackupError(f"The folder {base / folder} cannot be read: {exc.strerror or exc}")
                    time.sleep(1)
            con.executemany(f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?)", rows)  # nosec B608 - fixed names
            todo += sub
            n += len(rows)
            self.note(step=what, done=n, total=0)
        return n

    # -- one file
    def _hash(self, path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
        return h.hexdigest()

    def _copy(self, job):
        """Copy one file and read the copy back. Returns (job, checksum, (kept path, size, checksum) or None) or (job, error, None)."""
        folder, name, size, mtime, old_sum, old_size, there = job
        rel = f"{folder}/{name}"
        src, out = lp(self.root / folder / name), self.dest / FILES / folder / name
        target, tmp = lp(out), lp(str(out) + ".tmp")
        error = kept = None
        for attempt in range(4):
            if attempt:
                self._ready()
                time.sleep(0.5 * attempt)
            try:
                if folder not in self.made:
                    os.makedirs(lp(out.parent), exist_ok=True)
                    self.made.add(folder)
                h = hashlib.sha256()
                with open(src, "rb") as f, open(tmp, "wb") as g:
                    while chunk := f.read(CHUNK):
                        h.update(chunk)
                        g.write(chunk)
                digest = h.hexdigest()
                if self._hash(tmp) != digest:
                    error = "the copy on the drive differs from the original"
                    continue
                os.utime(tmp, ns=(mtime, mtime))
                if not kept and there and old_sum and old_sum != digest:  # the earlier version is kept too
                    k = f"{OLDER}/{self.stamp}/{rel}"
                    os.makedirs(lp((self.dest / k).parent), exist_ok=True)
                    os.replace(target, lp(self.dest / k))
                    kept = (k, old_size, old_sum)
                os.replace(tmp, target)
                return job, digest, kept
            except OSError as exc:
                if exc.errno == 28 or getattr(exc, "winerror", None) in (39, 112):
                    raise BackupError("The backup drive is full. What was copied so far is kept. Use Clean up or a larger drive, then start the backup again.")
                error = exc.strerror or str(exc)
                if is_gone(exc) and not os.path.exists(src) and self._up(self.root):
                    error = "the file was removed from the archive during the backup"
                    break
        try:
            os.unlink(tmp)
        except OSError:
            pass  # nosec B110 - it was never made, or the next backup writes over it
        return job, OSError(error), None

    def _after_interruption(self, con):
        """A drive that was unplugged may hold less than the list says: look again at what was copied last."""
        last = con.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if not last or con.execute("SELECT finished FROM runs WHERE id=?", (last[0],)).fetchone()[0]:
            return
        rows = con.execute("SELECT folder, name, sha256 FROM files WHERE run=? AND removed IS NULL ORDER BY folder DESC, name DESC LIMIT ?",
                           (last[0], RECHECK)).fetchall()  # files are copied in this order
        for n, r in enumerate(rows, 1):
            try:
                good = self._hash(lp(self.dest / FILES / r["folder"] / r["name"])) == r["sha256"]
            except OSError:
                good = False
            if not good:
                con.execute("UPDATE files SET sha256='', mtime=-1 WHERE folder=? AND name=?", (r["folder"], r["name"]))
            if n % 100 == 0:
                self.note(step="recheck", done=n, total=len(rows))
        con.commit()

    def go(self) -> dict:
        self._ready_start()
        con = _open_list(self.dest)
        try:
            return self._go(con)
        finally:
            con.close()

    def _ready_start(self):
        if not self._up(self.root) or not (self.root / "_data").is_dir():
            raise BackupError(f"The archive folder {self.root} cannot be read, or holds no archive.")
        self.dest.mkdir(exist_ok=True)
        (self.dest / FILES).mkdir(exist_ok=True)

    def _go(self, con):
        vol = volume(self.dest)
        if vol["filesystem"].upper() in ("FAT", "FAT32"):
            raise BackupError("This drive is formatted as FAT32, which cannot hold files over 4 GB. Format it as NTFS or exFAT first. Formatting erases the drive.")
        self._after_interruption(con)
        for t in ("here", "there"):
            con.execute(f"CREATE TEMP TABLE {t}(folder TEXT, name TEXT, size INTEGER, mtime INTEGER, PRIMARY KEY(folder, name)) WITHOUT ROWID")  # nosec B608
        total = self._scan(self.root, con, "here", "scan")
        self._scan(self.dest / FILES, con, "there", "scan_drive")
        if self.stop():
            return self._result(con, 0, 0, 0, 0, True)
        known = con.execute("SELECT COUNT(*) FROM files WHERE removed IS NULL").fetchone()[0]
        if not total and known:
            raise BackupError("The archive folder is empty, but the backup is not. Nothing was changed. Check the archive location in Settings.")
        con.execute("""CREATE TEMP TABLE todo AS SELECT h.folder, h.name, h.size, h.mtime, f.sha256 old_sum, f.size old_size, t.size there
          FROM here h LEFT JOIN files f ON f.folder=h.folder AND f.name=h.name LEFT JOIN there t ON t.folder=h.folder AND t.name=h.name
          WHERE f.name IS NULL OR f.size<>h.size OR f.mtime<>h.mtime OR t.name IS NULL OR t.size<>h.size ORDER BY h.folder, h.name""")
        todo, size = con.execute("SELECT COUNT(*), COALESCE(SUM((size + ?) / ? * ?), 0) FROM todo", (vol["block"] - 1, vol["block"], vol["block"])).fetchone()
        isize = os.path.getsize(self.index)
        if size + isize + SPARE > vol["free"]:
            gb = lambda n: f"{n / (1 << 30):.1f} GB"
            raise BackupError(f"There is not enough room on the drive. Needed: {gb(size + isize + SPARE)}. Free: {gb(vol['free'])}. Nothing was copied.")
        run = con.execute("INSERT INTO runs(started, source, copied, bytes, problems) VALUES (?,?,0,0,0)", (now(), str(self.root))).lastrowid
        con.commit()
        (self.dest / "README.txt").write_text(README, encoding="utf-8")
        copied, done_bytes = self._copy_all(con, run, todo)
        if self.stop():
            return self._result(con, run, total, copied, done_bytes, True)
        # only now, after both sides were listed in full, is something known to be gone
        con.execute("UPDATE files SET removed=? WHERE removed IS NULL AND NOT EXISTS (SELECT 1 FROM here h WHERE h.folder=files.folder AND h.name=files.name)", (now(),))
        con.execute("UPDATE files SET removed=NULL WHERE removed IS NOT NULL AND EXISTS (SELECT 1 FROM here h WHERE h.folder=files.folder AND h.name=files.name)")
        con.commit()
        self._compare_with_index(con)
        if not self._copy_index(con):
            return self._result(con, run, total, copied, done_bytes, True)
        con.execute("UPDATE runs SET finished=?, copied=?, bytes=?, problems=? WHERE id=?", (now(), copied, done_bytes, self.nproblems, run))
        con.commit()
        return self._result(con, run, total, copied, done_bytes, False)

    def _copy_all(self, con, run, todo):
        read = con.execute("SELECT * FROM todo")
        n = copied = size = 0
        self.note(step="copy", done=0, total=todo)
        with ThreadPoolExecutor(LocalBackend.parallel_writes) as pool:
            while (part := read.fetchmany(GROUP)) and not self.stop():
                rows, kept = [], []
                for job, result, old in pool.map(self._copy, [tuple(r) for r in part]):
                    n += 1
                    if isinstance(result, OSError):
                        self.problem(f"{job[0]}/{job[1]}", result)
                        continue
                    rows.append((job[0], job[1], job[2], job[3], result, run))
                    copied += 1
                    size += job[2]
                    if old:
                        kept.append(old)
                    if n % 50 == 0:
                        self.note(step="copy", done=n, total=todo, bytes=size)
                con.executemany("INSERT OR REPLACE INTO files(folder, name, size, mtime, sha256, run, removed) VALUES (?,?,?,?,?,?,NULL)", rows)
                con.executemany("INSERT OR REPLACE INTO older(path, size, sha256) VALUES (?,?,?)", kept)
                con.execute("UPDATE runs SET copied=?, bytes=? WHERE id=?", (copied, size, run))
                con.commit()
                self.note(step="copy", done=n, total=todo, bytes=size)
        return copied, size

    def _compare_with_index(self, con):
        """The index knows what every attachment should be and which files must exist. Differences are reported, not changed."""
        ix = sqlite3.connect(_uri(self.index, "mode=ro"), uri=True)
        try:
            self.note(step="compare", done=0, total=0)
            get = "SELECT sha256 FROM files WHERE folder=? AND name=? AND removed IS NULL"
            for sql in ("SELECT DISTINCT rel_path, sha256 FROM attachments", "SELECT rel_path, NULL FROM messages",
                        "SELECT readable_path, NULL FROM messages WHERE COALESCE(readable_path,'')<>''",
                        "SELECT rel_path, NULL FROM contacts", "SELECT vcf_path, NULL FROM contacts"):
                for rel, digest in ix.execute(sql):
                    if not rel:
                        continue
                    folder, _, name = rel.rpartition("/")
                    r = con.execute(get, (folder, name)).fetchone()
                    if not r and os.name == "nt":  # Windows does not tell upper from lower case
                        r = con.execute(get.replace("name=?", "name=? COLLATE NOCASE"), (folder, name)).fetchone()
                    if not r:
                        self.problem(rel, "listed in the search index, but not among the archive files")
                    elif digest and r[0] != digest:
                        self.problem(rel, "the archive file is not the one that was imported")
        finally:
            ix.close()

    def _copy_index(self, con) -> bool:
        new = self.dest / (INDEX + ".new")
        new.unlink(missing_ok=True)
        src, out = sqlite3.connect(str(self.index), timeout=60), sqlite3.connect(str(new))

        class Stop(Exception):
            pass

        def tick(_status, left, total):
            self.note(step="index", done=total - left, total=total)
            if self.stop():
                raise Stop
        try:
            src.backup(out, pages=4096, progress=tick)
            out.execute("PRAGMA journal_mode=DELETE")
            out.commit()
            self.note(step="index_check", done=0, total=0)
            result = out.execute("PRAGMA quick_check(1)").fetchone()[0]
            if result != "ok":
                raise BackupError(f"The copy of the search index is damaged: {result}. Start the backup again.")
        except Stop:
            return False
        except sqlite3.Error as e:
            self._ready()
            raise BackupError(f"The search index could not be copied: {e}. Start the backup again.")
        finally:
            src.close()
            out.close()
            if self.stop():
                new.unlink(missing_ok=True)
        digest = self._hash(lp(new))
        os.replace(new, self.dest / INDEX)
        shutil.copyfile(self.config_file, self.dest / SETTINGS)
        _set_fact(con, "index_sha256", digest)
        return True

    def _result(self, con, run, total, copied, size, stopped):
        gone = con.execute("SELECT COUNT(*) FROM files WHERE removed IS NOT NULL").fetchone()[0]
        return {"stopped": stopped, "total": total, "copied": copied, "bytes": size, "removed_kept": gone,
                "problems": self.nproblems, "problem_list": self.problems}


# ---- checking and cleaning up -----------------------------------------------------------
def check(path, progress=None, should_stop=None) -> dict:
    """Read every file on the drive and compare it with its checksum. What is wrong is copied again by the next backup."""
    dest = location(path)
    if not (dest / LIST).is_file():
        raise BackupError("There is no backup in that folder.")
    note, stop = progress or (lambda **kw: None), should_stop or (lambda: False)
    con, run = _open_list(dest), Run(dest, dest, dest / INDEX, dest / SETTINGS, wait=0)
    try:
        total = con.execute("SELECT (SELECT COUNT(*) FROM files) + (SELECT COUNT(*) FROM older)").fetchone()[0]
        n = size = 0

        def one(r):
            try:
                return r, "" if run._hash(lp(dest / r["path"])) == r["sha256"] else "the content has changed"
            except OSError as e:
                return r, "missing" if is_gone(e) else e.strerror or str(e)
        read = con.execute("SELECT ?||'/'||folder||'/'||name path, folder, name, size, sha256 FROM files UNION ALL SELECT path, '', '', size, sha256 FROM older", (FILES,))
        bad = []
        with ThreadPoolExecutor(4) as pool:
            while (part := read.fetchmany(GROUP)) and not stop():
                for r, error in pool.map(one, part):
                    n += 1
                    size += r["size"]
                    if error:
                        run.problem(r["path"], error)
                        bad.append((r["folder"], r["name"]))
                if not run._up(dest):
                    raise Unreachable("The backup drive stopped answering. Connect it and start the check again.")
                note(step="check", done=n, total=total, bytes=size)
        if not stop():
            note(step="index_check", done=0, total=0)
            want = _fact(con, "index_sha256")
            if want and (not (dest / INDEX).is_file() or run._hash(lp(dest / INDEX)) != want):
                run.problem(INDEX, "missing or changed")
        con.executemany("UPDATE files SET sha256='', mtime=-1 WHERE folder=? AND name=? AND removed IS NULL", bad)
        if not stop():
            _set_fact(con, "checked", now() if not run.nproblems else "")
        con.commit()
        return {"stopped": stop(), "checked": n, "total": total, "bytes": size, "problems": run.nproblems, "problem_list": run.problems}
    finally:
        con.close()


def clean_up(path, root, index: Path, progress=None, should_stop=None) -> dict:
    """Delete from the drive what is no longer in the archive. Every file is looked up in the archive once more first."""
    dest, root = location(path), Path(root)
    note, stop = progress or (lambda **kw: None), should_stop or (lambda: False)
    if not (dest / LIST).is_file():
        raise BackupError("There is no backup in that folder.")
    look = Run(root, dest, index, dest / SETTINGS, wait=0)
    con = _open_list(dest)
    ix = sqlite3.connect(_uri(index, "mode=ro"), uri=True)
    try:
        last = con.execute("SELECT source, finished FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if not last or not last["finished"]:
            raise BackupError("The last backup did not finish. Run the backup first, then clean up.")
        if os.path.normcase(last["source"]) != os.path.normcase(str(root)):
            raise BackupError(f"This backup was made from {last['source']}, not from the archive that is connected now. Nothing was deleted.")
        if not (root / "_data").is_dir():
            raise BackupError("The archive cannot be reached. Nothing was deleted.")
        gone = con.execute("SELECT folder, name, size FROM files WHERE removed IS NOT NULL").fetchall()
        older = con.execute("SELECT path, size FROM older").fetchall()
        total, deleted, size, kept = len(gone) + len(older), 0, 0, 0

        def remove(p: Path):
            try:
                os.unlink(lp(p))
            except OSError as e:
                if not is_gone(e) or not look._up(dest):
                    raise BackupError(f"{p} could not be deleted: {e.strerror or e}")
        for n, r in enumerate(gone, 1):
            if stop():
                break
            rel = f"{r['folder']}/{r['name']}"
            try:
                os.stat(lp(root / rel))
                absent = False
            except OSError as e:
                absent = is_gone(e)
                if not absent:
                    raise BackupError("The archive stopped answering. The rest was not deleted.")
            used = any(ix.execute(q, (rel,)).fetchone() for q in (
                "SELECT 1 FROM attachments WHERE rel_path=?", "SELECT 1 FROM messages WHERE readable_path=?", "SELECT 1 FROM messages WHERE rel_path=?"))
            if not absent or used:
                kept += 1
                continue
            if not look._up(root):
                raise BackupError("The archive stopped answering. The rest was not deleted.")
            remove(dest / FILES / rel)
            con.execute("DELETE FROM files WHERE folder=? AND name=?", (r["folder"], r["name"]))
            deleted += 1
            size += r["size"]
            if n % 100 == 0:
                con.commit()
                note(step="clean", done=n, total=total)
        for n, r in enumerate(older, len(gone) + 1):
            if stop():
                break
            if not r["path"].startswith(OLDER + "/") or ".." in r["path"].split("/"):
                raise BackupError("The backup's list of files holds an unexpected path. Nothing more was deleted.")
            remove(dest / r["path"])
            con.execute("DELETE FROM older WHERE path=?", (r["path"],))
            deleted += 1
            size += r["size"]
            if n % 100 == 0:
                con.commit()
                note(step="clean", done=n, total=total)
        con.commit()
        if (dest / OLDER).is_dir():
            for folder, _, _ in os.walk(lp(dest / OLDER), topdown=False):
                try:
                    os.rmdir(folder)  # only succeeds when empty
                except OSError:
                    continue
        return {"stopped": stop(), "deleted": deleted, "bytes": size, "kept": kept}
    finally:
        ix.close()
        con.close()


# ---- reading a backup -------------------------------------------------------------------
class ReadOnlyBackend(LocalBackend):
    """The files of a backup. Nothing can be written, renamed or deleted through it."""
    kind = "backup"

    def __init__(self, root):
        self.root, self._folders = Path(root).resolve(), {}

    def _no(self, *_):
        raise BackendError("This is a backup. It is open for reading only.")

    check = write = delete = move = _no

    def mkdir(self, rel):
        """The store asks for its folders; a backup has them already."""


def open_backup(path) -> dict:
    """The parts the app needs to show a backup. Raises BackupError when it is not complete."""
    dest = location(path)
    if not (dest / LIST).is_file() or not (dest / FILES).is_dir():
        raise BackupError("There is no Email Archive backup in that folder.")
    if not (dest / INDEX).is_file():
        raise BackupError("This backup was never finished, so it cannot be searched yet. Run the backup again. The emails can be opened in files\\messages with a browser.")
    con = None
    try:
        con = open_readonly(dest / INDEX)
        con.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
        con.execute("SELECT 1 FROM msg_fts LIMIT 1").fetchone()
        con.close()
        con = open_readonly(dest / LIST)
        r = con.execute("SELECT finished FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error as e:
        raise BackupError(f"The backup's search index cannot be read: {e}")
    finally:
        if con:
            con.close()
    return {"folder": str(dest), "index": dest / INDEX, "backend": ReadOnlyBackend(dest / FILES), "made": r[0] if r else ""}


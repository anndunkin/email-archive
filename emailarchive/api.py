import hashlib, json, os, secrets, shutil, sys, tempfile, threading, time, traceback
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, addressbook, backup, cleanup, contacts, db, files, ingest, msg_reader, readable, search as search_mod, style, ugos, update
from .backends import BackendError, LocalBackend, ReauthRequired
from .config import Config
from .store import Store, StoreError, safe_filename

STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

READING = ("/api/backup/status", "/api/backup/open", "/api/backup/close", "/api/attachments/open")  # allowed while a backup is open
UNSAFE_TO_OPEN = set("""exe com bat cmd msi msp scr ps1 psm1 vbs vbe js jse wsf wsh hta jar lnk reg dll cpl msc pif
appx msix docm xlsm pptm dotm xlam html htm xhtml svg mht mhtml url scf gadget application chm""".split())


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def host_name(value: str) -> str:
    """The name in a Host header, without the port."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def allowed_hosts() -> set:
    """Names under which the app answers: this computer, and for a server the names in EMAILARCHIVE_ALLOWED_HOSTS."""
    extra = {host_name(h) for h in os.environ.get("EMAILARCHIVE_ALLOWED_HOSTS", "").split(",") if h.strip()}
    if any("*" in h for h in extra):
        raise ValueError("EMAILARCHIVE_ALLOWED_HOSTS needs full names or addresses, without *")
    return {*LOCAL_HOSTS, *extra}


MAIL_FILES = (".pst", ".ost", ".msg")


def has_loose_mail(folder: Path) -> bool:
    try:
        return bool(msg_reader.find_files(folder))
    except OSError as exc:
        raise HTTPException(400, f"Cannot read every folder in there: {exc.filename or folder}: {exc.strerror or exc}")


def open_file(path: str):
    """Open a file with the default program. Replaced in tests."""
    if hasattr(os, "startfile"):
        os.startfile(path)  # nosec B606 - a plain data file chosen by the user, executables are refused above
    else:
        import subprocess  # nosec B404
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])  # nosec B603 B607


def open_folder() -> Path:
    return Path(tempfile.gettempdir()) / "EmailArchive-open"


def list_local(path: str, with_mail: bool = False) -> dict:
    """Subfolders (and mail files) of a local or network folder. An empty path lists the drives."""
    if not path:
        if os.name == "nt":
            drives = [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]
        else:
            drives = ["/"]
        return {"path": "", "parent": None, "folders": [{"name": d, "path": d} for d in drives], "files": []}
    p = Path(path)
    if not p.is_absolute():
        raise HTTPException(400, "Enter a full path such as D:\\Mail or \\\\nas\\share")
    try:
        entries = sorted(os.scandir(p), key=lambda e: e.name.lower())
    except OSError as exc:
        raise HTTPException(400, f"Cannot open that location: {exc.strerror or exc}")
    folders, found = [], []
    for e in entries[:5000]:
        try:
            if e.is_dir():
                folders.append({"name": e.name, "path": str(Path(e.path))})
            elif with_mail and e.name.lower().endswith(MAIL_FILES):
                found.append({"name": e.name, "path": str(Path(e.path))})
        except OSError:
            continue
    parent = str(p.parent) if p.parent != p else ""
    return {"path": str(p), "parent": parent, "folders": folders, "files": found}


def create_app(config: Config = None, token: str = None) -> FastAPI:
    cfg = config or Config()
    token = token if token is not None else os.environ.get("EMAILARCHIVE_TOKEN", "")
    app = FastAPI(title="Email Archive", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    hosts = allowed_hosts()
    jobs = {}
    opened = {}  # the backup that is open for reading, if any

    def get_con():
        con = backup.open_readonly(opened["index"]) if opened else db.connect(cfg.index_path)
        try:
            yield con
        finally:
            con.close()

    state = {"backend": None, "store": None, "mode": None}
    on_nas = os.environ.get("EMAILARCHIVE_AUTOCONNECT") == "home"  # server running on the NAS itself

    def setup_needed():
        return cfg.uses_default_store and not on_nas and not cfg.data.get("allow_local_store")

    def _busy():
        return any(j["status"] in ("queued", "hashing", "running") for j in jobs.values())

    def _not_during_backup():
        if any(j.get("phase") == "backup" and j["status"] == "running" for j in jobs.values()):
            raise HTTPException(409, "A backup is running. Try again when it is finished, or stop it.")

    def _connect_home():
        try:
            backend = LocalBackend(cfg.store_root)
            backend.check()
            _attach(backend, "home")
        except (OSError, BackendError, StoreError) as e:
            raise HTTPException(400, f"The home location is not reachable: {e}")
        return {"mode": "home", "where": backend.describe()}

    def get_store():
        if opened:
            return opened["store"]
        if state["store"] is None:
            raise HTTPException(409, detail={"code": "no_location", "message": "Choose where the archive files are (home network or away)."})
        return state["store"]

    def _attach(backend, mode):
        old = state["backend"]
        if old is not None and hasattr(old, "close"):
            old.close()
        state.update(backend=backend, store=Store(backend), mode=mode)

    def _remote_base():
        override = os.environ.get("EMAILARCHIVE_REMOTE_BASE_URL")
        if override:
            return override
        return ugos.resolve_base_url(ugos.alias_from_link(cfg.data.get("remote_link", "")))

    start_con = db.connect(cfg.index_path)
    ingest.mark_interrupted(start_con)
    if not start_con.execute("SELECT 1 FROM messages LIMIT 1").fetchone():
        update.mark_done(start_con)  # a new archive has nothing to bring up to date
    start_con.close()
    shutil.rmtree(open_folder(), ignore_errors=True)  # copies made to open attachments last time
    if on_nas:
        _attach(LocalBackend(cfg.store_root), "home")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # A web page can point its own name at this computer (DNS rebinding) and would then count as the app's own page.
        if host_name(request.headers.get("host", "")) not in hosts:
            return JSONResponse({"detail": "This address is not allowed. On a server, add it to EMAILARCHIVE_ALLOWED_HOSTS."}, status_code=400)
        # Other web pages may not even start a request here: listing a folder can make Windows sign in to another computer.
        if request.url.path.startswith(("/api/", "/view/")) and request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return JSONResponse({"detail": "Requests from other web pages are refused."}, status_code=403)
        if request.url.path.startswith("/api/"):
            if token and not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
            if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "emailarchive":
                return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
            if opened and request.method not in ("GET", "HEAD") and request.url.path not in READING:
                return JSONResponse({"detail": "A backup is open, for reading only. Close it first."}, status_code=409)
        resp = await call_next(request)
        if request.url.path.startswith("/view/"):  # the sandboxed message page has its own, stricter policy
            resp.headers["Content-Security-Policy"] = readable.VIEW_CSP
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        else:
            resp.headers["Content-Security-Policy"] = CSP
            resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(ReauthRequired)
    async def reauth(request, exc):
        return JSONResponse({"detail": {"code": "reauth", "message": str(exc)}}, status_code=423)

    @app.exception_handler(BackendError)
    async def backend_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    @app.exception_handler(StoreError)
    async def store_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/info")
    def info(con=Depends(get_con)):
        c = lambda t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # nosec B608 - fixed table names
        return {"version": __version__, "messages": c("messages"), "attachments": c("attachments"),
                "addresses": c("addresses"), "contacts": c("contacts"), "deleted": c("deleted"), "skip_folders": cfg.data["skip_folders"], "postal": c("postal"), "store_root": str(cfg.store_root),
                "index_path": str(cfg.index_path), "index_notice": _notice(), "update_needed": not opened and update.is_needed(con), "my_addresses": cfg.my_addresses, "auth_required": bool(token),
                "backup_view": {"folder": opened["folder"], "made": opened["made"]} if opened else None,
                "location": {"connected": bool(opened) or state["store"] is not None, "mode": "backup" if opened else state["mode"], "setup_needed": setup_needed(),
                             "where": opened["folder"] if opened else state["backend"].describe() if state["backend"] else ""},
                "remote": {"link": cfg.data.get("remote_link", ""), "username": cfg.data.get("remote_username", ""),
                           "path": cfg.data.get("remote_path", "")}}

    def _notice():
        f = cfg.index_path.parent / "index-reset-notice.txt"
        return f.read_text(encoding="utf-8") if f.exists() else ""

    @app.post("/api/notice/dismiss")
    def dismiss_notice():
        (cfg.index_path.parent / "index-reset-notice.txt").unlink(missing_ok=True)
        return {"ok": True}

    SETTINGS = ("store_root", "remote_link", "remote_username", "remote_path", "my_addresses", "skip_folders")

    def _settings():
        return {k: str(cfg.store_root) if k == "store_root" else cfg.data.get(k, "") for k in SETTINGS}

    @app.get("/api/settings")
    def read_settings():
        """Only the settings: no counting, so the page has them at once, however large the archive is."""
        return {**_settings(), "index_path": str(cfg.index_path), "setup_needed": setup_needed(), "backup_folder": cfg.data["backup_folder"]}

    @app.post("/api/settings")
    def settings(body: dict):
        """Saves every valid value. What is wrong with the others is in errors, by field; those keep their saved value."""
        kw, errors = {}, {}
        for k in SETTINGS:
            if k not in body:
                continue
            if k in ("my_addresses", "skip_folders"):
                if isinstance(body[k], list):
                    kw[k] = [str(a) for a in body[k]]
                else:
                    errors[k] = "A list is expected"
            else:
                kw[k] = str(body[k]).strip()
        if "store_root" in kw and not kw["store_root"]:
            errors["store_root"] = "The archive location is empty"
        if kw.get("remote_link"):
            try:
                ugos.alias_from_link(kw["remote_link"])
            except BackendError as e:
                errors["remote_link"] = str(e)
        moved = bool(kw.get("store_root")) and Path(kw["store_root"]) != cfg.store_root
        if moved and _busy():
            errors["store_root"] = "An import, update or backup is running. Change the archive location after it finishes."
        moved = moved and "store_root" not in errors
        try:
            cfg.update(**{k: v for k, v in kw.items() if k not in errors})
        except OSError as e:
            raise HTTPException(500, f"The settings could not be saved: {e}")
        warning = ""
        if moved and state["mode"] in (None, "home"):  # use the new location now, never keep writing to the old one
            state.update(backend=None, store=None, mode=None)
            try:
                _connect_home()
            except HTTPException as e:
                warning = e.detail
        return {"ok": not errors, "errors": errors, "warning": warning, "settings": _settings()}

    # ---- archive location: home network or away ----------------------------------------
    @app.post("/api/location/home")
    def location_home(body: dict = Body(default={})):
        if setup_needed():
            if body.get("allow_local") is not True:
                raise HTTPException(400, "No archive location has been chosen yet. Set your NAS folder in Settings.")
            cfg.update(allow_local_store=True)
        return _connect_home()

    @app.post("/api/location/away")
    def location_away(body: dict):
        link, user, path = (cfg.data.get(k, "") for k in ("remote_link", "remote_username", "remote_path"))
        if not (link and user and path):
            raise HTTPException(400, "Set the UGREENlink address, username and NAS folder in Settings first")
        password, otp = str(body.get("password", "")), str(body.get("otp", ""))
        if not password:
            raise HTTPException(400, "Enter your NAS password")
        backend = ugos.UgosBackend(_remote_base(), path)
        try:
            backend.login(user, password, otp)
            backend.check()
        except Exception:
            backend.close()
            raise
        _attach(backend, "away")
        return {"mode": "away", "where": backend.describe()}

    @app.post("/api/location/disconnect")
    def location_disconnect():
        old = state["backend"]
        if old is not None and hasattr(old, "close"):
            old.close()
        state.update(backend=None, store=None, mode=None)
        return {"ok": True}

    @app.get("/api/remote/roots")
    def remote_roots():
        b = state["backend"]
        if not isinstance(b, ugos.UgosBackend):
            raise HTTPException(409, "Connect to the NAS in away mode first")
        return {"roots": b.roots()}

    # ---- ingest -------------------------------------------------------------------------
    def run_job(job_id, pst_path, store, cleanup=None, force=False, display_name=None):
        con = db.connect(cfg.index_path)
        try:
            jobs[job_id].update(status="hashing", phase="hashing")
            res = ingest.ingest_pst(con, store, pst_path, cfg.my_addresses,
                                    progress=lambda i: jobs[job_id].update(i, status="hashing" if i["phase"] == "hashing" else "running"),
                                    force=force, display_name=display_name, skip_folders=cfg.data["skip_folders"],
                                    should_stop=lambda: jobs[job_id].get("stop", False))
            jobs[job_id].update(status="stopped" if res["stopped"] else "done", result=res)
        except ingest.AlreadyIngested as dup:
            src = dup.source
            jobs[job_id].update(status="skipped", reason="This file was already ingested (identical content)",
                                previously={k: src[k] for k in ("name", "imported_at", "total", "added")})
        except Exception as exc:
            traceback.print_exc()
            jobs[job_id].update(status="error", error=str(exc))
        finally:
            con.close()
            if cleanup:
                shutil.rmtree(cleanup, ignore_errors=True)

    def start(pst_path, cleanup=None, force=False, display_name=None):
        store = get_store()
        _not_during_backup()
        if any(j.get("phase") in ("removing", "updating") for j in jobs.values() if j["status"] == "running"):
            raise HTTPException(409, "The archive is being updated. Try again when that is finished.")
        job_id = secrets.token_hex(6)
        jobs[job_id] = {"status": "queued", "phase": "queued", "processed": 0, "started": time.time(),
                        "file": display_name or Path(pst_path).name}
        threading.Thread(target=run_job, args=(job_id, pst_path, store, cleanup, force, display_name), daemon=True).start()
        return {"job": job_id}

    @app.post("/api/ingest/path")
    def ingest_path(body: dict):
        p = Path(str(body.get("path", "")))
        if not str(p.name) or not (p.is_file() and p.suffix.lower() in MAIL_FILES or p.is_dir()):
            raise HTTPException(400, "Path must be an existing .pst, .ost or .msg file, or a folder of .msg files")
        if p.is_dir() and not has_loose_mail(p):
            raise HTTPException(400, "There are no .msg files in that folder. To import a .pst file, pick the file itself.")
        return start(p, force=body.get("force") is True)

    @app.post("/api/ingest/upload")
    async def ingest_upload(file: UploadFile, force: bool = False):
        if not (file.filename or "").lower().endswith(MAIL_FILES):
            raise HTTPException(400, "Only .pst, .ost and .msg files are accepted")
        tmp = Path(tempfile.mkdtemp(prefix="ea_"))
        dest = tmp / ("upload" + file.filename[-4:].lower())
        with open(dest, "wb") as out:
            while chunk := await file.read(1 << 20):
                out.write(chunk)
        return start(dest, cleanup=tmp, force=force, display_name=Path(file.filename).name)

    @app.get("/api/cleanup/folders")
    def cleanup_count(con=Depends(get_con)):
        """What is in the archive from the folders that Settings leaves out."""
        found = cleanup.in_folders(con, cfg.data["skip_folders"])
        return {"folders": found["folders"], "total": len(found["ids"])}

    @app.post("/api/cleanup/folders")
    def cleanup_run(body: dict):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Removing emails must be confirmed")
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        store, names = get_store(), list(cfg.data["skip_folders"])
        job_id = secrets.token_hex(6)
        jobs[job_id] = {"status": "running", "phase": "removing", "started": time.time(), "done": 0, "total": 0, "step": "files"}

        def run():
            con = db.connect(cfg.index_path)
            note = lambda step, done, total: jobs[job_id].update(step=step, done=done, total=total)
            try:
                removed = cleanup.remove_messages(con, store, cleanup.in_folders(con, names)["ids"], note)
                if removed:
                    note("addresses", 0, 0)
                    cleanup.rebuild_addresses(con, note)
                jobs[job_id].update(status="done", removed=removed)
            except Exception as exc:
                traceback.print_exc()
                jobs[job_id].update(status="error", error=str(exc))
            finally:
                con.close()
        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    @app.post("/api/deleted/forget")
    def deleted_forget(body: dict, con=Depends(get_con)):
        """Let imports bring back emails that were deleted."""
        if body.get("confirm") is not True:
            raise HTTPException(400, "This must be confirmed")
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        db.begin(con)
        n = con.execute("DELETE FROM deleted").rowcount
        con.commit()
        return {"forgotten": n}

    @app.post("/api/update")
    def update_run():
        """Add categories, normal files for pasted pictures and the text of signed emails to what is already saved."""
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        store = get_store()
        job_id = secrets.token_hex(6)
        jobs[job_id] = {"status": "running", "phase": "updating", "started": time.time(), "done": 0, "total": 0, "step": "categories"}

        def run():
            con = db.connect(cfg.index_path)
            try:
                res = update.run(con, store, lambda step, done, total: jobs[job_id].update(step=step, done=done, total=total),
                                 lambda: jobs[job_id].get("stop", False))
                jobs[job_id].update(status="stopped" if res["stopped"] else "done", updated=res)
            except Exception as exc:
                traceback.print_exc()
                jobs[job_id].update(status="error", error=str(exc))
            finally:
                con.close()
        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    @app.get("/api/sources/{source_id}/damaged")
    def damaged(source_id: int, con=Depends(get_con)):
        return {"items": ingest.damaged_items(con, source_id)}

    @app.get("/api/sources")
    def sources(con=Depends(get_con)):
        return {"sources": ingest.list_sources(con)}

    @app.post("/api/sources/check")
    def check_sources(body: dict):
        """Check a mail file, every .pst and .ost in a folder, or a folder of .msg files, against the files already ingested."""
        p = Path(str(body.get("path", "")))
        if p.is_dir():
            paths = sorted(x for x in p.iterdir() if x.suffix.lower() in (".pst", ".ost") and x.is_file())
            if not paths and has_loose_mail(p):
                paths = [p]
        elif p.suffix.lower() in MAIL_FILES and p.is_file():
            paths = [p]
        else:
            raise HTTPException(400, "Path must be a .pst, .ost or .msg file, or a folder")
        job_id = secrets.token_hex(6)
        jobs[job_id] = {"status": "checking", "processed": 0, "total": len(paths)}

        def run():
            con = db.connect(cfg.index_path)
            try:
                res = ingest.check_files(con, paths, progress=lambda n: jobs[job_id].update(processed=n))
                jobs[job_id].update(status="done", files=res)
            except Exception as exc:
                jobs[job_id].update(status="error", error=str(exc))
            finally:
                con.close()
        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        if job_id not in jobs:
            raise HTTPException(404, "Unknown job")
        return {**jobs[job_id], "elapsed": round(time.time() - jobs[job_id].get("started", time.time()), 1)}

    @app.post("/api/jobs/{job_id}/stop")
    def stop_job(job_id: str):
        """Finish the group being saved, then stop. Importing the same file again continues from there."""
        if job_id not in jobs:
            raise HTTPException(404, "Unknown job")
        jobs[job_id]["stop"] = True
        return {"stopping": True}

    # ---- backup -------------------------------------------------------------------------
    def _backup_job(work):
        """Run work(progress, should_stop) in the background, as one job that keeps imports and deletions away."""
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        job_id = secrets.token_hex(6)
        jobs[job_id] = job = {"status": "running", "phase": "backup", "step": "start", "started": time.time(), "done": 0, "total": 0}

        def run():
            try:
                res = work(lambda **kw: job.update(kw), lambda: job.get("stop", False))
                job.update(status="stopped" if res["stopped"] else "done", backup=res)
            except Exception as exc:
                if not isinstance(exc, backup.BackupError):
                    traceback.print_exc()
                job.update(status="error", error=str(exc))
        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    def _home_root():
        b = state["backend"]
        if b is None:
            raise HTTPException(409, detail={"code": "no_location", "message": "Connect to the archive files first."})
        if not isinstance(b, LocalBackend):
            raise HTTPException(400, "A backup needs the NAS folder (home or Tailscale). Choose it with Change location.")
        return b.root

    def _place(body):
        try:
            return backup.location(body.get("path", ""))
        except backup.BackupError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/backup/status")
    def backup_status(body: dict):
        try:
            return backup.status(body.get("path", ""))
        except (backup.BackupError, OSError) as e:
            raise HTTPException(400, str(e))

    @app.post("/api/backup/run")
    def backup_run(body: dict):
        root, dest = _home_root(), _place(body)
        try:
            backup.check_place(dest, root, cfg.config_dir)
        except backup.BackupError as e:
            raise HTTPException(400, str(e))
        if backup.encryption(dest) != "on" and body.get("not_encrypted") is not True:
            raise HTTPException(400, detail={"code": "not_encrypted", "message": "This drive does not seem to be encrypted. Anyone who finds it can read your email."})
        job = _backup_job(lambda progress, stop: backup.Run(root, dest, cfg.index_path, cfg.path, progress, stop).go())
        cfg.update(backup_folder=str(dest))
        return job

    @app.post("/api/backup/check")
    def backup_check(body: dict):
        dest = _place(body)
        return _backup_job(lambda progress, stop: {"kind": "check", **backup.check(dest, progress, stop)})

    @app.post("/api/backup/clean")
    def backup_clean(body: dict):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Deletion must be confirmed")
        root, dest = _home_root(), _place(body)
        return _backup_job(lambda progress, stop: {"kind": "clean", **backup.clean_up(dest, root, cfg.index_path, progress, stop)})

    @app.post("/api/backup/open")
    def backup_open(body: dict):
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        try:
            found = backup.open_backup(body.get("path", ""))
        except (backup.BackupError, OSError) as e:
            raise HTTPException(400, str(e))
        new = {**found, "store": Store(found["backend"])}
        opened.update(new)
        return {"folder": found["folder"], "made": found["made"]}

    @app.post("/api/backup/close")
    def backup_close():
        opened.clear()
        return {"ok": True}

    # ---- search / read ------------------------------------------------------------------
    @app.get("/api/search")
    def search(q: str = "", sender: str = "", date_from: str = "", date_to: str = "", attachments: bool = False,
               attachment_name: str = "", kind: str = "", limit: int = 50, offset: int = 0, con=Depends(get_con)):
        return search_mod.search(con, q, sender, date_from, date_to, attachments, limit, offset, attachment_name, kind)

    @app.get("/api/messages/{msg_id}")
    def message(msg_id: str, con=Depends(get_con)):
        """Served from the local index so reading works even when the NAS is unreachable."""
        row = con.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        rec = [dict(r) for r in con.execute("SELECT kind, name, email FROM recipients WHERE msg_id=?", (msg_id,))]
        att = [dict(r) for r in con.execute("SELECT orig_name, rel_path, size, sha256 FROM attachments WHERE msg_id=?", (msg_id,))]
        return {k: row[k] for k in ("id", "message_id", "subject", "sender_name", "sender_email", "date", "folder", "body", "readable_path")} | \
               {"recipients": rec, "attachments": att, "date_approximate": bool(row["date_approximate"]), "attached_only": bool(row["attached_only"]),
                "links": [dict(r) for r in con.execute("SELECT name, url FROM web_links WHERE msg_id=? ORDER BY pos", (msg_id,))],
                "attached_emails": [dict(r) for r in con.execute(
                    "SELECT m.id, a.name, m.subject, m.date FROM attached_emails a JOIN messages m ON m.id=a.child_id WHERE a.parent_id=? ORDER BY a.pos", (msg_id,))],
                "attached_to": [dict(r) for r in con.execute(
                    "SELECT m.id, m.subject, m.date FROM attached_emails a JOIN messages m ON m.id=a.parent_id WHERE a.child_id=? ORDER BY m.date", (msg_id,))]}

    @app.get("/view/{msg_id}")
    def view(msg_id: str, t: str = "", con=Depends(get_con)):
        """The email as it was written, for the sandboxed frame in the reader. Served from the local index."""
        if token and not secrets.compare_digest(t, token):
            raise HTTPException(401, "Unauthorized")
        row = con.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        rec = {k: row[k] for k in ("id", "subject", "sender_name", "sender_email", "date", "date_approximate", "folder", "body", "body_html")}
        rec["body_html"] = rec["body_html"] or ""
        rec["recipients"] = [dict(r) for r in con.execute("SELECT kind, name, email FROM recipients WHERE msg_id=?", (msg_id,))]
        rec["attachments"] = [dict(r) for r in con.execute("SELECT orig_name, rel_path, size FROM attachments WHERE msg_id=?", (msg_id,))]
        return Response(readable.render_page(rec, links=False), media_type="text/html; charset=utf-8")

    @app.post("/api/attachments/open")
    def open_attachment(body: dict, con=Depends(get_con)):
        """Open an attachment with the program Windows uses for that file type. Programs and scripts are refused
        (they can be saved instead)."""
        path = str(body.get("path", ""))
        if not con.execute("SELECT 1 FROM attachments WHERE rel_path=?", (path,)).fetchone():
            try:  # a file in the attachments folder that is not in the index (seen in the Files tab)
                known = get_store().norm(path).startswith("attachments/") and get_store().exists(path) and not get_store().is_dir(path)
            except StoreError:
                known = False
            if not known:
                raise HTTPException(404, "Not found")
        if not get_store().exists(path):
            raise HTTPException(404, "The file is missing from the archive location: " + path)
        name = safe_filename(get_store().norm(path).rsplit("/", 1)[-1])
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in UNSAFE_TO_OPEN:
            raise HTTPException(400, f"For safety, .{ext} files are not opened from here. Use Save instead.")
        data = get_store().read(path)
        folder = open_folder() / hashlib.sha256(path.encode()).hexdigest()[:12]
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        target.write_bytes(data)
        try:
            open_file(str(target))
        except OSError as exc:
            raise HTTPException(500, f"Could not open the file: {exc}")
        return {"opened": name}

    @app.get("/api/localfs")
    def localfs(path: str = "", files_ext: str = ""):
        """Folders (and optionally mail files) on this computer or reachable network shares, for the in-app picker.
        Folder names only; no file contents are read."""
        return list_local(path, files_ext == "mail")

    @app.get("/api/attachments/download")
    def download(path: str, con=Depends(get_con)):
        if not con.execute("SELECT 1 FROM attachments WHERE rel_path=?", (path,)).fetchone():
            raise HTTPException(404, "Not found")
        store = get_store()
        name = store.norm(path).rsplit("/", 1)[-1]
        return Response(store.read(path), media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})

    # ---- file management ----------------------------------------------------------------
    @app.get("/api/files")
    def browse(path: str = "", con=Depends(get_con)):
        return files.browse(get_store(), path, con)

    @app.get("/api/files/message")
    def file_message(path: str, con=Depends(get_con)):
        """Which email a saved message page or technical record belongs to, so the Files tab can show it."""
        c = con.execute("SELECT id FROM contacts WHERE rel_path=? OR vcf_path=?", (path, path)).fetchone()
        if c:
            return {"contact": c["id"]}
        row = con.execute("SELECT id FROM messages WHERE readable_path=? OR rel_path=?", (path, path)).fetchone()
        if not row:
            raise HTTPException(404, "This file is not in the search index. Repair index on the Files tab adds it.")
        return {"id": row["id"]}

    @app.post("/api/files/rename")
    def rename(body: dict, con=Depends(get_con)):
        _not_during_backup()
        return {"path": files.rename(con, get_store(), body["path"], body["new_name"])}

    @app.post("/api/files/move")
    def move(body: dict, con=Depends(get_con)):
        _not_during_backup()
        return {"path": files.move(con, get_store(), body["path"], body["destination"])}

    @app.post("/api/files/delete")
    def delete(body: dict, con=Depends(get_con)):
        _not_during_backup()
        return files.delete(con, get_store(), body["path"], confirm=body.get("confirm") is True)

    @app.post("/api/files/remove-old-format")
    def remove_old_format(body: dict, con=Depends(get_con)):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Removing old files must be confirmed")
        _not_during_backup()
        return files.remove_old_format(con, get_store())

    @app.post("/api/files/verify")
    def verify(con=Depends(get_con)):
        return files.verify(con, get_store())

    @app.post("/api/files/repair")
    def repair(body: dict, con=Depends(get_con)):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Repair rebuilds the index and must be confirmed")
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        return files.repair(con, get_store(), cfg.my_addresses)

    # ---- address book -------------------------------------------------------------------
    @app.get("/api/contacts")
    def contact_list(q: str = "", kind: str = "", limit: int = 100, offset: int = 0, con=Depends(get_con)):
        return contacts.search(con, q, kind, limit, offset)

    @app.get("/api/addresses")
    def address_list(q: str = "", limit: int = 100, offset: int = 0, con=Depends(get_con)):
        return addressbook.search(con, q, limit, offset)

    @app.get("/api/contacts/{cid}")
    def contact(cid: str, con=Depends(get_con)):
        c = contacts.get(con, cid)
        if not c:
            raise HTTPException(404, "Not found")
        return c

    @app.post("/api/contacts/delete")
    def contact_delete(body: dict, con=Depends(get_con)):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Deletion must be confirmed")
        if _busy():
            raise HTTPException(409, "An import, update or backup is running. Try again when it is finished.")
        if not contacts.delete(con, get_store(), str(body.get("id", ""))):
            raise HTTPException(404, "Not found")
        return {"ok": True}

    # ---- exports ------------------------------------------------------------------------
    @app.get("/api/export/addresses.{fmt}")
    def export_addresses(fmt: str, con=Depends(get_con)):
        fn = {"csv": (addressbook.to_csv, "text/csv"), "vcf": (addressbook.to_vcard, "text/vcard"),
              "json": (addressbook.to_json, "application/json")}.get(fmt)
        if not fn:
            raise HTTPException(404, "Unknown format")
        return Response(fn[0](con), media_type=fn[1] + "; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="addresses.{fmt}"'})

    @app.get("/api/export/contacts.{fmt}")
    def export_contacts(fmt: str, con=Depends(get_con)):
        fn = {"csv": (contacts.to_csv, "text/csv"), "vcf": (contacts.to_vcard, "text/vcard"),
              "json": (contacts.to_json, "application/json")}.get(fmt)
        if not fn:
            raise HTTPException(404, "Unknown format")
        return Response(fn[0](contacts.everyone(con)), media_type=fn[1] + "; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="contacts.{fmt}"'})

    @app.get("/api/export/style-corpus.txt")
    def export_style(con=Depends(get_con)):
        return PlainTextResponse(style.corpus(con), headers={"Content-Disposition": 'attachment; filename="my-emails.txt"'})

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app

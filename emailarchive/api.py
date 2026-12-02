import json, os, secrets, shutil, tempfile, threading, traceback
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, addressbook, db, files, ingest, search as search_mod, style
from .config import Config
from .store import Store, StoreError

STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def create_app(config: Config = None, token: str = None) -> FastAPI:
    cfg = config or Config()
    token = token if token is not None else os.environ.get("EMAILARCHIVE_TOKEN", "")
    app = FastAPI(title="Email Archive", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    jobs = {}

    def get_con():
        con = db.connect(cfg.index_path)
        try:
            yield con
        finally:
            con.close()

    def get_store():
        return Store(cfg.store_root)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            if token and not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
            if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "emailarchive":
                return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(StoreError)
    async def store_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/info")
    def info(con=Depends(get_con)):
        c = lambda t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # nosec B608 - fixed table names
        return {"version": __version__, "messages": c("messages"), "attachments": c("attachments"),
                "addresses": c("addresses"), "postal": c("postal"), "store_root": str(cfg.store_root),
                "index_path": str(cfg.index_path), "my_addresses": cfg.my_addresses, "auth_required": bool(token)}

    @app.post("/api/settings")
    def settings(body: dict):
        kw = {}
        if "store_root" in body:
            p = Path(str(body["store_root"]))
            if not str(p).strip():
                raise HTTPException(400, "store_root is empty")
            try:
                p.mkdir(parents=True, exist_ok=True)
                probe = p / ".write_test"
                probe.write_text("ok"); probe.unlink()
            except OSError as e:
                raise HTTPException(400, f"Cannot write to that location: {e}")
            kw["store_root"] = p
        if "my_addresses" in body and isinstance(body["my_addresses"], list):
            kw["my_addresses"] = [str(a) for a in body["my_addresses"]]
        cfg.update(**kw)
        return {"ok": True}

    # ---- ingest -------------------------------------------------------------------------
    def run_job(job_id, pst_path, cleanup=None, force=False, display_name=None):
        con = db.connect(cfg.index_path)
        try:
            jobs[job_id].update(status="hashing")
            res = ingest.ingest_pst(con, Store(cfg.store_root), pst_path, cfg.my_addresses,
                                    progress=lambda n: jobs[job_id].update(status="running", processed=n),
                                    force=force, display_name=display_name)
            jobs[job_id].update(status="done", result=res)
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
        job_id = secrets.token_hex(6)
        jobs[job_id] = {"status": "queued", "processed": 0, "file": display_name or Path(pst_path).name}
        threading.Thread(target=run_job, args=(job_id, pst_path, cleanup, force, display_name), daemon=True).start()
        return {"job": job_id}

    @app.post("/api/ingest/path")
    def ingest_path(body: dict):
        p = Path(str(body.get("path", "")))
        if p.suffix.lower() != ".pst" or not p.is_file():
            raise HTTPException(400, "Path must be an existing .pst file")
        return start(p, force=body.get("force") is True)

    @app.post("/api/ingest/upload")
    async def ingest_upload(file: UploadFile, force: bool = False):
        if not (file.filename or "").lower().endswith(".pst"):
            raise HTTPException(400, "Only .pst files are accepted")
        tmp = Path(tempfile.mkdtemp(prefix="ea_"))
        dest = tmp / "upload.pst"
        with open(dest, "wb") as out:
            while chunk := await file.read(1 << 20):
                out.write(chunk)
        return start(dest, cleanup=tmp, force=force, display_name=Path(file.filename).name)

    @app.get("/api/sources")
    def sources(con=Depends(get_con)):
        return {"sources": ingest.list_sources(con)}

    @app.post("/api/sources/check")
    def check_sources(body: dict):
        """Check a .pst file, or every .pst in a folder, against the files already ingested."""
        p = Path(str(body.get("path", "")))
        if p.is_dir():
            paths = sorted(x for x in p.iterdir() if x.suffix.lower() == ".pst" and x.is_file())
        elif p.suffix.lower() == ".pst" and p.is_file():
            paths = [p]
        else:
            raise HTTPException(400, "Path must be a .pst file or a folder")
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
        return jobs[job_id]

    # ---- search / read ------------------------------------------------------------------
    @app.get("/api/search")
    def search(q: str = "", sender: str = "", date_from: str = "", date_to: str = "", attachments: bool = False,
               limit: int = 50, offset: int = 0, con=Depends(get_con)):
        return search_mod.search(con, q, sender, date_from, date_to, attachments, limit, offset)

    @app.get("/api/messages/{msg_id}")
    def message(msg_id: str, con=Depends(get_con)):
        row = con.execute("SELECT rel_path FROM messages WHERE id=?", (msg_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        return json.loads(get_store().resolve(row["rel_path"]).read_text(encoding="utf-8"))

    @app.get("/api/attachments/download")
    def download(path: str, con=Depends(get_con)):
        if not con.execute("SELECT 1 FROM attachments WHERE rel_path=?", (path,)).fetchone():
            raise HTTPException(404, "Not found")
        p = get_store().resolve(path)
        return FileResponse(p, filename=p.name, media_type="application/octet-stream")

    # ---- file management ----------------------------------------------------------------
    @app.get("/api/files")
    def browse(path: str = ""):
        return files.browse(get_store(), path)

    @app.post("/api/files/rename")
    def rename(body: dict, con=Depends(get_con)):
        return {"path": files.rename(con, get_store(), body["path"], body["new_name"])}

    @app.post("/api/files/move")
    def move(body: dict, con=Depends(get_con)):
        return {"path": files.move(con, get_store(), body["path"], body["destination"])}

    @app.post("/api/files/delete")
    def delete(body: dict, con=Depends(get_con)):
        return files.delete(con, get_store(), body["path"], confirm=body.get("confirm") is True)

    @app.post("/api/files/verify")
    def verify(con=Depends(get_con)):
        return files.verify(con, get_store())

    @app.post("/api/files/repair")
    def repair(body: dict, con=Depends(get_con)):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Repair rebuilds the index and must be confirmed")
        return files.repair(con, get_store(), cfg.my_addresses)

    # ---- exports ------------------------------------------------------------------------
    @app.get("/api/export/addresses.{fmt}")
    def export_addresses(fmt: str, con=Depends(get_con)):
        fn = {"csv": (addressbook.to_csv, "text/csv"), "vcf": (addressbook.to_vcard, "text/vcard"),
              "json": (addressbook.to_json, "application/json")}.get(fmt)
        if not fn:
            raise HTTPException(404, "Unknown format")
        return Response(fn[0](con), media_type=fn[1] + "; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="addresses.{fmt}"'})

    @app.get("/api/export/style-corpus.txt")
    def export_style(con=Depends(get_con)):
        return PlainTextResponse(style.corpus(con), headers={"Content-Disposition": 'attachment; filename="my-emails.txt"'})

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app

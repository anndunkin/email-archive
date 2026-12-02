"""A stand-in for the UGOS Pro web API, written from the community protocol notes
(ug-file, ugos-cli). It lets the remote backend be tested end to end without a NAS.
It validates the same things the real server does: RSA-encrypted password, RSA-sealed token header,
one-time code, session expiry. It does NOT prove the real firmware behaves identically."""
import base64, json, threading, time, uuid
from urllib.parse import unquote

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


def make_app(users, otp_users=(), otp_code="123456"):
    app = FastAPI()
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1)
    key_b64 = base64.b64encode(pem).decode()
    st = {"fs": {"/Shared": None}, "sessions": {}, "pending": {}, "downloads": {}, "recycle": [], "otp_used": False,
          "calls": [], "otp_code": otp_code}
    app.state.st = st

    def dec(b64: str) -> str:
        raw = base64.b64decode(b64)
        return b"".join(priv.decrypt(raw[i:i + 256], padding.PKCS1v15()) for i in range(0, len(raw), 256)).decode()

    def ok(data=None):
        return JSONResponse({"code": 200, "msg": "success", "data": data if data is not None else {}})

    def err(code, msg):
        return JSONResponse({"code": code, "msg": msg, "data": {}})

    def authed(req: Request):
        try:
            tid = req.headers["x-ugreen-security-key"]
            tok = dec(req.headers["x-ugreen-token"])
        except Exception:
            return False
        s = st["sessions"].get(tid)
        return bool(s and s["token"] == tok and s["expires"] > time.time())

    def need_auth(req):
        st["calls"].append(req.url.path)
        return None if authed(req) else err(1024, "Login expired")

    def isdir(p): return p in st["fs"] and st["fs"][p] is None
    def parent(p): return p.rsplit("/", 1)[0] or "/"

    def mkdirs(p):
        parts = [x for x in p.split("/") if x]
        cur = ""
        for x in parts:
            cur += "/" + x
            st["fs"].setdefault(cur, None)

    def entry(p):
        d = isdir(p)
        return {"name": p.rsplit("/", 1)[1], "path": p, "file_type": 1 if d else 0, "size": 0 if d else len(st["fs"][p]),
                "mtime": 1700000000}

    def new_session(user):
        tid, tok = uuid.uuid4().hex, uuid.uuid4().hex
        st["sessions"][tid] = {"token": tok, "expires": time.time() + 1500, "user": user}
        return {"token": tok, "token_id": tid, "public_key": key_b64, "uid": 1000}

    @app.post("/ugreen/v1/verify/check")
    async def check(req: Request):
        r = JSONResponse({"code": 200, "msg": "success", "data": {}})
        r.headers["x-rsa-token"] = key_b64
        return r

    @app.post("/ugreen/v1/verify/login")
    async def login(req: Request):
        b = await req.json()
        try:
            pw = dec(b["password"])
        except Exception:
            return err(1005, "bad password encoding")
        if users.get(b["username"]) != pw:
            return err(1003, "Incorrect account or password")
        if b["username"] in otp_users:
            tid = uuid.uuid4().hex
            st["pending"][tid] = b["username"]
            return ok({"token_id": tid, "uid": 1000, "role": "admin", "enable_otp": True})
        return ok(new_session(b["username"]))

    @app.post("/ugreen/v1/verify/code/login")
    async def code_login(req: Request):
        b = await req.json()
        user = st["pending"].get(b.get("token_id"))
        if not user or b.get("code") != st["otp_code"] or st["otp_used"]:
            return err(9406, "Incorrect code")
        st["otp_used"] = True  # one-time
        return ok(new_session(user))

    @app.get("/ugreen/v1/verify/heartbeat")
    async def hb(req: Request):
        return need_auth(req) or ok()

    @app.post("/ugreen/v1/verify/logout")
    async def logout(req: Request):
        return ok()

    @app.post("/ugreen/v2/filemgr/getDirFileListV2")
    async def listdir(req: Request):
        if (e := need_auth(req)): return e
        b = await req.json()
        path = b.get("path", "")
        if path == "":
            files = [entry("/Shared")] if b.get("root_type") == 3 else []
            return ok({"right_files": {"files": files or None}, "left_tree": {}, "status": 0})
        if not isdir(path):
            return err(1365, "The file or directory does not exist")
        kids = sorted(p for p in st["fs"] if p != path and parent(p) == path)
        lim, pg = b["limit"], b["page"]
        page = kids[(pg - 1) * lim: pg * lim]
        return ok({"right_files": {"files": [entry(k) for k in page] or None}, "left_tree": {}, "status": 0})

    @app.post("/ugreen/v2/filemgr/createFolder")
    async def mk(req: Request):
        if (e := need_auth(req)): return e
        b = await req.json()
        if isdir(b["path"]):
            return err(1363, "already exist")
        if not b.get("no_recursive_creation") or isdir(parent(b["path"])):
            mkdirs(b["path"])
            return ok()
        return err(1365, "The file or directory does not exist")

    @app.post("/ugreen/v2/filemgr/delPaths")
    async def delp(req: Request):
        if (e := need_auth(req)): return e
        b = await req.json()
        for p in b["paths"]:
            st["fs"].pop(p, None)
            st["recycle"].append((p, b["forever"]))
        return ok()

    @app.post("/ugreen/v2/filemgr/rename")
    async def ren(req: Request):
        if (e := need_auth(req)): return e
        b = await req.json()
        if "/" in b["new_name"] or b["path"] not in st["fs"]:
            return err(1365, "bad rename")
        new = parent(b["path"]) + "/" + b["new_name"]
        if new in st["fs"]:
            return err(1364, "exists")
        st["fs"][new] = st["fs"].pop(b["path"])
        return ok()

    @app.post("/ugreen/v2/filemgr/cpOrMvPath")
    async def cpmv(req: Request):
        if (e := need_auth(req)): return e
        b = await req.json()
        if not isdir(b["dst"]):
            return err(1365, "dst missing")
        for s in b["src"]:
            new = b["dst"].rstrip("/") + "/" + s.rsplit("/", 1)[1]
            if new in st["fs"] and b["action_type"] == 0:
                continue
            data = st["fs"].pop(s) if b["type"] else st["fs"][s]
            st["fs"][new] = data
        return ok()

    @app.post("/ugreen/v1/filemgr/detectionPermissions")
    async def perm(req: Request):
        return need_auth(req) or ok()

    @app.get("/ugreen/v2/filemgr/getDownloadToken")
    async def dltok(req: Request):
        if (e := need_auth(req)): return e
        p = req.query_params["paths"]
        if p not in st["fs"] or isdir(p):
            return err(1365, "missing")
        tid = uuid.uuid4().hex
        st["downloads"][tid] = p
        return ok({"dl_token": tid, "dl_url": f"/ugreen/dl/{tid}"})

    @app.get("/ugreen/dl/{tid}")
    async def dl(tid: str, req: Request):
        if not authed(req):
            return Response(status_code=401)
        return Response(st["fs"][st["downloads"][tid]], media_type="application/octet-stream")

    @app.post("/ugreen/v1/filemgr/fileUpload")
    async def up1(req: Request):
        if (e := need_auth(req)): return e
        form = await req.form()
        st["upload_meta"] = dict(uuid=form["uuid"], dir=form["dir"], filename=form["filename"], size=int(form["size"]))
        return ok()

    @app.get("/ugreen/v1/filemgr/getUpdateTmpInfo")
    async def up2(req: Request):
        return need_auth(req) or ok()

    @app.post("/ugreen/v1/filemgr/fileUploadV2")
    async def up3(req: Request):
        if (e := need_auth(req)): return e
        meta = json.loads(req.headers["ug-param"])
        body = await req.body()
        d, n = unquote(meta["dir"]), unquote(meta["file_name"])
        if meta["uuid"] != st["upload_meta"]["uuid"] or len(body) != meta["size"] or not isdir(d):
            return err(1005, "parameter error")
        st["fs"][d.rstrip("/") + "/" + n] = body
        return ok()

    return app


class MockServer:
    def __init__(self, **kw):
        self.app = make_app(**kw)
        self.port = None

    def __enter__(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)
        return self

    def __exit__(self, *a):
        self.server.should_exit = True
        self.thread.join(5)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def st(self):
        return self.app.state.st

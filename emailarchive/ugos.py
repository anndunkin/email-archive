"""Remote storage over the UGREEN NAS (UGOS Pro) web API, reached through a UGREENlink address.

UNOFFICIAL: this uses the same HTTPS endpoints as the UGOS web file manager, as documented by community
projects (ug-file, ugos-cli). UGREEN can change them in a firmware update. Credentials (password and
one-time code) are used once to sign in and are never written to disk; only the in-memory session is kept."""
import logging
import base64, hashlib, json, posixpath, re, threading, time, uuid
from urllib.parse import quote, urlparse

import requests
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from .backends import BackendError, Entry, ReauthRequired

NODE_INFO_URL = "https://api.ugnas.com/api/p2p/v2/ta/nodeInfo/byAlias"
LIST_DEFAULTS = {"limit": 2000, "page": 1, "is_shield_recycle": False, "data_type": 0, "left_no_page_show": False,
                 "left_count": 5000, "sort_type": 1, "reverse": False, "permission": 4, "root_type": 3}
SESSION_EXPIRED = {1024}
NOT_FOUND = {1301, 1365, 1302}


log = logging.getLogger(__name__)


class UgosError(BackendError):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def alias_from_link(link: str) -> str:
    """Accept 'annugreenlink', 'https://ug.link/annugreenlink' or the address the browser shows after signing in,
    such as 'https://annugreenlink.us3.ug.link/desktop/'."""
    link = (link or "").strip()
    if "://" in link or "/" in link or "." in link:
        u = urlparse(link if "://" in link else "https://" + link)
        host = (u.hostname or "").removeprefix("www.")
        link = host.split(".")[0] if host.endswith(".ug.link") else u.path.strip("/").split("/")[0] if host == "ug.link" else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,64}", link):
        raise UgosError("This is not a UGREENlink address. Enter it as https://ug.link/yourid")
    return link


def resolve_base_url(alias: str, http=requests) -> str:
    r = http.post(NODE_INFO_URL, json={"alias": alias}, timeout=20)
    r.raise_for_status()
    body = r.json()
    relay = (body.get("data") or {}).get("relayDomain") if body.get("code") == 200 else None
    if not relay or not re.fullmatch(r"[A-Za-z0-9.-]+", relay):
        raise UgosError(f"UGREENlink lookup failed: {body.get('msg', body.get('code'))}")
    return f"https://{alias}.{relay}"


def rsa_encrypt_b64(plaintext: str, key_b64_pem: str) -> str:
    try:
        pem = base64.b64decode(key_b64_pem, validate=False)
        if b"-----BEGIN" not in pem:
            pem = key_b64_pem.encode()
    except Exception:
        pem = key_b64_pem.encode()
    key = load_pem_public_key(pem)
    size = key.key_size // 8
    block = size - 11
    data = plaintext.encode("utf-8")
    out = b"".join(key.encrypt(data[i:i + block], padding.PKCS1v15()) for i in range(0, max(len(data), 1), block))
    return base64.b64encode(out).decode()


class UgosBackend:
    kind = "away"

    def __init__(self, base_url: str, root_path: str, http=None):
        self.base = base_url.rstrip("/")
        if not self.base.startswith("https://") and not self.base.startswith("http://127.0.0.1") \
                and not self.base.startswith("http://localhost"):
            raise UgosError("Refusing a non-HTTPS NAS address")
        self.root_path = "/" + root_path.strip("/") if root_path.strip("/") else ""
        self.http = http or requests.Session()
        self.token = self.token_id = self.public_key = None
        self._lock = threading.RLock()
        self._dirs = {}  # remote dir -> {name: Entry}
        self._stop = threading.Event()
        self.username = ""

    # ---- sign in ----------------------------------------------------------------------
    def _api(self, path, method="POST", **kw):
        kw.setdefault("timeout", 60)
        try:
            r = self.http.request(method, self.base + path, **kw)
        except requests.RequestException as e:
            raise UgosError(f"Cannot reach the NAS: {e.__class__.__name__}")
        if r.status_code in (401, 403):
            raise ReauthRequired("NAS session expired")
        if r.status_code >= 400:
            raise UgosError(f"NAS returned HTTP {r.status_code}")
        return r

    def _json(self, r, context):
        try:
            body = r.json()
        except ValueError:
            raise UgosError(f"{context}: unexpected response")
        code = body.get("code")
        if code in SESSION_EXPIRED:
            raise ReauthRequired("NAS session expired")
        if code != 200:
            raise UgosError(f"{context}: {body.get('msg', code)}", code)
        return body.get("data")

    def login(self, username: str, password: str, otp: str = ""):
        """Sign in. Returns when a session exists. Raises UgosError on bad credentials."""
        self.username = username
        r = self._api("/ugreen/v1/verify/check", json={"username": username})
        self._json(r, "Sign-in")
        rsa = r.headers.get("x-rsa-token")
        if not rsa:
            raise UgosError("Sign-in: the NAS did not return a key")
        r = self._api("/ugreen/v1/verify/login", json={
            "username": username, "password": rsa_encrypt_b64(password, rsa),
            "otp": True, "keepalive": True, "is_simple": True})
        data = self._json(r, "Sign-in")
        if data.get("token") and data.get("public_key"):
            self._set_session(data)
            return
        if data.get("token_id") and not data.get("token"):
            if not otp:
                raise UgosError("A one-time code is required")
            r = self._api("/ugreen/v1/verify/code/login", json={
                "code": otp.strip(), "type": 1, "token_id": data["token_id"], "trust": False,
                "trust_info": {"client_type": "web", "system": "email-archive", "dev_name": "email-archive"}})
            data = self._json(r, "One-time code")
            if data.get("token") and data.get("public_key"):
                self._set_session(data)
                return
        raise UgosError("Sign-in failed")

    def _set_session(self, d):
        self.token, self.token_id, self.public_key = d["token"], d["token_id"], d["public_key"]
        threading.Thread(target=self._heartbeat, daemon=True).start()

    def _heartbeat(self):
        while not self._stop.wait(300):
            try:
                self._api("/ugreen/v1/verify/heartbeat", method="GET", headers=self._auth(), timeout=20)
            except Exception as e:  # a missed keepalive is not fatal; the next request reports expiry
                log.debug("heartbeat failed: %s", type(e).__name__)

    def close(self):
        self._stop.set()
        try:
            if self.token:
                self._api("/ugreen/v1/verify/logout", headers=self._auth(), timeout=10)
        except Exception as e:  # signing out is best effort
            log.debug("logout failed: %s", type(e).__name__)
        self.token = None

    @property
    def signed_in(self):
        return bool(self.token)

    def _auth(self):
        if not self.token:
            raise ReauthRequired("Not signed in to the NAS")
        return {"x-ugreen-security-key": self.token_id, "x-ugreen-token": rsa_encrypt_b64(self.token, self.public_key)}

    # ---- helpers ----------------------------------------------------------------------
    def describe(self):
        return f"{self.base}{self.root_path}"

    def _abs(self, rel: str) -> str:
        return posixpath.join(self.root_path or "/", rel) if rel else (self.root_path or "/")

    def _list_dir(self, remote_dir: str, refresh=False):
        with self._lock:
            if not refresh and remote_dir in self._dirs:
                return self._dirs[remote_dir]
            entries, page = {}, 1
            while True:
                body = dict(LIST_DEFAULTS, path=remote_dir, page=page)
                r = self._api("/ugreen/v2/filemgr/getDirFileListV2", headers={**self._auth()}, json=body)
                data = self._json(r, "List folder")
                files = ((data or {}).get("right_files") or {}).get("files") or []
                for f in files:
                    entries[f["name"]] = Entry(f["name"], f.get("file_type") == 1, int(f.get("size") or 0),
                                               float(f.get("mtime") or 0))
                if len(files) < LIST_DEFAULTS["limit"]:
                    break
                page += 1
            self._dirs[remote_dir] = entries
            return entries

    def _find(self, rel):
        remote = self._abs(rel)
        parent, name = posixpath.split(remote.rstrip("/"))
        try:
            return self._list_dir(parent or "/").get(name)
        except UgosError as e:
            if e.code in NOT_FOUND:
                return None
            raise

    def _invalidate(self, remote_path):
        with self._lock:
            self._dirs.pop(posixpath.dirname(remote_path.rstrip("/")) or "/", None)
            self._dirs.pop(remote_path.rstrip("/"), None)

    # ---- backend interface ------------------------------------------------------------
    def check(self):
        self.mkdir("")
        self._list_dir(self._abs(""), refresh=True)

    def roots(self):
        """Top-level shared and personal folders, for choosing the archive folder."""
        out = []
        for root_type in (3, 4):
            r = self._api("/ugreen/v2/filemgr/getDirFileListV2", headers=self._auth(),
                          json=dict(LIST_DEFAULTS, root_type=root_type, path=""))
            for f in ((self._json(r, "List shares") or {}).get("right_files") or {}).get("files") or []:
                if f.get("file_type") == 1:
                    out.append({"name": f["name"], "path": f["path"]})
        return out

    def refresh(self):
        with self._lock:
            self._dirs.clear()

    def exists(self, rel): return self._find(rel) is not None if rel else True
    def is_dir(self, rel):
        if not rel:
            return True
        e = self._find(rel)
        return bool(e and e.is_dir)

    def listdir(self, rel):
        return list(self._list_dir(self._abs(rel), refresh=True).values())

    def mkdir(self, rel):
        p = self._abs(rel)
        if rel and self._find(rel) is not None:
            return
        r = self._api("/ugreen/v2/filemgr/createFolder", headers=self._auth(),
                      json={"path": p, "no_recursive_creation": False})
        try:
            self._json(r, "Create folder")
        except UgosError as e:
            if "exist" not in str(e).lower():
                raise
        self._invalidate(p)

    def read(self, rel) -> bytes:
        p = self._abs(rel)
        perm = self._api("/ugreen/v1/filemgr/detectionPermissions", headers=self._auth(),
                         json={"paths": [p], "type": 4, "intranet_share_id": 0})
        self._json(perm, "Permission check")
        tok = self._api("/ugreen/v2/filemgr/getDownloadToken", method="GET", headers=self._auth(),
                        params={"paths": p, "intranet_share_id": "0", "coding": "true"})
        dl = self._json(tok, "Download")["dl_url"]
        if not dl.startswith("/"):
            raise UgosError("Download: unexpected link")
        r = self._api(dl, method="GET", headers=self._auth(), timeout=600)
        return r.content

    def write(self, rel, data: bytes):
        remote = self._abs(rel)
        folder, name = posixpath.split(remote)
        self.mkdir(posixpath.relpath(folder, self.root_path or "/") if folder != (self.root_path or "/") else "")
        uid = f"{uuid.uuid4()}_1_{hashlib.md5(data).hexdigest()}"  # nosec B324 - protocol-mandated upload id
        now = int(time.time() * 1000)
        form = {"uuid": uid, "dir": folder, "action_type": "1", "size": str(len(data)), "begin_size": "0",
                "current_size": "0", "change_time": str(now), "filename": name, "resume": "true",
                "first_request": "true"}
        r = self._api("/ugreen/v1/filemgr/fileUpload", headers=self._auth(), data=form,
                      files={"file": (name, b"")})
        self._json(r, "Upload")
        r = self._api("/ugreen/v1/filemgr/getUpdateTmpInfo", method="GET", headers=self._auth(),
                      params={"dir": folder, "uuid": uid, "filename": name, "action_type": "1", "size": str(len(data))})
        self._json(r, "Upload")
        ug_param = json.dumps({"uuid": uid, "file_name": quote(name, safe=""), "action_type": 1, "size": len(data),
                               "current_size": len(data), "resume": True, "dir": quote(folder, safe=""),
                               "change_time": now, "is_live_photo": False, "first_request": False, "begin_size": 0})
        r = self._api("/ugreen/v1/filemgr/fileUploadV2?", headers={**self._auth(), "ug-param": ug_param},
                      data=data, timeout=1800)
        self._json(r, "Upload")
        self._invalidate(remote)

    def delete(self, rel):
        p = self._abs(rel)
        r = self._api("/ugreen/v2/filemgr/delPaths", headers=self._auth(), json={"paths": [p], "forever": False})
        self._json(r, "Delete")  # goes to the NAS recycle bin
        self._invalidate(p)

    def move(self, src, dst):
        s, d = self._abs(src), self._abs(dst)
        sdir, sname = posixpath.split(s)
        ddir, dname = posixpath.split(d)
        if sdir != ddir:
            self.mkdir(posixpath.relpath(ddir, self.root_path or "/"))
            r = self._api("/ugreen/v2/filemgr/cpOrMvPath", headers=self._auth(),
                          json={"dst": ddir, "src": [s], "action_type": 0, "type": True, "intranet_share_id": 0})
            self._json(r, "Move")
            s = posixpath.join(ddir, sname)
        if sname != dname:
            r = self._api("/ugreen/v2/filemgr/rename", headers=self._auth(), json={"path": s, "new_name": dname})
            self._json(r, "Rename")
        for p in (self._abs(src), d):
            self._invalidate(p)

    def walk_files(self, rel=""):
        stack = [rel]
        while stack:
            cur = stack.pop()
            for e in self._list_dir(self._abs(cur), refresh=True).values():
                child = f"{cur}/{e.name}" if cur else e.name
                if e.is_dir:
                    stack.append(child)
                else:
                    yield child

    def sha256(self, rel) -> str:
        return hashlib.sha256(self.read(rel)).hexdigest()

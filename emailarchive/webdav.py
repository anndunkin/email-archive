"""Remote storage over WebDAV (HTTPS). The NAS is reached over your VPN, so no relay is involved.

This is a standard protocol that UGOS documents and supports. The password is used for the session only
and is never written to disk. Files are uploaded under a temporary name and then moved into place."""
import hashlib, posixpath
from urllib.parse import quote, unquote, urlparse

import requests
from defusedxml import ElementTree as ET

from .backends import BackendError, Entry, ReauthRequired

DAV = "{DAV:}"
PROPFIND_BODY = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/>'
                 b'<d:getcontentlength/><d:getlastmodified/></d:prop></d:propfind>')


class WebDavError(BackendError):
    pass


def _check_url(url: str):
    u = urlparse(url.strip())
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if u.scheme != "https" and not (u.scheme == "http" and local):
        raise WebDavError("The WebDAV address must start with https://")
    if not u.hostname:
        raise WebDavError("The WebDAV address is not valid")
    return u


class WebDavBackend:
    kind = "webdav"

    def __init__(self, url: str, root_path: str, username: str, password: str, verify_tls: bool = True):
        u = _check_url(url)
        self.base = f"{u.scheme}://{u.netloc}"
        self.prefix = "/" + "/".join(x for x in (u.path + "/" + root_path).split("/") if x)
        self.session = requests.Session()
        self.session.auth = (username, password)
        self.session.verify = bool(verify_tls)
        self.verify_tls = bool(verify_tls)
        self.username = username
        self._known = set()  # folders already known to exist

    def describe(self):
        return f"{self.base}{self.prefix} (WebDAV)"

    def _path(self, rel: str) -> str:
        parts = [p for p in (rel or "").split("/") if p]
        if any(p in (".", "..") for p in parts):
            raise BackendError("Path escapes the archive store")
        return posixpath.join(self.prefix, *parts) if parts else self.prefix

    def _url(self, rel: str) -> str:
        return self.base + quote(self._path(rel))

    def _req(self, method, rel, ok=(200, 201, 204, 207), **kw):
        kw.setdefault("timeout", 60)
        kw["allow_redirects"] = False
        try:
            r = self.session.request(method, self._url(rel), **kw)
        except requests.exceptions.SSLError:
            raise WebDavError("The NAS certificate is not trusted. If this is your own NAS on your VPN, "
                              "tick 'self-signed certificate' in Settings.")
        except requests.RequestException as e:
            raise WebDavError(f"Cannot reach the NAS over WebDAV: {e.__class__.__name__}")
        if r.status_code == 401:
            raise ReauthRequired("The NAS rejected the sign-in")
        if r.status_code == 404 and 404 in ok:
            return r
        if r.status_code not in ok:
            raise WebDavError(f"The NAS answered HTTP {r.status_code} for {method}")
        return r

    def _propfind(self, rel, depth):
        r = self._req("PROPFIND", rel, ok=(207, 404), headers={"Depth": str(depth), "Content-Type": "application/xml"},
                      data=PROPFIND_BODY)
        if r.status_code == 404:
            return None
        out = []
        for resp in ET.fromstring(r.content).iter(DAV + "response"):
            href = unquote(urlparse(resp.findtext(DAV + "href", "")).path).rstrip("/")
            is_dir, size, mtime = False, 0, 0.0
            for ps in resp.iter(DAV + "propstat"):
                if " 200 " not in (ps.findtext(DAV + "status") or " 200 "):
                    continue
                prop = ps.find(DAV + "prop")
                if prop is None:
                    continue
                rt = prop.find(DAV + "resourcetype")
                is_dir = rt is not None and rt.find(DAV + "collection") is not None
                try:
                    size = int(prop.findtext(DAV + "getcontentlength") or 0)
                except ValueError:
                    size = 0
                lm = prop.findtext(DAV + "getlastmodified")
                if lm:
                    from email.utils import parsedate_to_datetime
                    try:
                        mtime = parsedate_to_datetime(lm).timestamp()
                    except (TypeError, ValueError):
                        mtime = 0.0
            out.append((href, is_dir, size, mtime))
        return out

    # ---- backend interface ----------------------------------------------------------------
    def check(self):
        self.mkdir("")
        if self._propfind("", 0) is None:
            raise WebDavError("The archive folder could not be created on the NAS")
        probe = ".write_test"
        self.write(probe, b"ok")
        self.delete(probe)

    def refresh(self):
        """Nothing is cached."""

    def close(self):
        self.session.close()

    def exists(self, rel):
        return self._propfind(rel, 0) is not None

    def is_dir(self, rel):
        r = self._propfind(rel, 0)
        return bool(r and r[0][1])

    def listdir(self, rel):
        r = self._propfind(rel, 1)
        if r is None:
            raise WebDavError("Folder not found")
        me = self._path(rel).rstrip("/")
        return [Entry(posixpath.basename(h), d, 0 if d else s, m) for h, d, s, m in r
                if h != me and posixpath.dirname(h) == me and not h.endswith(".tmp")]

    def mkdir(self, rel):
        """Create the archive root and every folder down to rel (MKCOL answers 405 when it already exists)."""
        segs = [p for p in self.prefix.split("/") if p]
        tail = [p for p in (rel or "").split("/") if p]
        if any(p in (".", "..") for p in tail):
            raise BackendError("Path escapes the archive store")
        for i in range(1, len(segs) + len(tail) + 1):
            path = "/" + "/".join((segs + tail)[:i])
            if path in self._known:
                continue
            self._mk(path)
            self._known.add(path)

    def _mk(self, abs_path):
        try:
            r = self.session.request("MKCOL", self.base + quote(abs_path), timeout=60, allow_redirects=False)
        except requests.RequestException as e:
            raise WebDavError(f"Cannot reach the NAS over WebDAV: {e.__class__.__name__}")
        if r.status_code == 401:
            raise ReauthRequired("The NAS rejected the sign-in")
        if r.status_code not in (201, 405):
            raise WebDavError(f"The NAS would not create a folder (HTTP {r.status_code})")

    def read(self, rel) -> bytes:
        return self._req("GET", rel, ok=(200,), timeout=600).content

    def write(self, rel, data: bytes):
        folder = posixpath.dirname(rel)
        self.mkdir(folder)
        tmp = rel + ".tmp"
        self._req("PUT", tmp, ok=(200, 201, 204), data=data, timeout=1800)
        try:
            self._req("MOVE", tmp, ok=(201, 204), headers={"Destination": self._url(rel), "Overwrite": "T"})
        except BackendError:
            self._req("DELETE", tmp, ok=(200, 204, 404))
            raise

    def delete(self, rel):
        self._req("DELETE", rel, ok=(200, 204))
        self._known.discard(self._path(rel))

    def move(self, src, dst):
        self.mkdir(posixpath.dirname(dst))
        self._req("MOVE", src, ok=(201, 204), headers={"Destination": self._url(dst), "Overwrite": "T"})

    def walk_files(self, rel=""):
        stack = [rel]
        while stack:
            cur = stack.pop()
            for e in self.listdir(cur):
                child = f"{cur}/{e.name}" if cur else e.name
                if e.is_dir:
                    stack.append(child)
                else:
                    yield child

    def sha256(self, rel) -> str:
        h = hashlib.sha256()
        r = self.session.get(self._url(rel), stream=True, timeout=600, allow_redirects=False)
        if r.status_code == 401:
            raise ReauthRequired("The NAS rejected the sign-in")
        if r.status_code != 200:
            raise WebDavError(f"The NAS answered HTTP {r.status_code} for GET")
        for chunk in r.iter_content(1 << 20):
            h.update(chunk)
        return h.hexdigest()

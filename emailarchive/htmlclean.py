"""Make an email's original HTML safe to keep and show: scripts, frames, forms and remote content are removed,
formatting (fonts, colours, tables, images that were inside the message) is kept."""
import base64
import html
import re
from html.parser import HTMLParser

_TAGS = set("""a abbr acronym address b big blockquote br caption center cite code col colgroup dd del dfn dir div dl dt em
font h1 h2 h3 h4 h5 h6 hr i img ins kbd li menu ol p pre q s samp small span strike strong style sub sup table tbody td
tfoot th thead tr tt u ul var""".split())
_VOID = {"br", "hr", "img", "col"}
_DROP_WITH_CONTENT = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "noscript", "head", "title",
                      "template", "svg", "math", "xml", "audio", "video", "canvas", "textarea", "select", "button"}
_ATTRS = {"alt", "title", "width", "height", "style", "class", "align", "valign", "bgcolor", "color", "face", "size",
          "border", "cellpadding", "cellspacing", "colspan", "rowspan", "dir", "lang", "nowrap", "href", "src",
          "start", "type", "background"}
_BAD_CSS = re.compile(r"url\s*\(|expression|behaviou?r|javascript|vbscript|-moz-binding|@import|</|<!--|\\", re.I)
_IMG_DATA = re.compile(r"^data:image/(png|jpe?g|gif|bmp|webp);base64,[A-Za-z0-9+/=\s]+$", re.I)
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".bmp": "image/bmp", ".webp": "image/webp"}


def _safe_css(css: str) -> str:
    return "" if _BAD_CSS.search(css) else css


class _Cleaner(HTMLParser):
    def __init__(self, cids):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.skip = [], [], 0
        self.cids, self.blocked = cids, 0

    def _attrs(self, tag, attrs):
        res = []
        for k, v in attrs:
            k = k.lower()
            if k not in _ATTRS or v is None:
                continue
            if k == "style":
                v = _safe_css(v)
                if not v:
                    continue
            elif k == "background":
                continue  # would load an image
            elif k == "href":
                if tag != "a" or not re.match(r"^(https?:|mailto:|tel:|#)", v.strip(), re.I):
                    continue
                v = v.strip()
            elif k == "src":
                if tag != "img":
                    continue
                v = v.strip()
                if v.lower().startswith("cid:"):
                    v = self.cids.get(v[4:].strip("<>").lower(), "")
                if not _IMG_DATA.match(v):
                    if v:
                        self.blocked += 1
                    continue
            res.append(f' {k}="{html.escape(v, quote=True)}"')
        if tag == "a":
            res.append(' target="_blank" rel="noopener noreferrer"')
        return "".join(res)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "body":  # the page starts here, even when its head or something in it was never closed
            self.skip = 0
            return
        if self.skip:
            if tag in _DROP_WITH_CONTENT:
                self.skip += 1
            return
        if tag in _DROP_WITH_CONTENT:
            self.skip = 1
            return
        if tag in _TAGS:
            at = self._attrs(tag, attrs)
            if tag == "img" and " src=" not in at:
                return  # remote or unusable image: nothing to show
            self.out.append(f"<{tag}{at}>")
            if tag not in _VOID:
                self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag.lower() in _VOID:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip:
            if tag in _DROP_WITH_CONTENT:
                self.skip -= 1
            return
        if tag in self.stack:
            while self.stack:
                t = self.stack.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data):
        if self.skip:
            return
        if self.stack and self.stack[-1] == "style":
            if not _BAD_CSS.search(data):
                self.out.append(data)
            return
        self.out.append(html.escape(data, quote=False))

    def result(self):
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def cid_map(attachments) -> dict:
    """{content-id: data URI} for the inline images of a message. attachments: (content_id, name, data) tuples."""
    out = {}
    for cid, name, data in attachments:
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        mime = _MIME.get(".jpg" if ext == ".jpeg" else ext)
        if cid and mime and data and len(data) < 5_000_000:
            out[cid.strip("<>").lower()] = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    return out


def sanitize(markup: str, cids: dict = None) -> str:
    p = _Cleaner(cids or {})
    p.feed(markup or "")
    p.close()
    return p.result()

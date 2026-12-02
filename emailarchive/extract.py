"""Find email addresses and postal addresses in text."""
import re

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
          "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
# "123 Main St[, Suite 4], City, ST 12345[-6789]" on one or two lines
POSTAL_RE = re.compile(
    r"\b(\d{1,6}\s+[A-Za-z0-9.\- ]{2,40}?\s(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Dr|Drive|Ln|Lane|Way|"
    r"Ct|Court|Pl|Place|Pkwy|Parkway|Hwy|Highway|Cir|Circle|Sq|Square|Ter|Terrace)\b\.?(?:\s+(?:NE|NW|SE|SW|N|S|E|W)\b\.?)?"
    r"(?:[,\s]+(?:Suite|Ste|Apt|Unit|Floor|Fl|#)\.?\s*[\w-]+)?)"
    r"[,\s]+([A-Za-z.' \-]{2,30}?),?\s+(" + "|".join(STATES) + r")\.?\s+(\d{5}(?:-\d{4})?)\b")


def find_emails(text: str):
    return sorted({m.group(0).lower().rstrip(".") for m in EMAIL_RE.finditer(text or "")})


def find_postal(text: str):
    out = []
    for m in POSTAL_RE.finditer((text or "").replace("\r", " ").replace("\n", ", ")):
        street, city, st, zp = (re.sub(r"\s+", " ", g).strip(" ,") for g in m.groups())
        out.append({"street": street, "city": city, "state": st, "zip": zp})
    return out

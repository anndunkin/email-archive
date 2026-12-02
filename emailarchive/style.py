"""Collect the body text of emails written by the user (for the writing-style reference corpus).
Quoted replies and forwarded text are trimmed so only the user's own words are kept."""
import re

QUOTE_MARKERS = re.compile(r"^(On .+ wrote:|-{2,}\s*Original Message\s*-{2,}|From:\s.+|_{5,}|>.*)$", re.I)


def own_text(body: str) -> str:
    out = []
    for line in (body or "").splitlines():
        if QUOTE_MARKERS.match(line.strip()):
            break
        out.append(line)
    return "\n".join(out).strip()


def corpus(con) -> str:
    parts = []
    for r in con.execute("SELECT date, subject, body FROM messages WHERE is_mine=1 ORDER BY date"):
        t = own_text(r["body"])
        if t:
            parts.append(f"=== {r['date'][:10]} | {r['subject']}\n{t}")
    return "\n\n".join(parts) + ("\n" if parts else "")

"""Our own brand knowledge for RAJI: how each product works, who it is for, how to register, from our own pages.

Source: the public loopvib.com pages (sitemap), which also describe NXA Ride and NXA Ride Partner. No outside
references, no competitor text. Each page becomes one RAJI memory row (brand, "page:<path>", text, source URL).
Prices and plans are NOT taken from here: they are set by admin, so the writer never states a price on its own.
Refresh: python -m server.knowledge (cron, weekly) re-reads the sitemap; offline it loads knowledge/loopvib_site.json.
"""
import html, json, os, re, urllib.request
from datetime import datetime
from html.parser import HTMLParser
from sqlalchemy import select, update
from backend.app import db

SITEMAP = "https://loopvib.com/sitemap.xml"
SNAPSHOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "knowledge", "loopvib_site.json")
MAX_PAGE = 6000


class _Text(HTMLParser):
    def __init__(s):
        super().__init__(); s.o = []; s.skip = 0
    def handle_starttag(s, t, a):
        if t in ("script", "style", "svg", "noscript"): s.skip += 1
    def handle_endtag(s, t):
        if t in ("script", "style", "svg", "noscript"): s.skip -= 1
        if t in ("p", "h1", "h2", "h3", "li", "div", "br"): s.o.append("\n")
    def handle_data(s, d):
        if not s.skip: s.o.append(d)


def page_text(h):
    p = _Text(); p.feed(h)
    t = re.sub(r"[ \t]+", " ", html.unescape("".join(p.o)))
    t = re.sub(r"\n\s*\n+", "\n", t).strip()
    # drop the shared site menu and footer: keep the part between the menu and "All our apps"/footer
    t = re.split(r"\nAll our apps|\nLoopVib homeA product of DENDOPost loud", t)[0]
    return t[:MAX_PAGE]


def fetch(get=lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "loopvib-autopilot-kb"}), timeout=20).read().decode("utf-8", "replace")):
    urls = re.findall(r"<loc>([^<]+)", get(SITEMAP))
    out = {}
    for u in urls:
        try:
            out[u] = page_text(get(u))
        except Exception:
            continue
    return out


def brand_of(url, text=""):
    return "nxa" if "/nxa-ride" in url else "lv"


def load(eng, pages):
    """Upsert one memory row per page. Returns how many rows changed."""
    n = 0
    now = datetime.utcnow()
    from backend.app.ops import memory
    db.metadata.create_all(eng)
    with eng.begin() as c:
        for url, text in pages.items():
            text = (text or "").strip()
            if len(text) < 40:
                continue
            path = re.sub(r"^https?://[^/]+", "", url) or "/"
            key = ("page:" + path)[:80]; b = brand_of(url, text)
            row = c.execute(select(memory.c.id, memory.c.value).where(memory.c.brand_id == b, memory.c.key == key)).first()
            if row and row.value == text:
                continue
            if row:
                c.execute(update(memory).where(memory.c.id == row.id).values(value=text, source=url, updated_at=now))
            else:
                c.execute(memory.insert().values(brand_id=b, key=key, value=text, source=url, updated_at=now))
            n += 1
    return n


FACT_FILES = {"dendo_facts.json": "dendo", "lv_facts.json": "lv", "nxa_facts.json": "nxa"}


def fact_pages(folder=None):
    """knowledge/<brand>_facts.json: {key: {text, source}} read from our own code and docs (read-only)."""
    folder = folder or os.path.dirname(SNAPSHOT)
    out = {}
    for fn, brand in FACT_FILES.items():
        p = os.path.join(folder, fn)
        if not os.path.exists(p):
            continue
        for k, v in json.load(open(p, encoding="utf-8")).items():
            if isinstance(v, dict) and v.get("text"):
                out[(brand, ("code:" + re.sub(r"[^a-z0-9_-]+", "-", k.lower()))[:80])] = (v["text"][:MAX_PAGE], str(v.get("source", fn))[:300])
    return out


def load_facts(eng, items):
    from backend.app.ops import memory
    db.metadata.create_all(eng)
    n = 0; now = datetime.utcnow()
    with eng.begin() as c:
        for (b, key), (text, src) in items.items():
            row = c.execute(select(memory.c.id, memory.c.value).where(memory.c.brand_id == b, memory.c.key == key)).first()
            if row and row.value == text:
                continue
            if row:
                c.execute(update(memory).where(memory.c.id == row.id).values(value=text, source=src, updated_at=now))
            else:
                c.execute(memory.insert().values(brand_id=b, key=key, value=text, source=src, updated_at=now))
            n += 1
    return n


def facts(eng, brand, topic="", limit=1800):
    """The most relevant own-page text for this brand and topic, for the writer prompt."""
    from backend.app.ops import memory
    try:
        with eng.connect() as c:
            rows = c.execute(select(memory.c.key, memory.c.value).where(memory.c.brand_id == brand)).all()
    except Exception:
        return ""
    words = {w for w in re.findall(r"[a-z]{4,}", (topic or "").lower())}
    rows.sort(key=lambda r: (not r.key.startswith("winner:"), -sum(w in r.value.lower() for w in words), not (r.key.startswith("page:/products") or r.key.startswith("code:")), r.key))
    out, size = [], 0
    for r in rows:
        if size >= limit:
            break
        chunk = r.value[: limit - size]; out.append(chunk); size += len(chunk)
    return "\n".join(out)


if __name__ == "__main__":
    eng = db.make_engine(os.environ["AUTOPILOT_DB_URL"])
    try:
        pages = fetch()
    except Exception:
        pages = {}
    if not pages and os.path.exists(SNAPSHOT):
        pages = json.load(open(SNAPSHOT, encoding="utf-8"))
    print({"pages": len(pages), "changed": load(eng, pages), "facts_changed": load_facts(eng, fact_pages())})

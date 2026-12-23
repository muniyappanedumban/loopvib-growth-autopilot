"""Learn Route explainers: posts and Reels scripts built only from our own pages (raji_memory, loaded by knowledge.py).

make(eng, brand, angle) -> a post waiting for approval (captions per platform) + a Reels script kept beside it.
Angles: how (how it works), register (how to register), who (who it is for).
Nothing is invented: scenes are sentences from our pages; a money amount that is not on our pages stops the post.
No facts loaded for a brand -> refused, never written from imagination.
"""
import re
from sqlalchemy import Table, Column, Integer, JSON, DateTime, select, func
from backend.app import db

ANGLES = {"how": ("How Learn Route works", ["learn", "route", "course", "find", "map", "search", "save", "works"]),
          "register": ("How to register for a course", ["register", "sign", "join", "apply", "link", "official", "start"]),
          "who": ("Who Learn Route is for", ["student", "learner", "parent", "driver", "people", "anyone", "for", "who"])}
MONEY = re.compile(r"(₹\s?\d[\d,]*|\brs\.?\s?\d[\d,]*|\d[\d,]*\s?(?:rupees|/-))", re.I)

scripts = Table("explainer_scripts", db.metadata,
    Column("post_id", Integer, primary_key=True), Column("brand_id", db.String(20), nullable=False),
    Column("angle", db.String(12), nullable=False), Column("script", JSON, nullable=False),
    Column("created_at", DateTime, server_default=func.now()))


def sentences(text):
    out = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        s = re.sub(r"\s+", " ", s).strip()
        if 25 <= len(s) <= 180 and not s.lower().startswith(("cookie", "copyright", "©", "menu")):
            out.append(s)
    return list(dict.fromkeys(out))


def pick(sents, words, n=3):
    scored = sorted(sents, key=lambda s: -sum(w in s.lower() for w in words))
    hit = [s for s in scored if sum(w in s.lower() for w in words)]
    return (hit + [s for s in sents if s not in hit])[:n] if hit else []


def money_ok(texts, facts):
    allowed = {m.group(0).replace(" ", "").lower() for m in MONEY.finditer(facts or "")}
    return all(m.group(0).replace(" ", "").lower() in allowed for t in texts for m in MONEY.finditer(t or ""))


def make(eng, brand, angle, lang="English", writer=None):
    from server import assets, knowledge
    if angle not in ANGLES:
        raise ValueError("angle is how, register or who")
    title, words = ANGLES[angle]
    facts = knowledge.facts(eng, brand, "learn route " + " ".join(words), limit=4000)
    scenes = pick(sentences(facts), words)
    if not facts or len(scenes) < 2:
        raise LookupError("not enough facts from our own pages for this brand yet; load them first (knowledge refresh)")
    w = writer or assets.write
    got = w(brand, f"{title}: {scenes[0]}", "", lang, "More app installs", "")
    posts = {k: v for k, v in got.get("posts", {}).items() if v}
    hook = title + "?" if not title.endswith("?") else title
    script = {"length_s": 8 + 7 * len(scenes), "hook": {"t": "0-3 s", "say": hook, "screen": title},
              "scenes": [{"t": f"{3 + 7 * i}-{10 + 7 * i} s", "say": s, "screen": " ".join(s.split()[:7])} for i, s in enumerate(scenes)],
              "cta": {"say": "Open Learn Route in the app to see more.", "screen": "Learn Route"},
              "source": "Sentences from our own pages (raji_memory); edit before recording."}
    texts = list(posts.values()) + [s["say"] for s in script["scenes"]]
    from server.rules import broken, promoted
    why = next((w for w in (broken(t, promoted(eng)) for t in texts) if w), None)
    if why:
        raise ValueError(f"not saved: the text {why}")
    if not money_ok(texts, facts):
        raise ValueError("the text names an amount that is not on our pages; not saved")
    with eng.begin() as c:
        pid = c.execute(db.posts.insert().values(brand_id=brand, title=f"[Learn Route] {title}"[:200], status="awaiting_approval")).inserted_primary_key[0]
        known = {r[0] for r in c.execute(select(db.platforms.c.id))}
        n = 0
        for plat, text in posts.items():
            p = plat.lower().replace(" ", "").replace("youtubeshorts", "youtube").replace("googlebusiness", "gbp")
            if p in known:
                c.execute(db.post_versions.insert().values(post_id=pid, platform_id=p, caption=str(text)[:5000])); n += 1
        c.execute(db.approvals.insert().values(kind="post", ref_id=pid, status="pending"))
        c.execute(scripts.insert().values(post_id=pid, brand_id=brand, angle=angle, script=script))
    return {"post_id": pid, "versions": n, "status": "awaiting_approval", "script": script, "source": got.get("source", "template")}


def get(eng, pid):
    with eng.connect() as c:
        r = c.execute(select(scripts).where(scripts.c.post_id == pid)).mappings().first()
    return dict(r) | {"created_at": str(r["created_at"])} if r else None

"""Reach engine: write and check every post the way the platforms decide who sees it, then learn from our own results.

What the feeds reward (public creator guidance from Instagram, YouTube and Meta): people stopping in the first
seconds, watching to the end, shares and saves, early comments, and posting when followers are active.
So every draft is checked for: a hook first line, a share or save reason, a question that invites comments,
the right length and hashtag count for the platform. A weak draft is fixed before it reaches the owner.
learn(): 24 h after a post goes out, its real numbers are compared; the best ones per brand become RAJI memory
("winner:<job>") so the writer copies what worked. No numbers are invented and no reach is promised.
"""
import os, re
from datetime import datetime, timedelta
from sqlalchemy import select, func, update
from backend.app import db

PROMPT_RULES = (
    "Write for reach: the first line must stop the scroll (a question, a surprise, a local place or a number from the facts). "
    "Give people a reason to share or save it (\"send this to a friend in {city}\", \"save this for later\"). "
    "End with one easy question so people comment. For Reels and Shorts write a 7-20 second script: "
    "0-2 s hook on screen, then the point, then a twist or answer at the end so people watch again. "
    "Instagram 3-5 hashtags, YouTube title under 60 characters.")

SHARE = re.compile(r"\b(share|send|tag|forward|save|anuppu|anupunga|bhejo)\w*", re.I)
HOOK = re.compile(r"(\?|!|\d|^(you|your|did|why|how|what|when|stop|wait|this|enga|ithu|yaar))", re.I)
LIMITS = {"instagram": (60, 2200, 3, 5), "facebook": (40, 600, 0, 3), "youtube": (20, 5000, 0, 15),
          "telegram": (20, 1200, 0, 3), "threads": (20, 500, 0, 2), "linkedin": (40, 1300, 0, 3)}
SHARE_LINE = {"instagram": "Send this to a friend who needs it 👇", "facebook": "Share this with your friends here.",
              "telegram": "Forward this to someone who needs it.", "threads": "Tag a friend who needs this."}
QUESTION = "What do you think? Tell us below 👇"


def score(caption, platform):
    """0-100 and which checks failed. Only the parts we can check in text."""
    text = (caption or "").strip()
    lines = [l for l in text.splitlines() if l.strip()]
    first = lines[0] if lines else ""
    lo, hi, tmin, tmax = LIMITS.get(platform, (20, 2000, 0, 5))
    tags = re.findall(r"#\w+", text)
    if platform == "youtube":
        tags = [t for t in tags if t.lower() != "#shorts"]
    checks = {
        "hook": bool(first) and len(first) <= 90 and bool(HOOK.search(first.strip())),
        "share_or_save": bool(SHARE.search(text)),
        "question": "?" in " ".join(lines[-3:]) if lines else False,
        "length": lo <= len(text) <= hi,
        "hashtags": tmin <= len(tags) <= tmax,
    }
    if platform == "youtube":
        title = next((l[6:].strip() for l in lines if l.upper().startswith("TITLE:")), first)
        checks["hook"] = 0 < len(title) <= 60
    w = {"hook": 30, "share_or_save": 25, "question": 20, "length": 15, "hashtags": 10}
    return {"score": sum(w[k] for k, ok in checks.items() if ok), "missing": [k for k, ok in checks.items() if not ok]}


def improve(caption, platform):
    """Fix what can be fixed without changing meaning: add a share line, add a question, trim hashtags."""
    text = (caption or "").rstrip()
    s = score(text, platform)
    if not s["missing"]:
        return text, s
    tags = re.findall(r"#\w+", text)
    body = re.sub(r"(\s*#\w+)+\s*$", "", text).rstrip() if tags else text
    if "share_or_save" in s["missing"] and platform in SHARE_LINE:
        body += "\n" + SHARE_LINE[platform]
    if "question" in s["missing"] and platform != "youtube":
        body += "\n" + QUESTION
    lo, hi, tmin, tmax = LIMITS.get(platform, (20, 2000, 0, 5))
    keep = [t for t in tags if platform != "youtube" or t.lower() != "#shorts"][:tmax]
    if platform == "youtube" and "#shorts" in text.lower():
        keep.append("#Shorts")
    out = body + ("\n\n" + " ".join(keep) if keep else "")
    return out[:hi], score(out[:hi], platform)


def _metrics(c, job_id):
    rows = c.execute(select(db.analytics_snapshots.c.metric, func.max(db.analytics_snapshots.c.value))
                     .where(db.analytics_snapshots.c.job_id == job_id).group_by(db.analytics_snapshots.c.metric)).all()
    return {m: v for m, v in rows}


def engagement(m):
    seen = m.get("reach") or m.get("views") or m.get("impressions")
    if not seen:
        return None
    return (m.get("likes", 0) + 2 * m.get("comments", 0) + 3 * m.get("shares", 0) + 3 * m.get("saved", 0)) / seen


def learn(eng, now=None, top_share=0.2, min_posts=3):
    """Best real posts per brand (24 h or older) -> RAJI memory 'winner:<job>'. Returns how many were saved."""
    now = now or datetime.utcnow()
    from backend.app.ops import memory
    db.metadata.create_all(eng)
    J, V, P = db.publishing_jobs, db.post_versions, db.posts
    saved = 0
    with eng.begin() as c:
        rows = c.execute(select(J.c.id, J.c.run_at, V.c.caption, V.c.platform_id, P.c.brand_id)
                         .join(V, V.c.id == J.c.version_id).join(P, P.c.id == V.c.post_id)
                         .where(J.c.status == "published", J.c.run_at <= now - timedelta(hours=24))).all()
        by = {}
        for r in rows:
            m = _metrics(c, r.id); e = engagement(m)
            if e is not None:
                by.setdefault(r.brand_id, []).append((e, r, m))
        for brand, items in by.items():
            if len(items) < min_posts:
                continue
            items.sort(key=lambda x: -x[0])
            for e, r, m in items[:max(1, int(len(items) * top_share))]:
                key = f"winner:{r.id}"
                text = (f"This {r.platform_id} post did well for us (engagement {e:.1%}; "
                        + ", ".join(f"{k} {v}" for k, v in sorted(m.items())) + f"). Write more like it:\n{r.caption[:1500]}")
                if c.execute(select(memory.c.id).where(memory.c.brand_id == brand, memory.c.key == key)).first():
                    c.execute(update(memory).where(memory.c.brand_id == brand, memory.c.key == key).values(value=text, updated_at=now))
                else:
                    c.execute(memory.insert().values(brand_id=brand, key=key, value=text, source="our own results", updated_at=now))
                saved += 1
    return saved


if __name__ == "__main__":
    print({"winners_saved": learn(db.make_engine(os.environ["AUTOPILOT_DB_URL"]))})

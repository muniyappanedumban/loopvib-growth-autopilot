"""/reach: one switch that runs zero-cost growth by itself.

Start creates (once, never twice) the running campaigns that make the content every day:
- our own city pages (Coimbatore, Dharmapuri): 2 local posts a day, our brands mentioned only where live, 1 in 4;
- a face series per brand: 1 Reel script a day with a recurring character and a twist.
The hourly planner writes them, the reach engine checks and fixes each draft, the worker posts at the best hour,
insights come back every 6 h and learn() keeps what worked. With "auto" on, posts go out without a person
(only on connected accounts, never paid, stopped by the emergency stop). Ad money is never touched here.
"""
import hashlib
from datetime import date, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel
from sqlalchemy import select, update, func
from . import db

RULE_AUTO = "rule_publish_best_time"
PLAN = [  # brand, goal, cities, posts/day, platforms: our own pages (@dendo.app, @nxaride, Dendo YouTube, LoopVib)
    ("dendo", "Local page", ["Coimbatore", "Dharmapuri"], 2, ["instagram", "facebook", "youtube", "threads", "telegram"]),
    ("dendo", "Face series", ["Coimbatore", "Dharmapuri"], 1, ["instagram", "facebook", "youtube"]),
    ("dendo", "YouTube series", ["Coimbatore", "Dharmapuri"], 1, ["youtube"]),
    ("nxa", "Local page", ["Coimbatore"], 1, ["instagram", "facebook", "threads"]),
    ("nxa", "Face series", ["Coimbatore"], 1, ["instagram", "facebook", "youtube"]),
    ("lv", "Face series", ["India"], 1, ["instagram", "facebook", "youtube"]),
]


def _set(c, key, value):
    if c.execute(select(db.settings.c.key).where(db.settings.c.key == key)).first():
        c.execute(update(db.settings).where(db.settings.c.key == key).values(value=value))
    else:
        c.execute(db.settings.insert().values(key=key, value=value))


def start(eng, uid, auto):
    made = []
    with eng.begin() as c:
        have = {r.id for r in c.execute(select(db.brands.c.id))}
        for brand, goal, cities, ppd, plats in PLAN:
            if brand not in have:
                c.execute(db.brands.insert().values(id=brand, name=brand, settings={}))
            running = c.execute(select(db.campaigns_auto.c.id).where(db.campaigns_auto.c.brand_id == brand, db.campaigns_auto.c.goal == goal,
                                                                     db.campaigns_auto.c.status.in_(["running", "paused"]))).first()
            mode = "auto_within_rules" if auto else "each"
            if running:
                c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == running.id).values(approval_mode=mode, status="running"))
                continue
            cid = c.execute(db.campaigns_auto.insert().values(brand_id=brand, goal=goal, start=date.today(), days=30, posts_per_day=ppd,
                            platforms=plats, cities=cities, langs=["Tamil + English"] if brand != "lv" else ["English"],
                            status="running", approval_mode=mode, made=0, created_by=uid)).inserted_primary_key[0]
            made.append(cid)
        _set(c, RULE_AUTO, bool(auto))
        _set(c, "reach_on", True)
        c.execute(db.audit_log.insert().values(user_id=uid, action="reach.start", target=",".join(map(str, made)), detail={"auto": bool(auto)}, ok=True))
    return made


def status(eng):
    from server import reach
    since = datetime.utcnow() - timedelta(days=7)
    with eng.connect() as c:
        st = {r.key: r.value for r in c.execute(select(db.settings).where(db.settings.c.key.in_(["reach_on", RULE_AUTO, "emergency_stop"])))}
        camps = [dict(r) for r in c.execute(select(db.campaigns_auto).where(db.campaigns_auto.c.goal.in_(["Local page", "More followers", "Face series", "YouTube series"]),
                                                                              db.campaigns_auto.c.status == "running")).mappings()]
        acc = {}
        for r in c.execute(select(db.connected_accounts.c.brand_id, db.connected_accounts.c.platform_id, db.connected_accounts.c.status)):
            acc.setdefault(r.brand_id, []).append({"platform": r.platform_id, "status": r.status})
        rows = c.execute(select(db.posts.c.id, db.posts.c.brand_id, db.posts.c.status, db.post_versions.c.platform_id, db.post_versions.c.caption)
                         .join(db.post_versions, db.post_versions.c.post_id == db.posts.c.id).where(db.posts.c.created_at >= since)).all()
        from backend.app.ops import memory
        winners = c.execute(select(memory.c.brand_id, func.count()).where(memory.c.key.like("winner:%")).group_by(memory.c.brand_id)).all()
    scores = [reach.score(r.caption, r.platform_id)["score"] for r in rows]
    by = {}
    for r in rows:
        b = by.setdefault(r.brand_id, {"drafts": 0, "waiting": 0, "out": 0})
        b["drafts"] += 1
        b["waiting"] += r.status == "awaiting_approval"
        b["out"] += r.status in ("scheduled", "published")
    return {"on": bool(st.get("reach_on")), "auto": bool(st.get(RULE_AUTO)), "stopped": bool(st.get("emergency_stop")),
            "campaigns": [{"id": x["id"], "brand": x["brand_id"], "goal": x["goal"], "per_day": x["posts_per_day"], "made": x["made"],
                           "mode": x["approval_mode"], "cities": x["cities"]} for x in camps],
            "accounts": acc, "last7": by, "avg_reach_score": round(sum(scores) / len(scores)) if scores else None,
            "winners": {b: n for b, n in winners},
            "needs_you": [f"Connect Instagram/Facebook/YouTube for the {b} page" for b, *_ in PLAN if not acc.get(b)]}


def router(eng):
    r = APIRouter(prefix="/reach")
    db.metadata.create_all(eng)

    def user(authorization: str = Header(default="")):
        tok = authorization.removeprefix("Bearer ").strip()
        th = hashlib.sha256(tok.encode()).hexdigest()
        with eng.connect() as c:
            u = c.execute(select(db.users).join(db.sessions, db.sessions.c.user_id == db.users.c.id)
                          .where(db.sessions.c.token_hash == th, db.sessions.c.expires_at > datetime.utcnow())).mappings().first()
        if not tok or not u or not u["active"]:
            raise HTTPException(401, "sign in")
        return dict(u)

    def owner(u=Depends(user)):
        if u["role"] != "Super Admin":
            raise HTTPException(403, "only the owner can start or stop automatic growth")
        return u

    class Start(BaseModel):
        auto: bool = True

    @r.get("")
    def get(u=Depends(user)):
        return status(eng)

    @r.post("/start")
    def go(b: Start, u=Depends(owner)):
        return {"created": start(eng, u["id"], b.auto), **status(eng)}

    @r.post("/stop")
    def stop(u=Depends(owner)):
        with eng.begin() as c:
            _set(c, "reach_on", False); _set(c, RULE_AUTO, False)
            c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.goal.in_(["Local page", "More followers", "Face series", "YouTube series"]),
                                                      db.campaigns_auto.c.status == "running").values(status="paused"))
            c.execute(db.audit_log.insert().values(user_id=u["id"], action="reach.stop", target="", detail={}, ok=True))
        return status(eng)

    return r

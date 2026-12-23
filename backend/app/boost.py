"""Ads & Boost: the one place to ask for paid reach. Reuses the approvals table (kind ad_budget, as /ad-budget/request)
and the settings table; no second ad system.

Money safety:
- Only a Super Admin approves or rejects (with a comment); every step is audited.
- Monthly caps per brand and overall (settings boost_caps); a request over a cap is refused.
- zero_cost_mode on: nothing can be approved or launched.
- Approval never launches anything. Launch goes only through the official Meta Marketing API or Google Ads API and only
  when ad-account keys exist in Secrets Manager; with no keys the answer is "Ready, connect the ad account in Settings".
  The launch call itself is not built yet, so a request with keys gets an honest 501, never a fake launch.
- Alerts (through ops findings) at 80% and 100% of a cap and when a platform rejects an ad.
Results come only from real platform numbers stored on the row (spent_inr, ext_id, metrics); none = "No ads run yet."
"""
import json, re
from datetime import datetime, date, timedelta
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Float, Date, DateTime, Text, JSON, select, update, func
from . import db

PLATFORMS = {"meta": "Instagram/Facebook", "youtube": "YouTube", "loopvib": "LoopVib in-app"}
GOALS = ("reach", "installs", "profile_visits", "messages")
SENSITIVE = re.compile(r"\b(health|disease|diabet|religio|hindu|muslim|christian|caste|dalit|politic|party|election|bjp|congress|dmk)\w*", re.I)
SIZES = {"meta": {"photo", "carousel", "video", "reel", "story"}, "youtube": {"video", "reel"}, "loopvib": {"photo", "carousel", "video", "text"}}
KEYS = {"meta": ("meta_ad_account_id", "meta_token"), "youtube": ("gads_customer_id", "gads_developer_token", "gads_refresh_token")}

boosts = Table("boost_requests", db.metadata,
    Column("id", Integer, primary_key=True), Column("brand", String(10), nullable=False, index=True),
    Column("post_id", Integer, nullable=False), Column("platform", String(10), nullable=False),
    Column("goal", String(20), nullable=False), Column("city", String(80), nullable=False),
    Column("lat", Float), Column("lng", Float), Column("km", Float),
    Column("lang", String(30), nullable=False, default="English"),
    Column("age_min", Integer, nullable=False, default=18), Column("age_max", Integer, nullable=False, default=65),
    Column("daily_inr", Integer, nullable=False), Column("days", Integer, nullable=False), Column("start", Date, nullable=False),
    Column("status", String(30), nullable=False, default="pending"), Column("approval_id", Integer),
    Column("asked_by", Integer), Column("approved_by", Integer), Column("comment", Text, default=""),
    Column("spent_inr", Integer, nullable=False, default=0), Column("ext_id", String(80)),
    Column("metrics", JSON, nullable=False, default=dict), Column("created_at", DateTime, server_default=func.now()))

LIVE_STATES = ("approved_waiting_account", "running", "paused")


def live_cities():
    """Live and later cities per brand from server/brands.json (owner-given). LoopVib: all India."""
    p = Path(__file__).resolve().parents[2] / "server" / "brands.json"
    out = {"lv": {"live": ["India"], "later": []}}
    try:
        for b in json.loads(p.read_text())["brands"]:
            bid = {"nxa": "nxa", "dendo": "dendo"}.get(str(b.get("id", "")).lower())
            if bid:
                out[bid] = {"live": list(b.get("cities", [])), "later": list(b.get("cities_later", b.get("coming", [])))}
    except Exception:
        pass
    out.setdefault("dendo", {"live": ["Dharmapuri", "Coimbatore"], "later": ["Bengaluru"]})
    out.setdefault("nxa", {"live": ["Coimbatore"], "later": ["Chennai"]})
    for b in out.values():
        b["later"] = b["later"] or []
    out["dendo"]["later"] = out["dendo"]["later"] or ["Bengaluru"]
    out["nxa"]["later"] = out["nxa"]["later"] or ["Chennai"]
    return out


def _get(c, key):
    return c.execute(select(db.settings.c.value).where(db.settings.c.key == key)).scalar()


def _put(c, key, val):
    if c.execute(update(db.settings).where(db.settings.c.key == key).values(value=val)).rowcount == 0:
        c.execute(db.settings.insert().values(key=key, value=val))


def _month_used(c, brand=None):
    start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    q = select(boosts.c.daily_inr, boosts.c.days).where(boosts.c.status.in_(("pending",) + LIVE_STATES + ("done",)),
                                                        boosts.c.created_at >= start)
    if brand:
        q = q.where(boosts.c.brand == brand)
    return sum(d * n for d, n in c.execute(q))


def _row(r):
    d = dict(r._mapping)
    return {k: (str(v) if isinstance(v, (datetime, date)) else v) for k, v in d.items()} | {"total_inr": d["daily_inr"] * d["days"]}


def findings(eng):
    """Cap and platform alerts for ops.check: {key: (severity, message)}."""
    out = {}
    try:
        with eng.connect() as c:
            caps = _get(c, "boost_caps") or {}
            for k, cap in caps.items():
                if not cap:
                    continue
                used = _month_used(c, None if k == "overall" else k)
                name = "overall" if k == "overall" else k
                if used >= cap:
                    out[f"boost.cap100.{k}"] = ("bad", f"Ads: the {name} monthly cap of ₹{cap} is fully used (₹{used}).")
                elif used >= 0.8 * cap:
                    out[f"boost.cap80.{k}"] = ("warn", f"Ads: {int(used * 100 / cap)}% of the {name} monthly cap of ₹{cap} is used.")
            for r in c.execute(select(boosts.c.id, boosts.c.platform).where(boosts.c.status == "platform_rejected")):
                out[f"boost.rejected.{r.id}"] = ("bad", f"Ads: {PLATFORMS.get(r.platform, r.platform)} rejected boost #{r.id}.")
    except Exception:
        pass
    return out


def _has_keys(brand, platform):
    names = KEYS.get(platform)
    if not names:
        return False
    try:
        from server.dispatch import load_secret
        s = load_secret(f"marketing-autopilot/{brand}")
    except Exception:
        return False
    return all(s.get(n) for n in names)


class BoostIn(BaseModel):
    brand: str
    post_id: int
    platform: str
    goal: str
    city: str
    lat: float | None = None
    lng: float | None = None
    km: float | None = None
    lang: str = "English"
    age_min: int = 18
    age_max: int = 65
    daily_inr: int
    days: int
    start: str
    interests: str = ""


class CapIn(BaseModel):
    brand: str            # dendo | nxa | lv | overall
    month_cap_inr: int


class Decide(BaseModel):
    comment: str = ""


def _post_check(c, b):
    """Creative check: approved post, a format the platform takes, text rules, no price that is not in the offer."""
    p = c.execute(select(db.posts).where(db.posts.c.id == b.post_id)).first()
    if not p:
        raise HTTPException(404, "no such post")
    if p.brand_id != b.brand:
        raise HTTPException(422, "the post belongs to another brand")
    if p.status not in ("approved", "scheduled", "published", "posted"):
        raise HTTPException(422, "only approved posts can be boosted")
    texts = [r.caption for r in c.execute(select(db.post_versions.c.caption).where(db.post_versions.c.post_id == b.post_id))]
    A, V = db.content_assets, db.post_versions
    kinds = {k for (k,) in c.execute(select(A.c.kind).select_from(V.join(A, A.c.id == V.c.asset_id)).where(V.c.post_id == b.post_id))}
    if b.platform == "youtube" and not kinds & {"video", "short", "reel"}:
        raise HTTPException(422, "YouTube needs a video")
    kinds = {"reel" if k == "short" else k for k in kinds}
    if kinds and not kinds & SIZES[b.platform]:
        raise HTTPException(422, f"this post's format does not fit {PLATFORMS[b.platform]}")
    from server.rules import broken
    for t in texts + [p.title]:
        w = broken(t)
        if w:
            raise HTTPException(422, f"creative check: the text {w}")
    offer = str(_get(c, f"offer_{b.brand}") or "")
    for t in texts + [p.title]:
        for amt in re.findall(r"(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*)", t, re.I):
            if amt.replace(",", "") not in offer.replace(",", ""):
                raise HTTPException(422, "creative check: the text shows a price that is not in the offer")


def router(eng, audit, need, has_keys=None):
    r = APIRouter()
    keys_ok = has_keys or (lambda b, p: _has_keys(b, p))
    sa = need("money.approve")      # Super Admin only

    @r.get("/boost")
    def state(brand: str = "", u=Depends(need("read"))):
        with eng.connect() as c:
            q = select(boosts).order_by(boosts.c.id.desc()).limit(200)
            if brand:
                q = q.where(boosts.c.brand == brand)
            reqs = [_row(x) for x in c.execute(q)]
            caps = _get(c, "boost_caps") or {}
            zero = _get(c, "zero_cost_mode") is not False
            used = {k: _month_used(c, None if k == "overall" else k) for k in ("dendo", "nxa", "lv", "overall")}
            sug = _suggest(c, brand, caps, used) if brand else None
        ran = [x for x in reqs if x["ext_id"]]
        month = datetime.utcnow().strftime("%Y-%m")
        tot = {"spent_inr": sum(x["spent_inr"] for x in ran if x["created_at"][:7] == month)}
        for m in ("reach", "clicks", "installs"):
            tot[m] = sum(int((x["metrics"] or {}).get(m, 0)) for x in ran if x["created_at"][:7] == month)
        return {"requests": reqs, "caps": caps, "used": used, "zero_cost_mode": zero, "cities": live_cities(),
                "platforms": PLATFORMS, "goals": GOALS, "results": ran, "month_totals": tot,
                "results_note": "No ads run yet.", "suggestion": sug,
                "accounts": {p: keys_ok(brand or "lv", p) for p in KEYS}}

    def _suggest(c, brand, caps, used):
        """Top organic post by real engagement in the last 7 days; a ₹ amount within the remaining cap. Never approves."""
        S, J, V, P = db.analytics_snapshots, db.publishing_jobs, db.post_versions, db.posts
        since = datetime.utcnow() - timedelta(days=7)
        eng_sum = func.sum(S.c.value).label("e")
        top = c.execute(select(P.c.id, P.c.title, eng_sum).select_from(S.join(J, J.c.id == S.c.job_id).join(V, V.c.id == J.c.version_id)
                        .join(P, P.c.id == V.c.post_id)).where(P.c.brand_id == brand, S.c.at >= since,
                        S.c.metric.in_(("likes", "comments", "shares", "saved", "total_interactions", "favorites")))
                        .group_by(P.c.id, P.c.title).order_by(eng_sum.desc()).limit(1)).first()
        if not top or not top.e:
            return None
        left = [caps[k] - used[k] for k in (brand, "overall") if caps.get(k)]
        if not left or min(left) < 5:
            return None
        days = 5
        daily = max(1, min(200, min(left) // days))
        return {"post_id": top.id, "title": top.title, "engagement": int(top.e), "daily_inr": daily, "days": days}

    @r.post("/boost/cap")
    def set_cap(b: CapIn, u=Depends(sa)):
        if b.brand not in ("dendo", "nxa", "lv", "overall") or b.month_cap_inr < 0:
            raise HTTPException(422, "brand is dendo, nxa, lv or overall, and the cap cannot be negative")
        with eng.begin() as c:
            caps = dict(_get(c, "boost_caps") or {}); caps[b.brand] = b.month_cap_inr
            _put(c, "boost_caps", caps)
            audit(c, u["id"], "boost.cap", detail={"brand": b.brand, "inr": b.month_cap_inr})
        return {"caps": caps}

    @r.post("/boost")
    def ask(b: BoostIn, u=Depends(need("post.write"))):
        if b.brand not in ("dendo", "nxa", "lv") or b.platform not in PLATFORMS or b.goal not in GOALS:
            raise HTTPException(422, "brand, platform and goal are needed")
        if not 1 <= b.days <= 90 or b.daily_inr < 1:
            raise HTTPException(422, "1-90 days and a daily amount are needed")
        if b.age_min < 18 or b.age_max < b.age_min or b.age_max > 65:
            raise HTTPException(422, "ages must be 18 or over")
        if SENSITIVE.search(" ".join([b.interests, b.city, b.lang])):
            raise HTTPException(422, "no targeting by health, religion, caste or politics")
        try:
            start = date.fromisoformat(b.start)
        except ValueError:
            raise HTTPException(422, "start date YYYY-MM-DD is needed")
        if start < datetime.utcnow().date():
            raise HTTPException(422, "the start date is in the past")
        cities = live_cities()[b.brand]
        if b.brand != "lv":
            if b.city in cities["later"]:
                raise HTTPException(422, f"{b.city} opens after New Year")
            if b.city not in cities["live"]:
                raise HTTPException(422, "only live cities: " + ", ".join(cities["live"]))
        elif b.lat is not None and not (6 <= b.lat <= 37.5 and 68 <= (b.lng or 0) <= 97.5):
            raise HTTPException(422, "the pin must be inside India")
        if b.km is not None and not 1 <= b.km <= 100:
            raise HTTPException(422, "radius is 1 to 100 km")
        total = b.daily_inr * b.days
        with eng.begin() as c:
            _post_check(c, b)
            caps = _get(c, "boost_caps") or {}
            if not caps.get(b.brand) or not caps.get("overall"):
                raise HTTPException(409, "the owner has not set the monthly caps yet (brand and overall)")
            for k in (b.brand, "overall"):
                if _month_used(c, None if k == "overall" else k) + total > caps[k]:
                    raise HTTPException(409, f"this would go over the {'overall' if k == 'overall' else k} monthly cap of ₹{caps[k]}")
            vals = b.model_dump(exclude={"interests", "start"}) | {"city": b.city.strip()[:80], "lang": b.lang[:30], "start": start,
                                                                  "asked_by": u["id"], "created_at": datetime.utcnow()}
            bid = c.execute(boosts.insert().values(**vals)).inserted_primary_key[0]
            aid = c.execute(db.approvals.insert().values(kind="ad_budget", ref_id=bid, amount_inr=total, status="pending")).inserted_primary_key[0]
            c.execute(update(boosts).where(boosts.c.id == bid).values(approval_id=aid))
            audit(c, u["id"], "boost.request", bid, {"inr": total, "platform": b.platform, "city": b.city})
            return _row(c.execute(select(boosts).where(boosts.c.id == bid)).first())

    def _set(bid, u, frm, to, action, comment="", check_zero=False):
        with eng.begin() as c:
            if check_zero and _get(c, "zero_cost_mode") is not False:
                audit(c, u["id"], "boost.blocked_zero_cost", bid, ok=False)
                raise HTTPException(423, "zero-cost mode is on: nothing can run. Turn it off in Settings → Advanced first.")
            x = c.execute(select(boosts).where(boosts.c.id == bid)).first()
            if not x:
                raise HTTPException(404, "no such boost")
            if x.status not in frm:
                raise HTTPException(409, f"not possible while {x.status}")
            vals = {"status": to}
            if action in ("approve", "reject"):
                vals |= {"approved_by": u["id"], "comment": comment[:500]}
                c.execute(update(db.approvals).where(db.approvals.c.id == x.approval_id).values(
                    status="approved" if action == "approve" else "rejected", decided_by=u["id"], decided_at=datetime.utcnow()))
            c.execute(update(boosts).where(boosts.c.id == bid).values(**vals))
            audit(c, u["id"], "boost." + action, bid, {"comment": comment[:200]} if comment else {})
            return _row(c.execute(select(boosts).where(boosts.c.id == bid)).first())

    @r.post("/boost/{bid}/approve")
    def approve(bid: int, b: Decide = Decide(), u=Depends(sa)):
        return _set(bid, u, ("pending",), "approved_waiting_account", "approve", b.comment, check_zero=True)

    @r.post("/boost/{bid}/reject")
    def reject(bid: int, b: Decide = Decide(), u=Depends(sa)):
        return _set(bid, u, ("pending",), "rejected", "reject", b.comment)

    @r.post("/boost/{bid}/pause")
    def pause(bid: int, u=Depends(sa)):
        return _set(bid, u, ("running", "approved_waiting_account"), "paused", "pause")

    @r.post("/boost/{bid}/resume")
    def resume(bid: int, u=Depends(sa)):
        with eng.connect() as c:
            ran = c.execute(select(boosts.c.ext_id).where(boosts.c.id == bid)).scalar()
        return _set(bid, u, ("paused",), "running" if ran else "approved_waiting_account", "resume", check_zero=True)

    @r.post("/boost/{bid}/stop")
    def stop(bid: int, u=Depends(sa)):
        return _set(bid, u, ("pending", "running", "paused", "approved_waiting_account"), "stopped", "stop")

    @r.post("/boost/{bid}/launch")
    def launch(bid: int, u=Depends(sa)):
        with eng.begin() as c:
            if _get(c, "zero_cost_mode") is not False:
                raise HTTPException(423, "zero-cost mode is on: nothing can run.")
            x = c.execute(select(boosts).where(boosts.c.id == bid)).first()
            if not x or x.status != "approved_waiting_account":
                raise HTTPException(409, "only an approved boost waiting for the ad account can start")
            if not keys_ok(x.brand, x.platform):
                audit(c, u["id"], "boost.launch_no_keys", bid, ok=False)
                raise HTTPException(409, "Ready, connect the ad account in Settings")
            audit(c, u["id"], "boost.launch_not_built", bid, ok=False)
        raise HTTPException(501, "The ad account is connected, but starting ads through the official API is not built yet. Nothing was spent.")

    return r

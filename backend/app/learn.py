"""Learn Route: learning places and courses for Dendo and NexaRide people, managed by admins. Free only.

Members (customers, drivers, vendors): search, categories, details, official link, save, recent, multi-stop route, report.
Admins: categories, places, verification with evidence, featured and rank, remove and restore, history and restore,
reports, link checks. Every route checks feature switches (module "learn"; sections: search, routes, saves, reports).
Directions use free OpenStreetMap links; no paid map service, no key.
"""
import math, re, urllib.request
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Text, Float, Boolean, DateTime, JSON, UniqueConstraint, select, update, func, or_
from . import db, feature
from .member import member_dep

KINDS = ("school", "college", "university", "coaching", "training", "coding", "business", "language", "certification",
         "workshop", "library", "internship", "online")

cats = Table("learn_categories", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False, index=True),
    Column("name", String(80), nullable=False), Column("parent_id", Integer), Column("sort", Integer, nullable=False, default=0),
    UniqueConstraint("biz", "name", "parent_id"))

places = Table("learn_places", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False, index=True),
    Column("category_id", Integer), Column("kind", String(20), nullable=False), Column("name", String(160), nullable=False),
    Column("norm", String(160), nullable=False), Column("online", Boolean, nullable=False, default=False),
    Column("address", String(300), default=""), Column("city", String(80), default=""), Column("zone", String(80), default=""),
    Column("lat", Float), Column("lon", Float), Column("contact", String(120), default=""),
    Column("website", String(500), default=""), Column("course_url", String(500), default=""), Column("courses", JSON, default=list),
    Column("free", Boolean, nullable=False, default=False), Column("price_note", String(160), default=""), Column("hours", String(160), default=""),
    Column("verified", String(12), nullable=False, default="unverified"),   # unverified|verified|rejected
    Column("evidence", String(500), default=""), Column("verified_at", DateTime), Column("featured", Boolean, nullable=False, default=False),
    Column("rank", Integer, nullable=False, default=0), Column("status", String(12), nullable=False, default="draft"),   # draft|published|removed
    Column("link_ok", Boolean), Column("link_checked_at", DateTime), Column("updated_at", DateTime),
    UniqueConstraint("biz", "norm", "city"))

history = Table("learn_history", db.metadata,
    Column("id", Integer, primary_key=True), Column("place_id", Integer, nullable=False, index=True),
    Column("at", DateTime, nullable=False), Column("by", Integer), Column("action", String(30), nullable=False), Column("snapshot", JSON, nullable=False))

reports = Table("learn_reports", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False, index=True), Column("place_id", Integer, nullable=False),
    Column("member", String(80), nullable=False), Column("text", String(1000), nullable=False),
    Column("status", String(12), nullable=False, default="open"), Column("at", DateTime, nullable=False), Column("resolved_by", Integer))

marks = Table("learn_marks", db.metadata,   # saves and recent views per member
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False), Column("member", String(80), nullable=False, index=True),
    Column("place_id", Integer, nullable=False), Column("kind", String(6), nullable=False), Column("at", DateTime, nullable=False),
    UniqueConstraint("biz", "member", "place_id", "kind"))

EDIT = ("category_id", "kind", "name", "online", "address", "city", "zone", "lat", "lon", "contact", "website", "course_url", "courses",
        "free", "price_note", "hours", "rank")


def norm(s):
    return re.sub(r"[^a-z0-9\u0900-\u0dff]+", " ", (s or "").lower()).strip()[:160]


def _url_ok(u):
    return not u or bool(re.match(r"https://[^\s/$.?#].[^\s]*$", u))


def km(a, b, c, d):
    r = math.radians
    h = math.sin(r(c - a) / 2) ** 2 + math.cos(r(a)) * math.cos(r(c)) * math.sin(r(d - b) / 2) ** 2
    return round(6371 * 2 * math.asin(math.sqrt(h)), 2)


def public(p, near=None):
    d = {k: p[k] for k in ("id", "kind", "name", "online", "address", "city", "zone", "lat", "lon", "contact", "website", "course_url",
                           "courses", "free", "price_note", "hours", "featured", "category_id")}
    d["verified"] = p["verified"] == "verified"
    d["verified_at"] = str(p["verified_at"] or "")
    d["link_ok"] = p["link_ok"]
    if not d["verified"]:   # unverified facts are labelled, never shown as confirmed
        d["note"] = "Not verified yet: check with the institute before you go or pay."
    if near and p["lat"] is not None:
        d["km"] = km(near[0], near[1], p["lat"], p["lon"])
    if p["lat"] is not None:
        d["directions"] = f"https://www.openstreetmap.org/directions?route=;{p['lat']},{p['lon']}"
        d["geo"] = f"geo:{p['lat']},{p['lon']}?q={p['lat']},{p['lon']}"
    return d


def check_link(url, opener=urllib.request.urlopen):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "LearnRoute-linkcheck"})
        with opener(req, timeout=10) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def router(eng, current_user, need):
    r = APIRouter()
    member = member_dep()
    db.metadata.create_all(eng)

    def snap(c, pid, uid, action):
        p = c.execute(select(places).where(places.c.id == pid)).mappings().first()
        s = {k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(p).items()}
        c.execute(history.insert().values(place_id=pid, at=datetime.utcnow(), by=uid, action=action, snapshot=s))

    # ---------- members ----------
    @r.get("/m/{biz}/learn/categories")
    def m_cats(biz: str, m=Depends(member)):
        with eng.connect() as c:
            feature.require(c, biz, "learn", role=m["role"], zone=m["zone"], plan=m["plan"], account=m["member"])
            return [dict(x) for x in c.execute(select(cats).where(cats.c.biz == biz).order_by(cats.c.sort, cats.c.name)).mappings()
                    if not feature.allowed(c, biz, "learn", category=x["id"])]

    @r.get("/m/{biz}/learn/search")
    def m_search(biz: str, q: str = "", category: int | None = None, kind: str = "", city: str = "", free: bool | None = None,
                 online: bool | None = None, lat: float | None = None, lon: float | None = None, page: int = 1, m=Depends(member)):
        with eng.connect() as c:
            feature.require(c, biz, "learn", section="search", role=m["role"], zone=m["zone"] or city or None, plan=m["plan"], account=m["member"])
            w = [places.c.biz == biz, places.c.status == "published"]
            if category: w.append(places.c.category_id == category)
            if kind: w.append(places.c.kind == kind)
            if city: w.append(func.lower(places.c.city) == city.strip().lower())
            if free is not None: w.append(places.c.free == free)
            if online is not None: w.append(places.c.online == online)
            if q.strip():
                t = f"%{norm(q)}%"
                w.append(or_(places.c.norm.like(t), func.lower(places.c.city).like(f"%{q.strip().lower()}%"), func.lower(places.c.kind).like(t)))
            rows = [dict(x) for x in c.execute(select(places).where(*w)).mappings()
                    if not x["category_id"] or not feature.allowed(c, biz, "learn", category=x["category_id"])]
        near = (lat, lon) if lat is not None and lon is not None else None
        out = [public(x, near) for x in rows]
        out.sort(key=lambda d: (not d["featured"], not d["verified"], d.get("km", 1e9) if near else 0, -next(x["rank"] for x in rows if x["id"] == d["id"]), d["name"]))
        page = max(1, page)
        return {"total": len(out), "page": page, "items": out[(page - 1) * 20: page * 20]}

    def _place(c, biz, pid, published=True):
        p = c.execute(select(places).where(places.c.id == pid, places.c.biz == biz)).mappings().first()
        if not p or (published and p["status"] != "published"):
            raise HTTPException(404, "not found")
        return dict(p)

    @r.get("/m/{biz}/learn/places/{pid}")
    def m_place(biz: str, pid: int, m=Depends(member)):
        with eng.begin() as c:
            feature.require(c, biz, "learn", role=m["role"], zone=m["zone"], plan=m["plan"], account=m["member"])
            p = _place(c, biz, pid)
            if p["category_id"]: feature.require(c, biz, "learn", category=p["category_id"])
            if not c.execute(update(marks).where(marks.c.biz == biz, marks.c.member == m["member"], marks.c.place_id == pid, marks.c.kind == "view")
                             .values(at=datetime.utcnow())).rowcount:
                c.execute(marks.insert().values(biz=biz, member=m["member"], place_id=pid, kind="view", at=datetime.utcnow()))
            return public(p)

    class SaveIn(BaseModel):
        on: bool = True

    @r.post("/m/{biz}/learn/places/{pid}/save")
    def m_save(biz: str, pid: int, b: SaveIn, m=Depends(member)):
        with eng.begin() as c:
            feature.require(c, biz, "learn", section="saves", role=m["role"], account=m["member"])
            _place(c, biz, pid)
            c.execute(marks.delete().where(marks.c.biz == biz, marks.c.member == m["member"], marks.c.place_id == pid, marks.c.kind == "save"))
            if b.on:
                c.execute(marks.insert().values(biz=biz, member=m["member"], place_id=pid, kind="save", at=datetime.utcnow()))
        return {"saved": b.on}

    @r.get("/m/{biz}/learn/mine")
    def m_mine(biz: str, m=Depends(member)):
        with eng.connect() as c:
            feature.require(c, biz, "learn", role=m["role"], account=m["member"])
            out = {"saved": [], "recent": []}
            for x in c.execute(select(marks, places).join(places, places.c.id == marks.c.place_id)
                               .where(marks.c.biz == biz, marks.c.member == m["member"], places.c.status == "published")
                               .order_by(marks.c.at.desc())).mappings():
                lst = out["saved" if x["kind"] == "save" else "recent"]
                if len(lst) < 30: lst.append(public(x))
            return out

    class RouteIn(BaseModel):
        place_ids: list[int]; start_lat: float | None = None; start_lon: float | None = None

    @r.post("/m/{biz}/learn/route")
    def m_route(biz: str, b: RouteIn, m=Depends(member)):
        """Orders the stops nearest-first from the start (or the first stop); online places are listed apart."""
        if not 1 <= len(b.place_ids) <= 10: raise HTTPException(422, "1 to 10 stops")
        with eng.connect() as c:
            feature.require(c, biz, "learn", section="routes", role=m["role"], zone=m["zone"], account=m["member"])
            ps = [_place(c, biz, i) for i in dict.fromkeys(b.place_ids)]
        phys = [p for p in ps if p["lat"] is not None and not p["online"]]
        online = [public(p) for p in ps if p not in phys]
        cur = (b.start_lat, b.start_lon) if b.start_lat is not None else ((phys[0]["lat"], phys[0]["lon"]) if phys else None)
        order, total = [], 0.0
        while phys:
            nxt = min(phys, key=lambda p: km(cur[0], cur[1], p["lat"], p["lon"]))
            d = km(cur[0], cur[1], nxt["lat"], nxt["lon"]); total += d
            order.append(public(nxt) | {"leg_km": d}); cur = (nxt["lat"], nxt["lon"]); phys.remove(nxt)
        pts = ([f"{b.start_lat},{b.start_lon}"] if b.start_lat is not None else []) + [f"{p['lat']},{p['lon']}" for p in order]
        return {"stops": order, "online": online, "straight_line_km": round(total, 2),
                "note": "Distances are straight-line estimates; road distance and time come from the map app.",
                "directions": "https://www.openstreetmap.org/directions?route=" + ";".join(pts) if len(pts) >= 2 else (order[0]["directions"] if order else None)}

    class ReportIn(BaseModel):
        text: str

    @r.post("/m/{biz}/learn/places/{pid}/report")
    def m_report(biz: str, pid: int, b: ReportIn, m=Depends(member)):
        if not 5 <= len(b.text.strip()) <= 1000: raise HTTPException(422, "say what is wrong (5-1000 characters)")
        with eng.begin() as c:
            feature.require(c, biz, "learn", section="reports", role=m["role"], account=m["member"])
            _place(c, biz, pid)
            n = c.execute(select(func.count()).select_from(reports).where(reports.c.member == m["member"], reports.c.at > datetime.utcnow().replace(hour=0, minute=0))).scalar()
            if n >= 10: raise HTTPException(429, "too many reports today")
            rid = c.execute(reports.insert().values(biz=biz, place_id=pid, member=m["member"], text=b.text.strip(), at=datetime.utcnow())).inserted_primary_key[0]
        return {"id": rid}

    # ---------- admins ----------
    class CatIn(BaseModel):
        name: str; parent_id: int | None = None; sort: int = 0

    @r.get("/admin/{biz}/learn/categories")
    def a_cats(biz: str, u=Depends(need("read"))):
        if biz not in feature.BIZ: raise HTTPException(404, "unknown business")
        with eng.connect() as c:
            return [dict(x) for x in c.execute(select(cats).where(cats.c.biz == biz).order_by(cats.c.sort, cats.c.name)).mappings()]

    @r.post("/admin/{biz}/learn/categories")
    def a_cat_add(biz: str, b: CatIn, u=Depends(need("post.write"))):
        if biz not in feature.BIZ: raise HTTPException(404, "unknown business")
        if not b.name.strip(): raise HTTPException(422, "name needed")
        with eng.begin() as c:
            if b.parent_id and not c.execute(select(cats.c.id).where(cats.c.id == b.parent_id, cats.c.biz == biz)).first():
                raise HTTPException(422, "parent is not in this business")
            if c.execute(select(cats.c.id).where(cats.c.biz == biz, cats.c.name == b.name.strip(), cats.c.parent_id == b.parent_id)).first():
                raise HTTPException(409, "already exists")
            cid = c.execute(cats.insert().values(biz=biz, name=b.name.strip()[:80], parent_id=b.parent_id, sort=b.sort)).inserted_primary_key[0]
            c.execute(db.audit_log.insert().values(user_id=u["id"], action="learn.category.add", target=f"{biz}:{cid}", detail={}, ok=True))
        return {"id": cid}

    class PlaceIn(BaseModel):
        name: str; kind: str; category_id: int | None = None; online: bool = False; address: str = ""; city: str = ""; zone: str = ""
        lat: float | None = None; lon: float | None = None; contact: str = ""; website: str = ""; course_url: str = ""
        courses: list[str] = []; free: bool = False; price_note: str = ""; hours: str = ""; rank: int = 0

    def _validate(c, biz, b, pid=None):
        if b.kind not in KINDS: raise HTTPException(422, f"kind is one of {', '.join(KINDS)}")
        if not b.name.strip(): raise HTTPException(422, "name needed")
        if not (_url_ok(b.website) and _url_ok(b.course_url)): raise HTTPException(422, "links must be full https:// addresses")
        if not b.online and (b.lat is None or b.lon is None or not b.city.strip()): raise HTTPException(422, "a place you visit needs a city and map point")
        if b.lat is not None and not (6 <= b.lat <= 37.5 and 68 <= b.lon <= 97.5): raise HTTPException(422, "map point is outside India")
        if b.online and not (b.course_url or b.website): raise HTTPException(422, "an online course needs its official link")
        if b.category_id and not c.execute(select(cats.c.id).where(cats.c.id == b.category_id, cats.c.biz == biz)).first():
            raise HTTPException(422, "category is not in this business")
        n = norm(b.name)
        dup = c.execute(select(places.c.id).where(places.c.biz == biz, places.c.norm == n, places.c.city == b.city.strip(), places.c.id != (pid or 0))).first()
        if not dup and b.course_url:
            dup = c.execute(select(places.c.id).where(places.c.biz == biz, places.c.course_url == b.course_url, places.c.id != (pid or 0))).first()
        if dup: raise HTTPException(409, f"already listed as #{dup[0]}")
        return n

    def _vals(b, n):
        v = {k: getattr(b, k) for k in EDIT}
        v.update(name=b.name.strip()[:160], norm=n, city=b.city.strip()[:80], courses=[x.strip()[:120] for x in b.courses if x.strip()][:50], updated_at=datetime.utcnow())
        return v

    @r.post("/admin/{biz}/learn/places")
    def a_place_add(biz: str, b: PlaceIn, u=Depends(need("post.write"))):
        if biz not in feature.BIZ: raise HTTPException(404, "unknown business")
        with eng.begin() as c:
            n = _validate(c, biz, b)
            pid = c.execute(places.insert().values(biz=biz, status="draft", verified="unverified", **_vals(b, n))).inserted_primary_key[0]
            snap(c, pid, u["id"], "create")
        return {"id": pid}

    @r.post("/admin/{biz}/learn/places/{pid}")
    def a_place_edit(biz: str, pid: int, b: PlaceIn, u=Depends(need("post.write"))):
        with eng.begin() as c:
            old = _place(c, biz, pid, published=False)
            n = _validate(c, biz, b, pid)
            v = _vals(b, n)
            if (b.website, b.course_url) != (old["website"], old["course_url"]):
                v.update(link_ok=None, link_checked_at=None)
            c.execute(update(places).where(places.c.id == pid).values(**v))
            snap(c, pid, u["id"], "edit")
        return {"id": pid}

    @r.get("/admin/{biz}/learn/places")
    def a_places(biz: str, q: str = "", status: str = "", verified: str = "", u=Depends(need("read"))):
        if biz not in feature.BIZ: raise HTTPException(404, "unknown business")
        with eng.connect() as c:
            w = [places.c.biz == biz]
            if status: w.append(places.c.status == status)
            if verified: w.append(places.c.verified == verified)
            if q.strip(): w.append(places.c.norm.like(f"%{norm(q)}%"))
            return [{k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(x).items()} for x in
                    c.execute(select(places).where(*w).order_by(places.c.featured.desc(), places.c.rank.desc(), places.c.name)).mappings()]

    class VerifyIn(BaseModel):
        verified: str; evidence: str = ""

    @r.post("/admin/{biz}/learn/places/{pid}/verify")
    def a_verify(biz: str, pid: int, b: VerifyIn, u=Depends(need("post.approve"))):
        if b.verified not in ("verified", "rejected", "unverified"): raise HTTPException(422, "verified, rejected or unverified")
        if b.verified == "verified" and len(b.evidence.strip()) < 8: raise HTTPException(422, "say how it was checked (evidence)")
        with eng.begin() as c:
            _place(c, biz, pid, published=False)
            c.execute(update(places).where(places.c.id == pid).values(verified=b.verified, evidence=b.evidence.strip()[:500],
                      verified_at=datetime.utcnow() if b.verified == "verified" else None, updated_at=datetime.utcnow()))
            snap(c, pid, u["id"], "verify:" + b.verified)
        return {"id": pid, "verified": b.verified}

    class StateIn(BaseModel):
        status: str | None = None; featured: bool | None = None

    @r.post("/admin/{biz}/learn/places/{pid}/state")
    def a_state(biz: str, pid: int, b: StateIn, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            p = _place(c, biz, pid, published=False)
            v = {"updated_at": datetime.utcnow()}
            if b.status:
                if b.status not in ("draft", "published", "removed"): raise HTTPException(422, "draft, published or removed")
                if b.status == "published" and p["verified"] == "rejected": raise HTTPException(409, "a rejected listing cannot be published")
                v["status"] = b.status
            if b.featured is not None:
                if b.featured and p["verified"] != "verified": raise HTTPException(409, "only verified places can be featured")
                v["featured"] = b.featured
            c.execute(update(places).where(places.c.id == pid).values(**v))
            snap(c, pid, u["id"], "state:" + ",".join(f"{k}={v[k]}" for k in v if k != "updated_at"))
        return {"id": pid, **{k: v[k] for k in v if k != "updated_at"}}

    @r.get("/admin/{biz}/learn/places/{pid}/history")
    def a_hist(biz: str, pid: int, u=Depends(need("read"))):
        with eng.connect() as c:
            _place(c, biz, pid, published=False)
            return [{"id": h["id"], "at": str(h["at"]), "by": h["by"], "action": h["action"], "name": h["snapshot"].get("name")}
                    for h in c.execute(select(history).where(history.c.place_id == pid).order_by(history.c.id.desc())).mappings()]

    @r.post("/admin/{biz}/learn/places/{pid}/restore/{hid}")
    def a_restore(biz: str, pid: int, hid: int, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            _place(c, biz, pid, published=False)
            h = c.execute(select(history).where(history.c.id == hid, history.c.place_id == pid)).mappings().first()
            if not h: raise HTTPException(404, "no such version")
            s = h["snapshot"]
            c.execute(update(places).where(places.c.id == pid).values(**{k: s.get(k) for k in EDIT + ("name", "norm", "status")}, updated_at=datetime.utcnow()))
            snap(c, pid, u["id"], f"restore:{hid}")
        return {"id": pid, "restored": hid}

    @r.post("/admin/{biz}/learn/check-links")
    def a_links(biz: str, request: Request, u=Depends(need("post.write"))):
        chk = getattr(request.app.state, "link_checker", check_link)
        with eng.begin() as c:
            ps = c.execute(select(places).where(places.c.biz == biz, places.c.status != "removed")).mappings().all()
            bad = []
            for p in ps[:200]:
                urls = [x for x in (p["course_url"], p["website"]) if x]
                ok = all(chk(x) for x in urls) if urls else None
                c.execute(update(places).where(places.c.id == p["id"]).values(link_ok=ok, link_checked_at=datetime.utcnow()))
                if ok is False: bad.append(p["id"])
        return {"checked": len(ps[:200]), "broken": bad}

    @r.get("/admin/{biz}/learn/reports")
    def a_reports(biz: str, status: str = "open", u=Depends(need("read"))):
        with eng.connect() as c:
            return [dict(x) | {"at": str(x["at"])} for x in c.execute(select(reports).where(reports.c.biz == biz, reports.c.status == status)
                                                                     .order_by(reports.c.id.desc())).mappings()]

    @r.post("/admin/{biz}/learn/reports/{rid}/resolve")
    def a_resolve(biz: str, rid: int, u=Depends(need("post.write"))):
        with eng.begin() as c:
            if not c.execute(update(reports).where(reports.c.id == rid, reports.c.biz == biz).values(status="resolved", resolved_by=u["id"])).rowcount:
                raise HTTPException(404, "no such report")
        return {"id": rid, "status": "resolved"}

    @r.get("/admin/{biz}/learn/stats")
    def a_stats(biz: str, u=Depends(need("read"))):
        with eng.connect() as c:
            cnt = lambda *w: c.execute(select(func.count()).select_from(places).where(places.c.biz == biz, *w)).scalar()
            return {"published": cnt(places.c.status == "published"), "drafts": cnt(places.c.status == "draft"),
                    "verified": cnt(places.c.verified == "verified"), "broken_links": cnt(places.c.link_ok == False),  # noqa: E712
                    "open_reports": c.execute(select(func.count()).select_from(reports).where(reports.c.biz == biz, reports.c.status == "open")).scalar(),
                    "saves": c.execute(select(func.count()).select_from(marks).where(marks.c.biz == biz, marks.c.kind == "save")).scalar()}

    return r

"""RAJI task engine: one instruction -> plan -> steps run by server-side workers (cron), with limits,
pause/resume/cancel, audit, and verified results. Free only: rules first, local tools, no paid APIs."""
import hashlib, html.parser, json, re, time, urllib.parse, urllib.request
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Text, DateTime, Boolean, JSON, ForeignKey, select, update, func
from . import db

tasks = Table("agent_tasks", db.metadata,
    Column("id", Integer, primary_key=True),
    Column("instruction", Text, nullable=False),
    Column("brand_id", String(20)),
    Column("kind", String(30), nullable=False),
    Column("days", Integer, nullable=False, default=1),
    Column("mode", String(20), nullable=False, default="approval"),   # manual|approval|scheduled|autonomous
    Column("status", String(20), nullable=False, default="queued"),   # queued|running|paused|done|failed|cancelled
    Column("created_by", Integer),
    Column("created_at", DateTime, server_default=func.now()),
    Column("result", JSON, nullable=False, default=dict))

steps = Table("agent_steps", db.metadata,
    Column("id", Integer, primary_key=True),
    Column("task_id", Integer, ForeignKey("agent_tasks.id"), nullable=False, index=True),
    Column("seq", Integer, nullable=False),
    Column("agent", String(40), nullable=False),
    Column("tool", String(40), nullable=False),
    Column("args", JSON, nullable=False, default=dict),
    Column("status", String(20), nullable=False, default="pending"),  # pending|running|done|failed|skipped
    Column("attempts", Integer, nullable=False, default=0),
    Column("output", JSON),
    Column("error", Text))

agents = Table("agent_registry", db.metadata,
    Column("id", String(40), primary_key=True),
    Column("group", String(40), nullable=False),
    Column("role", String(200), nullable=False),
    Column("tools", JSON, nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("max_parallel", Integer, nullable=False, default=1))

AGENTS = [
    ("planner", "Personal management", "Understands the instruction and makes the plan", ["plan"]),
    ("researcher", "Competitor intelligence", "Public website and app checks of competitors", ["site_audit", "competitor"]),
    ("auditor", "Engineering and quality", "Website / app-link audit with a fix list", ["site_audit"]),
    ("writer", "Content production", "Captions, hooks, tags per platform (local model or templates)", ["content"]),
    ("publisher", "Social media", "Queues approved posts; never publishes without approval rules", ["content"]),
    ("analyst", "Growth and advertising", "Reports from real numbers only", ["report"]),
]
MAX_STEPS_PER_RUN = 20
MAX_ATTEMPTS = 3
STEP_TIMEOUT_S = 120

BRANDS = {"dendo": ["dendo"], "nxa": ["nxa", "nexa", "nexaride", "nxaride"], "lv": ["loopvib", "vibeloop", "loop vib"]}
COMPETITORS = {
    "rapido": "https://www.rapido.bike", "uber": "https://www.uber.com/in/en/", "ola": "https://www.olacabs.com",
    "red taxi": "https://www.redtaxi.co.in", "redtaxi": "https://www.redtaxi.co.in",
    "zomato": "https://www.zomato.com", "swiggy": "https://www.swiggy.com",
}


# ---------------- planning ----------------
def parse(instruction):
    t = instruction.lower()
    brand = next((b for b, ws in BRANDS.items() if any(w in t for w in ws)), None)
    days = 30 if re.search(r"\bmonth|30 ?days?", t) else 7 if re.search(r"\bweek|7 ?days?", t) else 1
    urls = re.findall(r"https?://[^\s,]+", instruction)
    comps = sorted({k.replace(" ", "") for k in COMPETITORS if k in t})
    if urls and not comps:
        kind = "site_audit"
    elif comps:
        kind = "competitor"
    elif re.search(r"report|summary", t):
        kind = "report"
    else:
        kind = "content"
    return {"brand": brand, "days": days, "kind": kind, "urls": urls, "competitors": comps}


def plan(p):
    s = []
    if p["kind"] == "site_audit":
        s += [("auditor", "site_audit", {"url": u}) for u in p["urls"][:5]]
    if p["kind"] == "competitor":
        for c in p["competitors"]:
            url = COMPETITORS.get(c) or COMPETITORS.get(c.replace("redtaxi", "red taxi"))
            s.append(("researcher", "competitor", {"name": c, "url": url}))
        if p["brand"]:
            s.append(("writer", "content", {"brand": p["brand"], "days": 1, "angle": "better than " + ", ".join(p["competitors"])}))
    if p["kind"] == "content":
        if p["days"] > 1:   # hand week/month to the existing one-tap campaign runner (no duplicate planner)
            s.append(("publisher", "campaign", {"brand": p["brand"] or "lv", "days": p["days"]}))
        else:
            s.append(("writer", "content", {"brand": p["brand"] or "lv", "day": 0, "days": 1}))
    s.append(("analyst", "report", {"brand": p["brand"]}))
    return s


# ---------------- tools ----------------
class _Page(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.title, self.meta, self.h1, self.imgs, self.imgs_noalt, self.links, self._t = "", {}, 0, 0, 0, [], False

    def handle_starttag(self, tag, a):
        a = dict(a)
        if tag == "title": self._t = True
        if tag == "meta" and a.get("name"): self.meta[a["name"].lower()] = a.get("content", "")
        if tag == "meta" and a.get("property"): self.meta[a["property"].lower()] = a.get("content", "")
        if tag == "h1": self.h1 += 1
        if tag == "img":
            self.imgs += 1
            if not a.get("alt"): self.imgs_noalt += 1
        if tag == "a" and a.get("href"): self.links.append(a["href"])

    def handle_endtag(self, tag):
        if tag == "title": self._t = False

    def handle_data(self, d):
        if self._t: self.title += d


def _get(url, method="GET", timeout=15):
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http(s) links")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "LoopVibAutopilotAudit/1.0"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(3_000_000) if method == "GET" else b""
        return r.status, r.geturl(), dict(r.headers), body, round(time.time() - t0, 2)


def site_audit(url, fetch=_get):
    issues = []
    status, final, headers, body, secs = fetch(url)
    p = _Page()
    p.feed(body.decode("utf-8", "replace"))
    if not final.startswith("https://"): issues.append(("high", "Page is not on HTTPS"))
    if secs > 3: issues.append(("medium", f"First response took {secs}s (aim under 1s)"))
    if len(body) > 2_000_000: issues.append(("medium", f"Page is {len(body)//1024} KB; compress images/scripts"))
    if not p.title.strip(): issues.append(("high", "Missing <title>"))
    elif len(p.title) > 65: issues.append(("low", "Title longer than 65 characters"))
    if not p.meta.get("description"): issues.append(("high", "Missing meta description (search snippet)"))
    if "viewport" not in p.meta: issues.append(("high", "No mobile viewport tag"))
    if not p.meta.get("og:image"): issues.append(("medium", "No og:image: links shared on WhatsApp/Instagram show no picture"))
    if p.h1 != 1: issues.append(("low", f"{p.h1} <h1> headings (use exactly one)"))
    if p.imgs_noalt: issues.append(("medium", f"{p.imgs_noalt} of {p.imgs} images have no alt text"))
    if "strict-transport-security" not in {k.lower() for k in headers}: issues.append(("low", "No HSTS header"))
    host = urllib.parse.urlparse(final).netloc
    broken, checked = [], 0
    for href in dict.fromkeys(p.links):
        u = urllib.parse.urljoin(final, href)
        if urllib.parse.urlparse(u).netloc != host or checked >= 15:
            continue
        checked += 1
        try:
            st = fetch(u, "HEAD")[0]
            if st >= 400: broken.append(u)
        except Exception:
            broken.append(u)
    if broken: issues.append(("high", f"{len(broken)} broken internal links"))
    order = {"high": 0, "medium": 1, "low": 2}
    issues.sort(key=lambda x: order[x[0]])
    return {"url": url, "final_url": final, "status": status, "seconds": secs, "kb": len(body) // 1024,
            "title": p.title.strip()[:120], "links_checked": checked, "broken": broken[:15],
            "issues": [{"severity": a, "text": b} for a, b in issues], "checked_at": datetime.utcnow().isoformat(),
            "source": "public page fetch"}


def competitor(name, url, fetch=_get):
    out = {"name": name, "source": "public website only; no private data", "facts": [], "analysis": []}
    if url:
        try:
            a = site_audit(url, fetch)
            out["facts"] += [f"Website title: {a['title']}", f"Response {a['seconds']}s, {a['kb']} KB"]
            out["website_issues"] = a["issues"][:6]
        except Exception as e:
            out["facts"].append(f"Website could not be read: {str(e)[:80]}")
    out["analysis"] = ["Compare their offer line and price claims with ours before posting",
                       "Make original content on our real strengths; never copy theirs",
                       "Social post notes need the official account connection (public numbers only)"]
    return out


def content(eng, brand, day=0, days=1, angle="", writer=None):
    from server import assets
    w = writer or assets.write
    got = w(brand, topic=angle or "", city="", lang="Tamil + English", goal="Get app installs", offer="")
    posts = got.get("posts", {})
    with eng.begin() as c:
        pid = c.execute(db.posts.insert().values(brand_id=brand, title=(angle or f"Day {day+1} plan")[:200],
                        status="awaiting_approval")).inserted_primary_key[0]
        known = {r[0] for r in c.execute(select(db.platforms.c.id))}
        n = 0
        for plat, text in posts.items():
            pidn = plat.lower().replace(" ", "").replace("youtubeshorts", "youtube").replace("googlebusiness", "gbp")
            if pidn in known:
                c.execute(db.post_versions.insert().values(post_id=pid, platform_id=pidn, caption=str(text)[:5000]))
                n += 1
        c.execute(db.approvals.insert().values(kind="post", ref_id=pid, status="pending"))
    return {"post_id": pid, "versions": n, "source": got.get("source", "model"), "status": "awaiting_approval"}


def campaign(eng, brand, days):
    from datetime import date
    with eng.begin() as c:
        cid = c.execute(db.campaigns_auto.insert().values(brand_id=brand, goal="Get app installs",
              start=date.today() + timedelta(days=1), days=days, posts_per_day=1,
              platforms=["instagram", "facebook", "youtube", "telegram"], cities=[], langs=["Tamil + English"],
              status="running", approval_mode="each", made=0)).inserted_primary_key[0]
    return {"campaign_auto_id": cid, "days": days, "approval": "each post waits for approval"}


def report(eng, brand=None):
    with eng.connect() as c:
        def cnt(t, *w):
            return c.execute(select(func.count()).select_from(t).where(*w)).scalar()
        bp = [db.posts.c.brand_id == brand] if brand else []
        posts = {s: cnt(db.posts, db.posts.c.status == s, *bp) for s in
                 ("awaiting_approval", "approved", "scheduled", "rejected")}
        jobs = {s: cnt(db.publishing_jobs, db.publishing_jobs.c.status == s) for s in
                ("scheduled", "published", "failed", "paused")}
    return {"brand": brand, "posts": posts, "jobs": jobs, "note": "Counts from this system's database; reach comes from platform insights once accounts are connected"}


# ---------------- runner (cron) ----------------
def run(eng, tools=None):
    tools = tools or {}
    ran = 0
    with eng.connect() as c:
        if c.execute(select(db.settings.c.value).where(db.settings.c.key == "emergency_stop")).scalar():
            return 0
        off = {r[0] for r in c.execute(select(agents.c.id).where(agents.c.enabled == False))}  # noqa: E712
        live = [r[0] for r in c.execute(select(tasks.c.id).where(tasks.c.status.in_(["queued", "running"])))]
    for tid in live:
        while ran < MAX_STEPS_PER_RUN:
            with eng.begin() as c:
                st = c.execute(select(steps).where(steps.c.task_id == tid, steps.c.status == "pending")
                               .order_by(steps.c.seq)).mappings().first()
                if not st:
                    left = c.execute(select(func.count()).select_from(steps).where(steps.c.task_id == tid,
                                     steps.c.status == "failed")).scalar()
                    outs = [dict(r) for r in c.execute(select(steps.c.seq, steps.c.tool, steps.c.status, steps.c.output)
                            .where(steps.c.task_id == tid).order_by(steps.c.seq)).mappings()]
                    c.execute(update(tasks).where(tasks.c.id == tid).values(
                        status="failed" if left else "done", result={"steps": outs}))
                    c.execute(db.audit_log.insert().values(action="agent.task." + ("failed" if left else "done"),
                              target=str(tid), detail={}, ok=not left))
                    break
                if c.execute(select(tasks.c.status).where(tasks.c.id == tid)).scalar() not in ("queued", "running"):
                    break
                if st["agent"] in off:
                    c.execute(update(steps).where(steps.c.id == st["id"]).values(status="skipped", error="agent disabled"))
                    continue
                if not c.execute(update(steps).where(steps.c.id == st["id"], steps.c.status == "pending")
                                 .values(status="running", attempts=st["attempts"] + 1)).rowcount:
                    continue
                c.execute(update(tasks).where(tasks.c.id == tid).values(status="running"))
            ran += 1
            a = st["args"] or {}
            try:
                fn = tools.get(st["tool"])
                if fn:
                    out = fn(eng, **a)
                elif st["tool"] == "site_audit":
                    out = site_audit(a["url"])
                elif st["tool"] == "competitor":
                    out = competitor(a["name"], a.get("url"))
                elif st["tool"] == "content":
                    out = content(eng, a["brand"], a.get("day", 0), a.get("days", 1), a.get("angle", ""))
                elif st["tool"] == "campaign":
                    out = campaign(eng, a["brand"], a["days"])
                elif st["tool"] == "report":
                    out = report(eng, a.get("brand"))
                else:
                    raise ValueError("unknown tool")
                vals = dict(status="done", output=out, error=None)
            except Exception as e:
                again = st["attempts"] + 1 < MAX_ATTEMPTS
                vals = dict(status="pending" if again else "failed", error=str(e)[:500])
            with eng.begin() as c:
                c.execute(update(steps).where(steps.c.id == st["id"]).values(**vals))
                c.execute(db.audit_log.insert().values(action=f"agent.step.{vals['status']}", target=f"{tid}:{st['seq']}",
                          detail={"tool": st["tool"], "error": vals.get("error")}, ok=vals["status"] != "failed"))
            if vals["status"] == "pending":
                break  # retry next run, not in a tight loop
    return ran


def seed_agents(eng):
    with eng.begin() as c:
        have = {r[0] for r in c.execute(select(agents.c.id))}
        for i, g, r, t in AGENTS:
            if i not in have:
                c.execute(agents.insert().values(id=i, group=g, role=r, tools=t, enabled=True, max_parallel=1))


# ---------------- API ----------------
def router(eng):
    r = APIRouter(prefix="/agent")
    seed_agents(eng)

    def user(authorization: str = Header(default="")):
        tok = authorization.removeprefix("Bearer ").strip()
        th = hashlib.sha256(tok.encode()).hexdigest()
        with eng.connect() as c:
            u = c.execute(select(db.users).join(db.sessions, db.sessions.c.user_id == db.users.c.id)
                          .where(db.sessions.c.token_hash == th, db.sessions.c.expires_at > datetime.utcnow())).mappings().first()
        if not tok or not u or not u["active"]:
            raise HTTPException(401, "sign in")
        return dict(u)

    def boss(u=Depends(user)):
        if u["role"] not in ("Super Admin", "Admin", "Manager"):
            raise HTTPException(403, f"{u['role']} cannot run the agent")
        return u

    class Ask(BaseModel):
        instruction: str
        mode: str = "approval"

    @r.post("/tasks")
    def ask(b: Ask, u=Depends(boss)):
        if b.mode not in ("manual", "approval", "scheduled", "autonomous"):
            raise HTTPException(400, "bad mode")
        p = parse(b.instruction[:2000])
        with eng.begin() as c:
            tid = c.execute(tasks.insert().values(instruction=b.instruction[:2000], brand_id=p["brand"], kind=p["kind"],
                            days=p["days"], mode=b.mode, status="queued", created_by=u["id"], result={})).inserted_primary_key[0]
            for i, (ag, tool, args) in enumerate(plan(p)):
                c.execute(steps.insert().values(task_id=tid, seq=i, agent=ag, tool=tool, args=args, status="pending"))
            c.execute(db.audit_log.insert().values(user_id=u["id"], action="agent.task.create", target=str(tid),
                      detail={"kind": p["kind"], "days": p["days"]}, ok=True))
        return {"id": tid, "plan": p, "steps": len(plan(p))}

    @r.get("/tasks")
    def list_tasks(u=Depends(user)):
        with eng.connect() as c:
            return [dict(x) | {"created_at": str(x["created_at"])} for x in
                    c.execute(select(tasks).order_by(tasks.c.id.desc()).limit(100)).mappings()]

    @r.get("/tasks/{tid}")
    def get_task(tid: int, u=Depends(user)):
        with eng.connect() as c:
            t = c.execute(select(tasks).where(tasks.c.id == tid)).mappings().first()
            if not t:
                raise HTTPException(404, "no task")
            s = [dict(x) for x in c.execute(select(steps).where(steps.c.task_id == tid).order_by(steps.c.seq)).mappings()]
        return dict(t) | {"created_at": str(t["created_at"]), "steps": s}

    def _set(tid, frm, to, u):
        with eng.begin() as c:
            n = c.execute(update(tasks).where(tasks.c.id == tid, tasks.c.status.in_(frm)).values(status=to)).rowcount
            if not n:
                raise HTTPException(409, "not possible in this state")
            c.execute(db.audit_log.insert().values(user_id=u["id"], action="agent.task." + to, target=str(tid), detail={}, ok=True))
        return {"id": tid, "status": to}

    @r.post("/tasks/{tid}/pause")
    def pause(tid: int, u=Depends(boss)): return _set(tid, ["queued", "running"], "paused", u)

    @r.post("/tasks/{tid}/resume")
    def resume(tid: int, u=Depends(boss)): return _set(tid, ["paused"], "queued", u)

    @r.post("/tasks/{tid}/cancel")
    def cancel(tid: int, u=Depends(boss)): return _set(tid, ["queued", "running", "paused"], "cancelled", u)

    @r.get("/agents")
    def list_agents(u=Depends(user)):
        with eng.connect() as c:
            return [dict(x) for x in c.execute(select(agents)).mappings()]

    class Toggle(BaseModel):
        on: bool

    @r.post("/agents/{aid}")
    def toggle(aid: str, b: Toggle, u=Depends(boss)):
        with eng.begin() as c:
            if not c.execute(update(agents).where(agents.c.id == aid).values(enabled=b.on)).rowcount:
                raise HTTPException(404, "no agent")
            c.execute(db.audit_log.insert().values(user_id=u["id"], action="agent.toggle", target=aid, detail={"on": b.on}, ok=True))
        return {"id": aid, "enabled": b.on}

    return r


if __name__ == "__main__":
    e = db.make_engine()
    seed_agents(e)
    print(json.dumps({"ran": run(e)}))

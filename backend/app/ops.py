"""24/7 health alerts and RAJI memory.

Alerts open once per key and close by themselves when the problem goes away.
Memory holds facts RAJI may reuse per brand (audience, offers, words to avoid),
each with where it came from. Nothing here posts, spends or messages anyone.
"""
import hashlib, json, os, shutil, urllib.request
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Text, DateTime, Boolean, UniqueConstraint, select, update, func
from . import db

alerts = Table("ops_alerts", db.metadata,
    Column("id", Integer, primary_key=True),
    Column("key", String(120), nullable=False),
    Column("severity", String(10), nullable=False),          # info | warn | bad
    Column("message", Text, nullable=False),
    Column("opened_at", DateTime, nullable=False),
    Column("closed_at", DateTime),
    Column("open", Boolean, nullable=False, default=True))

memory = Table("raji_memory", db.metadata,
    Column("id", Integer, primary_key=True),
    Column("brand_id", String(20), nullable=False),
    Column("key", String(80), nullable=False),
    Column("value", Text, nullable=False),
    Column("source", String(300), nullable=False),
    Column("updated_at", DateTime, nullable=False),
    UniqueConstraint("brand_id", "key"))


def _ollama_ok(url=None):
    try:
        with urllib.request.urlopen((url or os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")) + "/api/tags", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def findings(eng, now=None, ollama=_ollama_ok, disk_path="/"):
    """What is wrong right now: {key: (severity, message)}."""
    now = now or datetime.utcnow()
    out = {}
    J = db.publishing_jobs
    with eng.connect() as c:
        failed = c.execute(select(func.count()).select_from(J).where(J.c.status == "failed", J.c.run_at >= now - timedelta(hours=24))).scalar()
        stuck = c.execute(select(func.count()).select_from(J).where(J.c.status == "scheduled", J.c.run_at < now - timedelta(minutes=30))).scalar()
        bad_acc = c.execute(select(db.connected_accounts.c.handle, db.connected_accounts.c.platform_id, db.connected_accounts.c.status)
                            .where(db.connected_accounts.c.status.in_(["error", "expired", "revoked"]))).all()
        stop = c.execute(select(db.settings.c.value).where(db.settings.c.key == "emergency_stop")).scalar()
    if failed:
        out["jobs.failed"] = ("bad", f"{failed} post(s) failed in the last 24 hours. Open the Publishing queue.")
    if stuck:
        out["jobs.stuck"] = ("warn", f"{stuck} post(s) are more than 30 minutes late. Check the worker and the accounts.")
    for h, p, s in bad_acc:
        out[f"account.{p}.{h}"] = ("bad", f"{p} account {h} is {s}. Connect it again.")
    if stop:
        out["emergency_stop"] = ("warn", "Emergency stop is on: nothing will post.")
    if not ollama():
        out["ai.down"] = ("warn", "The local writer (RAJI model) is not answering; templates are used instead.")
    from .boost import findings as boost_findings   # ad cap 80%/100% and platform-rejected ads
    out.update(boost_findings(eng))
    try:
        du = shutil.disk_usage(disk_path)
        if du.free / du.total < 0.10:
            out["disk.low"] = ("bad", f"Server disk is {100 - int(du.free * 100 / du.total)}% full.")
    except Exception:
        pass
    return out


def check(eng, **kw):
    """Open new alerts, close fixed ones. Returns (opened, closed)."""
    now = datetime.utcnow()
    f = findings(eng, now=now, **kw)
    opened = closed = 0
    with eng.begin() as c:
        cur = {r["key"]: r for r in c.execute(select(alerts).where(alerts.c.open == True)).mappings()}
        for k, (sev, msg) in f.items():
            if k in cur:
                if cur[k]["message"] != msg or cur[k]["severity"] != sev:
                    c.execute(update(alerts).where(alerts.c.id == cur[k]["id"]).values(message=msg, severity=sev))
            else:
                c.execute(alerts.insert().values(key=k, severity=sev, message=msg, opened_at=now, open=True)); opened += 1
        for k, r in cur.items():
            if k not in f:
                c.execute(update(alerts).where(alerts.c.id == r["id"]).values(open=False, closed_at=now)); closed += 1
    return opened, closed


def router(eng):
    r = APIRouter(prefix="/ops")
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

    def editor(u=Depends(user)):
        if u["role"] not in ("Super Admin", "Admin", "Manager", "Marketing"):
            raise HTTPException(403, f"{u['role']} cannot change RAJI memory")
        return u

    @r.get("/alerts")
    def list_alerts(all: bool = False, u=Depends(user)):
        q = select(alerts).order_by(alerts.c.opened_at.desc()).limit(200)
        if not all:
            q = q.where(alerts.c.open == True)
        with eng.connect() as c:
            return [dict(x) for x in c.execute(q).mappings()]

    @r.post("/alerts/check")
    def run_check(u=Depends(user)):
        o, cl = check(eng)
        return {"opened": o, "closed": cl}

    class Mem(BaseModel):
        brand: str
        key: str
        value: str
        source: str

    @r.get("/memory")
    def list_memory(brand: str = "", u=Depends(user)):
        q = select(memory).order_by(memory.c.brand_id, memory.c.key)
        if brand:
            q = q.where(memory.c.brand_id == brand)
        with eng.connect() as c:
            return [dict(x) for x in c.execute(q).mappings()]

    @r.post("/memory")
    def put_memory(b: Mem, u=Depends(editor)):
        if not (b.key.strip() and b.value.strip() and b.source.strip()):
            raise HTTPException(400, "key, value and source are all needed")
        with eng.begin() as c:
            if not c.execute(select(db.brands.c.id).where(db.brands.c.id == b.brand)).first():
                raise HTTPException(400, "unknown brand")
            now = datetime.utcnow()
            ex = c.execute(select(memory.c.id).where(memory.c.brand_id == b.brand, memory.c.key == b.key.strip())).scalar()
            if ex:
                c.execute(update(memory).where(memory.c.id == ex).values(value=b.value.strip(), source=b.source.strip(), updated_at=now))
            else:
                c.execute(memory.insert().values(brand_id=b.brand, key=b.key.strip(), value=b.value.strip(), source=b.source.strip(), updated_at=now))
            db_audit(c, u["id"], "memory.put", f"{b.brand}:{b.key.strip()}")
        return {"ok": True}

    @r.delete("/memory/{mid}")
    def del_memory(mid: int, u=Depends(editor)):
        with eng.begin() as c:
            n = c.execute(memory.delete().where(memory.c.id == mid)).rowcount
            db_audit(c, u["id"], "memory.delete", str(mid))
        if not n:
            raise HTTPException(404, "not found")
        return {"ok": True}

    return r


def db_audit(c, uid, action, target=""):
    c.execute(db.audit_log.insert().values(user_id=uid, action=action, target=target, detail={}, ok=True))


if __name__ == "__main__":
    print(check(db.make_engine(os.environ["AUTOPILOT_DB_URL"])))

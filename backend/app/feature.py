"""One switch board for the Dendo and NexaRide modules (Learn Route, Chat), checked on the server.

A switch is (biz, scope, key, on). Scopes, from wide to narrow:
  global   key "all"                       -> everything in every business
  biz      key "<biz>"                      -> one business
  module   key "learn" | "chat"             -> one module in one business       (missing = OFF: new modules ship off)
  section  key "<module>.<section>"         -> e.g. chat.attachments, learn.routes, chat.order
  category key "learn.cat.<id>"             -> one Learn Route category
  zone     key "<module>.zone.<name>"       -> a city or service zone
  role     key "<module>.role.<role>"       -> customer | driver | vendor | staff
  plan     key "<module>.plan.<plan>"       -> a subscription plan
  account  key "<module>.acct.<member>"     -> one person
Everything except module is ON unless a row says off. allowed() is called by every route; the page only reflects it.
"""
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import Table, Column, Integer, String, Boolean, DateTime, UniqueConstraint, select, update
from . import db

BIZ = ("dendo", "nxa")
SCOPES = ("global", "biz", "module", "section", "category", "zone", "role", "plan", "account")

switches = Table("feature_switches", db.metadata,
    Column("id", Integer, primary_key=True),
    Column("biz", String(20), nullable=False),        # "*" for global
    Column("scope", String(20), nullable=False),
    Column("key", String(120), nullable=False),
    Column("on", Boolean, nullable=False),
    Column("updated_by", Integer),
    Column("updated_at", DateTime),
    UniqueConstraint("biz", "scope", "key"))


def _rows(c, biz):
    return {(r.biz, r.scope, r.key): r.on for r in c.execute(select(switches).where(switches.c.biz.in_([biz, "*"])))}


def allowed(c, biz, module, section=None, category=None, zone=None, role=None, plan=None, account=None):
    """Returns None when allowed, else the reason (a short sentence)."""
    if biz not in BIZ:
        return "unknown business"
    s = _rows(c, biz)
    if s.get(("*", "global", "all")) is False: return "switched off for everyone"
    if s.get((biz, "biz", biz)) is False: return "switched off for this business"
    if not s.get((biz, "module", module), False): return f"{module} is off for this business"
    checks = [("section", f"{module}.{section}" if section else None, "this part is off"),
              ("category", f"learn.cat.{category}" if category else None, "this category is off"),
              ("zone", f"{module}.zone.{zone.strip().lower()}" if zone else None, "not available in this area"),
              ("role", f"{module}.role.{role}" if role else None, "not available for this account type"),
              ("plan", f"{module}.plan.{plan}" if plan else None, "not included in this plan"),
              ("account", f"{module}.acct.{account}" if account else None, "switched off for this account")]
    for scope, key, why in checks:
        if key and s.get((biz, scope, key)) is False:
            return why
    return None


def require(c, biz, module, **kw):
    why = allowed(c, biz, module, **kw)
    if why:
        raise HTTPException(403, why)


def set_switch(c, biz, scope, key, on, uid):
    if scope not in SCOPES: raise HTTPException(422, "unknown scope")
    if scope == "global": biz, key = "*", "all"
    elif biz not in BIZ: raise HTTPException(422, "unknown business")
    if not key or len(key) > 120: raise HTTPException(422, "key needed")
    vals = dict(on=bool(on), updated_by=uid, updated_at=datetime.utcnow())
    if not c.execute(update(switches).where(switches.c.biz == biz, switches.c.scope == scope, switches.c.key == key).values(**vals)).rowcount:
        c.execute(switches.insert().values(biz=biz, scope=scope, key=key, **vals))
    c.execute(db.audit_log.insert().values(user_id=uid, action="switch." + ("on" if on else "off"), target=f"{biz}:{scope}:{key}", detail={}, ok=True))


def list_switches(c, biz):
    return [dict(r._mapping) | {"updated_at": str(r.updated_at or "")} for r in
            c.execute(select(switches).where(switches.c.biz.in_([biz, "*"])).order_by(switches.c.scope, switches.c.key))]

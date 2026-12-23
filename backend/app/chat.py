"""Chat for Dendo and NexaRide: one module for support, order, ride and direct conversations. Free: polling, no paid push service.

Members (customer, driver, vendor) only see conversations they belong to. Order and ride conversations are opened by the
business's own server (signed with its key) with the right people; a member can open a support conversation.
Sending is safe to repeat: the app gives each message a client_id; the same id is never stored twice.
Phone numbers and e-mail addresses typed between customers and drivers or vendors are hidden (support can see them).
Staff (Support and above) work in inboxes: assign, escalate, resolve, templates, reports; every staff opening is logged.
Switches: module "chat"; sections: support, order, ride, direct, attachments.
"""
import json, os, re, time, uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Header, Request
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Text, Boolean, DateTime, JSON, UniqueConstraint, select, update, func, and_
from . import db, feature
from .member import member_dep, check_biz_signature

KINDS = ("support", "order", "ride", "direct")
STATUS = ("open", "assigned", "escalated", "resolved")
ATT_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".pdf": "application/pdf"}
ATT_MAX = 10 * 1024 * 1024

convs = Table("chat_conversations", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False, index=True),
    Column("kind", String(10), nullable=False), Column("ref", String(80), default=""), Column("subject", String(160), default=""),
    Column("status", String(12), nullable=False, default="open"), Column("assigned_to", Integer), Column("zone", String(60), default=""),
    Column("created_at", DateTime, nullable=False), Column("last_at", DateTime, nullable=False), Column("resolved_at", DateTime))

members = Table("chat_members", db.metadata,
    Column("id", Integer, primary_key=True), Column("conv_id", Integer, nullable=False, index=True),
    Column("member", String(80), nullable=False, index=True), Column("role", String(10), nullable=False),
    Column("last_read", Integer, nullable=False, default=0), Column("blocked", Boolean, nullable=False, default=False),
    UniqueConstraint("conv_id", "member"))

msgs = Table("chat_messages", db.metadata,
    Column("id", Integer, primary_key=True), Column("conv_id", Integer, nullable=False, index=True),
    Column("sender", String(80), nullable=False), Column("client_id", String(64), nullable=False),
    Column("body", Text, nullable=False, default=""), Column("attach", JSON), Column("reply_to", Integer),
    Column("deleted", Boolean, nullable=False, default=False), Column("at", DateTime, nullable=False),
    UniqueConstraint("conv_id", "sender", "client_id"))

chat_reports = Table("chat_reports", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False, index=True), Column("conv_id", Integer, nullable=False),
    Column("message_id", Integer), Column("by", String(80), nullable=False), Column("reason", String(500), nullable=False),
    Column("status", String(12), nullable=False, default="open"), Column("at", DateTime, nullable=False))

templates = Table("chat_templates", db.metadata,
    Column("id", Integer, primary_key=True), Column("biz", String(20), nullable=False), Column("title", String(80), nullable=False),
    Column("body", Text, nullable=False))

access = Table("chat_access_log", db.metadata,
    Column("id", Integer, primary_key=True), Column("staff_id", Integer, nullable=False), Column("conv_id", Integer, nullable=False),
    Column("action", String(30), nullable=False), Column("at", DateTime, nullable=False))

PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_rate = defaultdict(deque)
_typing = {}


def mask(text):
    return EMAIL.sub("[e-mail hidden]", PHONE.sub("[number hidden]", text))


def limited(key, n=20, per=60, now=None):
    now = now or time.time(); q = _rate[key]
    while q and q[0] < now - per: q.popleft()
    if len(q) >= n: return True
    q.append(now); return False


def _att_dir():
    from server import assets
    d = os.path.join(assets.media_dir(), "chat"); os.makedirs(d, exist_ok=True); return d


def router(eng, current_user, need):
    r = APIRouter()
    member = member_dep()
    db.metadata.create_all(eng)

    def conv_for(c, biz, cid, who):
        cv = c.execute(select(convs).where(convs.c.id == cid, convs.c.biz == biz)).mappings().first()
        mem = cv and c.execute(select(members).where(members.c.conv_id == cid, members.c.member == who)).mappings().first()
        if not cv or not mem:
            raise HTTPException(404, "no such conversation")   # same answer whether it exists or not
        return dict(cv), dict(mem)

    def msg_out(m, viewer_staff=False, hide=False):
        body = "" if m["deleted"] else (mask(m["body"]) if hide and not viewer_staff else m["body"])
        return {"id": m["id"], "sender": m["sender"], "client_id": m["client_id"], "body": body, "deleted": m["deleted"],
                "attach": None if m["deleted"] or not m["attach"] else {"name": m["attach"]["name"], "type": m["attach"]["type"], "bytes": m["attach"]["bytes"]},
                "reply_to": m["reply_to"], "at": str(m["at"])}

    def hides(c, cid):
        roles = {x.role for x in c.execute(select(members.c.role).where(members.c.conv_id == cid))}
        return "customer" in roles and bool(roles & {"driver", "vendor"})

    def unread(c, cid, who, last):
        return c.execute(select(func.count()).select_from(msgs).where(msgs.c.conv_id == cid, msgs.c.id > last, msgs.c.sender != who, msgs.c.deleted == False)).scalar()  # noqa: E712

    # ---------- business server (signed) ----------
    @r.post("/m/{biz}/token")
    async def token(biz: str, request: Request, x_signature: str = Header(default="")):
        from .member import mint, ROLES
        body = await request.body()
        check_biz_signature(biz, body, x_signature)
        b = json.loads(body or b"{}")
        if abs(time.time() - float(b.get("ts", 0))) > 300: raise HTTPException(401, "request too old")
        if b.get("role") not in ROLES or not re.fullmatch(r"[a-z]+:[\w-]{1,60}", str(b.get("member", ""))):
            raise HTTPException(422, "member like customer:123 and role customer, driver or vendor")
        return {"token": mint(biz, b["member"], b["role"], b.get("zone", ""), b.get("plan", "")), "expires_in": 12 * 3600}

    @r.post("/m/{biz}/chat/link")
    async def biz_open(biz: str, request: Request, x_signature: str = Header(default="")):
        """Business server opens (or reuses) the order/ride conversation for exactly these people."""
        body = await request.body()
        check_biz_signature(biz, body, x_signature)
        b = json.loads(body or b"{}")
        if b.get("kind") not in ("order", "ride") or not str(b.get("ref", "")).strip(): raise HTTPException(422, "kind order|ride and ref")
        if abs(time.time() - float(b.get("ts", 0))) > 300: raise HTTPException(401, "request too old")
        people = b.get("members") or []
        if not 2 <= len(people) <= 5: raise HTTPException(422, "2-5 members")
        with eng.begin() as c:
            feature.require(c, biz, "chat", section=b["kind"], zone=b.get("zone") or None)
            cv = c.execute(select(convs).where(convs.c.biz == biz, convs.c.kind == b["kind"], convs.c.ref == str(b["ref"]))).mappings().first()
            now = datetime.utcnow()
            cid = cv["id"] if cv else c.execute(convs.insert().values(biz=biz, kind=b["kind"], ref=str(b["ref"])[:80], subject=str(b.get("subject", ""))[:160],
                                                                     zone=str(b.get("zone", ""))[:60], created_at=now, last_at=now)).inserted_primary_key[0]
            for p in people:
                if p.get("role") not in ("customer", "driver", "vendor"): raise HTTPException(422, "bad role")
                if not c.execute(select(members.c.id).where(members.c.conv_id == cid, members.c.member == p["member"])).first():
                    c.execute(members.insert().values(conv_id=cid, member=str(p["member"])[:80], role=p["role"]))
        return {"conversation_id": cid}

    # ---------- members ----------
    @r.get("/m/{biz}/chat")
    def m_list(biz: str, m=Depends(member)):
        with eng.connect() as c:
            feature.require(c, biz, "chat", role=m["role"], zone=m["zone"], plan=m["plan"], account=m["member"])
            out = []
            for x in c.execute(select(convs, members.c.last_read).join(members, members.c.conv_id == convs.c.id)
                               .where(convs.c.biz == biz, members.c.member == m["member"]).order_by(convs.c.last_at.desc())).mappings():
                out.append({"id": x["id"], "kind": x["kind"], "ref": x["ref"], "subject": x["subject"], "status": x["status"],
                            "last_at": str(x["last_at"]), "unread": unread(c, x["id"], m["member"], x["last_read"])})
            return out

    class SupportIn(BaseModel):
        subject: str; text: str; client_id: str

    @r.post("/m/{biz}/chat/support")
    def m_support(biz: str, b: SupportIn, m=Depends(member)):
        with eng.begin() as c:
            feature.require(c, biz, "chat", section="support", role=m["role"], zone=m["zone"], plan=m["plan"], account=m["member"])
            if limited(f"open:{biz}:{m['member']}", 5, 3600): raise HTTPException(429, "too many new conversations; try later")
            now = datetime.utcnow()
            cid = c.execute(convs.insert().values(biz=biz, kind="support", subject=b.subject.strip()[:160] or "Help", zone=m["zone"], created_at=now, last_at=now)).inserted_primary_key[0]
            c.execute(members.insert().values(conv_id=cid, member=m["member"], role=m["role"]))
        return {"conversation_id": cid, "message": send(biz, cid, m, b.text, b.client_id)}

    def send(biz, cid, m, text, client_id, reply_to=None, attach=None, staff=None):
        who = f"staff:{staff['id']}" if staff else m["member"]
        text = (text or "").strip()
        if not text and not attach: raise HTTPException(422, "empty message")
        if len(text) > 4000: raise HTTPException(422, "message too long (4000 characters)")
        if not re.fullmatch(r"[\w-]{6,64}", client_id or ""): raise HTTPException(422, "client_id needed (6-64 letters, digits, - or _)")
        if limited(f"msg:{biz}:{who}", 30 if staff else 20, 60): raise HTTPException(429, "slow down: too many messages")
        with eng.begin() as c:
            if staff:
                cv = c.execute(select(convs).where(convs.c.id == cid, convs.c.biz == biz)).mappings().first()
                if not cv: raise HTTPException(404, "no such conversation")
                feature.require(c, biz, "chat", role="staff")
            else:
                cv, mem = conv_for(c, biz, cid, who)
                feature.require(c, biz, "chat", section=cv["kind"], role=m["role"], zone=m["zone"], plan=m["plan"], account=m["member"])
                if mem["blocked"]: raise HTTPException(403, "you cannot send in this conversation")
                if cv["kind"] == "direct" and c.execute(select(members.c.id).where(members.c.conv_id == cid, members.c.member != who, members.c.blocked == True)).first():  # noqa: E712
                    pass
            if cv["status"] == "resolved" and not staff and cv["kind"] == "support":
                c.execute(update(convs).where(convs.c.id == cid).values(status="open", resolved_at=None))
            old = c.execute(select(msgs).where(msgs.c.conv_id == cid, msgs.c.sender == who, msgs.c.client_id == client_id)).mappings().first()
            if old: return msg_out(old, bool(staff))   # a repeat after a lost reply: same message, stored once
            if reply_to and not c.execute(select(msgs.c.id).where(msgs.c.id == reply_to, msgs.c.conv_id == cid)).first(): raise HTTPException(422, "reply to a message in this conversation")
            now = datetime.utcnow()
            mid = c.execute(msgs.insert().values(conv_id=cid, sender=who, client_id=client_id, body=text, attach=attach, reply_to=reply_to, at=now)).inserted_primary_key[0]
            c.execute(update(convs).where(convs.c.id == cid).values(last_at=now))
            c.execute(update(members).where(members.c.conv_id == cid, members.c.member == who).values(last_read=mid))
            return msg_out(c.execute(select(msgs).where(msgs.c.id == mid)).mappings().first(), bool(staff), hides(c, cid))

    class MsgIn(BaseModel):
        text: str = ""; client_id: str; reply_to: int | None = None

    @r.post("/m/{biz}/chat/{cid}/messages")
    def m_send(biz: str, cid: int, b: MsgIn, m=Depends(member)):
        return send(biz, cid, m, b.text, b.client_id, b.reply_to)

    @r.get("/m/{biz}/chat/{cid}/messages")
    def m_read(biz: str, cid: int, after: int = 0, q: str = "", m=Depends(member)):
        """Polling and recovery: ask for everything after the last id you have."""
        with eng.begin() as c:
            cv, mem = conv_for(c, biz, cid, m["member"])
            feature.require(c, biz, "chat", section=cv["kind"], role=m["role"], account=m["member"])
            w = [msgs.c.conv_id == cid, msgs.c.id > after]
            if q.strip(): w += [msgs.c.body.ilike(f"%{q.strip()}%"), msgs.c.deleted == False]  # noqa: E712
            rows = c.execute(select(msgs).where(*w).order_by(msgs.c.id).limit(200)).mappings().all()
            h = hides(c, cid)
            if rows and not q:
                c.execute(update(members).where(members.c.id == mem["id"]).values(last_read=max(mem["last_read"], rows[-1]["id"])))
            others = c.execute(select(members.c.member, members.c.last_read).where(members.c.conv_id == cid, members.c.member != m["member"])).all()
        typing = [k[1] for k, t in list(_typing.items()) if k[0] == cid and k[1] != m["member"] and t > time.time()]
        return {"status": cv["status"], "messages": [msg_out(x, False, h) for x in rows],
                "read_by_others_up_to": min([o.last_read for o in others], default=0), "typing": bool(typing)}

    @r.post("/m/{biz}/chat/{cid}/typing")
    def m_typing(biz: str, cid: int, m=Depends(member)):
        with eng.connect() as c:
            conv_for(c, biz, cid, m["member"])
        _typing[(cid, m["member"])] = time.time() + 6
        return {"ok": True}

    @r.post("/m/{biz}/chat/{cid}/messages/{mid}/delete")
    def m_delete(biz: str, cid: int, mid: int, m=Depends(member)):
        with eng.begin() as c:
            conv_for(c, biz, cid, m["member"])
            if not c.execute(update(msgs).where(msgs.c.id == mid, msgs.c.conv_id == cid, msgs.c.sender == m["member"]).values(deleted=True)).rowcount:
                raise HTTPException(404, "you can delete only your own messages")
        return {"deleted": mid}

    class ReportIn(BaseModel):
        reason: str; message_id: int | None = None; block: bool = False

    @r.post("/m/{biz}/chat/{cid}/report")
    def m_report(biz: str, cid: int, b: ReportIn, m=Depends(member)):
        if not 3 <= len(b.reason.strip()) <= 500: raise HTTPException(422, "say what happened")
        with eng.begin() as c:
            cv, _ = conv_for(c, biz, cid, m["member"])
            rid = c.execute(chat_reports.insert().values(biz=biz, conv_id=cid, message_id=b.message_id, by=m["member"], reason=b.reason.strip(), at=datetime.utcnow())).inserted_primary_key[0]
            if b.block and cv["kind"] != "support":   # the other people can no longer write to this person here
                c.execute(update(members).where(members.c.conv_id == cid, members.c.member != m["member"]).values(blocked=True))
            if cv["status"] != "resolved":
                c.execute(update(convs).where(convs.c.id == cid).values(status="escalated"))
        return {"report": rid, "blocked": bool(b.block and cv["kind"] != "support")}

    @r.post("/m/{biz}/chat/{cid}/attach")
    async def m_attach(biz: str, cid: int, filename: str, client_id: str, request: Request, m=Depends(member)):
        ext = os.path.splitext(filename.lower())[1]
        if ext not in ATT_EXT: raise HTTPException(415, "photos (jpg, png, webp) or PDF only")
        with eng.connect() as c:
            cv, _ = conv_for(c, biz, cid, m["member"])
            feature.require(c, biz, "chat", section="attachments", role=m["role"], account=m["member"])
        data = await request.body()
        if not data or len(data) > ATT_MAX: raise HTTPException(413, "up to 10 MB")
        sig = {".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".webp": b"RIFF"}[ext]
        if not data.startswith(sig): raise HTTPException(415, "the file does not match its type")
        key = f"{biz}/{uuid.uuid4().hex}{ext}"
        p = os.path.join(_att_dir(), key); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f: f.write(data)
        return send(biz, cid, m, "", client_id, attach={"key": key, "name": os.path.basename(filename)[:120], "type": ATT_EXT[ext], "bytes": len(data)})

    def att_file(c, biz, cid, mid):
        from fastapi.responses import FileResponse
        x = c.execute(select(msgs).where(msgs.c.id == mid, msgs.c.conv_id == cid)).mappings().first()
        if not x or x["deleted"] or not x["attach"]: raise HTTPException(404, "no file")
        return FileResponse(os.path.join(_att_dir(), x["attach"]["key"]), media_type=x["attach"]["type"],
                            headers={"Cache-Control": "private, no-store", "Content-Disposition": f'inline; filename="{x["attach"]["name"]}"'})

    @r.get("/m/{biz}/chat/{cid}/messages/{mid}/file")
    def m_file(biz: str, cid: int, mid: int, m=Depends(member)):
        with eng.connect() as c:
            conv_for(c, biz, cid, m["member"])
            return att_file(c, biz, cid, mid)

    # ---------- staff ----------
    def logacc(c, uid, cid, action):
        c.execute(access.insert().values(staff_id=uid, conv_id=cid, action=action, at=datetime.utcnow()))

    @r.get("/admin/{biz}/chat")
    def s_inbox(biz: str, kind: str = "", status: str = "", mine: bool = False, q: str = "", u=Depends(need("comment.reply"))):
        if biz not in feature.BIZ: raise HTTPException(404, "unknown business")
        with eng.connect() as c:
            w = [convs.c.biz == biz]
            if kind: w.append(convs.c.kind == kind)
            if status: w.append(convs.c.status == status)
            if mine: w.append(convs.c.assigned_to == u["id"])
            if q.strip(): w.append(convs.c.subject.ilike(f"%{q.strip()}%") | convs.c.ref.ilike(f"%{q.strip()}%"))
            out = []
            for x in c.execute(select(convs).where(*w).order_by(convs.c.last_at.desc()).limit(300)).mappings():
                out.append({k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(x).items()} |
                           {"people": [f"{p.role}" for p in c.execute(select(members.c.role).where(members.c.conv_id == x["id"]))],
                            "messages": c.execute(select(func.count()).select_from(msgs).where(msgs.c.conv_id == x["id"])).scalar()})
            return out

    @r.get("/admin/{biz}/chat/{cid}")
    def s_open(biz: str, cid: int, after: int = 0, u=Depends(need("comment.reply"))):
        with eng.begin() as c:
            cv = c.execute(select(convs).where(convs.c.id == cid, convs.c.biz == biz)).mappings().first()
            if not cv: raise HTTPException(404, "no such conversation")
            logacc(c, u["id"], cid, "open")
            people = [{"member": p.member, "role": p.role, "blocked": p.blocked} for p in c.execute(select(members).where(members.c.conv_id == cid))]
            rows = c.execute(select(msgs).where(msgs.c.conv_id == cid, msgs.c.id > after).order_by(msgs.c.id).limit(500)).mappings().all()
        return {"conversation": {k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(cv).items()}, "people": people,
                "messages": [msg_out(x, True) for x in rows]}

    @r.post("/admin/{biz}/chat/{cid}/messages")
    def s_send(biz: str, cid: int, b: MsgIn, u=Depends(need("comment.reply"))):
        out = send(biz, cid, None, b.text, b.client_id, b.reply_to, staff=u)
        with eng.begin() as c:
            logacc(c, u["id"], cid, "reply")
            c.execute(update(convs).where(convs.c.id == cid, convs.c.status == "open").values(status="assigned", assigned_to=u["id"]))
        return out

    class StateIn(BaseModel):
        status: str | None = None; assign_to: int | None = None

    @r.post("/admin/{biz}/chat/{cid}/state")
    def s_state(biz: str, cid: int, b: StateIn, u=Depends(need("comment.reply"))):
        v = {}
        if b.status:
            if b.status not in STATUS: raise HTTPException(422, "open, assigned, escalated or resolved")
            v["status"] = b.status; v["resolved_at"] = datetime.utcnow() if b.status == "resolved" else None
        with eng.begin() as c:
            if b.assign_to is not None:
                t = c.execute(select(db.users).where(db.users.c.id == b.assign_to, db.users.c.active == True)).mappings().first()  # noqa: E712
                if not t or t["role"] not in ("Super Admin", "Admin", "Manager", "Support"): raise HTTPException(422, "assign to an active support person")
                v["assigned_to"] = b.assign_to; v.setdefault("status", "assigned")
            if not v: raise HTTPException(422, "nothing to change")
            if not c.execute(update(convs).where(convs.c.id == cid, convs.c.biz == biz).values(**v)).rowcount: raise HTTPException(404, "no such conversation")
            logacc(c, u["id"], cid, "state:" + ",".join(f"{k}" for k in v))
        return {"id": cid, **{k: (str(x) if isinstance(x, datetime) else x) for k, x in v.items()}}

    @r.get("/admin/{biz}/chat/{cid}/messages/{mid}/file")
    def s_file(biz: str, cid: int, mid: int, u=Depends(need("comment.reply"))):
        with eng.begin() as c:
            if not c.execute(select(convs.c.id).where(convs.c.id == cid, convs.c.biz == biz)).first(): raise HTTPException(404, "no such conversation")
            logacc(c, u["id"], cid, f"file:{mid}")
            return att_file(c, biz, cid, mid)

    class TplIn(BaseModel):
        title: str; body: str

    @r.get("/admin/{biz}/chat-templates")
    def s_tpls(biz: str, u=Depends(need("comment.reply"))):
        with eng.connect() as c:
            return [dict(x) for x in c.execute(select(templates).where(templates.c.biz == biz).order_by(templates.c.title)).mappings()]

    @r.post("/admin/{biz}/chat-templates")
    def s_tpl_add(biz: str, b: TplIn, u=Depends(need("post.approve"))):
        if biz not in feature.BIZ or not b.title.strip() or not b.body.strip(): raise HTTPException(422, "title and text")
        with eng.begin() as c:
            return {"id": c.execute(templates.insert().values(biz=biz, title=b.title.strip()[:80], body=b.body.strip()[:2000])).inserted_primary_key[0]}

    @r.post("/admin/{biz}/chat-templates/{tid}/delete")
    def s_tpl_del(biz: str, tid: int, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            c.execute(templates.delete().where(templates.c.id == tid, templates.c.biz == biz))
        return {"ok": True}

    @r.get("/admin/{biz}/chat-reports")
    def s_reports(biz: str, status: str = "open", u=Depends(need("comment.reply"))):
        with eng.connect() as c:
            return [dict(x) | {"at": str(x["at"])} for x in c.execute(select(chat_reports).where(chat_reports.c.biz == biz, chat_reports.c.status == status)
                                                                          .order_by(chat_reports.c.id.desc())).mappings()]

    @r.post("/admin/{biz}/chat-reports/{rid}/close")
    def s_report_close(biz: str, rid: int, u=Depends(need("comment.reply"))):
        with eng.begin() as c:
            if not c.execute(update(chat_reports).where(chat_reports.c.id == rid, chat_reports.c.biz == biz).values(status="closed")).rowcount:
                raise HTTPException(404, "no such report")
        return {"id": rid, "status": "closed"}

    @r.get("/admin/{biz}/chat-access")
    def s_access(biz: str, u=Depends(need("audit.read"))):
        with eng.connect() as c:
            return [dict(x) | {"at": str(x["at"])} for x in c.execute(select(access).join(convs, convs.c.id == access.c.conv_id)
                                                                          .where(convs.c.biz == biz).order_by(access.c.id.desc()).limit(300)).mappings()]

    @r.get("/admin/{biz}/chat-stats")
    def s_stats(biz: str, u=Depends(need("comment.reply"))):
        with eng.connect() as c:
            cnt = lambda *w: c.execute(select(func.count()).select_from(convs).where(convs.c.biz == biz, *w)).scalar()
            return {s: cnt(convs.c.status == s) for s in STATUS} | {"reports": c.execute(select(func.count()).select_from(chat_reports).where(
                chat_reports.c.biz == biz, chat_reports.c.status == "open")).scalar()}

    return r

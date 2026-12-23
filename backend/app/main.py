"""Autopilot backend: sign-in, roles, posts, approvals, publishing jobs, audit log."""
import hashlib, hmac, os, secrets
import re
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Depends, HTTPException, Header, Request
from pydantic import BaseModel
from sqlalchemy import select, update, func
from . import db
from .seed import seed

ROLES = ["Super Admin", "Admin", "Manager", "Marketing", "Support", "Finance", "Analyst"]
PERMS = {
    "post.write": {"Super Admin", "Admin", "Manager", "Marketing"},
    "post.approve": {"Super Admin", "Admin", "Manager"},
    "money.approve": {"Super Admin"},
    "users.manage": {"Super Admin", "Admin"},
    "settings.manage": {"Super Admin", "Admin"},
    "emergency.stop": {"Super Admin", "Admin", "Manager"},
    "comment.reply": {"Super Admin", "Admin", "Manager", "Support"},
    "audit.read": {"Super Admin", "Admin", "Finance", "Analyst"},
    "read": set(ROLES),
}
SESSION_HOURS = 12          # absolute limit from sign-in
IDLE_HOURS = 2              # sliding: each call moves the deadline; unused for 2 h -> signed out
FONTS = "https://fonts.googleapis.com https://fonts.gstatic.com"
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
SEC_HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
               "Strict-Transport-Security": "max-age=31536000; includeSubDomains", "X-Frame-Options": "DENY"}


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + "$" + h.hex()


def check_pw(pw: str, stored: str) -> bool:
    salt, h = stored.split("$")
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(got.hex(), h)


class RuleIn2(BaseModel):
    on: bool


def create_app(db_url=None):
    eng = db.make_engine(db_url)
    seed(eng)
    prod = bool(os.environ.get("AUTOPILOT_SERVE"))
    app = FastAPI(title="LoopVib Autopilot", **({"docs_url": None, "redoc_url": None, "openapi_url": None} if prod else {}))

    @app.middleware("http")
    async def harden(request, call_next):
        try:
            resp = await call_next(request)
        except Exception:   # never send a stack trace or internal text
            import logging; logging.getLogger("autopilot").exception("unhandled")
            from fastapi.responses import JSONResponse
            resp = JSONResponse({"detail": "Something went wrong. Try again."}, status_code=500)
        for k, v in SEC_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp
    app.state.eng = eng
    def _secrets(name):
        from server.dispatch import load_secret
        return load_secret(name)
    def _adapters():
        from server.dispatch import ADAPTERS
        return ADAPTERS
    app.state.secrets = _secrets
    def _writer(*a):
        from server.assets import write
        return write(*a)
    app.state.writer = _writer
    app.state.adapters = type("LazyAdapters", (), {"get": staticmethod(lambda k: _adapters().get(k))})()

    def audit(c, uid, action, target="", detail=None, ok=True):
        c.execute(db.audit_log.insert().values(user_id=uid, action=action, target=str(target),
                                               detail=detail or {}, ok=ok))

    def setting(c, key):
        return c.execute(select(db.settings.c.value).where(db.settings.c.key == key)).scalar()

    POLICY = {"session_hours": (6, 1, 720), "idle_hours": (6, 1, 720), "max_devices": (3, 1, 20)}

    def policy(c):
        out = {}
        for k, (d, lo, hi) in POLICY.items():
            v = setting(c, k)
            out[k] = int(v) if isinstance(v, (int, float)) and lo <= v <= hi else d
        return out

    def open_session(c, uid):
        """New sign-in: a session for this device; the oldest ones go past the device limit."""
        p = policy(c)
        tok = f"{int(__import__('time').time())}.{secrets.token_urlsafe(32)}"
        c.execute(db.sessions.insert().values(token_hash=hashlib.sha256(tok.encode()).hexdigest(),
                  user_id=uid, expires_at=datetime.utcnow() + timedelta(hours=min(p["idle_hours"], p["session_hours"]))))
        live = c.execute(select(db.sessions.c.token_hash).where(db.sessions.c.user_id == uid, db.sessions.c.expires_at > datetime.utcnow())
                         .order_by(db.sessions.c.expires_at.desc())).scalars().all()
        for th in live[p["max_devices"]:]:
            c.execute(db.sessions.delete().where(db.sessions.c.token_hash == th))
        return tok

    def current_user(authorization: str = Header(default="")):
        tok = authorization.removeprefix("Bearer ").strip()
        if not tok:
            raise HTTPException(401, "sign in")
        th = hashlib.sha256(tok.encode()).hexdigest()
        now = datetime.utcnow()
        try:   # the token starts with its sign-in time; it cannot be changed without breaking the hash
            issued = datetime.utcfromtimestamp(int(tok.split(".", 1)[0]))
        except (ValueError, OverflowError, OSError):
            issued = None
        with eng.begin() as c:
            row = c.execute(select(db.users).join(db.sessions, db.sessions.c.user_id == db.users.c.id)
                            .where(db.sessions.c.token_hash == th,
                                   db.sessions.c.expires_at > now)).mappings().first()
            p = policy(c)
            if row and (issued is None or now - issued > timedelta(hours=p["session_hours"])):
                c.execute(db.sessions.delete().where(db.sessions.c.token_hash == th)); row = None
            elif row:   # slide the idle deadline
                c.execute(update(db.sessions).where(db.sessions.c.token_hash == th).values(expires_at=now + timedelta(hours=min(p["idle_hours"], p["session_hours"]))))
        if not row or not row["active"]:
            raise HTTPException(401, "session expired")
        return dict(row)

    def need(perm):
        def dep(u=Depends(current_user)):
            if u["role"] not in PERMS[perm]:
                with eng.begin() as c:
                    audit(c, u["id"], "refused:" + perm, ok=False)
                raise HTTPException(403, f"{u['role']} cannot do this")
            return u
        return dep

    # ---------- sign-in ----------
    class Setup(BaseModel):
        email: str
        password: str

    @app.get("/setup-status")
    def setup_status():
        with eng.begin() as c:
            return {"needed": not c.execute(select(func.count()).select_from(db.users)).scalar()}

    @app.post("/setup")
    def first_owner(b: Setup):
        """Creates the first Super Admin once; refused after that."""
        if len(b.password) < 12:
            raise HTTPException(400, "password must be 12+ characters")
        from sqlalchemy.exc import IntegrityError
        try:
            with eng.begin() as c:
                if c.execute(select(func.count()).select_from(db.users)).scalar():
                    raise HTTPException(409, "already set up")
                c.execute(db.settings.insert().values(key="setup_done", value=True))   # primary key: a second, racing call fails here
                uid = c.execute(db.users.insert().values(email=b.email.lower(), pw_hash=hash_pw(b.password),
                                                     role="Super Admin", active=True)).inserted_primary_key[0]
                audit(c, uid, "setup.owner")
                tok = open_session(c, uid)
        except IntegrityError:
            raise HTTPException(409, "already set up")
        return {"ok": True, "token": tok, "role": "Super Admin"}

    @app.post("/login")
    def login(b: Setup):
        with eng.begin() as c:
            since = datetime.utcnow() - timedelta(minutes=15)
            fails = c.execute(select(func.count()).select_from(db.audit_log).where(
                db.audit_log.c.action == "login.failed", db.audit_log.c.target == b.email.lower(),
                db.audit_log.c.at >= since)).scalar()
            if fails >= 5:
                raise HTTPException(429, "too many attempts, try again in 15 minutes")
            u = c.execute(select(db.users).where(db.users.c.email == b.email.lower())).mappings().first()
            if not u or not u["active"] or not check_pw(b.password, u["pw_hash"]):
                bad = True
            else:
                bad = False
        if bad:
            with eng.begin() as c2:  # committed even though the request fails
                audit(c2, None, "login.failed", b.email.lower(), ok=False)
            raise HTTPException(401, "wrong email or password")
        with eng.begin() as c:
            tok = open_session(c, u["id"])
            audit(c, u["id"], "login")
        return {"token": tok, "role": u["role"]}

    # ---------- users ----------
    class NewUser(BaseModel):
        email: str
        password: str
        role: str

    @app.post("/users")
    def add_user(b: NewUser, u=Depends(need("users.manage"))):
        if b.role not in ROLES or b.role == "Super Admin":
            raise HTTPException(400, "role not allowed")
        if len(b.password) < 12:
            raise HTTPException(400, "password must be 12+ characters")
        with eng.begin() as c:
            if c.execute(select(db.users.c.id).where(db.users.c.email == b.email.lower())).first():
                raise HTTPException(409, "email exists")
            nid = c.execute(db.users.insert().values(email=b.email.lower(), pw_hash=hash_pw(b.password),
                                                     role=b.role, active=True)).inserted_primary_key[0]
            audit(c, u["id"], "user.add", nid, {"role": b.role})
        return {"id": nid}

    @app.get("/users")
    def list_users(u=Depends(need("users.manage"))):
        with eng.connect() as c:
            return [{"id": r["id"], "email": r["email"], "role": r["role"], "active": r["active"]}
                    for r in c.execute(select(db.users).order_by(db.users.c.id)).mappings()]

    @app.get("/me")
    def me(u=Depends(current_user)):
        return {"id": u["id"], "email": u["email"], "role": u["role"],
                "can": sorted(k for k, roles in PERMS.items() if u["role"] in roles)}

    # ---------- settings / emergency ----------
    @app.get("/settings")
    def get_settings(u=Depends(need("read"))):
        with eng.connect() as c:
            return {r.key: r.value for r in c.execute(select(db.settings))}

    class Stop(BaseModel):
        on: bool

    @app.post("/emergency-stop")
    def emergency(b: Stop, u=Depends(need("emergency.stop"))):
        with eng.begin() as c:
            c.execute(update(db.settings).where(db.settings.c.key == "emergency_stop").values(value=b.on))
            if b.on:
                c.execute(update(db.publishing_jobs).where(db.publishing_jobs.c.status == "scheduled")
                          .values(status="paused"))
            audit(c, u["id"], "emergency.stop" if b.on else "emergency.release")
        return {"emergency_stop": b.on}

    class ZeroCost(BaseModel):
        on: bool

    @app.post("/zero-cost-mode")
    def zero_cost(b: ZeroCost, u=Depends(need("money.approve"))):
        with eng.begin() as c:
            c.execute(update(db.settings).where(db.settings.c.key == "zero_cost_mode").values(value=b.on))
            audit(c, u["id"], "zero_cost_mode", detail={"on": b.on})
        return {"zero_cost_mode": b.on}

    # ---------- platforms / accounts ----------
    @app.get("/platforms")
    def list_platforms(u=Depends(need("read"))):
        with eng.connect() as c:
            return [dict(r) for r in c.execute(select(db.platforms)).mappings()]

    class Account(BaseModel):
        brand_id: str
        platform_id: str
        handle: str

    @app.post("/accounts")
    def add_account(b: Account, u=Depends(need("settings.manage"))):
        with eng.begin() as c:
            p = c.execute(select(db.platforms).where(db.platforms.c.id == b.platform_id)).mappings().first()
            if not p:
                raise HTTPException(404, "unknown platform")
            if not p["india_ok"]:
                raise HTTPException(400, "not offered in India")
            ref = f"marketing-autopilot/{b.brand_id}"
            if c.execute(select(db.connected_accounts.c.id).where(
                    db.connected_accounts.c.brand_id == b.brand_id, db.connected_accounts.c.platform_id == b.platform_id,
                    db.connected_accounts.c.handle == b.handle)).first():
                raise HTTPException(409, "account already added")
            aid = c.execute(db.connected_accounts.insert().values(brand_id=b.brand_id, platform_id=b.platform_id,
                            handle=b.handle, secret_ref=ref, status="not_connected")).inserted_primary_key[0]
            audit(c, u["id"], "account.add", aid, {"platform": b.platform_id})
        return {"id": aid, "status": "not_connected", "secret_ref": ref}

    # ---------- posts ----------
    class Version(BaseModel):
        platform_id: str
        caption: str

    class NewPost(BaseModel):
        brand_id: str
        title: str
        versions: list[Version]

    @app.post("/posts")
    def new_post(b: NewPost, u=Depends(need("post.write"))):
        with eng.begin() as c:
            pid = c.execute(db.posts.insert().values(brand_id=b.brand_id, title=b.title, status="awaiting_approval",
                                                     created_by=u["id"])).inserted_primary_key[0]
            for v in b.versions:
                c.execute(db.post_versions.insert().values(post_id=pid, platform_id=v.platform_id, caption=v.caption))
            c.execute(db.approvals.insert().values(kind="post", ref_id=pid, status="pending"))
            audit(c, u["id"], "post.create", pid)
        return {"id": pid, "status": "awaiting_approval"}

    @app.post("/posts/{pid}/approve")
    def approve(pid: int, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            bad = [r.id for r in c.execute(select(db.content_assets.c.id, db.content_assets.c.meta).join(
                db.post_versions, db.post_versions.c.asset_id == db.content_assets.c.id).where(db.post_versions.c.post_id == pid))
                if (r.meta or {}).get("status") in ("rejected", "failed", "processing")]
            if bad:
                raise HTTPException(409, f"media not ready or rejected: {bad}")
            n = c.execute(update(db.posts).where(db.posts.c.id == pid, db.posts.c.status == "awaiting_approval")
                          .values(status="approved", approved_by=u["id"])).rowcount
            if not n:
                raise HTTPException(409, "not waiting for approval")
            c.execute(update(db.approvals).where(db.approvals.c.kind == "post", db.approvals.c.ref_id == pid)
                      .values(status="approved", decided_by=u["id"], decided_at=datetime.utcnow()))
            audit(c, u["id"], "post.approve", pid)
        return {"id": pid, "status": "approved"}

    class Schedule(BaseModel):
        run_at: datetime

    @app.post("/posts/{pid}/schedule")
    def schedule(pid: int, b: Schedule, u=Depends(need("post.approve"))):
        """One job per version and matching account; safe to call twice (idempotency key)."""
        made = 0
        with eng.begin() as c:
            if setting(c, "emergency_stop"):
                raise HTTPException(423, "emergency stop is on")
            post = c.execute(select(db.posts).where(db.posts.c.id == pid)).mappings().first()
            if not post or post["status"] != "approved":
                raise HTTPException(409, "post must be approved first")
            for v in c.execute(select(db.post_versions).where(db.post_versions.c.post_id == pid)).mappings():
                accts = c.execute(select(db.connected_accounts).where(
                    db.connected_accounts.c.brand_id == post["brand_id"],
                    db.connected_accounts.c.platform_id == v["platform_id"])).mappings().all()
                for a in accts:
                    key = f"{v['id']}:{a['id']}"
                    if c.execute(select(db.publishing_jobs.c.id).where(db.publishing_jobs.c.idem_key == key)).first():
                        continue
                    c.execute(db.publishing_jobs.insert().values(version_id=v["id"], account_id=a["id"],
                              run_at=b.run_at, status="scheduled", idem_key=key))
                    made += 1
            c.execute(update(db.posts).where(db.posts.c.id == pid).values(status="scheduled"))
            audit(c, u["id"], "post.schedule", pid, {"jobs": made})
        return {"jobs_created": made}

    @app.get("/posts")
    def list_posts(status: str = "", limit: int = 100, u=Depends(need("read"))):
        with eng.connect() as c:
            q = select(db.posts).order_by(db.posts.c.id.desc()).limit(min(limit, 500))
            if status:
                q = q.where(db.posts.c.status == status)
            out = []
            for r in c.execute(q).mappings():
                vs = c.execute(select(db.post_versions.c.platform_id, db.post_versions.c.caption)
                               .where(db.post_versions.c.post_id == r["id"])).mappings()
                out.append({"id": r["id"], "brand_id": r["brand_id"], "title": r["title"], "status": r["status"],
                            "created_at": str(r["created_at"]), "versions": [dict(v) for v in vs]})
            return out

    @app.get("/approvals")
    def list_approvals(status: str = "pending", u=Depends(need("read"))):
        with eng.connect() as c:
            q = select(db.approvals).order_by(db.approvals.c.id.desc())
            if status:
                q = q.where(db.approvals.c.status == status)
            return [{k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(r).items()} for r in c.execute(q).mappings()]

    # ---------- money approvals ----------
    class Budget(BaseModel):
        campaign_id: int
        amount_inr: int

    @app.post("/ad-budget/request")
    def ask_budget(b: Budget, u=Depends(need("post.write"))):
        with eng.begin() as c:
            aid = c.execute(db.approvals.insert().values(kind="ad_budget", ref_id=b.campaign_id,
                            amount_inr=b.amount_inr, status="pending")).inserted_primary_key[0]
            audit(c, u["id"], "budget.request", aid, {"inr": b.amount_inr})
        return {"approval_id": aid}

    @app.post("/ad-budget/{aid}/approve")
    def ok_budget(aid: int, u=Depends(need("money.approve"))):
        with eng.begin() as c:
            if setting(c, "zero_cost_mode"):
                audit(c, u["id"], "budget.blocked_zero_cost", aid, ok=False)
                raise HTTPException(423, "zero-cost mode is on: turn it off first to approve ad money")
            n = c.execute(update(db.approvals).where(db.approvals.c.id == aid, db.approvals.c.kind == "ad_budget",
                          db.approvals.c.status == "pending").values(status="approved", decided_by=u["id"],
                          decided_at=datetime.utcnow())).rowcount
            if not n:
                raise HTTPException(409, "not pending")
            audit(c, u["id"], "budget.approve", aid)
        return {"approval_id": aid, "status": "approved"}

    # ---------- audit ----------
    # ---------- reject / jobs / users state / logout ----------
    @app.post("/posts/{pid}/reject")
    def reject(pid: int, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            n = c.execute(update(db.posts).where(db.posts.c.id == pid, db.posts.c.status == "awaiting_approval")
                          .values(status="rejected")).rowcount
            if not n:
                raise HTTPException(409, "not waiting for approval")
            c.execute(update(db.approvals).where(db.approvals.c.kind == "post", db.approvals.c.ref_id == pid)
                      .values(status="rejected", decided_by=u["id"], decided_at=datetime.utcnow()))
            audit(c, u["id"], "post.reject", pid)
        return {"id": pid, "status": "rejected"}

    @app.get("/jobs")
    def list_jobs(status: str = "", limit: int = 200, u=Depends(need("read"))):
        with eng.connect() as c:
            q = select(db.publishing_jobs).order_by(db.publishing_jobs.c.id.desc()).limit(min(limit, 1000))
            if status:
                q = q.where(db.publishing_jobs.c.status == status)
            return [{k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(r).items()} for r in c.execute(q).mappings()]

    # ---------- media upload, platform versions, writing ----------
    app.state.s3 = None   # tests put a fake here; otherwise made from MEDIA_BUCKET on first use

    def _s3():
        if app.state.s3 is None:
            from server.assets import s3_client
            app.state.s3 = s3_client() or False
        return app.state.s3 or None

    @app.post("/assets")
    async def upload_asset(request: Request, brand: str, filename: str, u=Depends(need("post.write"))):
        """Body = the file itself (Content-Type: application/octet-stream), streamed to disk: up to 500 MB."""
        from server import assets
        import tempfile as _tf
        with eng.connect() as c:
            if not c.execute(select(db.brands.c.id).where(db.brands.c.id == brand)).first():
                raise HTTPException(404, "unknown brand")
        if int(request.headers.get("content-length") or 0) > assets.MAX_BYTES:
            raise HTTPException(413, "files up to 500 MB")
        spool = _tf.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        size = 0
        async for ch in request.stream():
            size += len(ch)
            if size > assets.MAX_BYTES:
                raise HTTPException(413, "files up to 500 MB")
            spool.write(ch)
        spool.seek(0)
        try:
            row, created = assets.save_upload(eng, brand, filename, iter(lambda: spool.read(1 << 20), b""), s3=_s3())
        except assets.TooBig as e:
            raise HTTPException(413, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "asset.upload" if created else "asset.duplicate", row["id"], {"bytes": size})
        return {"id": row["id"], "kind": row["kind"], "storage_key": row["storage_key"], "sha256": row["sha256"], "meta": row["meta"], "duplicate": not created}

    # ---------- Video Library (server/library.py) ----------
    class UpStart(BaseModel):
        brand: str; filename: str; size: int

    def _brand_ok(brand):
        with eng.connect() as c:
            if not c.execute(select(db.brands.c.id).where(db.brands.c.id == brand)).first():
                raise HTTPException(404, "unknown brand")

    @app.post("/uploads")
    def up_start(b: UpStart, u=Depends(need("post.write"))):
        from server import library, assets
        _brand_ok(b.brand)
        try:
            return library.start(b.brand, b.filename, b.size, u["id"])
        except assets.TooBig as e:
            raise HTTPException(413, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/uploads/{uid}")
    def up_status(uid: str, u=Depends(need("post.write"))):
        from server import library
        try:
            return library.status(uid)
        except LookupError:
            raise HTTPException(404, "no such upload")

    @app.put("/uploads/{uid}")
    async def up_put(uid: str, offset: int, request: Request, u=Depends(need("post.write"))):
        from server import library
        data = await request.body()
        try:
            return library.put(uid, offset, data)
        except LookupError:
            raise HTTPException(404, "no such upload")
        except library.Offset as e:
            raise HTTPException(409, {"received": e.received})
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/uploads/{uid}/finish")
    def up_finish(uid: str, u=Depends(need("post.write"))):
        from server import library, assets
        try:
            row, created = library.finish(eng, uid, s3=_s3())
        except LookupError:
            raise HTTPException(404, "no such upload")
        except library.Offset as e:
            raise HTTPException(409, {"received": e.received})
        except assets.TooBig as e:
            raise HTTPException(413, str(e))
        except IOError as e:
            raise HTTPException(502, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "asset.upload" if created else "asset.duplicate", row["id"])
        return {**library.row_out(row), "duplicate": not created}

    @app.get("/library")
    def lib_list(brand: str = "", q: str = "", kind: str = "", status: str = "", folder: str = "", tag: str = "",
                 archived: bool = False, u=Depends(need("read"))):
        from server import library
        return [dict(x, thumb=library.sign(x["id"], "thumb", ttl=3600)) for x in library.listing(eng, brand, q, kind, status, folder, tag, archived)]

    @app.get("/library/usage")
    def lib_usage(u=Depends(need("read"))):
        from server import library
        return library.usage(eng)

    @app.get("/library/{aid}")
    def lib_one(aid: int, u=Depends(need("read"))):
        from server import library
        with eng.connect() as c:
            r = c.execute(select(db.content_assets).where(db.content_assets.c.id == aid)).mappings().first()
            if not r:
                raise HTTPException(404, "no such asset")
            kids = [library.row_out(k) for k in c.execute(select(db.content_assets)).mappings() if (k["meta"] or {}).get("parent") == aid]
        return {**library.row_out(r), "versions": kids, "used_in": library.used_in(eng, aid),
                "file": library.sign(aid, "file"), "thumb": library.sign(aid, "thumb"), "srt": library.sign(aid, "srt")}

    class LibEdit(BaseModel):
        title: str | None = None; tags: list[str] | None = None; folder: str | None = None; campaign: str | None = None
        language: str | None = None; rights: str | None = None; attribution: str | None = None

    @app.post("/library/{aid}/edit")
    def lib_edit(aid: int, b: LibEdit, u=Depends(need("post.write"))):
        from server import library
        try:
            out = library.edit(eng, aid, b.model_dump())
        except LookupError:
            raise HTTPException(404, "no such asset")
        with eng.begin() as c:
            audit(c, u["id"], "asset.edit", aid, {k: v for k, v in b.model_dump().items() if v is not None})
        return out

    class LibStatus(BaseModel):
        status: str; comment: str = ""

    @app.post("/library/{aid}/status")
    def lib_status(aid: int, b: LibStatus, u=Depends(need("post.write"))):
        from server import library
        if b.status in ("approved", "rejected") and u["role"] not in PERMS["post.approve"]:
            raise HTTPException(403, "only an approver can approve or reject")
        try:
            out = library.set_status(eng, aid, b.status, u["id"], b.comment)
        except LookupError:
            raise HTTPException(404, "no such asset")
        except ValueError as e:
            raise HTTPException(409, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "asset.status", aid, {"status": b.status})
        return out

    class LibArchive(BaseModel):
        ids: list[int]; on: bool = True

    @app.post("/library/archive")
    def lib_archive(b: LibArchive, u=Depends(need("post.write"))):
        from server import library
        done, refused = [], {}
        for aid in b.ids[:200]:
            try:
                library.archive(eng, aid, b.on); done.append(aid)
            except (LookupError, ValueError) as e:
                refused[aid] = str(e)
        with eng.begin() as c:
            audit(c, u["id"], "asset.archive" if b.on else "asset.restore", ",".join(map(str, done)), {"refused": refused})
        return {"done": done, "refused": refused}

    @app.get("/media/{aid}/{what}")
    def media_file(aid: int, what: str, exp: int, sig: str):
        """Signed, expiring link (15 min), so a <video> tag can play it without the sign-in token."""
        from server import library
        from fastapi.responses import FileResponse
        if what not in ("file", "thumb", "srt") or not library.check_sig(aid, what, exp, sig):
            raise HTTPException(403, "link expired or not valid")
        try:
            path, ctype = library.file_path(eng, aid, what)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except Exception:
            raise HTTPException(500, "could not make the preview")
        return FileResponse(path, media_type=ctype, headers={"Cache-Control": "private, max-age=600"})

    class VersionsIn(BaseModel):
        platforms: list[str]
        post_id: int | None = None

    @app.post("/assets/{aid}/versions")
    def asset_versions(aid: int, b: VersionsIn, u=Depends(need("post.write"))):
        from server import assets
        try:
            out = assets.make_versions(eng, aid, b.platforms, b.post_id, s3=_s3())
        except LookupError:
            raise HTTPException(404, "no such asset")
        except ValueError as e:
            raise HTTPException(400, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "asset.versions", aid, {"platforms": b.platforms, "post": b.post_id})
        return {"asset_id": aid, "versions": out}

    class WriteIn(BaseModel):
        brand: str
        topic: str = ""
        city: str = ""
        lang: str = ""
        goal: str = ""
        offer: str = ""

    @app.post("/write")
    def write_posts(b: WriteIn, u=Depends(need("post.write"))):
        from server import assets
        try:
            return app.state.writer(b.brand, b.topic[:300], b.city[:60], b.lang[:40], b.goal[:80], b.offer[:200])
        except ValueError as e:
            raise HTTPException(400, str(e))

    # ---------- one-tap campaigns ----------
    class AutoIn(BaseModel):
        brand_id: str
        goal: str = "More orders"
        days: int = 7
        posts_per_day: int = 1
        platforms: list[str] = ["instagram", "facebook", "telegram"]
        cities: list[str] = []
        langs: list[str] = []
        approval_mode: str = "each"
        start: str = ""          # YYYY-MM-DD; empty = tomorrow (India time)
        segments: list[str] = []  # users|drivers|vendors|parcel; empty = everyone

    def _camp_out(c, r):
        from server.planner import progress
        d = {k: (str(v) if isinstance(v, (datetime,)) or hasattr(v, "isoformat") else v) for k, v in dict(r).items()}
        d["progress"] = progress(c, dict(r))
        from server.planner import segments_of
        d["segments"] = segments_of(c, r["id"])
        return d

    @app.post("/campaigns-auto")
    def new_auto(b: AutoIn, u=Depends(need("post.approve"))):
        from datetime import date
        if b.days not in (7, 30): raise HTTPException(400, "days must be 7 or 30")
        if not 1 <= b.posts_per_day <= 4: raise HTTPException(400, "1-4 posts a day")
        if b.approval_mode not in ("each", "auto_within_rules"): raise HTTPException(400, "approval_mode is each or auto_within_rules")
        from server.planner import SEGMENTS
        if [x for x in b.segments if x not in SEGMENTS]: raise HTTPException(400, "segments are users, drivers, vendors or parcel")
        start = date.fromisoformat(b.start) if b.start else (datetime.utcnow() + timedelta(hours=5, minutes=30)).date() + timedelta(days=1)
        with eng.begin() as c:
            if not c.execute(select(db.brands.c.id).where(db.brands.c.id == b.brand_id)).first(): raise HTTPException(404, "unknown brand")
            ok = {r[0] for r in c.execute(select(db.platforms.c.id).where(db.platforms.c.india_ok == True))}  # noqa: E712
            bad = [p for p in b.platforms if p not in ok]
            if bad or not b.platforms: raise HTTPException(400, f"platforms not allowed: {bad}")
            cid = c.execute(db.campaigns_auto.insert().values(brand_id=b.brand_id, goal=b.goal[:80], start=start, days=b.days, posts_per_day=b.posts_per_day,
                            platforms=b.platforms, cities=b.cities[:20], langs=b.langs[:10], status="running", approval_mode=b.approval_mode,
                            made=0, created_by=u["id"])).inserted_primary_key[0]
            for sg in dict.fromkeys(b.segments):
                c.execute(db.campaign_segments.insert().values(campaign_id=cid, segment=sg))
            audit(c, u["id"], "campaign_auto.start", cid, {"days": b.days, "mode": b.approval_mode, "segments": b.segments})
            return _camp_out(c, c.execute(select(db.campaigns_auto).where(db.campaigns_auto.c.id == cid)).mappings().first())

    @app.get("/campaigns-auto")
    def list_auto(u=Depends(need("read"))):
        with eng.connect() as c:
            return [_camp_out(c, r) for r in c.execute(select(db.campaigns_auto).order_by(db.campaigns_auto.c.id.desc())).mappings()]

    def _camp_state(cid, frm, to, u, action):
        with eng.begin() as c:
            n = c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == cid, db.campaigns_auto.c.status == frm).values(status=to)).rowcount
            if not n: raise HTTPException(409, f"campaign is not {frm}")
            audit(c, u["id"], action, cid)
        return {"id": cid, "status": to}

    @app.post("/campaigns-auto/{cid}/pause")
    def pause_auto(cid: int, u=Depends(need("post.approve"))):
        return _camp_state(cid, "running", "paused", u, "campaign_auto.pause")

    @app.post("/campaigns-auto/{cid}/resume")
    def resume_auto(cid: int, u=Depends(need("post.approve"))):
        return _camp_state(cid, "paused", "running", u, "campaign_auto.resume")

    @app.post("/rules/publish-best-time")
    def rule_publish(b: RuleIn2, u=Depends(need("settings.manage"))):
        with eng.begin() as c:
            if c.execute(select(db.settings.c.key).where(db.settings.c.key == "rule_publish_best_time")).first():
                c.execute(update(db.settings).where(db.settings.c.key == "rule_publish_best_time").values(value=b.on))
            else:
                c.execute(db.settings.insert().values(key="rule_publish_best_time", value=b.on))
            audit(c, u["id"], "rule.publish_best_time", detail={"on": b.on})
        return {"rule_publish_best_time": b.on}

    # ---------- comment inbox ----------
    def _comment(r):
        return {k: (str(v) if isinstance(v, datetime) else v) for k, v in dict(r).items()}

    @app.get("/comments")
    def list_comments(status: str = "", limit: int = 200, u=Depends(need("read"))):
        with eng.connect() as c:
            q = select(db.comments).order_by(db.comments.c.id.desc()).limit(min(limit, 1000))
            if status:
                q = q.where(db.comments.c.status == status)
            return [_comment(r) for r in c.execute(q).mappings()]

    class ReplyIn(BaseModel):
        text: str

    @app.post("/comments/{cid}/reply")
    def reply_comment(cid: int, b: ReplyIn, u=Depends(need("comment.reply"))):
        from server import inbox
        try:
            return _comment(inbox.reply(eng, cid, b.text, u["id"], secrets=app.state.secrets, adapters=app.state.adapters))
        except LookupError:
            raise HTTPException(404, "no such comment")
        except ValueError as e:
            raise HTTPException(409, str(e))
        except Exception as e:   # platform refused: say so without internals
            raise HTTPException(502, "the platform did not take the reply: " + str(e)[:200])

    @app.post("/comments/{cid}/escalate")
    def escalate(cid: int, u=Depends(need("comment.reply"))):
        with eng.begin() as c:
            n = c.execute(update(db.comments).where(db.comments.c.id == cid, db.comments.c.status.in_(("new", "hidden")))
                          .values(status="escalated")).rowcount
            if not n:
                raise HTTPException(409, "already answered or escalated")
            audit(c, u["id"], "comment.escalate", cid)
        return {"id": cid, "status": "escalated"}

    class RuleIn(BaseModel):
        on: bool

    @app.post("/rules/reply-faq")
    def rule_reply_faq(b: RuleIn, u=Depends(need("settings.manage"))):
        with eng.begin() as c:
            if c.execute(select(db.settings.c.key).where(db.settings.c.key == "rule_reply_faq")).first():
                c.execute(update(db.settings).where(db.settings.c.key == "rule_reply_faq").values(value=b.on))
            else:
                c.execute(db.settings.insert().values(key="rule_reply_faq", value=b.on))
            audit(c, u["id"], "rule.reply_faq", detail={"on": b.on})
        return {"rule_reply_faq": b.on}

    class CalIn(BaseModel):
        days: list[dict]

    @app.get("/trends")
    def get_trends(u=Depends(need("read"))):
        """Languages, today's occasion, the admin calendar and (when a key is set) YouTube's India most-popular list as ideas."""
        from server import trends
        with eng.connect() as c:
            cal = c.execute(select(db.settings.c.value).where(db.settings.c.key == "trend_calendar")).scalar() or []
        try:
            key = (app.state.secrets("marketing-autopilot/trends") or {}).get("youtube_api_key")
            yt = trends.youtube_trending(key)
        except Exception:
            yt = []
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        return {"languages": [{"name": k, "native": v[0], "checked_hook": bool(v[1])} for k, v in trends.LANGS.items()],
                "today": today.isoformat(), "occasion": trends.occasion(today, cal), "calendar": cal, "youtube_in": yt}

    @app.post("/trends/calendar")
    def set_trend_calendar(b: CalIn, u=Depends(need("settings.manage"))):
        from datetime import date as _d
        days = []
        for e in b.days[:400]:
            try:
                days.append({"date": _d.fromisoformat(str(e["date"])).isoformat(), "name": str(e["name"]).strip()[:60]})
            except (KeyError, ValueError):
                raise HTTPException(422, "each day needs date YYYY-MM-DD and name")
        with eng.begin() as c:
            if c.execute(select(db.settings.c.key).where(db.settings.c.key == "trend_calendar")).first():
                c.execute(update(db.settings).where(db.settings.c.key == "trend_calendar").values(value=days))
            else:
                c.execute(db.settings.insert().values(key="trend_calendar", value=days))
            audit(c, u["id"], "trends.calendar", detail={"days": len(days)})
        return {"days": len(days)}

    class TrendIn(BaseModel):
        title: str; source_url: str; published: str; evidence: str; scope: str
        place: str = ""; audience: str = ""; topic: str = ""; relevance: dict = {}; decision: str = "monitor"

    class TrendUpd(BaseModel):
        decision: str | None = None; campaign_auto_id: int | None = None; outcome: str | None = None

    def _trend_row(r):
        d = dict(r._mapping); age = (datetime.utcnow().date() - d["published"]).days
        d["published"] = d["published"].isoformat(); d["age_days"] = age; d["stale"] = age > 180
        for k in ("created_at", "updated_at"):
            d[k] = d[k] and str(d[k])
        return d

    @app.post("/trend-items")
    def add_trend(b: TrendIn, u=Depends(need("post.write"))):
        from datetime import date as _d
        if not re.match(r"https?://", b.source_url or ""):
            raise HTTPException(422, "a source link is required")
        try:
            pub = _d.fromisoformat(b.published)
        except ValueError:
            raise HTTPException(422, "published date YYYY-MM-DD is required")
        if pub > datetime.utcnow().date():
            raise HTTPException(422, "published date is in the future")
        if b.evidence not in ("verified", "reported", "forecast", "assumption") or b.scope not in ("india", "state", "city", "international") \
                or b.decision not in ("test", "monitor", "ignore") or not b.title.strip():
            raise HTTPException(422, "evidence, scope, decision or title not valid")
        if b.scope in ("state", "city") and not b.place.strip():
            raise HTTPException(422, "name the state or city")
        rel = {k: max(0, min(3, int(b.relevance.get(k, 0)))) for k in ("lv", "dendo", "nxa")}
        with eng.begin() as c:
            tid = c.execute(db.trend_items.insert().values(title=b.title.strip()[:200], source_url=b.source_url[:500], published=pub,
                            evidence=b.evidence, scope=b.scope, place=b.place[:80], audience=b.audience[:200], topic=b.topic[:60],
                            relevance=rel, decision=b.decision, created_by=u["id"])).inserted_primary_key[0]
            audit(c, u["id"], "trend.add", target=str(tid))
        return {"id": tid}

    @app.get("/trend-items")
    def list_trends(u=Depends(need("read"))):
        with eng.connect() as c:
            return [_trend_row(r) for r in c.execute(select(db.trend_items).order_by(db.trend_items.c.published.desc()))]

    @app.post("/trend-items/{tid}")
    def update_trend(tid: int, b: TrendUpd, u=Depends(need("post.write"))):
        vals = {k: v for k, v in b.model_dump().items() if v is not None}
        if "decision" in vals and vals["decision"] not in ("test", "monitor", "ignore"):
            raise HTTPException(422, "decision is test, monitor or ignore")
        vals["updated_at"] = datetime.utcnow()
        with eng.begin() as c:
            if not c.execute(update(db.trend_items).where(db.trend_items.c.id == tid).values(**vals)).rowcount:
                raise HTTPException(404, "no such trend")
            audit(c, u["id"], "trend.update", target=str(tid), detail={k: v for k, v in vals.items() if k != "updated_at"})
            return _trend_row(c.execute(select(db.trend_items).where(db.trend_items.c.id == tid)).first())

    @app.get("/reports")
    def reports(period: str = "weekly", fmt: str = "json", u=Depends(need("read"))):
        """Per brand and platform: jobs in the window by run_at, and the latest real value of each metric per job (never estimated)."""
        days = {"daily": 1, "weekly": 7, "monthly": 30}.get(period)
        if not days:
            raise HTTPException(422, "period is daily, weekly or monthly")
        end = datetime.utcnow(); start = end - timedelta(days=days)
        j, v, p, a = db.publishing_jobs, db.post_versions, db.posts, db.connected_accounts
        rows, by_job = {}, {}
        with eng.connect() as c:
            for r in c.execute(select(j.c.id, j.c.status, p.c.brand_id, a.c.platform_id).select_from(
                    j.join(v, v.c.id == j.c.version_id).join(p, p.c.id == v.c.post_id).join(a, a.c.id == j.c.account_id))
                    .where(j.c.run_at >= start, j.c.run_at <= end)):
                k = (r.brand_id, r.platform_id)
                row = rows.setdefault(k, {"brand": r.brand_id, "platform": r.platform_id, "jobs": 0, "posted": 0, "failed": 0, "metrics": {}})
                row["jobs"] += 1; row["posted"] += r.status == "posted"; row["failed"] += r.status == "failed"
                by_job[r.id] = k
            if by_job:
                s_ = db.analytics_snapshots; latest = {}
                for r in c.execute(select(s_.c.job_id, s_.c.metric, s_.c.value, s_.c.at).where(s_.c.job_id.in_(list(by_job))).order_by(s_.c.at)):
                    latest[(r.job_id, r.metric)] = r.value
                for (jid, m), val in latest.items():
                    mm = rows[by_job[jid]]["metrics"]; mm[m] = mm.get(m, 0) + val
        out = sorted(rows.values(), key=lambda x: (x["brand"], x["platform"]))
        if fmt == "csv":
            import csv, io
            from fastapi.responses import Response
            ms = sorted({m for r in out for m in r["metrics"]})
            buf = io.StringIO(); w = csv.writer(buf)
            w.writerow(["brand", "platform", "jobs", "posted", "failed"] + ms)
            for r in out:
                w.writerow([r["brand"], r["platform"], r["jobs"], r["posted"], r["failed"]] + [r["metrics"].get(m, "") for m in ms])
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="report-{period}-{end:%Y%m%d}.csv"'})
        return {"period": period, "from": start.isoformat(), "to": end.isoformat(), "rows": out}

    @app.get("/jobs/{jid}/insights")
    def job_insights(jid: int, u=Depends(need("read"))):
        """Real numbers only: one point per metric per sync; a metric the platform did not give is absent, never 0."""
        with eng.connect() as c:
            j = c.execute(select(db.publishing_jobs).where(db.publishing_jobs.c.id == jid)).mappings().first()
            if not j:
                raise HTTPException(404, "no such job")
            rows = c.execute(select(db.analytics_snapshots).where(db.analytics_snapshots.c.job_id == jid)
                             .order_by(db.analytics_snapshots.c.at, db.analytics_snapshots.c.id)).mappings().all()
        series, latest = {}, {}
        for r in rows:
            series.setdefault(r["metric"], []).append({"at": str(r["at"]), "value": r["value"]})
            latest[r["metric"]] = r["value"]
        return {"job_id": jid, "status": j["status"], "url": j["external_url"], "source": rows[-1]["source"] if rows else None,
                "latest": latest, "series": series}

    @app.post("/jobs/{jid}/cancel")
    def cancel_job(jid: int, u=Depends(need("post.approve"))):
        with eng.begin() as c:
            n = c.execute(update(db.publishing_jobs).where(db.publishing_jobs.c.id == jid,
                          db.publishing_jobs.c.status.in_(("scheduled", "paused"))).values(status="cancelled")).rowcount
            if not n:
                raise HTTPException(409, "only scheduled or paused jobs can be cancelled")
            audit(c, u["id"], "job.cancel", jid)
        return {"id": jid, "status": "cancelled"}

    def _set_active(uid, on, u):
        with eng.begin() as c:
            t = c.execute(select(db.users).where(db.users.c.id == uid)).mappings().first()
            if not t:
                raise HTTPException(404, "no such user")
            if not on and t["role"] == "Super Admin" and t["active"]:
                left = c.execute(select(func.count()).select_from(db.users).where(db.users.c.role == "Super Admin",
                                 db.users.c.active == True, db.users.c.id != uid)).scalar()  # noqa: E712
                if not left:
                    raise HTTPException(409, "the last active Super Admin cannot be suspended")
            if t["role"] == "Super Admin" and u["role"] != "Super Admin":
                raise HTTPException(403, "only a Super Admin can change a Super Admin")
            c.execute(update(db.users).where(db.users.c.id == uid).values(active=on))
            if not on:
                c.execute(db.sessions.delete().where(db.sessions.c.user_id == uid))
            audit(c, u["id"], "user.reactivate" if on else "user.suspend", uid)
        return {"id": uid, "active": on}

    @app.post("/users/{uid}/suspend")
    def suspend(uid: int, u=Depends(need("users.manage"))):
        return _set_active(uid, False, u)

    @app.post("/users/{uid}/reactivate")
    def reactivate(uid: int, u=Depends(need("users.manage"))):
        return _set_active(uid, True, u)

    @app.get("/session-policy")
    def get_policy(u=Depends(current_user)):
        with eng.connect() as c:
            return policy(c)

    class Policy(BaseModel):
        session_hours: int
        idle_hours: int
        max_devices: int

    @app.post("/session-policy")
    def set_policy(b: Policy, u=Depends(need("settings.manage"))):
        new = b.model_dump() if hasattr(b, "model_dump") else b.dict()
        for k, (d, lo, hi) in POLICY.items():
            if not lo <= new[k] <= hi:
                raise HTTPException(400, f"{k} must be {lo}-{hi}")
        with eng.begin() as c:
            for k, v in new.items():
                if c.execute(select(db.settings.c.key).where(db.settings.c.key == k)).first():
                    c.execute(update(db.settings).where(db.settings.c.key == k).values(value=v))
                else:
                    c.execute(db.settings.insert().values(key=k, value=v))
            audit(c, u["id"], "session.policy", detail=new)
        return new

    @app.get("/my-devices")
    def my_devices(u=Depends(current_user)):
        with eng.connect() as c:
            return {"signed_in": c.execute(select(func.count()).select_from(db.sessions).where(
                db.sessions.c.user_id == u["id"], db.sessions.c.expires_at > datetime.utcnow())).scalar()}

    @app.post("/logout-all")
    def logout_all(u=Depends(current_user)):
        with eng.begin() as c:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == u["id"]))
            audit(c, u["id"], "logout.all")
        return {"ok": True}

    @app.post("/logout")
    def logout(authorization: str = Header(default=""), u=Depends(current_user)):
        th = hashlib.sha256(authorization.removeprefix("Bearer ").strip().encode()).hexdigest()
        with eng.begin() as c:
            c.execute(db.sessions.delete().where(db.sessions.c.token_hash == th))
            audit(c, u["id"], "logout")
        return {"ok": True}

    @app.get("/audit")
    def read_audit(limit: int = 200, u=Depends(need("audit.read"))):
        with eng.connect() as c:
            rows = c.execute(select(db.audit_log).order_by(db.audit_log.c.id.desc()).limit(min(limit, 1000))).mappings()
            return [dict(r) | {"at": str(r["at"])} for r in rows]

    page = os.path.join(os.path.dirname(__file__), "..", "..", "index.html")

    @app.get("/", include_in_schema=False)
    def admin_page():
        """Admin page on the same origin as the API."""
        from fastapi.responses import FileResponse
        return FileResponse(page, media_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    @app.get("/health")
    def health():
        with eng.connect() as c:
            c.execute(select(1))
        return {"ok": True}

    # ---------- Dendo and NexaRide: Learn Route + Chat (one shared switch board) ----------
    from . import feature, learn, chat
    app.include_router(learn.router(eng, current_user, need))
    app.include_router(chat.router(eng, current_user, need))
    from . import places
    app.include_router(places.router(eng, audit, need))
    from . import boost
    app.include_router(boost.router(eng, audit, need))

    # ---------- free videos from photos, face-series kit, page check (server/videomaker.py, server/pagecheck.py) ----------
    from server import videomaker, pagecheck
    BNAME = {"dendo": "Dendo", "nxa": "Nxa Ride", "lv": "LoopVib"}

    class PhotoVideo(BaseModel):
        brand: str; photo_ids: list[int]; lines: list[str] = []; preset: str = "reel_9x16"; title: str = ""

    @app.post("/videos/from-photos")
    def video_from_photos(b: PhotoVideo, u=Depends(need("post.write"))):
        if b.brand not in BNAME or b.preset not in videomaker.SIZES or not 1 <= len(b.photo_ids) <= 12:
            raise HTTPException(422, "brand, a size and 1-12 photos are needed")
        try:
            row = videomaker.make_from_assets(eng, b.brand, BNAME[b.brand], b.photo_ids, [x[:120] for x in b.lines], b.preset, b.title[:80])
        except (LookupError, ValueError) as e:
            raise HTTPException(422, str(e))
        except Exception as e:
            raise HTTPException(500, f"the video could not be made: {e}"[:300])
        with eng.begin() as c:
            audit(c, u["id"], "video.from_photos", str(row["id"]), {"photos": b.photo_ids})
        from server import library
        return library.row_out(row) if hasattr(library, "row_out") else row

    class KitIn(BaseModel):
        brand: str; topic: str = ""

    @app.post("/face-kit")
    def new_kit(b: KitIn, u=Depends(need("post.write"))):
        if b.brand not in BNAME:
            raise HTTPException(422, "brand is dendo, nxa or lv")
        topic = b.topic.strip()
        if not topic:
            from server import planner, assets as _as
            cfg = _as._brand(b.brand); n = len(videomaker.list_kits(eng, b.brand))
            topic = f"{(cfg.get('cities') or ['India'])[0]}: {planner.SERIES[n % len(planner.SERIES)]}"
        w = getattr(app.state, "writer", None)
        return videomaker.face_kit(eng, b.brand, BNAME[b.brand], topic[:200], writer=w if callable(w) else None)

    @app.get("/face-kit")
    def kits(brand: str, u=Depends(need("read"))):
        return videomaker.list_kits(eng, brand)

    class Attach(BaseModel):
        asset_id: int

    @app.post("/face-kit/{kid}/attach")
    def attach(kid: int, b: Attach, u=Depends(need("post.write"))):
        try:
            out = videomaker.attach_clip(eng, kid, b.asset_id, u["id"])
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "facekit.attach", str(kid), out)
        return out

    @app.get("/page-check")
    def page_check(brand: str, u=Depends(need("read"))):
        return pagecheck.report(eng, brand)

    @app.post("/page-check/refresh")
    def page_refresh(u=Depends(need("post.write"))):
        return {"pages_saved": pagecheck.snapshot(eng)}
    db.metadata.create_all(eng)   # tables of the routers above

    class ExplainIn(BaseModel):
        brand: str; angle: str; lang: str = "English"

    @app.post("/explainers")
    def new_explainer(b: ExplainIn, u=Depends(need("post.write"))):
        from server import explainer
        db.metadata.create_all(eng)
        try:
            out = explainer.make(eng, b.brand, b.angle, b.lang, writer=app.state.writer if callable(getattr(app.state, "writer", None)) else None)
        except LookupError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))
        with eng.begin() as c:
            audit(c, u["id"], "explainer.create", out["post_id"], {"angle": b.angle})
        return out

    @app.get("/explainers/{pid}")
    def get_explainer(pid: int, u=Depends(need("read"))):
        from server import explainer
        r = explainer.get(eng, pid)
        if not r: raise HTTPException(404, "no script for this post")
        return r

    class SwitchIn(BaseModel):
        scope: str; key: str = ""; on: bool

    @app.get("/admin/{biz}/switches")
    def get_switches(biz: str, u=Depends(need("read"))):
        with eng.connect() as c:
            return feature.list_switches(c, biz)

    @app.post("/admin/{biz}/switches")
    def put_switch(biz: str, b: SwitchIn, u=Depends(need("settings.manage"))):
        with eng.begin() as c:
            feature.set_switch(c, biz, b.scope, b.key, b.on, u["id"])
            return feature.list_switches(c, biz)

    class TestMember(BaseModel):
        role: str = "customer"; zone: str = ""

    @app.post("/admin/{biz}/test-member")
    def test_member(biz: str, b: TestMember, u=Depends(need("settings.manage"))):
        """A clearly marked test person (member test:<n>) to check flows before the apps connect."""
        from .member import mint, ROLES
        if biz not in feature.BIZ or b.role not in ROLES: raise HTTPException(422, "business dendo|nxa and role customer|driver|vendor")
        ref = f"test:{u['id']}-{b.role}"
        with eng.begin() as c:
            audit(c, u["id"], "member.test_token", f"{biz}:{ref}")
        return {"member": ref, "token": mint(biz, ref, b.role, b.zone)}

    return app


app = create_app() if os.environ.get("AUTOPILOT_SERVE") else None

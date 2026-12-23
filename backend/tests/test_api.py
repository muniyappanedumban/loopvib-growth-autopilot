from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from backend.app.main import create_app
from backend.app import db
from backend.app.worker import run_due, RetryableError

PW = "correct-horse-battery"


@pytest.fixture
def env(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'t.db'}")
    c = TestClient(app)
    assert c.post("/setup", json={"email": "owner@x.test", "password": PW}).status_code == 200
    tok = c.post("/login", json={"email": "owner@x.test", "password": PW}).json()["token"]
    return c, {"Authorization": f"Bearer {tok}"}, app.state.eng


def login_as(c, h, role):
    email = role.replace(" ", "").lower() + "@x.test"
    assert c.post("/users", json={"email": email, "password": PW, "role": role}, headers=h).status_code == 200
    return {"Authorization": "Bearer " + c.post("/login", json={"email": email, "password": PW}).json()["token"]}


def make_post(c, h):
    c.post("/accounts", json={"brand_id": "dendo", "platform_id": "instagram", "handle": "@dendo.app"}, headers=h)
    return c.post("/posts", json={"brand_id": "dendo", "title": "₹99 biryani",
                  "versions": [{"platform_id": "instagram", "caption": "Pasikudha?"}]}, headers=h).json()["id"]


def test_setup_only_once_and_login_errors(env):
    c, h, _ = env
    assert c.post("/setup", json={"email": "b@x.test", "password": PW}).status_code == 409
    assert c.post("/login", json={"email": "owner@x.test", "password": "nope-nope-nope"}).status_code == 401
    assert c.get("/settings").status_code == 401


def test_seed_is_honest(env):
    c, h, _ = env
    p = {x["id"]: x for x in c.get("/platforms", headers=h).json()}
    assert p["tiktok"]["india_ok"] is False and p["x"]["cost_class"] == "PAID ACCESS"
    assert all(x["enabled"] is False for x in p.values())
    s = c.get("/settings", headers=h).json()
    assert s["zero_cost_mode"] is True and s["emergency_stop"] is False


def test_tiktok_refused(env):
    c, h, _ = env
    assert c.post("/accounts", json={"brand_id": "lv", "platform_id": "tiktok", "handle": "x"}, headers=h).status_code == 400


def test_roles(env):
    c, h, _ = env
    mk = login_as(c, h, "Marketing")
    pid = make_post(c, mk)
    assert c.post(f"/posts/{pid}/approve", headers=mk).status_code == 403
    assert c.post(f"/posts/{pid}/approve", headers=h).status_code == 200
    assert c.post("/users", json={"email": "s@x.test", "password": PW, "role": "Super Admin"}, headers=h).status_code == 400


def test_schedule_needs_approval_and_is_idempotent(env):
    c, h, _ = env
    pid = make_post(c, h)
    t = (datetime.utcnow() + timedelta(hours=1)).isoformat()
    assert c.post(f"/posts/{pid}/schedule", json={"run_at": t}, headers=h).status_code == 409
    c.post(f"/posts/{pid}/approve", headers=h)
    assert c.post(f"/posts/{pid}/schedule", json={"run_at": t}, headers=h).json()["jobs_created"] == 1
    c.post(f"/posts/{pid}/approve", headers=h)
    # second schedule creates nothing new
    with env[2].begin() as x:
        x.execute(db.posts.update().values(status="approved"))
    assert c.post(f"/posts/{pid}/schedule", json={"run_at": t}, headers=h).json()["jobs_created"] == 0


def test_money_blocked_by_zero_cost_and_only_super_admin(env):
    c, h, _ = env
    aid = c.post("/ad-budget/request", json={"campaign_id": 1, "amount_inr": 500}, headers=h).json()["approval_id"]
    assert c.post(f"/ad-budget/{aid}/approve", headers=h).status_code == 423
    adm = login_as(c, h, "Admin")
    assert c.post("/zero-cost-mode", json={"on": False}, headers=adm).status_code == 403
    c.post("/zero-cost-mode", json={"on": False}, headers=h)
    assert c.post(f"/ad-budget/{aid}/approve", headers=adm).status_code == 403
    assert c.post(f"/ad-budget/{aid}/approve", headers=h).status_code == 200


def _scheduled(env):
    c, h, eng = env
    pid = make_post(c, h)
    c.post(f"/posts/{pid}/approve", headers=h)
    c.post(f"/posts/{pid}/schedule", json={"run_at": datetime.utcnow().isoformat()}, headers=h)
    return eng


def test_worker_publishes_once(env):
    eng = _scheduled(env)
    calls = []
    out = run_due(eng, lambda j: calls.append(j) or {"external_id": "IG1", "url": "https://x"},
                  now=datetime.utcnow() + timedelta(seconds=1))
    assert out[0][1] == "published" and len(calls) == 1
    assert run_due(eng, lambda j: calls.append(j), now=datetime.utcnow() + timedelta(seconds=2)) == []


def test_worker_retries_then_fails(env):
    eng = _scheduled(env)
    def bad(j): raise RetryableError("rate limited")
    later = datetime.utcnow() + timedelta(seconds=1)
    assert run_due(eng, bad, now=later)[0][1] == "scheduled"
    run_due(eng, bad, now=later)
    assert run_due(eng, bad, now=later)[0][1] == "failed"


def test_emergency_stop_pauses_everything(env):
    c, h, eng = env
    _scheduled(env)
    sup = login_as(c, h, "Support")
    assert c.post("/emergency-stop", json={"on": True}, headers=sup).status_code == 403
    assert c.post("/emergency-stop", json={"on": True}, headers=h).status_code == 200
    with eng.connect() as x:
        assert x.execute(select(db.publishing_jobs.c.status)).scalar() == "paused"
    assert run_due(eng, lambda j: {"external_id": "z"}) == []


def test_audit_records_and_role_gate(env):
    c, h, _ = env
    make_post(c, h)
    acts = [a["action"] for a in c.get("/audit", headers=h).json()]
    assert "post.create" in acts and "login" in acts
    mk = login_as(c, h, "Marketing")
    assert c.get("/audit", headers=mk).status_code == 403


def test_list_endpoints(env):
    c, h, _ = env
    pid = make_post(c, h)
    posts = c.get("/posts", headers=h).json()
    assert posts[0]["id"] == pid and posts[0]["versions"][0]["platform_id"] == "instagram"
    assert c.get("/posts?status=approved", headers=h).json() == []
    ap = c.get("/approvals", headers=h).json(); assert ap[0]["kind"] == "post" and ap[0]["ref_id"] == pid
    assert c.get("/me", headers=h).json()["role"] == "Super Admin"
    assert any(u["email"] == "owner@x.test" for u in c.get("/users", headers=h).json())
    a = login_as(c, h, "Analyst")
    assert c.get("/users", headers=a).status_code == 403
    assert c.get("/posts", headers=a).status_code == 200
    assert "post.approve" not in c.get("/me", headers=a).json()["can"]
    assert c.get("/posts").status_code == 401


def test_admin_page_served(env):
    c, _, _ = env
    r = c.get("/")
    assert r.status_code == 200 and "LoopVib Autopilot" in r.text and r.headers["x-frame-options"] == "DENY"


def test_reject(env):
    c, h, _ = env
    pid = make_post(c, h)
    assert c.post(f"/posts/{pid}/reject", headers=h).json()["status"] == "rejected"
    assert c.post(f"/posts/{pid}/reject", headers=h).status_code == 409
    m = login_as(c, h, "Marketing")
    pid2 = c.post("/posts", json={"brand_id": "dendo", "title": "t2", "versions": [{"platform_id": "instagram", "caption": "x"}]}, headers=h).json()["id"]
    assert c.post(f"/posts/{pid2}/reject", headers=m).status_code == 403


def test_jobs_list_and_cancel(env):
    c, h, _ = env
    pid = make_post(c, h); c.post(f"/posts/{pid}/approve", headers=h)
    c.post(f"/posts/{pid}/schedule", json={"run_at": "2030-01-01T10:00:00"}, headers=h)
    jobs = c.get("/jobs?status=scheduled", headers=h).json(); assert len(jobs) == 1
    jid = jobs[0]["id"]
    assert c.post(f"/jobs/{jid}/cancel", headers=login_as(c, h, "Analyst")).status_code == 403
    assert c.post(f"/jobs/{jid}/cancel", headers=h).json()["status"] == "cancelled"
    assert c.post(f"/jobs/{jid}/cancel", headers=h).status_code == 409
    assert c.get("/jobs?status=scheduled", headers=h).json() == []


def test_suspend_reactivate(env):
    c, h, _ = env
    s = login_as(c, h, "Support")
    sid = next(u["id"] for u in c.get("/users", headers=h).json() if u["role"] == "Support")
    assert c.get("/posts", headers=s).status_code == 200
    assert c.post(f"/users/{sid}/suspend", headers=h).json()["active"] is False
    assert c.get("/posts", headers=s).status_code == 401           # sessions ended
    assert c.post("/login", json={"email": "support@x.test", "password": PW}).status_code in (401, 403)
    assert c.post(f"/users/{sid}/reactivate", headers=h).json()["active"] is True
    assert c.post("/login", json={"email": "support@x.test", "password": PW}).status_code == 200
    owner = next(u["id"] for u in c.get("/users", headers=h).json() if u["role"] == "Super Admin")
    assert c.post(f"/users/{owner}/suspend", headers=h).status_code == 409   # last active Super Admin
    a = login_as(c, h, "Admin")
    assert c.post(f"/users/{owner}/suspend", headers=a).status_code in (403, 409)


def test_logout(env):
    c, h, _ = env
    assert c.post("/logout", headers=h).json()["ok"] is True
    assert c.get("/posts", headers=h).status_code == 401


def test_duplicate_account_is_409(env):
    c, h, _ = env
    b = {"brand_id": "dendo", "platform_id": "telegram", "handle": "@d"}
    assert c.post("/accounts", json=b, headers=h).status_code == 200
    assert c.post("/accounts", json=b, headers=h).status_code == 409


def test_login_throttle(env):
    c, _, _ = env
    for _ in range(5):
        assert c.post("/login", json={"email": "owner@x.test", "password": "wrong-wrong-wrong"}).status_code == 401
    assert c.post("/login", json={"email": "owner@x.test", "password": PW}).status_code == 429


def test_reports_daily_csv(env):
    c, h, third = env
    eng = getattr(third, "state", None) and third.state.eng or third
    from sqlalchemy import update as _u
    from datetime import datetime as _dt, timedelta as _td
    pid = make_post(c, h); c.post(f"/posts/{pid}/approve", headers=h)
    c.post(f"/posts/{pid}/schedule", json={"run_at": "2030-01-01T10:00:00"}, headers=h)
    jid = c.get("/jobs", headers=h).json()[0]["id"]
    with eng.begin() as k:
        k.execute(_u(db.publishing_jobs).values(run_at=_dt.utcnow() - _td(hours=2), status="posted"))
        k.execute(db.analytics_snapshots.insert(), [{"job_id": jid, "metric": "views", "value": 5, "source": "t", "at": _dt.utcnow() - _td(hours=1)},
                                                    {"job_id": jid, "metric": "views", "value": 9, "source": "t", "at": _dt.utcnow()}])
    r = c.get("/reports?period=daily", headers=h).json()
    assert r["rows"][0]["posted"] == 1 and r["rows"][0]["metrics"] == {"views": 9}
    csv_ = c.get("/reports?period=daily&fmt=csv", headers=h)
    assert csv_.headers["content-type"].startswith("text/csv") and csv_.text.splitlines()[0].endswith("views")
    assert c.get("/reports?period=yearly", headers=h).status_code == 422


def test_setup_status_and_token(tmp_path):
    from fastapi.testclient import TestClient
    from backend.app.main import create_app
    c = TestClient(create_app(f"sqlite:///{tmp_path}/s.db"))
    assert c.get("/setup-status").json() == {"needed": True}
    r = c.post("/setup", json={"email": "o@x.test", "password": "a-long-password-1"}).json()
    assert c.get("/me", headers={"Authorization": f"Bearer {r['token']}"}).status_code == 200
    assert c.get("/setup-status").json() == {"needed": False}


def test_session_policy_hours_and_device_limit(tmp_path):
    from fastapi.testclient import TestClient
    from backend.app.main import create_app
    c = TestClient(create_app(f"sqlite:///{tmp_path}/p.db"))
    pw = "a-long-password-1"
    t0 = c.post("/setup", json={"email": "o@x.test", "password": pw}).json()["token"]
    h = {"Authorization": f"Bearer {t0}"}
    assert c.get("/session-policy", headers=h).json() == {"session_hours": 6, "idle_hours": 6, "max_devices": 3}
    assert c.post("/session-policy", headers=h, json={"session_hours": 6, "idle_hours": 6, "max_devices": 99}).status_code == 400
    assert c.post("/session-policy", headers=h, json={"session_hours": 6, "idle_hours": 6, "max_devices": 2}).status_code == 200
    toks = [c.post("/login", json={"email": "o@x.test", "password": pw}).json()["token"] for _ in range(2)]
    assert c.get("/me", headers=h).status_code == 401           # oldest device signed out
    hh = {"Authorization": f"Bearer {toks[-1]}"}
    assert c.get("/my-devices", headers=hh).json() == {"signed_in": 2}
    assert c.post("/logout-all", headers=hh).status_code == 200
    assert c.get("/me", headers=hh).status_code == 401

"""One-tap campaigns: API, daily drafts, approval modes, no repeats, best hour, pause, done, never twice a day."""
import datetime, os, sys
from fastapi.testclient import TestClient
from sqlalchemy import select, func, update
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from backend.app import db
from backend.app.main import create_app
from server import planner, assets

PW = "correct-horse-battery"
NOW = datetime.datetime(2027, 1, 4, 6, 0)          # 11:30 India time, Monday; tomorrow = 5 Jan
TPL = lambda *a: assets.write(*a, llm=lambda *x: None)


def env(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'p.db'}"); eng = app.state.eng; c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    c.post("/accounts", json={"brand_id": "dendo", "platform_id": "instagram", "handle": "@d"}, headers=h)
    c.post("/accounts", json={"brand_id": "dendo", "platform_id": "telegram", "handle": "@dt"}, headers=h)
    return app, eng, c, h


def camp(c, h, **k):
    b = {"brand_id": "dendo", "days": 7, "platforms": ["instagram", "telegram"], "start": "2027-01-05", **k}
    r = c.post("/campaigns-auto", json=b, headers=h); assert r.status_code == 200, r.text; return r.json()


def count(eng, t, *w):
    with eng.connect() as k: return k.execute(select(func.count()).select_from(t).where(*w)).scalar()


def test_api_validation_and_roles(tmp_path):
    app, eng, c, h = env(tmp_path)
    assert c.post("/campaigns-auto", json={"brand_id": "dendo", "days": 10}, headers=h).status_code == 400
    assert c.post("/campaigns-auto", json={"brand_id": "dendo", "platforms": ["tiktok"]}, headers=h).status_code == 400
    assert c.post("/campaigns-auto", json={"brand_id": "dendo", "approval_mode": "yolo"}, headers=h).status_code == 400
    c.post("/users", json={"email": "m@x.test", "password": PW, "role": "Marketing"}, headers=h)
    hm = {"Authorization": "Bearer " + c.post("/login", json={"email": "m@x.test", "password": PW}).json()["token"]}
    assert c.post("/campaigns-auto", json={"brand_id": "dendo"}, headers=hm).status_code == 403
    x = camp(c, h); assert x["status"] == "running" and x["progress"]["of"] == 7


def test_each_mode_drafts_wait(tmp_path):
    app, eng, c, h = env(tmp_path); x = camp(c, h, posts_per_day=2)
    assert planner.plan(eng, NOW, writer=TPL) == {x["id"]: 2}
    assert count(eng, db.posts, db.posts.c.status == "awaiting_approval") == 2
    assert count(eng, db.post_versions) == 4 and count(eng, db.publishing_jobs) == 0
    assert planner.plan(eng, NOW + datetime.timedelta(hours=1), writer=TPL) == {}          # same day: not again
    with eng.connect() as k:
        caps = [r[0] for r in k.execute(select(db.post_versions.c.caption))]
    assert len(caps) == len(set(caps))                                                    # no repeats
    p = c.get("/campaigns-auto", headers=h).json()[0]["progress"]; assert p["posts"] == 2 and p["by_status"] == {"awaiting_approval": 2}


def test_auto_mode_needs_rule(tmp_path):
    app, eng, c, h = env(tmp_path); camp(c, h, approval_mode="auto_within_rules")
    planner.plan(eng, NOW, writer=TPL)
    assert count(eng, db.posts, db.posts.c.status == "awaiting_approval") == 1 and count(eng, db.publishing_jobs) == 0   # rule off: waits
    assert c.post("/rules/publish-best-time", json={"on": True}, headers=h).status_code == 200
    planner.plan(eng, NOW + datetime.timedelta(days=1), writer=TPL)
    assert count(eng, db.posts, db.posts.c.status == "scheduled") == 1 and count(eng, db.publishing_jobs) == 2
    with eng.connect() as k:
        hours = {(r[0] + planner.IST).hour for r in k.execute(select(db.publishing_jobs.c.run_at))}
    assert hours == {12, 19}                                                              # defaults: instagram 12, telegram 19
    assert count(eng, db.approvals, db.approvals.c.kind == "ad_budget") == 0


def test_best_hour_learned(tmp_path):
    app, eng, c, h = env(tmp_path)
    with eng.begin() as k:
        aid = k.execute(select(db.connected_accounts.c.id).where(db.connected_accounts.c.platform_id == "instagram")).scalar()
        pid = k.execute(db.posts.insert().values(brand_id="dendo", title="old", status="scheduled")).inserted_primary_key[0]
        for i, (hr, reach) in enumerate([(21, 5000), (12, 300)]):
            vid = k.execute(db.post_versions.insert().values(post_id=pid if i == 0 else k.execute(db.posts.insert().values(brand_id="dendo", title="o2", status="scheduled")).inserted_primary_key[0],
                            platform_id="instagram", caption=f"old {i}")).inserted_primary_key[0]
            jid = k.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=aid, run_at=datetime.datetime(2027, 1, 1, hr) - planner.IST,
                            status="published", idem_key=f"o{i}", external_id=f"E{i}")).inserted_primary_key[0]
            k.execute(db.analytics_snapshots.insert().values(job_id=jid, metric="reach", value=reach, source="instagram"))
        assert planner.best_hour(k, "instagram", "dendo", NOW) == 21 and planner.best_hour(k, "instagram", "dendo", NOW, slot=1) == 12
        assert planner.best_hour(k, "telegram", "dendo", NOW) == 19


def test_pause_resume_done_and_stop(tmp_path):
    app, eng, c, h = env(tmp_path); x = camp(c, h)
    assert c.post(f"/campaigns-auto/{x['id']}/pause", headers=h).json()["status"] == "paused"
    assert planner.plan(eng, NOW, writer=TPL) == {}
    assert c.post(f"/campaigns-auto/{x['id']}/pause", headers=h).status_code == 409
    c.post(f"/campaigns-auto/{x['id']}/resume", headers=h)
    c.post("/emergency-stop", json={"on": True}, headers=h)
    assert planner.plan(eng, NOW, writer=TPL) == {}
    c.post("/emergency-stop", json={"on": False}, headers=h)
    assert planner.plan(eng, NOW, writer=TPL) == {x["id"]: 1}
    assert planner.plan(eng, datetime.datetime(2027, 1, 11, 6), writer=TPL) == {}           # tomorrow (12 Jan) is past day 7 (11 Jan)
    planner.plan(eng, datetime.datetime(2027, 1, 12, 6), writer=TPL)
    assert c.get("/campaigns-auto", headers=h).json()[0]["status"] == "done"


def test_writer_failure_retries_next_hour(tmp_path):
    app, eng, c, h = env(tmp_path); x = camp(c, h)
    def boom(*a): raise RuntimeError("down")
    assert planner.plan(eng, NOW, writer=boom) == {}
    assert planner.plan(eng, NOW + datetime.timedelta(hours=1), writer=TPL) == {x["id"]: 1}


def test_segments_rotate_into_topics(tmp_path):
    app, eng, c, h = env(tmp_path)
    assert c.post("/campaigns-auto", json={"brand_id": "dendo", "days": 7, "platforms": ["instagram"], "segments": ["pilots"]}, headers=h).status_code == 400
    r = camp(c, h, posts_per_day=2, segments=["drivers", "vendors", "drivers"])
    assert r["segments"] == ["drivers", "vendors"]
    seen = []
    planner.plan(eng, NOW, lambda b, topic, *a: (seen.append(topic), TPL(b, topic, *a))[1])
    assert any("drivers who want to earn" in t for t in seen) and any("restaurants and shops" in t for t in seen)

"""insights.py with sqlite and mocked platform answers; GET /jobs/{id}/insights."""
import json, os, sys
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import select
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from backend.app import db
from backend.app.main import create_app
from server import insights
from server.adapters.base import RetryableError

PW = "correct-horse-battery"


def J(d): return (200, {}, json.dumps(d).encode())


class T:
    def __init__(self, routes): self.routes, self.calls = routes, []
    def __call__(self, method, url, data=None, headers=None, timeout=60):
        self.calls.append(url)
        for part, ans in self.routes:
            if part in url:
                if isinstance(ans, Exception): raise ans
                return ans
        return (400, {}, b'{"error":{"message":"unsupported metric"}}')


def setup(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'i.db'}"); eng = app.state.eng; c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    jobs = {}
    with eng.begin() as k:
        for i, p in enumerate(("instagram", "youtube", "linkedin", "pinterest", "threads", "telegram")):
            aid = k.execute(db.connected_accounts.insert().values(brand_id="dendo", platform_id=p, handle=f"@{p}", secret_ref=None, status="connected")).inserted_primary_key[0]
            pid = k.execute(db.posts.insert().values(brand_id="dendo", title="t", status="scheduled")).inserted_primary_key[0]
            vid = k.execute(db.post_versions.insert().values(post_id=pid, platform_id=p, caption="c")).inserted_primary_key[0]
            jobs[p] = k.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=aid, run_at=datetime.utcnow(), status="published",
                                idem_key=f"k{i}", external_id=f"E{i}", external_url=f"https://x/{p}")).inserted_primary_key[0]
    return app, eng, c, h, jobs


ROUTES = [
    ("E0/insights?metric=reach", J({"data": [{"name": "reach", "values": [{"value": 1200}]}]})),
    ("E0/insights?metric=saved", J({"data": [{"name": "saved", "total_value": {"value": 31}}]})),
    ("oauth2", J({"access_token": "A"})),
    ("youtube/v3/videos", J({"items": [{"statistics": {"viewCount": "5400", "likeCount": "210", "commentCount": "12"}}]})),
    ("organizationalEntityShareStatistics", J({"elements": [{"totalShareStatistics": {"impressionCount": 900, "clickCount": 40, "shareCount": 3}}]})),
    ("pins/E3/analytics", J({"all": {"summary_metrics": {"IMPRESSION": 700, "SAVE": 15, "PIN_CLICK": None}}})),
    ("E4/insights?metric=views", RetryableError("timeout")),
]


def test_sync_stores_real_values_only(tmp_path):
    app, eng, c, h, jobs = setup(tmp_path)
    got = insights.sync(eng, secrets=lambda n: {"meta_token": "m", "linkedin_org_urn": "urn:li:organization:1"}, transport=T(ROUTES))
    assert got[jobs["instagram"]] == 2 and got[jobs["youtube"]] == 3 and got[jobs["linkedin"]] == 3 and got[jobs["pinterest"]] == 2
    assert jobs["threads"] not in got and jobs["telegram"] not in got          # error skipped, no insights API
    with eng.connect() as k:
        rows = k.execute(select(db.analytics_snapshots)).mappings().all()
    assert all(r["value"] != 0 for r in rows)
    ig = {r["metric"]: r["value"] for r in rows if r["job_id"] == jobs["instagram"]}
    assert ig == {"reach": 1200, "saved": 31}                                   # views, shares… refused: not stored as 0
    pin = {r["metric"] for r in rows if r["job_id"] == jobs["pinterest"]}; assert pin == {"impression", "save"}


def test_endpoint_timeline(tmp_path):
    app, eng, c, h, jobs = setup(tmp_path)
    sec = lambda n: {"meta_token": "m"}
    insights.sync(eng, secrets=sec, transport=T(ROUTES), now=datetime.utcnow() - timedelta(hours=6))
    r2 = [("E0/insights?metric=reach", J({"data": [{"name": "reach", "values": [{"value": 2500}]}]}))]
    insights.sync(eng, secrets=sec, transport=T(r2))
    d = c.get(f"/jobs/{jobs['instagram']}/insights", headers=h).json()
    assert [p["value"] for p in d["series"]["reach"]] == [1200, 2500] and d["latest"]["reach"] == 2500 and d["source"] == "instagram"
    assert d["series"]["saved"][0]["value"] == 31 and len(d["series"]["saved"]) == 1
    e = c.get(f"/jobs/{jobs['telegram']}/insights", headers=h).json(); assert e["series"] == {} and e["source"] is None
    assert c.get("/jobs/9999/insights", headers=h).status_code == 404
    assert c.get(f"/jobs/{jobs['instagram']}/insights").status_code == 401


def test_secret_loaded_once_per_name(tmp_path):
    app, eng, c, h, jobs = setup(tmp_path); asked = []
    insights.sync(eng, secrets=lambda n: asked.append(n) or {}, transport=T([]))
    assert asked == ["marketing-autopilot/dendo"]

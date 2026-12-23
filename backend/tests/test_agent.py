from fastapi.testclient import TestClient
from sqlalchemy import select
from backend.app.main import create_app
from backend.app import agent, db

PW = "correct-horse-battery"


def setup(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'a.db'}")
    app.include_router(agent.router(app.state.eng))
    c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    return c, h, app.state.eng


def test_parse():
    assert agent.parse("Create a NexaRide Coimbatore post today")["brand"] == "nxa"
    assert agent.parse("Prepare LoopVib marketing for next week")["days"] == 7
    assert agent.parse("Manage DENDO for the next month")["days"] == 30
    p = agent.parse("Analyse Red Taxi and Rapido, make better NexaRide post")
    assert p["kind"] == "competitor" and p["competitors"] == ["rapido", "redtaxi"]
    assert agent.parse("analyse https://loopvib.com please")["kind"] == "site_audit"


def fake_fetch(url, method="GET", timeout=15):
    body = b"<html><head><title>T</title></head><body><a href='/ok'>a</a><a href='/bad'>b</a><img src=x></body></html>"
    if method == "HEAD":
        return (404 if url.endswith("/bad") else 200), url, {}, b"", 0.1
    return 200, url, {}, body, 0.2


def test_site_audit_finds_real_issues():
    a = agent.site_audit("https://ex.test/", fetch=fake_fetch)
    t = " ".join(i["text"] for i in a["issues"])
    assert "meta description" in t and "viewport" in t and "1 broken" in t and "alt text" in t
    assert a["issues"][0]["severity"] == "high"


def test_task_runs_to_done_with_fake_tools(tmp_path):
    c, h, eng = setup(tmp_path)
    r = c.post("/agent/tasks", json={"instruction": "Analyse https://ex.test/ for LoopVib"}, headers=h).json()
    tools = {"site_audit": lambda e, url: agent.site_audit(url, fetch=fake_fetch)}
    agent.run(eng, tools)
    t = c.get(f"/agent/tasks/{r['id']}", headers=h).json()
    assert t["status"] == "done" and all(s["status"] == "done" for s in t["steps"])


def test_week_uses_campaign_runner(tmp_path):
    c, h, eng = setup(tmp_path)
    r = c.post("/agent/tasks", json={"instruction": "Prepare Dendo marketing for 7 days"}, headers=h).json()
    agent.run(eng)
    with eng.connect() as x:
        row = x.execute(select(db.campaigns_auto)).mappings().first()
    assert row["days"] == 7 and row["approval_mode"] == "each" and row["brand_id"] == "dendo"


def test_failures_retry_then_fail_and_stop_controls(tmp_path):
    c, h, eng = setup(tmp_path)
    r = c.post("/agent/tasks", json={"instruction": "check https://ex.test/"}, headers=h).json()
    def boom(e, url): raise RuntimeError("down")
    for _ in range(3):
        agent.run(eng, {"site_audit": boom})
    assert c.get(f"/agent/tasks/{r['id']}", headers=h).json()["status"] == "failed"
    r2 = c.post("/agent/tasks", json={"instruction": "report"}, headers=h).json()
    assert c.post(f"/agent/tasks/{r2['id']}/pause", headers=h).json()["status"] == "paused"
    assert agent.run(eng) == 0
    assert c.post(f"/agent/tasks/{r2['id']}/cancel", headers=h).status_code == 200
    assert c.post(f"/agent/tasks/{r2['id']}/resume", headers=h).status_code == 409


def test_emergency_stop_and_roles(tmp_path):
    c, h, eng = setup(tmp_path)
    c.post("/users", json={"email": "m@x.test", "password": PW, "role": "Marketing"}, headers=h)
    mk = {"Authorization": "Bearer " + c.post("/login", json={"email": "m@x.test", "password": PW}).json()["token"]}
    assert c.post("/agent/tasks", json={"instruction": "report"}, headers=mk).status_code == 403
    c.post("/agent/tasks", json={"instruction": "report"}, headers=h)
    c.post("/emergency-stop", json={"on": True}, headers=h)
    assert agent.run(eng) == 0
    assert c.post("/agent/agents/writer", json={"on": False}, headers=h).json()["enabled"] is False

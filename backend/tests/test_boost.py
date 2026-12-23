from datetime import date, timedelta
from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app import boost

PW = "correct-horse-battery"


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path / "m"))
    c = TestClient(create_app(f"sqlite:///{tmp_path/'x.db'}"))
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    pid = c.post("/posts", json={"brand_id": "dendo", "title": "Hot dosa in Kovai", "versions": []}, headers=h).json()["id"]
    c.post(f"/posts/{pid}/approve", headers=h)
    return c, h, pid


def ask(pid, **kw):
    return {"brand": "dendo", "post_id": pid, "platform": "meta", "goal": "installs", "city": "Coimbatore",
            "daily_inr": 100, "days": 5, "start": str(date.today() + timedelta(days=1))} | kw


def test_caps_and_targeting(tmp_path, monkeypatch):
    c, h, pid = setup(tmp_path, monkeypatch)
    assert c.post("/boost", json=ask(pid), headers=h).status_code == 409                       # no caps yet
    c.post("/boost/cap", json={"brand": "dendo", "month_cap_inr": 600}, headers=h)
    c.post("/boost/cap", json={"brand": "overall", "month_cap_inr": 1000}, headers=h)
    assert "after New Year" in c.post("/boost", json=ask(pid, city="Bengaluru"), headers=h).json()["detail"]
    assert c.post("/boost", json=ask(pid, city="Madurai"), headers=h).status_code == 422
    assert c.post("/boost", json=ask(pid, age_min=16), headers=h).status_code == 422
    assert c.post("/boost", json=ask(pid, interests="religion"), headers=h).status_code == 422
    r = c.post("/boost", json=ask(pid), headers=h)
    assert r.status_code == 200 and r.json()["total_inr"] == 500 and r.json()["status"] == "pending"
    assert "cap" in c.post("/boost", json=ask(pid), headers=h).json()["detail"]                 # 1000 > 600
    s = c.get("/boost?brand=dendo", headers=h).json()
    assert s["used"]["dendo"] == 500 and s["results"] == [] and s["results_note"] == "No ads run yet." and s["zero_cost_mode"]
    assert any(k.startswith("boost.cap80.dendo") for k in boost.findings(c.app.state.eng))


def test_zero_cost_super_admin_and_no_fake_launch(tmp_path, monkeypatch):
    c, h, pid = setup(tmp_path, monkeypatch)
    c.post("/boost/cap", json={"brand": "dendo", "month_cap_inr": 5000}, headers=h)
    c.post("/boost/cap", json={"brand": "overall", "month_cap_inr": 5000}, headers=h)
    bid = c.post("/boost", json=ask(pid), headers=h).json()["id"]
    assert c.post(f"/boost/{bid}/approve", json={"comment": "ok"}, headers=h).status_code == 423   # zero-cost on
    c.post("/zero-cost-mode", json={"on": False}, headers=h)
    # a Manager cannot approve money
    c.post("/users", json={"email": "m@x.test", "password": PW, "role": "Manager"}, headers=h)
    hm = {"Authorization": "Bearer " + c.post("/login", json={"email": "m@x.test", "password": PW}).json().get("token", "")}
    assert c.post(f"/boost/{bid}/approve", json={}, headers=hm).status_code in (401, 403)
    r = c.post(f"/boost/{bid}/approve", json={"comment": "go"}, headers=h).json()
    assert r["status"] == "approved_waiting_account" and r["comment"] == "go"
    monkeypatch.setattr(boost, "_has_keys", lambda b, p: False)
    assert c.post(f"/boost/{bid}/launch", headers=h).json()["detail"] == "Ready, connect the ad account in Settings"
    monkeypatch.setattr(boost, "_has_keys", lambda b, p: True)
    assert c.post(f"/boost/{bid}/launch", headers=h).status_code == 501                           # never a fake launch
    assert c.post(f"/boost/{bid}/pause", headers=h).json()["status"] == "paused"
    assert c.post(f"/boost/{bid}/resume", headers=h).json()["status"] == "approved_waiting_account"
    assert c.post(f"/boost/{bid}/stop", headers=h).json()["status"] == "stopped"

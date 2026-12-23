from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app import ops, db

PW = "correct-horse-battery"


def setup(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'o.db'}")
    app.include_router(ops.router(app.state.eng))
    c = TestClient(app)
    tok = c.post("/setup", json={"email": "o@x.test", "password": PW}).json()["token"]
    return c, {"Authorization": "Bearer " + tok}, app.state.eng


def test_alerts_open_once_and_close(tmp_path):
    c, h, eng = setup(tmp_path)
    with eng.begin() as k:
        k.execute(db.settings.update().where(db.settings.c.key == "emergency_stop").values(value=True))
    assert ops.check(eng, ollama=lambda: True) == (1, 0)
    assert ops.check(eng, ollama=lambda: True) == (0, 0)          # no duplicate
    assert [a["key"] for a in c.get("/ops/alerts", headers=h).json()] == ["emergency_stop"]
    with eng.begin() as k:
        k.execute(db.settings.update().where(db.settings.c.key == "emergency_stop").values(value=False))
    assert ops.check(eng, ollama=lambda: True) == (0, 1)
    assert c.get("/ops/alerts", headers=h).json() == []
    assert ops.check(eng, ollama=lambda: False)[0] == 1           # writer down is reported


def test_memory_needs_source_and_upserts(tmp_path):
    c, h, eng = setup(tmp_path)
    assert c.get("/ops/memory").status_code == 401
    assert c.post("/ops/memory", headers=h, json={"brand": "nxa", "key": "audience", "value": "students", "source": ""}).status_code == 400
    assert c.post("/ops/memory", headers=h, json={"brand": "zzz", "key": "a", "value": "b", "source": "owner"}).status_code == 400
    for v in ("students", "students and office staff"):
        assert c.post("/ops/memory", headers=h, json={"brand": "nxa", "key": "audience", "value": v, "source": "owner chat"}).status_code == 200
    m = c.get("/ops/memory?brand=nxa", headers=h).json()
    assert len(m) == 1 and m[0]["value"] == "students and office staff"
    assert c.delete(f"/ops/memory/{m[0]['id']}", headers=h).status_code == 200

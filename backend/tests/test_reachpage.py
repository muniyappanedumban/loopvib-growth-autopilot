from datetime import date, datetime, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import select
from backend.app.main import create_app
from backend.app import reachpage, db
from server import planner

PW = "correct-horse-battery"


def setup(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'r.db'}")
    app.include_router(reachpage.router(app.state.eng))
    c = TestClient(app)
    tok = c.post("/setup", json={"email": "o@x.test", "password": PW}).json()["token"]
    return c, {"Authorization": "Bearer " + tok}, app.state.eng


def test_start_once_stop_resume(tmp_path):
    c, h, e = setup(tmp_path)
    assert c.get("/reach").status_code == 401
    r = c.post("/reach/start", headers=h, json={"auto": True}).json()
    assert len(r["created"]) == 7 and r["on"] and r["auto"] and r["needs_you"]
    assert c.post("/reach/start", headers=h, json={"auto": True}).json()["created"] == []      # never twice
    assert c.post("/reach/stop", headers=h).json()["on"] is False
    r = c.post("/reach/start", headers=h, json={"auto": False}).json()
    assert r["created"] == [] and len(r["campaigns"]) == 7 and {x["mode"] for x in r["campaigns"]} == {"each"}


def test_city_page_mentions_only_live_brands():
    topics = [planner.city_topic("dpi", n, date(2026, 12, 23)) for n in range(40)]
    assert any("Dendo" in t for t in topics) and not any("NXA" in t for t in topics)
    assert sum("mention naturally" in t for t in topics) == 10
    assert any("NXA Ride" in planner.city_topic("kovai", n, date(2026, 12, 23)) for n in range(40))


def test_planner_writes_city_and_series_drafts(tmp_path):
    c, h, e = setup(tmp_path)
    c.post("/reach/start", headers=h, json={"auto": False})
    seen = []
    def writer(brand, topic, city, lang, goal, offer):
        seen.append((brand, topic))
        return {"posts": {k: f"{topic} in {city}? Send this to a friend 👇 What do you think?\n#a #b #c"
                          for k in ("Instagram", "Facebook", "YouTube Shorts", "Threads", "Telegram")}}
    planner.plan(e, writer=writer)
    brands = {b for b, _ in seen}
    assert {"kovai", "dpi", "dendo", "nxa", "lv"} <= brands
    assert any("episode" in t for b, t in seen if b == "dendo")


def test_youtube_long_only_on_saturday():
    from datetime import date
    assert "YouTube explainer" in planner.youtube_topic({"name": "Coimbatore city page"}, 0, "Coimbatore")
    assert planner._plan_one(None, {"goal": "YouTube series", "brand_id": "kovai", "cities": ["Coimbatore"], "langs": [], "made": 0,
                                    "posts_per_day": 1, "id": 1, "platforms": ["youtube"]}, date(2026, 12, 21), None, None, False) == 0

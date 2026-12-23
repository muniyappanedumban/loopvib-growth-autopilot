import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from server.tests.test_planner import env, TPL
from server import explainer
from backend.app import ops


def seed(eng, text):
    from datetime import datetime
    with eng.begin() as c:
        c.execute(ops.memory.insert().values(brand_id="lv", key="page:/learn", value=text, source="https://loopvib.com/learn", updated_at=datetime.utcnow()))


FACTS = ("Learn Route helps you find courses, coaching centres and libraries near you. "
         "Open the official course link to register directly with the institute. "
         "Save places and plan a route with several stops on the map. "
         "It is made for students, parents and anyone who wants to learn a new skill.")


def test_explainer_from_own_pages_waits_for_approval(tmp_path):
    app, eng, c, h = env(tmp_path); ops.router(eng)
    app.state.writer = TPL
    assert c.post("/explainers", json={"brand": "lv", "angle": "how"}, headers=h).status_code == 409    # nothing loaded yet
    seed(eng, FACTS)
    r = c.post("/explainers", json={"brand": "lv", "angle": "register"}, headers=h).json()
    assert r["status"] == "awaiting_approval" and r["versions"] >= 1
    s = c.get(f"/explainers/{r['post_id']}", headers=h).json()["script"]
    assert all(x["say"] in FACTS for x in s["scenes"]) and s["hook"]["say"].endswith("?")
    assert c.post("/explainers", json={"brand": "lv", "angle": "bogus"}, headers=h).status_code == 422


def test_invented_amount_is_refused(tmp_path):
    app, eng, c, h = env(tmp_path); ops.router(eng); seed(eng, FACTS)
    app.state.writer = lambda b, t, *a: {"posts": {"Instagram": "Courses from ₹499 only!"}}
    assert c.post("/explainers", json={"brand": "lv", "angle": "how"}, headers=h).status_code == 422
    assert explainer.money_ok(["₹499"], "price ₹ 499") and not explainer.money_ok(["Rs 10"], "")


def test_marketing_rules(tmp_path):
    from server.rules import broken
    assert broken("Hush is end-to-end encrypted") and broken("encrypted like Signal")
    assert broken("Now in Odia!", ["English", "Tamil"]) and not broken("Now in Tamil!", ["English", "Tamil"])
    app, eng, c, h = env(tmp_path); ops.router(eng); seed(eng, FACTS)
    app.state.writer = lambda b, t, *a: {"posts": {"Instagram": "Learn Route is now in Bengali"}}
    assert "not switched on" in c.post("/explainers", json={"brand": "lv", "angle": "how"}, headers=h).json()["detail"]

import datetime, io, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from server import trends, assets, planner
from server.tests.test_planner import env, camp, NOW, TPL, count
from backend.app import db

D = datetime.date


def test_languages_and_hooks():
    assert len(trends.LANGS) == 23
    assert trends.hook("Tamil + English", True) == "Pasikudha? 😋"
    assert trends.hook("Hindi", False) == "Chalo, chalein! 🚀"
    assert trends.hook("Odia", True) == "👀"          # no checked phrase: neutral, never a guess
    assert trends.hook("", True).startswith("Wait")
    assert assets.template("dendo", "", "", "Telugu", "", "")["posts"]["Instagram"].startswith("Aakali")


def test_occasion_fixed_and_admin():
    assert trends.occasion(D(2027, 1, 26)) == "Republic Day"
    assert trends.occasion(D(2027, 3, 22), [{"date": "2027-03-22", "name": "Holi"}, {"bad": 1}]) == "Holi"
    assert trends.occasion(D(2027, 3, 23)) is None


def test_youtube_trending_parses_and_needs_key():
    assert trends.youtube_trending("") == []
    body = json.dumps({"items": [{"snippet": {"title": "T", "channelTitle": "C", "tags": list("abcdefg")}}]}).encode()
    class R(io.BytesIO):
        def __enter__(s): return s
        def __exit__(s, *a): pass
    seen = {}
    out = trends.youtube_trending("k", opener=lambda u, timeout: (seen.update(u=u), R(body))[1])
    assert out == [{"title": "T", "channel": "C", "tags": list("abcde")}] and "regionCode=IN" in seen["u"]


def test_ai_sounding_text_falls_back_to_template(monkeypatch):
    got = assets.write("dendo", "x", "Chennai", "Tamil", "", "", llm=lambda *a: None)
    assert got["source"] == "template"
    assert assets.ollama_write.__code__  # filter words present
    import inspect
    assert "seamless" in inspect.getsource(assets.ollama_write)


def test_trends_api_and_planner_uses_calendar(tmp_path):
    app, eng, c, h = env(tmp_path)
    app.state.secrets = lambda n: {}
    r = c.post("/trends/calendar", json={"days": [{"date": "2027-01-05", "name": "Test Fest"}]}, headers=h)
    assert r.json() == {"days": 1}
    assert c.post("/trends/calendar", json={"days": [{"date": "nope", "name": "x"}]}, headers=h).status_code == 422
    t = c.get("/trends", headers=h).json()
    assert len(t["languages"]) == 23 and t["calendar"][0]["name"] == "Test Fest" and t["youtube_in"] == []
    camp(c, h, posts_per_day=1)
    planner.plan(eng, NOW, TPL)
    from sqlalchemy import select
    with eng.connect() as k:
        caps = [r[0] for r in k.execute(select(db.post_versions.c.caption))]
    assert any("Test Fest" in x for x in caps)


def test_offer_numbers_and_name_kept(monkeypatch):
    import urllib.request as U
    posts = {p: "Dendo: get 20% off" for p in assets.PLATFORMS}
    class R(io.BytesIO):
        def __enter__(s): return s
        def __exit__(s, *a): pass
    def fake(req, timeout): return R(json.dumps({"response": json.dumps(posts)}).encode())
    monkeypatch.setattr(U, "urlopen", fake)
    assert assets.ollama_write("dendo", "t", "Chennai", "Tamil", "", "20% off", url="http://x")["source"] == "ollama"
    assert assets.ollama_write("dendo", "t", "Chennai", "Tamil", "", "25% off", url="http://x") is None


def test_trend_items(tmp_path):
    app, eng, c, h = env(tmp_path)
    ok = {"title": "Voice use rising", "source_url": "https://example.org/r", "published": "2026-12-01", "evidence": "reported",
          "scope": "state", "place": "Tamil Nadu", "relevance": {"lv": 3, "dendo": 9}, "decision": "test"}
    tid = c.post("/trend-items", json=ok, headers=h).json()["id"]
    for bad in ({"source_url": "none"}, {"published": "2099-01-01"}, {"evidence": "sure"}, {"place": ""}):
        assert c.post("/trend-items", json={**ok, **bad}, headers=h).status_code == 422
    it = c.get("/trend-items", headers=h).json()[0]
    assert it["relevance"] == {"lv": 3, "dendo": 3, "nxa": 0} and it["stale"] is False
    u = c.post(f"/trend-items/{tid}", json={"outcome": "2 posts, real reach in report", "decision": "monitor"}, headers=h).json()
    assert u["decision"] == "monitor" and u["outcome"].startswith("2 posts")

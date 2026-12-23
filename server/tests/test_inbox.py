"""Inbox: pull, sort, FAQ auto-reply only when the rule is on, complaints never auto-answered, replies once; API."""
import json, os, sys
from datetime import datetime
from fastapi.testclient import TestClient
from sqlalchemy import select, update
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from backend.app import db
from backend.app.main import create_app
from server import inbox
from server.adapters.base import Adapter

PW = "correct-horse-battery"
J = lambda d: (200, {}, json.dumps(d).encode())


class Rep(Adapter):
    dest = "rep"; sent = []
    def _publish(self, v): Rep.sent.append((v.reply_to, v.text)); return {"external_id": "R" + v.reply_to, "url": ""}

ADS = {p: (lambda s, st: Rep(s, store=st)) for p in ("instagram", "facebook", "threads", "youtube")}


def T(routes):
    def t(method, url, data=None, headers=None, timeout=60):
        for part, ans in routes:
            if part in url: return ans
        return (404, {}, b"{}")
    return t


IG = J({"data": [
    {"id": "c1", "text": "Coimbatore la delivery available ah? which city", "username": "a", "timestamp": "2026-12-23T10:00:00+0000"},
    {"id": "c2", "text": "Worst service, food came cold, I want a refund", "username": "b"},
    {"id": "c3", "text": "follow me for earn money http://spam.example", "username": "c"},
    {"id": "c4", "text": "Semma super taste 🔥", "username": "d"},
    {"id": "c5", "text": "hmm ok", "username": "e"}]})


def env(tmp_path):
    app = create_app(f"sqlite:///{tmp_path/'c.db'}"); eng = app.state.eng; c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    with eng.begin() as k:
        aid = k.execute(db.connected_accounts.insert().values(brand_id="dendo", platform_id="instagram", handle="@d", status="connected")).inserted_primary_key[0]
        pid = k.execute(db.posts.insert().values(brand_id="dendo", title="t", status="scheduled")).inserted_primary_key[0]
        vid = k.execute(db.post_versions.insert().values(post_id=pid, platform_id="instagram", caption="c")).inserted_primary_key[0]
        k.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=aid, run_at=datetime.utcnow(), status="published", idem_key="k", external_id="M1"))
    app.state.secrets = lambda n: {"meta_token": "m"}; app.state.adapters = ADS
    return app, eng, c, h


def rows(eng):
    with eng.connect() as k: return {r["ext_id"]: dict(r) for r in k.execute(select(db.comments)).mappings()}


def test_classify_rules():
    no = lambda t: None
    assert inbox.classify("Worst! where is my refund?", no) == "complaint"      # complaint beats question
    assert inbox.classify("dm for promo http://x", no) == "spam"
    assert inbox.classify("evlo price?", no) == "question"
    assert inbox.classify("vera level 👏", no) == "praise"
    assert inbox.classify("hmm", lambda t: "praise") == "praise" and inbox.classify("hmm", no) == "other"


def test_pull_rule_off_no_replies(tmp_path):
    app, eng, c, h = env(tmp_path); Rep.sent = []
    r = inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)
    assert r == {"new": 5, "auto_replied": 0, "escalated": 1} and Rep.sent == []
    got = rows(eng)
    assert (got["c2"]["kind"], got["c2"]["status"]) == ("complaint", "escalated")
    assert (got["c3"]["kind"], got["c3"]["status"]) == ("spam", "hidden")
    assert got["c1"]["kind"] == "question" and got["c1"]["at"] is not None
    assert inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)["new"] == 0   # stored once


def test_pull_rule_on_answers_faq_only(tmp_path):
    app, eng, c, h = env(tmp_path); Rep.sent = []
    assert c.post("/rules/reply-faq", json={"on": True}, headers=h).json() == {"rule_reply_faq": True}
    r = inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)
    assert r["auto_replied"] == 1 and [x[0] for x in Rep.sent] == ["c1"]            # city FAQ; praise had no FAQ; complaint never
    assert "Coimbatore" in Rep.sent[0][1]
    got = rows(eng); assert got["c1"]["status"] == "replied" and got["c1"]["reply_ext_id"] == "Rc1" and got["c2"]["status"] == "escalated"


def test_emergency_stop_blocks_auto(tmp_path):
    app, eng, c, h = env(tmp_path); Rep.sent = []
    c.post("/rules/reply-faq", json={"on": True}, headers=h); c.post("/emergency-stop", json={"on": True}, headers=h)
    inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)
    assert Rep.sent == []


def test_api_reply_once_escalate_roles(tmp_path):
    app, eng, c, h = env(tmp_path); Rep.sent = []
    inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)
    lst = c.get("/comments?status=escalated", headers=h).json(); assert [x["ext_id"] for x in lst] == ["c2"]
    cid = lst[0]["id"]
    sup = c.post("/users", json={"email": "s@x.test", "password": PW, "role": "Support"}, headers=h)
    hs = {"Authorization": "Bearer " + c.post("/login", json={"email": "s@x.test", "password": PW}).json()["token"]}
    r = c.post(f"/comments/{cid}/reply", json={"text": "Sorry! DM your order number."}, headers=hs)
    assert r.status_code == 200 and r.json()["status"] == "replied"
    assert c.post(f"/comments/{cid}/reply", json={"text": "again"}, headers=hs).json()["reply_text"] == "Sorry! DM your order number."
    assert len(Rep.sent) == 1                                                        # never twice
    c.post("/users", json={"email": "an@x.test", "password": PW, "role": "Analyst"}, headers=h)
    ha = {"Authorization": "Bearer " + c.post("/login", json={"email": "an@x.test", "password": PW}).json()["token"]}
    other = next(x["id"] for x in c.get("/comments?status=new", headers=h).json())
    assert c.post(f"/comments/{other}/reply", json={"text": "x"}, headers=ha).status_code == 403
    assert c.post(f"/comments/{other}/escalate", headers=hs).json()["status"] == "escalated"
    assert c.post(f"/comments/{other}/escalate", headers=hs).status_code == 409
    assert c.post("/comments/999/reply", json={"text": "x"}, headers=h).status_code == 404
    assert c.post("/rules/reply-faq", json={"on": True}, headers=hs).status_code == 403


def test_platform_failure_restores_status(tmp_path):
    app, eng, c, h = env(tmp_path)
    inbox.pull(eng, secrets=app.state.secrets, transport=T([("M1/comments", IG)]), adapters=ADS, llm=lambda t: None)
    class Bad(Adapter):
        def _publish(self, v): raise RuntimeError("platform down")
    app.state.adapters = {"instagram": lambda s, st: Bad(s)}
    cid = next(x["id"] for x in c.get("/comments?status=new", headers=h).json())
    assert c.post(f"/comments/{cid}/reply", json={"text": "hi"}, headers=h).status_code == 502
    assert next(x for x in c.get("/comments", headers=h).json() if x["id"] == cid)["status"] == "new"


def test_youtube_reply_adapter():
    from server.adapters.youtube import YouTube
    from tests.test_adapters import Fake, YT
    f = Fake(("POST", "oauth2", (200, {}, {"access_token": "A"})), ("POST", "youtube/v3/comments", (200, {}, {"id": "YR1"})))
    from adapters import Version
    assert YouTube(YT, f).publish(Version("r", "lv", "reply", "Thanks!", reply_to="C9"))["external_id"] == "YR1"
    assert json.loads(f.calls[1][2])["snippet"] == {"parentId": "C9", "textOriginal": "Thanks!"}

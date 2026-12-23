import hashlib, hmac, json, time
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app

PW = "correct-horse-battery"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path / "m")); monkeypatch.setenv("CX_KEY_DENDO", "dendo-secret-test")
    app = create_app(f"sqlite:///{tmp_path/'x.db'}"); c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    return app, c, h


def on(c, h, biz, scope, key, v=True):
    assert c.post(f"/admin/{biz}/switches", json={"scope": scope, "key": key, "on": v}, headers=h).status_code == 200


def mem(c, h, biz="dendo", role="customer", zone=""):
    return {"Authorization": "Member " + c.post(f"/admin/{biz}/test-member", json={"role": role, "zone": zone}, headers=h).json()["token"]}


def signed(c, biz, path, body, key="dendo-secret-test"):
    raw = json.dumps(body).encode()
    return c.post(path, content=raw, headers={"X-Signature": hmac.new(key.encode(), raw, hashlib.sha256).hexdigest(), "Content-Type": "application/json"})


PLACE = {"name": "Kovai Code School", "kind": "coding", "city": "Coimbatore", "lat": 11.0168, "lon": 76.9558, "course_url": "https://example.org/course", "free": True}


def test_learn_switches_enforced_on_server(env):
    app, c, h = env; m = mem(c, h)
    assert c.get("/m/dendo/learn/search", headers=m).status_code == 403        # new module ships off
    on(c, h, "dendo", "module", "learn")
    assert c.get("/m/dendo/learn/search", headers=m).json()["total"] == 0
    on(c, h, "dendo", "section", "learn.search", False)
    assert c.get("/m/dendo/learn/search", headers=m).status_code == 403
    on(c, h, "dendo", "section", "learn.search", True); on(c, h, "dendo", "zone", "learn.zone.salem", False)
    assert c.get("/m/dendo/learn/search", headers=mem(c, h, zone="Salem")).status_code == 403
    on(c, h, "*", "global", "all", False)
    assert c.get("/m/dendo/learn/search", headers=m).status_code == 403
    assert c.post("/admin/dendo/switches", json={"scope": "bogus", "key": "x", "on": True}, headers=h).status_code == 422


def test_learn_admin_flow_and_member_use(env):
    app, c, h = env; on(c, h, "dendo", "module", "learn"); m = mem(c, h)
    cat = c.post("/admin/dendo/learn/categories", json={"name": "Coding"}, headers=h).json()["id"]
    pid = c.post("/admin/dendo/learn/places", json=PLACE | {"category_id": cat}, headers=h).json()["id"]
    assert c.post("/admin/dendo/learn/places", json=PLACE, headers=h).status_code == 409            # duplicate
    assert c.post("/admin/dendo/learn/places", json=PLACE | {"name": "X", "course_url": "http://bad"}, headers=h).status_code == 422
    assert c.post("/admin/dendo/learn/places", json=PLACE | {"name": "Y", "course_url": "", "lat": 51.5, "lon": 0}, headers=h).status_code == 422
    assert c.get("/m/dendo/learn/search", headers=m).json()["total"] == 0                            # draft is hidden
    assert c.post(f"/admin/dendo/learn/places/{pid}/state", json={"featured": True}, headers=h).status_code == 409
    assert c.post(f"/admin/dendo/learn/places/{pid}/verify", json={"verified": "verified"}, headers=h).status_code == 422
    c.post(f"/admin/dendo/learn/places/{pid}/verify", json={"verified": "verified", "evidence": "called the office 23 Dec"}, headers=h)
    c.post(f"/admin/dendo/learn/places/{pid}/state", json={"status": "published", "featured": True}, headers=h)
    p2 = c.post("/admin/dendo/learn/places", json=PLACE | {"name": "Library Two", "kind": "library", "course_url": "", "lat": 11.05, "lon": 76.99}, headers=h).json()["id"]
    c.post(f"/admin/dendo/learn/places/{p2}/state", json={"status": "published"}, headers=h)
    s = c.get("/m/dendo/learn/search?q=code&lat=11.0&lon=76.9", headers=m).json()
    assert s["total"] == 1 and s["items"][0]["verified"] and "km" in s["items"][0] and "openstreetmap" in s["items"][0]["directions"]
    two = c.get("/m/dendo/learn/search", headers=m).json()["items"]
    assert [x for x in two if x["id"] == p2][0]["note"].startswith("Not verified")
    assert c.get(f"/m/dendo/learn/places/{pid}", headers=m).status_code == 200
    c.post(f"/m/dendo/learn/places/{p2}/save", json={"on": True}, headers=m)
    mine = c.get("/m/dendo/learn/mine", headers=m).json(); assert [x["id"] for x in mine["saved"]] == [p2] and mine["recent"][0]["id"] == pid
    rt = c.post("/m/dendo/learn/route", json={"place_ids": [p2, pid], "start_lat": 11.0, "start_lon": 76.95}, headers=m).json()
    assert [x["id"] for x in rt["stops"]] == [pid, p2] and rt["directions"].count(";") == 2
    assert c.post(f"/m/dendo/learn/places/{pid}/report", json={"text": "phone number is wrong"}, headers=m).status_code == 200
    assert c.get("/admin/dendo/learn/reports", headers=h).json()[0]["place_id"] == pid
    on(c, h, "dendo", "category", f"learn.cat.{cat}", False)
    assert c.get(f"/m/dendo/learn/places/{pid}", headers=m).status_code == 403
    hist = c.get(f"/admin/dendo/learn/places/{pid}/history", headers=h).json(); assert len(hist) >= 3
    c.post(f"/admin/dendo/learn/places/{pid}/state", json={"status": "removed"}, headers=h)
    c.post(f"/admin/dendo/learn/places/{pid}/restore/{hist[-1]['id']}", headers=h)
    assert [x for x in c.get("/admin/dendo/learn/places", headers=h).json() if x["id"] == pid][0]["status"] == "draft"
    app.state.link_checker = lambda u: "example.org" not in u
    assert pid in c.post("/admin/dendo/learn/check-links", headers=h).json()["broken"]


def test_business_isolation(env):
    app, c, h = env
    for b in ("dendo", "nxa"): on(c, h, b, "module", "learn"); on(c, h, b, "module", "chat")
    pid = c.post("/admin/dendo/learn/places", json=PLACE, headers=h).json()["id"]
    c.post(f"/admin/dendo/learn/places/{pid}/state", json={"status": "published"}, headers=h)
    n = mem(c, h, "nxa")
    assert c.get(f"/m/nxa/learn/places/{pid}", headers=n).status_code == 404
    assert c.get("/m/nxa/learn/search", headers=n).json()["total"] == 0
    assert c.get("/m/dendo/learn/search", headers=n).status_code == 401           # a NexaRide token cannot open Dendo
    d = mem(c, h); cid = c.post("/m/dendo/chat/support", json={"subject": "Late", "text": "where is my order", "client_id": "abc12345"}, headers=d).json()["conversation_id"]
    assert c.get(f"/admin/nxa/chat/{cid}", headers=h).status_code == 404


def test_chat_end_to_end(env):
    app, c, h = env; on(c, h, "dendo", "module", "chat")
    # the business server signs: token for a real member, then an order chat with customer + driver
    assert signed(c, "dendo", "/m/dendo/token", {"member": "customer:1", "role": "customer", "ts": time.time()}, key="wrong").status_code == 401
    assert signed(c, "dendo", "/m/dendo/token", {"member": "customer:1", "role": "customer", "ts": time.time() - 999}).status_code == 401
    cu = {"Authorization": "Member " + signed(c, "dendo", "/m/dendo/token", {"member": "customer:1", "role": "customer", "ts": time.time()}).json()["token"]}
    dr = {"Authorization": "Member " + signed(c, "dendo", "/m/dendo/token", {"member": "driver:9", "role": "driver", "ts": time.time()}).json()["token"]}
    other = {"Authorization": "Member " + signed(c, "dendo", "/m/dendo/token", {"member": "customer:2", "role": "customer", "ts": time.time()}).json()["token"]}
    assert signed(c, "nxa", "/m/nxa/token", {"member": "customer:1", "role": "customer", "ts": time.time()}).status_code == 503   # NexaRide not connected
    cid = signed(c, "dendo", "/m/dendo/chat/link", {"kind": "order", "ref": "D-100", "ts": time.time(),
                 "members": [{"member": "customer:1", "role": "customer"}, {"member": "driver:9", "role": "driver"}]}).json()["conversation_id"]
    m1 = c.post(f"/m/dendo/chat/{cid}/messages", json={"text": "call me on 98765 43210", "client_id": "c1-000001"}, headers=cu).json()
    again = c.post(f"/m/dendo/chat/{cid}/messages", json={"text": "call me on 98765 43210", "client_id": "c1-000001"}, headers=cu).json()
    assert again["id"] == m1["id"] and "[number hidden]" in m1["body"]                                          # stored once, number hidden
    assert c.get("/m/dendo/chat", headers=dr).json()[0]["unread"] == 1
    got = c.get(f"/m/dendo/chat/{cid}/messages", headers=dr).json(); assert got["messages"][0]["body"].endswith("[number hidden]")
    assert c.get("/m/dendo/chat", headers=dr).json()[0]["unread"] == 0
    assert c.get(f"/m/dendo/chat/{cid}/messages", headers=other).status_code == 404                              # not a member
    assert c.post(f"/m/dendo/chat/{cid}/messages", json={"text": "hi", "client_id": "x1-000001"}, headers=other).status_code == 404
    assert c.get(f"/m/dendo/chat/{cid}/messages?after={m1['id']}", headers=cu).json()["read_by_others_up_to"] >= m1["id"]
    # attachments: type checked, members only
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 50
    assert c.post(f"/m/dendo/chat/{cid}/attach?filename=a.png&client_id=f1-000001", content=png, headers=cu).status_code == 200
    assert c.post(f"/m/dendo/chat/{cid}/attach?filename=a.png&client_id=f2-000001", content=b"MZ evil", headers=cu).status_code == 415
    mid = c.get(f"/m/dendo/chat/{cid}/messages", headers=dr).json()["messages"][-1]["id"]
    assert c.get(f"/m/dendo/chat/{cid}/messages/{mid}/file", headers=dr).content == png
    assert c.get(f"/m/dendo/chat/{cid}/messages/{mid}/file", headers=other).status_code == 404
    on(c, h, "dendo", "section", "chat.attachments", False)
    assert c.post(f"/m/dendo/chat/{cid}/attach?filename=b.png&client_id=f3-000001", content=png, headers=cu).status_code == 403
    # delete own only, report + block
    assert c.post(f"/m/dendo/chat/{cid}/messages/{m1['id']}/delete", headers=dr).status_code == 404
    assert c.post(f"/m/dendo/chat/{cid}/messages/{m1['id']}/delete", headers=cu).status_code == 200
    assert c.post(f"/m/dendo/chat/{cid}/report", json={"reason": "rude", "block": True}, headers=cu).json()["blocked"] is True
    assert c.post(f"/m/dendo/chat/{cid}/messages", json={"text": "hey", "client_id": "d1-000001"}, headers=dr).status_code == 403
    # staff side: sees the real text, every opening logged, assign/resolve, templates
    s = c.get(f"/admin/dendo/chat/{cid}", headers=h).json(); assert s["conversation"]["status"] == "escalated"
    sup = c.post("/m/dendo/chat/support", json={"subject": "Refund", "text": "my number 9876543210", "client_id": "s1-000001"}, headers=other).json()["conversation_id"]
    assert "9876543210" in c.get(f"/admin/dendo/chat/{sup}", headers=h).json()["messages"][0]["body"]
    r = c.post(f"/admin/dendo/chat/{sup}/messages", json={"text": "Looking into it", "client_id": "st-000001"}, headers=h).json()
    assert r["sender"].startswith("staff:") and c.get("/admin/dendo/chat?status=assigned", headers=h).json()[0]["id"] == sup
    assert c.post(f"/admin/dendo/chat/{sup}/state", json={"status": "resolved"}, headers=h).json()["status"] == "resolved"
    c.post(f"/m/dendo/chat/{sup}/messages", json={"text": "still waiting", "client_id": "s2-000001"}, headers=other)
    assert c.get(f"/admin/dendo/chat/{sup}", headers=h).json()["conversation"]["status"] == "open"            # reopens on reply
    assert len(c.get("/admin/dendo/chat-access", headers=h).json()) >= 3
    c.post("/admin/dendo/chat-templates", json={"title": "Late order", "body": "Sorry, your order is late."}, headers=h)
    assert c.get("/admin/dendo/chat-templates", headers=h).json()[0]["title"] == "Late order"
    assert c.get("/admin/dendo/chat-stats", headers=h).json()["open"] >= 1


def test_chat_rate_limit_and_roles(env):
    app, c, h = env; on(c, h, "dendo", "module", "chat")
    from backend.app import chat; chat._rate.clear()
    m = mem(c, h); cid = c.post("/m/dendo/chat/support", json={"subject": "x", "text": "first", "client_id": "r0-000000"}, headers=m).json()["conversation_id"]
    codes = [c.post(f"/m/dendo/chat/{cid}/messages", json={"text": "x", "client_id": f"r{i}-000000"}, headers=m).status_code for i in range(1, 25)]
    assert 429 in codes
    on(c, h, "dendo", "role", "chat.role.customer", False)
    assert c.get("/m/dendo/chat", headers=m).status_code == 403
    assert c.get("/m/dendo/chat", headers={"Authorization": "Member forged.abc"}).status_code == 401

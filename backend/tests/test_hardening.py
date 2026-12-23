import threading
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import update
from backend.app.main import create_app
from backend.app import db

PW = "correct-horse-battery"


def app_client(tmp_path, monkeypatch=None, prod=False):
    if monkeypatch is not None:
        (monkeypatch.setenv if prod else monkeypatch.delenv)("AUTOPILOT_SERVE", *(["1"] if prod else []), **({} if prod else {"raising": False}))
    app = create_app(f"sqlite:///{tmp_path/'h.db'}")
    return app, TestClient(app, raise_server_exceptions=False)


def signed_in(c):
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    return {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}


def test_security_headers(tmp_path):
    _, c = app_client(tmp_path)
    for r in (c.get("/health"), c.get("/"), c.get("/posts")):
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert "fonts.googleapis.com" in r.headers["content-security-policy"] and "fonts.gstatic.com" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["strict-transport-security"].startswith("max-age=")


def test_setup_once_even_when_racing(tmp_path):
    _, c = app_client(tmp_path)
    codes = []
    def go(i): codes.append(c.post("/setup", json={"email": f"o{i}@x.test", "password": PW}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(codes).count(200) == 1 and all(x == 409 for x in codes if x != 200)
    assert c.post("/setup", json={"email": "z@x.test", "password": PW}).status_code == 409


def test_idle_timeout_slides(tmp_path):
    app, c = app_client(tmp_path); h = signed_in(c); eng = app.state.eng
    with eng.begin() as k:
        k.execute(update(db.sessions).values(expires_at=datetime.utcnow() + timedelta(minutes=1)))
    assert c.get("/me", headers=h).status_code == 200          # used: the deadline moves to +6 h (owner default)
    with eng.connect() as k:                                    # setup also opens a session: take the furthest one
        left = max(r["expires_at"] for r in k.execute(db.sessions.select()).mappings()) - datetime.utcnow()
    assert timedelta(hours=5, minutes=55) < left <= timedelta(hours=6)
    with eng.begin() as k:
        k.execute(update(db.sessions).values(expires_at=datetime.utcnow() - timedelta(seconds=1)))
    assert c.get("/me", headers=h).status_code == 401          # idle for 2 h: out


def test_absolute_limit(tmp_path):
    app, c = app_client(tmp_path); signed_in(c); eng = app.state.eng
    import hashlib, time
    old = f"{int(time.time()) - 13 * 3600}.abc"
    with eng.begin() as k:
        uid = k.execute(db.users.select()).mappings().first()["id"]
        k.execute(db.sessions.insert().values(token_hash=hashlib.sha256(old.encode()).hexdigest(), user_id=uid,
                  expires_at=datetime.utcnow() + timedelta(hours=1)))
    assert c.get("/me", headers={"Authorization": "Bearer " + old}).status_code == 401


def test_generic_errors(tmp_path):
    app, c = app_client(tmp_path)
    @app.get("/boom")
    def boom(): raise RuntimeError("secret internal detail /etc/passwd")
    r = c.get("/boom")
    assert r.status_code == 500 and "secret" not in r.text and "Traceback" not in r.text
    assert r.json()["detail"] == "Something went wrong. Try again."
    assert "Traceback" not in c.post("/login", json={"bad": 1}).text


def test_docs_hidden_in_production(tmp_path, monkeypatch):
    _, c = app_client(tmp_path, monkeypatch, prod=True)
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
    _, d = app_client(tmp_path / "dev", monkeypatch, prod=False) if (tmp_path / "dev").mkdir() is None else (None, None)
    assert d.get("/openapi.json").status_code == 200

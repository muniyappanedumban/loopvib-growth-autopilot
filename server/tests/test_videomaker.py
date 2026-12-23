import json, os, shutil
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app
from server import pagecheck

PW = "correct-horse-battery"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path / "m"))
    app = create_app(f"sqlite:///{tmp_path/'x.db'}"); c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    return app, c, h


def photo(tmp_path, name, color):
    from PIL import Image
    p = tmp_path / name; Image.new("RGB", (800, 600), color).save(p); return p


def upload(c, h, path, brand="dendo"):
    data = open(path, "rb").read()
    s = c.post("/uploads", json={"brand": brand, "filename": os.path.basename(path), "size": len(data)}, headers=h).json()
    uid = s.get("upload_id") or s.get("id")
    c.put(f"/uploads/{uid}?offset=0", content=data, headers=h)
    return c.post(f"/uploads/{uid}/finish", headers=h).json()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_photos_to_video(env, tmp_path):
    app, c, h = env
    ids = [upload(c, h, photo(tmp_path, f"p{i}.jpg", col))["id"] for i, col in enumerate(["red", "green"])]
    r = c.post("/videos/from-photos", json={"brand": "dendo", "photo_ids": ids, "lines": ["Hot food in Kovai", "Order on Dendo"],
                                            "title": "Kovai food"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "video"
    bad = c.post("/videos/from-photos", json={"brand": "dendo", "photo_ids": ids, "lines": ["Chats are end-to-end encrypted"]}, headers=h)
    assert bad.status_code == 422
    assert c.post("/videos/from-photos", json={"brand": "nxa", "photo_ids": ids}, headers=h).status_code == 422   # other brand's photos


def test_face_kit_and_attach(env, tmp_path):
    app, c, h = env
    k = c.post("/face-kit", json={"brand": "dendo"}, headers=h).json()
    assert k["status"] == "to_film" and len(k["shots"]) == 5 and k["script"] and 15 <= k["seconds"] <= 45
    assert c.get("/face-kit?brand=dendo", headers=h).json()[0]["id"] == k["id"]
    assert c.post(f"/face-kit/{k['id']}/attach", json={"asset_id": 999}, headers=h).status_code == 422


def test_page_check(env):
    app, c, h = env
    calls = []

    def t(method, url, data, headers):
        calls.append(url)
        if "graph.facebook.com" in url:
            return 200, {}, json.dumps({"followers_count": 1200, "media_count": 40}).encode()
        return 200, {}, json.dumps({"items": [{"statistics": {"subscriberCount": "310", "videoCount": "12"}}]}).encode()
    secrets = {"marketing-autopilot/dendo": {"meta_token": "x", "ig_user_id": "1", "yt_api_key": "k"}}
    n = pagecheck.snapshot(app.state.eng, load=lambda name: secrets[name] if name in secrets else (_ for _ in ()).throw(KeyError()), transport=t)
    assert n == 2 and any("forHandle=%40dendo-y4w" in u for u in calls)
    rep = c.get("/page-check?brand=dendo", headers=h).json()
    ig = [p for p in rep["pages"] if p["platform"] == "instagram"][0]
    assert ig["followers"] == 1200 and ig["handle"] == "@dendo.app" and rep["best_kind"] is None
    assert [p["followers"] for p in c.get("/page-check?brand=nxa", headers=h).json()["pages"]] == [None]   # no keys: no number

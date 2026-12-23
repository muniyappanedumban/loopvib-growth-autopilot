"""Upload (streamed, dedupe, S3 copy, probe), platform versions (FFmpeg), /write with Ollama and its fallback."""
import json, os, subprocess, sys
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from backend.app import db
from backend.app.main import create_app
from server import assets, media

PW = "correct-horse-battery"


class FakeS3:
    def __init__(self): self.up = []
    def upload_file(self, path, bucket, key, ExtraArgs=None): assert os.path.exists(path); self.up.append((bucket, key))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path / "media")); monkeypatch.setenv("MEDIA_BUCKET", "loopvib-marketing-test")
    app = create_app(f"sqlite:///{tmp_path/'a.db'}"); c = TestClient(app); app.state.s3 = FakeS3()
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    return app, c, h


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    if not media.available(): pytest.skip("ffmpeg missing")
    p = str(tmp_path_factory.mktemp("v") / "clip.mp4")
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", p], check=True, capture_output=True)
    return p


def up(c, h, path, name, brand="dendo"):
    with open(path, "rb") as f:
        return c.post(f"/assets?brand={brand}&filename={name}", content=f.read(), headers={**h, "Content-Type": "application/octet-stream"})


def test_upload_dedupe_s3_probe(env, clip):
    app, c, h = env
    r = up(c, h, clip, "clip.mp4"); assert r.status_code == 200, r.text
    a = r.json(); assert a["kind"] == "video" and a["meta"]["w"] == 640 and not a["duplicate"]
    assert a["storage_key"] == f"dendo/{a['sha256']}.mp4" and os.path.exists(os.path.join(os.environ["AUTOPILOT_MEDIA_DIR"], a["storage_key"]))
    assert app.state.s3.up == [("loopvib-marketing-test", a["storage_key"])]
    r2 = up(c, h, clip, "again.mp4").json(); assert r2["duplicate"] and r2["id"] == a["id"] and len(app.state.s3.up) == 1
    assert not [f for f in os.listdir(os.environ["AUTOPILOT_MEDIA_DIR"]) if f.endswith(".part")]


def test_upload_refusals(env, tmp_path, monkeypatch):
    app, c, h = env
    p = tmp_path / "x.exe"; p.write_bytes(b"MZ")
    assert up(c, h, str(p), "x.exe").status_code == 400
    assert up(c, h, str(p), "x.jpg", brand="nope").status_code == 404
    monkeypatch.setattr(assets, "MAX_BYTES", 10)
    big = tmp_path / "b.jpg"; big.write_bytes(b"0" * 50)
    assert up(c, h, str(big), "b.jpg").status_code == 413
    a = c.post("/users", json={"email": "an@x.test", "password": PW, "role": "Analyst"}, headers=h)
    ha = {"Authorization": "Bearer " + c.post("/login", json={"email": "an@x.test", "password": PW}).json()["token"]}
    assert up(c, ha, str(big), "b.jpg").status_code == 403


def test_versions_and_link(env, clip):
    app, c, h = env
    aid = up(c, h, clip, "clip.mp4").json()["id"]
    pid = c.post("/posts", json={"brand_id": "dendo", "title": "t", "versions": [{"platform_id": "instagram", "caption": "a"}, {"platform_id": "youtube", "caption": "b"},
                 {"platform_id": "telegram", "caption": "c"}]}, headers=h).json()["id"]
    r = c.post(f"/assets/{aid}/versions", json={"platforms": ["instagram", "youtube", "telegram", "loopvib"], "post_id": pid}, headers=h).json()["versions"]
    assert r["telegram"] == aid and r["instagram"] == r["loopvib"] != aid and r["youtube"] not in (aid, r["instagram"])
    with app.state.eng.connect() as k:
        ig = k.execute(select(db.content_assets).where(db.content_assets.c.id == r["instagram"])).mappings().first()
        vs = {v["platform_id"]: v["asset_id"] for v in k.execute(select(db.post_versions).where(db.post_versions.c.post_id == pid)).mappings()}
    assert (ig["meta"]["w"], ig["meta"]["h"], ig["meta"]["parent"], ig["meta"]["preset"]) == (1080, 1920, aid, "reel_9x16")
    assert vs == {"instagram": r["instagram"], "youtube": r["youtube"], "telegram": aid}
    assert c.post(f"/assets/{aid}/versions", json={"platforms": ["myspace"]}, headers=h).status_code == 400
    assert c.post("/assets/999/versions", json={"platforms": ["instagram"]}, headers=h).status_code == 404


def test_write_ollama_and_fallback(env):
    app, c, h = env
    t = assets.write("dendo", "Biryani at ₹99", "Coimbatore", "Tamil + English", "More orders", "", llm=lambda *a: None)
    assert t["source"] == "template" and "Pasikudha" in t["posts"]["Instagram"] and "#Kovai" in t["posts"]["Instagram"]
    good = lambda *a: {"source": "ollama", "posts": {"Instagram": "Hot biryani now #Dendo", "Facebook": "fb", "Telegram": "tg", "LinkedIn": "li"}}
    g = assets.write("dendo", "Biryani", "Coimbatore", "English", "", "", llm=good)
    assert g["source"] == "ollama" and g["posts"]["Instagram"] == "Hot biryani now #Dendo" and "YouTube Shorts" in g["posts"]   # gaps from the template
    app.state.writer = lambda *a: assets.write(*a, llm=lambda *x: None)
    r = c.post("/write", json={"brand": "lv", "topic": "Chat with friends"}, headers=h).json()
    assert r["source"] == "template" and "LoopVib" in r["posts"]["Facebook"]
    assert c.post("/write", json={"brand": "nope"}, headers=h).status_code == 400


def test_ollama_answer_checked(monkeypatch):
    class R:
        def __init__(self, d): self.d = d
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return json.dumps({"response": json.dumps(self.d)}).encode()
    full = {p: f"{p} post #Dendo" for p in assets.PLATFORMS}
    monkeypatch.setattr(assets.urllib.request, "urlopen", lambda req, timeout=0: R(full))
    assert assets.ollama_write("dendo", "t", "c", "l", "g", "", url="http://127.0.0.1:11434")["source"] == "ollama"
    monkeypatch.setattr(assets.urllib.request, "urlopen", lambda req, timeout=0: R(dict(full, Instagram="100% guaranteed cheapest")))
    assert assets.ollama_write("dendo", "t", "c", "l", "g", "", url="http://x") is None              # promise words refused
    def down(req, timeout=0): raise OSError("refused")
    monkeypatch.setattr(assets.urllib.request, "urlopen", down)
    assert assets.ollama_write("dendo", "t", "c", "l", "g", "", url="http://x") is None

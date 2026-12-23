import os, subprocess, sys, time
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from server.tests.test_assets import env, clip, FakeS3, up, PW   # noqa: F401
from server import library


class VerifyS3(FakeS3):
    def __init__(self, lie=False): super().__init__(); self.lie = lie; self.sizes = {}
    def upload_file(self, path, bucket, key, ExtraArgs=None): super().upload_file(path, bucket, key); self.sizes[key] = os.path.getsize(path)
    def head_object(self, Bucket, Key): return {"ContentLength": self.sizes[Key] - (1 if self.lie else 0)}


def resumable(c, h, path, name="clip.mp4", chunk=4096):
    data = open(path, "rb").read()
    uid = c.post("/uploads", json={"brand": "dendo", "filename": name, "size": len(data)}, headers=h).json()["id"]
    off = 0
    while off < len(data):
        r = c.put(f"/uploads/{uid}?offset={off}", content=data[off:off + chunk], headers={**h, "Content-Type": "application/octet-stream"})
        assert r.status_code == 200, r.text; off = r.json()["received"]
    return uid, data


def test_resumable_upload_resume_and_checks(env, clip):
    app, c, h = env; app.state.s3 = VerifyS3()
    data = open(clip, "rb").read()
    uid = c.post("/uploads", json={"brand": "dendo", "filename": "clip.mp4", "size": len(data)}, headers=h).json()["id"]
    hb = {**h, "Content-Type": "application/octet-stream"}
    assert c.put(f"/uploads/{uid}?offset=0", content=data[:5000], headers=hb).json()["received"] == 5000
    r = c.put(f"/uploads/{uid}?offset=0", content=data[:5000], headers=hb)          # repeat after a dropped reply
    assert r.status_code == 409 and r.json()["detail"]["received"] == 5000
    assert c.post(f"/uploads/{uid}/finish", headers=h).status_code == 409             # not complete yet
    assert c.get(f"/uploads/{uid}", headers=h).json()["received"] == 5000             # page reload asks where to go on
    c.put(f"/uploads/{uid}?offset=5000", content=data[5000:], headers=hb)
    a = c.post(f"/uploads/{uid}/finish", headers=h).json()
    assert a["stored"] == "cloud-verified" and a["status"] == "ready" and a["checks"]["audio"] is True and a["checks"]["fps"] == 25
    uid2, _ = resumable(c, h, clip)
    assert c.post(f"/uploads/{uid2}/finish", headers=h).json()["duplicate"] is True


def test_cloud_not_confirmed_is_an_error(env, clip):
    app, c, h = env; app.state.s3 = VerifyS3(lie=True)
    uid, _ = resumable(c, h, clip)
    assert c.post(f"/uploads/{uid}/finish", headers=h).status_code == 502


def test_upload_refusals(env):
    app, c, h = env
    assert c.post("/uploads", json={"brand": "dendo", "filename": "x.exe", "size": 10}, headers=h).status_code == 400
    assert c.post("/uploads", json={"brand": "dendo", "filename": "x.mp4", "size": 10**10}, headers=h).status_code == 413
    assert c.post("/uploads", json={"brand": "nope", "filename": "x.mp4", "size": 10}, headers=h).status_code == 404
    assert c.get("/uploads/../../etc", headers=h).status_code == 404


def test_library_manage_review_links(env, clip):
    app, c, h = env; app.state.s3 = VerifyS3()
    uid, _ = resumable(c, h, clip); aid = c.post(f"/uploads/{uid}/finish", headers=h).json()["id"]
    e = c.post(f"/library/{aid}/edit", json={"title": "Kovai lunch", "tags": ["lunch", " ", "kovai"], "folder": "Jan", "rights": "own"}, headers=h).json()
    assert e["tags"] == ["lunch", "kovai"] and e["folder"] == "Jan"
    assert [a["id"] for a in c.get("/library?q=kovai&kind=video", headers=h).json()] == [aid]
    assert c.get("/library?q=nothing", headers=h).json() == []
    s = c.post(f"/library/{aid}/status", json={"status": "approved", "comment": "fine"}, headers=h).json()
    assert s["status"] == "approved" and s["reviews"][-1]["comment"] == "fine"
    one = c.get(f"/library/{aid}", headers=h).json()
    f = c.get(one["file"]); assert f.status_code == 200 and f.content[:12].find(b"ftyp") >= 0
    assert c.get(one["thumb"]).headers["content-type"] == "image/jpeg"
    assert c.get(one["file"].replace("sig=", "sig=0")).status_code == 403
    assert c.get(library.sign(aid, "file", ttl=-5)).status_code == 403
    r = c.post("/library/archive", json={"ids": [aid]}, headers=h).json(); assert r["done"] == [aid]
    assert c.get("/library", headers=h).json() == [] and len(c.get("/library?archived=true", headers=h).json()) == 1
    c.post("/library/archive", json={"ids": [aid], "on": False}, headers=h)
    u = c.get("/library/usage", headers=h).json()["dendo"]; assert u["files"] == 1 and u["bytes"] > 0


def test_broken_file_fails_and_cannot_be_approved(env, tmp_path):
    app, c, h = env; app.state.s3 = VerifyS3()
    p = tmp_path / "bad.mp4"; p.write_bytes(b"not a video at all" * 100)
    uid, _ = resumable(c, h, str(p), "bad.mp4")
    a = c.post(f"/uploads/{uid}/finish", headers=h).json()
    assert a["status"] == "failed" and "unreadable" in a["checks"]
    assert c.post(f"/library/{a['id']}/status", json={"status": "approved"}, headers=h).status_code == 409

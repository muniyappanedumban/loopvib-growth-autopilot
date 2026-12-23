"""dispatch.py with sqlite and mocked adapters/secrets (no network)."""
import os, sys
from datetime import datetime, timedelta
import pytest
from sqlalchemy import select
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from backend.app import db, seed
from backend.app.worker import run_due
from server.adapters import RetryableError, PermanentError
from server.adapters.base import Adapter
from server import dispatch


@pytest.fixture
def eng(tmp_path):
    e = db.make_engine(f"sqlite:///{tmp_path/'d.db'}")
    try: seed.seed(e)
    except AttributeError: pass
    with e.begin() as c:
        if not c.execute(select(db.brands.c.id).where(db.brands.c.id == "dendo")).first():
            c.execute(db.brands.insert().values(id="dendo", name="Dendo", settings={}))
        for pid in ("instagram", "telegram", "youtube"):
            if not c.execute(select(db.platforms.c.id).where(db.platforms.c.id == pid)).first():
                c.execute(db.platforms.insert().values(id=pid, name=pid, cost_class="FREE", auto_publish=True, india_ok=True, enabled=True))
        c.execute(db.platforms.update().values(enabled=True))
        c.execute(db.settings.delete().where(db.settings.c.key == "emergency_stop"))
    return e


def job(eng, platform="instagram", asset=None, secret_ref=None):
    with eng.begin() as c:
        aid = c.execute(db.connected_accounts.insert().values(brand_id="dendo", platform_id=platform, handle=f"@d{platform}{os.urandom(2).hex()}", secret_ref=secret_ref, status="connected")).inserted_primary_key[0]
        pid = c.execute(db.posts.insert().values(brand_id="dendo", title="Biryani", status="approved")).inserted_primary_key[0]
        asid = c.execute(db.content_assets.insert().values(brand_id="dendo", **asset)).inserted_primary_key[0] if asset else None
        vid = c.execute(db.post_versions.insert().values(post_id=pid, platform_id=platform, caption="Pasikudha?", asset_id=asid)).inserted_primary_key[0]
        return c.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=aid, run_at=datetime.utcnow() - timedelta(minutes=1),
                         status="scheduled", attempts=0, idem_key=f"k{vid}")).inserted_primary_key[0]


class Fake(Adapter):
    dest = "fake"; seen = []; fail = None
    def _publish(self, v):
        Fake.seen.append(v)
        if Fake.fail: raise Fake.fail
        return {"external_id": "X1", "url": "https://x/1"}


def pub(eng, names=None):
    Fake.seen, Fake.fail = [], None
    asked = []
    def secrets(name): asked.append(name); return {"t": 1}
    return dispatch.make_publish(eng, secrets=secrets, adapters={p: (lambda s, st: Fake(s, store=st)) for p in ("instagram", "telegram", "youtube")}), asked


def status(eng, jid):
    with eng.begin() as c:
        return c.execute(select(db.publishing_jobs).where(db.publishing_jobs.c.id == jid)).mappings().first()


def test_publishes_and_records(eng, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_BASE", "https://cdn.example/m")
    jid = job(eng, asset={"kind": "image", "storage_key": "a/1.jpg", "sha256": "s1", "meta": {}})
    p, asked = pub(eng)
    assert run_due(eng, p) == [(jid, "published")]
    r = status(eng, jid); assert (r["external_id"], r["external_url"]) == ("X1", "https://x/1")
    v = Fake.seen[0]; assert (v.kind, v.media, v.text, v.brand, v.title) == ("photo", ["https://cdn.example/m/a/1.jpg"], "Pasikudha?", "dendo", "Biryani")
    assert asked == ["marketing-autopilot/dendo"]


def test_secret_ref_used(eng):
    jid = job(eng, "telegram", secret_ref="marketing-autopilot/dendo-tg"); p, asked = pub(eng)
    run_due(eng, p); assert asked == ["marketing-autopilot/dendo-tg"]; assert Fake.seen[0].kind == "text"


def test_carousel_and_youtube_paths(eng, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_BASE", "https://cdn/m"); monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", "/srv/media")
    job(eng, asset={"kind": "image", "storage_key": "c/1.jpg", "sha256": "s2", "meta": {"items": ["c/1.jpg", "c/2.jpg"]}})
    job(eng, "youtube", asset={"kind": "video", "storage_key": "v/1.mp4", "sha256": "s3", "meta": {}})
    p, _ = pub(eng); run_due(eng, p)
    kinds = {v.kind: v.media for v in Fake.seen}
    assert kinds["carousel"] == ["https://cdn/m/c/1.jpg", "https://cdn/m/c/2.jpg"]; assert kinds["video"] == ["/srv/media/v/1.mp4"]


def test_retry_then_fail(eng):
    jid = job(eng); p, _ = pub(eng); Fake.fail = RetryableError("429")
    assert run_due(eng, p) == [(jid, "scheduled")]
    assert status(eng, jid)["last_error"] == "429"


def test_permanent(eng):
    jid = job(eng); p, _ = pub(eng); Fake.fail = PermanentError("bad token")
    assert run_due(eng, p) == [(jid, "failed")]


def test_no_double_post(eng):
    jid = job(eng)
    with eng.begin() as c:
        c.execute(db.publishing_jobs.update().where(db.publishing_jobs.c.id == jid).values(external_id="OLD", external_url="https://x/old"))
    p, _ = pub(eng); assert run_due(eng, p) == [(jid, "published")]
    assert Fake.seen == []; assert status(eng, jid)["external_id"] == "OLD"


def test_saved_before_worker_write(eng):
    jid = job(eng); p, _ = pub(eng)
    with eng.begin() as c: j = dict(c.execute(select(db.publishing_jobs).where(db.publishing_jobs.c.id == jid)).mappings().first())
    p(j); assert status(eng, jid)["external_id"] == "X1"


def test_disabled_platform_and_unknown(eng):
    jid = job(eng)
    with eng.begin() as c: c.execute(db.platforms.update().where(db.platforms.c.id == "instagram").values(enabled=False))
    p, _ = pub(eng); assert run_due(eng, p) == [(jid, "failed")]; assert "not enabled" in status(eng, jid)["last_error"]
    with eng.begin() as c: c.execute(db.platforms.update().where(db.platforms.c.id == "instagram").values(enabled=True))
    jid2 = job(eng)
    p2 = dispatch.make_publish(eng, secrets=lambda n: {}, adapters={})
    assert run_due(eng, p2) == [(jid2, "failed")]; assert "no adapter" in status(eng, jid2)["last_error"]

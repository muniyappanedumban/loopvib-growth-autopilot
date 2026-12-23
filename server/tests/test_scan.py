import os, types
from sqlalchemy import select
from backend.app import db
from server import scan, assets


def eng_with(tmp_path, monkeypatch, meta, kind="video"):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path))
    e = db.make_engine(f"sqlite:///{tmp_path/'s.db'}")
    from backend.app import seed; seed.seed(e) if hasattr(seed, "seed") else None
    (tmp_path / "f.mp4").write_bytes(b"x")
    with e.begin() as c:
        if not c.execute(select(db.brands.c.id).where(db.brands.c.id == "lv")).first():
            c.execute(db.brands.insert().values(id="lv", name="LoopVib"))
        c.execute(db.content_assets.insert().values(brand_id="lv", kind=kind, sha256="a" * 64, storage_key="f.mp4", meta=meta))
    return e


def meta(e):
    with e.connect() as c:
        return c.execute(select(db.content_assets.c.meta)).scalar()


def test_infected_fails_clean_becomes_ready(tmp_path, monkeypatch):
    e = eng_with(tmp_path, monkeypatch, {"status": "processing", "checks": {"audio": False}})
    scan.run_once(e, scan=lambda p: {"virus": "infected", "why": "Eicar"}, stt=lambda p: {})
    m = meta(e); assert m["status"] == "failed" and m["checks"]["virus"] == "infected"
    assert scan.run_once(e, scan=lambda p: 1/0, stt=lambda p: {})["scanned"] == 0     # not scanned twice


def test_clean_ready_then_one_transcript(tmp_path, monkeypatch):
    e = eng_with(tmp_path, monkeypatch, {"status": "processing", "checks": {"audio": True}})
    r = scan.run_once(e, scan=lambda p: {"virus": "clean"}, stt=lambda p: {"state": "done", "language": "ta", "srt": "1\n", "text": "vanakkam"})
    m = meta(e)
    assert r == {"scanned": 1, "subtitled": 1} and m["status"] == "ready" and m["language"] == "ta" and m["transcript"]["text"] == "vanakkam"


def test_missing_tools_say_not_checked(monkeypatch):
    monkeypatch.setattr(scan, "CLAMSCAN", "no-such-clamscan-x"); monkeypatch.setattr(scan, "WHISPER", "no-such-whisper-x")
    assert scan.virus_scan("/x")["virus"] == "not_checked"
    assert scan.transcribe("/x")["state"] == "not_checked"


def test_clamscan_exit_codes(monkeypatch):
    monkeypatch.setattr(scan.shutil, "which", lambda b: "/bin/" + b)
    rc = lambda code: (lambda *a, **k: types.SimpleNamespace(returncode=code, stdout="f: Eicar FOUND", stderr="db error"))
    assert scan.virus_scan("/x", run=rc(0))["virus"] == "clean"
    assert scan.virus_scan("/x", run=rc(1))["virus"] == "infected"
    assert scan.virus_scan("/x", run=rc(2))["virus"] == "not_checked"

"""Free server tools for the Video Library: ClamAV virus scan and whisper.cpp subtitles.

Runs from cron (python -m server.scan): one pass scans every library file not yet scanned, then makes
subtitles for videos with sound that have none. A file is "processing" until its scan is done (when
AUTOPILOT_SCAN=1), so it cannot be approved before; an infected file becomes "failed" and can never be approved.
If a tool is missing, the file says "not checked", never "clean".
"""
import json, os, shutil, subprocess, tempfile
from sqlalchemy import select, update
from backend.app import db
from server import assets, media

WHISPER = os.environ.get("WHISPER_BIN", "whisper-cli")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "/opt/whisper.cpp/models/ggml-base.bin")
CLAMSCAN = os.environ.get("CLAMSCAN_BIN", "clamscan")
MAX_TEXT = 20000


def enabled():
    return os.environ.get("AUTOPILOT_SCAN") == "1"


def virus_scan(path, run=subprocess.run):
    if not shutil.which(CLAMSCAN):
        return {"virus": "not_checked", "why": "ClamAV not installed"}
    try:
        r = run([CLAMSCAN, "--no-summary", "--infected", path], capture_output=True, text=True, timeout=900)
    except Exception as e:
        return {"virus": "not_checked", "why": str(e)[:120]}
    if r.returncode == 0:
        return {"virus": "clean"}
    if r.returncode == 1:
        return {"virus": "infected", "why": (r.stdout or "").strip()[:200]}
    return {"virus": "not_checked", "why": (r.stderr or "").strip()[:200]}


def transcribe(path, run=subprocess.run):
    """Spoken language + subtitles (SRT) + plain text, all on the server, free."""
    if not (shutil.which(WHISPER) and os.path.exists(WHISPER_MODEL)):
        return {"state": "not_checked", "why": "whisper.cpp not installed"}
    with tempfile.TemporaryDirectory() as t:
        wav = os.path.join(t, "a.wav"); base = os.path.join(t, "out")
        try:
            run([media.FFMPEG, "-y", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", wav], check=True, capture_output=True, timeout=900)
            r = run([WHISPER, "-m", WHISPER_MODEL, "-l", "auto", "-t", "2", "-osrt", "-oj", "-of", base, "-f", wav],
                    capture_output=True, text=True, timeout=3600)
        except Exception as e:
            return {"state": "failed", "why": str(e)[:200]}
        if r.returncode != 0 or not os.path.exists(base + ".srt"):
            return {"state": "failed", "why": (r.stderr or "")[-200:]}
        srt = open(base + ".srt", encoding="utf-8", errors="replace").read()
        lang = ""
        try:
            js = json.load(open(base + ".json", encoding="utf-8", errors="replace"))
            lang = (js.get("result") or {}).get("language", "") or ""
            text = " ".join(s.get("text", "").strip() for s in js.get("transcription", []))
        except Exception:
            text = ""
        return {"state": "done", "language": lang, "text": text[:MAX_TEXT], "srt": srt[:MAX_TEXT * 2]}


def _save(eng, aid, meta):
    with eng.begin() as c:
        c.execute(update(db.content_assets).where(db.content_assets.c.id == aid).values(meta=meta))


def run_once(eng, scan=virus_scan, stt=transcribe, limit=20):
    done = {"scanned": 0, "subtitled": 0}
    with eng.connect() as c:
        rows = [dict(r) for r in c.execute(select(db.content_assets)).mappings()]
    for r in rows:
        m = dict(r["meta"] or {})
        p = os.path.join(assets.media_dir(), r["storage_key"] or "")
        if not os.path.exists(p):
            continue
        if "virus" not in (m.get("checks") or {}) and done["scanned"] < limit:
            res = scan(p)
            m["checks"] = dict(m.get("checks") or {}, **res)
            if res["virus"] == "infected":
                m["status"] = "failed"
                m["checks"]["warnings"] = (m["checks"].get("warnings") or []) + ["virus found: file blocked"]
            elif m.get("status") == "processing" and not m["checks"].get("unreadable"):
                m["status"] = "ready"
            _save(eng, r["id"], m); done["scanned"] += 1
        if (r["kind"] == "video" and (m.get("checks") or {}).get("audio") and m.get("status") != "failed"
                and "transcript" not in m and done["subtitled"] < 1):     # one video per pass: whisper is heavy
            m["transcript"] = stt(p)
            if m["transcript"].get("language") and not m.get("language"):
                m["language"] = m["transcript"]["language"]
            _save(eng, r["id"], m); done["subtitled"] += 1
    return done


if __name__ == "__main__":
    print(run_once(db.make_engine(os.environ["AUTOPILOT_DB_URL"])))

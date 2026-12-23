"""Video Library on top of assets.py (no second store): resumable uploads, checks, metadata, review states, signed links.

Resumable upload: start(brand, filename, size) -> id; put(id, offset, bytes) appends only at the current offset;
status(id) tells a reloaded page where to continue; finish(id) hands the file to assets.save_upload (dedupe, S3 + check).
Library fields live in content_assets.meta: title, tags, folder, campaign, language, rights, attribution, status,
archived, reviews[]. Status: processing|ready|needs_review|approved|rejected|failed.
analyse(path): free FFmpeg checks: audio track, rotation, fps, codec, black frames, scene cuts, unreadable file.
Virus scan (ClamAV) and subtitles (whisper.cpp) run from cron in server/scan.py.
"""
import hashlib, hmac, json, os, re, subprocess, time, uuid
from sqlalchemy import select, update
from backend.app import db
from server import assets, media

STATUSES = ("processing", "ready", "needs_review", "approved", "rejected", "failed")
EDITABLE = ("title", "tags", "folder", "campaign", "language", "rights", "attribution")
MAX_CHUNK = 16 * 1024 * 1024


def _udir():
    d = os.path.join(assets.media_dir(), "uploads"); os.makedirs(d, exist_ok=True); return d


def _uinfo(uid):
    if not re.fullmatch(r"[0-9a-f]{32}", uid or ""):
        raise LookupError("no such upload")
    p = os.path.join(_udir(), uid + ".json")
    if not os.path.exists(p):
        raise LookupError("no such upload")
    with open(p) as f:
        return json.load(f), p


def start(brand, filename, size, user_id):
    assets._kind(filename or "")
    if not 0 < int(size) <= assets.MAX_BYTES:
        raise assets.TooBig(f"files up to {assets.MAX_BYTES // (1024 * 1024)} MB")
    uid = uuid.uuid4().hex
    info = {"id": uid, "brand": brand, "filename": os.path.basename(filename)[:200], "size": int(size), "user": user_id, "at": time.time()}
    with open(os.path.join(_udir(), uid + ".json"), "w") as f:
        json.dump(info, f)
    open(os.path.join(_udir(), uid + ".part"), "wb").close()
    return {"id": uid, "received": 0, "size": int(size)}


def status(uid):
    info, _ = _uinfo(uid)
    return {"id": uid, "received": os.path.getsize(os.path.join(_udir(), uid + ".part")), "size": info["size"], "filename": info["filename"]}


class Offset(Exception):
    def __init__(self, received): self.received = received


def put(uid, offset, data):
    info, _ = _uinfo(uid)
    part = os.path.join(_udir(), uid + ".part")
    have = os.path.getsize(part)
    if offset != have:
        raise Offset(have)
    if len(data) > MAX_CHUNK or have + len(data) > info["size"]:
        raise ValueError("chunk too big or past the declared size")
    with open(part, "ab") as f:
        f.write(data)
    return {"id": uid, "received": have + len(data), "size": info["size"]}


def finish(eng, uid, s3=None):
    info, jp = _uinfo(uid)
    part = os.path.join(_udir(), uid + ".part")
    if os.path.getsize(part) != info["size"]:
        raise Offset(os.path.getsize(part))
    with open(part, "rb") as f:
        row, created = assets.save_upload(eng, info["brand"], info["filename"], iter(lambda: f.read(1 << 20), b""), s3=s3)
    os.remove(part); os.remove(jp)
    if created:
        p = os.path.join(assets.media_dir(), row["storage_key"])
        meta = dict(row["meta"]); meta.setdefault("title", os.path.splitext(info["filename"])[0][:120])
        meta.setdefault("tags", []); meta["checks"] = analyse(p, row["kind"])
        from server import scan   # virus scan runs from cron; until then the file stays "processing" and cannot be approved
        meta["status"] = "failed" if meta["checks"].get("unreadable") else ("processing" if scan.enabled() else "ready")
        with eng.begin() as c:
            c.execute(update(db.content_assets).where(db.content_assets.c.id == row["id"]).values(meta=meta))
        row["meta"] = meta
    return row, created


def analyse(path, kind):
    out = {}
    try:
        js = json.loads(media._run([media.FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]))
    except Exception as e:
        return {"unreadable": str(e)[:200]}
    v = next((s for s in js.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in js.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        return {"unreadable": "no picture stream"}
    out["codec"] = v.get("codec_name"); out["format"] = js.get("format", {}).get("format_name", "")
    if kind == "video":
        fr = v.get("avg_frame_rate") or "0/1"
        n, d = (fr.split("/") + ["1"])[:2]
        out["fps"] = round(float(n) / float(d), 2) if float(d or 0) else 0
        out["audio"] = bool(a)
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            rot = int(sd.get("rotation", rot) or rot)
        rot = int((v.get("tags") or {}).get("rotate", rot) or rot)
        out["rotation"] = rot
        try:
            r = subprocess.run([media.FFMPEG, "-hide_banner", "-i", path, "-vf", "blackdetect=d=1:pix_th=0.10,select='gt(scene,0.4)',showinfo",
                                "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=600)
            out["black_parts"] = len(re.findall(r"black_start", r.stderr))
            out["scene_cuts"] = [round(float(t), 2) for t in re.findall(r"pts_time:([\d.]+)", r.stderr)][:200]
        except Exception as e:
            out["scan_error"] = str(e)[:120]
    warn = []
    if kind == "video" and not out.get("audio"): warn.append("no sound track")
    if out.get("black_parts"): warn.append(f"{out['black_parts']} black part(s) of 1 s or more")
    if out.get("rotation"): warn.append(f"turned {out['rotation']}°")
    out["warnings"] = warn
    return out


def row_out(r):
    m = dict(r["meta"] or {})
    return {"id": r["id"], "brand": r["brand_id"], "kind": r["kind"], "sha256": r["sha256"], "parent": m.get("parent"), "preset": m.get("preset"),
            "title": m.get("title") or m.get("name") or f"asset {r['id']}", "name": m.get("name"), "bytes": m.get("bytes"),
            "duration": m.get("duration"), "w": m.get("w"), "h": m.get("h"), "tags": m.get("tags", []), "folder": m.get("folder", ""),
            "campaign": m.get("campaign", ""), "language": m.get("language", ""), "rights": m.get("rights", ""), "attribution": m.get("attribution", ""),
            "status": m.get("status", "ready"), "archived": bool(m.get("archived")), "stored": m.get("stored", "server-only"),
            "checks": m.get("checks", {}), "reviews": m.get("reviews", []), "at": m.get("at"),
            "transcript": {k: v for k, v in (m.get("transcript") or {}).items() if k != "srt"}}


def listing(eng, brand=None, q="", kind="", status="", folder="", tag="", archived=False, originals=True):
    with eng.connect() as c:
        rows = [row_out(r) for r in c.execute(select(db.content_assets).order_by(db.content_assets.c.id.desc())).mappings()]
    q = (q or "").lower()
    def ok(a):
        return ((not brand or a["brand"] == brand) and (not kind or a["kind"] == kind) and (not status or a["status"] == status)
                and (not folder or a["folder"] == folder) and (not tag or tag in a["tags"]) and a["archived"] == bool(archived)
                and (not originals or not a["parent"])
                and (not q or q in (a["title"] + " " + (a["name"] or "") + " " + " ".join(a["tags"]) + " " + a["campaign"]).lower()))
    return [a for a in rows if ok(a)]


def usage(eng):
    out = {}
    with eng.connect() as c:
        for r in c.execute(select(db.content_assets)).mappings():
            m = r["meta"] or {}
            b = out.setdefault(r["brand_id"], {"files": 0, "bytes": 0, "archived": 0, "versions": 0})
            b["files"] += 1; b["bytes"] += int(m.get("bytes") or 0); b["archived"] += bool(m.get("archived")); b["versions"] += bool(m.get("parent"))
    return out


def used_in(eng, aid):
    with eng.connect() as c:
        return [{"post_id": r.post_id, "platform": r.platform_id} for r in
                c.execute(select(db.post_versions.c.post_id, db.post_versions.c.platform_id).where(db.post_versions.c.asset_id == aid))]


def _get(c, aid):
    r = c.execute(select(db.content_assets).where(db.content_assets.c.id == aid)).mappings().first()
    if not r:
        raise LookupError("no such asset")
    return dict(r)


def edit(eng, aid, fields):
    with eng.begin() as c:
        r = _get(c, aid); m = dict(r["meta"] or {})
        for k, v in fields.items():
            if k not in EDITABLE or v is None:
                continue
            m[k] = [str(t).strip()[:40] for t in v if str(t).strip()][:30] if k == "tags" else str(v).strip()[:300]
        c.execute(update(db.content_assets).where(db.content_assets.c.id == aid).values(meta=m)); r["meta"] = m
    return row_out(r)


def set_status(eng, aid, st, user_id, comment=""):
    if st not in STATUSES:
        raise ValueError("unknown status")
    with eng.begin() as c:
        r = _get(c, aid); m = dict(r["meta"] or {})
        if m.get("status") == "failed" and st == "approved":
            raise ValueError("a failed file cannot be approved")
        m["status"] = st
        m["reviews"] = (m.get("reviews") or []) + [{"status": st, "by": user_id, "comment": (comment or "")[:500], "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]
        c.execute(update(db.content_assets).where(db.content_assets.c.id == aid).values(meta=m)); r["meta"] = m
    return row_out(r)


def archive(eng, aid, on=True):
    """Never deletes the file: archived assets are hidden and can be restored."""
    if on and used_in(eng, aid):
        raise ValueError("used in posts; remove it from them first")
    with eng.begin() as c:
        r = _get(c, aid); m = dict(r["meta"] or {}); m["archived"] = bool(on)
        c.execute(update(db.content_assets).where(db.content_assets.c.id == aid).values(meta=m)); r["meta"] = m
    return row_out(r)


def _key():
    k = os.environ.get("AUTOPILOT_LINK_KEY")
    if not k:
        p = os.path.join(assets.media_dir(), ".linkkey")
        if not os.path.exists(p):
            with open(p, "w") as f:
                f.write(uuid.uuid4().hex + uuid.uuid4().hex)
            os.chmod(p, 0o600)
        k = open(p).read().strip()
    return k.encode()


def sign(aid, what="file", ttl=900, now=None):
    exp = int((now or time.time()) + ttl)
    sig = hmac.new(_key(), f"{aid}:{what}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"/media/{aid}/{what}?exp={exp}&sig={sig}"


def check_sig(aid, what, exp, sig, now=None):
    good = hmac.new(_key(), f"{aid}:{what}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(good, sig or "") and int(exp) >= (now or time.time())


def file_path(eng, aid, what):
    with eng.connect() as c:
        r = _get(c, aid)
    p = os.path.join(assets.media_dir(), r["storage_key"])
    if not os.path.exists(p):
        raise LookupError("file not on this server")
    if what == "srt":
        srt = ((r["meta"] or {}).get("transcript") or {}).get("srt")
        if not srt:
            raise LookupError("no subtitles yet")
        d = os.path.join(assets.media_dir(), "subs"); os.makedirs(d, exist_ok=True)
        sp = os.path.join(d, f"{aid}.srt")
        with open(sp, "w", encoding="utf-8") as f:
            f.write(srt)
        return sp, "application/x-subrip"
    if what == "thumb":
        if r["kind"] == "image":
            return p, "image/jpeg"
        d = os.path.join(assets.media_dir(), "thumbs"); os.makedirs(d, exist_ok=True)
        at = min(1.0, float((r["meta"] or {}).get("duration") or 0) / 2)
        return media.thumbnail(p, at, 480, 480, d), "image/jpeg"
    ext = os.path.splitext(p)[1].lower()
    return p, {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".mkv": "video/x-matroska",
               ".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")

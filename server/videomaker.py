"""Free videos from our own photos, and the face-series kit. FFmpeg + Pillow only; no paid service, no model download.

photos_to_video(): each photo becomes a 9:16 (or 16:9) frame with a short line of text and the brand name, then a slow
zoom, joined into one MP4 (H.264, faststart). Music: photos_to_video() takes our own audio file; the library has no audio uploads yet, so the endpoint makes silent videos.
The result is saved into the Video library like any upload (same checks), titled and tagged "made from photos".
"""
import os, re, subprocess, tempfile
from datetime import datetime, date
from sqlalchemy import Table, Column, Integer, String, Date, DateTime, Text, JSON, select, update, func
from backend.app import db
from server import assets, media

SIZES = {"reel_9x16": (1080, 1920), "yt_16x9": (1920, 1080), "feed_4x5": (1080, 1350)}
SEC = 3


def _frame(src, line, brand_name, w, h, out):
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    im = ImageOps.contain(im, (w, h))
    bg = Image.new("RGB", (w, h), (12, 10, 30)); bg.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    d = ImageDraw.Draw(bg, "RGBA")
    big = ImageFont.load_default(size=max(40, w // 16)); small = ImageFont.load_default(size=max(28, w // 28))
    words, lines, cur = (line or "").split(), [], ""
    for wd in words:                                   # wrap to the frame width
        t = (cur + " " + wd).strip()
        if d.textlength(t, font=big) > w * 0.86 and cur:
            lines.append(cur); cur = wd
        else:
            cur = t
    if cur:
        lines.append(cur)
    lh = int(big.size * 1.25); top = int(h * 0.70) - lh * len(lines) // 2
    if lines:
        d.rectangle([0, top - 24, w, top + lh * len(lines) + 24], fill=(0, 0, 0, 150))
    for i, t in enumerate(lines[:4]):
        d.text(((w - d.textlength(t, font=big)) / 2, top + i * lh), t, font=big, fill="white")
    d.rectangle([0, 0, w, int(small.size * 2.2)], fill=(61, 48, 224, 220))
    d.text((24, int(small.size * 0.55)), brand_name, font=small, fill="white")
    bg.save(out, "JPEG", quality=92)


def photos_to_video(photos, lines, brand_name, preset="reel_9x16", audio=None, out_dir=None):
    """photos: local paths; lines: one text per photo (may be shorter). Returns the MP4 path."""
    if not photos:
        raise ValueError("at least one photo is needed")
    w, h = SIZES[preset]
    d = tempfile.mkdtemp(dir=out_dir)
    frames = []
    for i, p in enumerate(photos[:12]):
        f = os.path.join(d, f"f{i:02d}.jpg"); _frame(p, lines[i] if i < len(lines) else "", brand_name, w, h, f); frames.append(f)
    fps, n = 25, SEC * 25
    args = [media.FFMPEG, "-y", "-loglevel", "error"]
    for f in frames:
        args += ["-loop", "1", "-t", str(SEC), "-i", f]
    if audio:
        args += ["-i", audio]
    parts = "".join(f"[{i}:v]zoompan=z='min(zoom+0.0008,1.08)':d={n}:s={w}x{h}:fps={fps},setsar=1[v{i}];" for i in range(len(frames)))
    flt = parts + "".join(f"[v{i}]" for i in range(len(frames))) + f"concat=n={len(frames)}:v=1:a=0,format=yuv420p[v]"
    out = os.path.join(d, "video.mp4")
    args += ["-filter_complex", flt, "-map", "[v]"]
    if audio:
        args += ["-map", f"{len(frames)}:a", "-shortest", "-c:a", "aac", "-b:a", "128k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", "-r", str(fps), out]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "")[-400:])
    return out


def _asset(c, aid, brand, kinds):
    a = c.execute(select(db.content_assets).where(db.content_assets.c.id == aid)).first()
    if not a or a.brand_id != brand or a.kind not in kinds:
        raise LookupError(f"file {aid} is not a {'/'.join(kinds)} of this brand")
    st = (a.meta or {}).get("status", "ready")
    if st in ("failed", "rejected", "processing"):
        raise LookupError(f"file {aid} is {st}")
    return os.path.join(assets.media_dir(), a.storage_key)


def make_from_assets(eng, brand, brand_name, photo_ids, lines, preset="reel_9x16", title=""):
    with eng.connect() as c:
        photos = [_asset(c, i, brand, ("image", "photo")) for i in photo_ids]
    from server.rules import broken
    for t in lines:
        w = broken(t)
        if w:
            raise ValueError(f"the text {w}")
    path = photos_to_video(photos, lines, brand_name, preset)   # music: the library takes no audio files yet
    try:
        name = (re.sub(r"[^\w -]", "", title)[:60] or "made-from-photos") + ".mp4"
        with open(path, "rb") as f:
            row, _ = assets.save_upload(eng, brand, name, iter(lambda: f.read(1 << 20), b""))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    meta = dict(row["meta"] or {})
    meta.update({"title": title or "Made from photos", "tags": sorted(set(meta.get("tags", []) + ["made from photos"])),
                 "status": meta.get("status") or "ready", "made_from": list(photo_ids), "preset": preset})
    with eng.begin() as c:
        c.execute(update(db.content_assets).where(db.content_assets.c.id == row["id"]).values(meta=meta))
    row["meta"] = meta
    return row


# ---------- face-series kit ----------
kits = Table("face_kits", db.metadata,
    Column("id", Integer, primary_key=True), Column("brand", String(10), nullable=False, index=True),
    Column("day", Date, nullable=False), Column("topic", String(200), nullable=False),
    Column("kit", JSON, nullable=False), Column("status", String(20), nullable=False, default="to_film"),
    Column("asset_id", Integer), Column("post_id", Integer), Column("created_at", DateTime, server_default=func.now()))

SHOTS = ["Close-up of the face, look at the camera, say the hook (3 s)",
         "Show the phone screen with the app open (5 s)",
         "Walk-and-talk outside or at the counter, say the main point (10 s)",
         "Show the real thing: the food, the ride, the chat (7 s)",
         "Back to the face, say the ask: download / follow (5 s)"]


def face_kit(eng, brand, brand_name, topic, writer=None):
    """A 30-second script and a shot list from our own facts. Filmed by a person on a phone."""
    from server import knowledge
    from server.rules import broken
    facts = knowledge.facts(eng, brand, topic, limit=900)
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", facts) if 25 < len(s.strip()) < 160][:3]
    script = None
    if writer:
        try:
            out = writer(brand, f"Face to camera, 30 seconds, about: {topic}. Use only these facts: {' '.join(sents)}", "", "English",
                         "More followers", "")
            txt = next(iter((out or {}).get("posts", {}).values()), "")
            if txt and not broken(txt):
                script = [l.strip() for l in re.split(r"(?<=[.!?])\s+", txt) if l.strip()][:5]
        except Exception:
            script = None
    if not script:
        script = [f"Quick one about {brand_name}: {topic}."] + sents[:2] + [f"Follow {brand_name} for more, and try it today."]
    words = sum(len(s.split()) for s in script)
    kit = {"hook": script[0], "script": script, "shots": SHOTS, "seconds": min(45, max(15, round(words / 2.5))),
           "tips": ["Film upright (9:16), in daylight, phone at eye level", "Speak slowly; subtitles are added for you",
                    "No prices unless they are in today's offer", "Upload the clip in Content & Videos → Face series kit"],
           "caption": f"{script[0]} #{re.sub(r'[^A-Za-z]', '', brand_name)}"}
    with eng.begin() as c:
        i = c.execute(kits.insert().values(brand=brand, day=date.today(), topic=topic[:200], kit=kit,
                                           created_at=datetime.utcnow())).inserted_primary_key[0]
    return {"id": i, "brand": brand, "topic": topic, "status": "to_film", **kit}


def attach_clip(eng, kid, asset_id, user_id):
    """The filmed clip -> a draft post (caption from the kit) waiting in the Approval centre."""
    with eng.begin() as c:
        k = c.execute(select(kits).where(kits.c.id == kid)).first()
        if not k:
            raise LookupError("no such kit")
        a = c.execute(select(db.content_assets).where(db.content_assets.c.id == asset_id)).first()
        if not a or a.brand_id != k.brand or a.kind != "video":
            raise ValueError("the clip must be a video of the same brand")
        pid = c.execute(db.posts.insert().values(brand_id=k.brand, title=k.kit["hook"][:200], status="awaiting_approval",
                                                 created_by=user_id)).inserted_primary_key[0]
        for plat in ("instagram", "youtube", "facebook"):
            if c.execute(select(db.platforms.c.id).where(db.platforms.c.id == plat)).first():
                c.execute(db.post_versions.insert().values(post_id=pid, platform_id=plat, caption=k.kit["caption"], asset_id=asset_id))
        c.execute(db.approvals.insert().values(kind="post", ref_id=pid, status="pending"))
        c.execute(update(kits).where(kits.c.id == kid).values(status="filmed", asset_id=asset_id, post_id=pid))
        m = dict(a.meta or {}); m["tags"] = sorted(set((m.get("tags") or []) + ["face series"]))   # page check groups by this
        c.execute(update(db.content_assets).where(db.content_assets.c.id == asset_id).values(meta=m))
    return {"kit_id": kid, "post_id": pid, "status": "awaiting_approval"}


def list_kits(eng, brand):
    with eng.connect() as c:
        return [{"id": r.id, "day": str(r.day), "topic": r.topic, "status": r.status, "post_id": r.post_id, **r.kit}
                for r in c.execute(select(kits).where(kits.c.brand == brand).order_by(kits.c.id.desc()).limit(30))]

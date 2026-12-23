"""Real media and writing for the panel.

save_upload(eng, brand, filename, chunks, ...)  stream an upload to AUTOPILOT_MEDIA_DIR (500 MB cap), sha256 while writing,
    dedupe on content_assets (brand, sha256), copy to S3 bucket MEDIA_BUCKET under <brand>/, probe it, record the asset.
make_versions(eng, asset_id, platforms, post_id=None)  one adapted file per platform format (media.adapt_*), each saved and
    uploaded the same way as its own content_assets row (meta.parent); with post_id, that post's versions point to them.
write(brand, topic, city, lang, goal, offer)  captions per platform from the local Ollama (free); if Ollama is down or answers
    badly, the same template writer as the page. Never a paid API."""
import hashlib, json, os, re, shutil, tempfile, urllib.request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from backend.app import db
from server import media

MAX_BYTES = 500 * 1024 * 1024
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
# platform -> (video preset, image preset); None = send the original
PRESETS = {"instagram": ("reel_9x16", "feed_4x5"), "facebook": ("feed_4x5", "feed_4x5"), "threads": ("feed_4x5", "feed_4x5"),
           "youtube": ("yt_16x9", "yt_16x9"), "youtube_shorts": ("short_9x16", None), "linkedin": ("feed_4x5", "feed_4x5"),
           "pinterest": ("reel_9x16", "story_9x16"), "telegram": (None, None), "discord": (None, None), "mastodon": ("feed_4x5", None),
           "bluesky": (None, "square_1x1"), "wordpress": (None, None), "loopvib": ("reel_9x16", "feed_4x5")}


class TooBig(Exception):
    pass


def media_dir():
    d = os.environ.get("AUTOPILOT_MEDIA_DIR") or os.path.join(tempfile.gettempdir(), "autopilot-media")
    os.makedirs(d, exist_ok=True)
    return d


def s3_client():
    if not os.environ.get("MEDIA_BUCKET"):
        return None
    import boto3
    return boto3.client("s3", region_name=os.environ.get("AWS_REGION", "ap-south-1"))


def _kind(name):
    n = name.lower()
    if n.endswith(VIDEO_EXT): return "video"
    if n.endswith(IMAGE_EXT): return "image"
    raise ValueError("only videos (mp4, mov, m4v, webm, mkv) and pictures (jpg, png, webp)")


def _store(eng, brand, path, kind, ext, meta, s3=None):
    """Move a finished file into place, upload it, record it. Returns (asset_row, created)."""
    sha = media.sha256(path)
    key = f"{brand}/{sha}{ext}"
    with eng.connect() as c:
        old = c.execute(select(db.content_assets).where(db.content_assets.c.brand_id == brand, db.content_assets.c.sha256 == sha)).mappings().first()
    if old:
        os.remove(path)
        return dict(old), False
    dest = os.path.join(media_dir(), key); os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(path, dest)
    try:
        meta = dict(meta, **media.probe(dest))
    except Exception:
        pass   # pictures without ffprobe, or a file ffprobe cannot read: keep going without sizes
    if s3:
        s3.upload_file(dest, os.environ["MEDIA_BUCKET"], key, ExtraArgs={"ContentType": "video/mp4" if kind == "video" else "image/jpeg"})
        meta["s3"] = f"s3://{os.environ['MEDIA_BUCKET']}/{key}"
        meta["stored"] = "cloud-sent"
        if hasattr(s3, "head_object"):   # stored only when the bucket confirms the same size
            got = s3.head_object(Bucket=os.environ["MEDIA_BUCKET"], Key=key).get("ContentLength")
            if got != os.path.getsize(dest):
                raise IOError(f"cloud copy not confirmed ({got} of {os.path.getsize(dest)} bytes)")
            meta["stored"] = "cloud-verified"
    else:
        meta["stored"] = "server-only"
    try:
        with eng.begin() as c:
            aid = c.execute(db.content_assets.insert().values(brand_id=brand, kind=kind, storage_key=key, sha256=sha, meta=meta)).inserted_primary_key[0]
            return dict(c.execute(select(db.content_assets).where(db.content_assets.c.id == aid)).mappings().first()), True
    except IntegrityError:   # the same file arrived twice at once
        with eng.connect() as c:
            return dict(c.execute(select(db.content_assets).where(db.content_assets.c.brand_id == brand, db.content_assets.c.sha256 == sha)).mappings().first()), False


def save_upload(eng, brand, filename, chunks, s3=None, limit=MAX_BYTES):
    kind = _kind(filename or "")
    ext = os.path.splitext(filename)[1].lower()
    fd, tmp = tempfile.mkstemp(dir=media_dir(), suffix=".part")
    size = 0
    try:
        with os.fdopen(fd, "wb") as f:
            for ch in chunks:
                size += len(ch)
                if size > limit:
                    raise TooBig(f"files up to {limit // (1024 * 1024)} MB")
                f.write(ch)
        if not size:
            raise ValueError("empty file")
        return _store(eng, brand, tmp, kind, ext, {"name": os.path.basename(filename)[:200], "bytes": size}, s3)
    except Exception:
        if os.path.exists(tmp): os.remove(tmp)
        raise


def make_versions(eng, asset_id, platforms, post_id=None, s3=None):
    with eng.connect() as c:
        a = c.execute(select(db.content_assets).where(db.content_assets.c.id == asset_id)).mappings().first()
    if not a:
        raise LookupError("no such asset")
    src = os.path.join(media_dir(), a["storage_key"])
    if not os.path.exists(src):
        raise ValueError("the original file is not on this server")
    out, made = {}, {}
    for p in platforms:
        if p not in PRESETS:
            raise ValueError(f"unknown platform {p}")
        preset = PRESETS[p][0 if a["kind"] == "video" else 1]
        if not preset:
            out[p] = a["id"]; continue
        if preset in made:
            out[p] = made[preset]; continue
        tmpdir = tempfile.mkdtemp(dir=media_dir())
        try:
            f = media.adapt_video(src, preset, tmpdir) if a["kind"] == "video" else media.adapt_image(src, preset, tmpdir)
            row, _ = _store(eng, a["brand_id"], f, a["kind"], os.path.splitext(f)[1], {"parent": a["id"], "preset": preset}, s3)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        made[preset] = out[p] = row["id"]
    if post_id:
        with eng.begin() as c:
            for p, aid in out.items():
                c.execute(update(db.post_versions).where(db.post_versions.c.post_id == post_id, db.post_versions.c.platform_id == p).values(asset_id=aid))
    return out


# ---------- writing ----------
HERE = os.path.dirname(os.path.abspath(__file__))
BRAND_KEY = {"dendo": "dendo", "nxa": "nxaride", "lv": "loopvib"}
PLATFORMS = ["Instagram", "Facebook", "YouTube Shorts", "Telegram", "LinkedIn", "Google Business", "LoopVib", "Threads"]
CITY_TAGS = {"Coimbatore": ["#Kovai", "#CoimbatoreFoodie"], "Dharmapuri": ["#Dharmapuri"], "Bengaluru": ["#NammaBengaluru"], "All India": ["#India"]}


def _brand(brand):
    with open(os.path.join(HERE, "brands.json")) as f:
        b = json.load(f)["brands"].get(BRAND_KEY.get(brand, brand))
    if not b:
        raise ValueError("unknown brand")
    return b


def template(brand, topic, city, lang, goal, offer):
    """The page's own writer, on the server: no model needed."""
    b = _brand(brand); name = b["name"]; topic = topic or b["pitch"]; city = city or (b["cities"] or ["India"])[0]
    lang = lang or ""; goal = goal or ""
    from . import trends
    hook = trends.hook(lang, brand == "dendo")
    cta = (f"Download {name}: link in bio" if "install" in goal else "Join us: DM your city" if "Hire" in goal
           else f"Partner with {name}: DM us" if "restaurants" in goal else "Follow for more" if "follow" in goal else f"Book or order now on {name}")
    tags = b["hashtags"] + CITY_TAGS.get(city, ["#" + re.sub(r"\W", "", city)])
    base = topic + (f" · {offer}" if offer else "")
    out = {"Instagram": f"{hook}\n{base}\n📍 {city}\n{cta} 👆\n\n{' '.join(tags[:8])}",
           "Facebook": f"{base} in {city}.\n{b['pitch']}\n{cta}.\n\n{' '.join(tags[:4])}",
           "YouTube Shorts": f"TITLE: {topic} | {name} {city}\nDESCRIPTION: {base}. {b['pitch']} {cta.replace('link in bio', 'link below')}\nTAGS: {', '.join(t[1:] for t in tags)}\n#Shorts",
           "Telegram": f"📣 {name} · {city}\n\n{base}\n\n{cta.replace('link in bio', 'link here')}",
           "LinkedIn": f"{name} is growing in {city}. {base}. {b['pitch']}",
           "Google Business": f"{base}. {cta.replace(': link in bio', '')}.",
           "LoopVib": f"{hook} {base}\n{' '.join(tags[:5])}",
           "Threads": f"{hook} {base} 📍 {city}\n{' '.join(tags[:3])}"}
    return {"source": "template", "posts": out}


def ollama_write(brand, topic, city, lang, goal, offer, url=None, timeout=60):
    url = url or os.environ.get("OLLAMA_URL")
    if not url:
        return None
    b = _brand(brand)
    known = ""
    if os.environ.get("AUTOPILOT_DB_URL"):
        try:
            from backend.app import db as _db
            from . import knowledge
            known = knowledge.facts(_db.make_engine(os.environ["AUTOPILOT_DB_URL"]), brand, topic)
        except Exception:
            known = ""
    facts_line = (f"What our own pages say about {b['name']} (use only these facts; never state a price or plan unless it is in the Offer):\n{known}\n" if known else "")
    prompt = (f"You write social media posts for {b['name']}: {b['pitch']}\n{facts_line}Topic: {topic}\nCity: {city}\nLanguage: {lang}\nGoal: {goal}\nOffer: {offer or 'none'}\n"
              f"Write like a real person from {city} talking to friends in 2027: short lines, everyday words, {lang} the way people actually type it "
              "(Roman script is fine), one or two emoji, at most five hashtags. No corporate words.\n"
              f"{__import__('server.reach', fromlist=['x']).PROMPT_RULES.format(city=city)}\n"
              f"Rules: no invented numbers, no promises like 'guaranteed' or '100%', no 'free forever', honest and short. Use some of these tags: {' '.join(b['hashtags'])}.\n"
              f"Return ONLY a JSON object whose keys are exactly {json.dumps(PLATFORMS)} and whose values are the finished post text "
              "(hook first line, then the message, then a call to action, then tags).")
    body = json.dumps({"model": os.environ.get("WRITE_MODEL", "qwen2.5:3b"), "prompt": prompt, "stream": False, "format": "json", "options": {"temperature": 0.6}}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + "/api/generate", body, {"Content-Type": "application/json"}), timeout=timeout) as r:
            js = json.loads(json.loads(r.read()).get("response", "{}"))
    except Exception:
        return None
    posts = {p: str(js[p]).strip() for p in PLATFORMS if isinstance(js.get(p), str) and js[p].strip()}
    bad = re.compile(r"guarantee|100%|free forever|lifetime|no\.?\s?1 in|unlock|elevate|seamless|delve|game.?changer|revolutioni[sz]e|as an ai", re.I)
    if len(posts) < len(PLATFORMS) // 2 or any(bad.search(v) for v in posts.values()):
        return None
    # meaning guard: the brand name and every number in the offer (prices, %) must come through unchanged
    from server.rules import broken
    if any(broken(v) for v in posts.values()):
        return None
    keep = [b["name"]] + re.findall(r"\d+(?:[.,]\d+)?", offer or "")
    if any(k not in v for v in posts.values() for k in keep if k):
        return None
    return {"source": "ollama", "posts": posts}


def write(brand, topic="", city="", lang="", goal="", offer="", llm=ollama_write):
    t = template(brand, topic, city, lang, goal, offer)
    got = llm(brand, topic or _brand(brand)["pitch"], city, lang, goal, offer)
    if not got:
        return t
    got["posts"] = {**t["posts"], **got["posts"]}   # a platform the model left out keeps the template text
    return got

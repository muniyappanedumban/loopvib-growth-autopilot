"""One copy of each file per platform, made with FFmpeg/ffprobe (subprocess) and Pillow when present.

- probe(src) -> {"duration", "w", "h"}
- adapt_video(src, preset, out_dir=None) -> path    presets below; scale + pad (never stretch, nothing cut off), H.264/AAC, faststart
- thumbnail(src, at_s, w, h, out_dir=None) -> path   one frame, scaled + padded
- adapt_image(src, preset, out_dir=None) -> path    Pillow if available, else FFmpeg
The original is never written. Output names are <sha256 of the source>-<preset>.<ext>; an existing output is reused.
Clips longer than a preset's limit are trimmed to the limit (the platform would refuse them otherwise)."""
import hashlib, json, os, shutil, subprocess, tempfile

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
OUT = os.environ.get("AUTOPILOT_MEDIA_OUT", os.path.join(tempfile.gettempdir(), "autopilot-media"))

VIDEO = {
    "reel_9x16": (1080, 1920, 90),
    "short_9x16": (1080, 1920, 180),
    "feed_4x5": (1080, 1350, None),
    "yt_16x9": (1920, 1080, None),
}
IMAGE = {"feed_4x5": (1080, 1350), "square_1x1": (1080, 1080), "story_9x16": (1080, 1920), "yt_16x9": (1280, 720)}


class MediaError(Exception):
    pass


def _run(args):
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise MediaError((r.stderr or r.stdout)[-600:])
    return r.stdout


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _target(src, tag, ext, out_dir):
    d = out_dir or OUT; os.makedirs(d, exist_ok=True)
    out = os.path.join(d, f"{sha256(src)}-{tag}.{ext}")
    if os.path.abspath(out) == os.path.abspath(src):
        raise MediaError("output would overwrite the original")
    return out


def _fit(w, h):
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"


def _make(out, args):
    """Write to a temp name in the same folder, then rename: a half-made file is never reused."""
    tmp = out + ".part" + os.path.splitext(out)[1]
    try:
        _run(args + [tmp]); os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out


def probe(src):
    js = json.loads(_run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", src]))
    v = next((s for s in js.get("streams", []) if s.get("codec_type") == "video"), {})
    dur = float(js.get("format", {}).get("duration") or v.get("duration") or 0)
    return {"duration": dur, "w": int(v.get("width") or 0), "h": int(v.get("height") or 0)}


def _has_audio(src):
    out = _run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", src])
    return bool(out.strip())


def adapt_video(src, preset, out_dir=None):
    if preset not in VIDEO:
        raise MediaError(f"unknown video preset {preset}")
    w, h, most = VIDEO[preset]
    out = _target(src, preset, "mp4", out_dir)
    if os.path.exists(out):
        return out
    args = [FFMPEG, "-hide_banner", "-y", "-i", src]
    if not _has_audio(src):   # platforms want a sound track; add silence
        args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000", "-shortest"]
    args += ["-map", "0:v:0", "-map", "0:a:0" if _has_audio(src) else "1:a:0"]
    if most:
        args += ["-t", str(most)]
    args += ["-vf", _fit(w, h) + ",fps=30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
             "-profile:v", "high", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]
    return _make(out, args)


def thumbnail(src, at_s, w, h, out_dir=None):
    out = _target(src, f"thumb{w}x{h}@{at_s:g}", "jpg", out_dir)
    if os.path.exists(out):
        return out
    return _make(out, [FFMPEG, "-hide_banner", "-y", "-ss", str(at_s), "-i", src, "-frames:v", "1", "-vf", _fit(w, h), "-q:v", "3"])


def adapt_image(src, preset, out_dir=None, use_pillow=True):
    if preset not in IMAGE:
        raise MediaError(f"unknown image preset {preset}")
    w, h = IMAGE[preset]
    out = _target(src, preset, "jpg", out_dir)
    if os.path.exists(out):
        return out
    try:
        if not use_pillow:
            raise ImportError
        from PIL import Image, ImageOps
    except ImportError:
        return _make(out, [FFMPEG, "-hide_banner", "-y", "-i", src, "-frames:v", "1", "-vf", _fit(w, h), "-q:v", "2"])
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((w, h), Image.LANCZOS)
        canvas = Image.new("RGB", (w, h), (0, 0, 0)); canvas.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
        tmp = out + ".part.jpg"; canvas.save(tmp, "JPEG", quality=90, optimize=True); os.replace(tmp, out)
    return out


def available():
    return bool(shutil.which(FFMPEG) and shutil.which(FFPROBE))

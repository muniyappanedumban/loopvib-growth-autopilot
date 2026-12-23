"""media.py with a 2-second lavfi sample; skipped when ffmpeg is missing."""
import os, subprocess, sys
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from server import media

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg/ffprobe not installed")


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    d = tmp_path_factory.mktemp("src"); p = str(d / "in.mp4")
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", p],
                   check=True, capture_output=True)
    return p


@pytest.fixture(scope="module")
def silent(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("src2") / "mute.mp4")
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", "testsrc=size=480x640:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", p],
                   check=True, capture_output=True)
    return p


def test_probe(sample):
    p = media.probe(sample); assert (p["w"], p["h"]) == (640, 360); assert 1.8 < p["duration"] < 2.3


@pytest.mark.parametrize("preset,w,h", [("reel_9x16", 1080, 1920), ("short_9x16", 1080, 1920), ("feed_4x5", 1080, 1350), ("yt_16x9", 1920, 1080)])
def test_adapt_video_sizes(sample, tmp_path, preset, w, h):
    before = media.sha256(sample)
    out = media.adapt_video(sample, preset, str(tmp_path))
    p = media.probe(out); assert (p["w"], p["h"]) == (w, h); assert 1.8 < p["duration"] < 2.3
    assert os.path.basename(out) == f"{before}-{preset}.mp4"; assert media.sha256(sample) == before
    codecs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", out], capture_output=True, text=True).stdout.split()
    assert "h264" in codecs and "aac" in codecs
    with open(out, "rb") as f: head = f.read(64 * 1024)
    m, d = head.find(b"moov"), head.find(b"mdat"); assert m != -1 and (d == -1 or m < d)   # faststart: moov before mdat


def test_reused_not_remade(sample, tmp_path):
    a = media.adapt_video(sample, "feed_4x5", str(tmp_path)); t = os.path.getmtime(a)
    assert media.adapt_video(sample, "feed_4x5", str(tmp_path)) == a; assert os.path.getmtime(a) == t


def test_silent_gets_sound(silent, tmp_path):
    out = media.adapt_video(silent, "reel_9x16", str(tmp_path))
    codecs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", out], capture_output=True, text=True).stdout.split()
    assert "aac" in codecs


def test_limit_trims(tmp_path, monkeypatch, sample):
    monkeypatch.setitem(media.VIDEO, "reel_9x16", (1080, 1920, 1))
    out = media.adapt_video(sample, "reel_9x16", str(tmp_path)); assert media.probe(out)["duration"] < 1.3


def test_thumbnail(sample, tmp_path):
    out = media.thumbnail(sample, 1.0, 1280, 720, str(tmp_path)); p = media.probe(out); assert (p["w"], p["h"]) == (1280, 720)


@pytest.mark.parametrize("pillow", [True, False])
def test_adapt_image(sample, tmp_path, pillow):
    src = media.thumbnail(sample, 0.5, 640, 360, str(tmp_path / "s"))
    out = media.adapt_image(src, "feed_4x5", str(tmp_path / ("p" if pillow else "f")), use_pillow=pillow)
    p = media.probe(out); assert (p["w"], p["h"]) == (1080, 1350)


def test_unknown_preset(sample):
    with pytest.raises(media.MediaError): media.adapt_video(sample, "nope")
    with pytest.raises(media.MediaError): media.adapt_image(sample, "nope")

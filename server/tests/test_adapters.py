"""Adapters with mocked HTTP: no network, no real tokens."""
import json, os, sys, tempfile, unittest
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from adapters import Version, RetryableError, PermanentError, idem_key
from adapters.base import classify
from adapters.telegram import Telegram
from adapters.meta import Meta
from adapters.youtube import YouTube
from adapters.secrets import brand_secret


class Fake:
    """Answers by (method, url substring) in order; records every call."""
    def __init__(self, *answers): self.answers, self.calls = list(answers), []
    def __call__(self, method, url, data=None, headers=None, timeout=60):
        self.calls.append((method, url, data, headers or {}))
        for i, (m, part, ans) in enumerate(self.answers):
            if m == method and part in url:
                self.answers.pop(i); st, hd, body = ans
                return st, hd, body if isinstance(body, bytes) else json.dumps(body).encode()
        raise AssertionError(f"unexpected {method} {url}")

def form(data): return {k: v[0] for k, v in parse_qs(data.decode()).items()}

TG = {"telegram_bot_token": "T", "telegram_chat_id": "@loopvib"}
MT = {"meta_token": "M", "ig_user_id": "IG", "fb_page_id": "PG"}
YT = {"yt_client_id": "c", "yt_client_secret": "s", "yt_refresh_token": "r"}
OKMSG = {"ok": True, "result": {"message_id": 7, "chat": {"id": -100, "username": "loopvib"}}}


class Base(unittest.TestCase):
    def test_classify(self):
        for s in (None, 408, 429, 500, 503): self.assertIs(classify(s), RetryableError)
        for s in (400, 401, 403, 404): self.assertIs(classify(s), PermanentError)
    def test_idem_key_stable_and_per_destination(self):
        v = Version("v1", "loopvib", "text", "hi")
        self.assertEqual(idem_key(v, "telegram"), idem_key(v, "telegram"))
        self.assertNotEqual(idem_key(v, "telegram"), idem_key(v, "meta-instagram"))
        self.assertNotEqual(idem_key(v, "telegram"), idem_key(Version("v1", "loopvib", "text", "hi!"), "telegram"))


class TelegramT(unittest.TestCase):
    def test_message(self):
        f = Fake(("POST", "/sendMessage", (200, {}, OKMSG)))
        r = Telegram(TG, f).publish(Version("v1", "loopvib", "text", "Hello"))
        self.assertEqual(r, {"external_id": "-100:7", "url": "https://t.me/loopvib/7"})
        self.assertEqual(form(f.calls[0][2])["text"], "Hello")
    def test_photo_and_video(self):
        f = Fake(("POST", "/sendPhoto", (200, {}, OKMSG)), ("POST", "/sendVideo", (200, {}, OKMSG)))
        t = Telegram(TG, f)
        t.publish(Version("p", "loopvib", "photo", "cap", ["https://x/a.jpg"]))
        t.publish(Version("v", "loopvib", "video", "cap", ["https://x/a.mp4"]))
        self.assertEqual(form(f.calls[0][2])["photo"], "https://x/a.jpg"); self.assertEqual(form(f.calls[1][2])["video"], "https://x/a.mp4")
    def test_idempotent(self):
        f = Fake(("POST", "/sendMessage", (200, {}, OKMSG)))
        t = Telegram(TG, f); v = Version("v1", "loopvib", "text", "Hello")
        self.assertEqual(t.publish(v), t.publish(v)); self.assertEqual(len(f.calls), 1)
    def test_errors(self):
        with self.assertRaises(RetryableError): Telegram(TG, Fake(("POST", "/sendMessage", (429, {}, {"ok": False, "error_code": 429})))).publish(Version("a", "b", "text", "x"))
        with self.assertRaises(PermanentError): Telegram(TG, Fake(("POST", "/sendMessage", (401, {}, {"ok": False, "error_code": 401})))).publish(Version("a", "b", "text", "x"))
        with self.assertRaises(PermanentError): Telegram({}, Fake()).publish(Version("a", "b", "text", "x"))


class MetaT(unittest.TestCase):
    def ig(self, *a): return Meta(MT, Fake(*a), target="instagram", sleep=lambda s: None)
    def test_ig_photo(self):
        m = self.ig(("POST", "IG/media", (200, {}, {"id": "C1"})), ("POST", "IG/media_publish", (200, {}, {"id": "M1"})),
                    ("GET", "/M1?", (200, {}, {"permalink": "https://instagram.com/p/x"})))
        self.assertEqual(m.publish(Version("v", "loopvib", "photo", "cap", ["https://x/a.jpg"])), {"external_id": "M1", "url": "https://instagram.com/p/x"})
    def test_ig_reel_waits(self):
        m = self.ig(("POST", "IG/media", (200, {}, {"id": "C1"})), ("GET", "/C1?", (200, {}, {"status_code": "IN_PROGRESS"})),
                    ("GET", "/C1?", (200, {}, {"status_code": "FINISHED"})), ("POST", "IG/media_publish", (200, {}, {"id": "M2"})), ("GET", "/M2?", (200, {}, {})))
        r = m.publish(Version("v", "loopvib", "reel", "cap", ["https://x/a.mp4"]))
        self.assertEqual(r["external_id"], "M2"); self.assertEqual(form(m.http.calls[0][2])["media_type"], "REELS")
    def test_ig_carousel(self):
        m = self.ig(("POST", "IG/media", (200, {}, {"id": "K1"})), ("POST", "IG/media", (200, {}, {"id": "K2"})), ("POST", "IG/media", (200, {}, {"id": "CC"})),
                    ("POST", "IG/media_publish", (200, {}, {"id": "M3"})), ("GET", "/M3?", (200, {}, {})))
        m.publish(Version("v", "loopvib", "carousel", "cap", ["https://x/1.jpg", "https://x/2.jpg"]))
        self.assertEqual(form(m.http.calls[2][2])["children"], "K1,K2")
    def test_ig_container_error_is_permanent(self):
        m = self.ig(("POST", "IG/media", (200, {}, {"id": "C1"})), ("GET", "/C1?", (200, {}, {"status_code": "ERROR"})))
        with self.assertRaises(PermanentError): m.publish(Version("v", "loopvib", "reel", "c", ["https://x/a.mp4"]))
    def test_ig_carousel_size(self):
        with self.assertRaises(PermanentError): self.ig().publish(Version("v", "loopvib", "carousel", "c", ["https://x/1.jpg"]))
    def test_fb_photo_video_text(self):
        f = Fake(("POST", "PG/photos", (200, {}, {"id": "P", "post_id": "PG_1"})), ("POST", "PG/videos", (200, {}, {"id": "V9"})), ("POST", "PG/feed", (200, {}, {"id": "PG_2"})))
        fb = Meta(MT, f, target="facebook")
        self.assertEqual(fb.publish(Version("a", "loopvib", "photo", "c", ["https://x/a.jpg"]))["external_id"], "PG_1")
        self.assertEqual(fb.publish(Version("b", "loopvib", "video", "c", ["https://x/a.mp4"]))["external_id"], "V9")
        self.assertEqual(fb.publish(Version("c", "loopvib", "text", "hello"))["url"], "https://www.facebook.com/PG_2")
    def test_replies(self):
        f = Fake(("POST", "C77/replies", (200, {}, {"id": "R1"})), ("POST", "C88/comments", (200, {}, {"id": "R2"})))
        self.assertEqual(Meta(MT, f, target="instagram").publish(Version("a", "loopvib", "reply", "thanks", reply_to="C77"))["external_id"], "R1")
        self.assertEqual(Meta(MT, f, target="facebook").publish(Version("a", "loopvib", "reply", "thanks", reply_to="C88"))["external_id"], "R2")
    def test_rate_limit_retry(self):
        with self.assertRaises(RetryableError): self.ig(("POST", "IG/media", (500, {}, {"error": {}}))).publish(Version("v", "l", "photo", "c", ["https://x/a.jpg"]))
        with self.assertRaises(PermanentError): self.ig(("POST", "IG/media", (400, {}, {"error": {}}))).publish(Version("v", "l", "photo", "c", ["https://x/a.jpg"]))


class YouTubeT(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".mp4"); os.write(fd, b"x" * 25); os.close(fd)
    def tearDown(self): os.remove(self.path)
    def test_resumable_with_resume(self):
        f = Fake(("POST", "oauth2", (200, {}, {"access_token": "A"})), ("POST", "uploadType=resumable", (200, {"Location": "https://up/s1"}, b"")),
                 ("PUT", "up/s1", (308, {"Range": "bytes=0-9"}, b"")), ("PUT", "up/s1", (503, {}, b"")), ("PUT", "up/s1", (308, {"Range": "bytes=0-19"}, b"")),
                 ("PUT", "up/s1", (201, {}, {"id": "YT1"})))
        y = YouTube(YT, f); y.chunk = 10
        r = y.publish(Version("v", "loopvib", "video", "desc", [self.path], title="T"))
        self.assertEqual(r, {"external_id": "YT1", "url": "https://youtu.be/YT1"})
        self.assertEqual(f.calls[-1][3]["Content-Range"], "bytes 20-24/25")
    def test_missing(self):
        with self.assertRaises(PermanentError): YouTube({}, Fake()).publish(Version("v", "l", "video", "", [self.path]))
        with self.assertRaises(PermanentError): YouTube(YT, Fake()).publish(Version("v", "l", "photo", "", ["a.jpg"]))
    def test_bad_token_permanent(self):
        with self.assertRaises(PermanentError): YouTube(YT, Fake(("POST", "oauth2", (400, {}, {"error": "invalid_grant"})))).publish(Version("v", "l", "video", "", [self.path]))


class SecretsT(unittest.TestCase):
    def test_reads_brand_secret(self):
        class SM:
            def get_secret_value(self, SecretId): self.id = SecretId; return {"SecretString": json.dumps(TG)}
        sm = SM(); self.assertEqual(brand_secret("dendo", sm)["telegram_chat_id"], "@loopvib"); self.assertEqual(sm.id, "marketing-autopilot/dendo")


if __name__ == "__main__":
    unittest.main()

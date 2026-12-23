"""LoopVib, WhatsApp and Instagram Stories adapters with mocked HTTP."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from adapters import Version, PermanentError
from adapters.loopvib import LoopVib
from adapters.whatsapp import WhatsApp
from adapters.meta import Meta
from tests.test_adapters import Fake, form, MT

LV = {"loopvib_api": "https://api.vibeloop.dendoadd.in", "loopvib_token": "J"}


class Own(unittest.TestCase):
    def test_loopvib_photo_uploads_then_posts_with_stable_id(self):
        f = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False); f.write(b"\xff\xd8img"); f.close()
        t = Fake(("POST", "/media", (200, {}, {"url": "/media/abc.jpg"})), ("POST", "/posts", (200, {}, {"id": "ap-x"})))
        out = LoopVib(LV, transport=t).publish(Version(id="9", brand="lv", kind="photo", text="Hi", media=[f.name]))
        body = json.loads(t.calls[1][2]); self.assertEqual(body["media"], [{"url": "/media/abc.jpg"}])
        self.assertEqual(body["kind"], "photo"); self.assertTrue(body["id"].startswith("ap-"))
        self.assertEqual(t.calls[1][3]["Authorization"], "Bearer J"); self.assertEqual(out["url"], "https://vibeloop.dendoadd.in/p/ap-x")

    def test_loopvib_text_and_missing_secret(self):
        t = Fake(("POST", "/posts", (200, {}, {"id": "p1"})))
        LoopVib(LV, transport=t).publish(Version(id="1", brand="lv", kind="text", text="Hello"))
        self.assertEqual(json.loads(t.calls[0][2])["kind"], "thought")
        with self.assertRaises(PermanentError): LoopVib({}, transport=Fake()).publish(Version(id="2", brand="lv", kind="text", text="x"))

    def test_whatsapp_template_to_opted_in_only(self):
        s = {"wa_token": "W", "wa_phone_number_id": "PN", "wa_template": "offer", "wa_recipients": ["919800000001", "919800000002"]}
        t = Fake(*[("POST", "/PN/messages", (200, {}, {"messages": [{"id": f"m{i}"}]})) for i in range(2)])
        out = WhatsApp(s, transport=t).publish(Version(id="5", brand="dendo", kind="photo", text="New", media=["https://x/a.jpg"]))
        b = json.loads(t.calls[0][2]); self.assertEqual(b["type"], "template"); self.assertEqual(b["template"]["components"][0]["type"], "header")
        self.assertTrue(out["external_id"].startswith("2 messages"))
        with self.assertRaises(PermanentError): WhatsApp({**s, "wa_recipients": []}, transport=Fake()).publish(Version(id="6", brand="dendo", kind="text", text="x"))

    def test_instagram_story(self):
        t = Fake(("POST", "IG/media", (200, {}, {"id": "C1"})), ("POST", "IG/media_publish", (200, {}, {"id": "M1"})), ("GET", "M1", (200, {}, {"permalink": ""})))
        Meta(MT, t, target="instagram", sleep=lambda s: None).publish(Version(id="7", brand="lv", kind="story", text="", media=["https://x/a.jpg"]))
        self.assertEqual(form(t.calls[0][2])["media_type"], "STORIES")


if __name__ == "__main__":
    unittest.main()

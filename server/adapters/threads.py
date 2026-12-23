"""Meta Threads API (official): text, image or video container -> wait (video) -> threads_publish; carousels of 2-20."""
import time
from urllib.parse import urlencode
from .base import Adapter, PermanentError, RetryableError, Version

API = "https://graph.threads.net/v1.0"


class Threads(Adapter):
    dest = "threads"
    wait_s, wait_tries = 5, 60

    def __init__(self, secret, transport=None, store=None, sleep=time.sleep):
        super().__init__(secret, **({"transport": transport} if transport else {}), store=store); self.sleep = sleep

    def _call(self, method, path, **p):
        p["access_token"] = self.secret.get("threads_token") or ""
        if not p["access_token"]:
            raise PermanentError("threads: threads_token missing in the secret")
        if method == "GET":
            return self._json("GET", f"{API}/{path}?{urlencode(p)}")
        return self._json("POST", f"{API}/{path}", self.form(p), {"Content-Type": "application/x-www-form-urlencoded"})

    def _wait(self, cid):
        for _ in range(self.wait_tries):
            s = self._call("GET", cid, fields="status").get("status")
            if s == "FINISHED": return
            if s in ("ERROR", "EXPIRED"): raise PermanentError(f"threads: container {cid} {s}")
            self.sleep(self.wait_s)
        raise RetryableError("threads: container not ready in time")

    def _item(self, uid, m, **extra):
        vid = m.lower().split("?")[0].endswith((".mp4", ".mov"))
        c = self._call("POST", f"{uid}/threads", **({"media_type": "VIDEO", "video_url": m} if vid else {"media_type": "IMAGE", "image_url": m}), **extra)["id"]
        if vid: self._wait(c)
        return c

    def _publish(self, v: Version) -> dict:
        uid = self.secret.get("threads_user_id") or "me"
        if v.kind == "reply":
            cid = self._call("POST", f"{uid}/threads", media_type="TEXT", text=v.text[:500], reply_to_id=v.reply_to)["id"]
        elif v.kind == "carousel":
            if not 2 <= len(v.media) <= 20: raise PermanentError("threads: a carousel needs 2-20 items")
            kids = [self._item(uid, m, is_carousel_item="true") for m in v.media]
            cid = self._call("POST", f"{uid}/threads", media_type="CAROUSEL", children=",".join(kids), text=v.text[:500])["id"]
        elif v.media:
            cid = self._item(uid, v.media[0], text=v.text[:500])
        else:
            cid = self._call("POST", f"{uid}/threads", media_type="TEXT", text=v.text[:500])["id"]
        mid = self._call("POST", f"{uid}/threads_publish", creation_id=cid)["id"]
        return {"external_id": mid, "url": self._call("GET", mid, fields="permalink").get("permalink", "")}

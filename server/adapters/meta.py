"""Meta Graph API (official): Instagram photo, carousel and Reels (container -> wait -> media_publish), Facebook Page photos
and videos, and comment replies on both. Media are public https URLs; Meta fetches them."""
import time
from .base import Adapter, PermanentError, RetryableError, Version

GRAPH = "https://graph.facebook.com/v21.0"


class Meta(Adapter):
    dest = "meta"
    wait_s, wait_tries = 5, 60          # Reels/video containers: poll status_code until FINISHED (max ~5 min)

    def __init__(self, secret, transport=None, store=None, target="instagram", sleep=time.sleep):
        super().__init__(secret, **({"transport": transport} if transport else {}), store=store)
        self.target, self.sleep = target, sleep
        self.dest = f"meta-{target}"

    def _call(self, method, path, **params):
        params["access_token"] = self.secret.get("meta_token") or ""
        if not params["access_token"]:
            raise PermanentError("meta: token missing in the secret")
        if method == "GET":
            from urllib.parse import urlencode
            return self._json("GET", f"{GRAPH}/{path}?{urlencode(params)}")
        return self._json("POST", f"{GRAPH}/{path}", self.form(params), {"Content-Type": "application/x-www-form-urlencoded"})

    def _publish(self, v: Version) -> dict:
        if v.kind == "reply":
            if not v.reply_to:
                raise PermanentError("meta: reply needs reply_to")
            path = f"{v.reply_to}/replies" if self.target == "instagram" else f"{v.reply_to}/comments"
            r = self._call("POST", path, message=v.text)
            return {"external_id": r["id"], "url": ""}
        return self._ig(v) if self.target == "instagram" else self._fb(v)

    # ---- Instagram ----
    def _wait(self, cid):
        for _ in range(self.wait_tries):
            s = self._call("GET", cid, fields="status_code").get("status_code")
            if s == "FINISHED":
                return
            if s in ("ERROR", "EXPIRED"):
                raise PermanentError(f"meta: container {cid} {s}")
            self.sleep(self.wait_s)
        raise RetryableError(f"meta: container {cid} not ready in time")

    def _ig(self, v):
        ig = self.secret.get("ig_user_id")
        if not ig:
            raise PermanentError("meta: ig_user_id missing in the secret")
        if not v.media:
            raise PermanentError("instagram: a post needs a photo or video")
        if v.kind == "carousel":
            if not 2 <= len(v.media) <= 10:
                raise PermanentError("instagram: a carousel needs 2-10 items")
            kids = []
            for m in v.media:
                vid = m.lower().split("?")[0].endswith((".mp4", ".mov"))
                c = self._call("POST", f"{ig}/media", is_carousel_item="true", **({"media_type": "VIDEO", "video_url": m} if vid else {"image_url": m}))["id"]
                if vid:
                    self._wait(c)
                kids.append(c)
            cid = self._call("POST", f"{ig}/media", media_type="CAROUSEL", children=",".join(kids), caption=v.text)["id"]
        elif v.kind in ("reel", "video"):
            cid = self._call("POST", f"{ig}/media", media_type="REELS", video_url=v.media[0], caption=v.text)["id"]
            self._wait(cid)
        elif v.kind == "photo":
            cid = self._call("POST", f"{ig}/media", image_url=v.media[0], caption=v.text)["id"]
        elif v.kind == "story":   # Stories: one photo or video, no caption on Instagram's side
            vid = v.media[0].lower().split("?")[0].endswith((".mp4", ".mov"))
            cid = self._call("POST", f"{ig}/media", media_type="STORIES", **({"video_url": v.media[0]} if vid else {"image_url": v.media[0]}))["id"]
            if vid:
                self._wait(cid)
        else:
            raise PermanentError(f"instagram: kind {v.kind} not supported")
        mid = self._call("POST", f"{ig}/media_publish", creation_id=cid)["id"]
        link = self._call("GET", mid, fields="permalink").get("permalink", "")
        return {"external_id": mid, "url": link}

    # ---- Facebook Page ----
    def _fb(self, v):
        page = self.secret.get("fb_page_id")
        if not page:
            raise PermanentError("meta: fb_page_id missing in the secret")
        if v.kind == "photo" and v.media:
            r = self._call("POST", f"{page}/photos", url=v.media[0], caption=v.text)
            pid = r.get("post_id") or r["id"]
        elif v.kind in ("video", "reel") and v.media:
            r = self._call("POST", f"{page}/videos", file_url=v.media[0], description=v.text)
            pid = r["id"]
        elif v.kind == "text" or not v.media:
            pid = self._call("POST", f"{page}/feed", message=v.text)["id"]
        else:
            raise PermanentError(f"facebook: kind {v.kind} not supported")
        return {"external_id": pid, "url": f"https://www.facebook.com/{pid}"}

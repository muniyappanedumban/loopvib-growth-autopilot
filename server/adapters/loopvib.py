"""LoopVib (our own app): post as the brand's LoopVib account through the app's public API. Free.

Secret keys: loopvib_api (e.g. https://api.vibeloop.dendoadd.in), loopvib_token (the brand account's sign-in token).
Media: the file is uploaded to POST /media first (the app accepts JPEG/PNG/WebP/GIF up to 5 MB, MP4/MOV/WebM up to 50 MB),
then POST /posts with our own post id, so a repeat after a lost reply returns the same post (the app's offline-outbox rule).
Nothing in the LoopVib app is changed: this only calls endpoints it already has.
"""
import hashlib, os, re, uuid
from .base import Adapter, PermanentError, Version

KIND = {"photo": "photo", "carousel": "carousel", "text": "thought", "video": "motion", "reel": "motion"}


class LoopVib(Adapter):
    dest = "loopvib"

    def _auth(self):
        api, tok = (self.secret.get("loopvib_api") or "").rstrip("/"), self.secret.get("loopvib_token")
        if not api or not tok:
            raise PermanentError("loopvib: loopvib_api or loopvib_token missing in the secret")
        return api, {"Authorization": f"Bearer {tok}"}

    def _upload(self, api, h, path):
        if not os.path.exists(path):
            raise PermanentError(f"loopvib: media file not found on this server: {os.path.basename(path)}")
        b = "----lvap" + uuid.uuid4().hex
        name = os.path.basename(path)
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode() \
            + open(path, "rb").read() + f"\r\n--{b}--\r\n".encode()
        js = self._json("POST", f"{api}/media", body, {**h, "Content-Type": f"multipart/form-data; boundary={b}"})
        return js["url"]

    def _publish(self, v: Version) -> dict:
        if v.kind not in KIND:
            raise PermanentError(f"loopvib: kind {v.kind} not supported")
        api, h = self._auth()
        urls = [self._upload(api, h, m) for m in (v.media or [])[:20]]
        pid = "ap-" + hashlib.sha256(f"{v.id}:{v.brand}".encode()).hexdigest()[:24]
        body = {"id": pid, "kind": "thought" if not urls else KIND[v.kind], "text": v.text[:2200], "audience": "public"}
        if urls:
            body["media"] = [{"url": u} for u in urls]
        import json
        js = self._json("POST", f"{api}/posts", json.dumps(body).encode(), {**h, "Content-Type": "application/json"})
        post_id = str(js.get("id") or pid)
        site = re.sub(r"//api\.", "//", api)
        return {"external_id": post_id, "url": f"{site}/p/{post_id}"}

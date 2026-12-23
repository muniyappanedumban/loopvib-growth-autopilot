"""YouTube Data API v3 resumable upload (official). OAuth refresh token from the secret -> access token -> start a resumable
session -> send the file in chunks, resuming from the server's Range after a fault. The file is a local path on our server."""
import json, os
from .base import Adapter, PermanentError, RetryableError, Version

TOKEN = "https://oauth2.googleapis.com/token"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
CHUNK = 8 * 1024 * 1024


class YouTube(Adapter):
    dest = "youtube"
    chunk = CHUNK

    def _token(self):
        s = self.secret
        if not (s.get("yt_client_id") and s.get("yt_client_secret") and s.get("yt_refresh_token")):
            raise PermanentError("youtube: OAuth client or refresh token missing in the secret")
        js = self._json("POST", TOKEN, self.form({"client_id": s["yt_client_id"], "client_secret": s["yt_client_secret"],
                        "refresh_token": s["yt_refresh_token"], "grant_type": "refresh_token"}), {"Content-Type": "application/x-www-form-urlencoded"})
        return js["access_token"]

    def _publish(self, v: Version) -> dict:
        if v.kind == "reply":   # comments.insert: a reply under a top-level comment
            if not v.reply_to:
                raise PermanentError("youtube: reply needs reply_to")
            js = self._json("POST", "https://www.googleapis.com/youtube/v3/comments?part=snippet",
                            json.dumps({"snippet": {"parentId": v.reply_to, "textOriginal": v.text[:10000]}}).encode(),
                            {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"})
            return {"external_id": js["id"], "url": ""}
        if v.kind not in ("video", "reel") or not v.media:
            raise PermanentError("youtube: only video uploads")
        path = v.media[0]
        if not os.path.isfile(path):
            raise PermanentError(f"youtube: file not found {path}")
        size = os.path.getsize(path); tok = self._token()
        meta = {"snippet": {"title": (v.title or v.text or "LoopVib")[:100], "description": v.text[:5000],
                            "tags": v.extra.get("tags", []), "categoryId": str(v.extra.get("categoryId", "22"))},
                "status": {"privacyStatus": v.extra.get("privacy", "private"), "selfDeclaredMadeForKids": False}}
        st, hd, body = self.http("POST", UPLOAD, json.dumps(meta).encode(), {"Authorization": f"Bearer {tok}",
                                 "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/*"})
        if st >= 400:
            from .base import classify
            raise classify(st)(f"youtube: start HTTP {st}: {body[:200]!r}", st)
        loc = {k.lower(): v_ for k, v_ in hd.items()}.get("location")
        if not loc:
            raise RetryableError("youtube: no upload session address")
        return self._send(loc, path, size, tok)

    def _send(self, loc, path, size, tok, tries=5):
        at = 0
        with open(path, "rb") as f:
            while True:
                f.seek(at); data = f.read(self.chunk); end = at + len(data) - 1
                st, hd, body = self.http("PUT", loc, data, {"Authorization": f"Bearer {tok}", "Content-Length": str(len(data)),
                                         "Content-Range": f"bytes {at}-{end}/{size}"})
                if st in (200, 201):
                    vid = json.loads(body)["id"]
                    return {"external_id": vid, "url": f"https://youtu.be/{vid}"}
                if st == 308:
                    rng = {k.lower(): v_ for k, v_ in hd.items()}.get("range")
                    at = int(rng.split("-")[1]) + 1 if rng else 0
                    continue
                if st >= 500 or st == 429:
                    tries -= 1
                    if tries <= 0:
                        raise RetryableError(f"youtube: upload kept failing (HTTP {st})", st)
                    st2, hd2, _ = self.http("PUT", loc, b"", {"Authorization": f"Bearer {tok}", "Content-Range": f"bytes */{size}"})
                    rng = {k.lower(): v_ for k, v_ in hd2.items()}.get("range")
                    at = int(rng.split("-")[1]) + 1 if st2 == 308 and rng else 0
                    continue
                raise PermanentError(f"youtube: upload HTTP {st}: {body[:200]!r}", st)

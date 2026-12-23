"""Bluesky AT Protocol (official, free): createSession with an app password -> uploadBlob for images -> createRecord."""
import datetime, json
from .base import Adapter, PermanentError, Version

PDS = "https://bsky.social/xrpc"


class Bluesky(Adapter):
    dest = "bluesky"

    def _publish(self, v: Version) -> dict:
        h, pw = self.secret.get("bluesky_handle"), self.secret.get("bluesky_app_password")
        if not h or not pw: raise PermanentError("bluesky: handle or app password missing")
        pds = self.secret.get("bluesky_pds", PDS)
        s = self._json("POST", f"{pds}/com.atproto.server.createSession", json.dumps({"identifier": h, "password": pw}).encode(), {"Content-Type": "application/json"})
        auth = {"Authorization": f"Bearer {s['accessJwt']}"}
        rec = {"$type": "app.bsky.feed.post", "text": v.text[:300], "createdAt": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")}
        imgs = []
        for m in v.media[:4]:
            st, hd, data = self.http("GET", m)
            if st >= 400: raise PermanentError(f"bluesky: could not read media ({st})")
            mime = {k.lower(): x for k, x in hd.items()}.get("content-type", "image/jpeg")
            if not mime.startswith("image/"): raise PermanentError("bluesky: only pictures here")
            blob = self._json("POST", f"{pds}/com.atproto.repo.uploadBlob", data, {**auth, "Content-Type": mime})["blob"]
            imgs.append({"alt": v.extra.get("alt", ""), "image": blob})
        if imgs: rec["embed"] = {"$type": "app.bsky.embed.images", "images": imgs}
        r = self._json("POST", f"{pds}/com.atproto.repo.createRecord", json.dumps({"repo": s["did"], "collection": "app.bsky.feed.post", "record": rec}).encode(), {**auth, "Content-Type": "application/json"})
        rkey = r["uri"].rsplit("/", 1)[-1]
        return {"external_id": r["uri"], "url": f"https://bsky.app/profile/{s.get('handle', h)}/post/{rkey}"}

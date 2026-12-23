"""Mastodon API (official, free): POST /api/v2/media (multipart) for each picture or video, then /api/v1/statuses."""
import json, uuid
from .base import Adapter, PermanentError, Version


class Mastodon(Adapter):
    dest = "mastodon"

    def _publish(self, v: Version) -> dict:
        base, tok = (self.secret.get("mastodon_base") or "").rstrip("/"), self.secret.get("mastodon_token")
        if not base or not tok: raise PermanentError("mastodon: server address or token missing")
        auth = {"Authorization": f"Bearer {tok}"}
        ids = []
        for m in v.media[:4]:
            st, hd, data = self.http("GET", m)
            if st >= 400: raise PermanentError(f"mastodon: could not read media ({st})")
            mime = {k.lower(): x for k, x in hd.items()}.get("content-type", "application/octet-stream")
            b = uuid.uuid4().hex
            body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{m.rsplit('/', 1)[-1] or 'media'}\"\r\nContent-Type: {mime}\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
            ids.append(self._json("POST", f"{base}/api/v2/media", body, {**auth, "Content-Type": f"multipart/form-data; boundary={b}"})["id"])
        st = {"status": v.text[:500], "visibility": v.extra.get("visibility", "public"), "media_ids": ids}
        if v.kind == "reply": st["in_reply_to_id"] = v.reply_to
        r = self._json("POST", f"{base}/api/v1/statuses", json.dumps(st).encode(), {**auth, "Content-Type": "application/json", "Idempotency-Key": v.id})
        return {"external_id": r["id"], "url": r.get("url", "")}

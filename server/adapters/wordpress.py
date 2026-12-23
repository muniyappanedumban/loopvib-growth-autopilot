"""WordPress REST API (official): upload each picture to /wp/v2/media, then create the post (featured image = first)."""
import base64, json
from .base import Adapter, PermanentError, Version


class WordPress(Adapter):
    dest = "wordpress"

    def _publish(self, v: Version) -> dict:
        site, user, pw = (self.secret.get("wp_site") or "").rstrip("/"), self.secret.get("wp_user"), self.secret.get("wp_app_password")
        if not site.startswith("https://") or not user or not pw: raise PermanentError("wordpress: https site, user or application password missing")
        auth = {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
        media = []
        for m in v.media:
            st, hd, data = self.http("GET", m)
            if st >= 400: raise PermanentError(f"wordpress: could not read media ({st})")
            mime = {k.lower(): x for k, x in hd.items()}.get("content-type", "image/jpeg")
            name = m.split("?")[0].rsplit("/", 1)[-1] or "media"
            media.append(self._json("POST", f"{site}/wp-json/wp/v2/media", data, {**auth, "Content-Type": mime, "Content-Disposition": f'attachment; filename="{name}"'}))
        html = "".join(f'<p>{line}</p>' for line in v.text.split("\n") if line.strip())
        html += "".join(f'<figure><img src="{x["source_url"]}" alt=""/></figure>' for x in media[1:])
        body = {"title": v.title or v.text[:80], "content": html, "status": v.extra.get("status", "publish")}
        if media: body["featured_media"] = media[0]["id"]
        p = self._json("POST", f"{site}/wp-json/wp/v2/posts", json.dumps(body).encode(), {**auth, "Content-Type": "application/json"})
        return {"external_id": str(p["id"]), "url": p.get("link", "")}

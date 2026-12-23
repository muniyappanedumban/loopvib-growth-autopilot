"""Pinterest API v5 (official): a pin from an image URL (or a video already uploaded as a media id) on a board."""
import json
from .base import Adapter, PermanentError, Version

API = "https://api.pinterest.com/v5"


class Pinterest(Adapter):
    dest = "pinterest"

    def _publish(self, v: Version) -> dict:
        tok, board = self.secret.get("pinterest_token"), v.extra.get("board_id") or self.secret.get("pinterest_board_id")
        if not tok or not board: raise PermanentError("pinterest: token or board id missing")
        if not v.media and not v.extra.get("media_id"): raise PermanentError("pinterest: a pin needs a picture")
        src = {"source_type": "video_id", "media_id": v.extra["media_id"], "cover_image_url": v.media[0] if v.media else ""} if v.extra.get("media_id") \
            else {"source_type": "image_url", "url": v.media[0]}
        body = {"board_id": board, "title": (v.title or v.text)[:100], "description": v.text[:800], "link": v.extra.get("link", ""), "media_source": src}
        js = self._json("POST", f"{API}/pins", json.dumps(body).encode(), {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        return {"external_id": js["id"], "url": f"https://www.pinterest.com/pin/{js['id']}/"}

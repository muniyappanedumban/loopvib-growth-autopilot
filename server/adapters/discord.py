"""Discord webhook (official, free): a message with the text and up to 10 media links shown as embeds."""
import json
from .base import Adapter, PermanentError, Version


class Discord(Adapter):
    dest = "discord"

    def _publish(self, v: Version) -> dict:
        hook = self.secret.get("discord_webhook_url")
        if not hook or not hook.startswith("https://discord.com/api/webhooks/"): raise PermanentError("discord: webhook address missing or not a Discord webhook")
        body = {"content": v.text[:2000], "allowed_mentions": {"parse": []}}
        imgs = [m for m in v.media if not m.lower().split("?")[0].endswith((".mp4", ".mov"))][:10]
        if imgs: body["embeds"] = [{"image": {"url": m}} for m in imgs]
        vids = [m for m in v.media if m not in imgs]
        if vids: body["content"] = (body["content"] + "\n" + "\n".join(vids))[:2000]
        js = self._json("POST", hook + ("&" if "?" in hook else "?") + "wait=true", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return {"external_id": js["id"], "url": f"https://discord.com/channels/{js.get('guild_id', '@me')}/{js.get('channel_id', '')}/{js['id']}"}

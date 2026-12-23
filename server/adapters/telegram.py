"""Telegram Bot API: sendMessage, sendPhoto, sendVideo. Media are public URLs (Telegram fetches them)."""
from .base import Adapter, PermanentError, RetryableError, Version

API = "https://api.telegram.org"


class Telegram(Adapter):
    dest = "telegram"

    def _publish(self, v: Version) -> dict:
        tok, chat = self.secret.get("telegram_bot_token"), self.secret.get("telegram_chat_id")
        if not tok or not chat:
            raise PermanentError("telegram: bot token or chat id missing in the secret")
        if v.kind == "text" or not v.media:
            method, body = "sendMessage", {"chat_id": chat, "text": v.text}
        elif v.kind == "photo":
            method, body = "sendPhoto", {"chat_id": chat, "photo": v.media[0], "caption": v.text[:1024]}
        elif v.kind in ("video", "reel"):
            method, body = "sendVideo", {"chat_id": chat, "video": v.media[0], "caption": v.text[:1024], "supports_streaming": "true"}
        else:
            raise PermanentError(f"telegram: kind {v.kind} not supported")
        js = self._json("POST", f"{API}/bot{tok}/{method}", self.form(body), {"Content-Type": "application/x-www-form-urlencoded"})
        if not js.get("ok"):
            code = js.get("error_code") or 400
            raise (RetryableError if code == 429 or code >= 500 else PermanentError)(f"telegram: {js.get('description')}", code, js)
        m = js["result"]; mid = str(m["message_id"]); ch = m.get("chat", {})
        url = f"https://t.me/{ch['username']}/{mid}" if ch.get("username") else ""
        return {"external_id": f"{ch.get('id', chat)}:{mid}", "url": url}

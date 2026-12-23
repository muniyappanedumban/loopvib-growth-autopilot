"""WhatsApp Business (official Cloud API). PAID per conversation by Meta for marketing messages in India, so the
platform stays OFF (seed: PAID ACCESS, no auto publish) until the owner approves the spend.

Secret keys: wa_token, wa_phone_number_id, wa_template (an approved marketing template name), wa_lang (e.g. en),
wa_recipients (list of opted-in numbers). Only people who opted in may be messaged (WhatsApp rule).
A post is sent as the approved template, with the media as its header and the caption as its first variable.
"""
import json
from .base import Adapter, PermanentError, Version

GRAPH = "https://graph.facebook.com/v21.0"


class WhatsApp(Adapter):
    dest = "whatsapp"

    def _publish(self, v: Version) -> dict:
        s = self.secret
        tok, pnid, tpl, to = s.get("wa_token"), s.get("wa_phone_number_id"), s.get("wa_template"), s.get("wa_recipients") or []
        if not (tok and pnid and tpl):
            raise PermanentError("whatsapp: wa_token, wa_phone_number_id or wa_template missing in the secret")
        if not to:
            raise PermanentError("whatsapp: no opted-in recipients (wa_recipients)")
        comps = [{"type": "body", "parameters": [{"type": "text", "text": v.text[:1000]}]}]
        if v.media:
            m = v.media[0]; vid = m.lower().split("?")[0].endswith((".mp4", ".mov"))
            comps.insert(0, {"type": "header", "parameters": [{"type": "video" if vid else "image", ("video" if vid else "image"): {"link": m}}]})
        ids = []
        for n in to[:1000]:
            body = {"messaging_product": "whatsapp", "to": str(n), "type": "template",
                    "template": {"name": tpl, "language": {"code": s.get("wa_lang") or "en"}, "components": comps}}
            js = self._json("POST", f"{GRAPH}/{pnid}/messages", json.dumps(body).encode(), {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
            ids.append(js.get("messages", [{}])[0].get("id", ""))
        return {"external_id": ids[0] if len(ids) == 1 else f"{len(ids)} messages:{ids[0]}", "url": ""}

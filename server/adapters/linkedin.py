"""LinkedIn Posts API (official) for an organisation page: text, or one image (Images API initializeUpload -> PUT -> post)."""
import json
from .base import Adapter, PermanentError, Version

API = "https://api.linkedin.com/rest"


class LinkedIn(Adapter):
    dest = "linkedin"
    version = "202411"

    def _h(self, extra=None):
        tok = self.secret.get("linkedin_token")
        if not tok: raise PermanentError("linkedin: linkedin_token missing in the secret")
        return {"Authorization": f"Bearer {tok}", "LinkedIn-Version": self.version, "X-Restli-Protocol-Version": "2.0.0",
                "Content-Type": "application/json", **(extra or {})}

    def _publish(self, v: Version) -> dict:
        org = self.secret.get("linkedin_org_urn")
        if not org: raise PermanentError("linkedin: linkedin_org_urn (urn:li:organization:<id>) missing")
        body = {"author": org, "commentary": v.text[:3000], "visibility": "PUBLIC", "lifecycleState": "PUBLISHED",
                "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []}, "isReshareDisabledByAuthor": False}
        if v.media:
            if v.kind not in ("photo", "carousel"): raise PermanentError("linkedin: only text or image posts here")
            init = self._json("POST", f"{API}/images?action=initializeUpload", json.dumps({"initializeUploadRequest": {"owner": org}}).encode(), self._h())["value"]
            st, _, data = self.http("GET", v.media[0])
            if st >= 400: raise PermanentError(f"linkedin: could not read media ({st})")
            st, _, b = self.http("PUT", init["uploadUrl"], data, {"Authorization": self._h()["Authorization"]})
            if st >= 400:
                from .base import classify; raise classify(st)(f"linkedin: image upload HTTP {st}", st)
            body["content"] = {"media": {"id": init["image"], "altText": v.extra.get("alt", "")}}
        st, hd, b = self.http("POST", f"{API}/posts", json.dumps(body).encode(), self._h())
        if st >= 400:
            from .base import classify; raise classify(st)(f"linkedin: post HTTP {st}: {b[:200]!r}", st)
        pid = {k.lower(): x for k, x in hd.items()}.get("x-restli-id", "")
        return {"external_id": pid, "url": f"https://www.linkedin.com/feed/update/{pid}" if pid else ""}

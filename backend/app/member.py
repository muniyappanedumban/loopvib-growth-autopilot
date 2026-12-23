"""People of Dendo and NexaRide (customers, drivers, vendors) without touching those apps' sign-in.

The business's own server asks for a member token: POST /m/{biz}/token with JSON {member, role, zone, plan, ts}
and header X-Signature = hex HMAC-SHA256(CX_KEY_<BIZ>, raw body). The key lives only in the server environment.
The token (12 h) is "<payload>.<sig>"; the app sends it as  Authorization: Member <token>.
Members are opaque references like "customer:8812"; no phone numbers or names are stored here.
Admins can make a clearly marked test member (member "test:<n>") to check the flows before the apps connect.
"""
import base64, hashlib, hmac, json, os, time
from fastapi import HTTPException, Header, Request

ROLES = ("customer", "driver", "vendor")
TTL = 12 * 3600


def _bizkey(biz):
    k = os.environ.get(f"CX_KEY_{biz.upper()}")
    return k.encode() if k else None


def _server_key():
    k = os.environ.get("AUTOPILOT_LINK_KEY") or os.environ.get("CX_SERVER_KEY")
    if not k:
        from server import library
        return hashlib.sha256(library._key() + b"member").digest()
    return hashlib.sha256(k.encode() + b"member").digest()


def mint(biz, member, role, zone="", plan="", now=None):
    p = {"b": biz, "m": member[:80], "r": role, "z": (zone or "")[:60], "p": (plan or "")[:40], "e": int((now or time.time()) + TTL)}
    raw = base64.urlsafe_b64encode(json.dumps(p, separators=(",", ":")).encode()).decode().rstrip("=")
    return raw + "." + hmac.new(_server_key(), raw.encode(), hashlib.sha256).hexdigest()[:40]


def parse(tok, now=None):
    try:
        raw, sig = tok.rsplit(".", 1)
        if not hmac.compare_digest(hmac.new(_server_key(), raw.encode(), hashlib.sha256).hexdigest()[:40], sig):
            return None
        p = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        return p if p["e"] >= (now or time.time()) else None
    except Exception:
        return None


def check_biz_signature(biz, body: bytes, sig: str):
    key = _bizkey(biz)
    if not key:
        raise HTTPException(503, "this business is not connected yet (no key on the server)")
    if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).hexdigest(), sig or ""):
        raise HTTPException(401, "bad signature")


def member_dep(biz_param="biz"):
    def dep(request: Request, authorization: str = Header(default="")):
        if not authorization.startswith("Member "):
            raise HTTPException(401, "member sign-in needed")
        p = parse(authorization[7:].strip())
        if not p or p["b"] != request.path_params.get(biz_param):
            raise HTTPException(401, "member sign-in expired or for another business")
        return {"biz": p["b"], "member": p["m"], "role": p["r"], "zone": p["z"], "plan": p["p"]}
    return dep

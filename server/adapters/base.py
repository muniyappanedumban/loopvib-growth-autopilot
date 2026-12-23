"""One interface for every destination: publish(version) -> {"external_id", "url"}.

- A Version is one ready piece of content for one destination (text, media, kind).
- Errors are mapped to RetryableError (try again later: rate limit, timeout, 5xx) or PermanentError (fix needed: bad token, bad media, 4xx).
- idem_key(version, dest) gives one stable key per version per destination. The adapter remembers keys it already published
  (a store with get/put, e.g. the jobs table), so a retried job never posts twice.
- Tokens come only from AWS Secrets Manager, secret "marketing-autopilot/<brand>" (see secrets.py); never from code or files.
"""
import hashlib, json, socket, urllib.error, urllib.parse, urllib.request
from dataclasses import dataclass, field


class PublishError(Exception):
    retry = False
    def __init__(self, msg, status=None, body=None):
        super().__init__(msg); self.status, self.body = status, body

class RetryableError(PublishError):
    retry = True

class PermanentError(PublishError):
    retry = False


@dataclass
class Version:
    id: str                         # content version id from the backend
    brand: str                      # dendo | nxaride | loopvib
    kind: str                       # text | photo | video | carousel | reel | reply
    text: str = ""
    media: list = field(default_factory=list)   # public https URLs (Meta, Telegram) or local file paths (YouTube)
    title: str = ""                 # YouTube title
    reply_to: str = ""              # comment id, for kind == "reply"
    extra: dict = field(default_factory=dict)


def idem_key(v: Version, dest: str) -> str:
    raw = json.dumps([dest, v.brand, v.id, v.kind, v.text, v.media, v.title, v.reply_to], sort_keys=True)
    return f"{dest}:{v.brand}:{v.id}:" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def classify(status, body=""):
    """HTTP status -> error class. 408/425/429 and 5xx are retried; other 4xx are permanent."""
    if status is None or status in (408, 425, 429) or status >= 500:
        return RetryableError
    return PermanentError


def http(method, url, data=None, headers=None, timeout=60):
    """Small urllib transport: returns (status, headers, body_bytes). Network faults raise RetryableError."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
        raise RetryableError(f"network: {e}")


class MemoryStore:
    """Default idempotency store (tests, one-off runs). The jobs runner passes its Postgres-backed store instead."""
    def __init__(self): self.d = {}
    def get(self, k): return self.d.get(k)
    def put(self, k, v): self.d[k] = v


class Adapter:
    dest = "base"

    def __init__(self, secret: dict, transport=http, store=None):
        self.secret, self.http, self.store = secret, transport, store or MemoryStore()

    def publish(self, v: Version) -> dict:
        k = idem_key(v, self.dest)
        done = self.store.get(k)
        if done:
            return done
        out = self._publish(v)
        self.store.put(k, out)
        return out

    def _publish(self, v: Version) -> dict:
        raise NotImplementedError

    def _json(self, method, url, data=None, headers=None):
        status, _, body = self.http(method, url, data=data, headers=headers or {})
        try:
            js = json.loads(body or b"{}")
        except ValueError:
            js = {"raw": (body or b"")[:300].decode(errors="replace")}
        if status >= 400:
            raise classify(status, js)(f"{self.dest} HTTP {status}: {str(js)[:300]}", status, js)
        return js

    @staticmethod
    def form(d):
        return urllib.parse.urlencode({k: v for k, v in d.items() if v not in (None, "")}).encode()

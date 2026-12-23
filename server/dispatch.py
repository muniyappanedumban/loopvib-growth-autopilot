"""Job -> adapter, for backend.app.worker.run_due(eng, publish).

    from server.dispatch import make_publish
    run_due(eng, make_publish(eng))

For one publishing_jobs row: look up the post version, the connected account and the platform; pick the adapter; load the
token from AWS Secrets Manager (account.secret_ref, else "marketing-autopilot/<brand>"); publish.
- adapters.RetryableError -> backend.app.worker.RetryableError (the worker tries again, up to MAX_ATTEMPTS).
- Anything else is permanent (the worker marks the job failed).
- Idempotency: the job's own publishing_jobs.idem_key row is the store. If that row already holds an external_id, the post
  went out before (for example the worker died after posting) and it is returned again instead of posting twice.
Media: content_assets.storage_key -> public URL under AUTOPILOT_MEDIA_BASE (Meta and Telegram fetch URLs);
YouTube needs a local file under AUTOPILOT_MEDIA_DIR."""
import json, os
from sqlalchemy import select, update
from backend.app import db
from backend.app.worker import RetryableError as WorkerRetry
from server.adapters import RetryableError, Version
from server.adapters.telegram import Telegram
from server.adapters.meta import Meta
from server.adapters.loopvib import LoopVib
from server.adapters.whatsapp import WhatsApp
from server.adapters.youtube import YouTube
from server.adapters.threads import Threads
from server.adapters.linkedin import LinkedIn
from server.adapters.pinterest import Pinterest
from server.adapters.bluesky import Bluesky
from server.adapters.mastodon import Mastodon
from server.adapters.discord import Discord
from server.adapters.wordpress import WordPress


def _meta(target):
    return lambda secret, store: Meta(secret, store=store, target=target)

ADAPTERS = {
    "telegram": lambda secret, store: Telegram(secret, store=store),
    "instagram": _meta("instagram"),
    "facebook": _meta("facebook"),
    "youtube": lambda secret, store: YouTube(secret, store=store),
    "threads": lambda secret, store: Threads(secret, store=store),
    "linkedin": lambda secret, store: LinkedIn(secret, store=store),
    "pinterest": lambda secret, store: Pinterest(secret, store=store),
    "bluesky": lambda secret, store: Bluesky(secret, store=store),
    "mastodon": lambda secret, store: Mastodon(secret, store=store),
    "discord": lambda secret, store: Discord(secret, store=store),
    "wordpress": lambda secret, store: WordPress(secret, store=store),
    "loopvib": lambda secret, store: LoopVib(secret, store=store),
    "whatsapp": lambda secret, store: WhatsApp(secret, store=store),   # paid by Meta: platform stays off until the owner approves
}
# No adapter on purpose: X needs paid API access (stays off); ShareChat, Moj and Josh are hand-off only (a person posts).
NO_ADAPTER = {"x": "X needs paid API access: it stays off", "sharechat": "hand-off only: a person posts it",
              "moj": "hand-off only: a person posts it", "josh": "hand-off only: a person posts it", "tiktok": "not available in India"}


def load_secret(name):
    import boto3
    sm = boto3.client("secretsmanager", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
    return json.loads(sm.get_secret_value(SecretId=name)["SecretString"])


class JobStore:
    """Idempotency store backed by the job's publishing_jobs row (no extra table)."""
    def __init__(self, eng, job_id):
        self.eng, self.job_id = eng, job_id

    def get(self, _key):
        with self.eng.begin() as c:
            r = c.execute(select(db.publishing_jobs.c.external_id, db.publishing_jobs.c.external_url)
                          .where(db.publishing_jobs.c.id == self.job_id)).first()
        return {"external_id": r[0], "url": r[1] or ""} if r and r[0] else None

    def put(self, _key, out):
        with self.eng.begin() as c:   # saved at once, so a crash before the worker's own write cannot cause a second post
            c.execute(update(db.publishing_jobs).where(db.publishing_jobs.c.id == self.job_id)
                      .values(external_id=out["external_id"], external_url=out.get("url")))


def _media(asset, platform):
    if not asset:
        return [], "text"
    meta = asset["meta"] or {}
    keys = meta.get("items") or [asset["storage_key"]]
    if platform == "youtube":
        base = os.environ.get("AUTOPILOT_MEDIA_DIR", "")
        media = [os.path.join(base, k) for k in keys]
    else:
        base = os.environ.get("AUTOPILOT_MEDIA_BASE", "").rstrip("/")
        media = [k if k.startswith("https://") else f"{base}/{k}" for k in keys]
    kind = meta.get("post_kind") or ("carousel" if len(keys) > 1 else asset["kind"])
    return media, {"image": "photo", "photo": "photo", "video": "video", "reel": "reel", "carousel": "carousel"}.get(kind, kind)


def build(c, job):
    v = c.execute(select(db.post_versions).where(db.post_versions.c.id == job["version_id"])).mappings().first()
    a = c.execute(select(db.connected_accounts).where(db.connected_accounts.c.id == job["account_id"])).mappings().first()
    if not v or not a:
        raise ValueError("job points to a missing version or account")
    if v["platform_id"] != a["platform_id"]:
        raise ValueError(f"version is for {v['platform_id']} but the account is {a['platform_id']}")
    p = c.execute(select(db.platforms).where(db.platforms.c.id == a["platform_id"])).mappings().first()
    if not p or not p["enabled"]:
        raise ValueError(f"platform {a['platform_id']} is not enabled")
    post = c.execute(select(db.posts).where(db.posts.c.id == v["post_id"])).mappings().first()
    asset = c.execute(select(db.content_assets).where(db.content_assets.c.id == v["asset_id"])).mappings().first() if v["asset_id"] else None
    media, kind = _media(asset, p["id"])
    return a, p["id"], Version(id=str(v["id"]), brand=a["brand_id"], kind=kind, text=v["caption"], media=media, title=post["title"] if post else "")


def make_publish(eng, secrets=load_secret, adapters=ADAPTERS):
    def publish(job):
        with eng.begin() as c:
            acct, platform, version = build(c, job)
        if platform in NO_ADAPTER:
            raise ValueError(f"{platform}: {NO_ADAPTER[platform]}")
        if platform not in adapters:
            raise ValueError(f"no adapter for {platform}")
        secret = secrets(acct["secret_ref"] or f"marketing-autopilot/{acct['brand_id']}")
        try:
            return adapters[platform](secret, JobStore(eng, job["id"])).publish(version)
        except RetryableError as e:
            raise WorkerRetry(str(e)) from e
    return publish

"""Page check: real follower numbers for our own pages, and which kind of post works best.

- snapshot(eng): once a day (cron) asks the official APIs for followers and post counts:
    Instagram: GET graph /{ig_user_id}?fields=followers_count,media_count   (meta_token, ig_user_id)
    YouTube:   GET youtube/v3/channels?part=statistics&forHandle=<handle>&key=<yt_api_key>   (free key, public numbers)
  Keys come from Secrets Manager marketing-autopilot/<brand>; a page without keys is skipped (never a made-up number).
- report(eng, brand): the follower history, plus average real engagement per kind of post (photo, video, made from
  photos, face series) over 28 days, and the best kind. The planner reads best_kind() to lean towards what works.
"""
import json, logging
from datetime import datetime, date, timedelta
from urllib.parse import urlencode
from sqlalchemy import Table, Column, Integer, String, Date, select, func, UniqueConstraint
from backend.app import db
from server.adapters.base import http as default_http

log = logging.getLogger("autopilot.pagecheck")
PAGES = {"dendo": [("instagram", "@dendo.app"), ("youtube", "@dendo-y4w")], "nxa": [("instagram", "@nxaride")], "lv": [("instagram", "LoopVib")]}
ENGAGE = ("likes", "comments", "shares", "saved", "total_interactions", "favorites")

stats = Table("page_stats", db.metadata,
    Column("id", Integer, primary_key=True), Column("brand", String(10), nullable=False), Column("platform", String(20), nullable=False),
    Column("day", Date, nullable=False), Column("followers", Integer), Column("posts", Integer),
    UniqueConstraint("brand", "platform", "day"))


def _get(t, url):
    st, _, body = t("GET", url, None, {})
    try:
        return st, json.loads(body or b"{}")
    except ValueError:
        return st, {}


def fetch(brand, platform, handle, secret, transport=default_http):
    """(followers, posts) from the official API, or None when keys are missing or the call fails."""
    if platform == "instagram" and secret.get("meta_token") and secret.get("ig_user_id"):
        st, js = _get(transport, f"https://graph.facebook.com/v21.0/{secret['ig_user_id']}?" +
                      urlencode({"fields": "followers_count,media_count", "access_token": secret["meta_token"]}))
        if st == 200 and "followers_count" in js:
            return int(js["followers_count"]), int(js.get("media_count") or 0)
    if platform == "youtube" and secret.get("yt_api_key"):
        st, js = _get(transport, "https://www.googleapis.com/youtube/v3/channels?" +
                      urlencode({"part": "statistics", "forHandle": handle, "key": secret["yt_api_key"]}))
        it = (js.get("items") or [{}])[0].get("statistics", {}) if st == 200 else {}
        if "subscriberCount" in it:
            return int(it["subscriberCount"]), int(it.get("videoCount") or 0)
    return None


def snapshot(eng, load=None, transport=default_http, today=None):
    if load is None:
        from server.dispatch import load_secret as load
    today = today or date.today(); saved = 0
    for brand, pages in PAGES.items():
        try:
            sec = load(f"marketing-autopilot/{brand}")
        except Exception:
            continue
        for plat, handle in pages:
            got = fetch(brand, plat, handle, sec, transport)
            if not got:
                continue
            with eng.begin() as c:
                c.execute(stats.delete().where(stats.c.brand == brand, stats.c.platform == plat, stats.c.day == today))
                c.execute(stats.insert().values(brand=brand, platform=plat, day=today, followers=got[0], posts=got[1]))
            saved += 1
    return saved


def _kind_of(meta, kind):
    tags = (meta or {}).get("tags") or []
    if "made from photos" in tags:
        return "made from photos"
    if "face series" in tags:
        return "face series"
    return kind or "text"


def by_kind(c, brand, days=28):
    S, J, V, P, A = db.analytics_snapshots, db.publishing_jobs, db.post_versions, db.posts, db.content_assets
    since = datetime.utcnow() - timedelta(days=days)
    rows = c.execute(select(J.c.id, A.c.kind, A.c.meta, func.sum(S.c.value)).select_from(
        S.join(J, J.c.id == S.c.job_id).join(V, V.c.id == J.c.version_id).join(P, P.c.id == V.c.post_id)
        .outerjoin(A, A.c.id == V.c.asset_id)).where(P.c.brand_id == brand, S.c.at >= since, S.c.metric.in_(ENGAGE))
        .group_by(J.c.id, A.c.kind, A.c.meta)).all()
    agg = {}
    for _, kind, meta, total in rows:
        k = _kind_of(meta, kind); a = agg.setdefault(k, [0, 0]); a[0] += int(total or 0); a[1] += 1
    return {k: {"posts": n, "avg_engagement": round(t / n)} for k, (t, n) in agg.items()}


def best_kind(c, brand):
    k = by_kind(c, brand)
    good = {x: v for x, v in k.items() if v["posts"] >= 3}          # at least 3 real posts before choosing
    return max(good, key=lambda x: good[x]["avg_engagement"]) if good else None


def report(eng, brand):
    with eng.connect() as c:
        hist = [{"platform": r.platform, "day": str(r.day), "followers": r.followers, "posts": r.posts}
                for r in c.execute(select(stats).where(stats.c.brand == brand).order_by(stats.c.day))]
        kinds = by_kind(c, brand); best = best_kind(c, brand)
    pages = []
    for plat, handle in PAGES.get(brand, []):
        h = [x for x in hist if x["platform"] == plat]
        week = [x for x in h if x["day"] >= str(date.today() - timedelta(days=7))]
        pages.append({"platform": plat, "handle": handle, "followers": h[-1]["followers"] if h else None,
                      "week_change": (h[-1]["followers"] - week[0]["followers"]) if len(week) >= 2 else None, "history": h[-30:]})
    return {"pages": pages, "by_kind": kinds, "best_kind": best}


if __name__ == "__main__":
    import os
    print({"pages_saved": snapshot(db.make_engine(os.environ["AUTOPILOT_DB_URL"]))})

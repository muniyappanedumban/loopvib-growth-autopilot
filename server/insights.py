"""Analytics sync: real numbers per published job, from each platform's official insights API.

sync(eng) reads every published job that has an external_id, asks its platform for metrics and stores one row per metric in
analytics_snapshots (job_id, at, metric, value, source). A metric the platform does not give (not supported, too new,
no permission) is skipped, never stored as 0. A platform error for one job is logged and the other jobs go on.
Run from cron, e.g. every 6 hours:  python -m server.insights"""
import datetime, json, logging
from urllib.parse import urlencode, quote
from sqlalchemy import select
from backend.app import db
from server.adapters.base import http as default_http, PublishError
from server.dispatch import load_secret

log = logging.getLogger("autopilot.insights")
GRAPH, THREADS = "https://graph.facebook.com/v21.0", "https://graph.threads.net/v1.0"


def _get(transport, url, headers=None):
    st, _, body = transport("GET", url, None, headers or {})
    try:
        js = json.loads(body or b"{}")
    except ValueError:
        js = {}
    return st, js


def _num(x):
    try:
        return int(x) if x is not None and str(x).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _graph_metrics(transport, base, obj, token, metrics):
    """Asks one metric at a time, so one the platform refuses does not hide the others."""
    out = {}
    for m in metrics:
        st, js = _get(transport, f"{base}/{obj}/insights?{urlencode({'metric': m, 'access_token': token})}")
        if st >= 400:
            continue
        for row in js.get("data", []):
            vals = row.get("values") or [{}]
            v = _num(vals[-1].get("value")) if "values" in row else _num(row.get("total_value", {}).get("value"))
            if v is not None:
                out[row.get("name", m)] = v
    return out


def instagram(job, s, t):
    return _graph_metrics(t, GRAPH, job["external_id"], s.get("meta_token", ""), ["reach", "views", "saved", "shares", "likes", "comments", "total_interactions"])


def facebook(job, s, t):
    return _graph_metrics(t, GRAPH, job["external_id"], s.get("meta_token", ""), ["post_impressions_unique", "post_clicks", "post_video_views"])


def threads(job, s, t):
    return _graph_metrics(t, THREADS, job["external_id"], s.get("threads_token", ""), ["views", "likes", "replies", "reposts", "quotes", "shares"])


def _youtube(job, s, t):
    st, _, body = t("POST", "https://oauth2.googleapis.com/token", urlencode({"client_id": s.get("yt_client_id", ""), "client_secret": s.get("yt_client_secret", ""),
                    "refresh_token": s.get("yt_refresh_token", ""), "grant_type": "refresh_token"}).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    if st >= 400:
        return {}
    tok = json.loads(body)["access_token"]
    st, js = _get(t, f"https://www.googleapis.com/youtube/v3/videos?part=statistics&id={quote(job['external_id'])}", {"Authorization": f"Bearer {tok}"})
    stats = (js.get("items") or [{}])[0].get("statistics", {}) if st < 400 else {}
    names = {"viewCount": "views", "likeCount": "likes", "commentCount": "comments", "favoriteCount": "favorites"}
    return {names[k]: _num(v) for k, v in stats.items() if k in names and _num(v) is not None}


def linkedin(job, s, t):
    org = s.get("linkedin_org_urn", "")
    q = f"q=organizationalEntity&organizationalEntity={quote(org)}&shares=List({quote(job['external_id'])})"
    st, js = _get(t, f"https://api.linkedin.com/rest/organizationalEntityShareStatistics?{q}",
                  {"Authorization": f"Bearer {s.get('linkedin_token', '')}", "LinkedIn-Version": "202411", "X-Restli-Protocol-Version": "2.0.0"})
    el = (js.get("elements") or [{}])[0].get("totalShareStatistics", {}) if st < 400 else {}
    names = {"impressionCount": "impressions", "uniqueImpressionsCount": "reach", "clickCount": "clicks", "likeCount": "likes", "commentCount": "comments", "shareCount": "shares"}
    return {names[k]: _num(v) for k, v in el.items() if k in names and _num(v) is not None}


def pinterest(job, s, t, today=None):
    today = today or datetime.date.today()
    q = urlencode({"start_date": str(today - datetime.timedelta(days=89)), "end_date": str(today), "metric_types": "IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK"})
    st, js = _get(t, f"https://api.pinterest.com/v5/pins/{quote(job['external_id'])}/analytics?{q}", {"Authorization": f"Bearer {s.get('pinterest_token', '')}"})
    summ = js.get("all", {}).get("summary_metrics", {}) if st < 400 else {}
    return {k.lower(): _num(v) for k, v in summ.items() if _num(v) is not None}


FETCH = {"instagram": instagram, "facebook": facebook, "threads": threads, "youtube": _youtube, "linkedin": linkedin, "pinterest": pinterest}


def sync(eng, secrets=load_secret, transport=default_http, fetch=FETCH, now=None):
    """Returns {job_id: number of metrics stored}."""
    with eng.connect() as c:
        rows = c.execute(select(db.publishing_jobs.c.id, db.publishing_jobs.c.external_id, db.connected_accounts.c.platform_id,
                                db.connected_accounts.c.brand_id, db.connected_accounts.c.secret_ref)
                         .join(db.connected_accounts, db.connected_accounts.c.id == db.publishing_jobs.c.account_id)
                         .where(db.publishing_jobs.c.status == "published", db.publishing_jobs.c.external_id.is_not(None))).mappings().all()
    done, cache = {}, {}
    for j in rows:
        f = fetch.get(j["platform_id"])
        if not f:
            continue
        name = j["secret_ref"] or f"marketing-autopilot/{j['brand_id']}"
        try:
            sec = cache[name] if name in cache else cache.setdefault(name, secrets(name))
            got = f(dict(j), sec, transport)
        except (PublishError, KeyError, ValueError, OSError) as e:
            log.warning("insights for job %s: %s", j["id"], e)
            continue
        got = {k: v for k, v in got.items() if isinstance(v, int)}
        if got:
            with eng.begin() as c:
                for m, v in got.items():
                    c.execute(db.analytics_snapshots.insert().values(job_id=j["id"], metric=m[:40], value=v, source=j["platform_id"],
                                                                     **({"at": now} if now else {})))
        done[j["id"]] = len(got)
    return done


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(sync(db.make_engine()))

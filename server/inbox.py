"""Comment inbox and FAQ replies.

pull(eng) reads new comments on published Instagram, Facebook, Threads and YouTube jobs into the comments table (ext_id unique,
so a comment is stored once), sorts each one and, only when the "Reply to FAQ comments" rule is on, answers questions and
praise that match a brand FAQ. Complaints go to a person (status escalated) and are never answered automatically; spam is hidden.
Sorting is by rules first; the local Ollama (OLLAMA_URL, free) is asked only when no rule matches and it is reachable.
reply(eng, comment_id, text, user_id) sends one reply through the platform adapter; a comment already answered is not answered again.
Run from cron, e.g. every 10 minutes:  python -m server.inbox"""
import datetime, json, logging, os, re, urllib.request
from urllib.parse import urlencode, quote
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from backend.app import db
from server.adapters import Version
from server.adapters.base import http as default_http, PublishError
from server.dispatch import ADAPTERS, load_secret

log = logging.getLogger("autopilot.inbox")
HERE = os.path.dirname(os.path.abspath(__file__))
GRAPH, THREADS = "https://graph.facebook.com/v21.0", "https://graph.threads.net/v1.0"
BRAND_KEY = {"dendo": "dendo", "nxa": "nxaride", "lv": "loopvib"}     # backend brand id -> brands.json key
RULE = "rule_reply_faq"                                               # settings key; missing = OFF

SPAM = re.compile(r"https?://|www\.|follow me|follow back|dm (me )?for|earn money|crypto|giveaway|check my (page|profile)|whatsapp me|\bpromo code\b", re.I)
COMPLAINT = re.compile(r"worst|refund|cheat|fraud|scam|late|cold food|not (delivered|received|working)|never came|rude|bad service|problem|complain|angry|waste|money back|cancel(led)? my|overcharg|hidden charge", re.I)
QUESTION = re.compile(r"\?|\b(how|what|when|where|which|why|price|cost|rate|charge|available|enga|evlo|eppo|epdi|yaaru|link|download|app|order|book|delivery in)\b", re.I)
PRAISE = re.compile(r"super|semma|awesome|great|nice|love|best|thanks|thank you|amazing|good job|mass|vera level|kalakkal|🔥|❤|😍|👏", re.I)


def faq(brand):
    with open(os.path.join(HERE, "brands.json")) as f:
        return json.load(f)["brands"].get(BRAND_KEY.get(brand, brand), {}).get("faq", {})


def faq_match(brand, text):
    t = text.lower()
    for keys, answer in faq(brand).items():
        if any(k and re.search(r"\b" + re.escape(k) + r"\b", t) for k in keys.split("|")):
            return answer
    return None


def ollama_kind(text, url=None, timeout=8):
    url = url or os.environ.get("OLLAMA_URL")
    if not url:
        return None
    body = json.dumps({"model": os.environ.get("INBOX_MODEL", "qwen2.5:3b"), "stream": False, "options": {"temperature": 0},
                       "prompt": "Sort this social media comment into exactly one word: spam, complaint, question, praise or other.\nComment: "
                                 + text[:500] + "\nOne word:"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + "/api/generate", body, {"Content-Type": "application/json"}), timeout=timeout) as r:
            w = json.loads(r.read()).get("response", "").strip().lower()
    except Exception:   # the model is optional: no answer means "other"
        return None
    w = re.sub(r"[^a-z]", "", w.split()[0]) if w else ""
    return w if w in ("spam", "complaint", "question", "praise", "other") else None


def classify(text, llm=ollama_kind):
    """Complaint wins over everything: a person must see it."""
    if COMPLAINT.search(text): return "complaint"
    if SPAM.search(text): return "spam"
    if QUESTION.search(text): return "question"
    if PRAISE.search(text): return "praise"
    return llm(text) or "other"


# ---------- fetchers: return [{ext_id, author, text, at}] ----------
def _get(t, url, headers=None):
    st, _, body = t("GET", url, None, headers or {})
    if st >= 400:
        raise PublishError(f"HTTP {st}", st)
    return json.loads(body or b"{}")


def _ts(x):
    if not x: return None
    try:
        return datetime.datetime.fromisoformat(str(x).replace("Z", "+00:00").replace("+0000", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def ig(job, s, t):
    js = _get(t, f"{GRAPH}/{job['external_id']}/comments?" + urlencode({"fields": "id,text,username,timestamp", "access_token": s.get("meta_token", "")}))
    return [{"ext_id": c["id"], "author": c.get("username"), "text": c.get("text", ""), "at": _ts(c.get("timestamp"))} for c in js.get("data", [])]


def fb(job, s, t):
    js = _get(t, f"{GRAPH}/{job['external_id']}/comments?" + urlencode({"fields": "id,message,from,created_time", "access_token": s.get("meta_token", "")}))
    return [{"ext_id": c["id"], "author": (c.get("from") or {}).get("name"), "text": c.get("message", ""), "at": _ts(c.get("created_time"))} for c in js.get("data", [])]


def th(job, s, t):
    js = _get(t, f"{THREADS}/{job['external_id']}/replies?" + urlencode({"fields": "id,text,username,timestamp", "access_token": s.get("threads_token", "")}))
    return [{"ext_id": c["id"], "author": c.get("username"), "text": c.get("text", ""), "at": _ts(c.get("timestamp"))} for c in js.get("data", [])]


def yt(job, s, t):
    st, _, body = t("POST", "https://oauth2.googleapis.com/token", urlencode({"client_id": s.get("yt_client_id", ""), "client_secret": s.get("yt_client_secret", ""),
                    "refresh_token": s.get("yt_refresh_token", ""), "grant_type": "refresh_token"}).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    if st >= 400:
        raise PublishError(f"youtube token HTTP {st}", st)
    tok = json.loads(body)["access_token"]
    js = _get(t, f"https://www.googleapis.com/youtube/v3/commentThreads?part=snippet&maxResults=100&videoId={quote(job['external_id'])}", {"Authorization": f"Bearer {tok}"})
    out = []
    for it in js.get("items", []):
        sn = it["snippet"]["topLevelComment"]["snippet"]
        out.append({"ext_id": it["snippet"]["topLevelComment"]["id"], "author": sn.get("authorDisplayName"), "text": sn.get("textOriginal", ""), "at": _ts(sn.get("publishedAt"))})
    return out


FETCH = {"instagram": ig, "facebook": fb, "threads": th, "youtube": yt}


def _setting(c, key):
    return c.execute(select(db.settings.c.value).where(db.settings.c.key == key)).scalar()


def _secret_name(acct):
    return acct["secret_ref"] or f"marketing-autopilot/{acct['brand_id']}"


def reply(eng, cid, text, user_id=None, secrets=load_secret, adapters=ADAPTERS):
    """One reply per comment. Returns the stored row; raises ValueError for a comment that cannot be answered."""
    text = (text or "").strip()
    if not 1 <= len(text) <= 2000:
        raise ValueError("a reply needs 1-2000 characters")
    with eng.begin() as c:
        cm = c.execute(select(db.comments).where(db.comments.c.id == cid)).mappings().first()
        if not cm:
            raise LookupError("no such comment")
        if cm["status"] == "replied" or cm["reply_ext_id"]:
            return dict(cm)
        if _setting(c, "emergency_stop"):
            raise ValueError("emergency stop is on")
        acct = c.execute(select(db.connected_accounts).join(db.publishing_jobs, db.publishing_jobs.c.account_id == db.connected_accounts.c.id)
                         .where(db.publishing_jobs.c.id == cm["job_id"])).mappings().first()
        # claim the comment first, so two staff (or staff and the robot) cannot both answer it
        n = c.execute(update(db.comments).where(db.comments.c.id == cid, db.comments.c.reply_ext_id.is_(None), db.comments.c.status != "sending")
                      .values(status="sending")).rowcount
        if not n:
            raise ValueError("someone is already answering this comment")
    try:
        mk = adapters.get(cm["platform"])
        if not mk:
            raise ValueError(f"no reply adapter for {cm['platform']}")
        out = mk(secrets(_secret_name(acct)), None).publish(Version(id=f"reply-{cm['ext_id']}", brand=acct["brand_id"], kind="reply", text=text, reply_to=cm["ext_id"]))
    except Exception:
        with eng.begin() as c:
            c.execute(update(db.comments).where(db.comments.c.id == cid).values(status=cm["status"]))
        raise
    with eng.begin() as c:
        c.execute(update(db.comments).where(db.comments.c.id == cid).values(status="replied", reply_text=text, reply_ext_id=out["external_id"],
                  replied_at=datetime.datetime.utcnow(), replied_by=user_id))
        c.execute(db.audit_log.insert().values(user_id=user_id, action="comment.reply" if user_id else "comment.autoreply", target=str(cid), detail={}, ok=True))
        return dict(c.execute(select(db.comments).where(db.comments.c.id == cid)).mappings().first())


def pull(eng, secrets=load_secret, transport=default_http, fetch=FETCH, adapters=ADAPTERS, llm=ollama_kind):
    """Returns {"new": n, "auto_replied": n, "escalated": n}."""
    out = {"new": 0, "auto_replied": 0, "escalated": 0}
    with eng.connect() as c:
        jobs = c.execute(select(db.publishing_jobs.c.id, db.publishing_jobs.c.external_id, db.connected_accounts.c.platform_id,
                                db.connected_accounts.c.brand_id, db.connected_accounts.c.secret_ref)
                         .join(db.connected_accounts, db.connected_accounts.c.id == db.publishing_jobs.c.account_id)
                         .where(db.publishing_jobs.c.status == "published", db.publishing_jobs.c.external_id.is_not(None),
                                db.connected_accounts.c.platform_id.in_(list(fetch)))).mappings().all()
        auto_on = bool(_setting(c, RULE)) and not _setting(c, "emergency_stop")
    cache = {}
    for j in jobs:
        name = _secret_name(j)
        try:
            sec = cache[name] if name in cache else cache.setdefault(name, secrets(name))
            items = fetch[j["platform_id"]](dict(j), sec, transport)
        except (PublishError, KeyError, ValueError, OSError) as e:
            log.warning("comments for job %s: %s", j["id"], e)
            continue
        for it in items:
            if not it.get("text"):
                continue
            kind = classify(it["text"], llm)
            status = {"spam": "hidden", "complaint": "escalated"}.get(kind, "new")
            try:
                with eng.begin() as c:
                    cid = c.execute(db.comments.insert().values(job_id=j["id"], platform=j["platform_id"], ext_id=str(it["ext_id"])[:200],
                                    author=(it.get("author") or "")[:200], text=it["text"][:5000], at=it.get("at"), kind=kind, status=status)).inserted_primary_key[0]
            except IntegrityError:
                continue          # seen before
            out["new"] += 1
            out["escalated"] += status == "escalated"
            if auto_on and kind in ("question", "praise"):
                ans = faq_match(j["brand_id"], it["text"])
                if ans:
                    try:
                        reply(eng, cid, ans, None, secrets=lambda n: sec, adapters=adapters); out["auto_replied"] += 1
                    except Exception as e:
                        log.warning("auto reply %s: %s", cid, e)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(pull(db.make_engine()))

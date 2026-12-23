"""One-tap campaign runner: a running campaign makes tomorrow's posts by itself, every day, for 7 or 30 days.

plan(eng, now) is run every hour (cron): for each running campaign that has no drafts yet for tomorrow (India time) it
  - picks topics by rotation: the brand pitch, its zones/cities and a weekly theme list,
  - writes each post with the same writer as /write (local Ollama, else the template), never repeating a caption the brand
    used in the last 30 days,
  - creates the post with one version per platform, and one publishing job per version and connected account at that
    platform's best hour (top hour by reach in the last 14 days of analytics_snapshots; else a default hour).
approval_mode "each": posts wait in the Approval centre (jobs are made when someone approves and schedules).
approval_mode "auto_within_rules": approved by the planner only when the rule "Publish approved posts at best time" is on and
  the emergency stop is off; otherwise they wait like "each". Organic posting only: the planner never creates or approves ad money.
A campaign is done after its last day; paused campaigns make nothing."""
import datetime, json, logging, os
from sqlalchemy import select, update, func
from backend.app import db
from server import assets

log = logging.getLogger("autopilot.planner")
IST = datetime.timedelta(hours=5, minutes=30)
RULE_AUTO = "rule_publish_best_time"           # settings key; missing = OFF
PLATFORM_NAME = {"instagram": "Instagram", "facebook": "Facebook", "youtube": "YouTube Shorts", "telegram": "Telegram", "linkedin": "LinkedIn",
                 "gbp": "Google Business", "loopvib": "LoopVib", "threads": "Threads"}
DEFAULT_HOUR = {"instagram": 12, "facebook": 13, "youtube": 19, "telegram": 19, "linkedin": 10, "gbp": 11, "loopvib": 20, "threads": 13}
THEMES = ["how it works, in 3 steps", "a real customer moment", "a favourite place in {city}", "behind the scenes",
          "a fair price, shown honestly", "a quick tip people can use today", "weekend plans in {city}"]
GOALS = {"More orders", "More app installs", "More followers", "Hire drivers or riders", "Bring restaurants or shops"}


def _setting(c, key):
    return c.execute(select(db.settings.c.value).where(db.settings.c.key == key)).scalar()


def best_hour(c, platform, brand, now, slot=0):
    """Top hours (India time) by reach-like metrics over the last 14 days; slot picks the 2nd, 3rd... best for extra posts."""
    since = now - datetime.timedelta(days=14)
    rows = c.execute(select(db.publishing_jobs.c.run_at, func.max(db.analytics_snapshots.c.value))
                     .join(db.analytics_snapshots, db.analytics_snapshots.c.job_id == db.publishing_jobs.c.id)
                     .join(db.connected_accounts, db.connected_accounts.c.id == db.publishing_jobs.c.account_id)
                     .where(db.connected_accounts.c.platform_id == platform, db.connected_accounts.c.brand_id == brand,
                            db.publishing_jobs.c.run_at >= since,
                            db.analytics_snapshots.c.metric.in_(("reach", "views", "impressions", "impression", "post_impressions_unique")))
                     .group_by(db.publishing_jobs.c.id, db.publishing_jobs.c.run_at)).all()
    by = {}
    for run_at, v in rows:
        h = (run_at + IST).hour
        by[h] = by.get(h, 0) + (v or 0)
    order = [h for h, _ in sorted(by.items(), key=lambda x: -x[1])]
    d = DEFAULT_HOUR.get(platform, 12)
    order += [h for h in [d, (d + 6) % 24, (d + 3) % 24, (d - 3) % 24] if h not in order]
    return order[min(slot, len(order) - 1)]


def _recent_captions(c, brand, now):
    since = now - datetime.timedelta(days=30)
    return {r[0].strip() for r in c.execute(select(db.post_versions.c.caption).join(db.posts, db.posts.c.id == db.post_versions.c.post_id)
                                            .where(db.posts.c.brand_id == brand, db.posts.c.created_at >= since))}


CITY_PAGES = {"kovai": "Coimbatore", "dpi": "Dharmapuri"}
CITY_THEMES = ["a food spot people in {city} love (ask followers to name theirs)", "a place in {city} worth a weekend visit",
               "a 'did you know' about {city}", "a {city} morning or evening moment", "a question: what do you miss most about {city}?",
               "a {city} street-food craving at night", "people of {city}: thank a delivery rider, auto driver or shopkeeper"]
# which of our brands may be mentioned, by city (only where it is live)
LIVE = {"Coimbatore": [("Dendo", "ordered on Dendo"), ("NXA Ride", "reached on NXA Ride"), ("LoopVib", "shared on LoopVib")],
        "Dharmapuri": [("Dendo", "ordered on Dendo"), ("LoopVib", "shared on LoopVib")]}
SERIES = ["the late-night hunger", "the first day in a new city", "the friend who never pays", "the rain and no auto",
          "mom's surprise", "the exam night", "the festival rush"]


# Weekly YouTube video, in the styles people in Tamil Nadu watch (our own ideas, never another channel's content):
YT_FORMATS = [
    ("explainer", "an 8-12 minute explainer that answers one question people in {city} really ask, simple words, examples, a surprise fact every 60-90 s"),
    ("skit", "a 6-10 minute comedy skit with 2-3 recurring characters about a daily {city} problem, a twist ending"),
    ("vlog", "an 8-12 minute city vlog: one full day in {city} (food, places, people), honest, fun, the host talks to camera"),
    ("challenge", "a 10-12 minute challenge video with a simple, zero-cost idea in {city} (for example: best food under a small budget), clear stakes from the first 10 s"),
]
YT_LONG_DAY = 5   # Saturday


def youtube_topic(brand_cfg, n, city):
    kind, idea = YT_FORMATS[n % len(YT_FORMATS)]
    return (f"YouTube {kind}: {idea.format(city=city)}. Give: a title under 60 characters, the thumbnail text (3-4 words), "
            f"the first 15 seconds word for word, a section plan with a hook to keep watching every 60-90 s, chapters, "
            f"3 Shorts to cut from it (timestamps), and where {brand_cfg['name']} fits naturally (once, not an ad)")


def city_topic(page, n, day, extra=None):
    """City page: local first; every 4th post mentions one of our brands live in that city, naturally."""
    from . import trends
    city = CITY_PAGES[page]
    occ = trends.occasion(day, extra)
    t = f"{occ} in {city}" if occ and n % 5 == 0 else CITY_THEMES[n % len(CITY_THEMES)].format(city=city)
    if n % 4 == 3:
        name, verb = LIVE[city][(n // 4) % len(LIVE[city])]
        t += f" (mention naturally that it was {verb}; do not make it sound like an ad)"
    return t


def local_topic(brand_cfg, n, day, city, extra=None):
    """Our own brand page, grown like a city page: local first, the brand in every 2nd post."""
    from . import trends
    occ = trends.occasion(day, extra)
    t = f"{occ} in {city}" if occ and n % 5 == 0 else CITY_THEMES[n % len(CITY_THEMES)].format(city=city)
    if n % 2 == 1:
        t += f" ({brand_cfg['name']} appears naturally, as a real moment, not an ad)"
    return t


def series_topic(brand_cfg, n, city):
    """Face series: one recurring person, a 7-20 s story with a twist, episode by episode."""
    return (f"Reel script, episode {n + 1}: our recurring character in {city} and {SERIES[n % len(SERIES)]}; "
            f"{brand_cfg['name']} solves it in the twist at the end; on-screen text lines and a shot list")


def topic_for(brand_cfg, n, day, city, extra=None):
    from . import trends
    occ = trends.occasion(day, extra)
    theme = (f"{occ} in {city}" if occ and n % 3 != 2 else THEMES[day.weekday() % len(THEMES)].format(city=city))
    pitch = brand_cfg["pitch"].split(".")[0]
    return [f"{pitch}: {theme}", theme.capitalize(), f"{brand_cfg['name']} in {city}: {theme}"][n % 3]


SEGMENTS = {"users": "for customers", "drivers": "for riders and drivers who want to earn", "vendors": "for restaurants and shops who want to join",
            "parcel": "for people sending parcels"}


def segments_of(c, cid):
    return [r[0] for r in c.execute(select(db.campaign_segments.c.segment).where(db.campaign_segments.c.campaign_id == cid)
                                    .order_by(db.campaign_segments.c.id))]


def _plan_one(eng, camp, day, now, writer, auto_ok):
    if camp["goal"] == "YouTube series" and day.weekday() != YT_LONG_DAY:
        return 0   # one long video a week
    brand_cfg = assets._brand(camp["brand_id"])
    cities = camp["cities"] or brand_cfg["cities"] or ["All India"]
    langs = camp["langs"] or ["English"]
    made = 0
    with eng.connect() as c:
        seen = _recent_captions(c, camp["brand_id"], now)
        cal = _setting(c, "trend_calendar")
        segs = segments_of(c, camp["id"])
        try:   # page check: lean towards the kind of post that got the most real engagement (3+ posts, 28 days)
            from server.pagecheck import best_kind
            best = best_kind(c, camp["brand_id"])
        except Exception:
            best = None
    if isinstance(cal, str):
        try:
            cal = json.loads(cal)
        except ValueError:
            cal = None
    cal = cal if isinstance(cal, list) else None
    for i in range(camp["posts_per_day"]):
        n = camp["made"] + made
        city, lang = cities[n % len(cities)], langs[n % len(langs)]
        caps = None
        for attempt in range(4):   # a new angle until no caption repeats one from the last 30 days
            if camp["brand_id"] in CITY_PAGES:
                topic = city_topic(camp["brand_id"], n + attempt, day, cal)
            elif camp["goal"] == "Local page":
                topic = local_topic(brand_cfg, n + attempt, day, city, cal)
            elif camp["goal"] == "YouTube series":
                topic = youtube_topic(brand_cfg, n + attempt, city)
            elif camp["goal"] == "Face series":
                topic = series_topic(brand_cfg, n + attempt, city)
            else:
                topic = topic_for(brand_cfg, n + attempt, day, city, cal)
            if segs:   # the audience rotates with each post
                topic = f"{topic} ({SEGMENTS[segs[n % len(segs)]]})"
            if best:
                topic = f"{topic}. Our {best} posts get the most likes and comments lately: write for that kind"
            got = writer(camp["brand_id"], topic, city, lang, camp["goal"], "")["posts"]
            caps = {p: got.get(PLATFORM_NAME.get(p, p)) for p in camp["platforms"] if got.get(PLATFORM_NAME.get(p, p))}
            from server import reach   # every draft is checked and fixed for reach before it reaches the owner
            caps = {p: reach.improve(v, p)[0] for p, v in caps.items()}
            if caps and not any(v.strip() in seen for v in caps.values()):
                break
            caps = None
        if not caps:
            log.info("campaign %s: no new caption for %s post %s", camp["id"], day, i)
            continue
        with eng.begin() as c:
            auto = auto_ok and camp["approval_mode"] == "auto_within_rules"
            pid = c.execute(db.posts.insert().values(brand_id=camp["brand_id"], title=f"[Auto {camp['id']}] {topic}"[:200],
                            status="scheduled" if auto else "awaiting_approval", created_by=camp["created_by"])).inserted_primary_key[0]
            c.execute(db.approvals.insert().values(kind="post", ref_id=pid, status="approved" if auto else "pending",
                                                   decided_at=now if auto else None))
            for p, cap in caps.items():
                vid = c.execute(db.post_versions.insert().values(post_id=pid, platform_id=p, caption=cap)).inserted_primary_key[0]
                seen.add(cap.strip())
                if not auto:
                    continue
                hour = best_hour(c, p, camp["brand_id"], now, slot=i)
                run_at = datetime.datetime.combine(day, datetime.time(hour)) - IST
                for a in c.execute(select(db.connected_accounts).where(db.connected_accounts.c.brand_id == camp["brand_id"],
                                                                      db.connected_accounts.c.platform_id == p)).mappings():
                    key = f"{vid}:{a['id']}"
                    if not c.execute(select(db.publishing_jobs.c.id).where(db.publishing_jobs.c.idem_key == key)).first():
                        c.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=a["id"], run_at=run_at, status="scheduled", idem_key=key))
            c.execute(db.audit_log.insert().values(user_id=None, action="planner.auto_post" if auto else "planner.draft", target=str(pid),
                                                   detail={"campaign": camp["id"], "day": str(day)}, ok=True))
        made += 1
    return made


def plan(eng, now=None, writer=assets.write):
    """Returns {campaign_id: posts made}."""
    now = now or datetime.datetime.utcnow()
    tomorrow = (now + IST).date() + datetime.timedelta(days=1)
    out = {}
    with eng.connect() as c:
        camps = [dict(r) for r in c.execute(select(db.campaigns_auto).where(db.campaigns_auto.c.status == "running")).mappings()]
        auto_ok = bool(_setting(c, RULE_AUTO)) and not _setting(c, "emergency_stop")
        stopped = bool(_setting(c, "emergency_stop"))
    for camp in camps:
        last = camp["start"] + datetime.timedelta(days=camp["days"] - 1)
        if (now + IST).date() > last:
            with eng.begin() as c:
                c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == camp["id"]).values(status="done"))
            continue
        if stopped or tomorrow > last or tomorrow < camp["start"] or (camp["planned_until"] and camp["planned_until"] >= tomorrow):
            continue
        with eng.begin() as c:   # claim the day first, so two planner runs cannot both make it
            n = c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == camp["id"],
                          (db.campaigns_auto.c.planned_until.is_(None)) | (db.campaigns_auto.c.planned_until < tomorrow))
                          .values(planned_until=tomorrow)).rowcount
        if not n:
            continue
        try:
            made = _plan_one(eng, camp, tomorrow, now, writer, auto_ok)
        except Exception as e:
            log.warning("campaign %s: %s", camp["id"], e)
            with eng.begin() as c:   # let the next hourly run try the day again
                c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == camp["id"]).values(planned_until=camp["planned_until"]))
            continue
        with eng.begin() as c:
            c.execute(update(db.campaigns_auto).where(db.campaigns_auto.c.id == camp["id"]).values(made=db.campaigns_auto.c.made + made))
        out[camp["id"]] = made
    return out


def progress(c, camp, now=None):
    now = now or datetime.datetime.utcnow()
    today = (now + IST).date()
    day = max(0, min(camp["days"], (today - camp["start"]).days + 1))
    tag = f"[Auto {camp['id']}]%"
    counts = dict(c.execute(select(db.posts.c.status, func.count()).where(db.posts.c.title.like(tag)).group_by(db.posts.c.status)).all())
    return {"day": day, "of": camp["days"], "posts": sum(counts.values()), "by_status": counts}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(plan(db.make_engine()))

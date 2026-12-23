from datetime import datetime, timedelta
from backend.app import db
from server import reach, knowledge


def test_score_and_improve():
    weak = "Dendo food delivery in Coimbatore\n#Dendo"
    s = reach.score(weak, "instagram")
    assert "share_or_save" in s["missing"] and "question" in s["missing"]
    fixed, s2 = reach.improve(weak + " #a #b #c #d #e #f", "instagram")
    assert s2["score"] > s["score"] and "?" in fixed and len([t for t in fixed.split() if t.startswith("#")]) <= 5
    good = "Hungry in Kovai at 11 pm? 🍛\nDendo shows the restaurant's own price.\nSend this to your foodie friend 👇\nWhat's your late-night order?\n#Dendo #Kovai #Food"
    assert reach.score(good, "instagram")["missing"] == []
    yt = "TITLE: Late night food in Kovai | Dendo\nDESCRIPTION: order now\n#Shorts"
    assert reach.score(yt, "youtube")["score"] >= 30 and "#Shorts" in reach.improve(yt, "youtube")[0]


def _job(c, brand, cap, metrics, when):
    pid = c.execute(db.posts.insert().values(brand_id=brand, title="t", status="published")).inserted_primary_key[0]
    vid = c.execute(db.post_versions.insert().values(post_id=pid, platform_id="instagram", caption=cap)).inserted_primary_key[0]
    aid = c.execute(db.connected_accounts.select().limit(1)).first()
    if not aid:
        aid = c.execute(db.connected_accounts.insert().values(brand_id=brand, platform_id="instagram", handle="h", status="connected")).inserted_primary_key[0]
    else:
        aid = aid.id
    jid = c.execute(db.publishing_jobs.insert().values(version_id=vid, account_id=aid, run_at=when, status="published", idem_key=f"{vid}:{aid}")).inserted_primary_key[0]
    for k, v in metrics.items():
        c.execute(db.analytics_snapshots.insert().values(job_id=jid, metric=k, value=v, source="test"))
    return jid


def test_learn_saves_only_real_winners(tmp_path):
    from backend.app import seed
    e = db.make_engine(f"sqlite:///{tmp_path/'r.db'}")
    if hasattr(seed, "seed"):
        seed.seed(e)
    old = datetime.utcnow() - timedelta(days=2)
    with e.begin() as c:
        if not c.execute(db.brands.select().where(db.brands.c.id == "dendo")).first():
            c.execute(db.brands.insert().values(id="dendo", name="Dendo"))
        for i in range(4):
            _job(c, "dendo", f"post {i}", {"reach": 1000, "likes": 10 * (i + 1), "shares": i}, old)
        _job(c, "dendo", "no numbers", {}, old)                                  # never guessed
        _job(c, "dendo", "too new", {"reach": 10, "likes": 9}, datetime.utcnow())  # under 24 h
    assert reach.learn(e) == 1
    f = knowledge.facts(e, "dendo")
    assert f.startswith("This instagram post did well") and "post 3" in f

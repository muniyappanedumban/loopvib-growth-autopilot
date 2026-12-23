"""Fixed starting data: brands, platforms with honest cost class, safe settings."""
from sqlalchemy import select
from . import db

BRANDS = [("dendo", "Dendo"), ("nxa", "Nxa Ride"), ("lv", "LoopVib"), ("kovai", "Coimbatore city page"), ("dpi", "Dharmapuri city page")]
# id, name, cost class, official auto-publish, offered in India
PLATFORMS = [
    ("instagram", "Instagram", "FREE WITH APPROVAL", True, True),
    ("facebook", "Facebook Page", "FREE WITH APPROVAL", True, True),
    ("threads", "Threads", "FREE WITH APPROVAL", True, True),
    ("youtube", "YouTube", "FREE WITH LIMITS", True, True),
    ("telegram", "Telegram", "FREE API", True, True),
    ("linkedin", "LinkedIn", "FREE WITH APPROVAL", True, True),
    ("pinterest", "Pinterest", "FREE WITH APPROVAL", True, True),
    ("bluesky", "Bluesky", "FREE API", True, True),
    ("mastodon", "Mastodon", "FREE API", True, True),
    ("discord", "Discord", "FREE API", True, True),
    ("wordpress", "WordPress", "FREE API", True, True),
    ("gbp", "Google Business Profile", "FREE WITH APPROVAL", True, True),
    ("x", "X", "PAID ACCESS", False, True),
    ("whatsapp", "WhatsApp Business", "PAID ACCESS", False, True),
    ("sharechat", "ShareChat", "PARTNER ACCESS REQUIRED", False, True),
    ("moj", "Moj", "PARTNER ACCESS REQUIRED", False, True),
    ("josh", "Josh", "PARTNER ACCESS REQUIRED", False, True),
    ("tiktok", "TikTok", "UNAVAILABLE", False, False),
    ("loopvib", "LoopVib", "FREE (own)", True, True),
]
SETTINGS = {"zero_cost_mode": True, "emergency_stop": False, "monthly_ad_limit_inr": 0}


def seed(eng):
    with eng.begin() as c:
        have = {r[0] for r in c.execute(select(db.brands.c.id))}
        for i, n in BRANDS:
            if i not in have:
                c.execute(db.brands.insert().values(id=i, name=n, settings={}))
        have = {r[0] for r in c.execute(select(db.platforms.c.id))}
        for i, n, cc, auto, india in PLATFORMS:
            if i not in have:
                c.execute(db.platforms.insert().values(id=i, name=n, cost_class=cc,
                          auto_publish=auto, india_ok=india, enabled=False))
        have = {r[0] for r in c.execute(select(db.settings.c.key))}
        for k, v in SETTINGS.items():
            if k not in have:
                c.execute(db.settings.insert().values(key=k, value=v))

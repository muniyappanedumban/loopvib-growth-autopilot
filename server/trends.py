"""Languages and current occasions for the writer and the planner. Free only: no paid API, no scraping.

LANGS: the 22 languages of India's Eighth Schedule plus English, with short hooks people actually type
(Roman script, the way posts are written). Languages without a checked hook get a neutral one, never a guess.
occasion(day, extra): fixed-date India days, plus dates the admin enters (settings key trend_calendar,
a JSON list of {"date": "2027-03-22", "name": "Holi"}): moving festivals change every year, so they are never hard-coded.
youtube_trending(key): YouTube Data API videos.list chart=mostPopular regionCode=IN (official, free quota); shown to
the admin as ideas only, never copied into posts by itself.
"""
import json
import urllib.parse
import urllib.request
from datetime import date

# name: (native name, food hook, go hook); None = no checked phrase, the neutral hook is used
LANGS = {
    "English": ("English", "Hungry? 😋", "Let's go! 🚀"),
    "Hindi": ("हिन्दी", "Bhookh lagi? 😋", "Chalo, chalein! 🚀"),
    "Tamil": ("தமிழ்", "Pasikudha? 😋", "Vaanga, poalaam! 🚀"),
    "Telugu": ("తెలుగు", "Aakali vestunda? 😋", "Padandi! 🚀"),
    "Kannada": ("ಕನ್ನಡ", "Hasivaa? 😋", "Banni, hogona! 🚀"),
    "Malayalam": ("മലയാളം", "Vishakkunnundo? 😋", "Vaa, pokam! 🚀"),
    "Marathi": ("मराठी", "Bhook lagli? 😋", "Chala! 🚀"),
    "Bengali": ("বাংলা", "Khide peyeche? 😋", "Cholo! 🚀"),
    "Gujarati": ("ગુજરાતી", "Bhukh lagi chhe? 😋", "Chalo! 🚀"),
    "Punjabi": ("ਪੰਜਾਬੀ", "Bhukh laggi? 😋", "Chalo ji! 🚀"),
    "Odia": ("ଓଡ଼ିଆ", None, None), "Assamese": ("অসমীয়া", None, None), "Urdu": ("اردو", "Bhook lagi? 😋", "Chaliye! 🚀"),
    "Konkani": ("कोंकणी", None, None), "Manipuri": ("ꯃꯤꯇꯩꯂꯣꯟ", None, None), "Nepali": ("नेपाली", None, None),
    "Sanskrit": ("संस्कृतम्", None, None), "Sindhi": ("سنڌي", None, None), "Kashmiri": ("کٲشُر", None, None),
    "Dogri": ("डोगरी", None, None), "Maithili": ("मैथिली", None, None), "Santali": ("ᱥᱟᱱᱛᱟᱲᱤ", None, None),
    "Bodo": ("बड़ो", None, None),
}
NEUTRAL = ("👀", "👋")


def hook(lang, food):
    """First language named wins ("Tamil + English" -> Tamil)."""
    lang = lang or ""
    for name, (_, f, g) in LANGS.items():
        if name != "English" and lang.lower().startswith(name.lower()):
            h = f if food else g
            return h or (NEUTRAL[0] if food else NEUTRAL[1])
    return "Wait for it… 👀"


FIXED = {(1, 1): "New Year's Day", (1, 26): "Republic Day", (3, 8): "Women's Day", (4, 14): "Ambedkar Jayanti",
         (8, 15): "Independence Day", (9, 5): "Teachers' Day", (10, 2): "Gandhi Jayanti", (11, 14): "Children's Day",
         (12, 25): "Christmas", (12, 31): "New Year's Eve"}


def occasion(day, extra=None):
    for e in extra or []:
        try:
            if date.fromisoformat(str(e["date"])) == day and str(e.get("name", "")).strip():
                return str(e["name"]).strip()[:60]
        except (KeyError, ValueError, TypeError):
            continue
    return FIXED.get((day.month, day.day))


def youtube_trending(key, region="IN", n=15, opener=urllib.request.urlopen):
    if not key:
        return []
    q = urllib.parse.urlencode({"part": "snippet", "chart": "mostPopular", "regionCode": region, "maxResults": n, "key": key})
    with opener("https://www.googleapis.com/youtube/v3/videos?" + q, timeout=15) as r:
        js = json.loads(r.read())
    return [{"title": i["snippet"].get("title", ""), "channel": i["snippet"].get("channelTitle", ""),
             "tags": (i["snippet"].get("tags") or [])[:5]} for i in js.get("items", [])]

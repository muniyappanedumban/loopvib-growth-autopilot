"""Marketing autopilot for Dendo, Nxa Ride and LoopVib (Instagram + Facebook via the official Meta Graph API).

Safe by default:
  * every post waits for approval (APPROVAL=1) unless the owner sets APPROVAL=0;
  * ads are read-only unless a brand's max_daily_ad_spend_inr > 0, and then only pause/shift within that cap;
  * tokens come from AWS Secrets Manager, never from files or logs.

Run:  python autopilot.py tick      (cron every 10 min: publish due posts, answer comments)
      python autopilot.py report    (weekly numbers)
      python autopilot.py ads       (daily ad check)
      python autopilot.py web       (approval page on :8090)
Media: drop videos/images in s3://$MEDIA_BUCKET/<brand>/inbox/ ; the tick picks them up.
"""
import json, os, re, sqlite3, sys, time, datetime, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import boto3

GRAPH = "https://graph.facebook.com/v21.0"
REGION = os.environ.get("AWS_REGION", "ap-south-1")
BUCKET = os.environ.get("MEDIA_BUCKET", "loopvib-marketing-856152567401")
OLLAMA = os.environ.get("OLLAMA_URL", "http://172.31.33.191:11434")
MODEL = os.environ.get("CAPTION_MODEL", "qwen2.5:3b")
APPROVAL = os.environ.get("APPROVAL", "1") == "1"
DB = os.environ.get("DB_PATH", "/var/lib/autopilot/autopilot.db")
HERE = os.path.dirname(os.path.abspath(__file__))
BRANDS = json.load(open(os.path.join(HERE, "brands.json")))["brands"]
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

s3 = boto3.client("s3", region_name=REGION)
sm = boto3.client("secretsmanager", region_name=REGION)
_secrets = {}


def secret(brand):
    """{'ig_user_id','page_id','token','ad_account_id'} for a brand, or None if not connected yet."""
    if brand not in _secrets:
        try:
            _secrets[brand] = json.loads(sm.get_secret_value(SecretId=f"marketing-autopilot/{brand}")["SecretString"])
        except Exception:
            _secrets[brand] = None
    return _secrets[brand]


def api(method, path, token, **params):
    params["access_token"] = token
    data = urllib.parse.urlencode(params).encode()
    url = f"{GRAPH}/{path}"
    if method == "GET":
        req = urllib.request.Request(url + "?" + data.decode())
    else:
        req = urllib.request.Request(url, data=data, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:400]
        raise RuntimeError(f"Graph {path}: {e.code} {re.sub(r'access_token=[^&]+', 'access_token=***', body)}")


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript("""
      create table if not exists posts(id integer primary key, brand text, s3key text unique, kind text,
        caption text, status text, due text, ig_id text, error text, created text);
      create table if not exists replied(comment_id text primary key, brand text, at text);
      create table if not exists log(at text, brand text, what text);""")
    return c


def note(c, brand, what):
    c.execute("insert into log values(?,?,?)", (datetime.datetime.now(IST).isoformat(), brand, what[:500]))
    c.commit()
    print(brand, what)


# ---------- captions (own RAJI server, no paid model) ----------
def caption_for(brand, filename):
    b = BRANDS[brand]
    hint = os.path.splitext(os.path.basename(filename))[0].replace("_", " ").replace("-", " ")
    prompt = (f"Write an Instagram caption for {b['name']}. {b['pitch']} "
              f"The video/photo is about: {hint}. Cities: {', '.join(b['cities']) or 'India'}. "
              f"Start with a strong hook. 2 short lines in {b['languages'][0]}, then 1 line in English. "
              f"End with a clear call to action (link in bio). No false claims, no prices unless given. Max 60 words.")
    try:
        req = urllib.request.Request(f"{OLLAMA}/api/generate", data=json.dumps(
            {"model": MODEL, "prompt": prompt, "stream": False}).encode(), headers={"Content-Type": "application/json"})
        text = json.load(urllib.request.urlopen(req, timeout=120))["response"].strip()
    except Exception:
        text = f"{b['pitch']}\nLink in bio 👆"
    return text + "\n\n" + " ".join(b["hashtags"])


def next_slot(brand, c):
    b = BRANDS[brand]
    taken = {r[0] for r in c.execute("select due from posts where brand=? and status in ('waiting','approved')", (brand,))}
    day = datetime.datetime.now(IST).date()
    for d in range(0, 60):
        for t in b["post_times"]:
            h, m = map(int, t.split(":"))
            slot = datetime.datetime(day.year, day.month, day.day, h, m, tzinfo=IST) + datetime.timedelta(days=d)
            if slot > datetime.datetime.now(IST) + datetime.timedelta(minutes=30) and slot.isoformat() not in taken:
                return slot.isoformat()


# ---------- pick up new media ----------
def scan_inbox(c):
    for brand in BRANDS:
        resp = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"{brand}/inbox/")
        for o in resp.get("Contents", []):
            key = o["Key"]
            if key.endswith("/") or c.execute("select 1 from posts where s3key=?", (key,)).fetchone():
                continue
            kind = "REELS" if key.lower().endswith((".mp4", ".mov")) else "IMAGE"
            cap = caption_for(brand, key)
            status = "waiting" if APPROVAL else "approved"
            c.execute("insert into posts(brand,s3key,kind,caption,status,due,created) values(?,?,?,?,?,?,?)",
                      (brand, key, kind, cap, status, next_slot(brand, c), datetime.datetime.now(IST).isoformat()))
            c.commit()
            note(c, brand, f"new {kind} queued ({status}): {key}")


# ---------- publish ----------
def publish_due(c):
    now = datetime.datetime.now(IST).isoformat()
    for pid, brand, key, kind, cap in c.execute(
            "select id,brand,s3key,kind,caption from posts where status='approved' and due<=?", (now,)).fetchall():
        sec = secret(brand)
        if not sec:
            continue
        try:
            url = s3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=3600)
            args = {"caption": cap}
            if kind == "REELS":
                args.update(media_type="REELS", video_url=url, share_to_feed="true")
            else:
                args.update(image_url=url)
            cid = api("POST", f"{sec['ig_user_id']}/media", sec["token"], **args)["id"]
            for _ in range(60):
                st = api("GET", cid, sec["token"], fields="status_code")["status_code"]
                if st == "FINISHED":
                    break
                if st == "ERROR":
                    raise RuntimeError("Instagram could not process the file")
                time.sleep(10)
            ig = api("POST", f"{sec['ig_user_id']}/media_publish", sec["token"], creation_id=cid)["id"]
            c.execute("update posts set status='posted', ig_id=? where id=?", (ig, pid))
            s3.copy_object(Bucket=BUCKET, CopySource={"Bucket": BUCKET, "Key": key}, Key=key.replace("/inbox/", "/posted/"))
            s3.delete_object(Bucket=BUCKET, Key=key)
            note(c, brand, f"posted {kind} {ig}")
        except Exception as e:
            c.execute("update posts set status='failed', error=? where id=?", (str(e)[:300], pid))
            note(c, brand, f"post failed: {e}")
        c.commit()


# ---------- auto replies ----------
def answer(brand, text):
    t = text.lower()
    for keys, reply in BRANDS[brand]["faq"].items():
        if any(k in t for k in keys.split("|")):
            return reply
    if re.search(r"\b(bad|worst|late|cold|refund|problem|issue|cheat|fraud)\b", t):
        return "Sorry about this 🙏 Please send us a DM with your order number. Our team will fix it today."
    if re.search(r"(😍|❤️|🔥|super|nice|good|great|semma|love)", t):
        return "Thank you so much! ❤️"
    return None


def reply_comments(c):
    for brand in BRANDS:
        sec = secret(brand)
        if not sec:
            continue
        try:
            media = api("GET", f"{sec['ig_user_id']}/media", sec["token"],
                        fields="id,comments.limit(50){id,text,username,replies{username}}", limit=15).get("data", [])
        except Exception as e:
            note(c, brand, f"comment read failed: {e}")
            continue
        me = sec.get("ig_username", "")
        for m in media:
            for cm in m.get("comments", {}).get("data", []):
                if cm.get("username") == me or c.execute("select 1 from replied where comment_id=?", (cm["id"],)).fetchone():
                    continue
                if any(r.get("username") == me for r in cm.get("replies", {}).get("data", [])):
                    c.execute("insert or ignore into replied values(?,?,?)", (cm["id"], brand, "seen"))
                    continue
                msg = answer(brand, cm.get("text", ""))
                if msg:
                    try:
                        api("POST", f"{cm['id']}/replies", sec["token"], message=f"@{cm['username']} {msg}")
                        note(c, brand, f"replied to {cm['id']}")
                    except Exception as e:
                        note(c, brand, f"reply failed: {e}")
                        continue
                c.execute("insert or ignore into replied values(?,?,?)", (cm["id"], brand, datetime.datetime.now(IST).isoformat()))
                c.commit()


# ---------- weekly report ----------
def report(c):
    out = {}
    for brand in BRANDS:
        sec = secret(brand)
        if not sec:
            out[brand] = "not connected"
            continue
        r = {}
        try:
            prof = api("GET", sec["ig_user_id"], sec["token"], fields="followers_count,media_count")
            r.update(prof)
            ins = api("GET", f"{sec['ig_user_id']}/insights", sec["token"], metric="reach,profile_views,accounts_engaged",
                      period="day", metric_type="total_value", since=int(time.time()) - 7 * 86400, until=int(time.time()))
            r["last7"] = {d["name"]: d.get("total_value", {}).get("value") for d in ins.get("data", [])}
            media = api("GET", f"{sec['ig_user_id']}/media", sec["token"], fields="id,caption,media_product_type,timestamp", limit=20)["data"]
            top = []
            for m in media:
                try:
                    mi = api("GET", f"{m['id']}/insights", sec["token"], metric="reach,shares,saved,total_interactions")
                    vals = {d["name"]: d["values"][0]["value"] for d in mi["data"]}
                    top.append({"id": m["id"], "when": m["timestamp"][:10], "type": m.get("media_product_type"),
                                "caption": (m.get("caption") or "")[:50], **vals})
                except Exception:
                    pass
            r["top_posts"] = sorted(top, key=lambda x: x.get("reach", 0), reverse=True)[:5]
        except Exception as e:
            r["error"] = str(e)
        out[brand] = r
    s3.put_object(Bucket=BUCKET, Key=f"reports/{datetime.date.today()}.json", Body=json.dumps(out, indent=1).encode())
    print(json.dumps(out, indent=1))
    return out


# ---------- ads guard (never raises spend above the owner's cap) ----------
def ads(c):
    for brand, b in BRANDS.items():
        sec = secret(brand)
        cap = b.get("max_daily_ad_spend_inr", 0)
        if not sec or not sec.get("ad_account_id"):
            continue
        acct = f"act_{sec['ad_account_id']}"
        rows = api("GET", f"{acct}/insights", sec["token"], level="adset", date_preset="last_3d",
                   fields="adset_id,adset_name,spend,actions,cost_per_action_type").get("data", [])
        scored = []
        for r in rows:
            spend = float(r.get("spend", 0))
            acts = {a["action_type"]: float(a["value"]) for a in r.get("actions", [])}
            results = acts.get("mobile_app_install", 0) + acts.get("purchase", 0) + acts.get("app_custom_event.fb_mobile_purchase", 0)
            scored.append((r["adset_id"], r["adset_name"], spend, results, spend / results if results else None))
        note(c, brand, "ads last 3 days: " + json.dumps([(n, round(s), int(k), cp and round(cp)) for _, n, s, k, cp in scored]))
        if cap <= 0:
            continue  # read-only until the owner sets a cap
        good = [x for x in scored if x[4] is not None]
        if not good:
            continue
        avg = sum(x[2] for x in good) / max(1, sum(x[3] for x in good))
        for adset_id, name, spend, results, cpr in scored:
            if spend > 500 and (cpr is None or cpr > 2 * avg):
                api("POST", adset_id, sec["token"], status="PAUSED")
                note(c, brand, f"paused ad set {name}: cost per result {cpr} vs avg {round(avg)}")
        best = min(good, key=lambda x: x[4])
        live = api("GET", f"{acct}/adsets", sec["token"], fields="id,daily_budget,effective_status", limit=50)["data"]
        total = sum(int(a.get("daily_budget") or 0) for a in live if a["effective_status"] == "ACTIVE") / 100
        room = cap - total
        if room >= 100:
            cur = next((int(a.get("daily_budget") or 0) / 100 for a in live if a["id"] == best[0]), 0)
            new = int(min(cur * 1.2, cur + room))
            if new > cur:
                api("POST", best[0], sec["token"], daily_budget=new * 100)
                note(c, brand, f"raised {best[1]} to Rs {new}/day (cap Rs {cap})")


# ---------- approval page ----------
class Web(BaseHTTPRequestHandler):
    def _ok(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return q.get("k", [""])[0] == os.environ.get("APPROVE_KEY", "-"), q

    def do_GET(self):
        ok, q = self._ok()
        if not ok:
            self.send_response(403); self.end_headers(); return
        c = db()
        if "approve" in q:
            c.execute("update posts set status='approved' where id=? and status='waiting'", (q["approve"][0],)); c.commit()
        if "reject" in q:
            c.execute("update posts set status='rejected' where id=? and status='waiting'", (q["reject"][0],)); c.commit()
        k = urllib.parse.quote(q["k"][0])
        rows = c.execute("select id,brand,kind,s3key,caption,status,due from posts order by id desc limit 50").fetchall()
        html = ["<meta name=viewport content='width=device-width'><h2>Autopilot posts</h2>"]
        for i, b, kind, key, cap, st, due in rows:
            url = s3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=3600)
            btn = (f" <a href='?k={k}&approve={i}'>✅ Approve</a> <a href='?k={k}&reject={i}'>❌ Reject</a>" if st == "waiting" else "")
            html.append(f"<div style='border:1px solid #ccc;padding:8px;margin:8px'><b>{b}</b> · {kind} · {st} · {due[:16]}{btn}"
                        f"<br><a href='{url}'>open file</a><pre style='white-space:pre-wrap'>{cap}</pre></div>")
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
        self.wfile.write("".join(html).encode())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "tick"
    c = db()
    if cmd == "tick":
        scan_inbox(c); publish_due(c); reply_comments(c)
    elif cmd == "report":
        report(c)
    elif cmd == "ads":
        ads(c)
    elif cmd == "web":
        HTTPServer(("0.0.0.0", 8090), Web).serve_forever()

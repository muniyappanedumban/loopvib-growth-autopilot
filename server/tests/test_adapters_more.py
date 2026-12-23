"""Threads, LinkedIn, Pinterest, Bluesky, Mastodon, Discord, WordPress with mocked HTTP."""
import json, os, sys
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from adapters import Version, RetryableError, PermanentError
from adapters.threads import Threads
from adapters.linkedin import LinkedIn
from adapters.pinterest import Pinterest
from adapters.bluesky import Bluesky
from adapters.mastodon import Mastodon
from adapters.discord import Discord
from adapters.wordpress import WordPress
from tests.test_adapters import Fake, form

IMG = (200, {"Content-Type": "image/jpeg"}, b"\xff\xd8jpeg")
V = lambda kind="text", media=(), **k: Version("v1", "lv", kind, k.pop("text", "Hello LoopVib"), list(media), **k)


def body(call): return json.loads(call[2])


def test_threads_text_image_carousel_video():
    f = Fake(("POST", "U/threads", (200, {}, {"id": "C"})), ("POST", "threads_publish", (200, {}, {"id": "T1"})), ("GET", "/T1?", (200, {}, {"permalink": "https://threads.net/t/1"})))
    assert Threads({"threads_token": "x", "threads_user_id": "U"}, f).publish(V()) == {"external_id": "T1", "url": "https://threads.net/t/1"}
    assert form(f.calls[0][2])["media_type"] == "TEXT"
    f = Fake(("POST", "U/threads", (200, {}, {"id": "K1"})), ("POST", "U/threads", (200, {}, {"id": "K2"})), ("POST", "U/threads", (200, {}, {"id": "CC"})),
             ("POST", "threads_publish", (200, {}, {"id": "T2"})), ("GET", "/T2?", (200, {}, {})))
    Threads({"threads_token": "x", "threads_user_id": "U"}, f).publish(V("carousel", ["https://x/1.jpg", "https://x/2.jpg"]))
    assert form(f.calls[2][2])["children"] == "K1,K2"
    f = Fake(("POST", "U/threads", (200, {}, {"id": "C"})), ("GET", "/C?", (200, {}, {"status": "ERROR"})))
    with pytest.raises(PermanentError): Threads({"threads_token": "x", "threads_user_id": "U"}, f, sleep=lambda s: None).publish(V("video", ["https://x/a.mp4"]))
    with pytest.raises(PermanentError): Threads({}, Fake()).publish(V())


def test_linkedin_text_and_image():
    s = {"linkedin_token": "t", "linkedin_org_urn": "urn:li:organization:9"}
    f = Fake(("POST", "/rest/posts", (201, {"x-restli-id": "urn:li:share:1"}, b"")))
    r = LinkedIn(s, f).publish(V())
    assert r["external_id"] == "urn:li:share:1" and body(f.calls[0])["author"] == "urn:li:organization:9"
    assert f.calls[0][3]["LinkedIn-Version"]
    f = Fake(("POST", "initializeUpload", (200, {}, {"value": {"uploadUrl": "https://up/li", "image": "urn:li:image:5"}})), ("GET", "x/a.jpg", IMG),
             ("PUT", "up/li", (201, {}, b"")), ("POST", "/rest/posts", (201, {"x-restli-id": "urn:li:share:2"}, b"")))
    LinkedIn(s, f).publish(V("photo", ["https://x/a.jpg"]))
    assert body(f.calls[-1])["content"]["media"]["id"] == "urn:li:image:5"
    with pytest.raises(RetryableError): LinkedIn(s, Fake(("POST", "/rest/posts", (503, {}, b"")))).publish(V(text="b"))
    with pytest.raises(PermanentError): LinkedIn({"linkedin_token": "t"}, Fake()).publish(V())


def test_pinterest():
    f = Fake(("POST", "/v5/pins", (201, {}, {"id": "P9"})))
    r = Pinterest({"pinterest_token": "t", "pinterest_board_id": "B"}, f).publish(V("photo", ["https://x/a.jpg"], title="Biryani"))
    assert r == {"external_id": "P9", "url": "https://www.pinterest.com/pin/P9/"}
    b = body(f.calls[0]); assert b["board_id"] == "B" and b["media_source"] == {"source_type": "image_url", "url": "https://x/a.jpg"}
    with pytest.raises(PermanentError): Pinterest({"pinterest_token": "t", "pinterest_board_id": "B"}, Fake()).publish(V())
    with pytest.raises(PermanentError): Pinterest({"pinterest_token": "t", "pinterest_board_id": "B"}, Fake(("POST", "/v5/pins", (401, {}, {})))).publish(V("photo", ["https://x/b.jpg"]))


def test_bluesky_text_and_images():
    s = {"bluesky_handle": "lv.bsky.social", "bluesky_app_password": "app"}
    sess = ("POST", "createSession", (200, {}, {"accessJwt": "J", "did": "did:plc:1", "handle": "lv.bsky.social"}))
    f = Fake(sess, ("GET", "x/a.jpg", IMG), ("POST", "uploadBlob", (200, {}, {"blob": {"ref": "b1"}})), ("POST", "createRecord", (200, {}, {"uri": "at://did:plc:1/app.bsky.feed.post/3k"})))
    r = Bluesky(s, f).publish(V("photo", ["https://x/a.jpg"]))
    assert r["url"] == "https://bsky.app/profile/lv.bsky.social/post/3k"
    rec = body(f.calls[-1])["record"]; assert rec["embed"]["images"][0]["image"] == {"ref": "b1"} and rec["text"] == "Hello LoopVib"
    assert f.calls[2][3]["Authorization"] == "Bearer J"
    with pytest.raises(PermanentError): Bluesky(s, Fake(("POST", "createSession", (401, {}, {})))).publish(V(text="z"))


def test_mastodon_media_and_status():
    s = {"mastodon_base": "https://mastodon.social", "mastodon_token": "t"}
    f = Fake(("GET", "x/a.jpg", IMG), ("POST", "/api/v2/media", (200, {}, {"id": "M1"})), ("POST", "/api/v1/statuses", (200, {}, {"id": "S1", "url": "https://mastodon.social/@lv/S1"})))
    r = Mastodon(s, f).publish(V("photo", ["https://x/a.jpg"]))
    assert r == {"external_id": "S1", "url": "https://mastodon.social/@lv/S1"}
    assert body(f.calls[-1])["media_ids"] == ["M1"] and f.calls[-1][3]["Idempotency-Key"] == "v1"
    assert b"\xff\xd8jpeg" in f.calls[1][2] and "multipart/form-data" in f.calls[1][3]["Content-Type"]
    with pytest.raises(RetryableError): Mastodon(s, Fake(("POST", "/api/v1/statuses", (429, {}, {})))).publish(V(text="q"))


def test_discord_webhook():
    s = {"discord_webhook_url": "https://discord.com/api/webhooks/1/abc"}
    f = Fake(("POST", "webhooks/1/abc?wait=true", (200, {}, {"id": "D1", "channel_id": "C", "guild_id": "G"})))
    r = Discord(s, f).publish(V("photo", ["https://x/a.jpg", "https://x/v.mp4"]))
    assert r["url"] == "https://discord.com/channels/G/C/D1"
    b = body(f.calls[0]); assert b["embeds"] == [{"image": {"url": "https://x/a.jpg"}}] and "https://x/v.mp4" in b["content"] and b["allowed_mentions"] == {"parse": []}
    with pytest.raises(PermanentError): Discord({"discord_webhook_url": "https://evil.example/x"}, Fake()).publish(V())


def test_wordpress_media_and_post():
    s = {"wp_site": "https://blog.loopvib.com", "wp_user": "bot", "wp_app_password": "a b c"}
    f = Fake(("GET", "x/a.jpg", IMG), ("POST", "/wp/v2/media", (201, {}, {"id": 11, "source_url": "https://blog/a.jpg"})),
             ("POST", "/wp/v2/posts", (201, {}, {"id": 42, "link": "https://blog.loopvib.com/hello"})))
    r = WordPress(s, f).publish(V("photo", ["https://x/a.jpg"], title="Hi"))
    assert r == {"external_id": "42", "url": "https://blog.loopvib.com/hello"}
    b = body(f.calls[-1]); assert b["featured_media"] == 11 and b["title"] == "Hi" and f.calls[1][3]["Authorization"].startswith("Basic ")
    with pytest.raises(PermanentError): WordPress({"wp_site": "http://insecure", "wp_user": "u", "wp_app_password": "p"}, Fake()).publish(V())


def test_dispatch_registry():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from server import dispatch
    for p in ("telegram", "instagram", "facebook", "youtube", "threads", "linkedin", "pinterest", "bluesky", "mastodon", "discord", "wordpress"):
        assert p in dispatch.ADAPTERS
    for p in ("x", "sharechat", "moj", "josh", "tiktok"):
        assert p not in dispatch.ADAPTERS and p in dispatch.NO_ADAPTER

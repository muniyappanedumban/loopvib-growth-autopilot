from backend.app import db, ops
from server import knowledge


def test_page_text_drops_menu_and_footer():
    h = "<html><script>x</script><body><h1>NXA Ride</h1><p>Upfront pricing</p>\nAll our apps<p>footer</p></body></html>"
    t = knowledge.page_text(h)
    assert "NXA Ride" in t and "Upfront pricing" in t and "x" not in t.split("\n")[0][:1]


def test_load_upserts_by_page_and_brand_and_facts_ranked(tmp_path):
    e = db.make_engine(f"sqlite:///{tmp_path/'k.db'}")
    pages = {"https://loopvib.com/products/nxa-ride": "NXA Ride books cabs, autos, bikes and parcels with START OTP.",
             "https://loopvib.com/features/hush": "Hush is private chat and calls inside LoopVib for friends."}
    assert knowledge.load(e, pages) == 2
    assert knowledge.load(e, pages) == 0                      # same text: nothing changes
    pages["https://loopvib.com/features/hush"] += " Now with groups."
    assert knowledge.load(e, pages) == 1
    assert "START OTP" in knowledge.facts(e, "nxa", "parcel")
    assert "Hush" in knowledge.facts(e, "lv", "chat") and "NXA" not in knowledge.facts(e, "lv")


def test_fetch_uses_sitemap():
    site = {knowledge.SITEMAP: "<loc>https://loopvib.com/a</loc>", "https://loopvib.com/a": "<p>Page A text here</p>"}
    assert knowledge.fetch(get=site.__getitem__) == {"https://loopvib.com/a": "Page A text here"}


def test_fact_files_load_per_brand(tmp_path):
    import json
    (tmp_path / "dendo_facts.json").write_text(json.dumps({"Vendor Sign Up": {"text": "Vendors register with shop details.", "source": "app/vendor.php"}, "bad": "x"}))
    items = knowledge.fact_pages(str(tmp_path))
    assert list(items) == [("dendo", "code:vendor-sign-up")]
    e = db.make_engine(f"sqlite:///{tmp_path/'f.db'}")
    assert knowledge.load_facts(e, items) == 1 and knowledge.load_facts(e, items) == 0
    assert "Vendors register" in knowledge.facts(e, "dendo", "vendor")

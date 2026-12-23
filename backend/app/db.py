"""Database tables (PostgreSQL in production, SQLite in tests)."""
import os
from sqlalchemy import (MetaData, Table, Column, Integer, String, Text, DateTime, Boolean,
                        ForeignKey, UniqueConstraint, JSON, create_engine, func, Date)

metadata = MetaData()

users = Table("users", metadata,
    Column("id", Integer, primary_key=True),
    Column("email", String(200), unique=True, nullable=False),
    Column("pw_hash", String(300), nullable=False),
    Column("role", String(30), nullable=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("created_at", DateTime, server_default=func.now()))

sessions = Table("sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id"), nullable=False),
    Column("expires_at", DateTime, nullable=False))

brands = Table("brands", metadata,
    Column("id", String(20), primary_key=True),
    Column("name", String(80), nullable=False),
    Column("settings", JSON, nullable=False, default=dict))

platforms = Table("platforms", metadata,
    Column("id", String(40), primary_key=True),
    Column("name", String(80), nullable=False),
    Column("cost_class", String(40), nullable=False),
    Column("auto_publish", Boolean, nullable=False, default=False),
    Column("india_ok", Boolean, nullable=False, default=True),
    Column("enabled", Boolean, nullable=False, default=False))

connected_accounts = Table("connected_accounts", metadata,
    Column("id", Integer, primary_key=True),
    Column("brand_id", String(20), ForeignKey("brands.id"), nullable=False),
    Column("platform_id", String(40), ForeignKey("platforms.id"), nullable=False),
    Column("handle", String(120), nullable=False),
    Column("secret_ref", String(200)),          # AWS Secrets Manager name, never the token
    Column("status", String(30), nullable=False, default="not_connected"),
    UniqueConstraint("brand_id", "platform_id", "handle"))

content_assets = Table("content_assets", metadata,
    Column("id", Integer, primary_key=True),
    Column("brand_id", String(20), ForeignKey("brands.id"), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("storage_key", String(300), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("meta", JSON, nullable=False, default=dict),
    UniqueConstraint("brand_id", "sha256"))

posts = Table("posts", metadata,
    Column("id", Integer, primary_key=True),
    Column("brand_id", String(20), ForeignKey("brands.id"), nullable=False),
    Column("title", String(200), nullable=False),
    Column("status", String(30), nullable=False, default="draft"),
    Column("created_by", Integer, ForeignKey("users.id")),
    Column("approved_by", Integer, ForeignKey("users.id")),
    Column("created_at", DateTime, server_default=func.now()))

post_versions = Table("post_versions", metadata,
    Column("id", Integer, primary_key=True),
    Column("post_id", Integer, ForeignKey("posts.id"), nullable=False),
    Column("platform_id", String(40), ForeignKey("platforms.id"), nullable=False),
    Column("caption", Text, nullable=False),
    Column("asset_id", Integer, ForeignKey("content_assets.id")),
    UniqueConstraint("post_id", "platform_id"))

publishing_jobs = Table("publishing_jobs", metadata,
    Column("id", Integer, primary_key=True),
    Column("version_id", Integer, ForeignKey("post_versions.id"), nullable=False),
    Column("account_id", Integer, ForeignKey("connected_accounts.id"), nullable=False),
    Column("run_at", DateTime, nullable=False),
    Column("status", String(30), nullable=False, default="scheduled"),
    Column("attempts", Integer, nullable=False, default=0),
    Column("idem_key", String(80), unique=True, nullable=False),
    Column("external_id", String(200)),
    Column("external_url", String(500)),
    Column("last_error", Text))

approvals = Table("approvals", metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", String(30), nullable=False),          # post | ad_budget
    Column("ref_id", Integer, nullable=False),
    Column("amount_inr", Integer, nullable=False, default=0),
    Column("status", String(20), nullable=False, default="pending"),
    Column("decided_by", Integer, ForeignKey("users.id")),
    Column("decided_at", DateTime))

settings = Table("settings", metadata,
    Column("key", String(60), primary_key=True),
    Column("value", JSON, nullable=False))

audit_log = Table("audit_log", metadata,
    Column("id", Integer, primary_key=True),
    Column("at", DateTime, server_default=func.now()),
    Column("user_id", Integer),
    Column("action", String(80), nullable=False),
    Column("target", String(120)),
    Column("detail", JSON, nullable=False, default=dict),
    Column("ok", Boolean, nullable=False, default=True))


analytics_snapshots = Table("analytics_snapshots", metadata,
    Column("id", Integer, primary_key=True),
    Column("job_id", Integer, ForeignKey("publishing_jobs.id"), nullable=False, index=True),
    Column("at", DateTime, server_default=func.now(), nullable=False),
    Column("metric", String(40), nullable=False),
    Column("value", Integer, nullable=False),          # only real values from the platform; a missing metric is not stored
    Column("source", String(40), nullable=False))


comments = Table("comments", metadata,
    Column("id", Integer, primary_key=True),
    Column("job_id", Integer, ForeignKey("publishing_jobs.id"), nullable=False, index=True),
    Column("platform", String(40), nullable=False),
    Column("ext_id", String(200), unique=True, nullable=False),
    Column("author", String(200)),
    Column("text", Text, nullable=False),
    Column("at", DateTime),
    Column("kind", String(20), nullable=False),          # spam | complaint | question | praise | other
    Column("status", String(20), nullable=False),        # new | escalated | replied | hidden
    Column("reply_text", Text),
    Column("reply_ext_id", String(200)),
    Column("replied_at", DateTime),
    Column("replied_by", Integer))


trend_items = Table("trend_items", metadata,   # one researched trend: source + date always, facts kept apart from forecasts
    Column("id", Integer, primary_key=True),
    Column("title", String(200), nullable=False),
    Column("source_url", String(500), nullable=False),
    Column("published", Date, nullable=False),
    Column("evidence", String(20), nullable=False),        # verified|reported|forecast|assumption
    Column("scope", String(20), nullable=False),           # india|state|city|international
    Column("place", String(80), nullable=False, default=""),
    Column("audience", String(200), nullable=False, default=""),
    Column("topic", String(60), nullable=False, default=""),
    Column("relevance", JSON, nullable=False),              # {"lv":0-3,"dendo":0-3,"nxa":0-3}
    Column("decision", String(10), nullable=False),        # test|monitor|ignore
    Column("campaign_auto_id", Integer),
    Column("outcome", Text),
    Column("created_by", Integer, nullable=False),
    Column("created_at", DateTime, server_default=func.now(), nullable=False),
    Column("updated_at", DateTime))

campaign_segments = Table("campaign_segments", metadata,   # who a one-tap campaign speaks to; none = everyone
    Column("id", Integer, primary_key=True),
    Column("campaign_id", Integer, nullable=False, index=True),
    Column("segment", String(20), nullable=False),           # users|drivers|vendors|parcel
    UniqueConstraint("campaign_id", "segment"))

campaigns_auto = Table("campaigns_auto", metadata,
    Column("id", Integer, primary_key=True),
    Column("brand_id", String(20), ForeignKey("brands.id"), nullable=False),
    Column("goal", String(80), nullable=False),
    Column("start", Date, nullable=False),
    Column("days", Integer, nullable=False),                  # 7 or 30
    Column("posts_per_day", Integer, nullable=False, default=1),
    Column("platforms", JSON, nullable=False, default=list),
    Column("cities", JSON, nullable=False, default=list),
    Column("langs", JSON, nullable=False, default=list),
    Column("status", String(20), nullable=False, default="running"),   # running | paused | done
    Column("approval_mode", String(30), nullable=False, default="each"),  # each | auto_within_rules
    Column("planned_until", Date),                             # last day drafts were made for
    Column("made", Integer, nullable=False, default=0),
    Column("created_by", Integer, ForeignKey("users.id")),
    Column("created_at", DateTime, server_default=func.now()))


def make_engine(url=None):
    url = url or os.environ.get("AUTOPILOT_DB_URL", "sqlite:///autopilot.db")
    eng = create_engine(url, future=True)
    metadata.create_all(eng)
    return eng

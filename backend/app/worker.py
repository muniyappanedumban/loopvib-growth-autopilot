"""Publishing worker: claims due jobs once, calls the platform adapter, records the real result."""
from datetime import datetime
from sqlalchemy import select, update
from . import db

MAX_ATTEMPTS = 3


class RetryableError(Exception):
    pass


def run_due(eng, publish, now=None):
    """publish(job_row) -> {'external_id','url'}; raises RetryableError or other Exception (permanent)."""
    now = now or datetime.utcnow()
    done = []
    with eng.begin() as c:
        if c.execute(select(db.settings.c.value).where(db.settings.c.key == "emergency_stop")).scalar():
            return done
        due = c.execute(select(db.publishing_jobs).where(db.publishing_jobs.c.status == "scheduled",
                                                         db.publishing_jobs.c.run_at <= now)).mappings().all()
    for j in due:
        with eng.begin() as c:  # claim: only one worker wins
            if not c.execute(update(db.publishing_jobs).where(db.publishing_jobs.c.id == j["id"],
                             db.publishing_jobs.c.status == "scheduled")
                             .values(status="publishing", attempts=j["attempts"] + 1)).rowcount:
                continue
        try:
            res = publish(dict(j))
            vals = dict(status="published", external_id=res["external_id"], external_url=res.get("url"), last_error=None)
        except RetryableError as e:
            vals = dict(status="scheduled" if j["attempts"] + 1 < MAX_ATTEMPTS else "failed", last_error=str(e)[:500])
        except Exception as e:  # permanent
            vals = dict(status="failed", last_error=str(e)[:500])
        with eng.begin() as c:
            c.execute(update(db.publishing_jobs).where(db.publishing_jobs.c.id == j["id"]).values(**vals))
            c.execute(db.audit_log.insert().values(action="job." + vals["status"], target=str(j["id"]),
                      detail={"error": vals.get("last_error")}, ok=vals["status"] != "failed"))
        done.append((j["id"], vals["status"]))
    return done

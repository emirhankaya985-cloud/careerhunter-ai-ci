"""Durable manual application backlog. No CV, Gmail send, or form submission."""
from __future__ import annotations

from datetime import timedelta
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .application_assistant import MINIMUM, VERIFIED, INTERNSHIP, _date, _key, _norm
from .database import opportunities
from .models import Opportunity, utc_now


def eligible(job, now):
    return bool(
        (job.match_score or 0) >= MINIMUM
        and job.remote_type == "remote"
        and job.turkey_eligibility == "verified"
        and job.eligibility_status == "eligible"
        and job.experience_level != "senior"
        and not INTERNSHIP.search(job.title + " " + job.employment_type)
        and job.status != "closed"
        and job.verification_status in VERIFIED
        and job.verification_observed_at
        and now - timedelta(hours=48) <= _date(job.verification_observed_at) <= now
        and (not job.application_deadline or _date(job.application_deadline) > now)
    )


def enqueue(repo, active, now=None):
    """Only insert new opportunities. Never overwrite an owner's recorded outcome."""
    now = now or utc_now()
    active = sorted(active, key=lambda j: (-(j.match_score or 0), j.source, j.job_id))
    existing = repo.list_opportunities(limit=10000)
    known_ids = {o.opportunity_id for o in existing}
    known_urls = {str(o.job_url) for o in existing if o.job_url}
    known_keys = set()
    active_by_id = {f"{j.source}:{j.job_id}": j for j in active}
    for item in existing:
        old = active_by_id.get(item.opportunity_id)
        if old and len(_norm(old.description)) >= 100:
            known_keys.add((_key(old), _norm(old.description)))
    records = []
    for job in active:
        identity = f"{job.source}:{job.job_id}"
        url = str(job.job_url)
        fingerprint = (_key(job), _norm(job.description))
        if (not eligible(job, now) or identity in known_ids or url in known_urls
                or (len(fingerprint[1]) >= 100 and fingerprint in known_keys)):
            continue
        item = Opportunity(opportunity_id=identity, title=job.title, company=job.company,
                           job_id=job.job_id, job_url=job.job_url, fit_score=job.match_score,
                           status="discovered", updated_at=now)
        records.append(dict(opportunity_id=identity, status=item.status,
                            updated_at=now.isoformat(), payload=item.model_dump_json()))
        known_ids.add(identity)
        known_urls.add(url)
        if len(fingerprint[1]) >= 100:
            known_keys.add(fingerprint)
    count = 0
    with repo.engine.begin() as connection:
        insert = pg_insert if connection.dialect.name == "postgresql" else sqlite_insert
        for start in range(0, len(records), 100):
            statement = insert(opportunities).values(records[start:start+100])
            result = connection.execute(statement.on_conflict_do_nothing(
                index_elements=[opportunities.c.opportunity_id]))
            count += result.rowcount or 0
    return count


def queue_rows(repo, history, active, now, *, items=None):
    """Display pending durable records even when verification becomes stale."""
    lookup = {f"{j.source}:{j.job_id}": j for j in history}
    live_ids = {f"{j.source}:{j.job_id}" for j in active}
    result = []
    if items is None:
        items = repo.list_opportunities(limit=10000)
    for item in items:
        if item.status not in {"discovered", "reviewed"}:
            continue
        job = lookup.get(item.opportunity_id)
        queue_text = item.title + " " + (job.title if job else "")
        if job:
            queue_text += " " + job.employment_type
        if INTERNSHIP.search(queue_text):
            continue
        if job and ((job.match_score or 0) < MINIMUM or job.status == "closed"):
            continue
        if job:
            # Refresh only the displayed score, never overwrite owner history.
            item = item.model_copy(update={"fit_score": job.match_score})
        is_live = bool(job and item.opportunity_id in live_ids and eligible(job, now))
        result.append({"item": item, "job": job, "ready": is_live})
    return sorted(result, key=lambda row: (not row["ready"], -(row["item"].fit_score or 0),
                                            row["item"].opportunity_id))


def main():
    from sqlalchemy import create_engine
    from sqlalchemy.engine.url import make_url
    from .database import DatabaseRepository, jobs
    from .github_operations import production_database_url
    from .models import Job

    url = production_database_url()
    parsed = make_url(url)
    if parsed.database != "careerhunter_live" or not (parsed.host or "").endswith(".neon.tech"):
        raise RuntimeError("Manual backlog requires the dedicated Neon production database")
    engine = create_engine(url, pool_pre_ping=True)
    try:
        repo = object.__new__(DatabaseRepository)
        repo.engine = engine
        with engine.connect() as connection:
            raw = connection.execute(select(jobs.c.payload).where(jobs.c.closed_at.is_(None))
                                     .limit(20000)).scalars().all()
        count = enqueue(repo, [Job.model_validate_json(value) for value in raw])
        print(f"Manual application backlog: {count} new records; no external action")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

"""Bounded, conservative rechecks for old, still-open job listings."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, select, tuple_, update
from sqlalchemy.engine.url import make_url

from .database import jobs
from .models import Job, utc_now
from .verification import apply_evidence, verify_from_config


def _checked_at(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def verify_stale_jobs(database_url: str, companies: list[dict], *,
                      stale_days: int = 7, limit: int = 25,
                      now: datetime | None = None) -> dict[str, int]:
    """Recheck at most ``limit`` open listings whose DB verification is stale.

    This function can be exercised against SQLite fixtures. Production entrypoint
    below rejects non-Neon databases. Missing listings remain open; a source
    outage is recorded as SOURCE_ERROR and never treated as a closure.
    """
    if not 1 <= stale_days <= 90 or not 1 <= limit <= 100:
        raise ValueError("stale_days and limit are outside safe bounds")
    now = now or utc_now()
    cutoff = now.astimezone(timezone.utc) - timedelta(days=stale_days)
    engine = create_engine(database_url, pool_pre_ping=True, pool_size=1, max_overflow=0)
    counts = {"checked": 0, "listed": 0, "not_found": 0, "source_error": 0,
              "review_required": 0}
    try:
        # PostgreSQL normally buffers the entire result, including large job
        # descriptions. Stream only keys and timestamps, then fetch at most
        # one batch of payloads, even when every listing is fresh.
        stale = []
        with engine.connect() as connection, connection.execute(
            select(jobs.c.source, jobs.c.job_id, jobs.c.last_verified_at)
            .where(jobs.c.closed_at.is_(None))
            .order_by(jobs.c.last_verified_at.asc(), jobs.c.source, jobs.c.job_id)
            .limit(20000)
            .execution_options(yield_per=500)
        ) as rows:
            for row in rows:
                try:
                    if _checked_at(row.last_verified_at) <= cutoff:
                        stale.append(row)
                except (TypeError, ValueError):
                    stale.append(row)
                if len(stale) >= limit:
                    break
        if not stale:
            return counts
        with engine.connect() as connection:
            selected = connection.execute(
                select(jobs.c.source, jobs.c.job_id, jobs.c.payload)
                .where(
                    jobs.c.closed_at.is_(None),
                    tuple_(jobs.c.source, jobs.c.job_id, jobs.c.last_verified_at).in_(
                        [(r.source, r.job_id, r.last_verified_at) for r in stale]
                    ),
                )
                .order_by(jobs.c.last_verified_at.asc(), jobs.c.source, jobs.c.job_id)
            ).all()
        for row in selected:
            job = Job.model_validate_json(row.payload)
            result = verify_from_config(job, companies)
            updated = apply_evidence(job, result)
            with engine.begin() as connection:
                connection.execute(update(jobs).where(
                    jobs.c.source == row.source,
                    jobs.c.job_id == row.job_id,
                    jobs.c.closed_at.is_(None),
                ).values(payload=updated.model_dump_json(), last_verified_at=now.isoformat()))
            counts["checked"] += 1
            key = {"ATS_LISTED": "listed", "NOT_FOUND_AT_LAST_CHECK": "not_found",
                   "SOURCE_ERROR": "source_error"}.get(result.status, "review_required")
            counts[key] += 1
    finally:
        engine.dispose()
    return counts


def main() -> int:
    from .config import load_yaml
    from .github_operations import production_database_url

    url = production_database_url()
    parsed = make_url(url)
    if parsed.database != "careerhunter_live" or not (parsed.host or "").endswith(".neon.tech"):
        raise RuntimeError("Stale verification requires CareerHunter Neon production")
    counts = verify_stale_jobs(url, load_yaml("companies.yaml").get("companies", []))
    print("Stale listing recheck: " + ", ".join(f"{key}={value}" for key, value in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

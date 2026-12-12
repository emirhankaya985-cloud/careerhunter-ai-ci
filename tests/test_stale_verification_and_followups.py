from datetime import datetime, timedelta, timezone

from careerhunter.agents.job_hunter import SOURCE_CLASSES
from careerhunter.database import SQLiteRepository, jobs
from careerhunter.followup_reminder import reminder_message
from careerhunter.models import Job
from careerhunter.stale_verification import verify_stale_jobs


def _job(job_id: str) -> Job:
    return Job(
        job_id=job_id, source="ashby", company="Example",
        title="Junior Python Engineer", location="Türkiye",
        description="A remote Python engineering role.",
        job_url=f"https://jobs.ashbyhq.com/example/{job_id}",
        source_url="https://api.ashbyhq.com/posting-api/job-board/example",
    )


def test_stale_verifier_updates_evidence_and_keeps_not_found_open(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    repo = SQLiteRepository(db)
    item = _job("old-1")
    repo.upsert_jobs([item])
    cutoff = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    with repo.engine.begin() as connection:
        connection.execute(jobs.update().values(last_verified_at=cutoff))

    class Source:
        def __init__(self, **kwargs):
            pass

        def fetch(self, company, slug):
            return []

    monkeypatch.setitem(SOURCE_CLASSES, "ashby", Source)
    result = verify_stale_jobs(
        f"sqlite:///{db}", [{"name": "Example", "ashby": "example"}], limit=1,
    )
    updated = repo.get_job("ashby", "old-1")
    assert result["checked"] == result["not_found"] == 1
    assert updated.verification_status == "NOT_FOUND_AT_LAST_CHECK"
    assert updated.status != "closed"
    repo.engine.dispose()


def test_stale_verifier_enforces_bounds(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="safe bounds"):
        verify_stale_jobs(f"sqlite:///{tmp_path / 'unused.db'}", [], limit=101)


def test_reminder_message_escapes_fields_and_skips_empty():
    assert reminder_message({"status": "ready", "items": []}) is None
    message = reminder_message({"status": "ready", "items": [{
        "title": "<Engineer>", "company": "A & B", "due_at": "2026-12-12",
        "job_url": "https://jobs.example.test/1?x=\"bad\"",
    }]})
    assert "&lt;Engineer&gt;" in message
    assert "A &amp; B" in message
    assert "\"bad\"" not in message
    assert "Başvuru durumunu panelden güncelle" in message

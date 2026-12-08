from careerhunter.automatic_outreach import run_auto_outreach
from careerhunter.database import SQLiteRepository
from careerhunter.models import Job, utc_now


def job(**changes):
    values = dict(
        job_id="verified-1", source="greenhouse", company="Example",
        title="Junior Python Backend Developer", location="Türkiye",
        description="Applications are accepted by email at recruiting@example.org.",
        remote_type="remote", experience_level="junior", match_score=88,
        verification_status="ATS_LISTED", verification_observed_at=utc_now(),
        turkey_eligibility="verified", eligibility_status="eligible",
        job_url="https://boards.greenhouse.io/example/jobs/1",
        source_url="https://boards-api.greenhouse.io/v1/boards/example/jobs",
    )
    values.update(changes)
    return Job(**values)


def test_verified_application_email_is_linked_and_review_draft_prepared(tmp_path):
    repo = SQLiteRepository(tmp_path / "application.db")
    record = job()
    repo.upsert_jobs([record])
    result = run_auto_outreach(repo, [record])
    assert result["discovered_contacts"] == 1
    contact = repo.list_contacts()[0]
    assert contact.email_public == "recruiting@example.org"
    assert contact.status == "draft_ready"
    assert record.title in contact.message_variant_a
    assert str(record.job_url) in contact.message_variant_a
    assert "attached" not in contact.message_variant_a
    assert repo.get_job(record.source, record.job_id).application_contact_id == contact.person_id


def test_unverified_eligibility_does_not_prepare_draft(tmp_path):
    repo = SQLiteRepository(tmp_path / "application.db")
    record = job(turkey_eligibility="unknown")
    repo.upsert_jobs([record])
    run_auto_outreach(repo, [record])
    assert repo.list_contacts()[0].status == "discovered"


def test_internship_does_not_prepare_draft(tmp_path):
    repo = SQLiteRepository(tmp_path / "application.db")
    record = job(title="Python AI Internship")
    repo.upsert_jobs([record])
    run_auto_outreach(repo, [record])
    assert repo.list_contacts()[0].status == "discovered"

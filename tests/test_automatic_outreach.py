from careerhunter.automatic_outreach import _application_address, run_auto_outreach
from careerhunter.models import Job, utc_now


def job(description="Applications are accepted by email at recruiting@example.org."):
    return Job(
        job_id="job-001", source="greenhouse", company="Example",
        title="Junior Python Backend Developer", location="Turkey",
        description=description, remote_type="remote", experience_level="junior",
        match_score=60, verification_status="ATS_LISTED",
        verification_observed_at=utc_now(), turkey_eligibility="verified",
        eligibility_status="eligible", job_url="https://boards.greenhouse.io/example/jobs/1",
        source_url="https://boards-api.greenhouse.io/v1/boards/example/jobs",
    )


class Repo:
    def __init__(self):
        self.contacts = {}
        self.updated_jobs = []

    def upsert_contact(self, contact):
        self.contacts[contact.person_id] = contact

    def update_job_scores(self, jobs):
        self.updated_jobs.extend(jobs)


def test_discovery_requires_explicit_official_email_application_instruction():
    assert _application_address(job()) == "recruiting@example.org"
    assert _application_address(job("Questions? contact support@example.org")) is None
    assert _application_address(job("Send your CV to candidate@gmail.com")) is None
    assert _application_address(job(
        "Applications are accepted by email at recruiting@example.org. A CV must be attached."
    )) == "recruiting@example.org"


def test_scan_only_persists_verified_application_contact_even_if_gmail_secrets_exist(monkeypatch):
    monkeypatch.setenv("CAREERHUNTER_GMAIL_AUTO_OUTREACH_ENABLED", "true")
    monkeypatch.setenv("CAREERHUNTER_GMAIL_AUTO_TEMPLATE_APPROVED", "v2")
    monkeypatch.setenv("CAREERHUNTER_GMAIL_SEND_ENABLED", "true")
    monkeypatch.setenv("GMAIL_SEND_REFRESH_TOKEN", "must-not-be-used")
    repo = Repo()
    result = run_auto_outreach(repo, [job()])
    assert result == {"status": "discovery_only", "discovered_contacts": 1}
    assert len(repo.contacts) == 1
    assert next(iter(repo.contacts.values())).email_public == "recruiting@example.org"
    assert repo.updated_jobs


def test_unofficial_ats_source_is_not_marked_verified():
    record = job().model_copy(update={"source_url": "https://example.org/jobs"})
    repo = Repo()
    result = run_auto_outreach(repo, [record])
    assert result["discovered_contacts"] == 0
    assert repo.contacts == {}


def test_dry_run_never_writes_contacts():
    repo = Repo()
    result = run_auto_outreach(repo, [job()], dry_run=True)
    assert result == {"status": "discovery_only", "discovered_contacts": 1}
    assert repo.contacts == {}
    assert repo.updated_jobs == []

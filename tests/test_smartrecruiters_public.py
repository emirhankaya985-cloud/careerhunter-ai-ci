from datetime import datetime, timedelta, timezone

import httpx
import pytest

from careerhunter.agents.job_hunter import SOURCE_CLASSES
from careerhunter.config import load_yaml
from careerhunter.models import Job
from careerhunter.sources.base import SourceError
from careerhunter.sources.civil_catalog import civil_candidate, rotating_catalog
from careerhunter.sources.smartrecruiters import SmartRecruitersSource, MAX_DETAILS
from careerhunter.verification import verify_from_config

BASE = "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings"
ID = "744000000000001"
LIST = {"id": ID, "name": "Smart Start Data Analytics Engineer",
        "location": {"country": "tr", "city": "Bursa", "remote": False, "hybrid": True},
        "typeOfEmployment": {"id": "intern", "label": "Intern"}}
DETAIL = {**LIST, "active": True, "visibility": "PUBLIC",
    "company": {"identifier": "BoschGroup"}, "creator": {"email": "fixture@example.test"},
    "postingUrl": f"https://jobs.smartrecruiters.com/BoschGroup/{ID}-fixture-role",
    "releasedDate": "2026-12-01T12:00:00Z",
    "jobAd": {"sections": {"jobDescription": {"text": "<p>Python data analytics.</p>"},
                          "qualifications": {"text": "<p>Undergraduate student.</p>"}}}}


def test_exact_public_detail(httpx_mock):
    httpx_mock.add_response(url=f"{BASE}?q=Smart+Start&country=tr&limit=10&offset=0",
                            json={"content": [LIST, LIST, {**LIST, "name": "Senior Engineer"}]})
    httpx_mock.add_response(url=f"{BASE}/{ID}", json=DETAIL)
    jobs = SmartRecruitersSource().fetch("Bosch Group", "BoschGroup")
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "smartrecruiters" and job.job_id == ID
    assert job.remote_type == "hybrid" and job.employment_type == "Intern"
    assert job.published_at == datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    assert "fixture@example.test" not in job.model_dump_json()
    assert str(job.source_url) == f"{BASE}/{ID}"
    assert job.turkey_eligibility == "unknown"


@pytest.mark.parametrize("edits", [
    {"active": False}, {"visibility": "INTERNAL"}, {"location": {"country": "de"}},
    {"name": "Smart Start Military Engineer"},
    {"jobAd": {"sections": {"jobDescription": {"text": "Python"}}}},
])
def test_missing_or_non_civil_detail_is_not_imported(httpx_mock, edits):
    httpx_mock.add_response(url=f"{BASE}/{ID}", json={**DETAIL, **edits})
    assert SmartRecruitersSource().fetch_one("Bosch Group", "BoschGroup", ID) is None


@pytest.mark.parametrize("edits", [
    {"id": "744000000000002"}, {"company": {"identifier": "other"}},
    {"postingUrl": "https://other.test/jobs/x"},
])
def test_mismatched_identity_fails_closed(httpx_mock, edits):
    httpx_mock.add_response(url=f"{BASE}/{ID}", json={**DETAIL, **edits})
    with pytest.raises(SourceError):
        SmartRecruitersSource().fetch_one("Bosch Group", "BoschGroup", ID)


def test_rate_barrier_no_retry(httpx_mock):
    httpx_mock.add_response(url=f"{BASE}?q=Smart+Start&country=tr&limit=10&offset=0",
                            status_code=429)
    with pytest.raises(SourceError, match="429"):
        SmartRecruitersSource(retries=5).fetch("Bosch Group", "BoschGroup")


def test_query_bound_and_detail_cap(monkeypatch):
    source = SmartRecruitersSource()
    calls = []
    def get(url):
        calls.append(url)
        offset = int(url.split("offset=")[-1])
        return {"content": [{**LIST, "id": str(744000000000001+offset+i)} for i in range(10)]}
    monkeypatch.setattr(source, "get_json", get)
    details = []
    monkeypatch.setattr(source, "fetch_one", lambda company, slug, ident: details.append(ident))
    assert source.fetch("Bosch Group", "BoschGroup") == []
    assert len(calls) == 3 and len(details) == MAX_DETAILS
    assert len(set(details)) == MAX_DETAILS
    assert all("country=tr&limit=10" in url for url in calls)


def test_exact_reverification_never_needs_filtered_listing(httpx_mock):
    source = SmartRecruitersSource()
    httpx_mock.add_response(url=f"{BASE}/{ID}", json=DETAIL, is_reusable=True)
    job = source.fetch_one("Bosch Group", "BoschGroup", ID)
    result = verify_from_config(job, [{"name": "Bosch Group", "smartrecruiters": "BoschGroup"}])
    assert result.status == "ATS_LISTED"


def test_rotation_keeps_existing_boards_and_has_8_new_sources():
    companies = load_yaml("companies.yaml")["companies"]
    fixed = {entry["name"] for entry in companies if not entry.get("rotate")}
    added = {entry["name"] for entry in companies if entry.get("rotate")}
    assert len(fixed) == 16 and len(added) == 8 and fixed.isdisjoint(added)
    at = datetime(2027, 1, 2, tzinfo=timezone.utc)
    covered = set()
    for hour in range(4):
        rows = rotating_catalog(companies, at + timedelta(hours=hour))
        names = {entry["name"] for entry in rows}
        assert fixed <= names and len(names - fixed) == 2
        covered |= names - fixed
    assert covered == added
    assert "smartrecruiters" in SOURCE_CLASSES


def test_non_job_event_is_filtered():
    job = Job(job_id="x", source="lever", company="Fixture", title="AI Engineering Career Days",
              location="İstanbul", description="Python and AI",
              job_url="https://jobs.lever.co/example/x", source_url="https://api.lever.co/x")
    assert not civil_candidate(job)
    job.title = "Summer Internship Program"
    assert civil_candidate(job)


def test_ashby_unlisted_is_not_imported(httpx_mock):
    from careerhunter.sources.ashby import AshbySource
    httpx_mock.add_response(url="https://api.ashbyhq.com/posting-api/job-board/example",
                            json={"jobs": [{"title": "Software Intern", "isListed": False}]})
    assert AshbySource().fetch("Example", "example") == []


def test_partial_source_cli_does_not_close_old_jobs(monkeypatch, tmp_path):
    from careerhunter import orchestrator
    from careerhunter.cli import main
    from careerhunter.database import SQLiteRepository

    path = tmp_path / "development.db"
    monkeypatch.setenv("CAREERHUNTER_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(orchestrator, "discovery_companies", lambda at: [])
    config = {"companies.yaml": {"companies": [
        {"name": "Known", "greenhouse": "known"},
        {"name": "Bosch Group", "smartrecruiters": "BoschGroup", "civil_filter": True},
    ]}, "sources.yaml": {}, "keywords.yaml": {}}
    monkeypatch.setattr(orchestrator, "load_yaml", lambda key: config[key])
    monkeypatch.setattr(orchestrator, "load_match_profile", lambda engine: {
        "skills": ["Python"], "target_roles": ["Software"], "experience": [],
    })
    monkeypatch.setattr(orchestrator, "create_provider", lambda: None)
    monkeypatch.setattr(orchestrator, "write_report", lambda a,b: tmp_path / "report.md")

    class Full:
        def __init__(self, **kwargs):
            pass
        def fetch(self, company, slug):
            return [Job(job_id="known", source="greenhouse", company=company,
                        title="Python Software Engineer", location="İstanbul", description="Python",
                        job_url="https://example.test/known", source_url="https://example.test")]

    monkeypatch.setattr(orchestrator, "SOURCE_CLASSES", {
        "greenhouse": Full, "smartrecruiters": SmartRecruitersSource})
    original = httpx.Client
    def handler(req):
        if str(req.url).startswith(f"{BASE}?"):
            return httpx.Response(200, json={"content": [LIST, LIST]})
        if str(req.url) == f"{BASE}/{ID}":
            return httpx.Response(200, json=DETAIL)
        raise AssertionError("unexpected request")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs:
                        original(transport=httpx.MockTransport(handler), **kwargs))
    repo = SQLiteRepository(path)
    old = Job(job_id="744000000000099", source="smartrecruiters", company="Bosch Group",
              title="Old Smart Start Software Intern", location="Bursa, Türkiye", description="Python",
              job_url="https://jobs.smartrecruiters.com/BoschGroup/744000000000099-old",
              source_url=BASE)
    repo.upsert_jobs([old])
    assert main(["run", "--slot", "jobs"]) == 0
    assert main(["run", "--slot", "jobs"]) == 0
    rows = [job for job in repo.list_jobs() if job.source == "smartrecruiters"]
    assert {item.job_id for item in rows} == {ID, old.job_id}
    assert next(item for item in rows if item.job_id == ID).verification_status == "ATS_LISTED"

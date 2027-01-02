import unittest
from unittest.mock import patch

import httpx

from careerhunter.unemployment_center import board_key, discover

URL = "https://jobs.lever.co/example/abc"
ROW = dict(company="Example", title="Junior Software Engineer", location="TR", applyUrl=URL)
POST = dict(id="abc", text=ROW["title"], hostedUrl=URL, categories={"location": "Istanbul"})


class DiscoveryTests(unittest.TestCase):
    def scan(self, rows, posts=None, companies=(), existing=(), status=200):
        def mock(client, url, **kw):
            req = httpx.Request("GET", url)
            if "api.lever.co" in url:
                return httpx.Response(200, json=[POST] if posts is None else posts, request=req)
            data = [dict(ROW, id=123)] if "ids" in kw["params"] else rows
            return httpx.Response(status, json={"jobs": data}, request=req)

        with patch("httpx.Client") as factory:
            factory.return_value.__enter__.return_value.get.side_effect = lambda *a, **kw: mock(None, *a, **kw)
            return discover(companies, existing, 1)

    def test_verified_once(self):
        jobs, stats = self.scan([ROW, dict(ROW, applyUrl=URL+"/apply")])
        self.assertEqual((stats["verified"], stats["boards"], jobs[0].job_id), (1, 1, "abc"))
        self.assertFalse(self.scan([ROW], existing=jobs)[0])
        self.assertFalse(self.scan([ROW], companies=[{"lever": "example"}])[0])

    def test_missing_and_closed(self):
        self.assertEqual(len(self.scan([dict(id=123)])[0]), 1)
        self.assertFalse(self.scan([dict(ROW, closed=True), {}, None])[0])
        self.assertFalse(self.scan([ROW], posts=[])[0])

    def test_location_and_id(self):
        for post in [dict(POST, categories={"location": "USA"}), dict(POST, id="wrong"),
                     dict(POST, hostedUrl=URL+"x"), dict(POST, text="Senior Engineer")]:
            self.assertFalse(self.scan([ROW], posts=[post])[0])

    def test_student_internship_and_unicode_turkiye(self):
        title = "Python Yazılım Stajyeri"
        row = dict(ROW, title=title, location="İstanbul")
        posting = dict(POST, text=title, categories={"location": "İstanbul"})
        jobs, stats = self.scan([row], posts=[posting])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(stats["verified"], 1)

    def test_remote_scope_retains_potential_without_proving_eligibility(self):
        for location in ("Home based - Worldwide", "Remote - EMEA"):
            row = dict(ROW, location=location)
            posting = dict(POST, categories={"location": location})
            jobs, _ = self.scan([row], posts=[posting])
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].turkey_eligibility, "unknown")
        for location in ("Remote", "Remote - US only", "Seattle"):
            posting = dict(POST, categories={"location": location})
            self.assertFalse(self.scan([ROW], posts=[posting])[0])

    def test_aggregated_and_official_content_must_be_civilian(self):
        self.assertFalse(self.scan([dict(ROW, title="Military Software Engineer")])[0])
        self.assertFalse(self.scan([ROW], posts=[
            dict(POST, description="Military defence role")
        ])[0])
        self.assertFalse(self.scan([dict(ROW, title="Marketing Intern")])[0])

    def test_conflicting_company_label_is_not_trusted(self):
        jobs, stats = self.scan([ROW, dict(ROW, company="Different")])
        self.assertFalse(jobs)
        self.assertEqual(stats["boards"], 0)

    def test_rate_limit(self):
        jobs, stats = self.scan([], status=429)
        self.assertEqual((jobs, stats["failures"], stats["pages"]), ([], 1, 0))

    def test_domains(self):
        self.assertEqual(board_key("https://job-boards.greenhouse.io/acme/jobs/12"),
                         ("greenhouse", "acme", "12"))
        self.assertEqual(board_key("https://jobs.ashbyhq.com/acme/ab/application"),
                         ("ashby", "acme", "ab"))
        for url in [None, "http://jobs.lever.co/a/b", "https://jobs.lever.co.evil/a/b",
                    "https://jobs.lever.co/../b", "https://jobs.lever.co@evil/a/b"]:
            self.assertIsNone(board_key(url))

def test_scheduled_cli_discovers_civilian_internship_once(monkeypatch, tmp_path):
    from careerhunter import orchestrator, public_notices, shipped_in_turkey
    from careerhunter.cli import main
    from careerhunter.database import SQLiteRepository
    from careerhunter.models import Job

    path = tmp_path / "fixture.db"
    monkeypatch.setenv("CAREERHUNTER_DB", str(path))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(orchestrator, "discovery_companies", lambda at: [])
    monkeypatch.setattr(orchestrator, "load_yaml", lambda key: {
        "companies.yaml": {"companies": [{"name": "Known", "greenhouse": "known"}]},
        "sources.yaml": {}, "keywords.yaml": {},
    }[key])
    monkeypatch.setattr(orchestrator, "load_match_profile", lambda engine: {
        "skills": ["Python"], "target_roles": ["Software"], "experience": [],
    })
    monkeypatch.setattr(orchestrator, "create_provider", lambda: None)
    monkeypatch.setattr(orchestrator, "write_report", lambda path, text: tmp_path / "report.md")
    monkeypatch.setattr(shipped_in_turkey, "discover", lambda *a: ([], {"failures": 0}))
    monkeypatch.setattr(public_notices, "scan_public_notices", lambda *a: {"failures": 0})

    class Known:
        def __init__(self, **kwargs):
            pass
        def fetch(self, company, slug):
            return [Job(job_id="known", source="greenhouse", company=company,
                        title="Python Software Engineer", location="İstanbul",
                        description="Python", job_url="https://example.test/known",
                        source_url="https://example.test")]
    monkeypatch.setattr(orchestrator, "SOURCE_CLASSES", {"greenhouse": Known})

    title = "Python Software Intern"
    row = dict(ROW, title=title, location="Remote - EMEA")
    post = dict(POST, text=title, categories={"location": "Remote - EMEA"})
    original = httpx.Client
    def handler(request):
        if "unemployment.center" in str(request.url):
            return httpx.Response(200, json={"jobs": [row, row]})
        if "api.lever.co" in str(request.url):
            return httpx.Response(200, json=[post])
        raise AssertionError("Unexpected external request")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs:
                        original(transport=httpx.MockTransport(handler), **kwargs))
    assert main(["run", "--slot", "jobs"]) == 0
    assert main(["run", "--slot", "jobs"]) == 0
    repo = SQLiteRepository(path)
    jobs = [j for j in repo.list_jobs() if j.source == "lever"]
    assert len(jobs) == 1
    assert jobs[0].title == title
    assert jobs[0].verification_status == "ATS_LISTED"
    assert jobs[0].turkey_eligibility == "unknown"

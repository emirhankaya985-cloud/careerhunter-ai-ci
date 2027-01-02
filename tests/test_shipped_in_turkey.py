from types import SimpleNamespace

import httpx
import pytest

from careerhunter import shipped_in_turkey as source

PROFILE = "https://www.shippedinturkey.com/en/startups/fixture/"
HREF = "https://job-boards.greenhouse.io/fixture/jobs/123"
INDEX = """
<table><tr><td><a class="tco" href="../../startups/fixture/">
<span><b>Fixture</b><small>Istanbul</small></span></a></td>
<td><b>2</b></td></tr></table>
<a class="tco" href="https://evil.test/en/startups/evil/"><b>Evil</b></a>
<a class="tco" href="../../startups/unsafe/?redirect=1"><b>Unsafe</b></a>
"""
DETAIL = f'<a href="{HREF}">Software Engineer</a><a href="https://linkedin.com/jobs/view/9">Other</a>'


def client_for(monkeypatch, *, robots="User-agent: *\nAllow: /", status=200, detail=DETAIL):
    requests = []
    original = httpx.Client

    def handler(req):
        requests.append(str(req.url))
        if str(req.url) == source.ROBOTS:
            return httpx.Response(200, text=robots)
        if str(req.url) == source.INDEX:
            return httpx.Response(200, headers={"content-type": "text/html"}, text=INDEX)
        if str(req.url) == PROFILE:
            return httpx.Response(status, headers={"content-type": "text/html"}, text=detail)
        raise AssertionError("unexpected fetch")

    monkeypatch.setattr(source.httpx, "Client",
                        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    return requests


def job(ident="123", url=HREF, location="Istanbul", title="Software Engineer"):
    return SimpleNamespace(source="greenhouse", job_id=ident, job_url=url,
                           title=title, company="Fixture", description="", location=location, remote_type="onsite",
                           application_deadline=None)


def test_static_discovery_requires_exact_official_job(monkeypatch):
    requests = client_for(monkeypatch)
    good = job()

    class ATS:
        def __init__(self, **kwargs):
            pass

        def fetch(self, company, slug):
            assert (company, slug) == ("Fixture", "fixture")
            return [job(ident="456"), job(url="https://evil.test/job"), job(location="Paris"),
                    job(title="Senior Software Engineer"), good, good]

    monkeypatch.setattr(source, "SOURCE_CLASSES", {"greenhouse": ATS})
    jobs, counts = source.discover([], [], 0)
    assert jobs == [good]
    assert counts == {"companies": 1, "profiles": 1, "links": 1, "boards": 1,
                      "verified": 1, "failures": 0}
    assert requests == [source.ROBOTS, source.INDEX, PROFILE]


@pytest.mark.parametrize("robots,status,expected", [
    ("User-agent: *\nDisallow: /", 200, 1),
    ("User-agent: *\nCrawl-delay: 5", 200, 1),
    ("User-agent: *\nAllow: /", 403, 3),
    ("User-agent: *\nAllow: /", 429, 3),
])
def test_blocked_sources_never_fetch_ats(monkeypatch, robots, status, expected):
    requests = client_for(monkeypatch, robots=robots, status=status)
    monkeypatch.setattr(source, "SOURCE_CLASSES", {})
    jobs, counts = source.discover([], [], 0)
    assert jobs == []
    assert counts["failures"] == 1
    assert counts["boards"] == 0
    assert len(requests) == expected


def test_linkedin_only_does_not_create_job(monkeypatch):
    client_for(monkeypatch, detail='<a href="https://linkedin.com/jobs/view/9">Job</a>')
    jobs, counts = source.discover([], [], 0)
    assert not jobs
    assert counts["links"] == counts["boards"] == 0


def test_known_board_and_existing_job_are_not_refetched(monkeypatch):
    client_for(monkeypatch)
    jobs, counts = source.discover([{"greenhouse": "fixture"}], [], 0)
    assert not jobs and counts["boards"] == 0
    jobs, counts = source.discover([], [job()], 0)
    assert not jobs and counts["boards"] == 0

def test_internship_and_civilian_filter(monkeypatch):
    client_for(monkeypatch)
    internship = job(title="Python Software Intern", location="İstanbul")
    excluded = job(title="Python Software Engineer")
    excluded.description = "Military defence role"
    class ATS:
        def __init__(self, **kwargs):
            pass
        def fetch(self, company, slug):
            return [excluded, internship, internship]
    monkeypatch.setattr(source, "SOURCE_CLASSES", {"greenhouse": ATS})
    jobs, counts = source.discover([], [], 0)
    assert jobs == [internship]
    assert counts["verified"] == 1

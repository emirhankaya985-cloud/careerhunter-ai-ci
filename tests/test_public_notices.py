from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from careerhunter.database import DatabaseRepository
from careerhunter.models import Opportunity, utc_now
from careerhunter.public_notices import (
    PREFIX, collect_source, deadline_of, safe_detail, scan_public_notices,
)

SOURCE = {"id": "fixture", "name": "Fixture Public Institution",
          "url": "https://example.test/notices/", "kind": "official",
          "detail_prefix": "/notices/"}
NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
LIST = '<a href="/notices/civil/">Üniversite öğrenci burs başvurusu</a>'
DETAIL = "<article><h1>Üniversite öğrenci burs başvurusu</h1>" \
    "<p>Üniversite öğrencileri başvurabilir. Son başvuru: 11 Şubat 2027.</p></article>"


@pytest.mark.parametrize("body,expected", [
    ("Son başvuru: 11 Şubat 2027.", date(2027, 2, 11)),
    ("Başvurular 17 Aralık 2026 - 11 Şubat 2027 tarihleri arasında yapılır.", date(2027, 2, 11)),
    ("Application deadline: 15 January 2027", date(2027, 1, 15)),
    ("Application deadline (24h UTC): 10 January 2027 Date of selection: 15 January 2027", date(2027, 1, 10)),
    ("Son başvuru: 11 Şubat 2027. Eğitim 19 Şubat 2027.", date(2027, 2, 11)),
    ("Son başvuru 11.10.2026.", None),
    ("Yayın tarihi: 11 Şubat 2027.", None),
    ("Son başvuru 11 Şubat 2027! Son başvuru 12 Mart 2027!", None),
])
def test_explicit_deadline_only(body, expected):
    assert deadline_of(body, NOW.date()) == expected


@pytest.mark.parametrize("url", [
    "https://evil.test/notices/civil/",
    "https://example.test@evil.test/notices/civil/",
    "http://example.test/notices/civil/",
    "https://example.test/login/",
    "/notices/",
    "/notices/file.pdf",
])
def test_no_cross_host_or_unrelated_links(url):
    assert safe_detail(SOURCE, url) is None


def client_for(listing=LIST, detail=DETAIL, robot="User-agent: *\nDisallow:",
               listing_status=200):
    requested = []

    def handler(req):
        requested.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=robot)
        if req.url.path == "/notices/":
            return httpx.Response(listing_status, headers={"content-type": "text/html"}, text=listing)
        return httpx.Response(200, headers={"content-type": "text/html"}, text=detail)

    return httpx.Client(transport=httpx.MockTransport(handler)), requested


def test_official_deadline_and_durable_isolation(tmp_path):
    client, requested = client_for()
    with client:
        items = collect_source(SOURCE, client, NOW)
    assert len(items) == 1
    assert str(items[0].job_url) == "https://example.test/notices/civil/"
    assert "2027-02-11" in items[0].notes and "Resmi duyuru" in items[0].notes
    assert len(requested) == 3
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "fixture.db"))
    now = utc_now()
    future = (now + timedelta(days=30)).date().isoformat()
    item = items[0].model_copy(update={"updated_at": now,
                                      "notes": f"Son başvuru: {future}"})
    assert repo.upsert_public_notice(item) == 1
    assert repo.upsert_public_notice(item) == 0
    assert repo.list_opportunities() == []
    assert repo.list_jobs() == []
    assert len(repo.list_public_notices()) == 1
    expired = item.model_copy(update={"notes": "Son başvuru: 2000-01-01"})
    assert repo.upsert_public_notice(expired) == 0
    assert repo.list_public_notices() == []
    repo.upsert_opportunity(Opportunity(opportunity_id="ordinary", title="Normal job",
                                        company="Fixture"))
    assert len(repo.list_opportunities()) == 1


def test_secondary_not_misrepresented():
    client, _ = client_for()
    with client:
        items = collect_source({**SOURCE, "kind": "secondary"}, client, NOW)
    assert "resmi ilan ve uygunluk henüz doğrulanmadı" in items[0].notes
    assert items[0].fit_score is None


@pytest.mark.parametrize("body", [
    DETAIL.replace("Üniversite öğrencileri", "Savunma ve askeri proje öğrencileri"),
    DETAIL.replace("Son başvuru: 11 Şubat 2027.", "Yayın tarihi: 11 Şubat 2027."),
    DETAIL.replace("11 Şubat 2027", "11 Şubat 2025"),
    DETAIL.replace("Üniversite öğrencileri", "Başvuru sonuçları açıklandı. Üniversite öğrencileri"),
])
def test_excluded_or_unconfirmed_never_persisted(body):
    client, _ = client_for(detail=body)
    with client:
        assert collect_source(SOURCE, client, NOW) == []


def test_robots_denial_no_page_access():
    client, requested = client_for(robot="User-agent: *\nDisallow: /notices/")
    with client, pytest.raises(ValueError, match="robots_denied"):
        collect_source(SOURCE, client, NOW)
    assert len(requested) == 1


def test_rotating_scan_persists_and_deduplicates(tmp_path, monkeypatch):
    from careerhunter import public_notices as module
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "fixture.db"))
    monkeypatch.setattr(module, "load_yaml", lambda _: {"enabled": True, "sources": [SOURCE]})
    client, _ = client_for()
    monkeypatch.setattr(module.httpx, "Client", lambda **_: client)
    one = scan_public_notices(repo, NOW)
    assert one == {"checked": 1, "failures": 0, "found": 1, "new": 1}
    assert repo.get_opportunity(PREFIX + __import__("hashlib").sha256(
        b"https://example.test/notices/civil").hexdigest()) is not None


def test_existing_cli_entrypoint_stays_separate_from_ats(tmp_path, monkeypatch):
    from careerhunter import cli, orchestrator, public_notices
    from careerhunter.models import Job

    class FixtureATS:
        def __init__(self, **kwargs):
            pass

        def fetch(self, company, slug):
            return [Job(job_id="fixture-ats", source="greenhouse", company=company,
                        title="Python Developer", job_url="https://example.test/job",
                        source_url="https://example.test/board")]

    db = DatabaseRepository("sqlite:///" + str(tmp_path / "cli.db"))
    actual = orchestrator.Orchestrator(repo=db)
    original = orchestrator.load_yaml
    monkeypatch.setattr(orchestrator, "load_yaml", lambda name: (
        {"companies": [{"name": "Fixture ATS", "greenhouse": "fixture"}]}
        if name == "companies.yaml" else original(name)))
    monkeypatch.setattr(orchestrator, "SOURCE_CLASSES", {"greenhouse": FixtureATS})
    monkeypatch.setattr(orchestrator, "discovery_companies", lambda _: [])
    monkeypatch.setattr(orchestrator, "create_provider", lambda: None)
    monkeypatch.setattr(orchestrator, "run_auto_outreach",
                        lambda *a, **k: {"discovered_contacts": 0})
    monkeypatch.setattr(orchestrator, "write_report", lambda *a: tmp_path / "report.md")
    monkeypatch.setattr(orchestrator, "load_match_profile", lambda _engine=None: {
        "target_countries": ["Türkiye"], "skills": ["Python"]})
    monkeypatch.setattr(cli, "Orchestrator", lambda _: actual)
    monkeypatch.setattr(public_notices, "load_yaml", lambda _: {"enabled": True, "sources": [SOURCE]})
    future = (utc_now()+timedelta(days=30)).strftime("%d.%m.%Y")
    client, _ = client_for(detail=DETAIL.replace("11 Şubat 2027", future))
    monkeypatch.setattr(public_notices.httpx, "Client", lambda **_: client)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert cli.main(["run", "--slot", "jobs"]) == 0
    assert len(db.list_jobs()) == 1
    assert len(db.list_public_notices()) == 1
    assert all(not x.opportunity_id.startswith(PREFIX) for x in db.list_opportunities())
    assert db.latest_run()["jobs_processed"] == 1


def test_stage_one_disabled_before_any_network_or_write(monkeypatch):
    from careerhunter import public_notices as module
    monkeypatch.setattr(module, "load_yaml", lambda _: {"enabled": False, "sources": [SOURCE]})

    def forbidden(*args, **kwargs):
        pytest.fail("Disabled public notice collection must not make a network request")
    monkeypatch.setattr(module.httpx, "Client", forbidden)
    assert scan_public_notices(None, NOW) == {"checked": 0, "failures": 0, "found": 0, "new": 0}


@pytest.mark.parametrize("listing,reason", [
    ("<html><h1>Request Rejected</h1><p>The requested URL was rejected.</p></html>", "access_interstitial"),
    ("<html><p>Please wait while your request is being verified...</p></html>", "access_interstitial"),
    ("<html><noscript>Please enable JavaScript to continue.</noscript><div id='app'></div></html>", "empty_or_js_shell"),
])
def test_access_barriers_are_not_success(listing, reason):
    client, _ = client_for(listing=listing)
    with client, pytest.raises(ValueError, match=reason):
        collect_source(SOURCE, client, NOW)


def test_source_failure_is_attributed_without_url_or_exception_text(monkeypatch, capsys):
    from careerhunter import public_notices as module
    monkeypatch.setattr(module, "load_yaml", lambda _: {"enabled": True, "sources": [SOURCE]})
    client, requested = client_for(listing_status=403)
    monkeypatch.setattr(module.httpx, "Client", lambda **_: client)
    assert scan_public_notices(None, NOW) == {"checked": 1, "failures": 1, "found": 0, "new": 0}
    out = capsys.readouterr().out
    assert "fixture status=failed reason=http_403" in out
    assert "example.test" not in out
    assert len(requested) == 2


def test_partial_detail_failure_is_not_hidden(monkeypatch, capsys):
    from careerhunter import public_notices as module
    monkeypatch.setattr(module, "load_yaml", lambda _: {"enabled": True, "sources": [SOURCE]})
    client, _ = client_for(detail="<html><h1>Request Rejected</h1></html>")
    monkeypatch.setattr(module.httpx, "Client", lambda **_: client)
    assert scan_public_notices(None, NOW) == {"checked": 1, "failures": 1, "found": 0, "new": 0}
    assert "fixture status=partial reasons=access_interstitial" in capsys.readouterr().out


def test_valid_zero_results_not_an_error():
    client, _ = client_for(listing="<html><main><h1>No current announcements</h1></main></html>")
    with client:
        assert collect_source(SOURCE, client, NOW) == []


@pytest.mark.parametrize('country,expected', [('Türkiye', 1), ('Turkey', 1), ('France', 0)])
def test_esc_requires_sending_country_not_host(country, expected):
    src = {**SOURCE, 'mobility': 'esc', 'detail_prefix': '/solidarity/opportunity/'}
    listing = '<a href="/solidarity/opportunity/123_en">Read more</a>'
    detail = ('<article><h1>Community volunteering</h1>Activity location: Türkiye. '
              'Accommodation, food and transport arrangements: housing provided. '
              f'Looking for participants from Austria, {country} Activity topics Education. '
              'Application deadline: 15/01/2027 12:00.</article>')
    client, requested = client_for(listing=listing, detail=detail)
    with client:
        items = collect_source(src, client, NOW)
    assert len(items) == expected
    assert len(requested) == 3
    if items:
        assert 'Türkiye katılımcı ülkeleri arasında' in items[0].notes
        assert items[0].fit_score is None


def test_study_au_only_funding_and_future_deadline():
    src = {**SOURCE, 'mobility': 'study_au'}
    listing = ('<a href="/notices/visa/">Student visa changes</a>'
               '<a href="/notices/scholarship/">International scholarship</a>')
    detail = ('<article><h1>International scholarship</h1>Funding for international students. '
              'Application deadline: 30 January 2027.</article>')
    client, requested = client_for(listing=listing, detail=detail)
    with client:
        items = collect_source(src, client, NOW)
    assert len(items) == 1
    assert 'İş garantisi değildir' in items[0].notes
    assert not any('/visa/' in u for u in requested)


def test_portal_maintenance_defers_without_network_or_writes(monkeypatch):
    from careerhunter import public_notices as module
    monkeypatch.setattr(module, 'load_yaml', lambda _: {
        'enabled': True, 'sources': [{**SOURCE, 'available_after': '2027-01-05'}]})
    def forbidden(*a, **kw):
        pytest.fail('Scheduled maintenance should not make any request')
    monkeypatch.setattr(module.httpx, 'Client', forbidden)
    assert scan_public_notices(None, NOW) == {'checked': 0, 'failures': 0, 'found': 0, 'new': 0}


def test_esc_empty_public_shell_does_not_claim_success():
    src = {**SOURCE, 'mobility': 'esc', 'detail_prefix': '/solidarity/opportunity/'}
    client, requested = client_for(listing='<main>Planned maintenance</main>')
    with client, pytest.raises(ValueError, match='esc_listing_unverified'):
        collect_source(src, client, NOW)
    assert len(requested) == 2

@pytest.mark.parametrize("barrier,reason", [
    (401, "http_401"), (403, "http_403"), (429, "http_429"),
    (200, "access_interstitial"),
])
def test_partial_source_keeps_verified_notices_and_stops_at_barrier(
        monkeypatch, capsys, tmp_path, barrier, reason):
    """A failed detail must not discard previously verified items or probe past denial."""
    from careerhunter import public_notices as module
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "partial.db"))
    listing = "".join(
        f'<a href="/notices/{name}/">Üniversite öğrenci burs başvurusu {name}</a>'
        for name in ("first", "barrier", "third")
    )
    requested = []
    now = utc_now()
    future = (now + timedelta(days=30)).strftime("%d.%m.%Y")
    valid_detail = DETAIL.replace("11 Şubat 2027", future)

    def handler(req):
        requested.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        if req.url.path == "/notices/":
            return httpx.Response(200, headers={"content-type": "text/html"}, text=listing)
        if req.url.path == "/notices/barrier/":
            return httpx.Response(barrier, headers={"content-type": "text/html"},
                                  text="<html><h1>Request Rejected</h1></html>")
        return httpx.Response(200, headers={"content-type": "text/html"}, text=valid_detail)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(module, "load_yaml", lambda _: {"enabled": True, "sources": [SOURCE]})
    monkeypatch.setattr(module.httpx, "Client", lambda **_: client)
    assert scan_public_notices(repo, now) == {
        "checked": 1, "failures": 1, "found": 1, "new": 1}
    assert requested == ["/robots.txt", "/notices/", "/notices/first/", "/notices/barrier/"]
    notices = repo.list_public_notices()
    assert len(notices) == 1
    assert str(notices[0].job_url) == "https://example.test/notices/first/"
    assert repo.list_jobs() == [] and repo.list_opportunities() == []
    assert f"fixture status=partial reasons={reason} found=1" in capsys.readouterr().out

def test_manual_ab_categories_are_not_added_to_automated_collector(monkeypatch):
    from careerhunter.config import load_yaml
    import careerhunter.public_notices as module

    config = load_yaml("public_notices.yaml")
    ab_active = [source for source in config["sources"] if source["id"] == "abproje"]
    assert len(ab_active) == 1
    assert ab_active[0]["url"].endswith("/kategori/is-ilanlari/")
    manual = [source for source in config["manual_sources"] if source["id"] == "abproje"]
    assert len(manual) == 1
    urls = {link["url"] for link in manual[0]["links"]}
    assert len(urls) == 5
    new_manual_links = urls - {ab_active[0]["url"]}
    assert not new_manual_links.intersection(source["url"] for source in config["sources"])

    # Exercise the actual rotating collector over a full day with no network.
    seen = set()
    monkeypatch.setattr(module, "collect_source",
                        lambda source, client, now, **kwargs: seen.add(source["url"]) or [])
    class NoWrites:
        def upsert_public_notice(self, item):
            raise AssertionError("manual discovery must not write a record")
    for hour in range(24):
        scan_public_notices(NoWrites(), datetime(2027, 1, 6, hour, tzinfo=timezone.utc))
    assert ab_active[0]["url"] in seen
    assert not new_manual_links.intersection(seen)

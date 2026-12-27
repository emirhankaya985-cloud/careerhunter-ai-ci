from datetime import date

import pytest

from careerhunter.database import DatabaseRepository
from careerhunter.f6s_import import import_export, list_f6s, to_opportunity


def sample(**overrides):
    row = {
        "name": "AI-on-Demand Open Call",
        "organization": "AI-on-Demand",
        "url": "https://www.f6s.com/aiod-oc2-public-sector",
        "apply_url": "https://www.f6s.com/aiod-oc2-public-sector/apply",
        "deadline": "2027-02-15",
        "program_type": "grant",
        "funding": "€60,000",
        "equity": "0%",
        "eligible_countries": "EU and associated countries",
        "description": "Public-sector AI deployment support",
    }
    return {**row, **overrides}


def test_import_maps_program_and_preserves_unverified_eligibility():
    item = to_opportunity(sample(), today=date(2026, 12, 28))
    assert item is not None
    assert item.opportunity_id.startswith("f6s:")
    assert item.title == "AI-on-Demand Open Call"
    assert "Funding: €60,000" in item.notes
    assert "Türkiye eligibility: NOT VERIFIED" in item.notes
    assert "Company/legal-entity requirement: NOT VERIFIED" in item.notes
    assert "Apply URL: https://www.f6s.com/aiod-oc2-public-sector/apply" in item.notes


@pytest.mark.parametrize("url", [
    "http://www.f6s.com/program",
    "https://evil.example/program",
    "https://f6s.com.evil.example/program",
    "https://user:pass@f6s.com/program",
])
def test_rejects_noncanonical_or_unsafe_program_urls(url):
    with pytest.raises(ValueError):
        to_opportunity(sample(url=url), today=date(2026, 12, 28))


def test_expired_deadline_is_skipped():
    assert to_opportunity(sample(deadline="2026-01-01"), today=date(2026, 12, 28)) is None


def test_missing_deadline_is_retained_but_not_invented():
    item = to_opportunity(sample(deadline=""), today=date(2026, 12, 28))
    assert item is not None
    assert "Application deadline: not published" in item.notes


def test_csv_import_deduplicates_and_keeps_programs_separate(tmp_path):
    path = tmp_path / "f6s.csv"
    path.write_text(
        "name,organization,url,deadline,funding\n"
        "AI Call,Provider,https://www.f6s.com/ai-call,2027-02-15,€60000\n"
        "AI Call,Provider,https://www.f6s.com/ai-call,2027-02-15,€60000\n",
        encoding="utf-8",
    )
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "careerhunter.db"))
    stats = import_export(repo, path, today=date(2026, 12, 28))
    assert stats == {"rows_read": 2, "imported": 1, "updated": 1, "expired": 0, "invalid": 0}
    assert len(list_f6s(repo)) == 1
    assert repo.list_jobs() == []


def test_json_export_supports_programs_envelope(tmp_path):
    path = tmp_path / "f6s.json"
    import json
    path.write_text(json.dumps({"programs": [sample()]}), encoding="utf-8")
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "careerhunter.db"))
    stats = import_export(repo, path, today=date(2026, 12, 28))
    assert stats["imported"] == 1
    assert len(list_f6s(repo)) == 1


def test_invalid_rows_are_counted_not_persisted(tmp_path):
    path = tmp_path / "f6s.json"
    import json
    path.write_text(json.dumps([sample(url="https://evil.example/x")]), encoding="utf-8")
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "careerhunter.db"))
    stats = import_export(repo, path, today=date(2026, 12, 28))
    assert stats["invalid"] == 1
    assert list_f6s(repo) == []

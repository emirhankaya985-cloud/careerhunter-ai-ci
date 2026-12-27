from datetime import date
import json

import pytest

from careerhunter.startup_intelligence import (
    import_export,
    list_startups,
    score_company,
    to_opportunity,
)


def sample(**overrides):
    row = {
        "company": "Autonomy Labs",
        "source": "Crunchbase",
        "source_url": "https://www.crunchbase.com/organization/autonomy-labs",
        "website": "https://autonomylabs.example",
        "careers_url": "https://autonomylabs.example/careers",
        "country": "United States",
        "sectors": "AI; robotics; autonomous systems",
        "funding_date": "2026-11-15",
        "funding_stage": "Seed",
        "funding_amount": "$8M",
        "hiring_signals": "Careers page lists software engineer",
    }
    return {**row, **overrides}


def test_scores_explicit_evidence_and_explains_score():
    score, reasons = score_company(sample(), today=date(2026, 12, 28))
    assert score == 100
    assert len(reasons) == 5


def test_missing_funding_hiring_and_careers_are_not_inferred():
    row = sample(funding_date="", hiring_signals="", careers_url="")
    score, reasons = score_company(row, today=date(2026, 12, 28))
    assert score == 40
    assert not any("Funding recency" in reason for reason in reasons)
    assert not any("hiring" in reason.lower() for reason in reasons)


def test_company_import_is_separate_from_job_and_application_state():
    item = to_opportunity(sample(), today=date(2026, 12, 28))
    assert item.opportunity_id.startswith("startup:")
    assert item.status == "discovered" and item.fit_score == 100
    assert "not a verified job vacancy" in item.notes.lower()
    assert "No people/contact details are imported" in item.notes
    assert str(item.job_url) == "https://autonomylabs.example/careers"


@pytest.mark.parametrize(
    ("source", "url"),
    [
        ("Crunchbase", "https://evil.example/company"),
        ("TRAI", "https://www.crunchbase.com/organization/acme"),
        ("Startups.watch", "http://startups.watch/company"),
        ("Crunchbase", "https://user:pass@crunchbase.com/organization/acme"),
    ],
)
def test_rejects_unsafe_or_mismatched_source_urls(source, url):
    with pytest.raises(ValueError):
        to_opportunity(sample(source=source, source_url=url))


def test_rejects_unknown_sources():
    with pytest.raises(ValueError):
        to_opportunity(sample(source="Unknown database"))


def test_csv_import_deduplicates_in_local_repository(tmp_path):
    from careerhunter.database import DatabaseRepository

    path = tmp_path / "companies.csv"
    path.write_text(
        "company,source,source_url,website,sectors,country\n"
        "Autonomy Labs,Crunchbase,https://www.crunchbase.com/organization/autonomy-labs,"
        "https://autonomylabs.example,AI;robotics,United States\n"
        "Autonomy Labs,TRAI,https://turkiye.ai/startups/autonomy-labs,"
        "https://autonomylabs.example,AI;robotics,Turkey\n",
        encoding="utf-8",
    )
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "startup.db"))
    stats = import_export(repo, path, today=date(2026, 12, 28))
    assert stats == {"rows_read": 2, "imported": 1, "updated": 1, "invalid": 0}
    assert len(list_startups(repo)) == 1
    assert repo.list_jobs() == []


def test_json_import_and_invalid_row_accounting(tmp_path):
    from careerhunter.database import DatabaseRepository

    path = tmp_path / "companies.json"
    path.write_text(
        json.dumps({"companies": [sample(), sample(source_url="https://evil.test")]}),
        encoding="utf-8",
    )
    repo = DatabaseRepository("sqlite:///" + str(tmp_path / "startup.db"))
    stats = import_export(repo, path, today=date(2026, 12, 28))
    assert stats == {"rows_read": 2, "imported": 1, "updated": 0, "invalid": 1}
    assert len(list_startups(repo)) == 1


def test_checked_in_seed_dataset_has_30_source_attributed_prospects():
    from pathlib import Path
    from careerhunter.startup_intelligence import _records

    seed = Path(__file__).resolve().parents[2] / "data" / "startup_companies_seed.csv"
    records = _records(seed)
    assert len(records) == 30
    assert {row["source"] for row in records} == {"Crunchbase", "TRAI", "Startups.watch"}
    assert all(row["company"] and row["source_url"] for row in records)
    assert all(not row["hiring_signals"] for row in records)

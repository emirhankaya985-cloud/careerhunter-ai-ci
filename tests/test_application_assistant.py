from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from careerhunter.application_assistant import assess_listing, build_plan, history_index
from careerhunter.models import Job

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def job(i, **kwargs):
    data = dict(job_id=str(i), source="lever", company="Example", title="Junior Python Engineer",
                location="Turkey", description="Python backend " * 12, remote_type="remote",
                turkey_eligibility="verified", eligibility_status="eligible",
                verification_status="ATS_LISTED", verification_observed_at=NOW,
                first_seen_at=NOW, match_score=90, job_url=f"https://jobs.lever.co/example/{i}",
                source_url="https://api.lever.co/v0/postings/example")
    data.update(kwargs)
    return Job(**data)


def test_reposted_signal_not_proof():
    current = job(1)
    prior = job(2, status="closed")
    assert assess_listing(current, history_index([prior]), NOW)[0] == 15
    assert assess_listing(current, history_index([current]), NOW)[0] == 0


def test_filters_and_deduplicates():
    jobs = [job(1), job(2), job(3, match_score=69), job(4, turkey_eligibility="unknown"),
            job(5, title="Python Intern"), job(6, application_deadline=NOW),
            job(7, verification_observed_at=NOW - timedelta(days=3)),
            job(8, title="Other Python Engineer")]
    prior = SimpleNamespace(opportunity_id="lever:8", status="applied", job_url=None)
    rows = build_plan(jobs, jobs, [prior], [], {}, NOW)
    assert len(rows) == 1
    assert rows[0]["job"].job_id == "1"
    assert rows[0]["cv"] is None


def test_cap_and_factual_cv():
    jobs = [job(i, title=f"Junior Python Engineer {i}") for i in range(15)]
    rows = build_plan(jobs, jobs, [], [], {"name": "Test Person", "skills": ["Python"]}, NOW)
    assert len(rows) == 10
    assert all("Test Person" in row["cv"] for row in rows)
    assert all("Kubernetes" not in row["cv"] for row in rows)
    assert all(row["questions"] for row in rows)

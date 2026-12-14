from datetime import datetime, timedelta, timezone

from careerhunter.application_queue import enqueue, queue_rows
from careerhunter.database import SQLiteRepository
from careerhunter.models import Job

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def job(i, **kwargs):
    values = dict(job_id=str(i), source="lever", company="Example", title=f"Python Engineer {i}",
                  location="Turkey", remote_type="remote", turkey_eligibility="verified",
                  eligibility_status="eligible", verification_status="ATS_LISTED",
                  verification_observed_at=NOW, match_score=70,
                  job_url=f"https://jobs.lever.co/example/{i}",
                  source_url="https://api.lever.co/v0/postings/example")
    values.update(kwargs)
    return Job(**values)


def test_persistent_queue_no_cv_no_cap(tmp_path):
    repo = SQLiteRepository(tmp_path / "queue.db")
    jobs = [job(i) for i in range(15)] + [job(20, match_score=69), job(21, title="Intern")]
    assert enqueue(repo, jobs, NOW) == 15
    assert enqueue(repo, jobs, NOW) == 0
    old = repo.get_opportunity("lever:1")
    old.status = "applied"
    repo.upsert_opportunity(old)
    assert enqueue(repo, jobs, NOW) == 0
    assert repo.get_opportunity("lever:1").status == "applied"
    assert len(queue_rows(repo, jobs, jobs, NOW)) == 14
    assert all(not row["ready"] for row in queue_rows(repo, jobs, jobs, NOW + timedelta(days=3)))


def test_same_url_not_enqueued_again(tmp_path):
    repo = SQLiteRepository(tmp_path / "queue.db")
    original = job(1)
    other = job(2, job_url=original.job_url)
    assert enqueue(repo, [original, other], NOW) == 1


def test_application_conversion_rates_use_owner_recorded_statuses():
    from careerhunter.application_assistant import application_stats
    from careerhunter.models import Opportunity

    records = [
        Opportunity(opportunity_id=f"x:{status}", title="Engineer", company="Example",
                    status=status)
        for status in ("applied", "applied", "interview", "offer", "rejected", "discovered")
    ]
    result = application_stats(records, include_rates=True)
    assert result["tracked_applications"] == 5
    assert result["interview_rate"] == 40.0
    assert result["offer_rate"] == 20.0


def test_stale_persisted_internship_is_hidden_from_manual_backlog(tmp_path):
    from careerhunter.models import Opportunity

    repo = SQLiteRepository(tmp_path / "queue-intern.db")
    internship = job(99, title="Software Engineer Intern")
    repo.upsert_opportunity(Opportunity(
        opportunity_id="lever:99", job_id="99", title=internship.title,
        company=internship.company, job_url=internship.job_url, fit_score=90,
        status="discovered",
    ))

    rows = queue_rows(repo, [internship], [internship], NOW)

    assert rows == []
    assert repo.get_opportunity("lever:99").status == "discovered"


def test_pending_queue_uses_current_score_without_mutating_history(tmp_path):
    repo = SQLiteRepository(tmp_path / "score.db")
    original = [job(1, match_score=81), job(2, match_score=72),
                job(3, match_score=85), job(4, match_score=90)]
    assert enqueue(repo, original, NOW) == 4
    applied = repo.get_opportunity("lever:4")
    applied.status = "applied"
    repo.upsert_opportunity(applied)
    current = [job(1, match_score=69), job(2, match_score=69),
               job(3, match_score=74), job(4, match_score=69)]
    rows = queue_rows(repo, current, current, NOW)
    assert [(r["item"].opportunity_id, r["item"].fit_score) for r in rows] == [("lever:3", 74)]
    assert repo.get_opportunity("lever:1").fit_score == 81
    assert repo.get_opportunity("lever:2").fit_score == 72
    assert repo.get_opportunity("lever:3").fit_score == 85
    assert repo.get_opportunity("lever:4").status == "applied"


def test_closed_job_is_hidden_from_pending_queue(tmp_path):
    repo = SQLiteRepository(tmp_path / "closed.db")
    assert enqueue(repo, [job(1)], NOW) == 1
    closed = job(1, status="closed")
    assert queue_rows(repo, [closed], [], NOW) == []
    assert repo.get_opportunity("lever:1").status == "discovered"

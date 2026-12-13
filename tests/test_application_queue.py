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


def test_old_high_score_is_not_shown_when_current_job_is_ineligible(tmp_path):
    from careerhunter.models import Opportunity

    repo = SQLiteRepository(tmp_path / "queue-old-score.db")
    ineligible = job(98, match_score=69)
    repo.upsert_opportunity(Opportunity(
        opportunity_id="lever:98", job_id="98", title=ineligible.title,
        company=ineligible.company, job_url=ineligible.job_url, fit_score=81,
        status="discovered",
    ))

    assert queue_rows(repo, [ineligible], [ineligible], NOW) == []
    saved = repo.get_opportunity("lever:98")
    assert saved.status == "discovered"
    assert saved.fit_score == 81


def test_queue_displays_current_score_without_overwriting_history(tmp_path):
    from careerhunter.models import Opportunity

    repo = SQLiteRepository(tmp_path / "queue-current-score.db")
    current_job = job(97, match_score=77)
    repo.upsert_opportunity(Opportunity(
        opportunity_id="lever:97", job_id="97", title=current_job.title,
        company=current_job.company, job_url=current_job.job_url, fit_score=92,
        status="discovered",
    ))

    rows = queue_rows(repo, [current_job], [current_job], NOW)

    assert len(rows) == 1
    assert rows[0]["fit_score"] == 77
    assert rows[0]["item"].fit_score == 92
    assert rows[0]["item"].status == "discovered"

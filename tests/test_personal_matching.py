"""Privacy, ranking, persistence and repeatability regression tests."""
import json

import pytest
from sqlalchemy import select

from careerhunter.agents.job_matcher import RuleBasedMatcher
from careerhunter.database import DatabaseRepository, jobs
from careerhunter.models import Job
from careerhunter.personal_profile import load_match_profile
from careerhunter.personal_rescore import rescore_existing


def sample():
    return {
        "skills": ["Python", "FastAPI", "SQL", "PostgreSQL", "PyTorch"],
        "target_roles": ["Junior Python Developer", "AI Automation Engineer"],
        "target_countries": ["Türkiye", "United Kingdom"],
        "career_stage": "early_career",
    }


def example_job(title="Junior Python Developer", description="Python FastAPI SQL"):
    return Job(
        job_id="101", source="greenhouse", company="Example", title=title,
        location="Remote", description=description,
        remote_type="remote",
        job_url="https://boards.greenhouse.io/example/jobs/101",
        source_url="https://boards-api.greenhouse.io/v1/boards/example/jobs",
    )


def test_private_profile_overrides_public_example(monkeypatch):
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(sample()))
    assert load_match_profile()["target_roles"] == sample()["target_roles"]
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", '{"skills": 10}')
    with pytest.raises(ValueError, match="list"):
        load_match_profile()


def test_private_profile_fail_closed_in_render(monkeypatch):
    monkeypatch.delenv("CAREERHUNTER_PROFILE_JSON", raising=False)
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with pytest.raises(RuntimeError, match="not configured"):
        load_match_profile()


def test_remote_title_skill_and_experience_priority():
    m = RuleBasedMatcher(sample(), {
        "junior": ["junior"], "senior": ["senior", "staff"],
    })
    junior = m.score(example_job(description="Python FastAPI SQL. Remote worldwide."))
    senior = m.score(example_job(
        title="Senior Python Engineer", description="Python FastAPI SQL 8 years experience"
    ))
    assert junior.match_score > senior.match_score
    assert junior.match_score >= 65
    assert senior.match_score <= 20
    assert junior.match_method == "rules"


def test_ineligible_remote_keeps_role_match_score_for_global_search():
    m = RuleBasedMatcher(sample(), {"junior": ["junior"]})
    result = m.score(example_job(description="Python FastAPI SQL. US only remote."))
    assert result.eligibility_status == "ineligible"
    assert result.match_score >= 65


def test_rescore_preserves_first_seen_and_verification_time(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "match.db")
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(sample()))
    repo = DatabaseRepository(url)
    job = example_job(description="Python FastAPI SQL. Remote worldwide.")
    assert repo.upsert_jobs([job]) == 1
    with repo.engine.connect() as conn:
        before = conn.execute(select(jobs)).mappings().one()
        first_seen, verified = before["first_seen_at"], before["last_verified_at"]
    assert rescore_existing(url) == 1
    assert rescore_existing(url) == 1
    with repo.engine.connect() as conn:
        after = conn.execute(select(jobs)).mappings().one()
    enriched = Job.model_validate_json(after["payload"])
    assert enriched.match_score >= 65
    assert enriched.match_method == "rules"
    assert after["first_seen_at"] == first_seen
    assert after["last_verified_at"] == verified
    assert after["status"] == before["status"]
    repo.engine.dispose()


def test_historical_ai_pass_only_enriches_selected_jobs(tmp_path, monkeypatch):
    from careerhunter.llm.provider import JobAnalysis
    from careerhunter.personal_rescore import enrich_best_existing

    url = "sqlite:///" + str(tmp_path / "ai.db")
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(sample()))
    monkeypatch.setenv("LLM_PROVIDER", "nvidia")
    monkeypatch.setenv("NVIDIA_API_KEY", "fake-test-api-key")
    monkeypatch.setenv("MAX_DAILY_LLM_CALLS", "1")
    repo = DatabaseRepository(url)
    job = example_job(description="Python FastAPI SQL. Remote worldwide.")
    job = RuleBasedMatcher(sample(), {"junior": ["junior"]}).score(job)
    assert repo.upsert_jobs([job]) == 1

    class FakeNvidia:
        def analyze_job(self, profile, text):
            assert "Python" in profile["skills"]
            assert "Python" in text
            return JobAnalysis(
                technical_fit=30, experience_fit=20, career_fit=17,
                remote_fit=8, freshness=10, turkey_eligibility="unknown",
                reasons=["Technical match"], gaps=[]
            )

    monkeypatch.setattr("careerhunter.llm.provider.create_provider", lambda: FakeNvidia())
    assert enrich_best_existing(url, limit=20) == 1
    saved = repo.list_jobs()[0]
    assert saved.match_method == "llm"
    assert saved.match_score == 85
    # Never re-call a free model for an already LLM-enriched job.
    with pytest.raises(RuntimeError, match="no valid AI analyses"):
        enrich_best_existing(url, limit=20)
    repo.engine.dispose()


def test_intern_title_gets_junior_scoring_not_unknown_experience():
    matcher = RuleBasedMatcher(sample(), {"junior": ["junior", "internship"]})
    intern = matcher.score(example_job(
        title="Machine Learning Intern", description="Python FastAPI. Remote worldwide."
    ))
    assert intern.experience_level == "junior"
    assert intern.match_score >= 65


def test_ats_remote_worldwide_location_needs_turkey_eligibility_review():
    matcher = RuleBasedMatcher(sample(), {"junior": ["internship", "junior"]})
    role = example_job(
        title="Python Intern", description="Python FastAPI SQL trainee position."
    ).model_copy(update={"location": "Remote Worldwide", "remote_type": "unknown"})
    scored = matcher.score(role)
    assert scored.experience_level == "junior"
    assert scored.eligibility_status == "needs_review"
    assert scored.turkey_eligibility == "unknown"
    assert scored.match_score >= 75


@pytest.mark.parametrize("scope", [
    "Remote Worldwide",
    "Remote, work from anywhere",
    "Global remote",
    "Remote from anywhere",
    "Remote globally",
])
def test_global_remote_scope_is_a_review_match_not_turkey_eligibility(scope):
    matcher = RuleBasedMatcher(sample(), {"junior": ["internship", "junior"]})
    role = example_job(
        title="Python Intern", description="Python FastAPI SQL trainee position."
    ).model_copy(update={"location": scope, "remote_type": "unknown"})

    scored = matcher.score(role)

    assert scored.remote_type == "remote"
    assert scored.eligibility_status == "needs_review"
    assert scored.turkey_eligibility == "unknown"
    assert scored.match_score >= 65


def test_explicit_remote_from_turkiye_can_be_verified():
    matcher = RuleBasedMatcher(sample(), {"junior": ["internship", "junior"]})
    role = example_job(
        title="Python Intern",
        description="Python FastAPI SQL trainee position. Remote from Türkiye.",
    )

    scored = matcher.score(role)

    assert scored.eligibility_status == "eligible"
    assert scored.turkey_eligibility == "verified"


def test_remote_us_only_hyphen_overrides_any_worldwide_claim():
    matcher = RuleBasedMatcher(sample(), {"junior": ["internship", "junior"]})
    role = example_job(
        title="Python Intern",
        description="Python FastAPI. Remote worldwide opportunities at this firm."
    ).model_copy(update={"location": "Remote US-only", "remote_type": "unknown"})
    scored = matcher.score(role)
    assert scored.eligibility_status == "ineligible"
    assert scored.match_score >= 60


def test_domestic_ankara_without_country_name_is_eligible():
    matcher = RuleBasedMatcher(sample(), {"junior": ["internship", "junior"]})
    role = example_job(
        title="Junior Python Developer", description="Python backend work."
    ).model_copy(update={"location": "Ankara", "remote_type": "onsite"})
    scored = matcher.score(role)
    assert scored.eligibility_status == "eligible"

def test_electronics_candidate_new_grad_skills_match_without_lowering_threshold():
    from datetime import datetime, timezone

    profile = {
        "skills": ["C++", "ROS", "Gazebo", "Python", "SQL", "API", "GitHub"],
        "target_roles": ["Junior Software Engineer", "AI Automation Engineer"],
        "target_countries": ["Türkiye"],
    }
    matcher = RuleBasedMatcher(
        profile, {"junior": ["junior"], "senior": ["senior", "staff"]},
        prioritize_turkiye=True,
    )
    job = example_job(
        title="New Grad Robotics Software Engineer",
        description=(
            "C++ ROS 2 Gazebo software development. Final-year students welcome. "
            "Istanbul office; paid full-time role."
        ),
    ).model_copy(update={
        "location": "Istanbul",
        "remote_type": "hybrid",
        "published_at": datetime.now(timezone.utc),
    })

    scored = matcher.score(job)

    assert scored.experience_level == "junior"
    assert {"C++", "ROS", "Gazebo"}.issubset(set(scored.skills_required))
    assert scored.eligibility_status == "eligible"
    assert scored.match_score >= 70


def test_robotics_skill_match_does_not_override_senior_or_ineligible_gates():
    profile = {
        "skills": ["C++", "ROS", "Gazebo", "Python"],
        "target_roles": ["Junior Software Engineer"],
        "target_countries": ["Türkiye"],
    }
    matcher = RuleBasedMatcher(
        profile, {"junior": ["junior"], "senior": ["senior", "staff"]},
        prioritize_turkiye=True,
    )
    job = example_job(
        title="Senior Robotics Software Engineer",
        description="C++ ROS Gazebo; requires minimum 8 years of experience. US only remote.",
    ).model_copy(update={"location": "Remote US-only", "remote_type": "remote"})

    scored = matcher.score(job)

    assert scored.experience_level == "senior"
    assert scored.eligibility_status == "ineligible"
    assert scored.match_score <= 35

def test_security_specialist_role_stays_below_threshold_without_profile_evidence():
    profile = {
        "skills": ["Python", "C++", "Java", "JavaScript", "SQL"],
        "target_roles": ["Junior Software Engineer"],
        "target_countries": ["Türkiye"],
    }
    matcher = RuleBasedMatcher(
        profile, {"junior": ["junior"], "senior": ["senior", "staff"]},
        prioritize_turkiye=True,
    )
    role = example_job(
        title="Security Software Engineer",
        description=(
            "Python C++ Java JavaScript SQL. Home based - Worldwide. "
            "Security engineering and vulnerability research."
        ),
    ).model_copy(update={"location": "Home based - Worldwide"})
    scored = matcher.score(role)
    assert scored.match_score <= 69
    assert "Güvenlik alanı için profilde açık beceri veya deneyim kanıtı yok" in scored.gaps


def test_security_role_can_score_when_profile_has_explicit_security_evidence():
    profile = {
        "skills": ["Python", "Application Security"],
        "experience": ["secure coding"],
        "target_roles": ["Junior Software Engineer"],
        "target_countries": ["Türkiye"],
    }
    matcher = RuleBasedMatcher(
        profile, {"junior": ["junior"], "senior": ["senior", "staff"]},
        prioritize_turkiye=True,
    )
    role = example_job(
        title="Junior Security Software Engineer",
        description=(
            "Python application security and secure coding. "
            "Home based - Worldwide."
        ),
    ).model_copy(update={"location": "Home based - Worldwide"})
    scored = matcher.score(role)
    assert scored.match_score >= 70
    assert "Güvenlik alanı için profilde açık beceri veya deneyim kanıtı yok" not in scored.gaps


def test_private_profile_patch_preserves_base_and_corrects_explicit_facts(monkeypatch):
    original = sample() | {
        "education": "Current degree",
        "expected_graduation": "2027",
        "languages": ["English (B1)", "Turkish"],
        "experience": ["Example internship"],
        "unrelated_private_setting": "preserved",
    }
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(original))
    monkeypatch.setenv("CAREERHUNTER_PROFILE_PATCH_JSON", json.dumps({
        "set": {
            "expected_graduation": "2028-01",
            "languages": ["English (C1 self-assessed; B1 certificate)", "Turkish"],
        },
        "add": {
            "skills": ["python", "Digital Circuit Design"],
            "target_roles": ["Junior Electronics Engineer"],
            "experience": ["Independent projects"],
        },
    }))
    result = load_match_profile()
    assert result["skills"] == original["skills"] + ["Digital Circuit Design"]
    assert result["target_roles"] == original["target_roles"] + ["Junior Electronics Engineer"]
    assert result["experience"] == ["Example internship", "Independent projects"]
    assert result["expected_graduation"] == "2028-01"
    assert result["languages"][0] == "English (C1 self-assessed; B1 certificate)"
    assert result["unrelated_private_setting"] == "preserved"
    assert original["experience"] == ["Example internship"]


@pytest.mark.parametrize("patch", [
    {"set": {"professional_years": "9"}},
    {"add": {"skills": "Python"}},
    {"add": {"credentials": ["example"]}},
    {"set": {"languages": []}, "unknown": {}},
    {"set": {"education": 1}},
])
def test_private_profile_patch_rejects_unknown_or_invalid_values(monkeypatch, patch):
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(sample()))
    monkeypatch.setenv("CAREERHUNTER_PROFILE_PATCH_JSON", json.dumps(patch))
    with pytest.raises(ValueError, match="profile"):
        load_match_profile()


def test_private_profile_patch_bounds_new_items_without_losing_base(monkeypatch):
    original = sample() | {"skills": [f"skill-{i}" for i in range(69)]}
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(original))
    monkeypatch.setenv("CAREERHUNTER_PROFILE_PATCH_JSON", json.dumps({
        "add": {"skills": ["SKILL-0", "new-1", "new-2"]},
    }))
    assert load_match_profile()["skills"] == original["skills"] + ["new-1"]


def test_private_profile_patch_cannot_replace_missing_production_base(monkeypatch):
    monkeypatch.delenv("CAREERHUNTER_PROFILE_JSON", raising=False)
    monkeypatch.setenv("CAREERHUNTER_PROFILE_PATCH_JSON", '{"add":{"skills":["Python"]}}')
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with pytest.raises(RuntimeError, match="not configured"):
        load_match_profile()



def test_private_database_patch_applies_without_replacing_base(monkeypatch):
    from sqlalchemy import create_engine, text

    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps(sample()))
    engine = create_engine("sqlite:///:memory:")
    try:
        original = load_match_profile(engine)
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE careerhunter_candidate_profile_patch "
                "(id INTEGER PRIMARY KEY, patch_json TEXT NOT NULL)"
            ))
            connection.execute(text(
                "INSERT INTO careerhunter_candidate_profile_patch VALUES (1, :patch)"
            ), {"patch": json.dumps({
                "add": {"skills": ["Digital Circuit Design"]},
                "set": {"expected_graduation": "2028-01"},
            })})
        profile = load_match_profile(engine)
        assert profile["skills"] == original["skills"] + ["Digital Circuit Design"]
        assert profile["expected_graduation"] == "2028-01"
        assert profile["target_roles"] == original["target_roles"]
    finally:
        engine.dispose()

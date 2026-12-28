"""Evidence-calibrated matching for transferable early-career skills."""
from careerhunter.agents.job_matcher import RuleBasedMatcher
from careerhunter.models import Job


PROFILE = {
    "skills": [
        "python", "REST API", "FastAPI", "LLM workflows", "GitHub Actions",
        "Software Testing", "Data Analysis", "Product Prototyping", "PostgreSQL",
    ],
    "target_roles": [
        "Junior Software Engineer", "AI Product Engineer", "Forward Deployed Engineer",
        "Product Specialist", "Product Analyst",
    ],
    "career_stage": "student, early career",
    "target_countries": ["Türkiye"],
}
KEYWORDS = {"junior": ["junior"], "senior": ["senior", "staff"]}


def score(title, description, location="Istanbul, Turkey", remote="hybrid", profile=PROFILE):
    job = Job(
        job_id="generic-fixture", source="greenhouse", company="Example",
        title=title, description=description, location=location, remote_type=remote,
        job_url="https://boards.greenhouse.io/example/jobs/1",
        source_url="https://boards-api.greenhouse.io/v1/boards/example/jobs",
    )
    return RuleBasedMatcher(profile, KEYWORDS, prioritize_turkiye=True).score(job)


def test_forward_deployed_recognizes_real_api_and_ai_work():
    result = score(
        "Forward Deployed Engineer",
        "0–2 years of experience. Python, FastAPI, RESTful services, LLM agents. "
        "Final-year students welcome.",
    )
    assert result.match_score >= 70
    assert {"python", "REST API", "FastAPI", "LLM workflows"}.issubset(result.skills_required)
    assert result.eligibility_status == "eligible"


def test_technical_product_role_transferable_evidence():
    result = score(
        "Product Specialist",
        "Final-year students welcome. Analyze and interpret data, product prototyping, "
        "software testing. Help develop new technical products.",
    )
    assert result.match_score >= 70
    assert {"Data Analysis", "Product Prototyping", "Software Testing"}.issubset(
        result.skills_required
    )


def test_product_specialist_hard_qualification_is_not_a_match():
    result = score(
        "Product Specialist",
        "Requirements: University degree. At least 1 year of experience in product management. "
        "Python, FastAPI, REST API, data analysis, software testing, product prototyping.",
    )
    assert result.match_score < 70
    assert any("diploma" in reason.lower() or "ürün" in reason.lower() for reason in result.gaps)


def test_engineering_new_role_does_not_override_unrelated_artist():
    result = score(
        "Visual Development Artist",
        "At least 1 year of experience as a 2D artist. Portfolio of art. "
        "Python, REST API, data analysis, product prototyping, software testing.",
    )
    assert result.match_score < 70


def test_role_and_skill_aliases_do_not_override_experience_and_geography():
    result = score(
        "Senior Forward Deployed Engineer",
        "Requires at least 8 years of experience. Python FastAPI REST API LLM agents.",
        "Remote US-only", "remote",
    )
    assert result.match_score <= 35
    assert result.eligibility_status == "ineligible"


def test_duplicate_skill_aliases_are_not_extra_evidence():
    profile = dict(PROFILE, skills=[
        "SQL", "PostgreSQL", "postgresql", "Python", "Docker", "FastAPI",
    ])
    same = dict(profile, skills=["SQL", "Python", "Docker", "FastAPI", "C++"])
    description = "Final-year students welcome. SQL PostgreSQL database."
    result = score("Junior Software Engineer", description, profile=profile)
    comparison = score("Junior Software Engineer", description, profile=same)
    assert result.match_score == comparison.match_score


def test_other_domestic_city_is_review_not_automatic_application():
    profile = dict(PROFILE, work_preferences=[
        "Türkiye-wide on-site or hybrid: relocation subject to confirmation"
    ])
    result = score(
        "Junior Software Engineer",
        "Python FastAPI REST API LLM agents. Final-year students welcome.",
        "Ankara", "onsite", profile=profile,
    )
    assert 60 <= result.match_score < 70
    assert any("taşınma" in reason.lower() for reason in result.gaps)

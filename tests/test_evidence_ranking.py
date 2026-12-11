from careerhunter.agents.job_matcher import RuleBasedMatcher
from careerhunter.models import Job


def test_evidence_gates_keep_clear_local_matches_above_ambiguous_jobs():
    matcher = RuleBasedMatcher(
        {"skills": ["Python", "SQL", "Docker", "Java", "Playwright"],
         "target_roles": ["Software Engineer", "QA Automation", "Electrical Engineer"],
         "target_countries": ["Türkiye"]},
        {"junior": ["junior", "graduate", "internship"], "senior": ["senior"]},
        prioritize_turkiye=True,
    )

    def score(title, location, description, remote_type="unknown"):
        job = Job(job_id="fixture", source="greenhouse", company="Example",
                  title=title, location=location, description=description, remote_type=remote_type,
                  job_url="https://example.org/job", source_url="https://example.org/")
        return matcher.score(job)

    skills = "Python, SQL, Docker, Java, Playwright. "
    tr = score("Junior QA Tester", "Remote - Türkiye",
               skills + "0–3 years of experience. Final-year students welcome.")
    assert tr.match_score >= 70
    assert tr.eligibility_status == "eligible"
    assert tr.experience_level == "junior"
    local = score("Yeni Mezun Elektrik Mühendisi", "Sakarya, Hibrit", skills, "hybrid")
    assert 70 <= local.match_score < tr.match_score
    assert score("Junior Software Engineer", "Mountain View", skills).match_score < 70
    assert score("Junior Software Engineer", "Remote", skills).match_score < 70
    assert score("Junior Software Engineer", "Remote - US", skills).eligibility_status == "ineligible"
    assert score("Junior Software Engineer", "Remote - EMEA", skills).match_score < 70
    assert score("Junior Software Engineer", "US Remote", skills).eligibility_status == "ineligible"
    canonical = score("Graduate Software Engineer", "Home based - Worldwide",
                      "This is a globally remote role. " + skills)
    assert canonical.match_score >= 70
    assert canonical.remote_type == "remote"
    m = score("New Grad - Engineering", "İstanbul, Turkey",
              "Software development. Final-year students welcome. Python and SQL.", "hybrid")
    assert m.match_score >= 70
    assert score("New Grad - Engineering", "İstanbul, Turkey",
                 "Mechanical CAD design only.", "hybrid").match_score < 70
    assert score("Junior Software Engineer", "Remote - Türkiye", "").match_score >= 70
    assert score("Junior Software Engineer", "Remote - Türkiye",
                 skills + "US only").match_score <= 35
    assert score("Software Engineer Intern", "Remote - Türkiye", skills).match_score <= 15
    assert score("Junior Software Engineer", "Remote - Türkiye",
                 skills + "Application fee of 100 USD.").match_score <= 15
    assert score("Junior Software Engineer", "Remote - Türkiye",
                 skills + "Completed bachelor's degree required.").match_score < 70
    assert score("Junior Software Engineer", "Remote - Türkiye",
                 skills + "At least 5 years of experience required.").match_score <= 20

    assert score("Junior Software Engineer with Accounting Experience", "Türkiye, Remote",
                 skills + "Prior experience as an accountant or financial analyst.").match_score < 70
    assert score("Software Engineer II", "Türkiye, Remote",
                 skills + "3–7 years of experience.").match_score < 70
    assert score("Software Engineer II", "Türkiye, Remote",
                 skills + "0–2 years of experience.").match_score >= 70
    assert score("Junior Software Engineer", "Türkiye, Remote",
                 skills + "Works on accounting software; accounting is a plus.").match_score >= 70

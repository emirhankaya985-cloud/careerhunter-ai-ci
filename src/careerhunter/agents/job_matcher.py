"""Explainable, evidence-bound, private-profile job matching.

This baseline requires no external LLM key. Generative AI enrichment is a
separate, optional second pass and is never represented as part of this score.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from careerhunter.models import Job
from careerhunter.country_rules import assess_country


SKILL_ALIASES = {
    "Python": ("python",),
    "SQL": ("sql", "postgresql", "mysql", "sqlalchemy"),
    "PostgreSQL": ("postgresql", "postgres",),
    "FastAPI": ("fastapi",),
    "PyTorch": ("pytorch", "torch"),
    "Machine Learning": ("machine learning", "ml engineer", "mlops"),
    "Computer Vision": ("computer vision", "image processing", "object detection"),
    "YOLO": ("yolo", "ultralytics"),
    "OpenCV": ("opencv",),
    "AI Automation": ("ai automation", "workflow automation", "automated workflows"),
    "Docker": ("docker", "containerization"),
    "Playwright": ("playwright", "browser automation"),
    "REST API": ("rest api", "restful", "restful services", "rest apis", "api development"),
    "RAG": ("retrieval augmented generation", "rag"),
    "JavaScript": ("javascript", "typescript", "node.js"),
    "Data Analysis": ("data analysis", "data analytics", "pandas",
                      "analyze and interpret data", "analyzing and interpreting data",
                      "analyse and interpret data", "analyze data", "analyse data"),
    "Data Validation": ("data validation", "data quality checks", "validate data"),
    "LLM workflows": ("llm workflows", "llm agents", "large language models",
                      "agentic workflows", "llm applications"),
    "GitHub Actions": ("github actions",),
    "CI/CD": ("ci/cd", "continuous integration", "continuous delivery"),
    "Software Testing": ("software testing", "unit testing", "integration testing",
                         "automated testing", "test automation", "pytest"),
    "Test Automation": ("test automation", "automated testing", "pytest"),
    "Workflow Orchestration": ("workflow orchestration", "workflow automation",
                               "automated workflows"),
    "Product Prototyping": ("product prototyping", "technical product prototyping",
                            "prototype development"),
    "Java": ("java",),
    "Embedded Systems": ("embedded systems", "embedded software", "microcontrollers"),
    "Signal Processing": ("signal processing", "digital signal processing"),
    "Digital Circuit Design": ("digital circuit design", "digital circuits"),
    "Electronic Circuits": ("electronic circuits", "electronics design"),
    "Microprocessors": ("microprocessors", "microprocessor"),
    "C#": ("c#", "c sharp"),
    "Unity": ("unity", "unity3d"),
    "React": ("react", "react.js", "reactjs"),
    "Kubernetes": ("kubernetes", "k8s"),
    "Photoshop": ("photoshop",),
    "Illustrator": ("illustrator",),
    "C++": ("c++", "cpp", "c plus plus"),
    "ROS": ("ros", "ros 2", "ros2", "robot operating system"),
    "ROS 2": ("ros 2", "ros2", "robot operating system"),
    "Gazebo": ("gazebo", "gazebo simulator"),
    "GitHub": ("github", "github actions"),
    "API": ("api", "apis", "api development", "application programming interface"),
}
ROLE_FAMILIES = (
    (("python", "backend", "back-end", "software engineer", "software developer",
      "yazılım mühendisi", "yazılım geliştirici", "frontend engineer", "full stack developer"),
     ("Python", "Backend", "Software")),
    (("machine learning", "ml engineer", "ai engineer", "artificial intelligence",
      "computer vision", "deep learning"), ("AI", "Machine Learning", "Computer Vision")),
    (("automation", "qa engineer", "qa tester", "test engineer", "test automation",
      "quality assurance", "test mühendisi", "sdet", "rpa"),
     ("Automation", "QA")),
    (("technical support", "technical operations", "support engineer",
      "solutions engineer", "forward deployed engineer", "forward-deployed engineer",
      "implementation engineer"), ("Technical Support", "Solutions", "Forward Deployed",
                                    "Forward-Deployed", "Implementation")),
    (("product specialist", "product analyst", "product operations", "ai product engineer",
      "ai native product engineer", "ai-native product engineer", "technical product specialist"),
     ("Product Specialist", "Product Analyst", "Product Operations", "Product Engineer")),
    (("ai evaluator", "ai evaluation", "ai trainer", "ai quality analyst"),
     ("AI Evaluator", "AI Evaluation", "AI Trainer", "AI Quality")),
    (("data engineer", "data analyst", "data scientist", "veri analisti", "veri bilimci"), ("Data", "Veri")),
    (("electrical engineer", "electronics engineer", "embedded software", "firmware",
      "industrial automation", "elektrik mühendisi", "elektronik mühendisi",
      "gömülü yazılım", "otomasyon mühendisi"), ("Electrical", "Electronics",
                                                "Embedded", "Elektrik", "Elektronik", "Automation")),
    (("robotics engineer", "robotics software", "autonomous systems engineer",
      "autonomous software engineer", "control systems engineer", "mechatronics engineer"),
     ("Robotics", "Autonomous", "Control Systems", "Mechatronics")),
)


# Closely overlapping names count once for scoring, but keep matched labels.
_SKILL_LOOKUP = {name.casefold(): aliases for name, aliases in SKILL_ALIASES.items()}
_SKILL_GROUPS = {
    "sql": "sql", "postgresql": "sql",
    "api": "api", "rest api": "api",
    "ros": "ros", "ros 2": "ros",
    "github": "github", "github actions": "github",
    "software testing": "software testing", "test automation": "software testing",
    "ai automation": "workflow automation", "workflow orchestration": "workflow automation",
}


def _skill_group(name: str) -> str:
    key = name.casefold()
    return _SKILL_GROUPS.get(key, key)


_SECURITY_DOMAIN_TITLE = re.compile(
    r"\b(?:security|secure|cyber[ -]?security|information security|infosec|"
    r"application security|product security|penetration[ -]?testing)\b",
    re.IGNORECASE,
)
_SECURITY_PROFILE_EVIDENCE = re.compile(
    r"\b(?:security engineering|security engineer|security specialist|"
    r"cyber[ -]?security|information security|infosec|appsec|"
    r"application security|product security|penetration testing|"
    r"vulnerability (?:research|management|analysis)|threat modeling|"
    r"secure coding|container security|security operations)\b",
    re.IGNORECASE,
)


def _contains(text: str, term: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)", text))


class RuleBasedMatcher:
    """Weighted personal fit scoring with explicit eligibility uncertainty."""

    def __init__(self, profile: dict, keywords: dict, *, prioritize_turkiye: bool = False):
        self.profile = profile
        self.keywords = keywords
        self.prioritize_turkiye = prioritize_turkiye

    def score(self, job: Job) -> Job:
        # Turkish capital dotted İ casefolds to i + combining dot. Normalize
        # that pair so a city spelled İstanbul matches the same as Istanbul.
        def fold(value: str) -> str:
            return value.casefold().replace("i\u0307", "i")

        title = fold(job.title)
        location = fold(job.location)
        text = fold(f"{job.title} {job.location} {job.description[:18000]}")
        worldwide_location = any(_contains(location, term) for term in (
            "home based - worldwide", "home based worldwide", "home-based worldwide",
            "worldwide remote", "remote worldwide",
        ))
        # Some ATS feeds encode Remote Worldwide only in the location field.
        # Do not infer global work eligibility from a bare "Remote" label.
        remote = (job.remote_type == "remote" or _contains(title, "remote")
                  or _contains(location, "remote") or worldwide_location)
        # The ATS may encode remote scope only in the title/location while its
        # normalized remote_type remains unknown. Preserve that source evidence
        # so downstream application gates do not discard a listed remote role.
        if job.remote_type == "unknown" and (
            _contains(title, "remote") or _contains(location, "remote") or worldwide_location
        ):
            job.remote_type = "remote"
        junior_terms = self.keywords.get("junior", []) + [
            "intern", "apprentice", "trainee", "new grad", "new graduate",
            "early career", "early careers", "entry level", "entry-level", "graduate engineer",
            "graduate program", "graduate programme", "graduate development",
            "yeni mezun", "başlangıç seviyesi"]
        is_internship = any(_contains(title, term) for term in (
            "intern", "internship", "staj", "stajyer", "apprenticeship", "apprentice"
        ))
        senior_terms = self.keywords.get("senior", []) + ["head of", "vp", "vice president"]

        is_senior = any(_contains(title, term.casefold()) for term in senior_terms)
        is_junior = any(_contains(title, term.casefold()) for term in junior_terms)
        # Capture the lower bound of experience ranges, not a maximum or company history.
        # "Up to 3 years" and "1–3 years" are not 3-year minimums.
        requirement_text = fold(job.description[:18000])
        minimum_text = re.sub(r"(?:up to|at most)\s+\d{1,2}\+?\s+years?", "", requirement_text)
        min_years = [
            int(v) for v in re.findall(
                r"(?<![\w\d])(\d{1,2})(?:\s*[-–—]\s*\d{1,2}|\s+to\s+\d{1,2})?\+?\s+"
                r"years?\s+(?:of\s+)?(?:(?:relevant|professional|industry|work|hands-on)\s+)*"
                r"experience\b", minimum_text
            )
        ]
        explicit_min_years = [
            int(v) for v in re.findall(
                r"(?:minimum(?: of)?|at least|requires?)\s+(\d{1,2})\+?\s+years?\b"
                r"(?=[^.!?;\n]{0,80}\bexperience\b|[,.;]|$)", requirement_text
            )
        ]
        requires_senior_experience = bool(
            explicit_min_years and max(explicit_min_years) >= 5
        ) or bool(min_years and min(min_years) >= 5)
        junior_evidence = is_junior or any(_contains(requirement_text, term) for term in (
            "no experience required", "recent graduates", "degree in progress", "final-year students",
            "deneyim şartı aranmamaktadır", "son sınıf öğrencileri", "yeni mezun"
        )) or bool(min_years and min(min_years) <= 1)
        if is_senior or requires_senior_experience:
            job.experience_level = "senior"
            experience_points = 2
        elif is_junior or (self.prioritize_turkiye and junior_evidence):
            job.experience_level = "junior"
            experience_points = 25
        else:
            job.experience_level = "unknown"
            experience_points = 13

        declared_by_key = {}
        for skill in self.profile.get("skills", []):
            label = str(skill).strip()
            if label:
                declared_by_key.setdefault(fold(label), label)
        declared = list(declared_by_key.values())
        matched = [
            skill for skill in declared if any(
                _contains(text, alias)
                for alias in _SKILL_LOOKUP.get(fold(skill), (fold(skill),))
            )
        ]
        matched_groups = {_skill_group(skill) for skill in matched}
        if self.prioritize_turkiye:
            # Use detected listing technologies, not total portfolio length.
            # A three-skill floor prevents one keyword from earning full credit.
            detected_groups = {
                _skill_group(skill)
                for skill, aliases in SKILL_ALIASES.items()
                if any(_contains(text, alias) for alias in aliases)
            } | matched_groups
            denom = min(5, max(3, len(detected_groups)))
            technical = round(35 * min(len(matched_groups) / denom, 1))
        else:
            denom = min(5, max(1, len({_skill_group(skill) for skill in declared})))
            technical = round(35 * min(len(matched_groups) / denom, 1))

        roles = [str(role).casefold() for role in self.profile.get("target_roles", [])]
        matched_family = False
        for title_terms, family_terms in ROLE_FAMILIES:
            if any(_contains(title, token) for token in title_terms) and any(
                any(_contains(role, hint.casefold()) for hint in family_terms)
                for role in roles
            ):
                matched_family = True
                break
        if self.prioritize_turkiye and not matched_family and is_junior and _contains(title, "engineering"):
            matched_family = any(_contains(requirement_text, signal) for signal in (
                "software development", "software engineering", "write software",
                "develop software", "backend systems", "test automation",
                "software lifecycle", "testable code",
            )) and any(any(_contains(role, term) for term in (
                "software", "python", "backend", "developer", "qa"
            )) for role in roles)
        # Robotics titles can match when the candidate has at least two distinct,
        # explicitly declared robotics stack skills, even if target_roles is broad.
        robotics_title = any(_contains(title, term) for term in (
            "robotics", "autonomous systems", "mechatronics", "control systems"
        ))
        robotics_skill_groups = (
            ("C++",), ("ROS", "ROS 2"), ("Gazebo",),
        )
        robotics_evidence = sum(any(skill in matched for skill in group)
                                for group in robotics_skill_groups)
        if robotics_title and robotics_evidence >= 2:
            matched_family = True

        generic_role_terms = {"engineer", "developer", "analyst", "support", "intern"}
        title_role = any(_contains(title, role) for role in roles if role)
        generic_overlap = any(_contains(title, x) for x in generic_role_terms)
        career_points = 20 if title_role or matched_family else 6 if generic_overlap else 0

        # "Remote" alone is not evidence of eligibility from Türkiye.
        # Do not infer work permits or visa sponsorship for other countries.
        abroad_only = any(_contains(text, term) for term in (
            "us only", "usa only", "united states only", "uk only",
            "eu only", "must be based in the us", "must reside in the us",
            "remote within the us", "remote within the uk")) or bool(re.search(
                r"(?<!\w)(?:us|usa|uk|eu|germany|united[ -]states|united[ -]kingdom)"
                r"[- ]+only(?!\w)", text
            ))
        explicit_turkey = remote and any(
            _contains(text, term) for term in (
                "remote in turkey", "remote from turkey", "remote from türkiye",
                "based in turkey", "based in türkiye", "remote in türkiye",
                "türkiye geneli uzaktan", "türkiye'den uzaktan")
        )
        domestic = any(_contains(location, term) for term in (
            "turkey", "türkiye", "istanbul", "ankara", "izmir", "sakarya",
            "adapazarı", "serdivan", "hendek", "akyazı"))
        local_city = any(_contains(location, term) for term in (
            "istanbul", "sakarya", "adapazarı", "serdivan", "hendek", "akyazı"
        ))
        hybrid = job.remote_type == "hybrid" or any(_contains(location, term) for term in (
            "hybrid", "hibrit"
        ))
        global_scope = remote and (worldwide_location or any(
            _contains(location, term) or _contains(requirement_text, term)
            for term in ("remote worldwide", "worldwide remote", "work from anywhere",
                         "global remote", "globally remote", "remote anywhere")
        ))
        regional_remote = remote and not domestic and bool(re.search(
            r"\bremote\b[\s,()/-]*(?:united states|usa|us|united kingdom|uk|european union|eu)\b"
            r"(?:\s+only)?[\s)]*$|^(?:united states|usa|us|united kingdom|uk|european union|eu)"
            r"[\s,()/-]+remote\b", location
        ))
        if (abroad_only or (self.prioritize_turkiye and regional_remote)) and remote:
            job.turkey_eligibility = "ineligible"
            job.eligibility_status = "ineligible"
            remote_points = 5
        elif explicit_turkey or domestic or (self.prioritize_turkiye and global_scope):
            job.turkey_eligibility = "verified"
            job.eligibility_status = "eligible"
            remote_points = 10
            if self.prioritize_turkiye:
                remote_points = 20 if remote and not hybrid else 10 if local_city else 0
        else:
            job.turkey_eligibility = "unknown"
            job.eligibility_status = "needs_review"
            remote_points = 5 if remote else 0

        freshness = 5
        if job.published_at:
            age = max(0, (datetime.now(timezone.utc) - job.published_at).days)
            freshness = 10 if age <= 7 else 7 if age <= 30 else 3 if age <= 90 else 0

        total = technical + experience_points + career_points + remote_points + freshness
        gate_reason = ""
        accounting_required = _contains(title, "with accounting experience") or _contains(
            requirement_text, "prior experience as an accountant or financial analyst"
        )
        accounting_known = any(any(_contains(fold(value), term) for term in (
            "accounting", "accountant", "financial analyst", "muhasebe", "muhasebeci"
        )) for key in ("experience", "skills") for value in self.profile.get(key, []))
        mid_level_title = bool(re.search(r"\b(?:engineer|developer)\s+(?:ii|2)\b", title))
        three_year_min = bool(min_years and min(min_years) >= 3) or bool(
            explicit_min_years and max(explicit_min_years) >= 3
        )
        entry_years = bool(min_years and min(min_years) <= 2)
        degree_completed = any(_contains(requirement_text, phrase) for phrase in (
            "completed bachelor's degree required", "must have completed your degree",
            "completed bachelor’s degree required", "mezuniyet şartı",
            "degree in computer science is required", "degree in software engineering is required",
        ))
        student_welcome = any(_contains(requirement_text, phrase) for phrase in (
            "final-year students", "final year students", "current students",
            "degree in progress", "son sınıf öğrencileri",
        ))
        listed_degree = bool(re.search(
            r"(?:requirements|qualifications|what (?:we(?:'|’)re|we are) looking for)"
            r"\s*:\s*(?:a\s+)?(?:university|bachelor(?:'s|’s)?) degree\b",
            requirement_text,
        ))
        degree_completed = degree_completed or (listed_degree and not student_welcome)
        product_experience_required = bool(re.search(
            r"\b(?:at least|minimum(?: of)?|requires?)\s+\d{1,2}\+?\s+years?"
            r"\s+(?:of\s+)?experience\s+(?:in|with|as)\s+"
            r"(?:product management|(?:a\s+)?product manager|(?:a\s+)?product specialist)\b",
            requirement_text,
        ))
        product_experience_evidence = any(
            re.search(r"\b(?:professional product management experience|product manager at)\b",
                      fold(str(item)))
            for item in self.profile.get("experience", [])
        )
        wider_domestic_review = domestic and any(
            _contains(fold(str(item)), "relocation subject to confirmation")
            for item in self.profile.get("work_preferences", [])
        )
        fee = any(_contains(requirement_text, phrase) for phrase in (
            "application fee of", "fee is required to apply", "başvuru ücreti zorunludur",
        ))
        security_domain_role = bool(_SECURITY_DOMAIN_TITLE.search(title))
        profile_security_text = " ".join(
            str(item)
            for field in ("skills", "experience")
            for item in self.profile.get(field, [])
        )
        has_security_profile_evidence = bool(
            _SECURITY_PROFILE_EVIDENCE.search(fold(profile_security_text))
        )

        if not self.prioritize_turkiye:
            if is_senior or requires_senior_experience:
                total = min(total, 20)
        elif is_internship:
            total, gate_reason = min(total, 15), "Staj: arama kapsamı dışında"
        elif fee:
            total, gate_reason = min(total, 15), "İlanda ücretli başvuru işareti var"
        elif is_senior or requires_senior_experience:
            total = min(total, 20)
        elif job.eligibility_status == "ineligible":
            total, gate_reason = min(total, 35), "Türkiye çalışma bölgesi dışında"
        elif accounting_required and not accounting_known:
            total, gate_reason = min(total, 59), "Muhasebe veya finans analisti deneyimi aranıyor"
        elif security_domain_role and not has_security_profile_evidence:
            total, gate_reason = min(total, 69), (
                "Güvenlik alanı için profilde açık beceri veya deneyim kanıtı yok"
            )
        elif three_year_min or (mid_level_title and not (entry_years or junior_evidence)):
            job.experience_level = "mid"
            total, gate_reason = min(total, 69), "Yeni mezun düzeyine uygun deneyim kanıtı bulunamadı"
        elif product_experience_required and not product_experience_evidence:
            total, gate_reason = min(total, 69), "Profesyonel ürün yönetimi deneyimi doğrulanmalı"
        elif not remote and not local_city:
            if wider_domestic_review:
                total, gate_reason = min(total + 8, 69), "Şehir değişikliği / taşınma koşulu doğrulanmalı"
            else:
                total, gate_reason = min(total, 49), "Türkiye uzaktan veya İstanbul/Sakarya yerel uyumu yok"
        elif not (explicit_turkey or domestic or global_scope) or degree_completed:
            total, gate_reason = min(total, 69), "Türkiye’de çalışma ya da tamamlanmış diploma şartı doğrulanmalı"
        elif career_points != 20:
            total, gate_reason = min(total, 59), "Hedef meslek ailesi doğrulanmadı"
        job.match_score = min(100, max(0, total))
        job.skills_required = matched
        job.score_reasons = [
            "Eşleşen teknolojiler: " + (", ".join(matched) if matched else "bulunamadı"),
            "Pozisyon hedefi: " + ("uyumlu" if career_points == 20 else "kısmen / belirsiz"),
            "Deneyim seviyesi: " + job.experience_level,
            "Türkiye'den çalışma: " + job.turkey_eligibility,
        ]
        if self.prioritize_turkiye and global_scope and job.eligibility_status == "eligible" and not (explicit_turkey or domestic):
            job.score_reasons.append("İlanda dünya geneli uzaktan çalışma açıkça belirtiliyor")
        if gate_reason:
            job.score_reasons.append(gate_reason)
        if requires_senior_experience:
            job.score_reasons.append("İlan deneyim beklentisi: en az 5 yıl")
        for country in self.profile.get("target_countries", [
            "United States", "United Kingdom", "Türkiye", "Australia"
        ]):
            assessment = assess_country(text, country)
            job.score_reasons.append(f"{country} uygunluk taraması: {assessment.status}")
        job.gaps = [gate_reason] if gate_reason else []
        if self.prioritize_turkiye and not matched_groups:
            job.gaps.append("İlanda açık beceri eşleşmesi bulunamadı; ayrıntılı inceleme gerekli")
        if is_senior or requires_senior_experience:
            job.gaps.append("Senior / yüksek deneyim gereksinimi")
        if job.eligibility_status == "needs_review":
            job.gaps.append("Türkiye'den çalışma veya vize/sponsorluk şartı doğrulanmalı")
        if job.eligibility_status == "ineligible":
            job.gaps.append("Remote çalışma bölgesi Türkiye'yi kapsamıyor")
        job.match_method = "rules"
        return job


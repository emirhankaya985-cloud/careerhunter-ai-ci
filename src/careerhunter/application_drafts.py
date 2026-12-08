"""Prepare review-only application email text from verified public ATS evidence."""
from __future__ import annotations

import re
from datetime import timedelta

from .job_quality import classify_profile_fit
from .models import Contact, Job, utc_now

_INTERNSHIP = re.compile(r"\b(?:intern|internship|trainee|staj|stajyer)\b", re.I)


def prepare_application_draft(job: Job, contact: Contact) -> Contact:
    """Never send mail, attach a CV, or invent candidate qualifications."""
    now = utc_now()
    if (
        job.status not in {"new", "seen"}
        or job.verification_status not in {"ATS_LISTED", "EMPLOYER_CONFIRMED"}
        or job.verification_observed_at is None
        or not now - timedelta(hours=48) <= job.verification_observed_at <= now
        or (job.application_deadline is not None and job.application_deadline <= now)
        or job.eligibility_status != "eligible"
        or job.turkey_eligibility != "verified"
        or job.remote_type != "remote"
        or _INTERNSHIP.search(job.title + " " + job.employment_type)
        or contact.do_not_contact
        or contact.category != "job_application_email"
        or contact.research_confidence != "high"
        or not contact.email_public
        or str(contact.primary_source_url) != str(job.job_url)
        or not str(job.job_url).startswith("https://")
    ):
        return contact
    fit, _ = classify_profile_fit({
        "title": job.title, "level": job.experience_level,
        "location": job.location, "description": job.description,
        "skills": job.skills_required, "score": job.match_score,
        "remote_type": job.remote_type,
    })
    if fit != "strong_match":
        return contact
    title = " ".join(job.title.split())[:200]
    company = " ".join(job.company.split())[:200]
    contact.message_variant_a = (
        f"Dear {company} Hiring Team,\n\n"
        f"I am interested in your {title} position, advertised at "
        f"{job.job_url}. I would welcome the opportunity to be considered "
        "and to discuss my suitability for the role.\n\n"
        "Thank you for your time and consideration.\n\nKind regards,"
    )
    contact.status = "draft_ready"
    contact.notes = "Review recipient, eligibility, required documents and signature before sending. No CV attached."
    return contact

"""Discover and persist verified application email addresses; never send mail."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

from .application_drafts import prepare_application_draft
from .models import Contact, Job

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w-])", re.I)
PERSONAL_EMAIL_DOMAINS = frozenset({"gmail.com", "yahoo.com", "outlook.com", "hotmail.com",
                                   "icloud.com", "proton.me", "protonmail.com"})
APPLY_BY_EMAIL_RE = re.compile(
    r"\b(?:email|e-mail)\s+(?:your\s+)?application\b"
    r"|\b(?:send|submit|forward)\s+(?:your\s+)?application\b"
    r"|\bapplications?\s+(?:are\s+)?(?:accepted\s+)?(?:by|via)\s+(?:email|e-mail)\b"
    r"|\bapply\s+by\s+(?:email|e-mail)\b",
    re.I,
)


def _application_address(job: Job) -> str | None:
    """Find a listed corporate address near explicit apply-by-email wording."""
    description = job.description or ""
    for match in EMAIL_RE.finditer(description):
        start, end = match.span()
        context = description[max(0, start - 180):min(len(description), end + 180)]
        address = match.group(0).strip().lower()
        local, _, domain = address.rpartition("@")
        if (domain not in PERSONAL_EMAIL_DOMAINS
                and not re.search(r"(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|privacy|legal|support)", local)
                and APPLY_BY_EMAIL_RE.search(context)):
            return address
    return None


def _contact_for(job: Job, address: str) -> Contact:
    identifier = hashlib.sha256(
        "\0".join((job.source, job.job_id, address.casefold())).encode("utf-8")
    ).hexdigest()[:32]
    return Contact(
        person_id="job-email-" + identifier,
        name="Hiring Team",
        company=job.company,
        role="Recruiting / application contact",
        email_public=address,
        primary_source_url=job.job_url,
        category="job_application_email",
        research_sources=[job.source_url, job.job_url],
        verified_context="The official ATS listing explicitly accepts applications by email.",
        evidence_text="ATS-listed email address adjacent to an explicit email-application instruction.",
        research_confidence="high",
        status="discovered",
        relationship_type="recruiter",
    )


def _source_is_official(job: Job) -> bool:
    try:
        host = (urlsplit(str(job.source_url)).hostname or "").lower()
    except ValueError:
        return False
    hosts = {
        "greenhouse": {"boards-api.greenhouse.io", "boards.greenhouse.io"},
        "lever": {"api.lever.co", "jobs.lever.co"},
        "ashby": {"api.ashbyhq.com", "jobs.ashbyhq.com"},
    }
    return host in hosts.get(job.source, set())


def run_auto_outreach(repo, jobs: list[Job], *, dry_run: bool = False) -> dict[str, object]:
    """Persist application evidence and review-only text. Never send mail."""
    touched_jobs: list[Job] = []
    for job in jobs:
        address = _application_address(job) if _source_is_official(job) else None
        if not address:
            continue
        contact = _contact_for(job, address)
        contact = prepare_application_draft(job, contact)
        job.application_method = "email"
        job.application_contact_id = contact.person_id
        touched_jobs.append(job)
        if not dry_run:
            repo.upsert_contact(contact)
    if touched_jobs and not dry_run:
        repo.update_job_scores(touched_jobs)
    return {"status": "discovery_only", "discovered_contacts": len(touched_jobs)}

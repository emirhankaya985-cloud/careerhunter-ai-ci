"""Read-only SmartRecruiters public postings pilot: Bosch Türkiye student roles.

The documented list endpoint is filtered and bounded, therefore never a complete
company board snapshot. Exact job detail is required for factual job evidence.
"""
from __future__ import annotations

import re
from urllib.parse import urlencode, urlsplit

from careerhunter.models import Job, utc_now
from careerhunter.security.validation import validate_slug
from .base import JobSource, SourceError
from .civil_catalog import civil_candidate, civil_title
from .common import clean_html, parse_application_deadline, parse_datetime

MAX_PAGES = 3
PAGE_SIZE = 10
MAX_DETAILS = 6
ID = re.compile(r"^[0-9]{6,30}$")
API = "https://api.smartrecruiters.com/v1/companies/"


class SmartRecruitersSource(JobSource):
    name = "smartrecruiters"
    partial_snapshot = True

    def __init__(self, timeout=10, retries=1, user_agent="CareerHunterAI/0.1"):
        # Stop at any access/rate barrier; never retry a 429 after a short delay.
        super().__init__(timeout=min(timeout, 12), retries=1, user_agent=user_agent)

    @staticmethod
    def _base(slug):
        slug = validate_slug(slug)
        if slug.casefold() != "boschgroup":
            raise ValueError("SmartRecruiters pilot is allowlisted for BoschGroup")
        return f"{API}{slug}/postings"

    @staticmethod
    def _candidate(item):
        title = item.get("name")
        employment = item.get("typeOfEmployment") or {}
        location = item.get("location") or {}
        return bool(isinstance(title, str) and isinstance(employment, dict)
                    and isinstance(location, dict) and location.get("country", "").casefold() == "tr"
                    and employment.get("id") in {"intern", "part-time"}
                    and "smart start" in title.casefold()
                    and civil_title(title))

    def fetch(self, company: str, slug: str) -> list[Job]:
        base = self._base(slug)
        candidates = {}
        for page in range(MAX_PAGES):
            params = urlencode({"q": "Smart Start", "country": "tr", "limit": PAGE_SIZE,
                                "offset": page * PAGE_SIZE})
            payload = self.get_json(f"{base}?{params}")
            if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
                raise SourceError("smartrecruiters: invalid_list")
            rows = payload["content"]
            if len(rows) > PAGE_SIZE:
                raise SourceError("smartrecruiters: unexpected_page_size")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ident = str(row.get("id") or "")
                if ID.fullmatch(ident) and self._candidate(row):
                    candidates.setdefault(ident, row)
            if len(rows) < PAGE_SIZE:
                break
        jobs = []
        # Largest IDs first, then rotate a bounded detail window every four hours
        # (the eight-board, two-per-hour catalog revisits Bosch every four hours).
        ordered = sorted(candidates, reverse=True)
        start = (int(utc_now().timestamp()) // (4 * 3600) * MAX_DETAILS) % max(1, len(ordered))
        for ident in (ordered + ordered)[start:start + min(MAX_DETAILS, len(ordered))]:
            result = self.fetch_one(company, slug, ident)
            if result is not None:
                jobs.append(result)
        return jobs

    def fetch_one(self, company: str, slug: str, ident: str) -> Job | None:
        """Fetch one exact public posting; missing/invalid details are never guessed."""
        base = self._base(slug)
        if not ID.fullmatch(ident):
            raise ValueError("Invalid SmartRecruiters posting ID")
        url = f"{base}/{ident}"
        item = self.get_json(url)
        if not isinstance(item, dict) or str(item.get("id")) != ident:
            raise SourceError("smartrecruiters: mismatched_id")
        employer = item.get("company")
        if not isinstance(employer, dict) or str(employer.get("identifier")).casefold() != slug.casefold():
            raise SourceError("smartrecruiters: mismatched_company")
        if item.get("active") is not True or item.get("visibility") != "PUBLIC":
            return None
        if not self._candidate(item):
            return None
        posting = item.get("postingUrl")
        if not isinstance(posting, str):
            return None
        parsed = urlsplit(posting)
        if (parsed.scheme != "https" or parsed.netloc != "jobs.smartrecruiters.com"
                or parsed.query or parsed.fragment
                or not re.fullmatch(rf"/{re.escape(slug)}/{ident}(?:-[A-Za-z0-9-]+)?/?",
                                    parsed.path, re.I)):
            raise SourceError("smartrecruiters: mismatched_posting_url")
        sections = (item.get("jobAd") or {}).get("sections") or {}
        # Do not retain creator, address, referrals, applicant data or unspecified sections.
        texts = []
        for key in ("jobDescription", "qualifications", "additionalInformation"):
            part = sections.get(key)
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(clean_html(part["text"][:12000]))
        description = " ".join(texts)[:24000].strip()
        if not description or not sections.get("qualifications"):
            return None
        location = item["location"]
        city = str(location.get("city") or "").strip()
        job = Job(job_id=ident, source=self.name, company=company, title=item["name"],
                  location=f"{city}, Türkiye" if city else "Türkiye", description=description,
                  remote_type="remote" if location.get("remote") is True else
                    "hybrid" if location.get("hybrid") is True else "onsite",
                  employment_type=item["typeOfEmployment"].get("label") or "unknown",
                  published_at=parse_datetime(item.get("releasedDate")),
                  application_deadline=parse_application_deadline(description),
                  job_url=posting, source_url=url)
        return job if civil_candidate(job) else None

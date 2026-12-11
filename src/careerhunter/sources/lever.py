from __future__ import annotations

from careerhunter.models import Job
from careerhunter.security.validation import validate_slug

from .base import JobSource
from .common import clean_html, infer_remote, parse_application_deadline, parse_datetime


class LeverSource(JobSource):
    name = "lever"

    def fetch(self, company: str, slug: str) -> list[Job]:
        slug = validate_slug(slug)
        source_url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        payload = self.get_json(source_url)
        return [self.normalize(company, item, source_url) for item in payload]

    @staticmethod
    def normalize(company: str, item: dict, source_url: str) -> Job:
        categories = item.get("categories") or {}
        location = categories.get("location") or "unknown"
        sections = [item.get("description") or item.get("descriptionPlain")]
        raw_lists = item.get("lists")
        if isinstance(raw_lists, list):
            for block in raw_lists[:12]:
                if isinstance(block, dict):
                    sections.extend((block.get("text"), block.get("content")))
        sections.append(item.get("additional") or item.get("additionalPlain"))
        description = " ".join(
            clean_html(text[:8000]) for text in sections if isinstance(text, str)
        )[:24000].strip()
        workplace = {"on-site": "onsite", "remote": "remote", "hybrid": "hybrid"}.get(
            str(item.get("workplaceType", "")).casefold()
        )
        return Job(job_id=str(item["id"]), source="lever", company=company,
                   title=item["text"], location=location, description=description,
                   remote_type=workplace or infer_remote(location, description),
                   employment_type=categories.get("commitment") or "unknown",
                   published_at=parse_datetime(item.get("createdAt")),
                   application_deadline=(parse_datetime(item.get("applicationDeadline"))
                                         or parse_application_deadline(description)),
                   job_url=item.get("hostedUrl") or item.get("applyUrl"), source_url=source_url)


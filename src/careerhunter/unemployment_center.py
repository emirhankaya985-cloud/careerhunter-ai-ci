"""Discover listings via https://unemployment.center/llms.txt; trust only ATS records."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from .agents.job_hunter import SOURCE_CLASSES
from .models import utc_now

API = "https://unemployment.center/api/jobs"
HOSTS = {
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
}
TR = re.compile(r"\b(tr|turkey|türkiye|turkiye|istanbul|sakarya|ankara|izmir|bursa|kocaeli)\b", re.I)
SKIP = re.compile(r"\b(senior|sr|lead|director|staff|principal|internship|intern|founder|manager|architect|head|stajyer|career days)\b", re.I)


def board_key(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    vendor = HOSTS.get(parts.netloc)
    pattern = r"/([A-Za-z0-9_-]{1,80})/" + ("jobs/" if vendor == "greenhouse" else "")
    m = re.fullmatch(pattern + r"([A-Za-z0-9_-]{1,100})(?:/apply|/application)?/?", parts.path)
    return (vendor, *m.groups()) if vendor and m else None


def discover(companies, existing, hour):
    known = {(v, c[v].lower()) for c in companies for v in SOURCE_CLASSES if c.get(v)}
    seen = {(job.source, job.job_id) for job in existing}
    boards = {}
    counts = dict(pages=0, rows=0, boards=0, verified=0, failures=0)
    filters = [
        {"bbox": "25.9,35.95,44.8,42.1", "role": ("engineering", "data-ai")[hour % 2]},
        {"remote": 1, "q": ("junior", "graduate", "Turkey", "worldwide")[hour % 4],
         "role": "tech"},
    ]
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        for query in filters:
            if counts["failures"]:
                break
            try:
                response = client.get(API, params=dict(query, sort="newest", limit=50))
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                    raise ValueError("invalid jobs")
            except (ValueError, httpx.HTTPError):
                counts["failures"] += 1
                break
            counts["pages"] += 1
            rows = data["jobs"][:50]
            missing = [str(r["id"]) for r in rows if isinstance(r, dict)
                       and not r.get("closed") and not r.get("applyUrl")
                       and type(r.get("id")) is int]
            if missing:
                try:
                    detail = client.get(API, params={"ids": ",".join(missing)})
                    detail.raise_for_status()
                    full = detail.json()["jobs"]
                    rows += [r for r in full if isinstance(r, dict) and str(r.get("id")) in missing]
                except (KeyError, TypeError, ValueError, httpx.HTTPError):
                    counts["failures"] += 1
            for row in rows:
                counts["rows"] += 1
                if not isinstance(row, dict) or row.get("closed"):
                    continue
                key = board_key(row.get("applyUrl"))
                if not key:
                    continue
                vendor, slug, ident = key
                if (vendor, slug.lower()) in known or (vendor, ident) in seen:
                    continue
                title, company = row.get("title"), row.get("company")
                if not isinstance(title, str) or SKIP.search(title):
                    continue
                if not isinstance(company, str) or not company.strip() or len(company) > 120:
                    continue
                if not TR.search(str(row.get("location") or "")) and not re.search(
                    r"\b(worldwide|global remote|anywhere|turkey|türkiye)\b", title + " " + str(row.get("location") or ""), re.I
                ):
                    continue
                boards.setdefault((vendor, slug), {})[ident] = company.strip()
    result = []
    choices = list(boards.items())
    start = (hour // 4 * 4) % max(1, len(choices))
    for (vendor, slug), wanted in (choices[start:] + choices[:start])[:4]:
        counts["boards"] += 1
        try:
            source = SOURCE_CLASSES[vendor](timeout=8, retries=1)
            for job in source.fetch(next(iter(wanted.values())), slug):
                if job.job_id not in wanted or (vendor, job.job_id) in seen:
                    continue
                if board_key(str(job.job_url)) != (vendor, slug, job.job_id):
                    continue
                if SKIP.search(job.title) or (job.application_deadline and job.application_deadline < utc_now()):
                    continue
                if not TR.search(job.location) and not (
                    job.remote_type == "remote" and re.search(r"\b(worldwide|anywhere)\b", job.location, re.I)
                ):
                    continue
                seen.add((vendor, job.job_id))
                result.append(job)
        except Exception:
            counts["failures"] += 1
    counts["verified"] = len(result)
    return result, counts

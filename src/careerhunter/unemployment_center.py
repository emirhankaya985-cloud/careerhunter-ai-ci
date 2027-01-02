"""Discover listings via https://unemployment.center/llms.txt; trust only ATS records."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from .agents.job_hunter import SOURCE_CLASSES
from .models import utc_now
from .public_notices import EXCLUDED, normalized

API = "https://unemployment.center/api/jobs"
HOSTS = {
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
}
TR = re.compile(r"\b(tr|turkey|türkiye|turkiye|istanbul|sakarya|ankara|izmir|bursa|kocaeli)\b", re.I)
SKIP = re.compile(r"\b(senior|sr|lead|director|staff|principal|founder|manager|architect|head|career days|kıdemli|müdür)\b", re.I)
# Keep new discovery narrowly civilian. Apply the same gate to the aggregator
# hint and the official ATS record; the latter includes the description.
_CIVIL_BLOCK = re.compile(
    r"\b(?:military|weapons?|missiles?|munitions?|combat|armed forces|"
    r"defen[cs]e|drones?|unmanned|naval|nato|interceptors?|savunma|silah|askeri|askerî|füze|mühimmat|"
    r"iha|siha|s[ıi]ha|insansız|baykar|roketsan|aselsan)\b", re.I
)
_TARGET = re.compile(
    r"(?<!\w)c\+\+(?!\w)|\b(?:software|developer|programmer|python|linux|machine learning|"
    r"artificial intelligence|ai|data|computer vision|image processing|"
    r"automation|qa|test|embedded|firmware|electronics|electrical|"
    r"yazılım|görüntü işleme|yapay zeka|yapay zekâ|veri|otomasyon|"
    r"elektrik|elektronik|gömülü|bilişim)\b", re.I
)
_OPEN_SCOPE = re.compile(r"\b(?:worldwide|anywhere|emea)\b", re.I)
_REMOTE = re.compile(r"\b(?:remote|home[ -]based|work from home)\b", re.I)
_RESTRICTED = re.compile(
    r"\b(?:us|usa|uk|eu|european union|united states|united kingdom)[ -]only\b|"
    r"\b(?:only|exclusively) (?:in|within) (?:the )?(?:us|usa|uk|eu)\b", re.I
)

def fold(text):
    return str(text or "").casefold().replace("i\u0307", "i")


def candidate_role(title, company, description=""):
    """Retain relevant junior/general engineering and student internships."""
    t = fold(title)
    return bool(_TARGET.search(t) and not SKIP.search(t)
                and not EXCLUDED.search(normalized(f"{title} {company}"))
                and not _CIVIL_BLOCK.search(fold(f"{company} {title} {description}")))


def candidate_location(location, remote_type="unknown"):
    """Possible location match only; the existing matcher checks eligibility."""
    loc = fold(location)
    if _RESTRICTED.search(loc):
        return False
    if TR.search(loc):
        return True
    return bool(_OPEN_SCOPE.search(loc) and
                (remote_type == "remote" or _REMOTE.search(loc)))


def verified_candidate(job):
    return bool(
        candidate_role(job.title, job.company, job.description)
        and candidate_location(job.location, job.remote_type)
        and (not job.application_deadline or job.application_deadline > utc_now())
    )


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
    conflicting = set()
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
                if not isinstance(title, str) or not isinstance(company, str) or not company.strip() or len(company) > 120:
                    continue
                if not candidate_role(title, company) or not candidate_location(
                    f"{row.get('location') or ''} {title}"
                ):
                    continue
                wanted = boards.setdefault((vendor, slug), {})
                if ident in wanted and wanted[ident] != company.strip():
                    conflicting.add((vendor, slug))
                wanted[ident] = company.strip()
    result = []
    choices = list(boards.items())
    start = (hour // 4 * 4) % max(1, len(choices))
    for (vendor, slug), wanted in (choices[start:] + choices[:start])[:4]:
        names = set(wanted.values())
        if len(names) != 1 or (vendor, slug) in conflicting:
            continue
        counts["boards"] += 1
        try:
            source = SOURCE_CLASSES[vendor](timeout=8, retries=1)
            for job in source.fetch(next(iter(names)), slug):
                if job.job_id not in wanted or (vendor, job.job_id) in seen:
                    continue
                if board_key(str(job.job_url)) != (vendor, slug, job.job_id):
                    continue
                if not verified_candidate(job):
                    continue
                seen.add((vendor, job.job_id))
                result.append(job)
        except Exception:
            counts["failures"] += 1
    counts["verified"] = len(result)
    return result, counts

"""Conservative, bounded source expansion policy for public civilian technical roles."""
from __future__ import annotations

import re
from datetime import datetime

from careerhunter.models import Job, utc_now

# Job titles, not company page/event text; generic internships need technical evidence.
_TECH = re.compile(
    r"(?<!\w)c\+\+(?!\w)|\b(?:software|developer|engineering|engineer|python|linux|"
    r"machine learning|artificial intelligence|ai|data|computer vision|image processing|"
    r"automation|qa|test|embedded|firmware|electronics|electrical|digitalization|"
    r"yazılım|mühendis|mühendisi|görüntü işleme|yapay zeka|yapay zekâ|veri|"
    r"otomasyon|elektrik|elektronik|gömülü|bilişim)\b", re.I
)
_STUDENT = re.compile(r"\b(?:intern|internship|staj|stajyer|working student|smart start|part.time)\b", re.I)
_NON_JOB = re.compile(r"\b(?:career days?|career fair|camp|bootcamp|meetup|webinar|workshop|"
                      r"networking event|kariyer günü|kariyer günleri)\b", re.I)
_SENIOR = re.compile(r"\b(?:senior|sr|lead|director|staff|principal|manager|head|architect|kıdemli|müdür)\b", re.I)
_NON_CIVIL = re.compile(r"\b(?:military|weapons?|missiles?|munitions?|combat|armed forces|"
                        r"defen[cs]e|drones?|unmanned|naval|nato|interceptors?|savunma|silah|"
                        r"askeri|askerî|füze|mühimmat|iha|siha|insansız|baykar|roketsan|aselsan)\b", re.I)
_TR = re.compile(r"\b(?:tr|turkey|türkiye|turkiye|istanbul|sakarya|ankara|izmir|bursa|"
                 r"kocaeli|manisa|eskisehir|eskişehir)\b", re.I)
_SCOPE = re.compile(r"\b(?:worldwide|anywhere|emea)\b", re.I)
_REMOTE = re.compile(r"\b(?:remote|home[ -]based|work from home)\b", re.I)
_RESTRICTED = re.compile(r"\b(?:us|usa|uk|eu|european union|united states|united kingdom)[ -]only\b", re.I)


def civil_title(title: str, description: str = "", company: str = "") -> bool:
    """Exclude events, senior roles, non-civilian and unrelated postings."""
    if _NON_JOB.search(title) or _SENIOR.search(title) or _NON_CIVIL.search(
        f"{title} {company} {description}"
    ):
        return False
    return bool(_TECH.search(title) or (_STUDENT.search(title) and _TECH.search(description)))


def civil_candidate(job: Job) -> bool:
    location = job.location.casefold().replace("i\u0307", "i")
    possible = bool(_TR.search(location) or (
        _SCOPE.search(location) and (job.remote_type == "remote" or _REMOTE.search(location))
    ))
    return bool(possible and not _RESTRICTED.search(location)
                and civil_title(job.title, job.description, job.company)
                and (not job.application_deadline or job.application_deadline > utc_now()))


def rotating_catalog(companies: list[dict], at: datetime, limit: int = 2) -> list[dict]:
    """Existing boards keep their cadence; at most two additional boards per UTC hour."""
    fixed = [entry for entry in companies if not entry.get("rotate")]
    extra = [entry for entry in companies if entry.get("rotate")]
    if not extra:
        return fixed
    start = (int(at.timestamp()) // 3600 * limit) % len(extra)
    return fixed + (extra + extra)[start:start + min(limit, len(extra))]

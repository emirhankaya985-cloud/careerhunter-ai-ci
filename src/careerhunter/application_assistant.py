"""Read-only, evidence-based application planning. No external messages or submissions."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta, timezone
import re

from .cv_tailor import tailor_cv

MINIMUM = 70
DAILY_LIMIT = 10
HISTORY_LIMIT = 6000
VERIFIED = {"ATS_LISTED", "EMPLOYER_CONFIRMED"}
INTERNSHIP = re.compile(r"\b(?:intern(?:ship)?|trainee|staj(?:yer)?)\b", re.I)


def _norm(text):
    return " ".join(str(text or "").casefold().split())


def _date(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _key(job):
    return (job.source, _norm(job.company), _norm(job.title), _norm(job.location))


def history_index(history):
    groups = defaultdict(dict)
    for job in history:
        groups[_key(job)][job.job_id] = job
    return groups


def assess_listing(job, index, now):
    """Signals, not a claim that an employer is deceptive."""
    risk, reasons = 0, []
    if job.status == "closed" or job.verification_status == "CLOSED_CONFIRMED":
        return 100, ["Kapanış doğrulandı"]
    if job.application_deadline and _date(job.application_deadline) <= now:
        return 100, ["Başvuru süresi doldu"]
    if job.verification_status not in VERIFIED:
        risk += 35
        reasons.append("Aktif ATS kanıtı eksik")
    observed = job.verification_observed_at
    if not observed or not now - timedelta(hours=48) <= _date(observed) <= now:
        risk += 25
        reasons.append("Son 48 saatte doğrulama yok")
    age = (now - _date(job.published_at or job.first_seen_at)).days
    if age >= 90:
        risk += 20
        reasons.append("İlan en az 90 gündür biliniyor")
    description = _norm(job.description)
    duplicates = [
        old for old in index.get(_key(job), {}).values()
        if old.job_id != job.job_id and len(description) >= 100
        and _norm(old.description) == description
    ]
    if duplicates:
        risk += min(30, 15 * len(duplicates))
        reasons.append(f"Aynı şirket/rol/konum ve metin: {len(duplicates)} farklı ATS kimliği")
    return min(100, risk), reasons


def interview_questions(job, profile):
    skills = list(dict.fromkeys(job.skills_required))[:5]
    questions = [f"{job.company} şirketindeki {job.title} rolünü neden istiyorsun?",
                 "Bu rol için en ilgili gerçek projen nedir? Sonucunu nasıl ölçtün?"]
    questions.extend(f"{skill} ile ilgili bir problemi nasıl çözersin? Örnek ve test yaklaşımın nedir?"
                     for skill in skills)
    questions.append("İlanın gereksinimlerinden hangilerini henüz karşılamıyorsun?")
    return questions


def build_plan(active, history, opportunities, contacts, profile, now):
    """Bounded candidate shortlist; preserve the original matching score."""
    index = history_index(history)
    previous = {(o.opportunity_id) for o in opportunities
                if o.status in {"applied", "interview", "offer", "rejected", "closed"}}
    previous_urls = {str(o.job_url) for o in opportunities
                     if o.job_url and o.status in {"applied", "interview", "offer", "rejected", "closed"}}
    ranked = []
    for job in active:
        score = job.match_score or 0
        if (score < MINIMUM or job.remote_type != "remote"
                or job.turkey_eligibility != "verified" or job.eligibility_status != "eligible"
                or job.experience_level == "senior"
                or INTERNSHIP.search(job.title + " " + job.employment_type)
                or job.status == "closed" or job.verification_status not in VERIFIED
                or not job.verification_observed_at
                or not now - timedelta(hours=48) <= _date(job.verification_observed_at) <= now
                or (job.application_deadline and _date(job.application_deadline) <= now)
                or f"{job.source}:{job.job_id}" in previous or str(job.job_url) in previous_urls):
            continue
        risk, reasons = assess_listing(job, index, now)
        ranked.append((score - risk, risk, str(job.job_url), job, reasons))
    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    result, seen = [], set()
    for priority, risk, url, job, reasons in ranked:
        fingerprint = (_key(job), _norm(job.description))
        if url in seen or fingerprint in seen:
            continue
        seen.update((url, fingerprint))
        cv = None
        if profile and profile.get("name") and profile.get("skills"):
            cv = tailor_cv(profile, {"title": job.title, "company": job.company,
                                     "description": job.description}).markdown
        people = [c for c in contacts if _norm(c.company) == _norm(job.company)
                  and not c.do_not_contact and c.primary_source_url
                  and c.research_confidence == "high"][:3]
        result.append({"job": job, "priority": priority, "risk": risk, "reasons": reasons,
                       "cv": cv, "questions": interview_questions(job, profile),
                       "contacts": people})
        if len(result) >= DAILY_LIMIT:
            break
    return result


def application_stats(opportunities, include_rates=False):
    """Status counts and transparent conversion rates from manually tracked outcomes."""
    counts = Counter(o.status for o in opportunities)
    result = {status: counts[status] for status in
              ("discovered", "reviewed", "applied", "interview", "offer", "rejected", "closed")}
    if include_rates:
        applied = result["applied"] + result["interview"] + result["offer"] + result["rejected"]
        result["tracked_applications"] = applied
        result["interview_rate"] = round((result["interview"] + result["offer"]) / applied * 100, 1) if applied else 0.0
        result["offer_rate"] = round(result["offer"] / applied * 100, 1) if applied else 0.0
    return result

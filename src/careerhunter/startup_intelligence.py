"""Import and rank startup/employer intelligence from authorized exports."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import HttpUrl

from .models import Opportunity

SOURCE_HOSTS = {
    "crunchbase": {"crunchbase.com", "www.crunchbase.com"},
    "trai": {"turkiye.ai", "www.turkiye.ai"},
    "startups.watch": {"startups.watch", "www.startups.watch"},
}
ALIASES = {
    "company": ("company", "name", "organization", "startup", "company_name"),
    "source": ("source", "data_source", "provider"),
    "source_url": ("source_url", "profile_url", "listing_url", "url"),
    "website": ("website", "company_website", "domain", "homepage"),
    "careers_url": ("careers_url", "jobs_url", "career_page", "jobs_page"),
    "country": ("country", "hq_country", "headquarters", "location"),
    "sectors": ("sectors", "sector", "industries", "industry", "tags"),
    "funding_date": ("funding_date", "last_funding_date", "last_round_date", "announced_date"),
    "funding_stage": ("funding_stage", "last_funding_type", "round", "stage"),
    "funding_amount": ("funding_amount", "last_funding_amount", "amount"),
    "hiring_signals": ("hiring_signals", "hiring_evidence", "open_roles", "careers_activity"),
    "notes": ("notes", "evidence_notes", "summary"),
}
TARGET_COUNTRIES = {
    "turkey", "türkiye", "tr", "united states", "usa", "us", "canada", "ca",
    "united kingdom", "uk", "gb", "australia", "au",
}
TECH_TERMS = {
    "artificial intelligence", "ai", "machine learning", "ml", "robotics",
    "autonomous", "uav", "drone", "aerospace", "computer vision", "saas",
    "automation", "embedded", "semiconductor", "developer tools", "software",
    "deep tech", "industrial technology",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _pick(row: dict[str, Any], field: str) -> str:
    lowered = {str(key).strip().casefold(): value for key, value in row.items()}
    for alias in ALIASES[field]:
        value = _text(lowered.get(alias))
        if value:
            return value
    return ""


def _safe_https_url(value: str, allowed_hosts: set[str] | None = None) -> str:
    parts = urlsplit(value.strip())
    host = (parts.hostname or "").casefold()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise ValueError("URLs must be credential-free HTTPS links")
    if allowed_hosts is not None and host not in allowed_hosts:
        raise ValueError("source URL host does not match the declared source")
    return value.strip()


def _split(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[;,|]", value) if part.strip()]


def _funding_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError as exc:
        raise ValueError("funding_date must use YYYY-MM-DD") from exc


def _company_key(company: str, website: str) -> str:
    domain = (urlsplit(website).hostname or "").casefold().removeprefix("www.")
    identity = domain or re.sub(r"[^a-z0-9]+", "-", company.casefold()).strip("-")
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return "startup:" + digest


def score_company(row: dict[str, Any], today: date | None = None) -> tuple[int, list[str]]:
    """Return an explainable research-priority score, not a hiring probability."""
    today = today or datetime.now(timezone.utc).date()
    reasons: list[str] = []
    score = 0
    sectors = {item.casefold() for item in _split(_pick(row, "sectors"))}
    if any(term in sector or sector in term for sector in sectors for term in TECH_TERMS):
        score += 30
        reasons.append("Technical-sector relevance: +30")

    funding = _funding_date(_pick(row, "funding_date"))
    if funding:
        age = max(0, (today - funding).days)
        points = 25 if age <= 183 else 20 if age <= 365 else 12 if age <= 730 else 5
        score += points
        reasons.append(f"Funding recency ({funding.isoformat()}): +{points}")

    if _split(_pick(row, "hiring_signals")):
        score += 20
        reasons.append("Explicit hiring/careers evidence supplied: +20")

    country = _pick(row, "country").casefold()
    if country in TARGET_COUNTRIES:
        score += 10
        reasons.append("Target-country footprint: +10")
    elif "remote" in country or "global" in country:
        score += 5
        reasons.append("Remote/global footprint stated: +5")

    if _pick(row, "careers_url"):
        score += 15
        reasons.append("Careers page supplied: +15")
    return min(score, 100), reasons


def to_opportunity(row: dict[str, Any], today: date | None = None) -> Opportunity:
    company = _pick(row, "company")
    source = _pick(row, "source").casefold()
    if not company:
        raise ValueError("company is required")
    if source not in SOURCE_HOSTS:
        raise ValueError("source must be Crunchbase, TRAI, or Startups.watch")

    source_url = _safe_https_url(_pick(row, "source_url"), SOURCE_HOSTS[source])
    website = _pick(row, "website")
    careers_url = _pick(row, "careers_url")
    if website:
        website = _safe_https_url(website)
    if careers_url:
        careers_url = _safe_https_url(careers_url)

    score, reasons = score_company(row, today=today)
    funding_date = _funding_date(_pick(row, "funding_date"))
    evidence = {
        "Source": source,
        "Source profile": source_url,
        "Company website": website,
        "Careers page": careers_url,
        "Country": _pick(row, "country"),
        "Sectors": ", ".join(_split(_pick(row, "sectors"))),
        "Funding date": funding_date.isoformat() if funding_date else "not supplied",
        "Funding stage": _pick(row, "funding_stage"),
        "Funding amount": _pick(row, "funding_amount"),
        "Hiring evidence": "; ".join(_split(_pick(row, "hiring_signals"))),
        "Evidence notes": _pick(row, "notes"),
    }
    notes = [
        "STARTUP EMPLOYER RESEARCH — not a verified job vacancy.",
        f"Research-priority score: {score}/100 (not a hiring probability).",
        "Hiring status: NOT VERIFIED unless explicit hiring evidence is supplied.",
        "No people/contact details are imported; no outreach or applications are sent.",
        *reasons,
        *(f"{key}: {value}" for key, value in evidence.items() if value),
    ]
    return Opportunity(
        opportunity_id=_company_key(company, website),
        title=f"{company[:180]} — potential employer",
        company=company[:200],
        job_url=HttpUrl(careers_url or website) if (careers_url or website) else None,
        status="discovered",
        fit_score=score,
        notes="\n".join(notes)[:12000],
        updated_at=datetime.now(timezone.utc),
    )


def _records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.suffix.casefold() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("companies", raw.get("results", raw.get("items", [raw])))
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ValueError("JSON must contain a list of company objects")
    return raw


def import_export(repo, path: Path, today: date | None = None) -> dict[str, int]:
    """Import deduplicated company prospects; caller supplies an isolated local repo."""
    rows = _records(path)
    stats = {"rows_read": len(rows), "imported": 0, "updated": 0, "invalid": 0}
    for row in rows:
        try:
            item = to_opportunity(row, today=today)
            existing = repo.get_opportunity(item.opportunity_id)
            repo.upsert_opportunity(item)
            stats["updated" if existing else "imported"] += 1
        except (ValueError, TypeError, KeyError):
            stats["invalid"] += 1
    return stats


def list_startups(repo, limit: int = 100) -> list[Opportunity]:
    return [
        item for item in repo.list_opportunities(limit=limit)
        if item.opportunity_id.startswith("startup:")
    ]

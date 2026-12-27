"""Import authorized F6S program exports into CareerHunter's opportunity CRM.

F6S pages currently block automated access and robots.txt disallows generic crawlers.
This module intentionally accepts only user-authorized CSV/JSON exports; it does not
scrape F6S, automate login, or submit applications.
"""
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

PREFIX = "f6s:"
F6S_HOSTS = {"f6s.com", "www.f6s.com"}

ALIASES = {
    "title": ("title", "name", "program", "program_name", "opportunity"),
    "organization": ("organization", "organizer", "company", "provider", "program_owner"),
    "url": ("url", "program_url", "listing_url", "f6s_url", "link", "source_url"),
    "apply_url": ("apply_url", "application_url", "signup_link", "apply_link"),
    "deadline": ("deadline", "application_deadline", "apply_by", "closing_date"),
    "description": ("description", "summary", "about", "details"),
    "program_type": ("program_type", "type", "category", "categories"),
    "funding": ("funding", "funding_amount", "investment", "investment_amount", "prize"),
    "currency": ("currency", "funding_currency", "investment_currency"),
    "equity": ("equity", "equity_taken", "equity_percent"),
    "country": ("country", "location", "geography", "eligible_countries", "regions"),
    "stage": ("stage", "startup_stage", "company_stage"),
    "sector": ("sector", "sectors", "industry", "industries"),
    "remote": ("remote", "remote_participation", "online"),
}

def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()

def _pick(row: dict[str, Any], field: str) -> str:
    lowered = {str(k).strip().casefold(): v for k, v in row.items()}
    for alias in ALIASES[field]:
        value = _text(lowered.get(alias))
        if value:
            return value
    return ""

def _f6s_url(value: str) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme != "https" or (parts.hostname or "").casefold() not in F6S_HOSTS:
        raise ValueError("program URL must be an HTTPS F6S listing URL")
    if parts.username or parts.password:
        raise ValueError("credentials are not allowed in program URLs")
    return value

def _deadline(value: str) -> date | None:
    if not value:
        return None
    candidate = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d.%m.%Y",
                "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", candidate)
    if match:
        return date.fromisoformat(match.group(1))
    return None

def _records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.suffix.casefold() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("programs", raw.get("results", raw.get("items", [raw])))
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ValueError("JSON export must be an object or a list of program objects")
    return raw

def to_opportunity(row: dict[str, Any], today: date | None = None) -> Opportunity | None:
    title = _pick(row, "title")
    source_url = _f6s_url(_pick(row, "url"))
    if not title:
        raise ValueError("program title is required")
    deadline_text = _pick(row, "deadline")
    deadline = _deadline(deadline_text)
    today = today or datetime.now(timezone.utc).date()
    if deadline and deadline < today:
        return None

    fields = {
        "Program type": _pick(row, "program_type"),
        "Funding": _pick(row, "funding"),
        "Currency": _pick(row, "currency"),
        "Equity": _pick(row, "equity"),
        "Published geography": _pick(row, "country"),
        "Startup stage": _pick(row, "stage"),
        "Sector": _pick(row, "sector"),
        "Remote participation": _pick(row, "remote"),
        "Application deadline": deadline.isoformat() if deadline else (deadline_text or "not published"),
        "Apply URL": _pick(row, "apply_url"),
        "Description": _pick(row, "description"),
    }
    notes = [
        "Source: F6S (user-authorized export/import).",
        "Türkiye eligibility: NOT VERIFIED; check the program's official eligibility rules.",
        "Company/legal-entity requirement: NOT VERIFIED.",
        "Funding/equity terms: preserve publisher wording; independently verify before applying.",
    ]
    notes.extend(f"{key}: {value}" for key, value in fields.items() if value)
    digest = hashlib.sha256(source_url.rstrip("/").encode("utf-8")).hexdigest()
    organizer = _pick(row, "organization") or "F6S program"
    return Opportunity(
        opportunity_id=PREFIX + digest,
        title=title[:240],
        company=organizer[:200],
        job_url=HttpUrl(source_url),
        status="discovered",
        notes="\n".join(notes)[:12000],
        updated_at=datetime.now(timezone.utc),
    )

def import_export(repo, path: Path, today: date | None = None) -> dict[str, int]:
    """Import deduplicated F6S programs without touching jobs or application state."""
    rows = _records(path)
    stats = {"rows_read": len(rows), "imported": 0, "updated": 0, "expired": 0, "invalid": 0}
    for row in rows:
        try:
            item = to_opportunity(row, today=today)
            if item is None:
                stats["expired"] += 1
                continue
            existing = repo.get_opportunity(item.opportunity_id)
            repo.upsert_opportunity(item)
            stats["updated" if existing else "imported"] += 1
        except (ValueError, TypeError, KeyError):
            stats["invalid"] += 1
    return stats

def list_f6s(repo, limit: int = 100) -> list[Opportunity]:
    return [item for item in repo.list_opportunities(limit=limit)
            if item.opportunity_id.startswith(PREFIX)]

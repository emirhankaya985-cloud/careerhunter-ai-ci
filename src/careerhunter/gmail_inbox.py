"""Owner-only, bounded Gmail recruitment review. No write scopes or message sends."""
from __future__ import annotations

import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import httpx

from .inbox_review import _SIGNALS, _CUT

TOKEN = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
QUERY = 'in:inbox newer_than:30d {application interview assessment recruiter recruitment başvuru mülakat}'

_STATUS_SUGGESTION = {
    "application": "applied",
    "followup": "applied",
    "interview": "interview",
    "rejection": "rejected",
}
_COMPANY_SUFFIXES = {"inc", "llc", "ltd", "limited", "corp", "corporation", "company",
                     "co", "gmbh", "ag", "sa", "as", "a", "s", "tic", "ltd", "plc"}


def _tokens(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return set(re.findall(r"[a-z0-9]+", value))


def match_opportunity(subject, snippet, category, opportunities):
    """Suggest a unique company + role match; never change CRM state."""
    if category not in _STATUS_SUGGESTION or not opportunities:
        return None
    text = str(subject)[:250] + "\n" + _CUT.split(str(snippet), maxsplit=1)[0][:4000]
    text_tokens = _tokens(text)
    text_norm = " ".join(re.findall(r"[a-z0-9]+", unicodedata.normalize(
        "NFKD", text.casefold()).encode("ascii", "ignore").decode("ascii")))
    matches = []
    for opportunity in opportunities:
        company_terms = _tokens(opportunity.company) - _COMPANY_SUFFIXES
        title_terms = _tokens(opportunity.title)
        # Require the complete meaningful company name and role. This avoids
        # matching on a recruiter name, generic category, or company alone.
        if not company_terms or not company_terms <= text_tokens:
            continue
        title_norm = " ".join(re.findall(r"[a-z0-9]+", unicodedata.normalize(
            "NFKD", opportunity.title.casefold()).encode("ascii", "ignore").decode("ascii")))
        core_title = {term for term in title_terms if len(term) >= 4}
        title_hit = bool(title_norm and title_norm in text_norm) or (
            len(core_title) >= 2 and core_title <= text_tokens
        )
        if title_hit:
            matches.append(opportunity)
    if len(matches) != 1:
        return {"status": "ambiguous" if matches else "unmatched",
                "suggested_status": _STATUS_SUGGESTION[category],
                "needs_owner_review": True}
    item = matches[0]
    return {
        "status": "matched",
        "opportunity_id": item.opportunity_id,
        "company": item.company,
        "title": item.title,
        "current_status": item.status,
        "suggested_status": _STATUS_SUGGESTION[category],
        "job_url": str(item.job_url) if item.job_url else None,
        "needs_owner_review": True,
    }


def _credentials():
    if os.getenv("CAREERHUNTER_GMAIL_READONLY_ENABLED", "").lower() != "true":
        return None
    values = [os.getenv("GMAIL_READONLY_" + key, "").strip()
              for key in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")]
    return values if all(values) else None


def classify(subject, snippet):
    text = str(subject)[:250] + "\n" + _CUT.split(str(snippet), maxsplit=1)[0][:4000]
    matches = [name for name, pattern in _SIGNALS if pattern.search(text)]
    return matches[0] if len(matches) == 1 else "needs_review"


def review_inbox(opportunities=()):
    """Only recent recruitment-like inbox entries; no attachments or full bodies."""
    credentials = _credentials()
    if not credentials:
        return {"status": "not_configured", "items": []}
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            token = client.post(TOKEN, data=dict(zip(
                ("client_id", "client_secret", "refresh_token"), credentials
            )) | {"grant_type": "refresh_token", "scope": SCOPE})
            token.raise_for_status()
            data = token.json()
            if not data.get("access_token") or SCOPE not in data.get("scope", "").split():
                return {"status": "scope_unverified", "items": []}
            headers = {"Authorization": "Bearer " + data["access_token"]}
            response = client.get(API + "/messages", headers=headers,
                                  params={"q": QUERY, "maxResults": 20,
                                          "fields": "messages(id),nextPageToken"})
            response.raise_for_status()
            listing = response.json()
            ids = list(dict.fromkeys(m["id"] for m in listing.get("messages", [])
                                     if isinstance(m.get("id"), str)
                                     and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", m["id"])))[:20]

            def load(message_id):
                result = client.get(API + "/messages/" + message_id, headers=headers,
                                    params={"format": "full", "fields":
                                            "id,snippet,payload(headers)"})
                result.raise_for_status()
                item = result.json()
                fields = {str(h.get("name", "")).lower(): str(h.get("value", ""))[:250]
                          for h in item.get("payload", {}).get("headers", [])}
                subject = fields.get("subject", "")
                snippet = item.get("snippet", "")
                category = classify(subject, snippet)
                return {"subject": subject, "sender": fields.get("from", ""),
                        "date": fields.get("date", ""),
                        "category": category,
                        "application_match": match_opportunity(
                            subject, snippet, category, opportunities),
                        "gmail_url": "https://mail.google.com/mail/u/0/#all/" + message_id}

            with ThreadPoolExecutor(max_workers=5) as pool:
                items = list(pool.map(load, ids))
            return {"status": "ready", "items": items,
                    "limited": bool(listing.get("nextPageToken"))}
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return {"status": "unavailable", "items": []}


def main():
    # Public CI must never log subjects, sender addresses, messages or counts.
    result = review_inbox()
    print("Gmail read-only recruitment check:", result["status"])
    return 0 if result["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Owner-only, bounded Gmail recruitment review. No write scopes or message sends."""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from .inbox_review import _SIGNALS, _CUT

TOKEN = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
QUERY = 'in:inbox newer_than:30d {application interview assessment recruiter recruitment başvuru mülakat}'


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


def review_inbox():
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
                return {"subject": subject, "sender": fields.get("from", ""),
                        "date": fields.get("date", ""),
                        "category": classify(subject, item.get("snippet", "")),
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

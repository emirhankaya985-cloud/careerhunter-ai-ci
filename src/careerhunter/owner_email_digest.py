"""Send only new strong job matches to the configured owner's mailbox."""
from __future__ import annotations

import base64
from email.message import EmailMessage
import os
import re
import sys

import httpx

from .github_operations import telegram_job_digest


def main() -> int:
    if os.getenv("GITHUB_RUN_ATTEMPT", "1") != "1":
        print("SKIP: repeated workflow attempt")
        return 0
    test_mode = "--test" in sys.argv[1:]
    matches = []
    if not test_mode:
        data = telegram_job_digest()
        if data.get("status") != "ready":
            print("FAIL: latest job scan did not succeed")
            return 1
        matches = [item for item in data.get("items", [])
                   if item.get("fit_status") == "strong_match"][:10]
        if not matches:
            print("PASS: no new strong matches; no email needed")
            return 0

    recipient = os.getenv("CAREERHUNTER_GMAIL_SELF_TEST_ACCOUNT", "").strip()
    client_id = os.getenv("GMAIL_SEND_CLIENT_ID", "").strip()
    client_secret = os.getenv("GMAIL_SEND_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("GMAIL_SEND_REFRESH_TOKEN", "").strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient) or not all(
        (client_id, client_secret, refresh_token)
    ):
        print("FAIL: owner email or Gmail credentials are not configured")
        return 1

    lines = (["CareerHunter AI e-posta bildirimi çalışıyor.", ""] if test_mode else
             ["CareerHunter AI | Yeni güçlü iş eşleşmeleri", ""])
    for item in matches:
        link = str(item.get("url", ""))
        if not link.startswith("https://"):
            print("FAIL: invalid job link")
            return 1
        lines.extend([f"{item['title']} — {item['company']}",
                      f"Uyum: {item['score']}/100 | {item['location']}", link, ""])
    lines.append("Başvurular otomatik gönderilmez. İlan koşullarını kendin doğrula.")
    message = EmailMessage()
    message["From"] = recipient
    message["To"] = recipient
    message["Subject"] = ("CareerHunter e-posta bağlantı testi" if test_mode else
                          f"CareerHunter: {len(matches)} yeni güçlü ilan")
    message.set_content("\n".join(lines))
    stage = "oauth"
    try:
        with httpx.Client(timeout=20) as client:
            token_response = client.post("https://oauth2.googleapis.com/token", data={
                "client_id": client_id, "client_secret": client_secret,
                "refresh_token": refresh_token, "grant_type": "refresh_token",
            })
            token_response.raise_for_status()
            access_token = token_response.json().get("access_token")
            if not access_token:
                print("FAIL: Gmail access token unavailable")
                return 1
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
            stage = "gmail_send"
            response = client.post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                                   headers={"Authorization": f"Bearer {access_token}"},
                                   json={"raw": raw})
            response.raise_for_status()
            if not response.json().get("id"):
                print("FAIL: Gmail did not acknowledge the message")
                return 1
    except httpx.HTTPStatusError as exc:
        reason = "unknown"
        if stage == "oauth":
            try:
                candidate = exc.response.json().get("error")
                if candidate in {"invalid_grant", "invalid_client", "unauthorized_client",
                                 "invalid_request"}:
                    reason = candidate
            except (ValueError, TypeError, AttributeError):
                pass
        print(f"FAIL: {stage} HTTP {exc.response.status_code}; reason={reason}; response hidden")
        return 1
    except (httpx.HTTPError, ValueError, TypeError):
        print(f"FAIL: {stage} transport or response error; details hidden")
        return 1
    print("PASS: Gmail accepted owner job digest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

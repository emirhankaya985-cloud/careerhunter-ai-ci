"""Send one private Telegram summary of due manual-application follow-ups."""
from __future__ import annotations

import html
import os

from .github_operations import due_application_followups
from .telegram_github import send


def reminder_message(payload: dict) -> str | None:
    if payload.get("status") != "ready":
        raise RuntimeError("Follow-up lookup was not ready")
    items = payload.get("items")
    if not isinstance(items, list):
        raise RuntimeError("Follow-up lookup returned an invalid result")
    if not items:
        return None
    lines = ["🔔 <b>Başvuru takip hatırlatması</b>"]
    for item in items[:10]:
        title = html.escape(str(item.get("title", "İlan"))[:90])
        company = html.escape(str(item.get("company", "Şirket"))[:70])
        date = html.escape(str(item.get("due_at", ""))[:10])
        url = str(item.get("job_url") or "")
        if url.startswith("https://"):
            lines.append(f'• <a href="{html.escape(url, quote=True)}">{title}</a> — {company} ({date})')
        else:
            lines.append(f"• {title} — {company} ({date})")
    lines.append("Başvuru durumunu panelden güncelle; bu hatırlatma kimseye mesaj göndermez.")
    return "\n".join(lines)[:3900]


def main() -> int:
    if os.getenv("GITHUB_REPOSITORY") != "emirhankaya985-cloud/careerhunter-ai-ci":
        raise RuntimeError("Unexpected repository")
    if os.getenv("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Reminder is restricted to main")
    if os.getenv("GITHUB_RUN_ATTEMPT", "1") != "1":
        print("SKIP: repeated workflow attempt")
        return 0
    message = reminder_message(due_application_followups())
    if message is None:
        print("PASS: no due follow-ups")
        return 0
    if not send(message):
        raise RuntimeError("Telegram did not acknowledge the reminder")
    print("PASS: Telegram accepted due follow-up summary")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
